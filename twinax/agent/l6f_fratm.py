"""Frame Relay and ATM switching for twinax's built-in FR and ATM switch nodes (brief L6f). Pure functions and two small
state classes, no I/O: the runner (l6f_swrun.py) moves the frames, this decides what each frame becomes.

Written from the public standards, not from any other program's code:
  - Frame Relay address field: ITU-T Q.922 (two octets: DLCI 6 + 4 bits, C/R, FECN, BECN, DE, EA bits).
  - LMI, answered from the network side: ANSI T1.617 Annex D (DLCI 0, locking shift to codeset 5), ITU-T Q.933 Annex A
    (DLCI 0, IEs 0x51/0x53/0x57) and the "Cisco" (Gang of Four) LMI (DLCI 1023, protocol discriminator 0x09). A router set
    to autosense asks in each and keeps the first one answered; every one of them is answered in the form it was asked in.
  - ATM cell header (UNI): GFC 4, VPI 8, VCI 16, PT 3, CLP 1 bits, then the HEC: CRC-8 (x^8 + x^2 + x + 1) of the first
    four octets, XOR 0x55 (ITU-T I.432).

What a serial cable carries between two twinax devices is one frame (FR) or one cell (ATM) per datagram, the same as an
IOL or Dynamips serial port sends it, so nothing here adds or strips a header of its own."""
import time

# ---------------------------------------------------------------- Frame Relay
LMI_ANSI, LMI_Q933, LMI_CISCO = "ansi", "q933a", "cisco"
ENQUIRY, STATUS = 0x75, 0x7D
FULL, LINK_ONLY = 0x00, 0x01
ACTIVE_FOR_S = 60.0           # a PVC reads active while its other end was heard this recently (any frame, LMI or data)


def dlci_of(frame):
    """The DLCI of a frame's Q.922 address, or None when the frame is too short or its address is not two octets."""
    if len(frame) < 2 or frame[0] & 0x01 or not frame[1] & 0x01:
        return None
    return ((frame[0] >> 2) << 4) | (frame[1] >> 4)


def with_dlci(frame, dlci):
    """The frame with its DLCI replaced; C/R, FECN, BECN, DE and the EA bits are kept as they came."""
    d = int(dlci)
    return bytes([((d >> 4) << 2) | (frame[0] & 0x03), ((d & 0x0F) << 4) | (frame[1] & 0x0F)]) + bytes(frame[2:])


def address(dlci):
    """A two-octet Q.922 address for `dlci`, command/response 0, no congestion bits."""
    d = int(dlci)
    return bytes([(d >> 4) << 2, ((d & 0x0F) << 4) | 0x01])


def lmi_kind(frame):
    """Which LMI a frame is, from its DLCI and the octets after the address, or None for a data frame."""
    d = dlci_of(frame)
    if d == 1023 and len(frame) >= 6 and frame[2] == 0x03 and frame[3] == 0x09:
        return LMI_CISCO
    if d == 0 and len(frame) >= 7 and frame[2] == 0x03 and frame[3] == 0x08:
        return LMI_ANSI if frame[6] == 0x95 else LMI_Q933
    return None


def _ies(frame, kind):
    """{IE id: value bytes} of an LMI message (after the message type and, for ANSI, the locking shift)."""
    at = 6 + (1 if kind == LMI_ANSI else 0)
    out = {}
    while at + 2 <= len(frame):
        ie, n = frame[at], frame[at + 1]
        out.setdefault(ie, bytes(frame[at + 2:at + 2 + n]))
        at += 2 + n
    return out


IE = {LMI_ANSI: (0x01, 0x03, 0x07), LMI_CISCO: (0x01, 0x03, 0x07), LMI_Q933: (0x51, 0x53, 0x57)}   # report type, link integrity, PVC status


def parse_enquiry(frame):
    """-> {"kind", "report": FULL|LINK_ONLY, "send": the DTE's send sequence, "recv": its receive sequence}, or None when
    the frame is not a STATUS ENQUIRY of a known LMI."""
    kind = lmi_kind(frame)
    if kind is None or len(frame) < 6 or frame[4] != 0x00 or frame[5] != ENQUIRY:
        return None
    rep, link, _ = IE[kind]
    ies = _ies(frame, kind)
    if len(ies.get(rep, b"")) < 1 or len(ies.get(link, b"")) < 2:
        return None
    return {"kind": kind, "report": ies[rep][0], "send": ies[link][0], "recv": ies[link][1]}


