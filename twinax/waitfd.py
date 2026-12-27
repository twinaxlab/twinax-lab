"""Wait until one of a few connections has something to read. poll, never select.select: that one refuses a descriptor of
1024 or more, which a class with a few hundred open consoles reaches (final audit B-12)."""
import select


def readable(socks, timeout):
    """Those of `socks` (sockets or descriptors) with bytes, a hang-up or an error to read; [] after `timeout` seconds."""
    by, p = {}, select.poll()
    for s in socks:
        fd = s if isinstance(s, int) else s.fileno()
        by[fd] = s
        p.register(fd, select.POLLIN)              # a closed socket's -1: ValueError, as select.select gave
    return [by[fd] for fd, _ in p.poll(max(0, int(timeout * 1000)))]
