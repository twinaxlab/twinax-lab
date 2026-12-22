"""Runs inside `unshare -Urnm` (test_clouds.py): a network namespace of its own, nothing of the host touched. Builds one
scenario with the real kernel (veths stand for the card, the LAN and the devices' taps), sends real frames with packet
sockets and prints what arrived as JSON. Usage: clouds_netns.py <agent dir> <scenario> <scratch dir> [args]"""
import json, os, re, socket, struct, subprocess, sys, time

AGENT, SCENARIO, TMP = sys.argv[1], sys.argv[2], sys.argv[3]
sys.path.insert(0, AGENT)
subprocess.run(["mount", "-t", "sysfs", "sysfs", "/sys"], check=True)
import outside  # noqa: E402

ETH_P_ALL, PACKET_OUTGOING = 3, 4
HOST_MAC, LAN_MAC, DEV_MAC, DEV2_MAC = "02:00:00:00:00:01", "02:00:00:00:00:99", "02:00:00:00:00:aa", "02:00:00:00:00:bb"
LACP, PAUSE, BCAST = "01:80:c2:00:00:02", "01:80:c2:00:00:01", "ff:ff:ff:ff:ff:ff"
out = {}


def sh(*cmd):
    p = subprocess.run(cmd, capture_output=True, text=True)
    return p.returncode, (p.stdout or "") + (p.stderr or "")


def run(cmd):
    return sh(*cmd)


def mac(s):
    return bytes(int(x, 16) for x in s.split(":"))


def eth(dst, src, etype, payload=b""):
    frame = mac(dst) + mac(src) + struct.pack("!H", etype) + payload
    return frame + b"\0" * max(0, 60 - len(frame))


def arp(op, smac, sip, tmac, tip):
    return struct.pack("!HHBBH", 1, 0x0800, 6, 4, op) + mac(smac) + socket.inet_aton(sip) + mac(tmac) + socket.inet_aton(tip)


def sock(dev):
    s = socket.socket(socket.AF_PACKET, socket.SOCK_RAW, socket.htons(ETH_P_ALL))
    s.bind((dev, 0))
    s.setblocking(False)
    return s


def got(s, wait=0.25):
    """Frames that came in on s (never the ones it sent itself)."""
    time.sleep(wait)
    frames = []
    while True:
        try:
            data, addr = s.recvfrom(65536)
        except BlockingIOError:
            return frames
        if addr[2] != PACKET_OUTGOING:
            frames.append(data)


def tag(frames, payload):
    return [f for f in frames if payload in f]


def veth(a, b, a_mac=None, b_mac=None):
    sh("ip", "link", "add", a, "type", "veth", "peer", "name", b)
    for d, m in ((a, a_mac), (b, b_mac)):
        if m:
            sh("ip", "link", "set", "dev", d, "address", m)
        sh("ip", "link", "set", "dev", d, "up")


def links():
    return set(os.listdir("/sys/class/net"))


sh("ip", "link", "set", "lo", "up")
clouds = outside.Clouds(run, state_dir=os.path.join(TMP, "state"), lease_dir=os.path.join(TMP, "leases"),
                        run_dir=os.path.join(TMP, "run"), settings=os.path.join(TMP, "nat.json"),
                        cards_of=lambda: [{"iface": "card0", "kind": "wired", "mac": HOST_MAC, "bridge": None, "default": True, "index": 0}],
                        spawn=lambda unit, argv: bool(PROCS.setdefault(unit, subprocess.Popen(argv))),
                        stop=lambda unit: PROCS.pop(unit).terminate())
clouds.fw = os.environ.get("CLOUDS_FW", "iptables")   # never detected here: firewall-cmd would reach the host's firewalld
clouds._dns = lambda: ["1.1.1.1"]                     # the rule counts below, whatever resolver the machine running this has
PROCS = {}

