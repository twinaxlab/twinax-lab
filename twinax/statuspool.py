"""/status for a cluster: the master's own numbers become the pool's (cluster = one server, capacity = sum).
Pure logic on cached data (member rows and their last reports): no network, so /status stays as fast as before.
No satellites paired = the master's status comes back untouched."""
import os, sys
import clusterstate as cs
sys.path.append(os.path.join(os.path.dirname(os.path.abspath(__file__)), "agent"))
import reserve                # the memory wall for labs: its line on each machine's tile

KINDS = ("iol", "dynamips", "qemu", "docker", "vpcs")
RUNNING = ("starting", "running", "stopping")


def _n(v):
    return v if isinstance(v, (int, float)) else None


def machine(m, counted):
    """One machine's tile: what it has and what it uses. Missing numbers stay None (the UI shows a dash)."""
    c, r = m.caps or {}, m.res or {}
    ram, free = _n(c.get("ram_mb")), _n(r.get("ram_free_mb"))
    disk, dfree = _n(c.get("disk_gb")), _n(r.get("disk_free_gb"))
    swap, sused = _n(c.get("swap_mb")), _n(r.get("swap_used_mb"))
    lacks = c.get("deps") if isinstance(c.get("deps"), dict) else {}
    return {"id": m.id, "name": m.name, "master": False, "missing": bool(lacks.get("failed") or lacks.get("not_offered")), "state": m.state, "counted": counted, "answers": m.state in cs.ANSWERS, "last_seen": int(m.last_seen) or None, "cpus": _n(c.get("cpus")),
            "cpu_pct": _n(r.get("cpu_pct")), "ram_total_mb": ram, "ram_used_mb": None if ram is None or free is None else max(0, ram - free),
            "disk_total_gb": disk, "disk_used_gb": None if disk is None or dfree is None else max(0, disk - dfree),
            "swap_total_mb": swap, "swap_used_mb": sused, "load": _n(r.get("load1")),
            "ksm": {"enabled": _n(r.get("ksm_shared_mb")) is not None, "saved_mb": _n(r.get("ksm_shared_mb")) or 0},   # no figure = KSM not available: "off"
            "wall": r.get("wall") if isinstance(r.get("wall"), dict) else None}     # live only: caps may be 10 min old


def master_machine(base, name):
    return {"id": "master", "name": name, "master": True, "missing": bool(base.get("missing")), "state": "healthy", "counted": True, "answers": True, "cpus": base["cpus"], "cpu_pct": base["cpu_pct"],
            "load": (base.get("load") or [None])[0], "ksm": base.get("ksm") or {"enabled": False, "saved_mb": 0},
            "ram_total_mb": base["mem_total_mb"], "ram_used_mb": base["mem_used_mb"], "disk_total_gb": base["disk_total_gb"],
            "disk_used_gb": base["disk_used_gb"], "swap_total_mb": base["swap_total_mb"], "swap_used_mb": base["swap_used_mb"],
            "wall": base.get("wall")}


def pooled(base, members, reports, master_name, describe):
    """base = the master's host_status(); members = satellites (clusterstate.Member); reports = {id: {"running": [...]}};
    describe(lab, node) -> {name, type, template, ram_mb} of a device (from the lab file; {} when unknown).
    Totals go into the old keys (so every view that reads them shows the pool); `cluster` and `machine` are new."""
    if not members:
        return base
    here = {m.id for m in members if (m.caps or {}).get("agent_port")}     # the agent beside the master: the same machine, counted once
    ms = [master_machine(base, master_name)] + [machine(m, m.state in cs.COUNTED) for m in members if m.id not in here]
    on = [t for t in ms if t["counted"]]
    tot = lambda k: sum(t[k] or 0 for t in on)
    cores = [(t["cpus"], t["cpu_pct"]) for t in on if t["cpus"] and t["cpu_pct"] is not None]   # a member without cpu_pct is left out of the average
    cpu = round(sum(c * p for c, p in cores) / sum(c for c, _ in cores), 1) if cores else base["cpu_pct"]
    running = [{**r, "machine": master_name, "member": None} for r in base["running"]]
    for m in members:
        if m.state not in cs.ANSWERS:                  # a machine that does not answer: its devices show as stopped, not as stale rows
            continue
        for e in (reports.get(m.id) or {}).get("running", []):
            if e.get("state") not in RUNNING:
                continue
            d = describe(e["lab"], e["node"]) or {}           # its "tenant": the user its wanted record names (core.tenant_of)
            running.append({"tenant": d.get("tenant"), "owner": d.get("owner"), "node": e["node"], "lab": d.get("lab") or e["lab"], "name": d.get("name"), "type": d.get("type"),
                            "template": d.get("template"), "port": d.get("port"), "ram_mb": d.get("ram_mb"),
                            "mem_pct": round(100 * e["mem_mb"] / d["ram_mb"], 1) if _n(e.get("mem_mb")) is not None and d.get("ram_mb") else None,
                            "hdd_mb": _n(e.get("disk_mb")),
                            "boot_s": None, "cpu_pct": _n(e.get("cpu_pct")), "mem_mb": _n(e.get("mem_mb")), "uptime_s": _n(e.get("up_s")),
                            "machine": master_name if m.id in here else m.name, "member": m.id, "lab_id": e["lab"]})
    running.sort(key=lambda r: (r["tenant"] is None, r["tenant"] or 0, r["machine"], r["node"]))
    for t in ms:
        mine = [r for r in running if ("master" if r["member"] in here or not r["member"] else r["member"]) == t["id"]]
        t["devices"] = len(mine)
        t["wall_note"] = reserve.note(t.get("wall"), reserve.largest(mine))     # "host tight", with its largest devices
    return {**base, "cpus": tot("cpus"), "cpu_pct": cpu, "mem_total_mb": tot("ram_total_mb"), "mem_used_mb": tot("ram_used_mb"),
            "disk_total_gb": tot("disk_total_gb"), "disk_used_gb": tot("disk_used_gb"), "swap_total_mb": tot("swap_total_mb"),
            "swap_used_mb": tot("swap_used_mb"), "counts": {k: sum(1 for r in running if r["type"] == k) for k in KINDS},
            "running": running, "cluster": {"machines": ms, "counted": len(on), "excluded": len(ms) - len(on)}}
