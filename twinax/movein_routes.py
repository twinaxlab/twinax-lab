"""Move your labs here (admin): a GNS3 project brought in as a twinax lab by movein.gns3lab, run as its own process (one at a
time), so a stop or a crash of the importer never touches the service. Loaded by twinax.py with the other feature modules.
  GET  /admin/movein                   the run: {running, kind, lines, result, error} (lines: its progress, the last 200)
  POST /admin/movein/list              a source -> starts the list (nothing is made). A server without `project`: its projects
  POST /admin/movein/bring             a source + {name?} -> starts the import
  POST /admin/movein/stop              stops the run: the importer takes away what it made
  POST /admin/movein/upload            {id?, offset, data (base64)}: one piece of a .gns3project sent from the browser
  POST /admin/movein/upload/cancel     {id}
A source: {server, user?, password?, project?} (a GNS3 2.2 or 3.x server) | {path} (a project folder or a .gns3project on this
server) | {upload: id} (a file sent with /upload). The password goes to the importer in its environment, never in argv."""
import base64, collections, json, os, re, shutil, signal, subprocess, sys, threading, time, uuid

import core
import imagepaths
import onewriter
from core import Fail

HERE = os.path.dirname(os.path.abspath(__file__))
UPLOAD = ".twinax-upload-movein-"     # beside the images (same disk as the copy into place); backup and offsite skip .twinax-upload*,
                                    # and no importer sweep (.import-*, .gns3-in-*) takes it while it is sent or read
CHUNK_MAX = 8 << 20
KEEP_FREE = 2 << 30                 # an upload never fills the image disk: it stops with this much left
UPLOAD_AGE = 24 * 3600              # an upload nobody brought is removed a day later
LINES = 200
_lock = threading.Lock()
_piece_lock = threading.Lock()         # one writer at a time on an upload's file: a piece sent again may meet its first try
RUN = {"proc": None, "kind": "", "lines": collections.deque(maxlen=LINES), "result": None, "error": "", "started": 0, "upload": None,
       "source": None, "stopping": False}
SOURCE = ("server", "user", "project", "path", "upload")   # what the page gets back to show a run again (never the password)
CUT = "the run was cut by a restart of the service: if the lab is not in the list, run it again"
_URL = re.compile(r"https?://[A-Za-z0-9.\-\[\]:]+(:\d{1,5})?/?")
_WORD = re.compile(r"[^\x00-\x1f\x7f]{1,200}")
_ID = re.compile(r"[0-9a-f]{32}")


def _upload_dir(uid):
    if not _ID.fullmatch(str(uid or "")):
        raise Fail(400, "a file sent here is named by 32 hex characters")
    return os.path.join(imagepaths.IMAGES_ROOT, UPLOAD + uid)


def _upload_file(uid):
    return os.path.join(_upload_dir(uid), "project.gns3project")


def _sweep(keep=None, now=time.time):
    """Uploads left by a page that went away, a day later; never the one the run in progress reads, nor `keep`."""
    try:
        names = os.listdir(imagepaths.IMAGES_ROOT)
    except OSError:
        return
    for n in names:
        if n.startswith(UPLOAD) and n[len(UPLOAD):] not in (RUN.get("upload"), keep):
            p = os.path.join(imagepaths.IMAGES_ROOT, n)
            try:
                if now() - os.stat(p).st_mtime > UPLOAD_AGE:
                    shutil.rmtree(p, True)
            except OSError:
                pass


def _mark():
    return os.path.join(core.DATA, "movein-run.json")      # a run in progress, for the next start of the service


