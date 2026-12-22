"""fixes15: a lab deleted and made again at the same path (every bench round) must never have its devices touched by a
verb of the lab that was there before. Live (server-1, 2026-11-29 13:36:40): the old lab's stop told the recorder to let
go of the new lab's console 5d57ebc7/17, 142 ms into its start. EVE's wrapper, which named the lab by its file, went in
Part 8; what stays is the recorder's own rule: the master never lets go of a console the agent attached."""
import os, sys, unittest

HERE = os.path.join(os.path.dirname(__file__), "..", "..")
sys.path.insert(0, HERE)
import conrecm

OLD = "8d472f26-80b2-42a1-8544-cbedb9b4ecc9"         # the lab the stop was asked for (deleted)
NEW = "5d57ebc7-0000-4000-8000-000000000017"         # the lab made again at the same path
TAG = "twinax-agent"                                    # what the agent's attachments carry (agent/launcher.py TAG)


class Recorder:
    """This machine's console recorder, as conrecd.call reaches it: what is attached, and every request in order."""
    def __init__(self):
        self.atts, self.asked = {}, []

    def __call__(self, req):
        self.asked.append(dict(req))
        op = req.get("op")
        if op == "list":
            return {"ok": True, "devices": [{"lab": l, "node": n, "tag": t, "connected": True, "age": 0} for (l, n), t in self.atts.items()]}
        if op in ("detach", "remove"):
            self.atts.pop((req["lab"], int(req["node"])), None)
        return {"ok": True}

    def let_go(self, lab):
        return [(r["op"], r["node"]) for r in self.asked if r.get("op") in ("detach", "remove") and r.get("lab") == lab]


class TheMasterNeverLetsGoOfTheAgentsConsole(unittest.TestCase):
    def test_detach_and_remove(self):
        rec = Recorder()
        rec.atts = {(NEW, 17): TAG, (NEW, 3): None}
        self.assertFalse(conrecm.detach(NEW, 17, call=rec))
        self.assertFalse(conrecm.remove(NEW, 17, call=rec))
        self.assertTrue(conrecm.detach(NEW, 3, call=rec))             # the master's own attachment: as before
        self.assertEqual(rec.let_go(NEW), [("detach", 3)])
        self.assertIn((NEW, 17), rec.atts)

    def test_the_tidy_asks_its_list_once(self):
        rec = Recorder()
        rec.atts = {(OLD, 4): None}
        rec_list = rec.__call__
        def call(req):
            r = rec_list(req)
            if req.get("op") == "list":
                for d in r["devices"]:
                    d.update(connected=False, age=conrecm.STALE_S + 1)
            return r
        self.assertEqual(conrecm.tidy(set(), set(), call=call), (1, 0))
        self.assertEqual([r["op"] for r in rec.asked], ["list", "detach"])


if __name__ == "__main__":
    unittest.main()
