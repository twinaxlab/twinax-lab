"""Labs of the older file format (`.unl`, and only those) become twinax's own (`<name>.yaml`), one by one and never with a loss.

A lab is written as YAML, read back and compared with the original; only then the original moves out of the labs folder,
to <data>/labs-unl at the same place, where it stays. Run at the service's start, after a restore, and whenever a `.unl` is
met in the labs folder (copied there by hand, brought by a move from an old server). Cut at any point it is finished by the
next run: while both files are there, they are compared again. A lab that cannot be carried stays where it is and is named
with the reason (left()); nothing else waits for it.

Undo, for going back to a twinax that reads only `.unl` (the service stopped): `python3 labconvert.py --back <labs folder>
<data folder>` writes each lab as it is NOW as `.unl`, moves its YAML to `<labs>.yaml-kept`, puts the old ending back in what
the service noted about those labs (the lab an account has open, where a trashed lab came from, timers), and gives each save
point its lab as `.unl` too. Go back, the update's own way back and deploy.py's rollback all run it (stores.py, "labs").
A backup made since holds YAML labs: restore it before going back, or run this again after."""
import contextlib
import copy
import glob
import json
import logging
import os
import shutil
import sys
import threading
import uuid

import durable
import labpath
import labstore
import onewriter
import unl

log = logging.getLogger("engine")
_lock = threading.RLock()
_left = {}                      # .unl file -> (its stamp and its neighbour's, why it was left): looked at again only once one
                                # of the two changed; a stamp of None (a full disk, a refused write): at every sweep


def _stamp(p):
    """Of a `.unl` and of the new file's place beside it."""
    st, out = os.stat(p), None
    with contextlib.suppress(OSError):
        to = os.lstat(p[:-len(labpath.OLD)] + labpath.END)
        out = to.st_mtime_ns, to.st_size
    return st.st_mtime_ns, st.st_size, out


def _walk(root, end):
    for d, _, files in os.walk(root):
        for f in sorted(files):
            if f.endswith(end) and not f.startswith(".") and len(f) > len(end):
                yield os.path.join(d, f)


def _own_like(path, model):
    with contextlib.suppress(OSError):
        st = os.stat(model)
        if os.getuid() == 0:
            os.chown(path, st.st_uid, st.st_gid)


def _aside(src, dst):
    """Move src to dst, or to dst with the next free number: never over a file that is there. Over two filesystems it is
    copied whole first, and src goes last."""
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    base, ext = os.path.splitext(dst)
    tmp = os.path.join(os.path.dirname(dst), f".{uuid.uuid4().hex}.tmp")
    try:
        shutil.copy2(src, tmp)
        with open(tmp, "rb") as f:
            os.fsync(f.fileno())
        for n in range(1, 100000):
            to = dst if n == 1 else f"{base}-{n}{ext}"
            try:
                os.link(tmp, to)
            except FileExistsError:
                with open(to, "rb") as a, open(src, "rb") as b:
                    if a.read() != b.read():
                        continue                               # (the very same file: a run cut before src went)
            durable._named(to)                                 # its name is on the disk before the old one goes
            os.remove(src)
            return to
        raise OSError(f"no free name for {dst}")
    finally:
        with contextlib.suppress(OSError):
            os.remove(tmp)


def _out_of_the_way(src, dst):
    """_aside; or, when that fails, kept beside under a dot name no lister takes: never left under its own. Both files of one
    lab there, and once the lab is edited, renamed or trashed the next sweep would bring the other one back."""
    try:
        return _aside(src, dst)
    except Exception as e:
        to = os.path.join(os.path.dirname(src), f".{os.path.basename(src)}.kept-{uuid.uuid4().hex[:8]}")
        os.rename(src, to)
        log.warning("%s could not be moved to %s (%s) and is kept as %s", src, dst, e, to)
        return to