def pvc_ie(kind, dlci, active, new=False):
    """One PVC status IE. ANSI and Q.933 Annex A: three octets (DLCI 6 + 4 bits with extension bits, then N/D/A bits).
    Cisco LMI: the DLCI as a plain 16-bit number (high octet first), a status octet without extension bit, then three
    octets of bandwidth (0: not given); the rule of Linux's hdlc_fr.c (fr_lmi_send, LMI_CISCO). Written the ANSI way, a
    router read DLCI 1712 for 102 and its PVC stayed DELETED (second pass 12-08, P-16)."""
    d = int(dlci)
    st = (0x08 if new else 0) | (0x02 if active else 0)
    if kind == LMI_CISCO:
        body = bytes([(d >> 8) & 0xFF, d & 0xFF, st]) + b"\x00\x00\x00"
    else:
        body = bytes([(d >> 4) & 0x3F, 0x80 | ((d & 0x0F) << 3), 0x80 | st])
    return bytes([IE[kind][2], len(body)]) + body


def status(kind, report, my_seq, their_seq, pvcs=()):
    """The network side's STATUS answer. `pvcs` = [(dlci, active, new)] (only in a full status report)."""
    head = (address(1023) + b"\x03\x09\x00" if kind == LMI_CISCO else address(0) + b"\x03\x08\x00") + bytes([STATUS])
    if kind == LMI_ANSI:
        head += b"\x95"
    rep, link, _ = IE[kind]
    body = bytes([rep, 1, report, link, 2, my_seq & 0xFF, their_seq & 0xFF])
    if report == FULL:
        body += b"".join(pvc_ie(kind, d, a, n) for d, a, n in pvcs)
    return head + body


def next_seq(n):
    """LMI sequence numbers run 1..255 and skip 0."""
    n = (int(n) + 1) % 256
    return n or 1


class FrSwitch:
    """The DLCI table of one Frame Relay switch and its LMI state per port.

    `pvcs` = [(port a, dlci a, port b, dlci b)]: one PVC each, both ways. A frame in on (port, dlci) goes out on the other
    end with the other end's DLCI. Ports are interface ids of the switch."""

    def __init__(self, pvcs, clock=time.monotonic, trunks=()):
        self.trunks = {int(p) for p in trunks}      # ports cabled to another switch
        self.route = {}
        for pa, da, pb, db in pvcs:
            self.route[(int(pa), int(da))] = (int(pb), int(db))
            self.route[(int(pb), int(db))] = (int(pa), int(da))
        self.clock = clock
        self.heard = {}                 # port -> when a frame last came in on it
        self.seq = {}                   # port -> this side's last send sequence
        self.told = {}                  # port -> DLCIs already reported to that port (the "new" bit is set once)
        self.kind = {}                  # port -> the LMI it was last asked in
        self.counts = {"in": 0, "out": 0, "dropped": 0, "lmi": 0}
        self.per_pvc = {}               # (port, dlci) -> frames switched in on it

    def dlcis_on(self, port):
        return sorted(d for (p, d) in self.route if p == int(port))

    def active(self, port, dlci):
        """A PVC is active while the port at its other end has been heard from recently. A port to another switch always is: a
        switch only answers, so that cable stays silent until a router sends, which waits for "active" (final audit A-03)."""
        far = self.route.get((int(port), int(dlci)))
        if far is None:
            return False
        at = self.heard.get(far[0])
        return far[0] in self.trunks or at is not None and self.clock() - at <= ACTIVE_FOR_S

    def frame_in(self, port, frame):
        """A frame came in on `port` -> [(out port, frame)] to send (an LMI answer goes back out of the same port)."""
        port = int(port)
        self.heard[port] = self.clock()
        self.counts["in"] += 1
        enq = parse_enquiry(frame)
        if enq is not None:
            self.counts["lmi"] += 1
            self.kind[port] = enq["kind"]
            my = self.seq[port] = next_seq(self.seq.get(port, 0))
            pvcs = []
            if enq["report"] == FULL:
                told = self.told.setdefault(port, set())
                for d in self.dlcis_on(port):
                    pvcs.append((d, self.active(port, d), d not in told))
                    told.add(d)
            return [(port, status(enq["kind"], enq["report"], my, enq["send"], pvcs))]
        if lmi_kind(frame) is not None:                 # another LMI message (an answer meant for a DTE): never switched
            self.counts["dropped"] += 1
            return []
        d = dlci_of(frame)
        to = self.route.get((port, d)) if d is not None else None
        if to is None:
            self.counts["dropped"] += 1
            return []
        self.per_pvc[(port, d)] = self.per_pvc.get((port, d), 0) + 1
        self.counts["out"] += 1
        return [(to[0], with_dlci(frame, to[1]))]