if SCENARIO == "direct":
    veth("card0", "lan0", HOST_MAC, LAN_MAC)                 # card0: the host's own card; lan0: the rest of its LAN
    sh("ip", "addr", "add", "192.0.2.1/24", "dev", "card0")
    out["promisc_before"] = int(open("/sys/class/net/card0/flags").read(), 16) & 0x100
    b = clouds.ensure("card:card0")
    out["bridge"] = b
    veth("dev0", "dev0p", None, DEV_MAC)                     # dev0 stands for a device's tap, dev0p is the device
    sh("ip", "link", "set", "dev", "dev0", "master", b)
    out["flood_failed"] = outside.flood(b, run)
    lan, dev = sock("lan0"), sock("dev0p")
    time.sleep(0.3)
    got(lan, 0); got(dev, 0)
    lan.send(eth(DEV_MAC, LAN_MAC, 0x88B5, b"L2D-unicast"))
    out["lan_to_dev"] = len(tag(got(dev), b"L2D-unicast"))
    dev.send(eth(LAN_MAC, DEV_MAC, 0x88B5, b"D2L-unicast"))
    f = tag(got(lan), b"D2L-unicast")
    out["dev_to_lan"] = len(f)
    out["dev_to_lan_src"] = ":".join(f"{x:02x}" for x in f[0][6:12]) if f else None
    out["back_at_dev"] = len([x for x in got(dev, 0.05) if x[6:12] == mac(DEV_MAC)])
    dev.send(eth(BCAST, DEV_MAC, 0x0806, arp(1, DEV_MAC, "192.0.2.50", "00:00:00:00:00:00", "192.0.2.1")))
    replies = [x for x in got(dev) if x[12:14] == b"\x08\x06" and x[20:22] == b"\x00\x02"]
    out["host_answers_device"] = len(replies)
    out["host_answer_mac"] = ":".join(f"{x:02x}" for x in replies[0][22:28]) if replies else None
    listen = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)   # the device talks to a service of the host (unicast)
    listen.bind(("192.0.2.1", 0))
    listen.settimeout(1)
    port = listen.getsockname()[1]
    udp = struct.pack("!HHHH", 4000, port, 8 + 9, 0) + b"D2H-udp!!"
    ip = struct.pack("!BBHHHBBH4s4s", 0x45, 0, 20 + len(udp), 0, 0, 64, 17, 0, socket.inet_aton("192.0.2.50"), socket.inet_aton("192.0.2.1"))
    c = sum(struct.unpack("!10H", ip))
    c = (c & 0xFFFF) + (c >> 16)
    ip = ip[:10] + struct.pack("!H", ~c & 0xFFFF) + ip[12:]
    dev.send(eth(HOST_MAC, DEV_MAC, 0x0800, ip + udp))
    try:
        out["device_udp_reaches_host"] = listen.recv(100) == b"D2H-udp!!"
    except socket.timeout:
        out["device_udp_reaches_host"] = False
    got(lan, 0)
    lan.send(eth(BCAST, LAN_MAC, 0x0806, arp(1, LAN_MAC, "192.0.2.99", "00:00:00:00:00:00", "192.0.2.1")))
    out["host_answers_lan"] = len([x for x in got(lan) if x[12:14] == b"\x08\x06" and x[20:22] == b"\x00\x02"])
    got(dev, 0)
    sh("ip", "neigh", "flush", "dev", "card0")               # the device's own ARP taught the host its address: forget it
    u = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    u.sendto(b"H2D", ("192.0.2.50", 9))                      # the host looks for the device on the LAN: its ARP reaches it
    asks = [x for x in got(dev) if x[12:14] == b"\x08\x06" and x[38:42] == socket.inet_aton("192.0.2.50")]
    out["host_arp_reaches_device"] = len(asks)
    dev.send(eth(HOST_MAC, DEV_MAC, 0x0806, arp(2, DEV_MAC, "192.0.2.50", HOST_MAC, "192.0.2.1")))
    time.sleep(0.2)
    u.sendto(b"H2D-after", ("192.0.2.50", 9))
    out["host_udp_reaches_device"] = len(tag(got(dev, 0.4), b"H2D-after"))
    got(lan, 0); got(dev, 0)
    lan.send(eth(LACP, LAN_MAC, 0x8809, b"LACP-from-lan"))
    out["lacp_lan_to_dev"] = len(tag(got(dev), b"LACP-from-lan"))
    dev.send(eth(LACP, DEV_MAC, 0x8809, b"LACP-from-dev"))
    out["lacp_dev_to_lan"] = len(tag(got(lan), b"LACP-from-dev"))
    dev.send(eth(PAUSE, DEV_MAC, 0x8808, b"PAUSE-from-dev"))
    out["pause_dev_to_lan"] = len(tag(got(lan), b"PAUSE-from-dev"))
    fdb = sh("bridge", "fdb", "show", "br", b)[1]
    out["dev_mac_learned_on"] = sorted({l.split()[2] for l in fdb.splitlines() if l.startswith(DEV_MAC)})
    out["card_addr"] = "192.0.2.1/24" in sh("ip", "-4", "-o", "addr", "show", "dev", "card0")[1]
    out["card_master"] = os.path.exists("/sys/class/net/card0/master")
    out["promisc_during"] = int(open("/sys/class/net/card0/flags").read(), 16) & 0x100
    out["kept_while_used"] = clouds.release_unused()
    sh("ip", "link", "del", "dev0")
    out["released"] = clouds.release_unused()
    out["left_links"] = sorted(n for n in links() if n.startswith("nc"))
    out["left_card_filters"] = sh("tc", "filter", "show", "dev", "card0", "ingress")[1] + sh("tc", "filter", "show", "dev", "card0", "egress")[1]
    out["promisc_after"] = int(open("/sys/class/net/card0/flags").read(), 16) & 0x100
    lan.send(eth(BCAST, LAN_MAC, 0x0806, arp(1, LAN_MAC, "192.0.2.99", "00:00:00:00:00:00", "192.0.2.1")))
    out["host_answers_lan_after"] = len([x for x in got(lan) if x[12:14] == b"\x08\x06" and x[20:22] == b"\x00\x02"])

