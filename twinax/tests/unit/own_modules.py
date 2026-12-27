"""Modules of its own for a test file that needs the real core: the other files of the run put stand-ins in its place, and
a real one left behind made theirs fail (or the other way round), depending on the files' names.

    OWN = own_modules.Own()                              # before its imports of the product and of other test files
    ...imports...
    setUpModule, tearDownModule = OWN.done()             # after them: its modules are in place while its tests run, only then
"""
import os, sys

TOP = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
KEEP = ("own_modules", "test_000_tmp", "__main__")


def _product(name, m):
    if name in KEEP or name.partition(".")[0] in KEEP:
        return False
    f = getattr(m, "__file__", None)
    if f is None:                                        # a stand-in (types.ModuleType) or a package without a file
        return os.path.exists(os.path.join(TOP, name.partition(".")[0] + ".py")) or os.path.exists(os.path.join(TOP, "agent", name.partition(".")[0] + ".py"))
    return os.path.abspath(f).startswith(TOP + os.sep)


class Own:
    def __init__(self, me=None):
        self.me = me or sys._getframe(1).f_globals["__name__"]       # the file being loaded stays where it is
        self.mine, self.theirs = {}, self._take()

    def _take(self):
        got = {n: m for n, m in list(sys.modules.items()) if n != self.me and _product(n, m)}
        for n in got:
            del sys.modules[n]
        return got

    def _leave(self):
        self.mine = self._take()                         # with what its tests imported meanwhile
        sys.modules.update(self.theirs)

    def _enter(self):
        self.theirs = self._take()
        sys.modules.update(self.mine)

    def done(self):
        self._leave()
        return self._enter, self._leave
