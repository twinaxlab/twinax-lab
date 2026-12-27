#!/usr/bin/env python3
"""iolrun: runs one IOL device and carries its Ethernet frames. The Python version of native/console twinax-iol, same command
line, same behaviour: used on a machine whose processor has no native binary, and as the other side of the bench that
chose the native one (tools/bench-iolnet.py). Written from the public description of IOU's NETMAP file and frame header.

    iolrun.py run --id <IOL id> --bridge <our id> [--netio <dir>] [--port <bay>/<unit>=<tap | fd:n>]... [--wake <socket>] -- <IOL binary> [args]

The device keeps our standard streams (its console); we are the other end of each of its ports: datagrams of 8 bytes of
header (destination number, source number, destination port, source port, 0x01, 0x00) + the frame, in one folder of unix
sockets named by number. `--wake`: any datagram there (the recorder's keystroke wake) sends the device one header with no
frame from its lowest port, which ends its 4 ms sleep at once (native/console twinax-iol.rs says why)."""
import atexit, ctypes, fcntl, os, selectors, signal, socket, struct, subprocess, sys, time

HDR, BURST = 8, 64
TUNSETIFF, IFF_TAP, IFF_NO_PI = 0x400454CA, 0x0002, 0x1000


def port_byte(text):
    bay, unit = (int(x) for x in text.split("/"))
    if not (0 <= bay <= 15 and 0 <= unit <= 15):
        raise ValueError(text)
    return bay + unit * 16


def netmap(dev_id, bridge, ports):
    """NETMAP: each of the device's ports against the same port of our number."""
    return "".join(f"{dev_id}:{p} {bridge}:{p}\n" for p in ports)


def pack(dst, src, dst_port, src_port, frame):
    return struct.pack("!HHBBBB", dst, src, dst_port, src_port, 1, 0) + frame


def unpack(data):
    dst, src, dp, sp = struct.unpack("!HHBB", data[:6])
    return dst, src, dp, sp, data[HDR:]


def wake_frame(dst, src, port):
    """The keystroke wake: a frame header with no frame (lane A, Job 4, byte for byte)."""
    return pack(dst, src, port, port, b"")


def open_tap(name):
    fd = os.open("/dev/net/tun", os.O_RDWR | os.O_NONBLOCK | os.O_CLOEXEC)
    fcntl.ioctl(fd, TUNSETIFF, struct.pack("16sH22x", name.encode(), IFF_TAP | IFF_NO_PI))
    return fd


def gone(path):
    try:
        path and os.unlink(path)
    except OSError:
        pass


def ends_with_me():
    """preexec_fn of the device's child: the kernel sends it SIGKILL when this runner ends, however it ends (killed
    outright, outside systemd), so a device never runs on alone (PR_SET_PDEATHSIG). The child's own signals go back to
    their defaults first."""
    me, prctl = os.getpid(), ctypes.CDLL(None, use_errno=True).prctl     # found before the fork: nothing is loaded in the child

    def child():
        signal.signal(signal.SIGTERM, signal.SIG_DFL)
        signal.signal(signal.SIGINT, signal.SIG_DFL)
        prctl(1, signal.SIGKILL)                          # PR_SET_PDEATHSIG
        if os.getppid() != me:                            # the runner ended before that took effect
            os.kill(os.getpid(), signal.SIGKILL)
    return child


