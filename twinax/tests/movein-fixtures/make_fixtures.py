"""Builds the small fixture trees the move-in reader tests read (EVE-NG CE, PNETLab, GNS3), from the platforms' public
documentation and file formats: no real image, licence or account. Run once to (re)make them:

    python3 twinax/tests/movein-fixtures/make_fixtures.py

Disks are real qcow2 files made by qemu-img (512-byte clusters: a few KB each), so the readers' header parsing is tested
on what QEMU itself writes. Every fake secret here is a made-up value.
"""
import base64, hashlib, json, os, shutil, sqlite3, subprocess, tempfile, zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
L1 = "8f2c1d4e-1111-4a5b-9c0d-0123456789ab"
L2 = "8f2c1d4e-2222-4a5b-9c0d-0123456789ab"
P1 = "5a6b7c8d-3333-4e5f-8a9b-0123456789ab"
CID = "c0ffee" + "0" * 58
GCID = "beef00" + "0" * 58
R1, SW1, R2, PC1, D1, CL1, NAT1, ES1, FR1, VB1, R9, HUB = (
    f"0000000{i}-aaaa-4bbb-8ccc-00000000000{i}" if i < 10 else f"000000{i}-aaaa-4bbb-8ccc-0000000000{i}"
    for i in range(1, 13))


def w(root, rel, data, mode=None):
    p = os.path.join(root, rel.lstrip("/"))
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "wb") as f:
        f.write(data.encode() if isinstance(data, str) else data)
    if mode:
        os.chmod(p, mode)
    return p


def qcow(root, rel, backing=None, snapshot=None):
    p = os.path.join(root, rel.lstrip("/"))
    os.makedirs(os.path.dirname(p), exist_ok=True)
    if not backing:
        subprocess.run(["qemu-img", "create", "-q", "-f", "qcow2", "-o", "cluster_size=512", p, "1M"], check=True)
        return
    with tempfile.TemporaryDirectory() as t:              # a real base first (snapshot needs it), then the platform's path
        base = os.path.join(t, "base.qcow2")
        subprocess.run(["qemu-img", "create", "-q", "-f", "qcow2", "-o", "cluster_size=512", base, "1M"], check=True)
        subprocess.run(["qemu-img", "create", "-q", "-f", "qcow2", "-o", "cluster_size=512", "-b", base, "-F", "qcow2", p],
                       check=True)
        if snapshot:
            subprocess.run(["qemu-img", "snapshot", "-c", snapshot, p], check=True)
        subprocess.run(["qemu-img", "rebase", "-q", "-u", "-b", backing, "-F", "qcow2", p], check=True)


def b64(s):
    return base64.b64encode(s.encode() if isinstance(s, str) else s).decode()


def sha(s):
    return hashlib.sha256(s.encode()).hexdigest()


def docker(root, image, tag, cid, name, files):
    """A daemon's on-disk layout (moby's overlay2 driver): one image with two layers, one container with its writable layer."""
    diff = ["sha256:" + sha(image + "-l1"), "sha256:" + sha(image + "-l2")]
    cfg = json.dumps({"architecture": "amd64", "os": "linux", "rootfs": {"type": "layers", "diff_ids": diff}})
    img = sha(cfg)
    w(root, f"/var/lib/docker/image/overlay2/imagedb/content/sha256/{img}", cfg)
    prev = None
    for i, d in enumerate(diff):
        chain = d if prev is None else "sha256:" + hashlib.sha256(f"{prev} {d}".encode()).hexdigest()
        w(root, f"/var/lib/docker/image/overlay2/layerdb/sha256/{chain.split(':')[1]}/size", str(1000 * (i + 1)))
        prev = chain
    repos = os.path.join(root, "var/lib/docker/image/overlay2/repositories.json")
    have = json.load(open(repos)) if os.path.exists(repos) else {"Repositories": {}}
    have["Repositories"][image] = {f"{image}:{tag}": "sha256:" + img, f"{image}@sha256:{sha('digest')}": "sha256:" + img}
    w(root, "/var/lib/docker/image/overlay2/repositories.json", json.dumps(have))
    w(root, f"/var/lib/docker/containers/{cid}/config.v2.json", json.dumps({
        "ID": cid, "Name": "/" + name, "Image": "sha256:" + img, "State": {"Running": False},
        "Config": {"Image": f"{image}:{tag}", "Env": ["PATH=/usr/bin"], "Cmd": ["/bin/sh"]}}))
    w(root, f"/var/lib/docker/containers/{cid}/hostconfig.json", json.dumps({"CapAdd": ["NET_ADMIN"], "NetworkMode": "none"}))
    mid = sha(cid)[:20]
    w(root, f"/var/lib/docker/image/overlay2/layerdb/mounts/{cid}/mount-id", mid)
    for rel, data in files.items():
        w(root, f"/var/lib/docker/overlay2/{mid}/diff/{rel}", data)


