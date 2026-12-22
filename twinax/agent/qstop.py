#!/usr/bin/env python3
"""Ask a QEMU guest to shut itself down, and wait for it (engine step 5a, T6).

    qstop.py <qmp socket> [seconds]

Run by systemd as the device unit's ExecStop, so it happens on EVERY stop of the unit: the agent's, a stop by hand, the
machine shutting down. It presses the guest's power button (QMP system_powerdown) and returns when QEMU has gone or the
seconds are over; systemd then ends whatever is left, as it always did. Only a device whose type says it honours the
button has this in its unit (a network OS that ignores it would only make every stop slower).
Never fails a stop: no socket, a QEMU that does not answer, a guest that ignores the button: it returns. stdlib only."""
import json, socket, sys, time


def powerdown(path, seconds=5.0, clock=time.monotonic):
    """-> "gone" (QEMU ended), "ignored" (still there after `seconds`), "unreachable" (no QMP to ask)."""
    end = clock() + seconds
    s, f = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM), None
    try:
        s.settimeout(min(2.0, seconds))
        s.connect(path)
        f = s.makefile("rwb", buffering=0)
        f.readline()                                             # the greeting
        def ask(cmd):
            f.write(json.dumps({"execute": cmd}).encode() + b"\n")
            while True:                                          # its answer; events may come in between
                line = f.readline()
                if not line:
                    return None
                d = json.loads(line)                             # an event may carry an "error" too (a failed copy's job)
                if "return" in d or "error" in d:
                    return d
        if ask("qmp_capabilities") is None:
            return "gone"
        st = ask("query-status")
        if st is None:
            return "gone"
        # a guest already shut down and paused for its last disk copy (agent sync.py), or paused by anything else: the
        # button would do nothing; QEMU is ended cleanly at once instead of waiting `seconds` (review 6, item 6)
        cmd = "system_powerdown" if (st.get("return") or {}).get("status", "running") == "running" else "quit"
        if ask(cmd) is None:
            return "gone"
        while clock() < end:                                     # QEMU closes the socket when it ends
            s.settimeout(max(0.05, end - clock()))
            try:
                if not s.recv(65536):
                    return "gone"
            except socket.timeout:
                break
        return "ignored"
    except OSError:
        return "unreachable"
    finally:
        if f is not None:
            f.close()                                            # the socket's file is released only once its file view is
        s.close()


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit("usage: qstop.py <qmp socket> [seconds]")
    print(f"guest asked to shut down: {powerdown(sys.argv[1], float(sys.argv[2]) if len(sys.argv) > 2 else 5.0)}")