elif SCENARIO == "capture":                                  # a capture on the card, then a driver reload under the cloud
    veth("card0", "lan0", HOST_MAC, LAN_MAC)

    def count():
        return int(re.search(r"promiscuity (\d+)", sh("ip", "-d", "-o", "link", "show", "dev", "card0")[1]).group(1))
    cap = socket.socket(socket.AF_PACKET, socket.SOCK_RAW, socket.htons(ETH_P_ALL))   # what tcpdump does: promiscuity +1
    cap.bind(("card0", 0))
    cap.setsockopt(263, 1, struct.pack("iHH8s", socket.if_nametoindex("card0"), 1, 0, b""))   # PACKET_ADD_MEMBERSHIP, MR_PROMISC
    out["count_capture"] = count()
    b = clouds.ensure("card:card0")
    veth("dev0", "dev0p", None, DEV_MAC)
    sh("ip", "link", "set", "dev", "dev0", "master", b)
    out["count_cloud"] = count()
    lan, dev = sock("lan0"), sock("dev0p")
    time.sleep(0.3)
    got(lan, 0); got(dev, 0)
    lan.send(eth(DEV_MAC, LAN_MAC, 0x88B5, b"before-reload"))
    out["before"] = len(tag(got(dev), b"before-reload"))
    sh("tc", "qdisc", "del", "dev", "card0", "clsact")          # a driver reload: the card's filters and our promisc are gone
    sh("ip", "link", "set", "dev", "card0", "promisc", "off")
    out["count_reloaded"] = count()
    lan.send(eth(DEV_MAC, LAN_MAC, 0x88B5, b"while-lost"))
    out["while_lost"] = len(tag(got(dev), b"while-lost"))
    out["again"] = clouds.ensure("card:card0")                  # the next device start on it
    out["count_again"] = count()
    lan.send(eth(DEV_MAC, LAN_MAC, 0x88B5, b"after-rebuild"))
    out["after"] = len(tag(got(dev), b"after-rebuild"))
    sh("ip", "link", "del", "dev0")
    out["released"] = clouds.release_unused()
    out["count_released"] = count()
    cap.close()
    out["count_end"] = count()