INTERFACES = """# written by the platform's installer
auto lo
iface lo inet loopback

iface eth0 inet manual
auto pnet0
iface pnet0 inet static
    address 192.168.10.222
    netmask 255.255.255.0
    gateway 192.168.10.1
    dns-nameservers 1.1.1.1
    bridge_ports eth0
    bridge_stp off

iface eth1 inet manual
auto pnet1
iface pnet1 inet manual
    bridge_ports eth1
    bridge_stp off

auto pnet9
iface pnet9 inet manual
    bridge_ports eth9
    bridge_stp off
"""


def eve(root):
    lab1 = f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<lab name="router-lab" id="{L1}" version="3" scripttimeout="300" lock="0" author="Owner">
  <description>OSPF practice</description>
  <body>{b64('<p>Workbook</p>')}</body>
  <topology>
    <nodes>
      <node id="1" name="R1" type="qemu" template="vios" image="vios-15.6" console="telnet" cpu="1" ram="512" ethernet="4" qemu_version="4.1.0" qemu_arch="x86_64" qemu_nic="e1000" firstmac="50:00:00:01:00:00" icon="Router.png" config="1" delay="0" left="100" top="100">
        <interface id="0" name="Gi0/0" type="ethernet" network_id="1"/>
        <interface id="1" name="Gi0/1" type="ethernet" network_id="2"/>
      </node>
      <node id="2" name="SW1" type="iol" template="iol" image="i86bi_l2.bin" ethernet="1" nvram="1024" ram="1024" serial="1" icon="Switch.png" config="1" left="300" top="100">
        <interface id="0" name="e0/0" type="ethernet" network_id="1"/>
        <interface id="16" name="s1/0" type="serial" remote_id="4" remote_if="16"/>
      </node>
      <node id="3" name="GUI" type="docker" template="docker" image="eve-gui-server:latest" console="rdp" ethernet="1" icon="Server.png" left="500" top="100">
        <interface id="0" name="eth0" type="ethernet" network_id="3"/>
      </node>
      <node id="4" name="R2" type="dynamips" template="c7200" image="c7200-adv.image" idlepc="0x60630d08" nvram="512" ram="256" slot1="PA-FE-TX" icon="Router.png" config="0" left="100" top="300"/>
      <node id="5" name="PC1" type="vpcs" template="vpcs" image="" icon="Desktop.png" left="300" top="300"/>
      <node id="6" name="Win" type="qemu" template="win" image="win-10" console="vnc" cpu="2" ram="4096" ethernet="1" qemu_version="6.0.0" icon="Desktop.png" left="500" top="300"/>
    </nodes>
    <networks>
      <network id="1" type="bridge" name="LAN" left="200" top="200" visibility="1" icon="lan.png"/>
      <network id="2" type="pnet0" name="Cloud0" left="200" top="50" visibility="1" icon="cloud.png"/>
      <network id="3" type="pnet1" name="Cloud1" left="600" top="50" visibility="1" icon="cloud.png"/>
    </networks>
  </topology>
  <objects>
    <textobjects>
      <textobject id="1" name="txt 1" type="text"><data>{b64('<div>hello</div>')}</data></textobject>
    </textobjects>
    <pictures>
      <picture id="1" name="Diagram" type="image/png" width="4" height="4"><data>{b64(b'PNGFAKE')}</data><map>&lt;area shape="rect" coords="0,0,2,2" href="telnet://{{{{IP}}}}:{{{{NODE1}}}}"&gt;</map></picture>
    </pictures>
    <configs>
      <config id="1">{b64('hostname R1')}</config>
      <config id="2">{b64('hostname SW1')}</config>
    </configs>
  </objects>
