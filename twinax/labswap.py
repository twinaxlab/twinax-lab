"""The lab tree's swap during a restore (backup.restore) and its repair at the next start (core.make_folders).

A restore moves the live tree to `<labs>.restore-old`, then the backup's tree to `<labs>`. A cut between the two renames
(power cut, kill) leaves the tree only as `<labs>.restore-old`; the service's start then made an empty `<labs>` and the
next restore deleted the real tree (full review 12-06, review of the fixes D1). The swap leaves a mark beside the tree
while it runs; whoever comes next puts the tree back."""
import contextlib, errno, os, secrets, shutil
import durable                  # its renames reach the disk whole, also run on its own (LF-12)
import labpath


def _here(labs):
    """The lab tree's own path: a link to another disk is followed, its folder there is the one renamed."""
    return os.path.realpath(labs)


def old_of(labs):
    return _here(labs) + ".restore-old"


def mark_of(labs):
    return _here(labs) + ".restore-swapping"


def journal_of(labs):
    """A restore's note, kept until its data phase ends (backup.resume finishes a cut one at the next start)."""
    return _here(labs) + ".restore-journal"


def put_back(labs, say=print):
    """A cut swap's tree back in place, before anything makes an empty tree there. An empty tree beside it counts as
    missing only while the swap's mark is there (a restore of a backup with no labs is never undone). -> True when put back."""
    labs = _here(labs)
    old, mark = old_of(labs), mark_of(labs)
    swapping = os.path.exists(mark)
    try:
        with open(mark) as f:
            staged = f.read().strip()
    except OSError:
        staged = ""
    if swapping and staged.startswith("/") and not os.path.lexists(staged):
        # the staged tree it names was renamed into place: the swap finished (an empty backup tree included), only the
        # mark was left. One decision with the restore's own resume, never an undo of a finished swap (12-09, C7)
        with contextlib.suppress(OSError):
            os.remove(mark)
        return False
    try:
        if os.path.isdir(old) and not os.path.islink(old):
            empty_here = swapping and os.path.isdir(labs) and not os.listdir(labs) and os.listdir(old)
            if not os.path.lexists(labs) or empty_here:
                if os.path.lexists(labs):
                    os.rmdir(labs)                     # empty: nothing in it is lost
                durable.moved(old, labs)
                say(f"labs: {labs} was missing after a cut restore: put back from {old}")
                with contextlib.suppress(OSError):
                    os.remove(mark)
                return True
        if swapping and os.path.isdir(labs) and os.listdir(labs):
            os.remove(mark)                            # the swap had finished: only its mark was left
    except OSError as e:
        say(f"labs: a cut restore's tree could not be put back ({e}): it is in {old}")
    return False


LAB_FILES = (".unl", ".yaml")


def remove_folder(d, allowed=()):
    """Removes lab folder `d` unless it holds a lab other than `allowed` (paths inside it, without .unl/.yaml) or a part
    that cannot be read. Looked at first: a folder with labs is refused untouched (set aside, a lab's delayed save found
    its folder gone and dropped its edits: recheck F3). One found empty is set aside by one rename and looked at again,
    so nothing created into it meanwhile goes with it (final review 12-09, C23). -> None when removed, else why it stays."""
    d = d.rstrip("/")
    why = _other_labs(d, allowed)
    if why:
        return why
    parent, name = os.path.split(d)
    tag = secrets.token_hex(4)
    aside = os.path.join(parent, f".{name}.deleting-{tag}")
    os.rename(d, aside)
    why = _other_labs(aside, allowed)
    if why:
        return why + _put_back(aside, d, os.path.join(parent, f"{name}-kept-{tag}"))
    shutil.rmtree(aside)
    return None


def _other_labs(d, allowed):
    """Why folder `d` may not go: a lab in it other than `allowed`, or a part that cannot be read. None = it may."""
    def unreadable(e):
        raise e
    try:
        files = [os.path.relpath(os.path.join(r, f), d) for r, _, fs in os.walk(d, onerror=unreadable) for f in fs]
    except OSError as e:
        return str(e)
    extra = sorted({os.path.splitext(f)[0] for f in files if f.endswith(LAB_FILES)} - set(allowed))
    if extra:
        return f"it still has labs ({', '.join(extra[:3])}); move its labs or put them in the trash first"
    # anything else somebody put there: rmtree took it for good, without a word (Duet B-416)
    other = sorted(f for f in files if not f.endswith(LAB_FILES) and not labpath.TEMP.fullmatch(os.path.basename(f)))
    return f"it still has files that are not labs ({', '.join(other[:3])}{' and more' if len(other) > 3 else ''})" if other else None


