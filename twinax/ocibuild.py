"""A shipped recipe built into an image without a container engine (audit 12-08, M6): the store's service devices (DNS,
RADIUS, syslog) are got on a server that has no Docker.

A recipe is a Dockerfile of four words only, the ones twinax's recipes use:
    FROM <image>@<digest>   pulled by twinax's own image store (registry.py)
    RUN <shell line>        run inside the image being built by the OCI runtime itself (crun, what every node runs its
                            containers with), on this server's own network (a package manager fetches from its mirror)
    COPY <file> <path>      a file of the recipe's folder into the image
    CMD ["...", ...]        what the image runs
Anything else is refused with its line. The result is one layer (the whole tree) named as the type names it, loaded into
the same store the container starts read (ctrimage.own_store): the image the recipe always made, built here.

    build(recipe_dir, name, store, work, say=print)   -> the name loaded
"""
import hashlib, json, os, shutil, subprocess, tarfile, uuid

import registry

WORDS = ("FROM", "RUN", "COPY", "CMD")
RUN_TIMEOUT_S = 1800
# what a build step may do: the capabilities a container engine gives a build by default (a package manager changes
# owners and modes, adds users); the runtime's own default keeps three and `apk add freeradius` failed with it
CAPS = ["CAP_CHOWN", "CAP_DAC_OVERRIDE", "CAP_FOWNER", "CAP_FSETID", "CAP_KILL", "CAP_SETGID", "CAP_SETUID", "CAP_SETPCAP",
        "CAP_NET_BIND_SERVICE", "CAP_NET_RAW", "CAP_SYS_CHROOT", "CAP_MKNOD", "CAP_AUDIT_WRITE", "CAP_SETFCAP"]


class BuildError(RuntimeError):
    """The recipe could not be built; the message is the sentence the user sees."""


def parse(text):
    """The recipe's steps -> [(word, argument)]: comments and blank lines skipped, a line ending in a backslash joined
    to the next. Raises BuildError naming the first line it cannot take."""
    steps, cur = [], ""
    for raw in text.splitlines():
        line = raw.strip()
        if not cur and (not line or line.startswith("#")):
            continue
        cur = f"{cur} {line[:-1].strip()}".strip() if line.endswith("\\") else f"{cur} {line}".strip()
        if line.endswith("\\"):
            continue
        word, _, arg = cur.partition(" ")
        cur = ""
        if word.upper() not in WORDS or not arg.strip():
            raise BuildError(f"the recipe line {word} {arg[:60]} is not one twinax lab builds (it builds {', '.join(WORDS)})")
        steps.append((word.upper(), arg.strip()))
    if cur:
        raise BuildError("the recipe ends inside a line continued with a backslash")
    if not steps or steps[0][0] != "FROM" or [w for w, _ in steps].count("FROM") != 1:
        raise BuildError("a recipe starts with one FROM line")
    return steps


def _run(argv, timeout, cwd=None):
    try:
        p = subprocess.run(argv, capture_output=True, text=True, timeout=timeout, cwd=cwd)
    except (OSError, subprocess.SubprocessError) as e:
        raise BuildError(f"{os.path.basename(argv[0])} could not be run: {e}")
    return p.returncode, (p.stdout or "") + (p.stderr or "")


def _last(out):
    lines = [l for l in out.strip().splitlines() if l.strip()]
    return lines[-1][:240] if lines else "it said nothing"


def _spec(rt, bundle, cmd, env, rootless):
    """The OCI configuration of one RUN: the runtime's own default (`crun spec`), on this server's network, the step's
    shell line as its process."""
    rc, out = _run([rt, "spec", "--bundle", bundle] + (["--rootless"] if rootless else []), 60)
    if rc != 0:
        raise BuildError(f"the container runtime could not describe a build step: {_last(out)}")
    path = os.path.join(bundle, "config.json")
    with open(path) as f:
        c = json.load(f)
    c["process"].update(terminal=False, args=["/bin/sh", "-c", cmd], env=env, cwd="/",
                        capabilities={k: list(CAPS) for k in ("bounding", "effective", "permitted")})
    c["root"] = {"path": "rootfs", "readonly": False}
    c["hostname"] = "twinax-build"
    c["linux"]["namespaces"] = [n for n in c["linux"].get("namespaces") or [] if n.get("type") != "network"]
    with open(path, "w") as f:
        json.dump(c, f)


