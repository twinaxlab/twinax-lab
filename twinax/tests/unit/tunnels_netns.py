"""Runs inside `unshare -Urnm` (test_tunnels.py): three machines in network namespaces of their own, A and B on one network,
A and C on a second, B and C on a third, each with one device on lab network 77. The tunnels are made by the agent's own
code with the real kernel; prints what reached whom as JSON. Usage: tunnels_netns.py <agent dir> [machine <json>]"""
import json, os, re, subprocess, sys

AGENT, VNI, NAME = sys.argv[1], 77, "nx77_0000"


def sh(line):
    p = subprocess.run(line, shell=True, capture_output=True, text=True)
    return p.returncode, p.stdout + p.stderr


def machine(o):
    """One pass of the agent's tunnel code on this machine; `fail_at`: that command of it fails."""
    sys.path[:0] = [AGENT, os.path.join(AGENT, "..")]
    import net
    n = net.Net()
    real, left = n.run, [o.get("fail_at", 0)]

    def run(c):
        left[0] -= 1
        return (1, "cut") if left[0] == 0 else real(c)
    n.run = run
    got = None
    if o["op"] == "older":                                         # the agents before: a tunnel per peer, its address told
        got = [real(["ip", "link", "add", f"nx77_{i:04d}", "type", "vxlan", "id", "77", "dstport", "4789", "local",
                     n.route_to(p)[0], "remote", p, "nolearning"])[0] for i, p in enumerate(o["peers"], 1)]
        real(["ip", "link", "set", "nx77_0001", "master", "nb77"]), real(["ip", "link", "set", "nx77_0001", "up"])
    elif o["op"] == "wire":
        got = n.ensure_vxlan(VNI, o["peers"], "nb77", df_unset=o.get("df", True))
    elif o["op"] == "sweep":
        n.peers = {NAME: set(n.tunnel_peers(NAME))}
        got = n.sweep({"nb77", NAME}, {NAME: set(o["peers"])})
    elif o["op"] == "del":
        real(["ip", "link", "del", NAME])
    d = real(["ip", "-d", "link", "show", NAME])[1]
    print(json.dumps({"got": got, "links": sorted(x for x in n.links() if x.startswith("nx")), "to": sorted(n.tunnel_dst(NAME) or ()),
                      "isolated": "isolated on" in d, "up": ",UP" in d, "on": "master nb77" in d, "inherit": "df inherit" in d}))


def main():
    sh("mount -t tmpfs none /run; mkdir -p /run/netns")
    nets = {"AB": "10.1.0", "AC": "10.2.0", "BC": "10.3.0"}
    addr = lambda of, seen_by: nets["".join(sorted(of + seen_by))] + f".{'ABC'.index(of) + 1}"
    peers = {m: [addr(p, m) for p in "ABC" if p != m] for m in "ABC"}
    for m in "ABC":
        sh(f"ip netns add {m}; ip netns add dev{m}; ip -n {m} link set lo up; ip -n {m} link add nb77 type bridge; ip -n {m} link set nb77 up")
        sh(f"ip -n {m} link add nt1 type veth peer name eth0 netns dev{m}; ip -n {m} link set nt1 master nb77; ip -n {m} link set nt1 up")
        sh(f"ip -n dev{m} addr add 172.16.0.{'ABC'.index(m) + 1}/24 dev eth0; ip -n dev{m} link set eth0 up")
    for x, y in nets:
        sh(f"ip link add to{y} netns {x} mtu 1600 type veth peer name to{x} mtu 1600 netns {y}")
        for m, p in ((x, y), (y, x)):
            sh(f"ip -n {m} addr add {addr(m, p)}/24 dev to{p}; ip -n {m} link set to{p} up")

    def at(m, op, **o):
        p = subprocess.run(["ip", "netns", "exec", m, sys.executable, "-I", os.path.abspath(__file__), AGENT, "machine",
                            json.dumps({"op": op, **o})], capture_output=True, text=True)
        assert p.returncode == 0, p.stderr
        return json.loads(p.stdout.strip().splitlines()[-1])

    def reach():
        """The pairs of devices that reach each other; a frame that came twice is an error."""
        ps = {a + b: subprocess.Popen(f"ip netns exec dev{a} ping -q -c 8 -i 0.2 -W 2 -s 1400 172.16.0.{'ABC'.index(b) + 1}", shell=True,
                                      stdout=subprocess.PIPE, text=True) for a in "ABC" for b in "ABC" if a != b}
        got = {k: p.communicate()[0] for k, p in ps.items()}
        assert not any("duplicates" in t for t in got.values()), got
        return sorted(k for k, t in got.items() if re.search(r"[1-9]\d* received", t))

    out = {"older": [at(m, "older", peers=peers[m])["got"] for m in "ABC"], "older_reach": reach()}
    out["first"] = {m: at(m, "wire", peers=peers[m], df=False) for m in "ABC"}
    out["reach"] = reach()
    out["again"] = at("A", "wire", peers=peers["A"], df=False)
    out["left"] = {"A": at("A", "sweep", peers=[addr("B", "A")]), "B": at("B", "sweep", peers=[addr("A", "B")])}
    out["left_reach"] = reach()
    sh("ip -n B link set toC mtu 1500; ip -n C link set toB mtu 1500; ip -n A link set toC mtu 1500; ip -n C link set toA mtu 1500")
    out["joined"] = {m: at(m, "wire", peers=peers[m]) for m in "ABC"}        # over a path of 1500 now
    out["joined_reach"] = reach()
    out["cut"] = []
    for k in range(1, 15):                                         # every command of a first wiring fails once
        at("A", "del")
        at("A", "older", peers=peers["A"][:1])
        at("A", "wire", peers=peers["A"], fail_at=k)
        out["cut"].append(at("A", "wire", peers=peers["A"]))
    out["cut_reach"], out["peers"] = reach(), peers
    print(json.dumps(out))


if len(sys.argv) > 2:
    machine(json.loads(sys.argv[3]))
else:
    main()