elif SCENARIO == "flood":
    sh("ip", "link", "add", "name", "nb77", "type", "bridge")
    for v in ("65535", "65528"):                             # the lab bridges' setting (linkend.BRIDGE_SETTINGS)
        try:
            with open("/sys/class/net/nb77/bridge/group_fwd_mask", "w") as f:
                f.write(v)
            break
        except OSError:
            continue
    out["mask"] = open("/sys/class/net/nb77/bridge/group_fwd_mask").read().strip()
    sh("ip", "link", "set", "nb77", "up")
    for i in (1, 2, 3):
        veth(f"p{i}", f"p{i}x", None, f"02:00:00:00:01:0{i}")
        sh("ip", "link", "set", "dev", f"p{i}", "master", "nb77")
    out["refused"] = outside.refused_groups("nb77")
    out["flood_failed"] = outside.flood("nb77", run)
    s = {i: sock(f"p{i}x") for i in (1, 2, 3)}
    time.sleep(0.3)
    for x in s.values():
        got(x, 0)
    s[1].send(eth(LACP, "02:00:00:00:01:01", 0x8809, b"LACP-3"))
    time.sleep(0.2)
    out["lacp"] = {i: len(tag(got(s[i], 0), b"LACP-3")) for i in (1, 2, 3)}
    s[1].send(eth(BCAST, "02:00:00:00:01:01", 0x88B5, b"BCAST-3"))
    time.sleep(0.2)
    out["bcast"] = {i: len(tag(got(s[i], 0), b"BCAST-3")) for i in (1, 2, 3)}
    s[1].send(eth("01:80:c2:00:00:0e", "02:00:00:00:01:01", 0x88CC, b"LLDP-3"))
    time.sleep(0.2)
    out["lldp"] = {i: len(tag(got(s[i], 0), b"LLDP-3")) for i in (1, 2, 3)}
    sys.path.insert(0, AGENT)
    import linkend
    for c in linkend.stop_cmds("p2", True):                  # a stopped link still holds against the flood
        sh(*c)
    s[1].send(eth(LACP, "02:00:00:00:01:01", 0x8809, b"LACP-stop"))
    time.sleep(0.2)
    out["lacp_with_p2_stopped"] = {i: len(tag(got(s[i], 0), b"LACP-stop")) for i in (1, 2, 3)}
    sh("ip", "link", "del", "p3")
    out["flood_failed_after"] = outside.flood("nb77", run)
    out["p1_filters_after"] = sh("tc", "filter", "show", "dev", "p1", "ingress")[1].count("mirred")
    sh("ip", "link", "del", "p2")
    outside.flood("nb77", run)
    out["p1_flood_after_alone"] = [l for l in sh("tc", "filter", "show", "dev", "p1", "ingress")[1].splitlines() if "flower" in l]