def one(src, root, kept):
    """One `.unl` -> the lab's new file. Raises ValueError with the sentence that says why it stays as it is."""
    dst = src[:-len(labpath.OLD)] + labpath.END
    try:
        was = labstore.read(src)
    except ValueError as e:
        raise ValueError(f"it cannot be read as a lab: {str(e).removeprefix(src + ': ')}") from None
    if os.path.lexists(dst):
        try:
            now = None if labpath.foreign(dst) else labstore.read(dst)
        except (ValueError, OSError):
            now = None
        if now is None or now.tree.getroot().get("id") != was.tree.getroot().get("id"):
            raise ValueError(f"another file called {os.path.basename(dst)} is beside it: rename one of the two")
        same = not labstore.lost_between(was.tree, now.tree)
        if not same and os.stat(src).st_mtime_ns > os.stat(dst).st_mtime_ns:     # each takes the other's date when it is made, so
            log.warning("lab %s: %s was edited after it, and is the lab; the other is kept in %s", dst, os.path.basename(src), kept)
            _out_of_the_way(dst, os.path.join(kept, os.path.relpath(dst, root)))      # a newer one was edited since (a way
            return one(src, root, kept)                                               # back that was cut between its two steps)
        if not same:                                           # edited since it was converted: the lab is what it is now
            log.warning("lab %s: the older file %s differs from it and is kept in %s", dst, os.path.basename(src), kept)
    else:
        try:
            lost = labstore.convert_unl(src, dst)
        except FileExistsError:                                # made in this instant by someone else: compared next time
            raise OSError("it was being written by someone else") from None
        if lost:
            os.remove(dst)
            raise ValueError("not all of it can be carried over: " + ", ".join(lost[:3]))
        same = True
    if same:                                                   # (also after a cut between the write and this)
        _own_like(dst, src)
        st = os.stat(src)
        os.utime(dst, ns=(st.st_atime_ns, st.st_mtime_ns))     # the lab was not edited: its date stays, and no automatic commit
    durable._named(dst)
    _out_of_the_way(src, os.path.join(kept, os.path.relpath(src, root)))
    return dst


def sweep(root, kept):
    """Every `.unl` under the labs folder. -> [new files]. Never raises for one lab: see left()."""
    made = []
    with _lock:
        for p in [p for p in _left if not os.path.exists(p)]:
            del _left[p]
        for src in list(_walk(root, labpath.OLD)):
            try:
                key = None
                key = _stamp(src)
                if _left.get(src, (None,))[0] == key:
                    continue
                made.append(one(src, root, kept))
                _left.pop(src, None)
            except FileNotFoundError:
                continue                                       # gone meanwhile
            except Exception as e:
                why = str(e) if isinstance(e, ValueError) else (getattr(e, "strerror", None) or str(e) or type(e).__name__)
                # always named, so it is listed and its devices are still a lab's (a lab nobody knows has them stopped);
                # what is not the file's own fault may pass: no stamp, tried again
                if _left.get(src, (None, None))[1] != why:     # (tried again at each listing: said once)
                    log.error("lab %s stays in the older format: %s", src, why)
                _left[src] = (key if isinstance(e, ValueError) else None, why)
    if made:
        log.info("%d lab(s) now in twinax's own format; the older files are in %s", len(made), kept)
    return made


def left(path=None):
    """{file: why} of the labs that stay in the older format; or the reason of one."""
    with _lock:
        return {p: w for p, (_, w) in _left.items()} if path is None else (_left.get(path) or (None, None))[1]