def _sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def build(recipe_dir, name, store, work, say=None, rt=None, rootless=None):
    """Build the recipe in `recipe_dir` into image `name` in `store`, working in a new folder under `work` (removed after,
    whatever happens). -> name. Raises BuildError (or registry.RegistryError) with the sentence."""
    say = say or (lambda line: None)
    try:
        with open(os.path.join(recipe_dir, "Dockerfile"), encoding="utf-8") as f:
            steps = parse(f.read())
    except OSError as e:
        raise BuildError(f"the recipe cannot be read: {e}")
    rt = rt or shutil.which("crun") or shutil.which("crun", path="/usr/bin:/usr/local/bin")
    if not rt:
        raise BuildError("this server has no container runtime (crun) to build with")
    rootless = (os.geteuid() != 0) if rootless is None else rootless
    base = steps[0][1]
    os.makedirs(work, exist_ok=True)
    wd = os.path.join(work, f".twinax-build-{uuid.uuid4().hex[:12]}")
    cid = "twinax-build-" + os.path.basename(wd)[-12:]
    os.makedirs(os.path.join(wd, "rootfs"))
    try:
        say(f"getting {base}")
        got = store.pull(base, say=say)
        cfg = (store.inspect(got["name"]) or {}).get("Config") or {}
        env = list(cfg.get("Env") or ["PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"])
        cmd = cfg.get("Cmd")
        base_tar = os.path.join(wd, "base.tar")
        store.export(got["name"], base_tar)
        rc, out = _run(["tar", "-xpf", base_tar, "-C", os.path.join(wd, "rootfs"), "--numeric-owner"], 600)
        os.remove(base_tar)
        if rc != 0:
            raise BuildError(f"the base image could not be unpacked: {_last(out)}")
        resolv = os.path.join(wd, "rootfs", "etc", "resolv.conf")
        for word, arg in steps[1:]:
            if word == "RUN":
                say(f"RUN {arg[:100]}")
                kept = None
                if os.path.lexists(resolv):
                    with open(resolv, "rb") as f:
                        kept = f.read()
                    os.remove(resolv)
                os.makedirs(os.path.dirname(resolv), exist_ok=True)
                shutil.copyfile("/etc/resolv.conf", resolv)       # names resolve as on this server, for this step only
                try:
                    _spec(rt, wd, arg, env, rootless)
                    rc, out = _run([rt, "--cgroup-manager=disabled", "run", "--bundle", wd, cid], RUN_TIMEOUT_S)
                finally:
                    _run([rt, "delete", "-f", cid], 60)
                    os.remove(resolv)
                    if kept is not None:
                        with open(resolv, "wb") as f:
                            f.write(kept)
                for line in out.strip().splitlines()[-3:]:
                    say(line[:120])
                if rc != 0:
                    raise BuildError(f"the recipe step RUN {arg[:60]} failed: {_last(out)}")
            elif word == "COPY":
                parts = arg.split()
                if len(parts) != 2 or "/" in parts[0] or parts[0] in (".", ".."):
                    raise BuildError(f"COPY {arg[:60]}: twinax lab copies one file of the recipe's folder to one path")
                src, dst = os.path.join(recipe_dir, parts[0]), parts[1]
                if not os.path.isfile(src) or not dst.startswith("/") or ".." in dst.split("/"):
                    raise BuildError(f"COPY {arg[:60]}: the file or the path is not one that can be copied")
                if dst.endswith("/"):
                    dst += parts[0]
                out_path = os.path.join(wd, "rootfs", dst.lstrip("/"))
                os.makedirs(os.path.dirname(out_path), exist_ok=True)
                if os.path.islink(out_path):
                    os.remove(out_path)                            # never written through a link of the image
                shutil.copyfile(src, out_path)
                os.chmod(out_path, 0o644)
            else:                                                  # CMD
                try:
                    cmd = json.loads(arg)
                except ValueError:
                    cmd = None
                if not (isinstance(cmd, list) and cmd and all(isinstance(x, str) for x in cmd)):
                    raise BuildError("CMD is written as a list of words: CMD [\"/bin/sh\", \"...\"]")
        say("saving the image")
        layer = os.path.join(wd, "layer.tar")
        rc, out = _run(["tar", "--numeric-owner", "-C", os.path.join(wd, "rootfs"), "-cf", layer, "."], 600)
        if rc != 0:
            raise BuildError(f"the built image could not be saved: {_last(out)}")
        diff = "sha256:" + _sha256(layer)
        config = {"architecture": registry.platform_of()["architecture"], "os": "linux",
                  "config": {"Env": env, "Cmd": cmd, "WorkingDir": "/"}, "rootfs": {"type": "layers", "diff_ids": [diff]},
                  "history": [{"created_by": f"twinax lab build of {name}"}]}
        with open(os.path.join(wd, "config.json"), "w") as f:
            json.dump(config, f)
        with open(os.path.join(wd, "manifest.json"), "w") as f:
            json.dump([{"Config": "config.json", "RepoTags": [name], "Layers": ["layer.tar"]}], f)
        saved = os.path.join(wd, "image.tar")
        with tarfile.open(saved, "w") as t:
            for n in ("manifest.json", "config.json", "layer.tar"):
                t.add(os.path.join(wd, n), arcname=n)
        os.remove(layer)
        names = store.load(saved, say=say)
        if registry.parse(name)["name"] not in names:
            raise BuildError("the built image was not taken into the image store")
        return name
    finally:
        _run([rt, "delete", "-f", cid], 60)
        shutil.rmtree(wd, ignore_errors=True)


def sweep(work):
    """What a build cut by a restart left in `work`. Only the service's own start calls it: no build runs then."""
    for n in os.listdir(work) if os.path.isdir(work) else ():
        if n.startswith(".twinax-build-"):
            shutil.rmtree(os.path.join(work, n), ignore_errors=True)