elif SCENARIO == "private":
    b = clouds.ensure("private:3")
    out["bridge"] = b
    out["addr"] = sh("ip", "-4", "-o", "addr", "show", "dev", b)[1]
    veth("dev0", "dev0p", None, DEV_MAC)
    sh("ip", "link", "set", "dev", "dev0", "master", b)
    dev = sock("dev0p")
    time.sleep(0.3)
    got(dev, 0)
    dev.send(eth(BCAST, DEV_MAC, 0x0806, arp(1, DEV_MAC, "172.29.133.50", "00:00:00:00:00:00", "172.29.133.1")))
    out["host_answers"] = len([x for x in got(dev) if x[12:14] == b"\x08\x06" and x[20:22] == b"\x00\x02"])
    out["rules"] = [l for l in sh("iptables", "-w", "-S")[1].splitlines() if b in l]
    sh("ip", "link", "del", "dev0")
    out["released"] = clouds.release_unused()
    out["rules_after"] = [l for l in sh("iptables", "-w", "-S")[1].splitlines() if b in l]
    out["left_links"] = sorted(n for n in links() if n.startswith("nc"))

elif SCENARIO == "bridged":                                  # E2-10: Docker's br_netfilter and FORWARD DROP
    def udp4(src, dst, payload):                             # a valid IPv4 header: br_netfilter drops a bad one itself
        udp = struct.pack("!HHHH", 4000, 4000, 8 + len(payload), 0) + payload
        ip = struct.pack("!BBHHHBBH4s4s", 0x45, 0, 20 + len(udp), 0, 0, 64, 17, 0, socket.inet_aton(src), socket.inet_aton(dst))
        c = sum(struct.unpack("!10H", ip))
        c = (c & 0xFFFF) + (c >> 16)
        return ip[:10] + struct.pack("!H", ~c & 0xFFFF) + ip[12:] + udp

    def carried(src_dev, dst_dev, dst_mac, src_ip, dst_ip, word, src_mac=DEV_MAC):
        s, d = sock(src_dev), sock(dst_dev)
        got(d, 0)
        s.send(eth(dst_mac, src_mac, 0x0800, udp4(src_ip, dst_ip, word)))
        return len(tag(got(d, 0.5), word))

    try:
        with open("/proc/sys/net/bridge/bridge-nf-call-iptables", "w") as f:
            f.write("1\n")
    except OSError as e:
        print(json.dumps({"skip": f"bridge-nf-call-iptables not writable here: {e}"}))
        sys.exit(0)
    sh("iptables", "-w", "-P", "FORWARD", "DROP")            # as Docker leaves it
    with open("/proc/sys/net/ipv4/ip_forward", "w") as f:
        f.write("1\n")
    sh("ip", "link", "add", "nb5", "type", "bridge")
    sh("ip", "link", "set", "nb5", "up")
    for a in ("dev0", "dev1"):
        veth(a, a + "p", None, DEV_MAC if a == "dev0" else DEV2_MAC)
        sh("ip", "link", "set", "dev", a, "master", "nb5")
    time.sleep(0.3)
    out["lab_before"] = carried("dev0p", "dev1p", DEV2_MAC, "10.5.0.1", "10.5.0.2", b"LAB-BEFORE")
    b = clouds.ensure("private:3")                           # its own accept, the global one not there yet
    for a, m in (("dev2", "02:00:00:00:00:cc"), ("dev3", "02:00:00:00:00:dd")):
        veth(a, a + "p", None, m)
        sh("ip", "link", "set", "dev", a, "master", b)
    time.sleep(0.3)
    out["private"] = carried("dev2p", "dev3p", "02:00:00:00:00:dd", "172.29.133.50", "172.29.133.51", b"PRIVATE", "02:00:00:00:00:cc")
    outside.bridged_accept(run)
    out["lab_after"] = carried("dev0p", "dev1p", DEV2_MAC, "10.5.0.1", "10.5.0.2", b"LAB-AFTER")
    # a routed way into the private network, in by an nc-named link: only "bridged" keeps the accept off it
    veth("ncroute0", "ncroute0p", "02:00:00:00:00:10", "02:00:00:00:00:11")
    sh("ip", "addr", "add", "10.9.9.1/24", "dev", "ncroute0")
    sh("ip", "neigh", "replace", "172.29.133.51", "lladdr", "02:00:00:00:00:dd", "dev", b)
    time.sleep(0.3)
    out["routed_to_private"] = carried("ncroute0p", "dev3p", "02:00:00:00:00:10", "10.9.9.2", "172.29.133.51", b"ROUTED", "02:00:00:00:00:11")
    outside.bridged_accept(run, remove=True)
    out["left"] = [l for l in sh("iptables", "-w", "-S", "FORWARD")[1].splitlines() if "physdev" in l]