def argv_of(src, bring=False):
    """A source (the page's words) -> (the importer's arguments, its environment additions). Every value is checked here:
    an address that is not http(s), a path that is not absolute or not there, a word with a control character."""
    if not isinstance(src, dict):
        raise Fail(400, "say where the lab comes from")
    args, env = [], {}
    if src.get("server"):
        url = str(src["server"]).strip()
        if not _URL.fullmatch(url):
            raise Fail(400, "a GNS3 server's address looks like http://192.168.1.10:3080")
        args += ["--server", url.rstrip("/")]
        user = str(src.get("user") or "").strip()
        if user:
            if not _WORD.fullmatch(user):
                raise Fail(400, "bad user name")
            args += ["--user", user]
            env["GNS3_PASSWORD"] = str(src.get("password") or "")
        if src.get("project"):
            if not _WORD.fullmatch(str(src["project"])):
                raise Fail(400, "bad project name")
            args += ["--project", str(src["project"])]
        elif bring:
            raise Fail(400, "choose the project to bring")
    elif src.get("upload"):
        f = _upload_file(src["upload"])
        if not os.path.isfile(f):
            raise Fail(404, "that file is no longer here: send it again")
        args.append(f)
    elif src.get("path"):
        p = os.path.normpath(str(src["path"]).strip())
        if not os.path.isabs(p) or "\0" in p:
            raise Fail(400, "give the full path of a project folder, a .gns3project or a containerlab topology on this server")
        if not os.path.exists(p):
            raise Fail(404, f"{p} is not on this server")
        args.append(p)
    else:
        raise Fail(400, "say where the lab comes from: a GNS3 server, a file, or a path on this server")
    if bring:
        name = str(src.get("name") or "").strip()
        if name:
            if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 ._-]{0,99}", name):
                raise Fail(400, "a lab name is letters, digits, spaces, dots, dashes and underscores")
            args += ["--name", name]
        args.append("--do")
    return args, env


def _ended(code, kind, result, lines, stopping):
    """-> the run's error sentence ("" when it went well)."""
    if code == 0 or (isinstance(result, dict) and kind == "bring" and result.get("lab")):
        return ""
    if code == -signal.SIGTERM and stopping:
        return "stopped: nothing it made was kept"
    if code < 0:                                                          # not our stop: the system's (out of memory, a kill)
        return f"the importer was killed (signal {-code}): what it made may still be on the disk until the next run"
    last = [l for l in lines if l.startswith("not imported:")] or lines[-1:]
    return (last[-1] if last else f"the importer ended with code {code}").removeprefix("not imported: ")


def _watch(proc, kind, upload):
    result, error = None, "the run's watcher failed: run it again"
    try:
        def lines():
            for raw in proc.stderr:
                t = raw.decode("utf-8", "replace").rstrip()
                if t:
                    RUN["lines"].append(t)
        reader = threading.Thread(target=lines, daemon=True)
        reader.start()
        out = proc.stdout.read()
        code = proc.wait()
        reader.join(10)
        try:
            result = json.loads(out.decode("utf-8", "replace") or "null")
        except ValueError:
            result = None
        result = result if isinstance(result, dict) else None
        error = _ended(code, kind, result, list(RUN["lines"]), RUN["stopping"])
        if result and str(result.get("lab") or "").startswith(core.LABS + "/"):
            result["open"] = result["lab"][len(core.LABS):]               # the lab's path in twinax, to open it
        if kind == "bring" and upload and not error:
            shutil.rmtree(_upload_dir(upload), True)                     # brought: the sent file has done its job
    finally:                                                              # whatever happened, the next run is never refused
        with _lock:                                                       # the mark goes under the lock: a new run's stays
            try:
                os.remove(_mark())
            except OSError:
                pass
            RUN.update(proc=None, result=result, error=error)


def start(kind, src):
    args, env = argv_of(src, bring=kind == "bring")
    _sweep(keep=src.get("upload"))
    with _lock:
        if RUN["proc"]:
            raise Fail(409, f"a {RUN['kind']} is running: wait for it or stop it")
        proc = subprocess.Popen([sys.executable, "-m", "movein.gns3lab", *args], cwd=HERE, stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, env={**os.environ, **env})
        RUN.update(proc=proc, kind=kind, result=None, error="", started=int(time.time()), upload=src.get("upload") or None,
                   source={k: str(src[k]) for k in SOURCE if src.get(k)}, stopping=False)
        RUN["lines"].clear()
        try:
            with open(_mark(), "w") as f:
                json.dump({"kind": kind, "started": RUN["started"], "pid": proc.pid}, f)
        except OSError:
            pass                                                          # only the word after a restart is lost
    threading.Thread(target=_watch, args=(proc, kind, src.get("upload")), daemon=True).start()
    return state()


def state():
    with _lock:
        return {"running": bool(RUN["proc"]), "kind": RUN["kind"], "started": RUN["started"], "lines": list(RUN["lines"]),
                "result": RUN["result"], "error": RUN["error"], "upload": RUN["upload"], "source": RUN["source"]}