</lab>
"""
    w(root, "/opt/unetlab/labs/Owner/router-lab.unl", lab1)
    lab2 = f'<?xml version="1.0"?>\n<lab name="second" id="{L2}" version="1"><topology><nodes><node id="1" name="old" type="qemu" template="gone" image="gone-1" console="telnet"/></nodes></topology></lab>\n'
    w(root, "/opt/unetlab/labs/second.unl", lab2)
    w(root, "/opt/unetlab/labs/copy-of-second.unl", lab2.replace('name="second"', 'name="copy"'))
    w(root, "/opt/unetlab/labs/broken.unl", "this is not a lab file")
    w(root, "/opt/unetlab/labs/Owner/notes.txt", "my notes beside the lab")
    # images
    qcow(root, "/opt/unetlab/addons/qemu/vios-15.6/virtioa.qcow2")
    qcow(root, "/opt/unetlab/addons/qemu/win-10/hda.qcow2")
    w(root, "/opt/unetlab/addons/iol/bin/i86bi_l2.bin", b"\x7fELF fake iol image", 0o755)
    w(root, "/opt/unetlab/addons/iol/bin/iourc", "[license]\neve-ng = 0123456789abcdef;\n")
    w(root, "/opt/unetlab/addons/iol/bin/helper.py", "# a user's helper script\n")
    w(root, "/opt/unetlab/addons/iol/lib/libcrypto.so.4", b"fake lib")
    w(root, "/opt/unetlab/addons/dynamips/c7200-adv.image", b"fake dynamips image")
    # device disks: run folders tmp/<pod>/<lab id>/<node id>
    qcow(root, f"/opt/unetlab/tmp/0/{L1}/1/virtioa.qcow2", "/opt/unetlab/addons/qemu/vios-15.6/virtioa.qcow2", "before-ospf")
    w(root, f"/opt/unetlab/tmp/0/{L1}/1/weird.bin", b"???")
    w(root, f"/opt/unetlab/tmp/0/{L1}/1/.lock", "")
    w(root, f"/opt/unetlab/tmp/0/{L1}/2/nvram_00002", b"IOL NVRAM")
    w(root, f"/opt/unetlab/tmp/0/{L1}/2/startup-config", "hostname SW1\n")
    w(root, f"/opt/unetlab/tmp/0/{L1}/2/.configured", "")
    w(root, f"/opt/unetlab/tmp/0/{L1}/4/c7200_i4_nvram", b"DYN NVRAM")
    w(root, f"/opt/unetlab/tmp/0/{L1}/5/startup.vpc", "ip 10.0.0.5/24\n")
    qcow(root, f"/opt/unetlab/tmp/0/{L1}/6/hda.qcow2", "/opt/unetlab/addons/qemu/win-10/hda.qcow2")
    qcow(root, f"/opt/unetlab/tmp/1/{L2}/1/hda.qcow2", "/opt/unetlab/addons/qemu/gone-1/hda.qcow2")
    w(root, "/opt/unetlab/tmp/stray-upload/part", b"half an upload")
    # definitions and platform files
    w(root, "/opt/unetlab/html/templates/intel/vios.yml", "---\ntype: qemu\nname: vIOS\ncpu: 1\nram: 512\nethernet: 4\n")
    w(root, "/opt/unetlab/html/templates/intel/mycustom.yml", "---\ntype: qemu\nname: My box\ncpu: 2\nram: 2048\n")
    w(root, "/opt/unetlab/html/templates/amd/vios.yml", "---\ntype: qemu\nname: vIOS\ncpu: 1\nram: 512\nethernet: 4\n")
    w(root, "/opt/unetlab/html/includes/custom_templates.yml", "---\ncustom_templates:\n  - name: mycustom\n    listname: My box\n")
    w(root, "/opt/unetlab/html/includes/init.php", "<?php // platform code\n")
    w(root, "/opt/unetlab/html/images/icons/Router.png", b"PNG router icon")
    w(root, "/opt/unetlab/html/images/icons/Server.png", b"PNG server icon")
    w(root, "/opt/unetlab/platform", "intel\n")
    w(root, "/opt/unetlab/data/Logs/unl_wrapper.txt", "log line\n")
    w(root, "/opt/unetlab/wrappers/unl_wrapper", b"\x7fELF wrapper", 0o755)
    w(root, "/opt/unetlab/scripts/config_vios.py", "# platform script\n")
    w(root, "/opt/qemu-4.1.0/bin/qemu-system-x86_64", b"\x7fELF qemu", 0o755)
    w(root, "/opt/qemu-6.0.0/bin/qemu-system-x86_64", b"\x7fELF qemu", 0o755)
    w(root, "/opt/vpcsu/bin/vpcs", b"\x7fELF vpcs", 0o755)
    w(root, "/opt/ovf/ovfstartup.sh", "#!/bin/sh\n")
    w(root, "/opt/mytools/run.sh", "#!/bin/sh\necho mine\n")
    # accounts: a mysqldump the user made
    w(root, "/root/eve_ng_db.sql", f"""-- MySQL dump