elif SCENARIO == "nat":
    clouds.dhcp_extra = ("--user=root", "--group=")         # this namespace maps no other user or group for dnsmasq
    with open(os.path.join(TMP, "nat.json"), "w") as f:      # the master's switch says on: the NAT cloud stays once made
        json.dump({"enabled": True, "block_lan": True}, f)
    with open("/proc/sys/net/ipv4/ip_forward", "w") as f:    # this namespace's own start: a new one copies the host's value,
        f.write("0\n")                                        # which is 1 on a machine that routes (12-07)
    out["forward_before"] = open("/proc/sys/net/ipv4/ip_forward").read().strip()
    b = clouds.ensure("nat")
    out["bridge"] = b
    out["addr"] = sh("ip", "-4", "-o", "addr", "show", "dev", b)[1]
    out["forward"] = open("/proc/sys/net/ipv4/ip_forward").read().strip()
    out["nat_rules"] = [l for l in sh("iptables", "-w", "-t", "nat", "-S")[1].splitlines() if "MASQUERADE" in l]
    out["filter_rules"] = len([l for l in sh("iptables", "-w", "-S")[1].splitlines() if b in l])
    veth("dev0", "dev0p", None, DEV_MAC)
    sh("ip", "link", "set", "dev", "dev0", "master", b)
    dev = sock("dev0p")
    time.sleep(1.0)
    got(dev, 0)
    xid = 0x1234ABCD
    bootp = struct.pack("!BBBBIHH4s4s4s4s16s64s128s", 1, 1, 6, 0, xid, 0, 0x8000, b"\0" * 4, b"\0" * 4, b"\0" * 4, b"\0" * 4,
                        mac(DEV_MAC) + b"\0" * 10, b"\0" * 64, b"\0" * 128) + bytes([99, 130, 83, 99, 53, 1, 1, 255])
    bootp += b"\0" * (300 - len(bootp))                     # BOOTP's own minimum size (RFC 1542)
    udp = struct.pack("!HHHH", 68, 67, 8 + len(bootp), 0) + bootp
    ip = struct.pack("!BBHHHBBH4s4s", 0x45, 0, 20 + len(udp), 0, 0, 64, 17, 0, b"\0" * 4, b"\xff" * 4)
    csum = sum(struct.unpack("!10H", ip))
    csum = (csum & 0xFFFF) + (csum >> 16)
    ip = ip[:10] + struct.pack("!H", ~csum & 0xFFFF) + ip[12:]
    offer = []
    for _ in range(4):                                       # dnsmasq pings the address before it offers it (up to 3 s)
        dev.send(eth(BCAST, DEV_MAC, 0x0800, ip + udp))
        for _ in range(8):
            offer = [x for x in got(dev, 0.25) if x[12:14] == b"\x08\x00" and x[23] == 17 and x[36:38] == b"\x00\x44"]
            if offer:
                break
        if offer:
            break
    out["dhcp_offer_ip"] = socket.inet_ntoa(offer[0][14 + 28 + 16:14 + 28 + 20]) if offer else None
    sh("ip", "link", "del", "dev0")
    out["released"] = clouds.release_unused()               # the NAT cloud stays
    out["off"] = clouds.nat(False)
    out["forward_after"] = open("/proc/sys/net/ipv4/ip_forward").read().strip()
    out["left_links"] = sorted(n for n in links() if n.startswith("nc"))
    out["nat_rules_after"] = [l for l in sh("iptables", "-w", "-t", "nat", "-S")[1].splitlines() if "MASQUERADE" in l]
    out["dhcp_left"] = clouds._dhcp_pid(b)