def stop():
    with _lock:
        proc = RUN["proc"]
        RUN["stopping"] = bool(proc)
    if proc:
        proc.terminate()                                                  # the importer's own stop: what it made goes
    return state()


def stop_for_exit(seconds=20):
    """The service is stopping (twinax.py): the importer gets its own stop and is waited for, so what it made is taken
    away before systemd kills what is left (KillMode=mixed)."""
    with _lock:
        proc = RUN["proc"]
    if proc:
        stop()
        try:
            proc.wait(seconds)
        except subprocess.TimeoutExpired:
            pass


def after_restart(delay=65):
    """At the service's start only (twinax.py; never at import: a test run on the server would stop a live import): a run
    the last stop cut (its mark is still there) is said; then, in a thread `delay` s later (a cut run's staging is skipped
    for 60 s after its last write, and gigabytes are never removed before the service answers), what runs left is swept."""
    if delay:
        threading.Thread(target=_swept_later, args=(delay,), daemon=True, name="movein-sweep").start()
    else:
        _swept_later(0)
    try:
        with open(_mark()) as f:
            mark = json.load(f)
        os.remove(_mark())
    except (OSError, ValueError):
        return
    try:                                                                  # still ending (never under systemd): it stops itself
        with open(f"/proc/{int(mark['pid'])}/cmdline", "rb") as f:
            if b"movein.gns3lab" in f.read():
                os.kill(int(mark["pid"]), signal.SIGTERM)
    except (OSError, ValueError, TypeError, KeyError):
        pass
    with _lock:
        RUN.update(kind=str(mark.get("kind") or "") if isinstance(mark, dict) else "", error=CUT)


def _swept_later(delay):
    time.sleep(delay)
    try:
        _sweep()                                                          # uploads nobody brought, even with no new upload
        from movein import gns3lab
        gns3lab.leftovers(imagepaths.IMAGES_ROOT, imagepaths.AGENT_LABS)
    except Exception as e:
        print(f"move-in leftovers not swept: {e}", flush=True)


def upload(body):
    if not isinstance(body, dict):
        raise Fail(400, "send {id, offset, data}")
    uid = str(body.get("id") or uuid.uuid4().hex)
    try:
        chunk, offset = base64.b64decode(body.get("data") or "", validate=True), int(body.get("offset", -1))
    except (ValueError, TypeError):
        raise Fail(400, "data must be base64 and offset a number")
    if len(chunk) > CHUNK_MAX:
        raise Fail(413, "a piece larger than 8 MiB")
    d = _upload_dir(uid)
    if offset == 0 and not body.get("id"):
        _sweep()
        os.makedirs(d, mode=0o700)
    f = _upload_file(uid)
    if not os.path.isdir(d):
        raise Fail(404, "that file is no longer here: send it again")
    if shutil.disk_usage(d).free - len(chunk) < KEEP_FREE:
        shutil.rmtree(d, True)
        raise Fail(507, "the image disk is too full for this file: free some room and send it again")
    try:
        with _piece_lock:
            return {"id": uid, "received": onewriter.put_piece(f, offset, chunk)}
    except onewriter.Elsewhere as e:
        raise Fail(409, f"expected offset {e.have}")


def upload_cancel(body):
    if not isinstance(body, dict):
        raise Fail(400, "send {id}")
    with _lock:
        if RUN["proc"] and RUN["upload"] == body.get("id"):
            raise Fail(409, "the file is being read: stop the run first")
    shutil.rmtree(_upload_dir(body.get("id")), True)
    return {"ok": True}


def _admin(fn):
    def route(c):
        core.need_admin(c.user)
        return fn(c)
    return route


R = core.EXTRA_ROUTES
R[("GET", "/admin/movein")] = _admin(lambda c: state())
R[("POST", "/admin/movein/list")] = _admin(lambda c: start("list", c.body))
R[("POST", "/admin/movein/bring")] = _admin(lambda c: start("bring", c.body))
R[("POST", "/admin/movein/stop")] = _admin(lambda c: stop())
R[("POST", "/admin/movein/upload")] = _admin(lambda c: upload(c.body))
R[("POST", "/admin/movein/upload/cancel")] = _admin(lambda c: upload_cancel(c.body))
