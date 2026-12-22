"""A device's own memory wall and how much of it its working set uses, from its cgroup (v2): the same rule on the master
(its own devices' scopes) and on every agent (twinax-built units). Effect 6 of the canvas ("near the memory wall", owner
12-02) warns from these two numbers.

- The wall is where the kernel starts to hold the device back: the lower of memory.high (throttling starts there) and
  memory.max (the hard limit). Neither set ("max") = no wall of its own: None. It does not change during a unit's life, so
  it is read once per unit (agent: when the unit appears or restarts).
- The working set is memory.current minus the inactive file cache (memory.stat inactive_file): the kernel lets page cache
  grow up to the wall and drops it there at no cost to the device, so memory.current alone reads a healthy device that
  wrote logs or files as "at its wall" (review of 12-02 item 2, as kubelet measures). memory.stat is read only when
  memory.current is at or above NEAR of the wall: below that the working set is surely lower, and the common pass costs
  nothing more than the one memory.current read it already makes.
"""
import os

NEAR = 0.8
MiB = 1048576


def _num(path):
    try:
        with open(path) as f:
            v = f.read().strip()
    except OSError:
        return None
    return int(v) if v.isdigit() else None              # "max" (or unreadable): no value


def wall_of(cg):
    """The effective wall in bytes (min of memory.high and memory.max), or None when the cgroup has neither."""
    vals = [v for v in (_num(os.path.join(cg, "memory.high")), _num(os.path.join(cg, "memory.max"))) if v]
    return min(vals) if vals else None


def working_set(cg, current, wall):
    """Bytes the device's working set uses: memory.current, less the inactive file cache once it is near the wall."""
    if current is None:
        return None
    if not wall or current < NEAR * wall:
        return current
    try:
        with open(os.path.join(cg, "memory.stat")) as f:
            for line in f:
                if line.startswith("inactive_file "):
                    return max(0, current - int(line.split()[1]))
    except (OSError, ValueError, IndexError):
        pass
    return current


def read(cg):
    """(wall MB or None, working set MB or None) of one cgroup, read now."""
    wall = wall_of(cg)
    used = working_set(cg, _num(os.path.join(cg, "memory.current")), wall)
    return (round(wall / MiB) if wall else None), (round(used / MiB) if used is not None else None)