elif SCENARIO == "wifi":
    subprocess.run(["mount", "-t", "tmpfs", "tmpfs", "/run"], check=True)    # ip netns keeps its names under /run
    os.makedirs("/run/netns", exist_ok=True)
    WL_MAC = "02:00:00:00:00:77"
    veth("wl0", "lan0", WL_MAC, LAN_MAC)
    sh("ip", "netns", "add", "lan")
    sh("ip", "link", "set", "lan0", "netns", "lan")
    sh("ip", "netns", "exec", "lan", "ip", "addr", "add", "198.51.100.2/24", "dev", "lan0")
    sh("ip", "netns", "exec", "lan", "ip", "link", "set", "lan0", "up")
    sh("ip", "addr", "add", "198.51.100.1/24", "dev", "wl0")
    clouds.cards_of = lambda: [{"iface": "wl0", "kind": "wifi", "mac": WL_MAC, "bridge": None, "default": True, "index": 0}]
    clouds.dhcp_extra = ("--user=root", "--group=")
    b = clouds.ensure("card:wl0")
    out["bridge"] = b
    addr = sh("ip", "-4", "-o", "addr", "show", "dev", b)[1].split()[3]
    out["cloud_net"] = addr
    gw = addr.split("/")[0]
    devip = gw.rsplit(".", 1)[0] + ".50"
    out["masq"] = [l for l in sh("iptables", "-w", "-t", "nat", "-S")[1].splitlines() if "MASQUERADE" in l]
    out["nft"] = sh("nft", "list", "table", "ip", b)[1]
    veth("dev0", "dev0p", None, DEV_MAC)
    sh("ip", "link", "set", "dev", "dev0", "master", b)
    sh("ip", "neigh", "replace", devip, "lladdr", DEV_MAC, "dev", b)   # the device's ARP answer, given
    listener = subprocess.Popen(["ip", "netns", "exec", "lan", sys.executable, "-I", "-c",
                                 "import socket,sys;s=socket.socket(socket.AF_INET,socket.SOCK_DGRAM);s.bind(('198.51.100.2',7000));"
                                 "s.settimeout(4);d,a=s.recvfrom(100);print(a[0],d.decode());s.sendto(b'LAN-REPLY',a)"],
                                stdout=subprocess.PIPE, text=True)
    wire = subprocess.Popen(["ip", "netns", "exec", "lan", sys.executable, "-I", "-c",
                             "import socket,time;s=socket.socket(socket.AF_PACKET,socket.SOCK_RAW,socket.htons(3));s.bind(('lan0',0));"
                             "s.settimeout(0.3);t=time.time();m=set()\n"
                             "while time.time()-t<3:\n"
                             " try:\n  d,a=s.recvfrom(2000)\n except OSError:\n  continue\n"
                             " if a[2]==4: continue\n m.add(d[6:12].hex())\n"
                             "print(','.join(sorted(m)))"], stdout=subprocess.PIPE, text=True)
    time.sleep(0.6)
    dev = sock("dev0p")
    bmac = open(f"/sys/class/net/{b}/address").read().strip()
    payload = b"DEV-TO-LAN"
    udp = struct.pack("!HHHH", 5555, 7000, 8 + len(payload), 0) + payload
    ip = struct.pack("!BBHHHBBH4s4s", 0x45, 0, 20 + len(udp), 0, 0, 64, 17, 0, socket.inet_aton(devip), socket.inet_aton("198.51.100.2"))
    c = sum(struct.unpack("!10H", ip))
    c = (c & 0xFFFF) + (c >> 16)
    ip = ip[:10] + struct.pack("!H", ~c & 0xFFFF) + ip[12:]
    dev.send(eth(bmac, DEV_MAC, 0x0800, ip + udp))
    out["lan_saw"] = (listener.communicate(timeout=6)[0] or "").strip()
    out["reply_at_device"] = len(tag(got(dev, 0.5), b"LAN-REPLY"))
    out["macs_sent_by_host_on_wifi"] = (wire.communicate(timeout=6)[0] or "").strip()
    sh("ip", "link", "del", "dev0")
    out["released"] = clouds.release_unused()
    out["masq_after"] = [l for l in sh("iptables", "-w", "-t", "nat", "-S")[1].splitlines() if "MASQUERADE" in l]
    out["nft_after"] = sh("nft", "list", "tables")[1]
    out["left_links"] = sorted(n for n in links() if n.startswith("nc"))

