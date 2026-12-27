"""One-time console tickets and console sharing. Memory only: a restart forgets every ticket and share.

A console ticket is a random 32-byte token bound to (user, lab, node), valid 30 s, single use.
A share ticket is the same idea for ONE other user: it lets them join the owner's open console (same session)
read-only or read-write; it is valid `minutes` (5/15/60) and their access ends at the same moment. The owner
can revoke at any time. Every share, join and revoke goes to `record` (wired to events.py by term.py).
"""
import secrets, threading, time

TICKET_TTL = 30
SHARE_MINUTES = (5, 15, 60)
LIVE = ("pending", "joined")      # states of a share that still gives access


class TicketError(Exception):
    def __init__(self, code, msg):
        super().__init__(msg)
        self.code, self.msg = code, msg


class Hub:
    def __init__(self, record=None):
        self.lock = threading.Lock()
        self.tickets = {}      # token -> {user, lab, node, expires}
        self.shares = {}       # share id -> share dict (see share())
        self.by_ticket = {}    # share ticket -> share id
        self.record = record or (lambda *a, **k: None)

    # ------------------------------------------------------------ own console
    def issue(self, user, lab, node):
        token = secrets.token_urlsafe(32)
        with self.lock:
            now = time.time()
            for t in [t for t, v in self.tickets.items() if v["expires"] <= now]:
                del self.tickets[t]
            self.tickets[token] = {"user": user, "lab": lab, "node": str(node), "expires": now + TICKET_TTL}
        return token

    def redeem(self, token, user, lab, node):
        """Use up a console ticket; raises TicketError unless it is unused, fresh and bound to exactly this user, lab and node."""
        with self.lock:
            t = self.tickets.get(token)
            if not t or t["expires"] <= time.time():
                self.tickets.pop(token, None)
                raise TicketError(403, "ticket is invalid, used or expired")
            if (t["user"], t["lab"], t["node"]) != (user, lab, str(node)):
                raise TicketError(403, "ticket belongs to another user, lab or device")
            del self.tickets[token]

    # ------------------------------------------------------------ sharing
    def share(self, owner, lab, node, mode, name, to, minutes, write, existing_users, lab_id=""):
        if minutes not in SHARE_MINUTES:
            raise TicketError(400, "share for 5, 15 or 60 minutes")
        if to == owner:
            raise TicketError(400, "pick another user")
        if to not in existing_users:
            raise TicketError(404, "no such user")
        now = time.time()
        s = {"id": secrets.token_hex(6), "ticket": secrets.token_urlsafe(32), "owner": owner, "to": to, "lab": lab, "lab_id": lab_id,
             "node": str(node), "mode": mode, "name": str(name)[:40], "write": bool(write), "created": now,
             "expires": now + minutes * 60, "state": "pending", "kick": None}
        with self.lock:
            for old in self.shares.values():      # a new share to the same person replaces the old one
                if old["state"] in LIVE and (old["owner"], old["to"], old["lab_id"], old["node"], old["mode"]) == (owner, to, lab_id, str(node), mode):
                    self._end(old, "revoked")
            self.shares[s["id"]] = s
            self.by_ticket[s["ticket"]] = s["id"]
        self.record(lab, owner, "console.share", node, {"to": to, "mode": mode, "minutes": minutes, "write": s["write"], "share": s["id"]})
        return s

    def join(self, token, user):
        """Use up a share ticket for `user`; returns the share, now 'joined'."""
        with self.lock:
            s = self.shares.get(self.by_ticket.get(token))
            if not s or s["state"] != "pending" or s["expires"] <= time.time():
                raise TicketError(403, "share is invalid, used, revoked or expired")
            if s["to"] != user:
                raise TicketError(403, "this share is for another user")
            s["state"] = "joined"
            s["joined"] = time.time()
        self.record(s["lab"], user, "console.join", s["node"], {"owner": s["owner"], "mode": s["mode"], "write": s["write"], "share": s["id"]})
        return s

    def revoke(self, owner, share_id):
        with self.lock:
            s = self.shares.get(share_id)
            if not s or s["owner"] != owner or s["state"] not in LIVE:
                raise TicketError(404, "no such active share")
            kick = self._end(s, "revoked")
        self.record(s["lab"], owner, "console.revoke", s["node"], {"to": s["to"], "mode": s["mode"], "share": s["id"]})
        if kick:
            kick()
        return s

    def leave(self, s, state="left"):
        """The viewer's connection ended (or the owner's console closed)."""
        with self.lock:
            if s["state"] in LIVE:
                self._end(s, state)

    def end_session(self, owner, lab_id, node, mode):
        """The owner's console closed: its shares are over."""
        with self.lock:
            kicks = [self._end(s, "ended") for s in self.shares.values()
                     if s["state"] in LIVE and (s["owner"], s["lab_id"], s["node"], s["mode"]) == (owner, lab_id, str(node), mode)]
        for k in kicks:
            if k:
                k()

    def _end(self, s, state):
        s["state"] = state
        self.by_ticket.pop(s["ticket"], None)
        return s["kick"]

    def _expire(self):
        now = time.time()
        for s in self.shares.values():
            if s["state"] in LIVE and s["expires"] <= now:
                self._end(s, "expired")

    def mine(self, owner):
        """Shares the owner gave that still work: who is watching (joined) and who has not joined yet."""
        with self.lock:
            self._expire()
            return [view(s) for s in self.shares.values() if s["owner"] == owner and s["state"] in LIVE]

    def incoming(self, user):
        """Shares offered to `user` that they have not joined yet, with the ticket to join (only they get it)."""
        with self.lock:
            self._expire()
            return [{**view(s), "ticket": s["ticket"]} for s in self.shares.values() if s["to"] == user and s["state"] == "pending"]


def view(s):
    return {k: s[k] for k in ("id", "owner", "to", "node", "mode", "name", "write", "expires", "state")}


hub = Hub()