def _notes_back(data, labs):
    """The addresses of these labs (`/folder/name.yaml`) in the service's own records, with the older ending; where a trashed
    lab came from is an address too, of a lab that is not there now. -> [why one file was not written]: it stops no other."""
    stay = []
    def old(x, every=False):
        if isinstance(x, dict):
            return {old(k, every): old(v, every) for k, v in x.items()}
        if isinstance(x, list):
            return [old(v, every) for v in x]
        return labpath.api(x) if isinstance(x, str) and (x in labs or every) else x
    for p in glob.glob(os.path.join(data, "*.json")) + glob.glob(os.path.join(data, "labs", "*.json")):
        try:
            with open(p, encoding="utf-8") as f:
                was = json.load(f)
        except (OSError, ValueError):
            continue
        try:
            now = old(was, os.path.basename(p) == "trash-origins.json")
            if now != was:
                durable.write(p, json.dumps(now))
        except Exception as e:
            stay.append(f"the notes in {p}: {str(e) or type(e).__name__}")
    return stay


def _as_old(lab):
    """The lab as the older format can hold it: a line end is \\n there, and what XML has no place for is U+FFFD (unl.dump)."""
    lab.tree = copy.deepcopy(lab.tree)
    old = lambda v: unl.NOT_XML.sub("\ufffd", v.replace("\r\n", "\n").replace("\r", "\n")) if v else v
    for e in lab.tree.iter():
        e.text, e.tail = old(e.text), old(e.tail)
        for k, v in e.attrib.items():
            e.set(k, unl.NOT_XML.sub("\ufffd", v))
    return lab


def _put_old(lab, src, dst):
    """`lab`, read from src, as the `.unl` file dst; gone again, with a ValueError, when it does not read back whole."""
    try:
        labstore.export_unl(lab, dst)
        if labstore.lost_between(lab.tree, labstore.read(dst).tree):
            raise ValueError("it does not come back whole")
        _own_like(dst, src)
        st = os.stat(src)
        os.utime(dst, ns=(st.st_atime_ns, st.st_mtime_ns))
    except Exception:
        with contextlib.suppress(OSError):
            os.remove(dst)
        raise


def back(root, data=None):
    """The undo: every lab as it is now becomes `<name>.unl` again. -> (how many, [why one stays YAML]); one lab that does not
    come back whole stops none of the others."""
    aside = root.rstrip("/") + ".yaml-kept"
    done, stay = set(), []
    for src in list(_walk(root, labpath.END)):
        if labpath.foreign(src):
            continue
        dst = src[:-len(labpath.END)] + labpath.OLD
        try:
            lab = _as_old(labstore.read(src))
            if os.path.lexists(dst):
                if labstore.lost_between(lab.tree, labstore.read(dst).tree):
                    raise ValueError(f"{os.path.basename(dst)} is beside it and is not the same lab: move one of them away")
            else:
                _put_old(lab, src, dst)
            _out_of_the_way(src, os.path.join(aside, os.path.relpath(src, root)))
            done.add("/" + os.path.relpath(src, root))
        except Exception as e:
            stay.append(f"{src}: {str(e).removeprefix(src + ': ') or type(e).__name__}")
    if data:                                                   # every lab brought back, by this run or by one cut before its end
        stay += _notes_back(data, done | {"/" + os.path.relpath(p, aside) for p in _walk(aside, labpath.END)})
        for src in glob.glob(os.path.join(glob.escape(data), "snapshots", "*", "points", "*", "lab.yaml")):
            dst = src[:-len(labpath.END)] + labpath.OLD
            try:
                if not os.path.lexists(dst):
                    _put_old(_as_old(labstore.read(src)), src, dst)
            except Exception as e:
                stay.append(f"the save point {src}: {str(e).removeprefix(src + ': ') or type(e).__name__}")
    return len(done), stay


if __name__ == "__main__":
    if len(sys.argv) != 4 or sys.argv[1] != "--back" or not all(os.path.isdir(d) for d in sys.argv[2:]):
        raise SystemExit("usage: labconvert.py --back <labs folder> <data folder>   (with the service stopped)")
    n, stay = back(*sys.argv[2:])
    print(f"{n} lab(s) back in the older format; their YAML files are in {sys.argv[2].rstrip('/')}.yaml-kept")
    if stay:
        raise SystemExit("\n".join([f"{len(stay)} stay as YAML, each with the reason:", *stay]))