elif SCENARIO == "udp":
    lport, rport = int(sys.argv[4]), int(sys.argv[5])
    # the far end is another machine (a namespace): a tunnel to this one, by whatever address, is refused (E2-04)
    import ctypes
    sh("mount", "-t", "tmpfs", "none", "/run")
    os.makedirs("/run/netns", exist_ok=True)
    sh("ip", "netns", "add", "far")
    sh("ip", "link", "add", "near0", "type", "veth", "peer", "name", "far0", "netns", "far")
    sh("ip", "addr", "add", "192.0.2.1/24", "dev", "near0")
    sh("ip", "link", "set", "near0", "up")
    sh("ip", "-n", "far", "addr", "add", "192.0.2.77/24", "dev", "far0")
    sh("ip", "-n", "far", "link", "set", "far0", "up")
    here, far = os.open("/proc/self/ns/net", os.O_RDONLY), os.open("/run/netns/far", os.O_RDONLY)
    setns = ctypes.CDLL(None).setns
    assert setns(far, 0) == 0
    peer = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    assert setns(here, 0) == 0
    peer.bind(("192.0.2.77", rport))
    peer.settimeout(3)
    b = clouds.ensure(f"udp:{lport}:192.0.2.77:{rport}")
    out["bridge"] = b
    for _ in range(100):                                     # the relay puts its own tap into the bridge
        if os.path.exists(f"/sys/class/net/{b}/brif/{b}r"):
            break
        time.sleep(0.05)
    out["relay_tap_in_bridge"] = os.path.exists(f"/sys/class/net/{b}/brif/{b}r")
    veth("dev0", "dev0p", None, DEV_MAC)
    sh("ip", "link", "set", "dev", "dev0", "master", b)
    dev = sock("dev0p")
    time.sleep(0.3)
    got(dev, 0)
    frame = eth(BCAST, DEV_MAC, 0x88B5, b"D2UDP")
    dev.send(frame)
    data = b""
    try:
        while b"D2UDP" not in data:
            data = peer.recv(65536)
    except socket.timeout:
        pass
    out["frame_as_datagram"] = data == frame
    peer.sendto(eth(DEV_MAC, LAN_MAC, 0x88B5, b"UDP2D"), ("192.0.2.1", lport))
    out["datagram_as_frame"] = len(tag(got(dev, 0.5), b"UDP2D"))
    # this machine's own address on its network: a service of it, reached from the root relay
    own = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    own.bind(("192.0.2.1", 0))
    own.settimeout(1.5)
    b2 = clouds.ensure(f"udp:{lport + 1 if lport < 65535 else lport - 1}:192.0.2.1:{own.getsockname()[1]}")
    sh("ip", "link", "set", "dev", "dev0", "master", b2)
    for _ in range(60):
        dev.send(frame)
        time.sleep(0.02)
    try:
        out["own_service_reached"] = bool(own.recv(65536))
    except socket.timeout:
        out["own_service_reached"] = False
    sh("ip", "link", "del", "dev0")
    out["released"] = clouds.release_unused()
    out["relays_left"] = len(PROCS)
    time.sleep(0.3)
    out["left_links"] = sorted(n for n in links() if n.startswith("nc"))

print(json.dumps(out))