def _put_back(aside, d, keep):
    """A refused delete puts the folder back. A folder of that name made meanwhile (an import, a new folder) takes its
    entries; what it cannot take stays under a visible name, never in the hidden one the lab list skips (recheck F3).
    -> "" or the sentence that says where its files are."""
    try:
        os.rename(aside, d)
        return ""
    except OSError:
        pass
    for e in sorted(os.listdir(aside)):
        if not os.path.lexists(os.path.join(d, e)):
            try:
                os.rename(os.path.join(aside, e), os.path.join(d, e))
            except OSError:
                pass
    try:
        os.rmdir(aside)
        return ""
    except OSError:
        os.rename(aside, keep)
        return f"; a folder of that name was made meanwhile: what did not fit in it is in {os.path.basename(keep)}"


def move_tree(old, new, say=print, now=None, link=True, what="labs"):
    """The labs move from the folder an earlier release kept them in (install.sh names it) to twinax's own, once,
    with a restore's set-aside tree (old_of), before the new code runs (install.sh; Part 8 step 3). Same filesystem: one
    rename each; else a copy under a temporary name, the old tree renamed aside (never deleted), the copy renamed in.
    The old path is then a link to the new one for one release (link=False: no link, for the server's data and backups
    in Part 8 step 4, whose old folder the old package's removal empties). Nothing is changed while a cut restore is
    still marked or when both places hold a tree: the install stops there and the release that runs keeps its data. Each
    step is a rename, so a cut run is finished by the next one. -> None when done (or nothing to move), else why it was
    refused."""
    import time
    old, new = old.rstrip("/"), new.rstrip("/")
    if os.path.islink(old):
        return None                                            # moved before
    if os.path.exists(mark_of(old)):                           # only a restore's swap leaves the mark: its tree back first, as a
        put_back(old, say=say)                                 # start would (without it, labs gone and .restore-old there is a
                                                               # move cut between its two renames: never undone, review 3)
    if os.path.exists(mark_of(old)) or os.path.exists(journal_of(old)):    # the journal: its data phase was cut (review 4)
        return f"a restore of {old} is still being finished: start the service once, then install again"
    pairs = [(old, new), (old_of(old), old_of(new))]
    for src, dst in pairs:                                     # every conflict is found before anything moves
        if os.path.lexists(src) and os.path.lexists(dst) and not (os.path.isdir(dst) and not os.listdir(dst)):
            return f"both {src} and {dst} hold {what}: nothing was moved"
    stamp = time.strftime("%Y%m%d%H%M%S", time.localtime(now))
    for src, dst in pairs:
        part = dst + ".part"
        if not os.path.lexists(src):
            if os.path.isdir(part) and not os.path.lexists(dst):
                os.rename(part, dst)                           # a cut copy whose source was already set aside
            continue
        os.makedirs(os.path.dirname(dst), exist_ok=True)       # only when something moves (nothing there: nothing made)
        if os.path.isdir(dst):
            os.rmdir(dst)                                      # empty (checked above): nothing in it is lost
        same = os.stat(src).st_dev == os.stat(os.path.dirname(dst)).st_dev
        if same:
            try:
                os.rename(src, dst)
            except OSError as e:
                if e.errno != errno.EXDEV:                     # one filesystem under two mounts (a bind mount): copied
                    raise
                same = False
            else:
                if not link:
                    say(f"{what}: moved to {dst}")
        if not same:
            shutil.rmtree(part, ignore_errors=True)            # a copy cut before its end is made again
            shutil.copytree(src, part, symlinks=True)
            os.rename(src, f"{src}.moved-{stamp}")             # kept: the install says where
            os.rename(part, dst)
            say(f"{what}: {src} copied to {dst}; the original is kept as {src}.moved-{stamp}")
    if link and not os.path.lexists(old) and os.path.isdir(os.path.dirname(old)) and os.path.isdir(new):
        os.symlink(new, old)                                   # tools and old paths in records still reach the labs
        say(f"labs: moved to {new} ({old} links there for one release)")
    return None


if __name__ == "__main__":         # install.sh: python3 labswap.py --move <old> <new>
    import sys
    if sys.argv[1:2] == ["--move"] and len(sys.argv) == 4:
        why = move_tree(sys.argv[2], sys.argv[3])
    else:
        sys.exit("usage: labswap.py --move <old labs> <new labs>")
    if why:
        print(f"labs not moved: {why}", file=sys.stderr)
    sys.exit(1 if why else 0)
