#!/usr/bin/env python3
"""iolfds: opens the serial links of one IOL device and hands them to its runner (engine: IOL serial links on the agent).

    iolfds.py [--udp <bay>/<unit>=<local ip>:<local port>:<remote ip>:<remote port>]... -- <runner> run <its options> -- <IOL binary> [args]

A serial link joins two IOL devices port to port. Each device's runner (twinax-iol, or iolrun.py) is the other end of every
port of its device and carries one frame per read and write on whatever it is handed for a port (`--port <bay>/<unit>=fd:<n>`).
For a serial port that is a UDP socket bound to this end's address and connected to the other end's: the frame one device
sends on its serial port is read by the other device's runner and given to that device on its own port. Nothing is kept
between two frames, so either end may start, stop and start again in any order: frames sent while the other end is away
are lost, as on a line with the far side powered off.

This program runs inside the device's unit, in front of the runner: it opens the sockets, adds one `--port` per link to
the runner's options and becomes the runner (exec). It holds nothing and is gone before the device exists. A socket that
cannot be opened ends the start with its reason (the unit's log): never a device started with a dead link in silence.
Python 3.10+ stdlib only."""
import os, socket, sys


def parse(text):
    """'<bay>/<unit>=<local ip>:<local port>:<remote ip>:<remote port>' -> (port text, (ip, port), (ip, port))."""
    port, _, rest = text.partition("=")
    bay, _, unit = port.partition("/")
    lip, lport, rip, rport = rest.split(":")
    if not (bay.isdigit() and unit.isdigit() and 0 <= int(bay) <= 15 and 0 <= int(unit) <= 15):
        raise ValueError(port)
    return port, (lip, int(lport)), (rip, int(rport))


def open_link(local, remote):
    """One end of a serial link: a UDP socket of this end's address that takes frames only from the other end's."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)      # an earlier run of this device let go of it a moment ago
        s.bind(local)
        s.connect(remote)
        s.setblocking(False)
        os.set_inheritable(s.fileno(), True)
    except BaseException:
        s.close()
        raise
    return s


def runner_argv(runner, links):
    """The runner's command with one `--port <bay>/<unit>=fd:<n>` per link, placed with its own options (before its `--`)."""
    if "--" not in runner:
        raise ValueError("the runner's command has no `--` before the IOL binary")
    cut = runner.index("--")
    extra = [w for port, fd in links for w in ("--port", f"{port}=fd:{fd}")]
    return runner[:cut] + extra + runner[cut:]


def main(argv):
    if "--" not in argv or argv.index("--") == len(argv) - 1:
        sys.exit("usage: iolfds.py [--udp <bay>/<unit>=<lip>:<lport>:<rip>:<rport>]... -- <runner> run ... -- <IOL binary> [args]")
    opts, runner = argv[:argv.index("--")], argv[argv.index("--") + 1:]
    if len(opts) % 2 or any(k != "--udp" for k in opts[::2]):
        sys.exit("iolfds: only --udp <bay>/<unit>=<local ip>:<local port>:<remote ip>:<remote port> is known")
    links, keep = [], []
    for text in opts[1::2]:
        try:
            port, local, remote = parse(text)
            s = open_link(local, remote)
        except (OSError, ValueError) as err:
            sys.exit(f"iolfds: the serial link {text} cannot be opened: {err}")
        keep.append(s)                                    # open until the exec: the runner takes the descriptor over
        links.append((port, s.fileno()))
    try:
        cmd = runner_argv(runner, links)
        os.execvp(cmd[0], cmd)
    except (OSError, ValueError) as err:
        sys.exit(f"iolfds: cannot run {runner[0]}: {err}")


if __name__ == "__main__":
    main(sys.argv[1:])