def main(argv):
    if argv[:1] != ["run"] or "--" not in argv:
        sys.exit("usage: iolrun.py run --id <n> --bridge <n> [--netio <dir>] [--port <bay>/<unit>=<tap>]... [--wake <socket>] -- <IOL binary> [args]")
    opts, cmd = argv[1:argv.index("--")], argv[argv.index("--") + 1:]
    dev_id = bridge = 0
    netio, ports, wake_path = f"/tmp/netio{os.getuid()}", [], None
    for k, v in zip(opts[::2], opts[1::2]):
        if k == "--id":
            dev_id = int(v)
        elif k == "--bridge":
            bridge = int(v)
        elif k == "--netio":
            netio = v
        elif k == "--wake":
            wake_path = v
        elif k == "--port":
            p, tap = v.split("=", 1)
            ports.append((port_byte(p), p, tap))
    if not (0 < dev_id <= 1023) or not bridge or bridge == dev_id or not cmd:
        sys.exit("iolrun: --id (1..1023), a different --bridge and the IOL binary are needed")
    with open("NETMAP", "w") as f:
        f.write(netmap(dev_id, bridge, [p for _, p, _ in ports]))
    os.makedirs(netio, exist_ok=True)
    ours, theirs = f"{netio}/{bridge}", f"{netio}/{dev_id}"
    try:
        os.unlink(ours)
    except OSError:
        pass
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
    atexit.register(gone, ours)                            # however this ends: a tap or a binary that fails left both
    sock.bind(ours)                                        # sockets behind (final audit, agy A-15)
    sock.setblocking(False)
    for opt in (socket.SO_RCVBUF, socket.SO_SNDBUF):
        sock.setsockopt(socket.SOL_SOCKET, opt, 4 << 20)
    sel, by_port = selectors.DefaultSelector(), {}
    for byte, _, tap in ports:
        if tap.startswith("fd:"):
            fd = int(tap[3:]); os.set_blocking(fd, False); os.set_inheritable(fd, False)
        else:
            try:
                fd = open_tap(tap)
            except OSError as err:
                sys.exit(f"iolrun: port {tap} could not be opened: {err}")
        by_port[byte] = fd
        sel.register(fd, selectors.EVENT_READ, byte)
    sel.register(sock, selectors.EVENT_READ, None)
    wake = None
    atexit.register(gone, wake_path)
    if wake_path:                                          # outside the unit's own /tmp: the recorder must reach it
        try:
            try:
                os.unlink(wake_path)
            except FileNotFoundError:
                pass
            wake = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
            wake.bind(wake_path)
            os.chmod(wake_path, 0o600)
            wake.setblocking(False)
            sel.register(wake, selectors.EVENT_READ, "wake")
        except OSError as err:                             # it only speeds keys up: said, and the device runs without it
            print(f"iolrun: no keystroke wake: {err}", file=sys.stderr, flush=True)
            if wake is not None:
                wake.close()
            wake, wake_path = None, None
    woken = wake_frame(dev_id, bridge, min(by_port, default=0))
    try:
        child = subprocess.Popen(cmd, close_fds=True, preexec_fn=ends_with_me())
    except (OSError, subprocess.SubprocessError) as err:
        sys.exit(f"iolrun: {cmd[0]} could not be started: {err}")
    term_at = []

    def on_term(*_):
        child.terminate()
        term_at[:1] = term_at[:1] or [time.monotonic()]
    signal.signal(signal.SIGTERM, on_term)
    signal.signal(signal.SIGINT, on_term)
    head = struct.pack("!HH", dev_id, bridge)
    while child.poll() is None:
        if term_at and time.monotonic() - term_at[0] > 3:
            child.kill()
        for key, _ in sel.select(0.2):
            if key.data == "wake":                         # every request waiting now is one wake
                asked = False
                for _ in range(BURST):
                    try:
                        wake.recv(16)
                        asked = True
                    except (BlockingIOError, InterruptedError):
                        break
                if asked:
                    try:
                        sock.sendto(woken, socket.MSG_DONTWAIT, theirs)
                    except OSError:
                        pass
            elif key.data is None:                           # the device -> its tap (at most BURST in a row: neither direction starves the other)
                for _ in range(BURST):
                    try:
                        d = sock.recv(HDR + 65536)
                    except (BlockingIOError, InterruptedError):
                        break
                    if len(d) > HDR and d[:2] == head[2:]:
                        fd = by_port.get(d[4])
                        if fd is not None:
                            try:
                                os.write(fd, d[HDR:])
                            except OSError:
                                pass
            else:                                          # a tap -> the device
                byte = key.data
                for _ in range(BURST):
                    try:
                        frame = os.read(key.fd, 65536)
                    except OSError:                        # nothing more now; or a serial link whose other end is not up
                        break                              # (what it was sent came back refused): no frame, never an end
                    if not frame:
                        break
                    try:
                        sock.sendto(head + bytes((byte, byte, 1, 0)) + frame, socket.MSG_DONTWAIT, theirs)
                    except OSError:
                        pass                               # the device not there yet, or its queue full: dropped, as a wire would
    rc = child.returncode
    sys.exit(rc if rc >= 0 else 128 - rc)


if __name__ == "__main__":
    main(sys.argv[1:])