# ---------------------------------------------------------------- ATM
CELL = 53                     # a cell with its HEC; a 52-octet cell (no HEC) is switched as 52 octets
_CRC8 = []
for _i in range(256):
    _c = _i
    for _ in range(8):
        _c = ((_c << 1) ^ 0x07) & 0xFF if _c & 0x80 else (_c << 1) & 0xFF
    _CRC8.append(_c)


def hec(head4):
    """The header error control octet of the first four header octets (I.432: CRC-8, then XOR 0x55)."""
    c = 0
    for b in head4[:4]:
        c = _CRC8[c ^ b]
    return c ^ 0x55


def cell_ids(cell):
    """(vpi, vci) of a UNI cell, or None when it is shorter than a header."""
    if len(cell) < 4:
        return None
    return ((cell[0] & 0x0F) << 4) | (cell[1] >> 4), ((cell[1] & 0x0F) << 12) | (cell[2] << 4) | (cell[3] >> 4)


def with_ids(cell, vpi, vci):
    """The cell with a new VPI/VCI (GFC, PT and CLP kept) and, for a 53-octet cell, its HEC worked out again."""
    vpi, vci = int(vpi), int(vci)
    h = bytes([(cell[0] & 0xF0) | ((vpi >> 4) & 0x0F), ((vpi & 0x0F) << 4) | ((vci >> 12) & 0x0F), (vci >> 4) & 0xFF,
               ((vci & 0x0F) << 4) | (cell[3] & 0x0F)])
    if len(cell) >= CELL:
        return h + bytes([hec(h)]) + bytes(cell[5:])
    return h + bytes(cell[4:])


class AtmSwitch:
    """The connection table of one ATM switch.

    `vcs` = [((port, vpi, vci), (port, vpi, vci))]: a VC connection (both ways), or with vci None on both ends a VP
    connection: every VCI of that VPI follows it, its VCI unchanged (OAM F4 cells included). A VC entry wins over a VP
    entry of the same VPI."""

    def __init__(self, vcs):
        self.vc, self.vp = {}, {}
        for a, b in vcs:
            (pa, va, ca), (pb, vb, cb) = a, b
            if (ca is None) != (cb is None):               # neither a VC nor a VP: said, never a TypeError (audit 12-08, M9)
                raise ValueError(f"{pa}:{va} = {pb}:{vb}: both ends are VCs (a VCI on each) or both are VPs (none)")
            if ca is None and cb is None:
                self.vp[(int(pa), int(va))] = (int(pb), int(vb))
                self.vp[(int(pb), int(vb))] = (int(pa), int(va))
            else:
                self.vc[(int(pa), int(va), int(ca))] = (int(pb), int(vb), int(cb))
                self.vc[(int(pb), int(vb), int(cb))] = (int(pa), int(va), int(ca))
        self.counts = {"in": 0, "out": 0, "dropped": 0, "bad_hec": 0}

    def cell_in(self, port, cell):
        """A cell came in on `port` -> [(out port, cell)]. A cell whose HEC is wrong is dropped, as a real port drops it."""
        port = int(port)
        self.counts["in"] += 1
        ids = cell_ids(cell)
        if ids is None or len(cell) not in (CELL, CELL - 1):
            self.counts["dropped"] += 1
            return []
        if len(cell) == CELL and hec(cell[:4]) != cell[4]:
            self.counts["bad_hec"] += 1
            return []
        vpi, vci = ids
        to = self.vc.get((port, vpi, vci))
        if to is not None:
            self.counts["out"] += 1
            return [(to[0], with_ids(cell, to[1], to[2]))]
        vp = self.vp.get((port, vpi))
        if vp is not None:
            self.counts["out"] += 1
            return [(vp[0], with_ids(cell, vp[1], vci))]
        self.counts["dropped"] += 1
        return []