CREATE TABLE `users` (
  `username` varchar(255) NOT NULL,
  `cookie` text,
  `email` text,
  `expiration` int(11) NOT NULL DEFAULT '-1',
  `name` text,
  `password` text NOT NULL,
  `session` int(11) DEFAULT NULL,
  `ip` text,
  `role` text,
  `folder` text,
  `html5` int(11) DEFAULT '1',
  PRIMARY KEY (`username`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8;
INSERT INTO `users` VALUES ('admin','cookie-a','admin@example.com',-1,'Admin','{sha("eve")}',1733400000,'10.0.0.2','admin','/',1),('bob',NULL,'b\\'o@example.com',1767225600,'Bob O''Neil','{sha("bob")}',NULL,NULL,'user','/Bob',0);
CREATE TABLE `pods` (
  `id` int(11) NOT NULL,
  `expiration` int(11) DEFAULT '-1',
  `username` varchar(255) DEFAULT NULL,
  `lab_id` text,
  PRIMARY KEY (`id`)
) ENGINE=InnoDB;
INSERT INTO `pods` VALUES (0,-1,'admin','{L1}'),(1,-1,'bob',NULL);
CREATE TABLE `html5` (
  `username` varchar(255) NOT NULL,
  `token` text
) ENGINE=InnoDB;
INSERT INTO `html5` VALUES ('admin','guac-token');
""")
    # host
    w(root, "/etc/network/interfaces", INTERFACES)
    w(root, "/etc/hostname", "eve-ng\n")
    w(root, "/etc/default/grub", 'GRUB_CMDLINE_LINUX_DEFAULT=""\nGRUB_CMDLINE_LINUX="net.ifnames=0 apparmor=0"\n')
    w(root, "/etc/docker/daemon.json", '{"data-root": "/var/lib/docker"}')
    w(root, "/etc/systemd/system/docker.service.d/eve-ng-4243.conf", "[Service]\nExecStart=\nExecStart=/usr/bin/dockerd -H tcp://127.0.0.1:4243\n")
    w(root, "/etc/systemd/system/multi-user.target.wants/cpulimit.service", "[Service]\n")
    w(root, "/etc/iptables/rules.v4", "*nat\n-A POSTROUTING -s 172.29.129.0/24 -j MASQUERADE\nCOMMIT\n")
    w(root, "/etc/ssh/ssh_host_ed25519_key", "FAKE KEY\n")
    w(root, "/etc/ssh/ssh_host_ed25519_key.pub", "ssh-ed25519 AAAA fake\n")
    docker(root, "eve-gui-server", "latest", CID, f"{L1}-0-3", {"root/notes.txt": "made inside the container"})
    w(root, "/home/eve/project/readme.md", "the owner's own project\n")
    w(root, "/root/.bash_history", "ls\n")


def pnetlab(root):
    w(root, "/opt/unetlab/html/includes/init.php", "<?php\ndefine('VERSION', 'PNET');\n")
    w(root, "/opt/unetlab/html/store/public/index.php", "<?php // store module\n")
    lab = f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<lab name="ospf" id="{P1}" version="1" scripttimeout="300" lock="0" sat="-1" author="admin">
  <topology>
    <nodes>
      <node id="1" name="R1" type="qemu" template="vios" image="vios-15.6" console="telnet" cpu="1" ram="512" ethernet="2" icon="Router.png" config="1">
        <interface id="0" name="Gi0/0" type="ethernet" network_id="1"/>
      </node>
      <node id="2" name="R2" type="qemu" template="vios" image="vios-15.6" console="telnet" cpu="1" ram="512" ethernet="2" icon="Router.png" config="0"/>
    </nodes>
    <networks>
      <network id="1" type="pnet0" name="Net" visibility="1"/>
    </networks>
  </topology>
  <objects><configs><config id="1">{b64('hostname R1')}</config></configs></objects>
</lab>
"""
    w(root, "/opt/unetlab/labs/admin/ospf.unl", lab)
    qcow(root, "/opt/unetlab/addons/qemu/vios-15.6/virtioa.qcow2")
    # run folders: tmp/<lab session>/<node session>
    qcow(root, "/opt/unetlab/tmp/7/21/virtioa.qcow2", "/opt/unetlab/addons/qemu/vios-15.6/virtioa.qcow2", "lab-done")
    w(root, "/opt/unetlab/tmp/7/21/startup-config", "hostname R1\n")
    qcow(root, "/opt/unetlab/tmp/9/30/virtioa.qcow2", "/opt/unetlab/addons/qemu/vios-15.6/virtioa.qcow2")
    w(root, "/opt/unetlab/html/templates/intel/vios.yml", "---\ntype: qemu\nname: vIOS\n")
    w(root, "/root/pnetlab_db.sql", f"""-- MySQL dump of pnetlab_db
CREATE TABLE `users` (
  `username` varchar(255) NOT NULL,
  `cookie` text,
  `email` text,
  `expiration` int(11) DEFAULT '-1',
  `name` text,
  `password` text NOT NULL,
  `session` int(11) DEFAULT NULL,
  `ip` text,
  `role` int(11) DEFAULT NULL,
  `folder` text,
  `html5` int(11) DEFAULT '1',
  `pod` int(11) DEFAULT NULL,
  `lab_session` int(11) DEFAULT NULL,
  `user_status` int(11) DEFAULT '1',
  `user_workspace` text,
  `max_node` int(11) DEFAULT NULL,
  `max_node_lab` int(11) DEFAULT NULL,
  PRIMARY KEY (`username`)
) ENGINE=InnoDB;
INSERT INTO `users` VALUES ('admin',NULL,'a@example.com',-1,'Admin','{sha("pnet")}',NULL,NULL,0,'/admin',1,3,7,1,'/admin',NULL,NULL),('stud',NULL,NULL,-1,'Student','{sha("stud")}',NULL,NULL,2,'/stud',1,4,NULL,0,'/stud',20,5);
CREATE TABLE `user_roles` (
  `user_role_id` int(11) NOT NULL,
  `user_role_name` text,
  `user_role_workspace` text,
  `user_role_ram` int(11) DEFAULT NULL,
  `user_role_cpu` int(11) DEFAULT NULL,
  `user_role_hdd` int(11) DEFAULT NULL
) ENGINE=InnoDB;
INSERT INTO `user_roles` VALUES (1,'administrators','/',NULL,NULL,NULL),(2,'student','/stud',8192,4,50);
CREATE TABLE `lab_sessions` (
  `lab_session_id` int(11) NOT NULL,
  `lab_session_lid` text,
  `lab_session_pod` int(11) DEFAULT NULL,
  `lab_session_joined` text,
  `lab_session_path` text,
  `lab_session_running` int(11) DEFAULT '0'
) ENGINE=InnoDB;
INSERT INTO `lab_sessions` VALUES (7,'{P1}',3,'admin','/admin/ospf.unl',0);
CREATE TABLE `node_sessions` (
  `node_session_id` int(11) NOT NULL,
  `node_session_nid` int(11) DEFAULT NULL,
  `node_session_lab` int(11) DEFAULT NULL,
  `node_session_port` int(11) DEFAULT NULL,
  `node_session_type` text,
  `node_session_pod` int(11) DEFAULT NULL
) ENGINE=InnoDB;
INSERT INTO `node_sessions` VALUES (21,1,7,32769,'qemu',3);
""")
    w(root, "/etc/network/interfaces", INTERFACES)
    w(root, "/etc/hostname", "pnetlab\n")


def gns3(root):
    home = "/home/alice"
    cfg = f"{home}/.config/GNS3/2.2"
    w(root, f"{cfg}/gns3_server.conf", f"""[Server]
host = 0.0.0.0
port = 3080
images_path = {home}/GNS3/images
projects_path = {home}/GNS3/projects
appliances_path = {home}/GNS3/appliances
symbols_path = {home}/GNS3/symbols
configs_path = {home}/GNS3/configs
auth = True
user = alice
password = not-a-real-password
allowed_interfaces = eth0,virbr0
default_nat_interface = virbr0
console_start_port_range = 5000
console_end_port_range = 10000

[Qemu]
enable_kvm = True
require_kvm = True

[IOU]
iourc_path = {home}/.iourc
license_check = True

[Dynamips]
ghost_ios_support = True
""")
    w(root, f"{cfg}/gns3_controller.conf", json.dumps({
        "version": "2.2.44",
        "computes": [{"compute_id": "vm1", "name": "GNS3 VM", "host": "192.168.56.101", "port": 80, "protocol": "http",
                      "user": "gns3", "password": "made-up"}],
        "templates": [
            {"template_id": "t-vios", "template_type": "qemu", "name": "vIOS", "builtin": False, "compute_id": "local",
             "hda_disk_image": "vios.qcow2", "ram": 512, "adapters": 4, "console_type": "telnet", "symbol": ":/symbols/router.svg"},
            {"template_id": "t-cloud", "template_type": "cloud", "name": "Cloud", "builtin": True}],
        "gns3vm": {"enable": True, "engine": "vmware", "vmname": "GNS3 VM", "when_exit": "stop"},
        "iou_license": {"iourc_content": "[license]\nalice-pc = 0123456789abcdef;\n", "license_check": True}}, indent=2))
    w(root, f"{cfg}/gns3_gui.conf", json.dumps({"MainWindow": {"telnet_console_command": "xterm -e telnet %h %p"},
                                                 "Servers": {"remote_servers": [{"host": "10.9.9.9", "port": 3080}]}}))
    w(root, f"{home}/.iourc", "[license]\nalice-pc = 0123456789abcdef;\n")
    qcow(root, f"{home}/GNS3/images/QEMU/vios.qcow2")
    w(root, f"{home}/GNS3/images/QEMU/vios.qcow2.md5sum", "0" * 32)
    w(root, f"{home}/GNS3/images/IOU/L2.bin", b"\x7fELF iou", 0o755)
    w(root, f"{home}/GNS3/images/IOS/c7200.image", b"fake ios")
    w(root, f"{home}/GNS3/appliances/mybox.gns3a", json.dumps({"appliance_id": "x", "name": "My box", "category": "router",
                                                               "vendor_name": "Me", "registry_version": 6}))
    w(root, f"{home}/GNS3/symbols/mine.svg", "<svg/>")
    w(root, f"{home}/GNS3/configs/iou_l2_base_startup-config.txt", "hostname %h\n")
    proj = f"{home}/GNS3/projects/lab1"
    node = lambda nid, name, typ, props, compute="local", console_type="telnet", x=0: {
        "node_id": nid, "name": name, "node_type": typ, "compute_id": compute, "console": 5000 + x,
        "console_type": console_type, "properties": props, "symbol": ":/symbols/router.svg", "x": x * 10, "y": 0, "z": 1,
        "locked": False, "port_name_format": "Ethernet{0}", "port_segment_size": 0, "first_port_name": None,
        "label": {"text": name, "x": 0, "y": -20, "rotation": 0, "style": ""}, "width": 60, "height": 45,
        "template_id": None}
    topo = {"name": "lab1", "project_id": "p-1111", "revision": 9, "version": "2.2.44", "type": "topology",
            "auto_start": False, "auto_close": True, "auto_open": False, "scene_width": 2000, "scene_height": 1000,
            "zoom": 100, "show_grid": False, "snap_to_grid": False, "show_layers": False, "grid_size": 75,
            "show_interface_labels": False, "supplier": None, "variables": [{"name": "LAB", "value": "1"}],
            "topology": {
                "computes": [{"compute_id": "vm1", "name": "GNS3 VM", "host": "192.168.56.101", "port": 80, "protocol": "http"}],
                "drawings": [{"drawing_id": "d1", "svg": "<svg><text>note</text></svg>", "x": 0, "y": 0, "z": 0, "rotation": 0, "locked": False}],
                "nodes": [
                    node(R1, "R1", "qemu", {"hda_disk_image": "vios.qcow2", "ram": 512, "adapters": 4, "linked_clone": True,
                                            "options": "-nographic", "qemu_path": "/usr/bin/qemu-system-x86_64",
                                            "platform": "x86_64", "mac_address": "0c:00:00:00:00:01"}, x=1),
                    node(SW1, "SW1", "iou", {"path": "L2.bin", "application_id": 1, "ethernet_adapters": 2,
                                             "serial_adapters": 1, "nvram": 128, "ram": 256}, x=2),
                    node(R2, "R2", "dynamips", {"image": "c7200.image", "platform": "c7200", "dynamips_id": 1,
                                                "idlepc": "0x60630d08", "slot0": "C7200-IO-FE", "ram": 256}, x=3),
                    node(PC1, "PC1", "vpcs", {}, x=4),
                    node(D1, "D1", "docker", {"image": "alpine:latest", "container_id": GCID, "adapters": 1,
                                              "extra_volumes": ["/data"]}, x=5),
                    node(CL1, "Cloud1", "cloud", {"ports_mapping": [
                        {"interface": "eth0", "name": "eth0", "port_number": 0, "type": "ethernet"},
                        {"interface": "tap0", "name": "tap0", "port_number": 1, "type": "tap"},
                        {"name": "UDP tunnel 1", "port_number": 2, "type": "udp", "lport": 20000, "rhost": "10.0.0.9", "rport": 30000}]},
                        console_type="none", x=6),
                    node(NAT1, "NAT1", "nat", {"ports_mapping": [{"interface": "virbr0", "name": "nat0", "port_number": 0, "type": "ethernet"}]},
                         console_type="none", x=7),
                    node(ES1, "Switch1", "ethernet_switch", {"ports_mapping": [
                        {"name": "Ethernet0", "port_number": 0, "type": "access", "vlan": 10},
                        {"name": "Ethernet1", "port_number": 1, "type": "dot1q", "vlan": 1}]}, console_type="none", x=8),
                    node(FR1, "FR1", "frame_relay_switch", {"mappings": {"1:102": "2:201"}}, console_type="none", x=9),
                    node(VB1, "VB1", "virtualbox", {"vmname": "Win7", "adapters": 1}, console_type="none", x=10),
                    node(R9, "R9", "qemu", {"hda_disk_image": "csr.qcow2"}, compute="vm1", x=11),
                    node(HUB, "Hub1", "ethernet_hub", {"ports_mapping": [{"name": "Ethernet0", "port_number": 0}]},
                         console_type="none", x=12)],
                "links": [
                    {"link_id": "k1", "nodes": [{"node_id": R1, "adapter_number": 0, "port_number": 0},
                                                {"node_id": SW1, "adapter_number": 0, "port_number": 0}],
                     "filters": {"packet_loss": [5]}, "suspend": False, "link_style": {}},
                    {"link_id": "k2", "nodes": [{"node_id": R1, "adapter_number": 1, "port_number": 0},
                                                {"node_id": CL1, "adapter_number": 0, "port_number": 0}],
                     "filters": {}, "suspend": True},
                    {"link_id": "k3", "link_type": "serial", "nodes": [{"node_id": SW1, "adapter_number": 2, "port_number": 0},
                                                                       {"node_id": R2, "adapter_number": 1, "port_number": 0}]}]}}
    w(root, f"{proj}/lab1.gns3", json.dumps(topo, indent=2))
    w(root, f"{proj}/lab1.gns3.backup", json.dumps(topo))
    w(root, f"{proj}/notes.txt", "my lab notes\n")
    qcow(root, f"{proj}/project-files/qemu/{R1}/hda_disk.qcow2", f"{home}/GNS3/images/QEMU/vios.qcow2", "configured")
    w(root, f"{proj}/project-files/qemu/{R1}/qemu.log", "log\n")
    w(root, f"{proj}/project-files/qemu/{R1}/strange.dat", b"??")
    w(root, f"{proj}/project-files/iou/{SW1}/nvram_00001", b"IOU NVRAM")
    w(root, f"{proj}/project-files/iou/{SW1}/startup-config.cfg", "hostname SW1\n")
    w(root, f"{proj}/project-files/iou/{SW1}/vlan.dat-00001", b"VLANDB")
    w(root, f"{proj}/project-files/iou/{SW1}/iou.log", "log\n")
    w(root, f"{proj}/project-files/dynamips/{R2}/configs/i1_startup-config.cfg", "hostname R2\n")
    w(root, f"{proj}/project-files/dynamips/{R2}/c7200_i1_nvram", b"DYN NVRAM")
    w(root, f"{proj}/project-files/dynamips/{R2}/c7200-adv.image-256.ghost", b"ghost")
    w(root, f"{proj}/project-files/vpcs/{PC1}/startup.vpc", "ip 10.0.0.4/24\n")
    w(root, f"{proj}/project-files/docker/{D1}/etc/network/interfaces", "auto eth0\n")
    w(root, f"{proj}/project-files/docker/{D1}/data/kept.txt", "volume data\n")
    w(root, f"{proj}/project-files/captures/R1_Ethernet0_to_SW1_Ethernet0.pcap", b"\xd4\xc3\xb2\xa1fake")
    snap = os.path.join(root, proj.lstrip("/"), "snapshots", "before_011220_120000.gns3project")
    os.makedirs(os.path.dirname(snap), exist_ok=True)
    with zipfile.ZipFile(snap, "w") as z:
        z.writestr("project.gns3", json.dumps(topo))
        z.writestr(f"project-files/vpcs/{PC1}/startup.vpc", "ip 10.0.0.4/24\n")
    w(root, f"{home}/Documents/cv.txt", "alice's own file\n")
    w(root, "/etc/libvirt/qemu/networks/default.xml", """<network>
  <name>default</name>
  <forward mode='nat'/>
  <bridge name='virbr0' stp='on' delay='0'/>
  <ip address='192.168.122.1' netmask='255.255.255.0'><dhcp><range start='192.168.122.2' end='192.168.122.254'/></dhcp></ip>
</network>
""")
    w(root, "/etc/netplan/01-netcfg.yaml", "network:\n  version: 2\n  ethernets:\n    eth0:\n      dhcp4: true\n")
    w(root, "/etc/hostname", "alice-pc\n")
    docker(root, "alpine", "latest", GCID, "D1-1", {"root/.ash_history": "ls\n"})
    # GNS3 3.x keeps users, templates and computes in a SQLite database
    db = os.path.join(root, "home/bob/.config/GNS3/3.0/gns3_controller.db")
    os.makedirs(os.path.dirname(db), exist_ok=True)
    con = sqlite3.connect(db)
    con.executescript("""
CREATE TABLE users (user_id TEXT PRIMARY KEY, username TEXT, email TEXT, full_name TEXT, hashed_password TEXT,
                    is_active BOOLEAN, is_superadmin BOOLEAN);
INSERT INTO users VALUES ('u1', 'admin', 'admin@example.com', 'Admin', '$2b$12$abcdefghijklmnopqrstuuMadeUpHashValue012345678901234', 1, 1);
CREATE TABLE user_groups (user_group_id TEXT PRIMARY KEY, name TEXT, is_builtin BOOLEAN);
INSERT INTO user_groups VALUES ('g1', 'Students', 0);
CREATE TABLE templates (template_id TEXT PRIMARY KEY, name TEXT, template_type TEXT, compute_id TEXT);
INSERT INTO templates VALUES ('t1', 'Alpine', 'docker', 'local');
CREATE TABLE computes (compute_id TEXT PRIMARY KEY, name TEXT, protocol TEXT, host TEXT, port INTEGER, user TEXT, password TEXT);
INSERT INTO computes VALUES ('c1', 'Remote', 'http', '10.1.1.1', 3080, 'gns3', 'made-up');
""")
    con.commit()
    con.close()


def main():
    for name, fn in (("eve", eve), ("pnetlab", pnetlab), ("gns3", gns3)):
        root = os.path.join(HERE, name)
        shutil.rmtree(root, ignore_errors=True)
        fn(root)
        print("made", root)


if __name__ == "__main__":
    main()
