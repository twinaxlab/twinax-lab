"""The machine-wide lock of movein/rawdb.py is under /run (root's): every test file that can reach it imports this, so the
tests use a lock of their own, set in this one place (review 12-11 round 4, item 2). Import it after sys.path is set."""
import atexit, os, shutil, tempfile

from movein import rawdb

_d = tempfile.mkdtemp()
atexit.register(shutil.rmtree, _d, True)              # nothing left after the run (review 12-11 round 5, item 3)
rawdb.LOCK = os.path.join(_d, "movein-db.lock")
