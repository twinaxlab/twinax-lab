"""cfgrunner.py: a saved config reaches a device of every family by its definition's method, and a running config comes
back into the lab. Every console family talks to a scripted device here (one per CLI dialect, with no real waiting: the
clock is the test's own); every config-disk family's disk is built by agent/cfgdisk.py and read back by a parser of
its own. Nothing here needs an image, a network or a root account."""
import base64, gzip, hashlib, io, os, re, shutil, socket, struct, subprocess, sys, tarfile, tempfile, threading, time, types, unittest
import xml.etree.ElementTree as ET
from unittest import mock
from unittest.mock import patch

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", ".."))
sys.path.insert(0, os.path.join(HERE, "..", "..", "agent"))
import cfgdisk, cfgrunner, devdefs

LAB_ID = "11111111-2222-3333-4444-555555555555"
FAMILIES = devdefs.names()
APPLY = {n: devdefs.apply_method(n) for n in FAMILIES}
EXPORT = {n: devdefs.export_method(n) for n in FAMILIES}
# the ASAv's typed way before G step 3 (it takes a day0 CD now): the runner's enable-secret path an ASA family typed into
# still takes, kept here as the method that walks it
ASA_TYPED = {"kind": "console", "phase": "after_boot", "access": "node_settings", "format": "asa_cli", "privilege": "enable",
             "steps": [{"expect": r"(?m)^[^\r\n#>()]+#[ \t]*\r?$", "send": "configure terminal"},
                       {"optional": True, "expect": r"\[A\]sk later:", "send": "N"},
                       {"expect": r"\(config[^)]*\)#", "send_lines": "startup_config", "line_expect": r"\r?\n"},
                       {"send": "end", "expect": r"(?m)^[^\r\n#>()]+#[ \t]*\r?$"},
                       {"send": "write memory", "expect": r"(?m)^[^\r\n#>()]+#[ \t]*\r?$"}]}



def held_port(test, addr="127.0.0.1"):
    """A TCP port the system gives, held (bound, never listening, SO_REUSEADDR) until the test ends (as test_dynrun's):
    a program binds it beside the hold, a connection to it is refused, and no other run can take it in between."""
    s = socket.socket()
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    s.bind((addr, 0))
    test.addCleanup(s.close)
    return s.getsockname()[1]


class Clock:
    """The test's own time: a wait costs nothing and still ends."""
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


# ---------------------------------------------------------------- scripted devices
class Device:
    """A device's console: it echoes what is typed, answers a line, and shows its prompt again. `recv` gives what it
    printed; with nothing to give, the clock moves on by the wait."""
    name, echo, enter_echo = "dev", True, True             # (`stty -echo` on a real terminal: no line end at Enter either)

    def __init__(self, clock, user=None, password=None, enable=None, running=""):
        self.clock, self.out, self.line = clock, bytearray(), ""
        self.user, self.password, self.enable = user, password, enable
        self.running, self.applied, self.typed, self.saved, self.closed = running, [], [], False, False
        self.mode = "login" if user is not None else self.first_mode
        self.ask = None                                    # a pending question: ("password" | "enable" | "confirm", ...)
        self.failed_logins = 0
        self.boot()

    first_mode = "exec"

    def boot(self):
        self.say(self.prompt())

    def echoes(self, new):
        if new and self.echo and not (self.ask and self.ask[0] in ("password", "enable")):
            self.say(new)

    # the link's two calls
    def send(self, data):
        new = ""                                           # typed and not yet echoed: a console echoes before any Enter
        for ch in data.decode("utf-8", "replace"):
            if ch == "\r" or ch == "\n":
                line, self.line = self.line, ""
                self.echoes(new)
                new = ""
                if self.enter_echo:
                    self.say("\r\n")
                self.typed.append(line)
                self.answer(line)
                self.say(self.prompt())
            elif ord(ch) < 0x20:
                self.key(ch)
                self.say(self.prompt())
            else:
                self.line += ch
                new += ch
        self.echoes(new)

    def recv(self, timeout):
        if self.closed:
            raise cfgrunner.Unreachable("the console closed")
        if not self.out:
            self.clock.t += timeout
            return b""
        data, self.out = bytes(self.out), bytearray()
        return data

    def close(self):
        pass

    def say(self, text):
        self.out += text.replace("\n", "\r\n").replace("\r\r\n", "\r\n").encode()

    # the device's own logic
    def answer(self, line):
        if self.mode == "login":
            if self.ask and self.ask[0] == "password":
                ok = self.ask[1].split("+")[0] == self.user and line == (self.password or "")
                self.ask = None
                if ok:
                    self.mode = self.first_mode
                else:
                    self.failed_logins += 1
                    self.say("Login incorrect\n")
            elif line.strip():
                if self.password is None and line.split("+")[0] == self.user:
                    self.mode = self.first_mode
                else:
                    self.ask = ("password", line)
            return
        if self.ask and self.ask[0] == "enable":
            self.ask = None
            if line == self.enable:
                self.mode = "priv"
            else:
                self.say("% Bad secrets\n")
            return
        self.command(line.strip())

    def key(self, ch):
        pass

    def prompt(self):
        if self.mode == "login":
            return "Password: " if self.ask else f"{self.name} login: "
        if self.ask and self.ask[0] == "enable":
            return "Password: "
        return self.prompts[self.mode]


class Ios(Device):
    """IOS-shaped CLIs: user and privileged exec, a config mode whose lines are kept, a running config that prints."""
    name, first_mode = "R1", "user"
    prompts = {"user": "R1>", "priv": "R1#", "config": "R1(config)#"}
    show = ("more system:running-config", "show running-config")
    quiet = ("terminal length 0", "terminal pager 0", "no page", "paginate false")
    enter, leave = ("configure terminal", "configure", "config"), ("end", "commit and-quit")
    head, tail = "Building configuration...\n\nCurrent configuration : 99 bytes\n", ""

    def command(self, line):
        if self.mode == "config":
            if line in self.leave:
                self.mode = "priv"
                if line == "commit and-quit":
                    self.saved = True
                    self.say("Commit complete.\n")
            elif line:
                self.applied.append(line)
                if line.startswith("bogus"):
                    self.say("% Invalid input detected at '^' marker.\n")
            return
        if line == "enable" and self.mode == "user":
            if self.enable is None:
                self.mode = "priv"
            else:
                self.ask = ("enable",)
        elif self.mode == "user" and line:
            self.say("% Invalid input detected at '^' marker.\n")
        elif line in self.show:
            self.say(self.head + self.running + self.tail)
        elif line in self.enter:
            self.mode = "config"
        elif line == "show privilege":
            self.say("Current privilege level is 15\n")
        elif line == "copy running-config startup-config":
            self.saved = True
            self.after_copy()
        elif line == "write memory":
            self.saved = True
            self.say("Configuration changes will take time to process, please be patient.\n[Success]\n")
        elif line == "exit":
            self.mode = "login" if self.user is not None else "user"
        elif line == "disable" and self.mode == "priv":
            self.mode = "user"
        elif line and line not in self.quiet:
            self.say("% Invalid input detected at '^' marker.\n")

    def after_copy(self):
        self.say("Copy completed successfully.\n")

    def key(self, ch):
        if ch == "\x1a" and self.mode == "config":
            self.mode = "priv"


class Asa(Ios):
    name = "ciscoasa"
    prompts = {"user": "ciscoasa> ", "priv": "ciscoasa# ", "config": "ciscoasa(config)# "}
    head, tail = "", ""

    def after_copy(self):
        self.ask = ("confirm",)

    def answer(self, line):
        if self.ask and self.ask[0] == "confirm":
            self.ask = None
            self.say("Cryptochecksum: 1234\n\n1234 bytes copied in 0.2 secs\n")
            return
        super().answer(line)

    def prompt(self):
        if self.ask and self.ask[0] == "confirm":
            return "Source filename [running-config]? "
        return super().prompt()


class FreshAsa(Asa):
    """An ASAv never set up: its first `enable` asks to set the secret and to repeat it; its first `configure terminal`
    asks about anonymous reporting (lane proof 12-07)."""
    reported = False

    def command(self, line):
        if line == "enable" and self.mode == "user" and self.enable is None:
            self.ask = ("set",)
            self.say("The enable password is not set.  Please set it now.\n")
            return
        if line in self.enter and self.mode == "priv" and not self.reported:
            self.ask = ("report",)
            return
        super().command(line)

    def answer(self, line):
        if self.ask and self.ask[0] == "set":
            self.ask = ("repeat", line) if line else ("set",)
            if not line:
                self.say("enable password cannot be removed\n")
            return
        if self.ask and self.ask[0] == "repeat":
            first, self.ask = self.ask[1], None
            if line == first:
                self.enable, self.mode = line, "priv"
            else:
                self.say("Passwords do not match\n")
                self.ask = ("set",)
            return
        if self.ask and self.ask[0] == "report":
            self.ask, self.reported, self.mode = None, True, "config"
            return
        super().answer(line)

    def prompt(self):
        if self.ask and self.ask[0] in ("set", "repeat", "report"):
            return {"set": "Enter  Password: ", "repeat": "Repeat Password: ",
                    "report": "Would you like to enable anonymous error reporting to help improve\nthe product? [Y]es, [N]o, [A]sk later: "}[self.ask[0]]
        return super().prompt()


class Eos(Ios):
    name = "veos"
    prompts = {"user": "veos>", "priv": "veos#", "config": "veos(config)#"}
    head = ""


class ZtpEos(Eos):
    """A fresh vEOS as 4.29.2F is (12-21, A27): zero touch runs, a save is refused while it does, and `zerotouch disable`
    reboots it (nothing typed before is kept) to its sign-in. `sticks`: False, zero touch is on again after the boot."""
    ztp, sticks, boots, on, title = True, True, 0, "Active", "ZeroTouch Mode"     # the words: not seen live yet (A27)

    def command(self, line):
        if line == "show zerotouch" and self.mode == "priv":
            self.say(f"{self.title}: {self.on if self.ztp else 'Disabled'}\nScript Exit Status: Unknown\n")
        elif line == "zerotouch disable" and self.mode == "priv":
            self.ztp, self.boots, self.applied, self.saved = not self.sticks, self.boots + 1, [], False
            self.user, self.mode = self.user or "admin", "login"
            self.say("Restarting system\n[    1.103470] Linux version 4.19.142\nAristaNetworks EOS\n")
        elif line == "copy running-config startup-config" and self.ztp:
            self.say("% Cannot copy to startup-config when ZeroTouch is enabled\n")
        else:
            super().command(line)


class Nxos(Ios):
    name = "switch"
    prompts = {"user": "switch> ", "priv": "switch# ", "config": "switch(config)# "}
    head = "\n"
    first_mode = "priv"


class Xr(Ios):
    name = "ios"
    prompts = {"user": "RP/0/0/CPU0:ios>", "priv": "RP/0/0/CPU0:ios#", "config": "RP/0/0/CPU0:ios(config)#"}
    head = "Building configuration...\n"
    first_mode = "priv"


class Plain(Ios):
    """AOS-CX and the SD-WAN CLIs: the config prints as it is, with nothing around it."""
    name = "sw"
    prompts = {"user": "sw> ", "priv": "sw# ", "config": "sw(config)# "}
    head = ""
    first_mode = "priv"


class Junos(Device):
    name, first_mode = "Amnesiac (ttyu0)\n\n", "shell"
    prompts = {"shell": "root@:~ # ", "cli": "root> ", "config": "[edit]\nroot# ", "load": ""}

    def __init__(self, *a, cds=("cd0", "vtbd0", "vtbd1"), **k):
        self.cds, self.mounted, self.loaded = cds, None, []
        super().__init__(*a, **k)

    def prompt(self):
        if self.mode == "login":
            return "Password:" if self.ask else "login: "
        return self.prompts[self.mode]

    def command(self, line):
        if self.mode == "load":
            self.loaded.append(line)
            return
        if self.mode == "shell":
            m = re.fullmatch(r"mount -t cd9660 /dev/(\w+) /mnt", line)
            if m:
                if m.group(1) in self.cds:
                    self.mounted = m.group(1)
                else:
                    self.say(f"mount_cd9660: /dev/{m.group(1)}: No such file or directory\n")
            elif line == "cli":
                self.mode = "cli"
            elif line == "exit":
                self.mode = "login" if self.user is not None else "shell"
        elif self.mode == "cli":
            if line.startswith("configure"):
                self.mode = "config"
                self.say("Entering configuration mode\n\n")
            elif line == "set cli screen-length 0":
                self.say("Screen length set to 0\n\n")
            elif line.startswith("show configuration"):
                self.say(self.running + "\n{master:0}\n" if "display set" in line else self.running + "\n")
            elif line == "exit":
                self.mode = "shell"
        elif self.mode == "config":
            if line == "load set /mnt/juniper.conf":
                self.applied.append("disk:" + str(self.mounted))
                self.say("load complete\n\n" if self.mounted else "error: could not open /mnt/juniper.conf\n")
            elif line == "load override /dev/null":
                self.say("load complete\n\n")
            elif line == "load set terminal":
                self.mode = "load"
                self.say("[Type ^D at a new line to end input]\n")
            elif line == "commit":
                self.saved = True
                self.say("commit complete\n\n")
            elif line == "exit":
                self.mode = "cli"
                self.say("Exiting configuration mode\n\n")
            elif line.startswith("wildcard range delete"):
                self.applied.append(line)

    def key(self, ch):
        if ch == "\x04" and self.mode == "load":
            self.applied += self.loaded
            self.mode = "config"
            self.say("load complete\n\n")


class Vyos(Device):
    name, first_mode = "vyos", "exec"
    prompts = {"exec": "vyos@vyos:~$ ", "config": "[edit]\nvyos@vyos# "}

    def command(self, line):
        if self.mode == "exec":
            if line == "configure":
                self.mode = "config"
            elif line == "show configuration commands":
                self.say(self.running)
            elif line == "exit" and self.user is not None:
                self.mode = "login"
        elif line == "exit":
            self.mode = "exec"
        elif line in ("commit", "save"):
            self.saved = self.saved or line == "save"
        elif line:
            self.applied.append(line)


class Mikrotik(Device):
    """RouterOS (Mikrotik's CLI manual): the prompt names the menu the console is in, `[admin@MikroTik] /ip/address> `, and
    `[admin@MikroTik] > ` at the top; a line of menu words moves into that menu (from the top when it starts with `/`), a
    command runs in it and leaves it there; a line that ends with a backslash goes on in the next one, under the
    continuation prompt `\\... `; `/` goes back to the top, `..` one menu up; a `#` line is a comment."""
    name, first_mode, old = "MikroTik", "exec", False
    verbs = {"add", "set", "remove", "print", "export", "enable", "disable", "edit", "find", "unset", "move", "reset",
             "comment", "reboot", "shutdown", "quit", "import", "monitor"}

    def __init__(self, *a, **k):
        self.path, self.cont, self.commands = "", None, []           # the menu it is in; a line still going on; (menu, command)
        super().__init__(*a, **k)

    def prompt(self):
        if self.mode == "login":
            return "Password: " if self.ask else "MikroTik Login: "
        if self.cont is not None:
            return "\\... "
        return f"\x1b[9999B[admin@MikroTik] {self.path}> "             # RouterOS draws its prompt with cursor moves

    def command(self, line):
        if self.cont is not None:
            line, self.cont = self.cont + " " + line, None
        if line.endswith("\\"):
            self.cont = line[:-1].rstrip()
            return
        if not line or line.startswith("#"):
            return
        if line == "/export show-sensitive" and not self.old:          # version 7 leaves the secrets out unless asked for them
            self.say(self.running)
        elif line == "/export show-sensitive":
            self.say("expected end of command (line 1 column 9)\n")
        elif line == "/export":                                         # version 6 prints them, and knows no such word
            self.say(self.running if self.old else re.sub(r" secret=\S+", "", self.running))
        elif line == "/quit":
            self.mode, self.path = ("login" if self.user is not None else "exec"), ""
        elif line == "exit":
            self.say("bad command name exit (line 1 column 1)\n")
        elif line == "/":
            self.path = ""
        elif line == "..":
            self.path = self.path.rsplit("/", 1)[0]
        else:
            absolute = line.startswith("/")
            words = (line[1:] if absolute else line).split()
            n = 0
            while n < len(words) and "=" not in words[n] and words[n] not in self.verbs and not words[n].startswith(":"):
                n += 1
            menu = ([] if absolute else [p for p in self.path.split("/") if p]) + [p for w in words[:n] for p in w.split("/") if p]
            if n == len(words):
                self.path = "/" + "/".join(menu) if menu else ""
            else:
                self.commands.append(("/" + "/".join(menu), " ".join(words[n:])))
            self.applied.append(line)


class Sros(Device):
    name, first_mode = "vRR", "exec"
    prompts = {"exec": "*A:vRR# "}

    def prompt(self):
        if self.mode == "login":
            return "Password: " if self.ask else "Login: "
        return self.prompts[self.mode]

    def command(self, line):
        if line == "admin display-config":
            self.say("# TiMOS-B-20.10.R1 both/x86_64 Nokia 7750 SR\n" + self.running + "# Finished THU DEC 05 10:00:00 2026 UTC\n")
        elif line == "logout" and self.user is not None:
            self.mode = "login"


class Panos(Device):
    name, first_mode = "PA-VM", "exec"
    prompts = {"exec": "admin@PA-VM> "}

    def command(self, line):
        if line == "show config running":
            self.say('<response status="success"><result>' + self.running.strip() + "</result></response>\n")


class Pfsense(Device):
    """pfSense on its console (its rc.bootup and config.console.inc). A boot whose interfaces are not assigned asks, round
    after round until they are: VLANs [y|n], the WAN interface (an empty answer ends the round with nothing assigned, so
    the questions come again), the LAN interface (empty: none), then whether to proceed. Then the menu; option 8 is a root
    shell whose prompt ends in `: `. `running` is /conf/config.xml; what it runs (`active`) is read from that file at a
    restart (Netgate: edit /conf/config.xml, remove /tmp/config.cache, reboot). `disk` is the config CD's config.xml."""
    name, first_mode = "pfSense", "menu"
    vlans_q = "Should VLANs be set up now [y|n]? "                   # older releases: "Do you want to set up VLANs now [y|n]? "
    ifaces = ("vtnet0", "vtnet1")
    round_text = ("\nDefault interfaces not found -- Running interface assignment option.\n\nValid interfaces are:\n\n"
                  "vtnet0   52:54:00:00:01:00   (up) VirtIO Networking Adapter\nvtnet1   52:54:00:00:01:01   (up) VirtIO Networking Adapter\n\n"
                  "Do VLANs need to be set up first?\n")

    def __init__(self, *a, assigned=True, disk=None, **k):
        self.first_mode = "menu" if assigned else "vlans"
        self.disk, self.mounted, self.cache, self.rebooted, self.wan, self.lan = disk, False, True, False, None, None
        super().__init__(*a, **k)
        self.active = self.running

    def boot(self):
        self.say(self.round_text if self.mode == "vlans" else "")
        super().boot()

    def prompt(self):
        return {"vlans": self.vlans_q, "wan": "\nEnter the WAN interface name or 'a' for auto-detection \n(vtnet0 vtnet1 or a): ",
                "lan": "\nEnter the LAN interface name or 'a' for auto-detection \nNOTE: this enables full Firewalling/NAT mode.\n(vtnet1 a or nothing if finished): ",
                "proceed": f"\nThe interfaces will be assigned as follows: \n\nWAN  -> {self.wan}\n" + (f"LAN  -> {self.lan}\n" if self.lan else "") + "\nDo you want to proceed [y|n]? ",
                "menu": "\n 0) Logout (SSH only)                  9) pfTop\n 5) Reboot system                     14) Enable Secure Shell (sshd)\n 8) Shell\n\nEnter an option: ",
                "shell": "[2.7.2-RELEASE][root@pfSense.home.arpa]/root: ", "down": ""}[self.mode]

    def again(self):
        self.mode, self.wan, self.lan = "vlans", None, None
        self.say(self.round_text)

    def command(self, line):
        if self.mode == "vlans":
            self.mode = "wan"                                       # `y` would start the VLAN questions, which no step asks for
        elif self.mode == "wan":
            if line == "":
                self.again()                                        # nothing assigned: the boot asks again
            elif line in self.ifaces:
                self.wan, self.mode = line, "lan"
            else:
                self.say(f"\nInvalid interface name '{line}'\n")
        elif self.mode == "lan":
            if line == "" or (line in self.ifaces and line != self.wan):
                self.lan, self.mode = line or None, "proceed"
            else:
                self.say(f"\nInvalid interface name '{line}'\n")
        elif self.mode == "proceed":
            if line in ("y", "Y"):
                self.say("\nWriting configuration...done.\nOne moment while the settings are reloading... done!\n")
                self.mode = "menu"
            else:
                self.again()
        elif self.mode == "menu" and line == "8":
            self.mode = "shell"
        elif self.mode == "shell":
            if line == "cat /conf/config.xml":
                self.say(self.running)
            elif line == "exit":
                self.mode = "menu"
            elif line:
                self.applied.append(line)
                self.shell(line)

    def shell(self, line):
        if line == "mount -t cd9660 /dev/cd0 /mnt":
            if self.disk is None:
                self.say("mount_cd9660: /dev/cd0: No such file or directory\n")
            self.mounted = self.disk is not None
        elif line in ("cp /mnt/config.xml /conf/config.xml", "cp /mnt/config.xml /conf/"):
            if self.mounted:
                self.running = self.disk
            else:
                self.say("cp: /mnt/config.xml: No such file or directory\n")
        elif line in ("rm /tmp/config.cache", "rm -f /tmp/config.cache"):
            self.cache = False
        elif line == "reboot":
            self.say("Stopping package services...\nWaiting (max 60 seconds) for system process `vnlru' to stop... done\nUptime: 2m14s\nRebooting...\n")
            self.mode, self.rebooted, self.active = "down", True, self.running


class Vpcs(Device):
    name, first_mode = "PC1", "exec"
    prompts = {"exec": "PC1> "}
    folder = None

    def command(self, line):
        if line.startswith("save ") and self.folder:
            with open(os.path.join(self.folder, line.split()[1]), "w") as f:
                f.write(self.running)
            self.say(f"Saving startup configuration to {line.split()[1]}\n.  done\n")
        elif line == "show ip":
            self.say("\nNAME        : PC1[1]\nIP/MASK     : 10.0.0.5/24\nGATEWAY     : 10.0.0.1\nDNS         : 9.9.9.9\nMAC         : 00:50:79:66:68:00\n"
                     "LPORT       : 20000\nRHOST:PORT  : 127.0.0.1:30000\nMTU         : 1500\n\n")


class Fresh(Ios):
    """A Catalyst 9000V that did not read its config disk (an older image only copies the file to bootflash), at its first
    boot as IOS XE runs it (and the reference script waits for it): the setup question; with no enable secret yet
    (`asks_secret`), the secret, its confirmation, then the script made of it with three choices, `Enter your selection
    [2]` (2 saves it); `Press RETURN to get started!`, and nothing more until Return. `reload` asks `Save? [yes/no]` when
    the running config was changed (`modified`), then `[confirm]`, a second `[confirm]` on a stack's active unit
    (`confirms=2`), then logs %SYS-5-RELOAD and goes down (`logs_reload=False`: a device that never reloads)."""
    prompts = {"user": "Switch>", "priv": "Switch#", "config": "Switch(config)#"}

    def __init__(self, *a, asks_secret=True, confirms=1, modified=False, logs_reload=True, **k):
        self.asks_secret, self.confirms, self.modified, self.logs_reload = asks_secret, confirms, modified, logs_reload
        self.reloaded, self.kept_running = False, False
        super().__init__(*a, **k)

    def boot(self):
        self.stage = "dialog"
        self.say("\n         --- System Configuration Dialog ---\n\n" + self.prompt())

    def answer(self, line):
        if self.stage == "dialog":
            if line == "no" and self.asks_secret:
                self.stage = "secret"
                self.say("\nThe enable secret protects privileged EXEC and configuration modes.\n"
                         "-------------------------------------------------\n")
            elif line == "no":
                self.stage = "return"
                self.say("\n\nPress RETURN to get started!\n\n\n")
        elif self.stage == "secret":
            self.secret, self.stage = line, "confirm"
        elif self.stage == "confirm":
            if line != self.secret:
                self.stage = "secret"
                self.say("% Secrets do not match\n")
                return
            self.stage = "selection"
            self.say(f"\nThe following configuration command script was created:\n\nenable secret 9 $9$x{len(line)}\n!\nend\n\n\n"
                     "[0] Go to the IOS command prompt without saving this config.\n[1] Return back to the setup without saving this config.\n"
                     "[2] Save this configuration to nvram and exit.\n\n")
        elif self.stage == "selection":
            if line in ("2", ""):
                self.enable, self.stage = self.secret, "return"
                self.say("Building configuration...\n[OK]\nUse the enabled mode 'configure' command to modify this configuration.\n\n\n"
                         "Press RETURN to get started!\n\n\n")
            elif line == "0":
                self.stage = "return"
                self.say("\n\nPress RETURN to get started!\n\n\n")
            else:
                self.stage = "dialog"
        elif self.stage == "return":
            self.stage = "up"
        elif self.stage == "dest":
            self.stage, self.saved = "up", True
            self.say("\n1234 bytes copied in 0.120 secs\n")
        elif self.stage == "save":
            self.kept_running, self.stage = line == "yes", "confirm1"
        elif self.stage in ("confirm1", "confirm2"):
            if line not in ("", "y"):
                self.stage = "up"
            elif self.stage == "confirm1" and self.confirms > 1:
                self.stage = "confirm2"
            elif self.logs_reload:
                self.stage, self.reloaded = "down", True
                self.say("\n*Dec  5 10:00:00.123: %SYS-5-RELOAD: Reload requested by console. Reload Reason: Reload Command.\n")
            else:
                self.stage = "down"
        elif self.stage == "down":
            pass
        elif line == "copy bootflash:iosxe_config.txt startup-config":
            self.stage = "dest"
        elif line == "reload" and self.mode == "priv":
            self.stage = "save" if self.modified else "confirm1"
        else:
            super().answer(line)

    def prompt(self):
        if self.stage in ("up",):
            return super().prompt()
        return {"dialog": "Would you like to enter the initial configuration dialog? [yes/no]: ", "secret": "  Enter enable secret: ",
                "confirm": "  Confirm enable secret: ", "selection": "Enter your selection [2]: ", "return": "", "down": "",
                "dest": "Destination filename [startup-config]? ", "save": "System configuration has been modified. Save? [yes/no]: ",
                "confirm1": "Proceed with reload? [confirm]",
                "confirm2": "Reload command is being issued on Active unit, this will reload the whole stack\nProceed with reload? [confirm]"}[self.stage]


IOS_RUN = "!\nversion 15.9\nhostname R1\n!\ninterface GigabitEthernet0/0\n description uplink #\n ip address 10.0.0.1 255.255.255.0\n!\nend\n"
SET_RUN = "set system host-name vmx1\nset interfaces ge-0/0/0 unit 0 family inet address 10.0.0.1/24\n"
HIER_RUN = "system {\n    host-name vsrx1;\n}\ninterfaces {\n    ge-0/0/0 {\n        unit 0;\n    }\n}\n"
# format -> (the scripted device, what it holds as its running config, what the lab must keep of it)
DIALECT = {
    "ios_cli": (Ios, IOS_RUN, IOS_RUN),
    "asa_cli": (Asa, ": Saved\n:\nASA Version 9.16(4)\n!\nhostname ciscoasa\n: end\n", ": Saved\n:\nASA Version 9.16(4)\n!\nhostname ciscoasa\n: end\n"),
    "eos_cli": (Eos, "! Command: show running-config\n! device: veos (vEOS, EOS-4.28)\n!\nhostname veos\n!\nend\n",
                "! Command: show running-config\n! device: veos (vEOS, EOS-4.28)\n!\nhostname veos\n!\nend\n"),
    "nxos_cli": (Nxos, "!Command: show running-config\n!Running configuration last done at: Sat Dec  5\n\nversion 9.3(5)\n"
                       "2026 Dec  5 10:00:01 switch %ETHPORT-5-IF_UP: Interface Ethernet1/1 is up\nhostname switch\n",
                 "!Command: show running-config\n!Running configuration last done at: Sat Dec  5\n\nversion 9.3(5)\nhostname switch\n"),
    "iosxr_cli": (Xr, "!! IOS XR Configuration 6.1.3\nhostname ios\nRP/0/0/CPU0:Dec 15 10:00:00.123 : config[65710]: %MGBL-SYS-5-CONFIG_I : Configured from console\n!\nend\n",
                  "!! IOS XR Configuration 6.1.3\nhostname ios\n!\nend\n"),
    "aoscx_cli": (Plain, "hostname sw\n!\ninterface 1/1/1\n    no shutdown\n", "hostname sw\n!\ninterface 1/1/1\n    no shutdown\n"),
    "viptela_cli": (Plain, "system\n host-name sw\n!\nvpn 0\n interface ge0/0\n", "system\n host-name sw\n!\nvpn 0\n interface ge0/0\n"),
    "junos_set": (Junos, SET_RUN, SET_RUN),
    "junos_hierarchical": (Junos, HIER_RUN, HIER_RUN),
    "vyos_set": (Vyos, "set system host-name 'vyos'\nset interfaces ethernet eth0 address '10.0.0.1/24'\n",
                 "set system host-name 'vyos'\nset interfaces ethernet eth0 address '10.0.0.1/24'\n"),
    "routeros_script": (Mikrotik, "# dec/05/2026 by RouterOS 7.11\n/system identity\nset name=r1\n", "# dec/05/2026 by RouterOS 7.11\n/system identity\nset name=r1\n"),
    "sros_classic": (Sros, "exit all\nconfigure\n    system\n        name \"vRR\"\n    exit\nexit all\n",
                     "# TiMOS-B-20.10.R1 both/x86_64 Nokia 7750 SR\nexit all\nconfigure\n    system\n        name \"vRR\"\n    exit\nexit all\n"),
    "panos_xml": (Panos, '<config version="10.1.0"><devices><entry name="localhost.localdomain"/></devices></config>\n',
                  '<config version="10.1.0"><devices><entry name="localhost.localdomain"/></devices></config>\n'),
    "pfsense_xml": (Pfsense, '<?xml version="1.0"?>\n<pfsense>\n  <version>23.3</version>\n</pfsense>\n', '<?xml version="1.0"?>\n<pfsense>\n  <version>23.3</version>\n</pfsense>\n'),
}
CONFIG = "hostname R9\ninterface Loopback0\n ip address 9.9.9.9 255.255.255.255\n"
# the lines a Docker device's saved config holds (its family runs each `ip` line in the container's network), in the order a
# script on a fresh namespace with one `eth0` can run them all
DOCKER_LINES = ["ip link set eth0 up", "ip link set dev eth0 mtu 1400", "ip link set dev eth0 address 02:00:00:00:00:01",
                "ip addr add 10.0.0.2/24 dev eth0", "ip a add 10.0.0.3/24 brd + dev eth0 label eth0:1", "ip address add 10.0.0.4/24 dev eth0 noprefixroute",
                "ip -4 addr add 10.0.0.5/32 dev eth0 scope host", "ip -6 addr add 2001:db8::2/64 dev eth0 nodad",
                "ip route add default via 10.0.0.1", "ip r add 10.1.0.0/16 via 10.0.0.1 dev eth0 metric 5",
                "ip route replace 10.1.0.0/16 via 10.0.0.9 proto static", "ip route add 10.2.0.0/16 dev eth0 src 10.0.0.2 table 100",
                "ip -6 route add default via 2001:db8::1 dev eth0", "ip route del 10.1.0.0/16",
                "ip neigh add 10.0.0.7 lladdr 00:11:22:33:44:55 dev eth0 nud permanent", "ip neigh replace 10.0.0.7 lladdr 00:11:22:33:44:66 dev eth0",
                "ip neigh del 10.0.0.7 dev eth0", "ip rule add from 10.0.0.0/24 table 100 pref 10", "ip rule del from 10.0.0.0/24 table 100 pref 10",
                "ip addr del 10.0.0.3/24 dev eth0", "ip addr flush dev eth0", "ip link set eth0 down", "ip link set eth0 name wan0"]
# the forms EVE ran that the Docker family keeps (bridges, VLANs, VXLAN, tunnels, veth pairs, macvlan/ipvlan, bonds, bridge
# ports, multicast addresses, multipath routes), in an order one script on a fresh namespace with `eth0` up can run them
ADDED_LINES = [
    "ip link add name br0 type bridge",
    "ip link add dum1 type dummy",
    "ip link set dum1 master br0",
    "ip link set dev dum1 type bridge_slave cost 10 priority 5 learning off hairpin on",
    "ip link set dum1 nomaster",
    "ip link add link eth0 name eth0.10 type vlan id 10 protocol 802.1Q",
    "ip link add link eth0 name eth0.20 type vlan id 20 protocol 802.1ad",
    "ip link add vx0 type vxlan id 42 remote 10.0.0.9 local 10.0.0.2 dstport 4789 dev eth0",
    "ip link add vx1 type vxlan id 43 group 239.1.1.1 dstport 4789 dev eth0",
    "ip link add gre1 type gre remote 10.0.0.9 local 10.0.0.2 ttl 64 key 5",
    "ip link add gtap1 type gretap remote 10.0.0.9 local 10.0.0.2 ttl 64",
    "ip link add ip6g1 type ip6gre remote 2001:db8::9 local 2001:db8::2 ttl 64",
    "ip link add ipip1 type ipip remote 10.0.0.9 local 10.0.0.2 ttl 64",
    "ip link add sit1 type sit remote 10.0.0.9 local 10.0.0.2 ttl 64",
    "ip link add v0 type veth peer name v1",
    "ip link add link eth0 name mv0 type macvlan mode bridge",
    "ip link add dum2 type dummy",
    "ip link add link dum2 name ipv0 type ipvlan mode l2",
    "ip link add bond0 type bond mode active-backup",
    "ip tunnel add t0 mode gre remote 10.0.0.8 local 10.0.0.2 ttl 64 key 6",
    "ip tunnel change t0 mode gre remote 10.0.0.7 local 10.0.0.2 ttl 32 key 6",
    "ip tunnel del t0",
    "ip tunnel add t1 mode ipip remote 10.0.0.8 local 10.0.0.2",
    "ip tunnel add t2 mode sit remote 10.0.0.8 local 10.0.0.2",
    "ip tunnel add t3 mode vti remote 10.0.0.8 local 10.0.0.2 key 7",
    "ip maddress add 01:00:5e:00:00:01 dev eth0",
    "ip maddr del 01:00:5e:00:00:01 dev eth0",
    "ip route add 10.9.0.0/16 nexthop via 10.0.0.1 weight 1 nexthop via 10.0.0.3 dev eth0 weight 2",
    "ip route replace 10.9.0.0/16 nexthop via 10.0.0.4 dev eth0 nexthop via 10.0.0.5 dev eth0 onlink",
    "ip link del v0",
    "ip link delete br0",
]
# the kernel module each device kind of the lines above needs (in an unprivileged namespace it must already be there)
# (bridge_slave: a bridge port's settings need the bridge module too, 12-13)
KIND_MODULE = {"bridge": "bridge", "bridge_slave": "bridge", "dummy": "dummy", "vlan": "8021q", "vxlan": "vxlan", "gre": "ip_gre", "gretap": "ip_gre",
               "ip6gre": "ip6_gre", "ipip": "ipip", "sit": "sit", "veth": "veth", "macvlan": "macvlan", "ipvlan": "ipvlan",
               "bond": "bonding", "vti": "ip_vti"}


def kernel_has(line):
    """False when the line makes a device kind whose module is neither loaded nor built into this kernel."""
    w = line.split()
    kinds = [w[i + 1] for i, x in enumerate(w[:-1]) if x == "type" or (x == "mode" and w[:3] == ["ip", "tunnel", "add"])]
    mods = [KIND_MODULE[k] for k in kinds if k in KIND_MODULE]
    if not mods:
        return True
    try:
        with open(f"/lib/modules/{os.uname().release}/modules.builtin") as f:
            builtin = {os.path.basename(x.strip())[:-3].replace("-", "_") for x in f}
    except OSError:
        builtin = set()
    return all(os.path.isdir(f"/sys/module/{m}") or m in builtin for m in mods)


def made_by(w):
    """The device names an `ip link add` / `ip tunnel add` line makes: its own (before `type`: `add v0`, `add name v0`,
    `add link eth0 name v0`) and a veth's peer (`peer name v1`). The peer's name was taken for the device's (12-23: with veth
    not loaded after a reboot, `ip link del v0` ran and failed)."""
    if w[:3] not in (["ip", "link", "add"], ["ip", "tunnel", "add"]):
        return set()
    head = w[:w.index("type")] if "type" in w else w
    out = {head[head.index("name") + 1]} if "name" in head[:-1] else {w[3]} if len(w) > 3 else set()
    if "peer" in w and "name" in w[w.index("peer"):-1]:
        out.add(w[w.index("name", w.index("peer")) + 1])
    return out


def runnable(lines):
    """The lines this kernel can run: a line making a device whose module is not here is left out, and so is every later
    line that names that device (`ip tunnel change t0` after the `ip tunnel add t0 mode gre` that was left out)."""
    gone, out = set(), []
    for line in lines:
        w = line.split()
        if any(x in gone for x in w):
            continue
        if not kernel_has(line):
            gone |= made_by(w)
            continue
        out.append(line)
    return out


# an added form with a word that leaves the container's namespace, loads a program, or is not plain, joined to it
COMBINED_LINES = ["ip link add vx0 type vxlan id 42 remote 10.0.0.9 dstport 4789 link-netnsid 0", "ip link add v0 type veth peer name v1 netns 1",
                  "ip link add v0 type veth peer name v1 link-netns x", "ip link add v0 type veth peer netns 1 name v1",
                  "ip link add v0 netns 1 type veth peer name v1", "ip link add br0 type bridge xdp obj p.o", "ip link add b0 type bridge netnsid 0",
                  "ip link add link eth0 name e.10 type vlan id 10 netns 1", "ip link set eth0 master br0 netns 1",
                  "ip link set eth0 type bridge_slave cost 10 bpf", "ip link set eth0 type bridge_slave xdp off",
                  "ip link set eth0 type bridge_slave backup_port eth1", "ip tunnel add t0 mode gre remote 10.0.0.9 encap fou",
                  "ip tunnel add t0 mode gre remote 10.0.0.9 dev eth0", "ip maddress add 01:00:5e:00:00:01 dev eth0 netns 1",
                  "ip route add 10.9.0.0/16 nexthop via 10.0.0.1 encap bpf in obj p.o", "ip route add 10.9.0.0/16 nexthop encap mpls 100 via 10.0.0.2",
                  "ip route del 10.9.0.0/16 nexthop via 10.0.0.1", "ip link add name netns type dummy", "ip link add pinned type dummy",
                  "ip link add v0 type vlan id 5000", "ip link add link eth0 name v0 type vlan id 0", "ip link add vx0 type vxlan id 16777216",
                  "ip link add vx0 type vxlan id 1 dstport 70000", "ip link add x type vrf table 10", "ip link add x type xfrm if_id 1",
                  "ip link add x type ipoib", "ip link add v0 type veth peer name v1 type veth", "ip link add br0 type bridge type dummy",
                  "ip tunnel add t0 mode ip6ip6 remote 2001:db8::9", "ip link add x type bond mode 9", "ip link add -n x type dummy"]
# each word `ip` would take that is not on the list, put where it would act: after a device, after `dev`, alone
REFUSED_LINES = {"xdp": "ip link set dev eth0 xdp obj /tmp/p.o sec xdp", "xdpgeneric": "ip link set eth0 xdpgeneric obj p.o",
                 "xdpdrv": "ip link set dev eth0 xdpdrv off", "xdpoffload": "ip link set dev eth0 xdpoffload off",
                 "obj": "ip link set dev eth0 obj p.o", "object": "ip link set dev eth0 xdp object p.o", "pinned": "ip link set dev eth0 xdp pinned /sys/fs/bpf/x",
                 "encap": "ip route add 10.0.0.0/8 encap bpf in obj p.o dev eth0", "bpf": "ip route add 10.0.0.0/8 dev eth0 bpf in obj p.o",
                 "link-netns": "ip link set dev eth0 link-netns 1", "link-netnsid": "ip link set dev eth0 link-netnsid 0",
                 "netnsid": "ip link set dev eth0 netnsid 0", "netns": "ip link set dev eth0 netns 1", "exec": "ip netns exec x sh",
                 "vrf": "ip vrf exec red sh", "master": "ip link set dev eth0 master ../br0", "type": "ip link set dev eth0 type bridge",
                 "nexthop": "ip route add 10.0.0.0/8 nexthop via 10.0.0.1 realm 1", "realm": "ip route add 10.0.0.0/8 via 10.0.0.1 realm 1",
                 "monitor": "ip monitor all", "xfrm": "ip xfrm state flush", "help": "ip route help", "batch": "ip batch /etc/shadow",
                 "-batch": "ip -batch /etc/shadow", "-force": "ip -force -batch /etc/shadow", "-n": "ip -n x addr add 1.1.1.1/32 dev lo",
                 "-netns": "ip -netns x addr add 1.1.1.1/32 dev lo", "-family": "ip -family inet addr add 1.1.1.1/32 dev lo",
                 "show": "ip addr show", "list": "ip route list", "get": "ip route get 1.1.1.1", "save": "ip route save",
                 "restore": "ip route restore", "add (link)": "ip link add x type veth peer name y netns 1", "delete (link)": "ip link del eth0 type veth",
                 "a second dev": "ip link set eth0 dev eth1 up", "a value twice": "ip addr add 10.0.0.2/24 dev eth0 dev eth1",
                 "no value": "ip link set dev", "a zone": "ip route add fe80::1%eth0 dev eth0", "a name for an address": "ip route add default via gw",
                 "a long name": "ip link set dev abcdefghijklmnop up", "a path": "ip link set dev ../x up", "quotes": "ip link set dev 'eth0 up' up",
                 "nul": "ip link set dev eth0\0 up", "rule action": "ip rule add from all goto 10"}


def device_for(method, clock, **k):
    cls, running, kept = DIALECT[method.get("format") or "ios_cli"]
    return cls(clock, running=running, **k), kept


def console(dev, clock):
    return cfgrunner.Console(dev, clock)


# ---------------------------------------------------------------- readers of the disks cfgdisk writes
def read_iso(img, joliet=True):
    """({path: bytes}, [folders]) of an ISO 9660 image, from its Joliet tree or its plain one."""
    files, dirs = {}, []
    desc = None
    for n in range(16, 32):
        d = img[n * 2048:(n + 1) * 2048]
        if d[1:6] != b"CD001" or d[0] == 255:
            break
        if (d[0] == 2 and d[88:91] == b"%/E") == joliet and d[0] in (1, 2):
            desc = d
    root = desc[156:190]

    def walk(lba, size, where):
        blob, i = img[lba * 2048: lba * 2048 + size], 0
        while i < len(blob):
            n = blob[i]
            if n == 0:
                i = (i // 2048 + 1) * 2048
                continue
            r = blob[i:i + n]
            i += n
            ident = r[33:33 + r[32]]
            if ident in (b"\0", b"\1"):
                continue
            name = ident.decode("utf-16-be") if joliet else ident.decode("ascii")
            name = name.split(";")[0]
            at, length = struct.unpack_from("<I", r, 2)[0], struct.unpack_from("<I", r, 10)[0]
            if r[25] & 2:
                dirs.append(where + name)
                walk(at, length, where + name + "/")
            else:
                files[where + name] = img[at * 2048: at * 2048 + length]
    walk(struct.unpack_from("<I", root, 2)[0], struct.unpack_from("<I", root, 10)[0], "")
    return files, sorted(dirs)


def read_fat(img):
    """({name: bytes}, label) of a FAT12 image (the layout cfgdisk writes)."""
    bps, spc, rsv, nfat, nroot = struct.unpack_from("<HBHBH", img, 11)
    fsz = struct.unpack_from("<H", img, 22)[0]
    fat0 = rsv * bps
    root0 = fat0 + nfat * fsz * bps
    data0 = root0 + nroot * 32

    def nxt(c):
        v = struct.unpack_from("<H", img, fat0 + c * 3 // 2)[0]
        return (v >> 4) if c & 1 else (v & 0xFFF)
    out, label, lfn = {}, None, []
    for i in range(nroot):
        e = img[root0 + 32 * i: root0 + 32 * (i + 1)]
        if e[0] == 0:
            break
        if e[11] == 0x0F:
            lfn.insert(0, (e[1:11] + e[14:26] + e[28:32]).decode("utf-16-le").split("\x00")[0].replace("\uffff", ""))
            continue
        if e[11] & 0x08:
            label = e[0:11].decode().rstrip()
            continue
        name = "".join(lfn) if lfn else e[0:8].decode().rstrip() + ("." + e[8:11].decode().rstrip() if e[8:11].strip() else "")
        lfn = []
        c, size, body = struct.unpack_from("<H", e, 26)[0], struct.unpack_from("<I", e, 28)[0], b""
        while 2 <= c < 0xFF8:
            body += img[data0 + (c - 2) * bps * spc: data0 + (c - 1) * bps * spc]
            c = nxt(c)
        out[name] = body[:size]
    return out, label


def build_disk(d, folder):
    """A delivery's config disk, built the way the device's machine builds it."""
    files = {f.get("path") or f["name"]: (base64.b64decode(f["b64"]) if f.get("b64") else f["text"].encode()) for f in d["files"] if f["how"] == "disk"}
    disk = d["disk"]
    path, fmt = cfgdisk.build(files, disk["label"], disk["format"], os.path.join(folder, disk.get("image") or "day0.img"),
                              dirs=disk.get("dirs") or (), exact_label=bool(disk.get("exact_label")))
    with open(path, "rb") as f:
        return f.read(), fmt, files


# ---------------------------------------------------------------- the tests
class EveryFamilyHasAWay(unittest.TestCase):
    def test_every_method_kind_is_one_this_module_carries_out(self):
        for n in FAMILIES:
            self.assertIn(APPLY[n]["kind"], {"none", "config_disk", "console", "iol_nvram", "startup_file", "netns_commands", "dynamips_hypervisor"}, n)
            self.assertIn(EXPORT[n]["kind"], {"none", "console", "iol_nvram", "console_file"}, n)
            if APPLY[n]["kind"] == "config_disk":
                self.assertIn(APPLY[n].get("phase"), {"before_start", "after_boot", "first_boot_console"}, n)
                self.assertIn(APPLY[n]["media"]["filesystem"], {"iso9660", "vfat", "node_flash"}, n)
            for m in (APPLY[n], EXPORT[n], EXPORT[n].get("running") or {}, APPLY[n].get("fallback") or {}):
                self.assertIn(m.get("format") or "ios_cli", set(DIALECT) | {"plain_cli_lines", "ios_nvram_image", "ip_commands"}, n)

    def test_an_unknown_family_has_no_method_and_nothing_fails(self):
        self.assertEqual(cfgrunner.methods("no-such-family"), ({"kind": "none"}, {"kind": "none"}))
        self.assertEqual(cfgrunner.methods("../../etc/passwd")[0]["kind"], "none")
        self.assertIsNone(cfgrunner.delivery("no-such-family", LAB_ID, 1, CONFIG, True))
        self.assertFalse(cfgrunner.gives("no-such-family"))
        self.assertEqual(cfgrunner.ways("linux"), {"apply": None, "export": False})


class ConfigDisks(unittest.TestCase):
    """Every config-disk family: the disk the device's machine builds holds exactly the family's files."""

    def setUp(self):
        self.d = tempfile.mkdtemp(prefix="twx-cfg-")
        self.addCleanup(shutil.rmtree, self.d, True)

    def test_every_disk_family_gets_its_files_on_the_right_kind_of_disk(self):
        seen = 0
        for n in FAMILIES:
            a = APPLY[n]
            if a["kind"] != "config_disk" or a["media"]["filesystem"] == "node_flash":
                continue
            seen += 1
            d = cfgrunner.delivery(n, LAB_ID, 7, CONFIG, True)
            self.assertIsNotNone(d, n)
            self.assertEqual(d["config"], 1, n)
            self.assertEqual(d["disk"]["boots"], "first", n)
            img, fmt, files = build_disk(d, os.path.join(self.d, n))
            if a["media"]["filesystem"] == "vfat":
                self.assertEqual(fmt, "vfat", n)
                got, label = read_fat(img)
                self.assertEqual(label, a["media"].get("label") or "CONFIG", n)       # vJunos looks for `vmm-data`, small letters
                dirs = []
            else:
                self.assertEqual(fmt, "iso", n)
                got, dirs = read_iso(img)
                plain, _ = read_iso(img, joliet=False)
                self.assertEqual(sorted(len(b) for b in plain.values()), sorted(len(b) for b in got.values()), n)
            self.assertEqual(got, files, n)
            for path, content in a["files"].items():
                if content == "empty_dir":
                    self.assertIn(path.strip("/"), dirs, n)
                elif content == "startup_config":
                    self.assertEqual(got[path], CONFIG.encode(), n)
                elif content == "vswitch_profile":
                    self.assertIn(b"<board_id>%d</board_id>" % a["prepare"]["vswitch_profile"]["board_id"], got[path], n)
                    self.assertEqual(got[path], got[path.rsplit("/", 1)[1]], n)        # also where labs made before found it
                elif isinstance(content, dict) and "tar_gz" in content:
                    with tarfile.open(fileobj=io.BytesIO(got[path]), mode="r:gz") as t:
                        inner = {m.name: t.extractfile(m).read() for m in t.getmembers() if m.isfile()}
                    self.assertEqual(inner, {p: CONFIG.encode() for p in content["tar_gz"]}, n)
                elif isinstance(content, dict) and "md5" in content:
                    self.assertEqual(got[path], hashlib.md5(CONFIG.encode()).hexdigest().encode(), n)
                elif isinstance(content, dict):
                    self.assertEqual(got[path], content["text"].encode(), n)
        self.assertEqual(seen, 26)                                 # 30 disk families (FortiGate and ASAv since A9), 4 of them on the device's own flash

    def test_where_the_disk_is_attached_follows_the_family(self):
        bus = {n: cfgrunner.delivery(n, LAB_ID, 1, CONFIG, True)["disk"] for n in ("vios", "csr1000v", "vsrx", "vmx", "vqfxre", "vsrx30", "vmxvcp", "c8000v", "cat9kv", "vjunosswitch")}
        self.assertEqual(bus["vios"]["bus"], "virtio")              # a second disk, as the image's own
        self.assertEqual(bus["csr1000v"]["bus"], "ide")             # a CD-ROM
        for n in ("vsrx", "vmx", "vqfxre"):                         # its steps mount /dev/vtbdN: a virtio disk
            self.assertEqual(bus[n]["bus"], "virtio", n)
        for n in ("vsrx30", "vmxvcp"):                              # /dev/cdN
            self.assertEqual(bus[n]["bus"], "ide", n)
        self.assertEqual((bus["c8000v"]["image"], bus["c8000v"]["options"]), ("config.iso", "-cdrom config.iso"))
        self.assertEqual(bus["cat9kv"]["image"], "config.iso")      # its run options name the file themselves
        self.assertNotIn("options", bus["cat9kv"])
        self.assertIn("virtiob.qcow2", bus["vjunosswitch"]["options"])

    def test_run_options_in_the_builders_older_shape_are_read_too_and_a_disk_nothing_names_is_the_launchers(self):
        old = {"options": {"qemu_options": {"value": "-machine type=pc"}, "cstart": {"value": "-cdrom config.iso"}}}
        self.assertEqual(cfgrunner.delivery("c8000v", LAB_ID, 1, CONFIG, True, old)["disk"]["options"], "-cdrom config.iso")
        bare = cfgrunner.delivery("c8000v", LAB_ID, 1, CONFIG, True, {"qemu_options": "-machine type=pc"})["disk"]
        self.assertNotIn("image", bare)                             # no option would attach it: the launcher does, as a CD-ROM
        self.assertEqual((bare["bus"], bare["format"]), ("ide", "iso9660"))

    def test_a_named_disk_is_always_reachable_by_the_run_options(self):
        for n in FAMILIES:
            image = (APPLY[n].get("media") or {}).get("image")
            if image:
                d = devdefs.get(n, "GenuineIntel")
                self.assertTrue(image in str(d.get("qemu_options")) or image in str(d.get("cstart")), n)
                for vendor in ("GenuineIntel", "AuthenticAMD"):
                    disk = cfgrunner.delivery(n, LAB_ID, 1, CONFIG, True, devdefs.get(n, vendor))["disk"]
                    self.assertEqual(disk["image"], image, n)

    def test_boot_from_scratch_gives_no_config_and_a_catalyst_9000v_still_gets_its_profile(self):
        for n in FAMILIES:
            if APPLY[n]["kind"] != "config_disk":
                continue
            d = cfgrunner.delivery(n, LAB_ID, 2, CONFIG, False)
            if "prepare" in APPLY[n]:
                self.assertEqual(sorted(f["path"] for f in d["files"]), ["conf/vswitch.xml", "vswitch.xml"], n)
                self.assertTrue(all(f["always"] for f in d["files"]), n)
            else:
                self.assertIsNone(d, n)
            self.assertIsNone(cfgrunner.delivery(n, LAB_ID, 2, None, True) if "prepare" not in APPLY[n] else None, n)

    def test_the_catalyst_9000v_profile_is_the_same_at_every_start_and_its_own_per_device(self):
        a = cfgrunner.delivery("cat9kv", LAB_ID, 3, CONFIG, True)
        b = cfgrunner.delivery("cat9kv", LAB_ID, 3, None, False)
        text = next(f["text"] for f in a["files"] if f["path"] == "conf/vswitch.xml")
        self.assertEqual(text, next(f["text"] for f in b["files"] if f["path"] == "conf/vswitch.xml"))
        root = ET.fromstring(text)
        self.assertEqual((root.findtext("board_id"), root.findtext("port_count"), len(root.findall("port"))), ("20612", "8", 25))
        self.assertRegex(root.findtext("prod_serial_number"), r"^[0-9A-F]{12}$")
        self.assertEqual({p.findtext("asic_id") for p in root.findall("port")}, {"0"})
        self.assertNotEqual(cfgrunner.serial_of(LAB_ID, 3), cfgrunner.serial_of(LAB_ID, 4))
        q = ET.fromstring(next(f["text"] for f in cfgrunner.delivery("cat9kvq200", LAB_ID, 3, CONFIG, True)["files"] if f["path"] == "vswitch.xml"))
        self.assertEqual((q.findtext("board_id"), q.findtext("port_count")), ("20613", "24"))

    def test_the_same_files_make_the_same_disk(self):
        for n in ("csr1000v", "vjunosrouter", "paloalto"):
            one, _, _ = build_disk(cfgrunner.delivery(n, LAB_ID, 5, CONFIG, True), os.path.join(self.d, "a"))
            two, _, _ = build_disk(cfgrunner.delivery(n, LAB_ID, 5, CONFIG, True), os.path.join(self.d, "b"))
            self.assertEqual(one, two, n)

    @unittest.skipUnless(shutil.which("isoinfo"), "no isoinfo on this machine")
    def test_the_machines_own_iso_reader_lists_the_same_disk(self):
        img, _, files = build_disk(cfgrunner.delivery("paloalto", LAB_ID, 5, CONFIG, True), self.d)
        p = os.path.join(self.d, "p.iso")
        with open(p, "wb") as f:
            f.write(img)
        listing = subprocess.run(["isoinfo", "-J", "-f", "-i", p], capture_output=True, text=True).stdout.split()
        self.assertEqual(sorted(l.split(";")[0] for l in listing if ";" in l or "." in l), ["/config/bootstrap.xml", "/config/init-cfg.txt"])
        self.assertTrue({"/content", "/license", "/software"} <= set(listing))
        got = subprocess.run(["isoinfo", "-J", "-x", "/config/bootstrap.xml;1", "-i", p], capture_output=True).stdout
        self.assertEqual(got, CONFIG.encode())

    def test_the_plain_tree_carries_the_real_names_in_rock_ridge(self):
        """G step 3 (A9): an ASAv reads its day0 CD without Joliet: in the plain tree `day0-config` was DAY0_CONFIG. and the
        CD was ignored. Each record there now names its file as given (NM), the top folder says Rock Ridge is used (SP, ER)."""
        files = {"day0-config": "hostname A\n", "openstack/latest/user_data": "u", "config/Boot strap.xml": "<x/>"}
        img = cfgdisk.iso_image(files, "config-2")
        root = img[16 * 2048 + 156:16 * 2048 + 190]
        lba, size = struct.unpack_from("<I", root, 2)[0], struct.unpack_from("<I", root, 10)[0]
        first = img[lba * 2048:lba * 2048 + img[lba * 2048]]
        su = first[34:]
        self.assertEqual((su[:2], su[4:6]), (b"SP", b"\xbe\xef"))
        self.assertIn(b"ER\x12", su)
        self.assertIn(b"RRIP_1991A", su)
        names = set()

        def walk(lba, size):
            blob, i = img[lba * 2048:lba * 2048 + size], 0
            while i < len(blob):
                n = blob[i]
                if n == 0:
                    i = (i // 2048 + 1) * 2048
                    continue
                r, i = blob[i:i + n], i + n
                ident = r[33:33 + r[32]]
                if ident in (b"\0", b"\1"):
                    continue
                at = r[33 + r[32] + (1 - r[32] % 2):]
                k = at.index(b"NM")
                names.add(at[k + 5:k + at[k + 2]].decode())
                if r[25] & 2:
                    walk(struct.unpack_from("<I", r, 2)[0], struct.unpack_from("<I", r, 10)[0])
        walk(lba, size)
        self.assertEqual(names, {"day0-config", "openstack", "latest", "user_data", "config", "Boot strap.xml"})
        if shutil.which("isoinfo"):                                      # what a reader of Rock Ridge sees
            with tempfile.NamedTemporaryFile(suffix=".iso") as f:
                f.write(img)
                f.flush()
                got = subprocess.run(["isoinfo", "-R", "-f", "-i", f.name], capture_output=True, text=True).stdout.split("\n")
            self.assertIn("/day0-config", got)
            self.assertIn("/config/Boot strap.xml", got)
        for long in ("\u20ac" * 50, "\u20ac" * 64):                      # 150 bytes of three-byte letters made a 257-byte record
            with self.assertRaises(cfgdisk.DiskError, msg=long[:5]):    # (review of G step 3, item 4): ValueError before
                cfgdisk.iso_image({long: "1"}, "config")
        self.assertIn(b"x" * 60 + b".txt", cfgdisk.iso_image({"x" * 60 + ".txt": "1"}, "config"))  # the longest plain name fits

    def test_a_bad_name_or_a_name_given_twice_is_refused(self):
        for bad in ({"../a": b"x"}, {"a/../b": b"x"}, {"": b"x"}, {"a": b"1", "a/b": b"2"}):
            with self.assertRaises(cfgdisk.DiskError, msg=bad):
                cfgdisk.iso_image(bad, "config")

    def test_a_folder_with_many_files_fills_more_than_one_block(self):
        files = {f"dir/file-number-{i:03d}.txt": bytes([i % 256]) * (i * 7) for i in range(120)}
        got, dirs = read_iso(cfgdisk.iso_image(files, "config"))
        self.assertEqual((got, dirs), (files, ["dir"]))
        self.assertEqual(sorted(len(b) for b in read_iso(cfgdisk.iso_image(files, "config"), joliet=False)[0].values()), sorted(len(b) for b in files.values()))


class OtherTransports(unittest.TestCase):
    def test_a_console_family_keeps_its_config_in_the_devices_folder_so_its_machine_knows_the_first_boot(self):
        for n in FAMILIES:
            if APPLY[n]["kind"] == "console":
                d = cfgrunner.delivery(n, LAB_ID, 1, CONFIG, True)
                self.assertEqual([(f["how"], f["path"], f["text"]) for f in d["files"]], [("file", "startup-config", CONFIG)], n)
                self.assertNotIn("config", d, n)                    # nothing an agent of today cannot do
                self.assertIsNone(cfgrunner.delivery(n, LAB_ID, 1, CONFIG, False), n)

    def test_vpcs_reads_its_start_file_from_its_own_folder(self):
        d = cfgrunner.delivery("vpcs", LAB_ID, 1, "set pcname PC1\nip 10.0.0.5/24 10.0.0.1\n", True)
        self.assertEqual((d["files"][0]["path"], d["files"][0]["at"], d["config"]), ("startup.vpc", "workdir", 1))

    def test_a_container_gets_only_its_ip_lines_at_every_start(self):
        d = cfgrunner.delivery("docker", LAB_ID, 1, "# my host\nip addr add 10.0.0.2/24 dev eth0\n  ip route add default via 10.0.0.1\nrm -rf /\n", True)
        self.assertEqual(d["files"][0]["text"], "ip addr add 10.0.0.2/24 dev eth0\nip route add default via 10.0.0.1\n")
        self.assertEqual((d["files"][0]["how"], d["files"][0]["always"]), ("netns", True))
        self.assertIsNone(cfgrunner.delivery("docker", LAB_ID, 1, "echo hello\n", True))

    def test_a_container_line_that_would_leave_its_own_network_is_never_sent(self):
        for bad in ("ip netns exec x sh", "ip link set eth0 netns 1", "ip -batch /etc/shadow", "ip vrf exec red sh", "ip monitor", "ip net add x",
                    "ip route add default via 10.0.0.1; rm -rf /", "ip -n other addr add 1.1.1.1/32 dev lo", "ip", "ip a", "ip addr add 'x"):
            self.assertFalse(cfgrunner.netns_line_ok(bad), bad)
            d = cfgrunner.delivery("docker", LAB_ID, 1, bad + "\n", True)
            if d is not None:                                   # never in the text that runs; only named beside it (12-07)
                self.assertNotIn(bad, d["files"][0]["text"], bad)
                self.assertEqual(d["files"][0]["refused"], [bad], bad)

    def test_container_lines_are_an_allow_list_and_every_other_word_refuses_the_line(self):
        for word, line in REFUSED_LINES.items():
            self.assertIsNone(cfgrunner.netns_words(line), word)
            self.assertFalse(cfgrunner.netns_line_ok(line), word)
        for line in DOCKER_LINES + ADDED_LINES:                    # every line the Docker family's saved configs use
            self.assertTrue(cfgrunner.netns_line_ok(line), line)
        for line in COMBINED_LINES:
            self.assertIsNone(cfgrunner.netns_words(line), line)
        self.assertEqual(cfgrunner.netns_words("ip link add link eth0 eth0.10 type vlan id 10"),
                         ["ip", "link", "add", "link", "eth0", "name", "eth0.10", "type", "vlan", "id", "10"])
        self.assertEqual(cfgrunner.netns_words("ip route add 10.9.0.0/16 nexthop via 10.0.0.1 nexthop via 10.0.0.3 weight 2"),
                         ["ip", "route", "add", "to", "10.9.0.0/16", "nexthop", "via", "10.0.0.1", "nexthop", "via", "10.0.0.3", "weight", "2"])
        self.assertEqual(cfgrunner.netns_words("ip link set eth0 up"), ["ip", "link", "set", "dev", "eth0", "up"])      # a value behind its keyword
        self.assertEqual(cfgrunner.netns_words("ip -6 r add default via fe80::1 dev eth0"),
                         ["ip", "-6", "route", "add", "to", "default", "via", "fe80::1", "dev", "eth0"])
        self.assertEqual(cfgrunner.netns_words("ip a add 10.0.0.2/24 brd + dev eth0"), ["ip", "address", "add", "local", "10.0.0.2/24", "brd", "+", "dev", "eth0"])
        self.assertIsNone(cfgrunner.netns_words("ip link set xdp up"))          # those words are refused even as a name
        d = cfgrunner.delivery("docker", LAB_ID, 1, "\n".join(DOCKER_LINES) + "\n", True)
        self.assertEqual(d["files"][0]["text"], "\n".join(DOCKER_LINES) + "\n")

    def test_a_line_left_out_takes_the_lines_that_name_its_device(self):
        """runnable() on a kernel without the module: a veth's own name (not its peer's) leaves its later lines out too."""
        with patch(__name__ + ".kernel_has", lambda line: "veth" not in line):
            self.assertEqual(runnable(["ip link add v0 type veth peer name v1", "ip link set v1 up", "ip link del v0", "ip link set eth0 up"]),
                             ["ip link set eth0 up"])
        self.assertEqual(made_by("ip link add link eth0 name mv0 type macvlan mode bridge".split()), {"mv0"})
        self.assertEqual(made_by("ip link add name dum1 type dummy".split()), {"dum1"})
        self.assertEqual(made_by("ip tunnel add t0 mode gre".split()), {"t0"})

    @unittest.skipUnless(shutil.which("unshare") and shutil.which("ip"), "needs unshare and ip")
    def test_every_allowed_line_is_one_the_real_ip_takes_as_rebuilt(self):
        """Real `ip` in an unprivileged namespace, which cannot load a kernel module: a device kind whose module this machine
        has not loaded (12-05: ip_vti after a reboot) is left out, never counted a failure of the rebuilt line."""
        up = ["set -e", "ip link add eth0 type dummy"]
        for setup, lines in ((up, DOCKER_LINES), (up + ["ip addr add 10.0.0.2/24 dev eth0", "ip -6 addr add 2001:db8::2/64 dev eth0 nodad",
                                                       "ip link set eth0 up"], ADDED_LINES)):
            lines = runnable(lines)
            script = ["set -x"] + setup + [" ".join(cfgrunner.netns_words(l)) for l in lines]    # a failure names its line
            r = subprocess.run(["unshare", "-rn", "sh", "-c", "\n".join(script)], capture_output=True, text=True)
            if r.returncode and "unshare" in r.stderr and "ip link add eth0" not in r.stderr:
                self.skipTest(f"no user namespace here: {r.stderr.strip()[:80]}")
            self.assertEqual(r.returncode, 0, r.stderr[-800:])

    def test_iosv_gets_its_checksum_and_a_partitioned_disk(self):
        """IOSv reads ios_config.txt only from a partition, beside its MD5 (lane proof 12-07: a bare FAT disk was never seen)."""
        import hashlib
        for n in ("vios",):                                         # vIOS-L2 reads no disk at all: typed on its console
            d = cfgrunner.delivery(n, LAB_ID, 1, CONFIG, True)
            rows = {f["path"]: f["text"] for f in d["files"]}
            self.assertEqual(rows["ios_config.txt"], CONFIG, n)
            self.assertEqual(rows["ios_config_checksum"], hashlib.md5(CONFIG.encode()).hexdigest(), n)
            self.assertEqual(d["disk"]["table"], "mbr", n)
            self.assertIsNone(cfgrunner.disk_plan(n, None, LAB_ID, 1), n)       # no config: no disk, no checksum alone
        self.assertNotIn("table", cfgrunner.delivery("vjunosrouter", LAB_ID, 1, CONFIG, True)["disk"])   # Juniper's own tool: bare

    def test_a_flash_or_hypervisor_family_gets_its_file_for_its_own_builder(self):
        flash = [n for n in FAMILIES if APPLY[n]["kind"] == "config_disk" and APPLY[n]["media"]["filesystem"] == "node_flash"]
        self.assertEqual(len(flash), 4)                             # the SR OS families: the file named by their boot line
        for n in flash:
            d = cfgrunner.delivery(n, LAB_ID, 1, CONFIG, True)
            self.assertEqual([(f["how"], f["path"], f["text"]) for f in d["files"]], [("file", "config.cfg", CONFIG)], n)
            self.assertNotIn("disk", d, n)
            self.assertIsNone(cfgrunner.disk_plan(n, CONFIG, LAB_ID, 1), n)
        self.assertEqual(cfgrunner.delivery("c7200", LAB_ID, 1, CONFIG, True)["files"][0]["path"], "startup-config")
        self.assertEqual(cfgrunner.delivery("iol", LAB_ID, 1, CONFIG, True)["files"][0]["argv"], ["-c", "{file}"])
        self.assertEqual([cfgrunner.gives(n) for n in ("vios", "veos", "iol", "vpcs", "docker", "timos", "c7200", "linux")],
                         [True, True, True, True, True, False, False, False])

    def test_a_config_that_is_not_text_travels_as_its_bytes(self):
        d = cfgrunner.delivery("veos", LAB_ID, 1, b"\xff\xfehostname\n", True)
        self.assertEqual(base64.b64decode(d["files"][0]["b64"]), b"\xff\xfehostname\n")

    def test_iol_nvram_holds_the_config_and_gives_it_back(self):
        img = cfgrunner.nvram_write(IOS_RUN, 64)
        self.assertEqual(len(img), 64 * 1024)
        self.assertEqual(cfgrunner.nvram_read(img), IOS_RUN)
        self.assertEqual(struct.unpack_from(">HH", img, 0), (0xABCD, 1))
        self.assertEqual(struct.unpack_from(">III", img, 8), (0x10000024, 0x10000024 + len(IOS_RUN), len(IOS_RUN)))
        words = struct.unpack(f">{len(img) // 2}H", img)             # the checksum closes the one's-complement sum
        total = sum(words)
        while total >> 16:
            total = (total & 0xFFFF) + (total >> 16)
        self.assertEqual(total, 0xFFFF)
        self.assertIsNone(cfgrunner.nvram_read(bytes(4096)))
        self.assertIsNone(cfgrunner.nvram_read(img[:40]))
        with self.assertRaises(cfgrunner.ConfigError):
            cfgrunner.nvram_write("x" * 9000, 8)

    def test_a_tgz_is_the_same_bytes_every_time(self):
        a = cfgrunner._tar_gz({"config/juniper.conf": b"system {}\n"})
        self.assertEqual(a, cfgrunner._tar_gz({"config/juniper.conf": b"system {}\n"}))
        with tarfile.open(fileobj=io.BytesIO(a), mode="r:gz") as t:
            self.assertEqual(t.getnames(), ["config", "config/juniper.conf"])
        self.assertEqual(gzip.decompress(a)[257:262], b"ustar")


class ConsoleText(unittest.TestCase):
    def test_telnet_words_and_colours_are_taken_out_even_when_cut_in_two(self):
        raw = b"\xff\xfb\x01\xff\xfd\x03Router\x1b[1;32m>\x1b[0m \xff\xfa\x18\x00xterm\xff\xf0ok\x00\xff\xff"
        whole = cfgrunner.Wire().feed(raw)
        self.assertEqual(whole, "Router> ok\ufffd")
        for cut in range(1, len(raw)):
            w = cfgrunner.Wire()
            self.assertEqual(w.feed(raw[:cut]) + w.feed(raw[cut:]) + w.feed(b""), whole, cut)

    def test_a_config_line_that_looks_like_a_prompt_does_not_end_the_capture(self):
        clock = Clock()
        dev = Ios(clock, running=IOS_RUN)                          # it holds ` description uplink #`
        dev.mode = "priv"
        text = cfgrunner.read_running(console(dev, clock), EXPORT["vios"], {})
        self.assertEqual(text, IOS_RUN)

    def test_a_read_leaves_the_console_at_the_prompt_it_found_whatever_became_of_it(self):
        """Final review 12-09, C25: `enable` typed at a user prompt it did not log into counted as nothing to undo (the
        console stayed in enable mode); and a reach refused after it typed something never left (no depth came back)."""
        clock = Clock()
        dev = Ios(clock, running=IOS_RUN)                          # user exec, no login, no enable secret
        self.assertEqual(cfgrunner.read_running(console(dev, clock), EXPORT["vios"], {}), IOS_RUN)
        self.assertEqual(dev.mode, "user")
        dev = Ios(clock, running=IOS_RUN, enable="s3cret")          # it asks for the secret: none kept in its settings
        with self.assertRaises(cfgrunner.NeedsLogin):
            cfgrunner.read_running(console(dev, clock), {**EXPORT["vios"], "access": "node_settings"}, {})
        self.assertEqual((dev.mode, dev.ask), ("user", None))          # never left at the device's secret prompt
        self.assertEqual(dev.typed[dev.typed.index("enable") + 1:], [""])   # answered empty, never a word (recheck2)
        dev = Ios(clock, running=IOS_RUN, user="admin", password="pw")   # a login typed, then a refusal
        with self.assertRaises(cfgrunner.NeedsLogin):
            cfgrunner.read_running(console(dev, clock), {**EXPORT["vios"], "access": "node_settings"}, {"user": "admin", "password": "no"})
        self.assertEqual(dev.mode, "login")

    def test_a_prompt_with_a_late_log_line_behind_it_still_ends_the_capture(self):
        clock = Clock()

        class Noisy(Ios):
            def command(self, line):
                super().command(line)
                if line in self.show:
                    self.say(self.prompts["priv"] + "\n*Dec  5 10:00:00.001: %SYS-5-CONFIG_I: Configured from console by console\n")
        dev = Noisy(clock, running=IOS_RUN)
        dev.mode = "priv"

        def prompt_once():
            return "" if dev.typed and dev.typed[-1] in dev.show else Ios.prompt(dev)
        dev.prompt = prompt_once
        self.assertEqual(cfgrunner.read_running(console(dev, clock), EXPORT["vios"], {}), IOS_RUN)

    def test_a_console_that_never_answers_is_said_after_the_wait(self):
        clock = Clock()

        class Dead:
            def send(self, data): pass
            def recv(self, timeout):
                clock.t += timeout
                return b""
        with self.assertRaises(cfgrunner.Silent) as e:
            cfgrunner.read_running(cfgrunner.Console(Dead(), clock), EXPORT["vios"], {}, step_s=30)
        self.assertIn(cfgrunner.NO_ANSWER, str(e.exception))
        self.assertLess(clock.t, 120)


class Export(unittest.TestCase):
    """Every family whose running config is read over the console, against its dialect's scripted device."""

    def test_every_console_export_family_gives_back_exactly_the_devices_config(self):
        seen = 0
        for n in FAMILIES:
            m = EXPORT[n]["running"] if EXPORT[n]["kind"] == "iol_nvram" else EXPORT[n]
            if m.get("kind") != "console":
                continue
            seen += 1
            clock = Clock()
            dev, kept = device_for(m, clock)
            text = cfgrunner.read_running(console(dev, clock), m, {})
            self.assertEqual(text, kept, n)
            self.assertEqual(dev.applied, [], n)                    # reading never changes the device
            self.assertFalse(dev.saved, n)
        self.assertEqual(seen, 47)                                  # 46 console families and IOL's running config

    def test_a_device_that_asks_for_a_login_is_answered_only_from_its_own_settings(self):
        for n in ("vios", "veos", "vmx", "vyos", "mikrotik", "timos", "arubacx"):
            m, clock = EXPORT[n], Clock()
            dev, kept = device_for(m, clock, user="lab", password="s3cret", **({"enable": "en4ble"} if m.get("privilege") else {}))
            with self.assertRaises(cfgrunner.NeedsLogin, msg=n) as e:
                cfgrunner.read_running(console(dev, clock), m, {"user": None, "password": None, "enable": None})
            self.assertIn("settings", str(e.exception))
            self.assertEqual([t for t in dev.typed if t.strip()], [], n)       # nothing was tried: no name, no password
            clock = Clock()
            dev, kept = device_for(m, clock, user="lab", password="s3cret", **({"enable": "en4ble"} if m.get("privilege") else {}))
            text = cfgrunner.read_running(console(dev, clock), m, {"user": "lab", "password": "s3cret", "enable": "en4ble"})
            self.assertEqual(text, kept, n)
            self.assertEqual(dev.mode, "login", n)                  # signed out again (a Junos shell too): left as it was found
            if n == "mikrotik":
                self.assertIn("lab+ct512w", dev.typed)              # RouterOS's own switch for a plain console, after the name

    def test_a_wrong_password_is_tried_once_and_said(self):
        clock = Clock()
        dev, _ = device_for(EXPORT["vios"], clock, user="lab", password="right")
        with self.assertRaises(cfgrunner.NeedsLogin) as e:
            cfgrunner.read_running(console(dev, clock), EXPORT["vios"], {"user": "lab", "password": "wrong"})
        self.assertIn("refused the login", str(e.exception))
        self.assertEqual(dev.failed_logins, 1)
        self.assertNotIn("wrong", str(e.exception))

    def test_the_enable_secret_comes_from_the_settings_or_is_asked_for(self):
        clock = Clock()
        dev, kept = device_for(EXPORT["vios"], clock, enable="en4ble")
        with self.assertRaises(cfgrunner.NeedsLogin) as e:
            cfgrunner.read_running(console(dev, clock), EXPORT["vios"], {})
        self.assertIn("enable secret", str(e.exception))
        clock = Clock()
        dev, kept = device_for(EXPORT["vios"], clock, enable="en4ble")
        self.assertEqual(cfgrunner.read_running(console(dev, clock), EXPORT["vios"], {"enable": "en4ble"}), kept)
        clock = Clock()
        dev, _ = device_for(EXPORT["vios"], clock, enable="en4ble")
        with self.assertRaises(cfgrunner.NeedsLogin):
            cfgrunner.read_running(console(dev, clock), EXPORT["vios"], {"enable": "other"})
        self.assertEqual(dev.typed.count("enable"), 1)              # never a second guess

    def test_a_junos_device_found_in_its_cli_is_read_too_and_its_hidden_secrets_are_refused(self):
        clock = Clock()
        dev, kept = device_for(EXPORT["vmx"], clock)
        dev.mode = "cli"
        self.assertEqual(cfgrunner.read_running(console(dev, clock), EXPORT["vmx"], {}), kept)
        clock = Clock()
        dev, _ = device_for(EXPORT["vmx"], clock)
        dev.running = "set system root-authentication encrypted-password /* SECRET-DATA */\n"
        with self.assertRaises(cfgrunner.NeedsLogin) as e:
            cfgrunner.read_running(console(dev, clock), EXPORT["vmx"], {})
        self.assertIn("hid its secrets", str(e.exception))

    def test_a_device_that_prints_nothing_is_no_answer(self):
        clock = Clock()
        dev, _ = device_for(EXPORT["vyos"], clock)
        dev.running = ""
        with self.assertRaises(cfgrunner.Silent):
            cfgrunner.read_running(console(dev, clock), EXPORT["vyos"], {})

    def test_a_routeros_console_left_in_a_menu_is_read_too(self):
        clock = Clock()
        dev, kept = device_for(EXPORT["mikrotik"], clock)
        dev.path = "/ip/address"                                    # someone left the console there
        self.assertEqual(cfgrunner.read_running(console(dev, clock), EXPORT["mikrotik"], {}), kept)

    def test_log_lines_with_a_one_digit_day_are_left_out_of_a_capture(self):
        logs = {"iosxr_cli": ["RP/0/RP0/CPU0:Dec  5 10:00:00.123 UTC: config[65710]: %MGBL-SYS-5-CONFIG_I : Configured from console by lab on con0_RP0_CPU0",
                              "RP/0/RP0/CPU0:2026 Dec  5 10:00:01.456 UTC: ifmgr[215]: %PKT_INFRA-LINK-3-UPDOWN : Interface GigabitEthernet0/0/0/0, changed state to Down",
                              "LC/0/0/CPU0:Dec 15 10:00:02.789 : pfilter_ea[301]: %L2-PFILTER_EA-3-ERR_IM_CAPS : uidb set  acl failed on interface Gi0/0/0/1"],
                "nxos_cli": ["2026 Dec  5 10:00:01 switch %ETHPORT-5-IF_UP: Interface Ethernet1/1 is up in mode access",
                             "2026 Dec 15 10:00:02 switch %VSHD-5-VSHD_SYSLOG_CONFIG_I: Configured from vty by lab on console0"]}
        seen = 0
        for n in FAMILIES:
            m = EXPORT[n]
            if not m.get("drop_lines"):
                continue
            seen += 1
            clock = Clock()
            dev, kept = device_for(m, clock)
            rows = dev.running.split("\n")
            dev.running = "\n".join(rows[:2] + logs[m["format"]] + rows[2:])
            self.assertEqual(cfgrunner.read_running(console(dev, clock), m, {}), kept, n)
        self.assertEqual(seen, 4)                                   # xrv, xrv9k, nxosv9k, titanium


class Apply(unittest.TestCase):
    """Every family whose saved config is typed in (or loaded from its disk) through the console after its boot."""

    def run_apply(self, n, method=None, dev=None, creds=None, text=CONFIG, doors=None):
        clock = Clock()
        m = method or APPLY[n]
        if dev is None:
            dev, _ = device_for(m, clock)
        elif isinstance(dev, Device):
            clock = dev.clock                                     # a device a conversation was already held with
        else:
            dev = dev(clock)
        doors = (doors or Doors)(dev, clock, creds=creds)
        r = cfgrunner.Runner(doors, sleep=lambda s: setattr(clock, "t", clock.t + s), clock=clock)._type_in(
            LAB_ID, 1, m, m.get("steps") or [], text, 0, 60, wake=m.get("phase") != "first_boot_console")
        return r, dev

    def test_a_fresh_veos_ends_zero_touch_first_and_its_config_is_saved(self):
        """A27 (12-21): EOS refused the save while zero touch ran (every fresh vEOS) and the runner never looked: the whole
        config was gone at the first stop."""
        for n in ("veos", "veosr"):
            r, dev = self.run_apply(n, dev=ZtpEos, creds={"user": "admin", "password": ""})
            self.assertEqual(r["result"], "applied", (n, r))
            self.assertEqual((dev.boots, dev.saved, dev.applied[0]), (1, True, "hostname R9"), n)
            self.assertEqual(dev.typed.count("zerotouch disable"), 1, n)

    def test_zero_touch_is_ended_whatever_word_eos_uses_for_on(self):
        """A27: the word `show zerotouch` gives for "on" was never seen live; only Disabled (any case) leaves it as it is."""
        for on, title in (("Enabled", "ZeroTouch Mode"), ("running", "Zerotouch Mode")):
            dev = ZtpEos(Clock())
            dev.on, dev.title = on, title
            r, dev = self.run_apply("veos", dev=dev, creds={"user": "admin", "password": ""})
            self.assertEqual((r["result"], dev.boots, dev.saved), ("applied", 1, True), on)
        dev = ZtpEos(Clock())
        dev.ztp, dev.title = False, "Zerotouch Mode"               # off already (the STIG's own words): no restart
        r, dev = self.run_apply("veos", dev=dev, creds={"user": "admin", "password": ""})
        self.assertEqual((r["result"], dev.boots, dev.typed.count("zerotouch disable")), ("applied", 0, 0))

    def test_a_log_line_right_behind_a_prompt_is_no_line_typed_there(self):
        """A27 (12-21): a fresh vEOS's zero-touch messages (mnemonics with small letters) printed behind its prompt read as a
        line typed and not entered: every command and check on it was refused as "waiting for an answer"."""
        ztp = "Dec 21 10:14:10 localhost ZeroTouch: %ZTP-6-DHCPv4_QUERY: Sending DHCPv4 request on  [ Ethernet1, Management1 ] (option 67, 143)"
        self.assertEqual(cfgrunner.unanswered("localhost#" + ztp), "")
        self.assertEqual(cfgrunner.unanswered("localhost#show ver"), "localhost#show ver")       # a line typed there still is one

    def test_a_save_the_device_refuses_is_said(self):
        dev = ZtpEos(Clock())
        dev.sticks = False
        m = {**APPLY["veos"], "steps": [{k: v for k, v in s.items() if not k.startswith("restart_")} for s in APPLY["veos"]["steps"]]}
        r, dev = self.run_apply("veos", method=m, dev=dev)
        self.assertEqual(r["result"], "partial", r)
        self.assertFalse(dev.saved)

    def test_a_device_that_asks_for_a_restart_again_is_not_restarted_twice(self):
        dev = ZtpEos(Clock())
        dev.sticks = False
        r, dev = self.run_apply("veos", dev=dev, creds={"user": "admin", "password": ""})
        self.assertEqual(r["result"], "failed", r)
        self.assertIn("asked for one again", r["reason"])
        self.assertEqual((dev.boots, dev.typed.count("zerotouch disable")), (1, 1))

    def test_a_factory_fresh_device_at_its_setup_question_is_answered_and_given_its_config(self):
        """Audit 12-13, D2-02: vIOS-L2 (and ASA) wiped boot into a first-boot question; the runner only pressed Enter,
        typed no line in 5 minutes and said the console "did not come up"."""
        class Setup:
            question = "Would you like to enter the initial configuration dialog? [yes/no]: "
            answer_word = "no"

            def boot(self):
                self.stage = "setup"
                self.say("\n         --- System Configuration Dialog ---\n\n" + self.prompt())

            def prompt(self):
                return {"setup": self.question, "return": "", "wizard": "Firewall Mode [Routed]: "}.get(getattr(self, "stage", "up"), "") or super().prompt()

            def answer(self, line):
                if self.stage == "setup":
                    if line == self.answer_word:
                        self.stage = "return"
                        self.say("\n\nPress RETURN to get started!\n\n\n")
                    else:
                        self.say("% Please answer 'yes' or 'no'.\n")
                    return
                if self.stage == "return":
                    self.stage = "up"
                    return
                super().answer(line)

        class AtSetup(Setup, Ios):
            pass

        class AsaAtSetup(Setup, Asa):
            question = "Pre-configure Firewall now through interactive prompts [yes]? "
            def answer(self, line):                                           # Enter is its default, yes: its own questions
                if self.stage == "setup" and line in ("", "yes"):             # then, never a prompt (as the real one)
                    self.stage = "wizard"
                if self.stage != "wizard":
                    super().answer(line)
        for doors in (Doors, RealDoors):
            for n, cls in (("viosl2", AtSetup), ("asa", AsaAtSetup)):
                r, dev = self.run_apply(n, dev=lambda clock: cls(clock), creds={}, doors=doors)
                self.assertEqual(r["result"], "applied", (doors.__name__, n, r))
                self.assertEqual(dev.applied, [l.strip() for l in CONFIG.strip("\n").split("\n")] + ["no shutdown"], n)     # its ports start shut
                self.assertEqual(dev.typed[0], "no", (doors.__name__, n))      # its answer, never an Enter before it
        class Unknown(AtSetup):
            question = "Format the whole flash now (yes or no)? "               # one no line here knows the answer of
        r, dev = self.run_apply("viosl2", dev=lambda clock: Unknown(clock), creds={}, doors=RealDoors)
        self.assertEqual((r["result"], dev.typed), ("failed", []))             # left for a person, and said
        self.assertIn("Format the whole flash now", r["reason"])
        class Stuck(AtSetup):
            answer_word = "never"                                             # a question no answer moves on
        r, dev = self.run_apply("viosl2", dev=lambda clock: Stuck(clock), creds={})
        self.assertNotEqual(r["result"], "applied")
        self.assertIn("initial configuration dialog", r.get("reason") or "")      # what it showed last is said
        self.assertLessEqual(dev.typed.count("no"), 3)

    def test_a_question_seen_once_where_nothing_is_recorded_is_said_as_the_reason(self):
        """Readers 12-15, Q8: a console with no recorder shows a question once. Nothing was typed into it, rightly, and the
        result told the user that the device boots slowly."""
        class Asking(Ios):
            said = False

            def boot(self):
                pass

            def prompt(self):
                return ""

            def recv(self, timeout):
                if not self.said:
                    self.said = True
                    self.say("\nErase the disk and start over? [yes/no]: ")
                return super().recv(timeout)
        r, dev = self.run_apply("viosl2", dev=lambda clock: Asking(clock), creds={}, doors=type("NoRecorder", (RealDoors,), {"replay": False}))
        self.assertEqual((r["result"], dev.typed), ("failed", []))
        self.assertIn("Erase the disk and start over? [yes/no]", r["reason"])
        self.assertIn("waiting for an answer", r["reason"])
        self.assertNotIn("boots slower", r["reason"])

    def test_a_fresh_asav_takes_its_saved_config_on_its_console_with_the_users_own_enable_secret(self):
        r, dev = self.run_apply("asav", method=ASA_TYPED, dev=FreshAsa, creds={})              # no secret in its settings: asked, never made up
        self.assertNotEqual(r["result"], "applied", r)
        self.assertIn("enable secret", r.get("reason") or "", r)
        self.assertIsNone(dev.enable)
        r, dev = self.run_apply("asav", method=ASA_TYPED, dev=FreshAsa, creds={"enable": "Mine-1"})
        self.assertEqual(r["result"], "applied", r)
        self.assertEqual((dev.enable, dev.applied, dev.saved, dev.reported),
                         ("Mine-1", [l.strip() for l in CONFIG.strip("\n").split("\n")], True, True))
        self.assertIn("it was set to the one in its settings", r["reason"])       # never a silent change (review 2 of 12-07)

    def test_reading_a_fresh_asavs_config_never_sets_its_enable_secret(self):
        """Review 12-07: an export went through the same sign-in and set the device's enable password: a read changes nothing."""
        clock = Clock()
        dev = FreshAsa(clock)
        with self.assertRaises(cfgrunner.NeedsLogin) as e:
            cfgrunner.read_running(console(dev, clock), EXPORT["asav"], {"enable": "Mine-1"})
        self.assertIn("never sets it", str(e.exception))
        self.assertIsNone(dev.enable)
        # lanes 12-09: the C25 leave typed `disable` into the dialog's first field; the device then asked "Repeat Password:"
        self.assertEqual((dev.typed[-1], dev.ask), ("enable", ("set",)))
        with self.assertRaises(cfgrunner.NeedsLogin) as e:               # asked again with the dialog left open: the same
            cfgrunner.read_running(console(dev, clock), EXPORT["asav"], {"enable": "Mine-1", "user": "u", "password": "LoginPw"})
        self.assertIn("never sets it", str(e.exception))                 # sentence, and the login password is never typed into it
        self.assertIsNone(dev.enable)
        self.assertNotIn("LoginPw", dev.typed)                           # review 3: the test passed while it was typed

    def test_an_apply_after_a_refused_read_finds_the_open_dialog_and_goes_through(self):
        """Review 3 of 12-07: the read's own advice ("give the device its saved config first") failed: the dialog it left
        open was not known again, and the apply asked for a login or typed the login password into it."""
        for creds in ({"enable": "Mine-1"}, {"enable": "Mine-1", "user": "u", "password": "LoginPw"}):
            clock = Clock()
            dev = FreshAsa(clock)
            with self.assertRaises(cfgrunner.NeedsLogin):
                cfgrunner.read_running(console(dev, clock), EXPORT["asav"], creds)
            r, dev = self.run_apply("asav", method=ASA_TYPED, dev=dev, creds=creds)
            self.assertEqual(r["result"], "applied", r)
            self.assertEqual(dev.enable, "Mine-1")
            self.assertIn(cfgrunner.SET_NOTE, r["reason"])
            self.assertNotIn("LoginPw", dev.typed)

    def test_a_secret_the_device_refuses_is_never_said_to_be_set(self):
        """Review 4 of 12-07: the note was made when the first field was typed, so a secret the device's own policy
        refused read "it was set"."""
        class Picky(FreshAsa):
            def answer(self, line):
                if self.ask and self.ask[0] == "set" and line:
                    self.say("ERROR: Password must be at least 8 characters\n")    # stays at its first field
                    return
                super().answer(line)
        r, dev = self.run_apply("asav", method=ASA_TYPED, dev=Picky, creds={"enable": "ab"})
        self.assertEqual(r["result"], "failed", r)
        self.assertIsNone(dev.enable)
        self.assertNotIn(cfgrunner.SET_NOTE, r["reason"])

        class PickyAfter(FreshAsa):                                # refuses the pair after its second field (review 5)
            def answer(self, line):
                if self.ask and self.ask[0] == "repeat":
                    self.say("ERROR: Password does not meet the policy\n")
                    self.ask = ("set",)
                    return
                super().answer(line)
        r, dev = self.run_apply("asav", method=ASA_TYPED, dev=PickyAfter, creds={"enable": "ab"})
        self.assertEqual(r["result"], "failed", r)
        self.assertIsNone(dev.enable)
        self.assertNotIn(cfgrunner.SET_NOTE, r["reason"])

    def test_a_failed_apply_still_says_it_set_the_enable_secret(self):
        """Review 3 of 12-07: the secret was set, a later step went silent, and the failure said nothing of the change."""
        class Mute(FreshAsa):
            def command(self, line):
                if line in self.enter and self.mode == "priv":
                    self.ask = ("mute",)                              # `configure terminal` never answers
                    return
                super().command(line)

            def answer(self, line):
                if self.ask and self.ask[0] == "mute":
                    return
                super().answer(line)

            def prompt(self):
                return "" if self.ask and self.ask[0] == "mute" else super().prompt()
        r, dev = self.run_apply("asav", method=ASA_TYPED, dev=Mute, creds={"enable": "Mine-1"})
        self.assertEqual(r["result"], "failed", r)
        self.assertEqual(dev.enable, "Mine-1")
        self.assertIn(cfgrunner.SET_NOTE, r["reason"])

    def test_every_console_family_gets_every_line_of_its_saved_config(self):
        seen = 0
        for n in FAMILIES:
            a = APPLY[n]
            if a["kind"] != "console":
                continue
            seen += 1
            r, dev = self.run_apply(n)
            self.assertEqual(r["result"], "applied", (n, r))
            up = ["no shutdown"] if n in ("viosl2", "asa") else []                # a new one's ports are shut, and its config never says up
            self.assertEqual(dev.applied, [l.strip() for l in CONFIG.strip("\n").split("\n")] + up, n)
            self.assertIn("3 lines", r["reason"], n)
            if any("copy running-config" in str(s.get("send")) or s.get("send") in ("save", "commit", "write memory", "commit and-quit") for s in a["steps"]):
                self.assertTrue(dev.saved, n)                       # and it is kept on the device, as the family's steps say
        self.assertEqual(seen, 14)                                 # vIOS-L2 and ASAv joined 12-07 (config disk unread); ASAv left 12-23 (A9: read with Rock Ridge)

    def test_every_disk_family_loaded_from_the_console_mounts_its_disk_and_commits(self):
        seen = 0
        for n in FAMILIES:
            a = APPLY[n]
            if a["kind"] != "config_disk" or a.get("phase") != "after_boot":
                continue
            seen += 1
            r, dev = self.run_apply(n, creds={"user": "root", "password": None})
            self.assertEqual(r["result"], "applied", (n, r))
            self.assertIsNotNone(dev.mounted, n)
            self.assertIn("disk:" + dev.mounted, dev.applied, n)
            self.assertTrue(dev.saved, n)
            self.assertEqual(dev.mode, "cli", n)                    # no login was typed: nothing to sign out of
            self.assertIn("config disk", r["reason"], n)
        self.assertEqual(seen, 5)

    def test_a_vmx_control_plane_whose_disk_is_the_other_cd_gets_the_second_mount(self):
        r, dev = self.run_apply("vmxvcp", dev=lambda clock: Junos(clock, cds=("cd0",)))
        self.assertEqual((r["result"], dev.mounted), ("applied", "cd0"))
        self.assertEqual([t for t in dev.typed if t.startswith("mount")], ["mount -t cd9660 /dev/cd1 /mnt", "mount -t cd9660 /dev/cd0 /mnt"])
        r, dev = self.run_apply("vmxvcp", dev=lambda clock: Junos(clock, cds=("cd1",)))
        self.assertEqual([t for t in dev.typed if t.startswith("mount")], ["mount -t cd9660 /dev/cd1 /mnt"])

    def test_a_vmx_licence_kept_in_the_settings_is_added_and_none_is_typed_without_one(self):
        r, dev = self.run_apply("vmxvcp", creds={"licence": "JUNOS123 aaaa bbbb\n  cccc"})
        self.assertIn("request system license add terminal", dev.typed)
        self.assertIn("JUNOS123 aaaa bbbb", dev.typed)
        r, dev = self.run_apply("vmxvcp")
        self.assertNotIn("request system license add terminal", dev.typed)

    def test_a_junos_device_at_its_login_is_entered_with_the_settings_and_refused_without(self):
        r, dev = self.run_apply("vmx", dev=lambda clock: Junos(clock, user="root"), creds={"user": "root"})
        self.assertEqual(r["result"], "applied", r)
        self.assertEqual(dev.mode, "login")                         # the CLI and the shell it signed in to are closed again
        r, dev = self.run_apply("vmx", dev=lambda clock: Junos(clock, user="root"))
        self.assertEqual(r["result"], "failed")
        self.assertIn("asks for a login", r["reason"])
        self.assertEqual(dev.applied, [])

    def test_pfsense_first_boot_answers_its_questions_and_restarts_with_the_config_from_the_disk(self):
        saved = '<?xml version="1.0"?>\n<pfsense>\n  <version>23.3</version>\n  <system><hostname>fw1</hostname></system>\n</pfsense>\n'
        older = type("OlderPfsense", (Pfsense,), {"vlans_q": "Do you want to set up VLANs now [y|n]? "})
        for label, make in (("interfaces not assigned", lambda clock: Pfsense(clock, assigned=False, disk=saved)),
                            ("an older release's question", lambda clock: older(clock, assigned=False, disk=saved)),
                            ("an image that boots to its menu", lambda clock: Pfsense(clock, disk=saved))):
            r, dev = self.run_apply("pfsense", dev=make, text=saved)
            self.assertEqual(r["result"], "applied", (label, r))
            self.assertEqual(dev.applied, ["mount -t cd9660 /dev/cd0 /mnt", "cp /mnt/config.xml /conf/config.xml",
                                           "rm -f /tmp/config.cache", "reboot"], label)
            self.assertEqual((dev.running, dev.active, dev.cache, dev.rebooted), (saved, saved, False, True), label)
        self.assertEqual(dev.typed[0], "8")                         # at its menu: nothing answered that was not asked
        r, dev = self.run_apply("pfsense", dev=lambda clock: Pfsense(clock, assigned=False, disk=saved), text=saved)
        self.assertEqual(dev.typed[:4], ["n", "vtnet0", "", "y"])   # never an empty WAN answer: that only asks again
        r, dev = self.run_apply("pfsense", dev=lambda clock: Pfsense(clock, assigned=False, disk=saved), text=saved, doors=RealDoors)
        self.assertEqual((r["result"], dev.typed[:4]), ("applied", ["n", "vtnet0", "", "y"]), r)   # asked before the look: no Enter first

    def test_pfsense_that_rejects_the_wan_name_is_a_failure_and_nothing_is_copied(self):
        e1000 = type("E1000Pfsense", (Pfsense,), {"ifaces": ("em0", "em1")})
        r, dev = self.run_apply("pfsense", dev=lambda clock: e1000(clock, assigned=False, disk="<pfsense/>\n"), text="<pfsense/>\n")
        self.assertEqual(r["result"], "failed", r)
        self.assertEqual((dev.applied, dev.rebooted), ([], False))

    def test_mikrotik_menu_lines_and_wrapped_lines_reach_routeros_as_its_export_wrote_them(self):
        export = ("# dec/05/2026 10:00:00 by RouterOS 7.11\n# software id = ABCD-1234\n/interface bridge\nadd name=br0\n/ip address\n"
                  "add address=10.0.0.1/24 comment=\"uplink to the core\" \\\n    interface=ether1 network=10.0.0.0\n"
                  "/ip route\nadd disabled=no distance=1 dst-address=0.0.0.0/0 \\\n    gateway=10.0.0.254 routing-table=main \\\n    scope=30\n"
                  "/system identity\nset name=r1\n")
        r, dev = self.run_apply("mikrotik", text=export)
        self.assertEqual(r["result"], "applied", r)
        self.assertNotIn("refused", r["reason"])
        self.assertEqual(dev.commands, [("/interface/bridge", "add name=br0"),
                                        ("/ip/address", 'add address=10.0.0.1/24 comment="uplink to the core" interface=ether1 network=10.0.0.0'),
                                        ("/ip/route", "add disabled=no distance=1 dst-address=0.0.0.0/0 gateway=10.0.0.254 routing-table=main scope=30"),
                                        ("/system/identity", "set name=r1")])
        self.assertEqual((dev.path, dev.cont, dev.typed[-1]), ("", None, "/"))      # left at the top menu, nothing half-typed

    def test_a_line_the_device_refuses_is_counted_and_named(self):
        r, dev = self.run_apply("veos", text="hostname R9\nbogus line one\nbogus two\n")
        self.assertEqual(r["result"], "partial")                        # audit 12-08, M70: never "applied" for a part
        self.assertIn("refused 2 of them (lines 2, 3)", r["reason"])    # M69: by number; a line's text can hold a password
        self.assertNotIn("bogus", r["reason"])

    def test_a_device_that_stops_answering_in_the_middle_is_a_failure_with_the_line(self):
        class Dies(Vyos):
            def command(self, line):
                super().command(line)
                if len(self.applied) == 2:
                    self.echo, self.say = False, lambda text: None
        r, dev = self.run_apply("vyos", dev=lambda clock: Dies(clock))
        self.assertEqual(r["result"], "failed")
        self.assertIn("line 3 of 3", r["reason"])

    def test_cat9kv_fallback_types_the_users_enable_secret_and_never_one_of_its_own(self):
        seen = 0
        for n in FAMILIES:
            fb = APPLY[n].get("fallback")
            if not fb:
                continue
            seen += 1
            r, dev = self.run_apply(n, method=fb, dev=lambda clock: Fresh(clock, enable="Lab-12345"), creds={"enable": "Lab-12345"})
            self.assertEqual(r["result"], "applied", (n, r))
            self.assertEqual((dev.secret, dev.saved, getattr(dev, "reloaded", False)), ("Lab-12345", True, True), n)
            r, dev = self.run_apply(n, method=fb, dev=lambda clock: Fresh(clock), creds={})
            self.assertEqual(r["result"], "failed", n)
            self.assertIn("enable secret", r["reason"], n)
            self.assertFalse(hasattr(dev, "secret"), n)
        self.assertEqual(seen, 3)                                   # the three Catalyst 9000V families


    def test_cat9kv_fallback_follows_every_first_boot_path_to_a_reload(self):
        paths = {"secret asked, saved by its selection": dict(),
                 "secret asked, a stack's second confirm": dict(confirms=2),
                 "secret asked, running config changed before the reload": dict(modified=True),
                 "a secret already there: straight to Press RETURN": dict(asks_secret=False)}
        seen = 0
        for n in FAMILIES:
            fb = APPLY[n].get("fallback")
            if not fb:
                continue
            seen += 1
            for label, kw in paths.items():
                r, dev = self.run_apply(n, method=fb, dev=lambda clock: Fresh(clock, enable="Lab-12345", **kw), creds={"enable": "Lab-12345"})
                self.assertEqual(r["result"], "applied", (n, label, r))
                self.assertEqual((dev.saved, dev.reloaded, dev.kept_running, dev.stage), (True, True, False, "down"), (n, label))
                self.assertEqual(dev.enable, "Lab-12345", (n, label))
                if kw.get("asks_secret") is not False:
                    self.assertIn("2", dev.typed, (n, label))      # the made script is saved with the user's own secret
            r, dev = self.run_apply(n, method=fb, dev=lambda clock: Fresh(clock, enable="Lab-12345", logs_reload=False), creds={"enable": "Lab-12345"})
            self.assertEqual(r["result"], "failed", n)              # no word that the reload started: never said as given
        self.assertEqual(seen, 3)

# ---------------------------------------------------------------- the runner with the rest of twinax stood in
def lab_tree(nodes, configs=None):
    root = ET.Element("lab", {"name": "t", "id": LAB_ID})
    box = ET.SubElement(ET.SubElement(root, "topology"), "nodes")
    for nid, (name, template, kind) in nodes.items():
        ET.SubElement(box, "node", {"id": str(nid), "name": name, "template": template, "type": kind, "config": "0"})
    tree = ET.ElementTree(root)
    for nid, text in (configs or {}).items():
        cfgrunner.set_config(tree, {"op": "set_config", "node": nid, "config": text, "boot_from_saved": True})
    return tree


class FakeLab:
    def __init__(self, tree):
        self.tree, self.ops, self.events = tree, [], []

    def apply(self, op, by, check=None):
        if check:
            check(self.tree)                                      # as the live engine does, under the lab's lock
        prev = {}
        norm = cfgrunner.set_config(self.tree, op, prev)
        self.ops.append((norm, by, prev))
        return {"op": norm, "prev": prev}

    def emit(self, payload, by, prev=None):
        self.events.append(payload)


class Doors(cfgrunner.Service):
    """The rest of twinax for a test: one lab, scripted devices by node number, settings and a folder per device."""

    def __init__(self, dev=None, clock=None, creds=None, lab=None, devices=None, up=None, folders=None, records=None):
        self.clock, self.creds, self._lab = clock or Clock(), creds or {}, lab
        self.devices = devices if devices is not None else {1: dev}
        self.up, self.folders, self.records, self.said, self.opened = up, folders or {}, records or {}, [], []
        self.state_file = os.path.join(tempfile.mkdtemp(prefix="twx-cfgstate-"), "state.json")

    def lab(self, rel):
        return self._lab

    def rel_of(self, lab_id):
        return "/t.yaml"

    def running(self, lab, tenant):
        return set(self.devices) if self.up is None else set(self.up)

    def tenant(self, lab_id, node):
        return 0

    def settings(self, lab_id, node):
        c = self.creds.get(node, self.creds) if any(isinstance(k, int) for k in self.creds) else self.creds
        return {"user": c.get("user"), "password": c.get("password"), "enable": c.get("enable"), "licence": c.get("licence")}

    def timeout(self, lab):
        return 60

    def console(self, lab_id, node, tenant):
        import contextlib

        @contextlib.contextmanager
        def one():
            dev = self.devices.get(node)
            if dev is None:
                raise cfgrunner.Unreachable(f"{cfgrunner.NO_ANSWER}: its console is not reachable")
            self.opened.append(node)
            yield cfgrunner.Console(dev, self.clock)
        return one()

    def record(self, lab_id, node):
        r = self.records.get(node)
        return r() if callable(r) else r

    def running_record(self, lab_id, node):
        return self.record(lab_id, node)

    def folder(self, lab_id, node):
        return self.folders.get(node)

    def emit(self, lab_id, payload):
        self.said.append(payload)

    def own_day0(self, lab, nd):
        return getattr(self, "own", False)


class RealDoors(Doors):
    """The console as the recorder serves it: a conversation is given what is printed after it opened, and the recorder's
    replay of the boot so far as its `screen` (`replay` False: no recorder there). The plain Doors hands a look the whole
    boot text as new, which no real console does (re-audit 12-14, D2-02)."""
    replay = True

    def console(self, lab_id, node, tenant):
        import contextlib
        dev, inner = self.devices[node], super().console(lab_id, node, tenant)
        if not hasattr(dev, "all"):
            dev.all, say = dev.out.decode(), dev.say
            def said(text):
                before = len(dev.out)
                say(text)
                dev.all += dev.out[before:].decode()
            dev.say = said

        @contextlib.contextmanager
        def one():
            with inner as con:
                dev.out = bytearray()
                con.screen = dev.all.replace("\r", "")[-4000:] if self.replay else ""
                yield con
        return one()


class ExportALab(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.tmp = tempfile.mkdtemp(prefix="twx-cfg-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        nodes = {1: ("R1", "vios", "qemu"), 2: ("SW", "veos", "qemu"), 3: ("PC", "linux", "qemu"), 4: ("FW", "vyos", "qemu"),
                 5: ("I1", "iol", "iol"), 6: ("P1", "vpcs", "vpcs"), 7: ("X", "vmx", "qemu"), 8: ("I2", "iol", "iol"), 9: ("P2", "vpcs", "vpcs")}
        self.lab = FakeLab(lab_tree(nodes))
        self.devs = {1: device_for(EXPORT["vios"], self.clock)[0], 2: device_for(EXPORT["veos"], self.clock, user="admin")[0],
                     4: device_for(EXPORT["vyos"], self.clock)[0], 5: device_for(EXPORT["iol"]["running"], self.clock)[0],
                     6: Vpcs(self.clock, running="set pcname PC1\nip 10.0.0.5/24 10.0.0.1\n"), 9: Vpcs(self.clock)}
        self.devs[6].folder = self.tmp
        os.makedirs(os.path.join(self.tmp, "iol8"))
        with open(os.path.join(self.tmp, "iol8", "nvram_00008"), "wb") as f:
            f.write(cfgrunner.nvram_write("hostname I2\nend\n", 64))
        self.doors = Doors(clock=self.clock, lab=self.lab, devices=self.devs, up={1, 2, 3, 4, 5, 6, 9},
                           folders={6: self.tmp, 8: os.path.join(self.tmp, "iol8")}, creds={})
        self.runner = cfgrunner.Runner(self.doors, sleep=lambda s: None, clock=self.clock)

    def test_a_device_replaced_while_its_config_was_read_never_gets_that_config(self):
        """Codex part 3, A21: deleted meanwhile and another put at its number, the old device's text became the new one's
        saved config, and the export said so."""
        real = self.runner._read

        def read(lab_id, nid, *a, **k):
            got = real(lab_id, nid, *a, **k)
            for n in self.lab.tree.getroot().iter("node"):                 # while R1 was being read: renamed and retyped,
                if n.get("id") == "1":                                     # as a new device at its number
                    n.set("name", "NEW"); n.set("template", "veos")
            return got
        self.runner._read = read
        out = self.runner.export("/t.yaml", [1], tenant=0, by="amal")
        self.assertEqual(out["results"][0]["result"], "failed")
        self.assertIn("deleted or replaced", out["results"][0]["reason"])
        self.assertEqual(self.lab.ops, [])                                 # nothing was saved

    def test_the_whole_lab_one_plain_result_per_device(self):
        out = self.runner.export("/t.yaml", None, tenant=0, by="amal")
        by = {r["node"]: r for r in out["results"]}
        self.assertEqual([r["node"] for r in out["results"]], list(range(1, 10)))
        self.assertEqual((by[1]["result"], by[1]["reason"]), ("exported", "exported"))
        self.assertEqual((by[3]["result"], by[3]["reason"]), ("no_method", "no export method for this family"))
        self.assertEqual(by[2]["result"], "login")                  # it asks for a login the settings do not hold
        self.assertIn("settings", by[2]["reason"])
        self.assertEqual(by[4]["result"], "exported")
        self.assertEqual(by[5]["result"], "exported")               # a running IOL device: over its console
        self.assertEqual(by[6]["result"], "exported")               # a VPCS on this server: its own save
        self.assertEqual(by[7]["result"], "not_running")
        self.assertEqual(by[8]["result"], "exported")               # a stopped IOL device: from its NVRAM
        self.assertEqual(by[9]["result"], "exported")               # a VPCS whose folder is on another machine: from what it shows
        self.assertEqual((out["exported"], out["asked"]), (6, 9))
        self.assertEqual(cfgrunner.saved(self.lab.tree, 1), IOS_RUN)
        self.assertEqual(cfgrunner.saved(self.lab.tree, 6), "set pcname PC1\nip 10.0.0.5/24 10.0.0.1\n")
        self.assertEqual(cfgrunner.saved(self.lab.tree, 8), "hostname I2\nend\n")
        self.assertEqual(cfgrunner.saved(self.lab.tree, 9), "set pcname PC1\nip 10.0.0.5/24 10.0.0.1\nip dns 9.9.9.9\n")
        self.assertIsNone(cfgrunner.saved(self.lab.tree, 2))        # nothing kept for a device that was not read
        self.assertTrue(all(by_ == "amal" for _, by_, _ in self.lab.ops))
        self.assertEqual(os.listdir(self.tmp), ["iol8"])            # the VPCS's export file is gone again; startup.vpc never touched
        self.assertEqual([r["bytes"] for r in out["results"] if r["result"] == "exported"][0], len(IOS_RUN))

    def test_a_selection_and_a_device_that_does_not_answer(self):
        self.devs[4].closed = True
        out = self.runner.export("/t.yaml", [1, 4], tenant=0)
        self.assertEqual([(r["node"], r["result"]) for r in out["results"]], [(1, "exported"), (4, "no_answer")])
        self.assertTrue(out["results"][1]["reason"].startswith("device did not answer") or "console closed" in out["results"][1]["reason"])
        self.assertEqual(cfgrunner.saved(self.lab.tree, 1), IOS_RUN)   # the one that answered is kept all the same
        out = self.runner.export("/t.yaml", [44], tenant=0)
        self.assertEqual(out["results"][0]["result"], "failed")

    def test_no_secret_is_ever_in_a_result(self):
        self.doors.creds = {"user": "admin", "password": "Wr0ng-pass", "enable": "S3cret-en"}
        self.devs[2] = device_for(EXPORT["veos"], self.clock, user="admin", password="right")[0]
        out = self.runner.export("/t.yaml", [2], tenant=0)
        self.assertEqual(out["results"][0]["result"], "login")
        self.assertNotIn("Wr0ng-pass", repr(out))
        self.assertNotIn("S3cret-en", repr(out))

    def cut(self, dev, times):
        """The device's printout ends after its first line, `times` times: someone broke it off on the shared console."""
        whole, dev.reads = dev.running, 0

        class Cut(type(dev)):
            @property
            def running(self):
                self.reads += 1
                return whole.split("\n")[0] + "\n" if self.reads <= times else whole

            @running.setter
            def running(self, v):
                pass
        dev.__class__ = Cut
        return whole

    def test_a_printout_broken_off_is_never_kept_as_whole_in_silence(self):
        """Re-audit 12-14, D-N4 (D2-11): VyOS prints no closing line, so a part was stored and called `exported`."""
        whole = self.cut(self.devs[4], 1)
        out = self.runner.export("/t.yaml", [4], tenant=0)["results"][0]
        self.assertEqual(out["result"], "exported")
        self.assertIn("two reads of it differ", out["reason"])              # said, since one of them was a part (fault 28)
        self.assertEqual(cfgrunner.saved(self.lab.tree, 4), whole)          # read a second time: the longer one
        self.devs[4] = device_for(EXPORT["vyos"], self.clock)[0]
        long = whole * 3
        cfgrunner.set_config(self.lab.tree, {"op": "set_config", "node": 4, "config": long})
        self.doors.devices = {**self.devs}
        self.cut(self.devs[4], 9)                                           # short each time: kept, and said
        out = self.runner.export("/t.yaml", [4], tenant=0)["results"][0]
        self.assertEqual(out["result"], "exported")
        self.assertIn("much shorter than the config kept before (1 lines, it was 6)", out["reason"])
        self.assertEqual(self.devs[4].reads, 2)

    def test_a_second_read_that_fails_keeps_the_first_and_says_so(self):
        real, reads = self.runner._read, []

        def read(*a, **k):
            reads.append(1)
            if len(reads) > 1:
                raise cfgrunner.Unreachable("its console is not reachable")
            return real(*a, **k)
        self.runner._read = read
        out = self.runner.export("/t.yaml", [4], tenant=0)["results"][0]
        self.assertEqual((out["result"], len(reads)), ("exported", 2))
        self.assertIn("could not be read a second time", out["reason"])
        self.assertTrue(cfgrunner.saved(self.lab.tree, 4))

    def test_a_dynamips_printout_without_its_end_is_refused(self):
        """D2-11: IOS ends its printout with `end` on these routers too, and their definitions did not say so."""
        for n in ("c1710", "c3725", "c7200"):
            dev, kept = device_for(EXPORT[n], self.clock)
            self.assertEqual(cfgrunner.read_running(console(dev, self.clock), EXPORT[n], {}), kept, n)
            dev = device_for(EXPORT[n], self.clock)[0]
            dev.running = "!\nversion 12.4\nhostname R1\n"
            with self.assertRaises(cfgrunner.Silent, msg=n):
                cfgrunner.read_running(console(dev, self.clock), EXPORT[n], {})


class AfterTheBoot(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.sleep = lambda s: setattr(self.clock, "t", self.clock.t + s)

    def runner(self, template, dev, saved=CONFIG, boot=True, **doors):
        tree = lab_tree({1: ("D1", template, "qemu")}, {1: saved} if saved else None)
        if not boot:
            cfgrunner.set_config(tree, {"op": "set_config", "node": 1, "boot_from_saved": False})
        self.doors = Doors(dev, self.clock, lab=FakeLab(tree), **doors)
        return cfgrunner.Runner(self.doors, sleep=self.sleep, clock=self.clock)

    def test_a_first_boot_is_served_once_and_a_restart_of_the_service_does_not_serve_it_again(self):
        dev, _ = device_for(APPLY["veos"], self.clock)
        r = self.runner("veos", dev)
        d0 = {"result": "applied", "boot": 1765000000.5, "files": ["startup-config"]}
        t = r.booted(LAB_ID, 1, "m1", d0)
        t.join(10)
        self.assertEqual(dev.applied, [l.strip() for l in CONFIG.strip().split("\n")], self.doors.said)
        self.assertEqual([(s["op"], s["node"], s["result"], s["machine"]) for s in self.doors.said], [("day0", 1, "applied", "m1")])
        self.assertIsNone(r.booted(LAB_ID, 1, "m1", d0))            # the same report again
        again = cfgrunner.Runner(self.doors, sleep=self.sleep, clock=self.clock)      # the service restarted: its file remembers
        self.assertIsNone(again.booted(LAB_ID, 1, "m1", d0))
        self.assertEqual(len(dev.applied), 3)
        t = again.booted(LAB_ID, 1, "m1", {**d0, "boot": 1765009999.0})               # a wipe and a new first boot
        t.join(10)
        self.assertEqual(len(dev.applied), 6)

    def test_a_push_types_the_config_in_configuration_mode(self):
        """Duet B-316: 184 lines typed at `R1>` were 184 unknown commands, and the page said "Pushed 184 lines"."""
        lines = [l.strip() for l in CONFIG.strip().split("\n")]
        for family, kind in (("vios", Ios), ("csr1000v", Ios), ("c7200", Ios), ("iol", Ios), ("viosl2", Ios), ("nxosv9k", Nxos), ("xrv9k", Xr), ("asav", Asa),
                             ("veos", Eos), ("vmx", Junos), ("vjunosswitch", Junos), ("vtedge", Plain)):
            with self.subTest(family):
                dev = kind(self.clock)
                if family == "vjunosswitch":                        # braces, not set lines
                    dev.command = lambda l, real=dev.command: real("load set terminal" if l == "load merge terminal" else l)
                r = self.runner(family, dev)
                got = r.push(LAB_ID, 1, 0, cfgrunner.push_method(family), CONFIG)
                self.assertEqual((got["result"], [l for l in dev.applied if l != "commit"]), ("applied", lines), (got, dev.typed))
                self.assertNotIn(dev.mode, ("config", "load"))
                self.assertTrue(dev.saved or "commit" in dev.typed)
        class XrAsks(Xr):                                          # Duet V-7: a saved XR config ends in `end`, which in
            def command(self, line):                               # configuration mode asks about what is not committed yet
                if line == "end" and self.mode == "config" and "commit" not in self.typed:
                    self.ask = ("left",)
                    self.say("Uncommitted changes found, commit them before exiting(yes/no/cancel)? [cancel]:")
                else:
                    super().command(line)
        dev = XrAsks(self.clock)
        got = self.runner("xrv9k", dev).push(LAB_ID, 1, 0, cfgrunner.push_method("xrv9k"), CONFIG.rstrip() + "\nend\n")
        self.assertEqual((got["result"], [l for l in dev.applied if l != "commit"], dev.ask), ("applied", lines, None), (got, dev.typed))
        dev = ZtpEos(self.clock)                                    # Duet V-27: a push never restarts a device
        got = self.runner("veos", dev).push(LAB_ID, 1, 0, cfgrunner.push_method("veos"), CONFIG)
        self.assertEqual((got["result"], dev.boots, dev.applied), ("partial", 0, lines), (got, dev.typed))
        dev = Ios(self.clock)
        got = self.runner("vios", dev).push(LAB_ID, 1, 0, cfgrunner.push_method("vios"), "hostname R1\nbogus line\n")
        self.assertEqual(got["result"], "partial")
        self.assertIn("refused 1 of them (line 2)", got["reason"])
        self.assertEqual([cfgrunner.push_method(f) for f in ("fortinet", "vpcs", "docker", "linux", "timos")], [None] * 5)   # lines at its prompt
        self.assertEqual([cfgrunner.push_method(f) for f in ("paloalto", "pfsense")], [False] * 2)                            # a file, not lines

    def waiting_runner(self, saved=CONFIG):
        """A runner whose device's console is not up yet, and whose waits hold until the test lets them go."""
        r = self.runner("veos", None, saved=saved, devices={})
        self.gate, self.waits = threading.Event(), threading.Event()

        def sleep(s):
            self.waits.set()
            self.gate.wait(10)
            self.clock.t += s
        r.sleep = sleep
        self.addCleanup(self.gate.set)
        return r

    def lines(self, text):
        return [l.strip() for l in text.strip().split("\n")]

    def test_stop_edit_wipe_and_start_within_the_wait_gives_the_new_config_never_the_old(self):
        new = "hostname NEW\ninterface Loopback1\n"
        r = self.waiting_runner()
        old = r.booted(LAB_ID, 1, "m1", {"result": "applied", "boot": 1.0})
        self.assertTrue(self.waits.wait(10))                      # the first boot's thread waits for its console
        cfgrunner.set_config(self.doors._lab.tree, {"op": "set_config", "node": 1, "config": new})       # stopped, edited, wiped
        dev, _ = device_for(APPLY["veos"], self.clock)
        self.doors.devices[1] = dev                               # started: the new boot's console is up
        t = r.booted(LAB_ID, 1, "m1", {"result": "applied", "boot": 2.0})
        self.assertIsNotNone(t)                                   # the newer boot gets its own thread
        self.gate.set()
        t.join(10), old.join(10)
        self.assertEqual(dev.applied, self.lines(new))            # once, and only the new config
        self.assertEqual([(s["op"], s["result"]) for s in self.doors.said], [("day0", "applied")])
        self.assertEqual(self.doors.state()[f"{LAB_ID}/1"]["boot"], "2.0")

    def test_stop_switch_to_boot_from_scratch_wipe_and_start_types_nothing(self):
        r = self.waiting_runner()
        old = r.booted(LAB_ID, 1, "m1", {"result": "applied", "boot": 1.0})
        self.assertTrue(self.waits.wait(10))
        cfgrunner.set_config(self.doors._lab.tree, {"op": "set_config", "node": 1, "boot_from_saved": False})
        dev, _ = device_for(APPLY["veos"], self.clock)
        self.doors.devices[1] = dev
        t = r.booted(LAB_ID, 1, "m1", {"result": "applied", "boot": 2.0})
        self.gate.set()
        t.join(10), old.join(10)
        self.assertEqual((dev.applied, self.doors.said), ([], []))

    def test_an_edit_made_while_the_device_boots_is_what_is_typed(self):
        new = "hostname EDITED\n"
        for edit, want in (({"config": new}, self.lines(new)), ({"boot_from_saved": False}, [])):
            r = self.waiting_runner()
            t = r.booted(LAB_ID, 1, "m1", {"result": "applied", "boot": 1.0})
            self.assertTrue(self.waits.wait(10))
            cfgrunner.set_config(self.doors._lab.tree, {"op": "set_config", "node": 1, **edit})
            dev, _ = device_for(APPLY["veos"], self.clock)
            self.doors.devices[1] = dev                           # its console comes up
            self.gate.set()
            t.join(10)
            self.assertEqual(dev.applied, want, edit)

    def test_a_device_started_again_without_a_first_boot_while_waited_on_is_said_and_never_typed_into(self):
        r = self.waiting_runner()
        old = r.booted(LAB_ID, 1, "m1", {"result": "applied", "boot": 1.0})
        self.assertTrue(self.waits.wait(10))
        dev, _ = device_for(APPLY["veos"], self.clock)
        self.doors.devices[1] = dev
        self.assertIsNone(r.booted(LAB_ID, 1, "m1", {"result": "skipped", "boot": 2.0}))     # stopped and started, no wipe
        self.gate.set()
        old.join(10)
        self.assertEqual(dev.typed, [])
        self.assertEqual([(s["op"], s["result"]) for s in self.doors.said], [("day0", "failed")])
        self.assertIn("Wipe the device and start it", self.doors.said[0]["reason"])

    def test_a_restart_of_the_service_mid_apply_resumes_it_for_the_current_boot(self):
        dev, _ = device_for(APPLY["veos"], self.clock)
        r = self.runner("veos", dev)
        key = f"{LAB_ID}/1"
        self.doors.state_put({key: {"boot": "5.0", "result": "started", "at": int(time.time())}})     # what the stopped service left
        t = r.booted(LAB_ID, 1, "m1", {"result": "applied", "boot": 5.0})                            # the machine says it again
        self.assertIsNotNone(t)
        t.join(10)
        self.assertEqual(dev.applied, self.lines(CONFIG))
        self.assertEqual([(s["op"], s["result"]) for s in self.doors.said], [("day0", "applied")])
        self.assertEqual(self.doors.state()[key]["result"], "applied")
        self.assertIsNone(r.booted(LAB_ID, 1, "m1", {"result": "applied", "boot": 5.0}))            # served now: never twice

    def test_a_restart_of_the_service_mid_apply_that_cannot_be_resumed_is_said_as_failed(self):
        dev, _ = device_for(APPLY["veos"], self.clock)
        r = self.runner("veos", dev)
        key = f"{LAB_ID}/1"
        self.doors.state_put({key: {"boot": "5.0", "result": "started", "at": int(time.time())}})
        self.assertIsNone(r.booted(LAB_ID, 1, "m1", {"result": "applied", "boot": 5.5, "reason": "its files are in; it has not booted yet"}))
        self.assertEqual(self.doors.said, [])                                                         # a start under way: its word follows
        self.assertIsNone(r.booted(LAB_ID, 1, "m1", {"result": "skipped", "boot": 6.0}))            # it started again since
        self.assertEqual([(s["op"], s["result"]) for s in self.doors.said], [("day0", "failed")])
        self.assertIn("Wipe the device and start it", self.doors.said[0]["reason"])
        self.assertEqual(self.doors.state()[key]["result"], "failed")
        self.assertIsNone(r.booted(LAB_ID, 1, "m1", {"result": "skipped", "boot": 6.0}))
        self.assertEqual((len(self.doors.said), dev.typed), (1, []))                                 # said once, never typed

    def test_a_config_on_the_devices_own_flash_is_said_not_given_never_applied(self):
        """Audit 12-13, D2-15: SR OS reads config.cfg from its cf3: flash; nothing writes it, yet the start said "applied"
        and the editor said "config disk"."""
        dev, _ = device_for(APPLY["veos"], self.clock)
        r = self.runner("timos", dev)
        got = r.after_boot(LAB_ID, 1)
        self.assertEqual((got["result"], got["reason"]), ("failed", cfgrunner.NO_FLASH))
        self.assertEqual(dev.typed, [])
        self.assertIn("not given", cfgrunner.ways("timos")["apply"])
        self.assertFalse(cfgrunner.gives("timos"))

    def test_a_type_that_gives_the_config_with_day0_files_of_its_own_is_never_typed_into_as_well(self):
        dev, _ = device_for(APPLY["veos"], self.clock)
        r = self.runner("veos", dev)
        self.doors.own = True
        self.assertIsNone(r.after_boot(LAB_ID, 1))
        self.assertEqual(dev.typed, [])
        et = types.SimpleNamespace(STORE="store", devtypes=types.SimpleNamespace(
            type_of=lambda store, nd: {"day0": {"files": [{"name": "cfg", "how": "disk", "lab_config": True}]}} if nd.get("template") == "mine" else {}))
        with patch.dict(sys.modules, {"enginetypes": et}):                      # the service's own door, on the type store
            self.assertTrue(cfgrunner.Service().own_day0(None, {"template": "mine"}))
            self.assertFalse(cfgrunner.Service().own_day0(None, {"template": "veos"}))
        # audit 12-13, D2-16: VyOS's own files (cloud-init) set only its host name: its saved config is still typed in
        import json
        with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "devtypes", "vyos.json")) as f:
            vyos = json.load(f)
        et.devtypes.type_of = lambda store, nd: vyos
        with patch.dict(sys.modules, {"enginetypes": et}):
            self.assertFalse(cfgrunner.Service().own_day0(None, {"template": "vyos"}))
        with patch.dict(sys.modules):
            sys.modules.pop("enginetypes", None)
            self.assertFalse(cfgrunner.Service().own_day0(None, {"template": "mine"}))

    def test_a_later_boot_a_failed_start_and_files_not_yet_booted_with_start_nothing(self):
        dev, _ = device_for(APPLY["veos"], self.clock)
        r = self.runner("veos", dev)
        for d0 in ({"result": "skipped", "boot": 1}, {"result": "failed", "boot": 2}, None,
                   {"result": "applied", "boot": 3, "reason": "its files are in; it has not booted yet"}):
            self.assertIsNone(r.booted(LAB_ID, 1, "m1", d0))
        self.assertEqual(dev.typed, [])

    def test_a_node_that_boots_from_scratch_or_has_no_saved_config_gets_nothing_typed(self):
        dev, _ = device_for(APPLY["veos"], self.clock)
        self.assertIsNone(self.runner("veos", dev, boot=False).after_boot(LAB_ID, 1))
        self.assertIsNone(self.runner("veos", dev, saved=None).after_boot(LAB_ID, 1))
        self.assertIsNone(self.runner("linux", dev).after_boot(LAB_ID, 1))
        self.assertEqual(dev.typed, [])

    def test_a_device_still_booting_is_only_looked_at_until_its_prompt_shows(self):
        dev, _ = device_for(APPLY["vyos"], self.clock)
        dev.out = bytearray()
        looks = []
        real_prompt = dev.prompt

        def booting():
            looks.append(self.clock.t)
            return real_prompt() if self.clock.t > 60 else "[  OK  ] Started a service\n"
        dev.prompt = booting
        dev.say("Booting...\n")
        r = self.runner("vyos", dev).after_boot(LAB_ID, 1)
        self.assertEqual(r["result"], "applied", r)
        self.assertEqual(dev.applied, [l.strip() for l in CONFIG.strip().split("\n")])
        self.assertGreater(self.clock.t, 60)

    def test_a_device_that_never_comes_up_is_said_and_nothing_is_typed_into_it(self):
        class Booting(Device):
            prompts = {"exec": ""}

            def prompt(self):
                return ""

            def command(self, line):
                self.say("loading...\n")
        dev = Booting(self.clock)
        r = self.runner("vyos", dev).after_boot(LAB_ID, 1)
        self.assertEqual(r["result"], "failed")
        self.assertIn("did not come up within 60 seconds, the lab's script timeout", r["reason"])
        self.assertEqual([t for t in dev.typed if t.strip()], [])

    def test_a_config_disk_is_confirmed_or_refused_by_the_devices_own_word(self):
        ok = self.runner("csr1000v", None, records={1: "booting\n%CVAC-4-CONFIG_DONE: Configuration generated from file cdrom0:/iosxe_config.txt was applied\n"})
        self.assertEqual(ok.after_boot(LAB_ID, 1), {"result": "applied", "way": "disk", "reason": "the device said it took its saved config"})
        bad = self.runner("csr1000v", None, records={1: "x\n*Dec 5: %CVAC-3-CONFIG_ERROR: Errors were encountered in executing commands\n"})
        r = bad.after_boot(LAB_ID, 1)
        self.assertEqual(r["result"], "failed")
        self.assertIn("%CVAC-3-CONFIG_ERROR", r["reason"])
        self.assertIsNone(self.runner("csr1000v", None, records={}).after_boot(LAB_ID, 1))     # not recorded: the machine's word stands
        late = iter(["boot\n", "boot\nmore\n", "boot\nmore\nbootstrap configure is applied successfully\n"])
        slow = self.runner("nxosv9k", None, records={1: lambda: next(late)})
        self.assertEqual(slow.after_boot(LAB_ID, 1)["result"], "applied")
        never = self.runner("csr1000v", None, records={1: "boot\n"}).after_boot(LAB_ID, 1)   # no word within the lab's limit: its
        self.assertEqual((never["result"], never["way"]), ("failed", "disk"))      # "applied" was a guess (audit 12-13, D2-06)
        self.assertIn("never said it took its config disk", never["reason"])
        self.assertGreaterEqual(self.clock.t, 60)

    def test_a_cat9kv_that_asks_its_first_boot_question_gets_its_config_copied_in_from_the_console(self):
        dev = Fresh(self.clock, enable="Lab-12345")
        r = self.runner("cat9kv", dev, creds={"enable": "Lab-12345"}).after_boot(LAB_ID, 1)
        self.assertEqual((r["result"], r["way"]), ("applied", "console"))
        self.assertIn("did not read its config disk", r["reason"])
        self.assertEqual((dev.secret, dev.saved, dev.reloaded), ("Lab-12345", True, True))
        dev = Fresh(self.clock)
        r = self.runner("cat9kv", dev, creds={}).after_boot(LAB_ID, 1)              # no enable secret in its settings: said, never made up
        self.assertEqual(r["result"], "failed")
        self.assertIn("enable secret", r["reason"])
        self.assertFalse(hasattr(dev, "secret"))

    def test_a_cat9kv_that_took_its_disk_is_not_typed_into(self):
        dev = Ios(self.clock)
        r = self.runner("cat9kv", dev, records={1: "%CVAC-4-CONFIG_DONE: Configuration generated\n"}).after_boot(LAB_ID, 1)
        self.assertEqual((r["result"], r["way"]), ("applied", "disk"))
        self.assertEqual(dev.typed, [])


class SetConfig(unittest.TestCase):
    """The lab edit of contract C1: {"op": "set_config", "node": id, "config": text | None, "boot_from_saved": bool}."""

    def setUp(self):
        self.tree = lab_tree({1: ("R1", "vios", "qemu"), 2: ("R2", "vios", "qemu")})

    def edit(self, prev=None, **op):
        return cfgrunner.set_config(self.tree, {"op": "set_config", **op}, prev)

    def test_save_replace_and_delete_with_what_was_there_before(self):
        prev = {}
        norm = self.edit(prev, node="1", config="héllo\n", boot_from_saved=True)
        self.assertEqual(norm, {"op": "set_config", "node": 1, "config": "héllo\n", "boot_from_saved": True})
        self.assertEqual(prev, {"config": None, "boot_from_saved": False})
        self.assertEqual((cfgrunner.saved(self.tree, 1), cfgrunner.boots_saved(self.tree, 1)), ("héllo\n", True))
        self.assertEqual(self.tree.getroot().find("objects/configs/config").text, base64.b64encode("héllo\n".encode()).decode())
        prev = {}
        self.edit(prev, node=1, config="two\n")
        self.assertEqual(prev, {"config": "héllo\n"})
        self.assertEqual(len(self.tree.getroot().findall("objects/configs/config")), 1)
        prev = {}
        norm = self.edit(prev, node=1, config=None)
        self.assertEqual(norm, {"op": "set_config", "node": 1, "config": None, "boot_from_saved": False})   # nothing left to boot from
        self.assertEqual(prev, {"config": "two\n", "boot_from_saved": True})
        self.assertEqual((cfgrunner.saved(self.tree, 1), cfgrunner.boots_saved(self.tree, 1)), (None, False))
        self.edit(node=1, **prev)                                                      # the undo puts it all back
        self.assertEqual((cfgrunner.saved(self.tree, 1), cfgrunner.boots_saved(self.tree, 1)), ("two\n", True))
        self.assertEqual(self.edit(node=1, config="")["config"], None)                 # "" deletes too

    def test_boot_from_saved_alone_leaves_the_text(self):
        self.edit(node=2, config="keep\n")
        prev = {}
        self.assertEqual(self.edit(prev, node=2, boot_from_saved=True), {"op": "set_config", "node": 2, "boot_from_saved": True})
        self.assertEqual(prev, {"boot_from_saved": False})
        self.assertEqual((cfgrunner.saved(self.tree, 2), cfgrunner.boots_saved(self.tree, 2)), ("keep\n", True))

    def test_a_refused_edit_changes_nothing(self):
        self.edit(node=1, config="one\n", boot_from_saved=True)
        before = ET.tostring(self.tree.getroot())
        for bad in ({"node": 9, "config": "x"}, {"node": 1, "config": 5}, {"node": 1}, {}, {"node": "x", "config": "x"}, {"node": None, "config": "x"},
                    {"node": 1, "boot_from_saved": "yes"}, {"node": 1, "config": "x", "boot_from_saved": 1}, {"node": 1, "config": "not base64 !", "b64": True},
                    {"node": 1, "config": "x" * (cfgrunner.MAX_CONFIG + 1)}):
            with self.assertRaises(ValueError, msg=bad):
                self.edit(**bad)
            self.assertEqual(ET.tostring(self.tree.getroot()), before, bad)

    def test_only_the_named_node_changes_and_bytes_that_are_not_text_can_be_put_back(self):
        self.edit(node=2, config="keep\n", boot_from_saved=True)
        cfgs = self.tree.getroot().find("objects/configs")
        ET.SubElement(cfgs, "config", {"id": "1"}).text = base64.b64encode(b"\xff\xfe").decode()
        prev = {}
        self.edit(prev, node=1, config="text\n")
        self.assertEqual(prev, {"config": base64.b64encode(b"\xff\xfe").decode(), "b64": True})
        self.assertEqual((cfgrunner.saved(self.tree, 2), cfgrunner.boots_saved(self.tree, 2)), ("keep\n", True))
        self.edit(node=1, **prev)                                                      # the undo: the same bytes
        self.assertEqual(cfgrunner.saved(self.tree, 1), b"\xff\xfe")


class Routes(unittest.TestCase):
    """The editor, upload and download, boot from saved or from scratch, delete saved, export: twinax's own routes."""

    def setUp(self):
        self.core = types.ModuleType("core")

        class Fail(Exception):
            def __init__(self, code, msg):
                super().__init__(msg)
                self.code, self.msg = code, msg
        self.core.Fail, self.core.SENT = Fail, object()
        self.core.need_lab = lambda user: user["lab"]
        self.core.EXTRA_ROUTES, self.core.CHANGES_LAB = {}, set()
        self.clock = Clock()
        self.lab = FakeLab(lab_tree({1: ("R1", "vios", "qemu"), 2: ("PC", "linux", "qemu"), 3: ("R3", "veos", "qemu")}, {1: "one\n"}))
        self.doors = Doors(clock=self.clock, lab=self.lab, devices={1: device_for(EXPORT["vios"], self.clock)[0]}, up={1})
        for p in (patch.dict(sys.modules, {"core": self.core}), patch.object(cfgrunner, "RUNNER", cfgrunner.Runner(self.doors, sleep=lambda s: None, clock=self.clock))):
            p.start()
            self.addCleanup(p.stop)
        self.sent = []
        handler = types.SimpleNamespace(reply=lambda code, **k: self.sent.append((code, k)))
        self.c = lambda q=None, body=None: types.SimpleNamespace(user={"lab": "/t.yaml", "tenant": 0, "username": "amal"}, cookie="", q=q or {},
                                                                 body=body or {}, handler=handler)

    def test_the_list_says_what_each_device_has_and_what_can_be_done_with_it(self):
        rows = cfgrunner.r_list(self.c())
        self.assertEqual(rows[0], {"node": 1, "name": "R1", "template": "vios", "saved": True, "bytes": 4, "boot": "saved", "running": True,
                                   "apply": "config disk", "export": True})
        self.assertEqual((rows[1]["saved"], rows[1]["apply"], rows[1]["export"], rows[1]["running"]), (False, None, False, False))
        self.assertEqual(rows[2]["apply"], "typed into its console")

    def test_the_editor_reads_saves_and_an_upload_is_the_same_save(self):
        self.assertEqual(cfgrunner.r_get(self.c(q={"node": "1"}))["data"], "one\n")
        got = cfgrunner.r_put(self.c(body={"node": 3, "data": "hostname sw\n", "boot": "saved"}))
        self.assertEqual((got["data"], got["boot"]), ("hostname sw\n", "saved"))
        self.assertEqual(self.lab.ops[-1][1], "amal")
        got = cfgrunner.r_put(self.c(body={"node": 3, "data": ""}))
        self.assertEqual((got["data"], got["boot"]), ("", "scratch"))
        for bad, code in (({"node": 99, "data": "x"}, 404), ({"node": "x", "data": "x"}, 400), ({"node": 1}, 400), ({"node": 1, "data": 7}, 400)):
            with self.assertRaises(self.core.Fail) as e:
                cfgrunner.r_put(self.c(body=bad))
            self.assertEqual(e.exception.code, code, bad)

    def test_download_gives_the_text_as_a_file_named_after_the_device(self):
        self.assertIs(cfgrunner.r_download(self.c(q={"node": "1"})), self.core.SENT)
        code, k = self.sent[0]
        self.assertEqual((code, k["raw"], k["extra"]["Content-Disposition"]), (200, b"one\n", 'attachment; filename="R1.cfg"'))
        with self.assertRaises(self.core.Fail) as e:
            cfgrunner.r_download(self.c(q={"node": "2"}))
        self.assertEqual(e.exception.code, 404)

    def test_boot_from_saved_or_scratch_for_all_or_a_selection_and_delete_saved(self):
        out = cfgrunner.r_boot(self.c(body={"from": "scratch"}))
        self.assertEqual((out["nodes"], out["skipped"]), ([1, 2, 3], []))
        self.assertFalse(cfgrunner.boots_saved(self.lab.tree, 1))
        out = cfgrunner.r_boot(self.c(body={"from": "saved"}))
        self.assertEqual((out["nodes"], out["skipped"]), ([1], [2, 3]))               # nothing to boot from: left, and named
        self.assertTrue(cfgrunner.boots_saved(self.lab.tree, 1))
        out = cfgrunner.r_boot(self.c(body={"from": "scratch", "nodes": [1]}))
        self.assertEqual(out["nodes"], [1])
        self.assertEqual(cfgrunner.saved(self.lab.tree, 1), "one\n")                  # the saved text stays
        for bad in ({"from": "x"}, {"from": "saved", "nodes": [9]}, {"from": "saved", "nodes": "1"}, {"from": "saved", "nodes": [True]}):
            with self.assertRaises(self.core.Fail, msg=bad):
                cfgrunner.r_boot(self.c(body=bad))
        self.assertEqual(cfgrunner.r_clear(self.c(body={"nodes": [1, 2]})), {"deleted": [1]})
        self.assertIsNone(cfgrunner.saved(self.lab.tree, 1))
        self.assertEqual(cfgrunner.r_clear(self.c()), {"deleted": []})

    def test_export_through_the_route_and_the_routes_are_registered_as_lab_changes(self):
        out = cfgrunner.r_export(self.c(body={"nodes": [1, 2]}))
        self.assertEqual([(r["node"], r["result"]) for r in out["results"]], [(1, "exported"), (2, "no_method")])
        cfgrunner.register(self.core)
        self.assertEqual(set(self.core.EXTRA_ROUTES), set(cfgrunner.ROUTES))
        # every POST changes the lab, export too: it signs in and types into the devices (audit 12-13, D2-08)
        self.assertEqual({p for m, p in cfgrunner.ROUTES if m == "POST"}, cfgrunner.CHANGES_LAB)


class AuditR2Exports(unittest.TestCase):
    """Audit 12-13, D2-11 to D2-14 and C1-06: what a config read keeps, types and says."""

    def test_a_printout_whose_end_never_came_is_not_kept_as_if_whole(self):
        method = {"format": "ios_cli", "trim": {"start_at": "(?m)^version ", "stop_after": r"(?m)^end\s*$"}}
        with self.assertRaises(cfgrunner.Silent) as e:
            cfgrunner.tidy(("version 15\nhostname R1\ninterface Gi0/0\n", "", "", False), method)
        self.assertIn("cut short", str(e.exception))
        text = cfgrunner.tidy(("version 15\nhostname R1\n*Mar  1 00:01:02.123: %LINK-3-UPDOWN: Interface Gi0/1, changed state to up\n"
                               "Dec 13 10:00:00.123: %SYS-5-CONFIG_I: Configured from console\nend\n", "", "", False), method)
        self.assertEqual(text, "version 15\nhostname R1\nend\n")             # log messages printed meanwhile are not config

    def test_the_line_above_an_aruba_config_is_no_part_of_it(self):
        """Final audit D-11."""
        self.assertEqual(cfgrunner.tidy(("Current configuration:\n!\nhostname SW1\n", "", "", False), {"format": "aoscx_cli"}), "!\nhostname SW1\n")

    def test_a_banner_line_that_is_just_end_does_not_cut_the_config(self):
        """Fault 25: the printout was cut at the first `end` line, a banner's: every interface behind it was lost."""
        cfg = "version 15\nhostname R1\nbanner motd ^C\nlab rules\nend\n^C\ninterface Loopback0\n ip address 1.1.1.1 255.255.255.255\n!\nend\n"
        for fmt, stop in (("ios_cli", r"(?m)^end\s*$"), ("asa_cli", r"(?m)^: end\s*$")):
            with self.subTest(fmt):
                method = {"format": fmt, "trim": {"start_at": "(?m)^version ", "stop_after": stop}}
                text = cfgrunner.tidy((cfg.replace("\nend\n", "\n: end\n") if "asa" in fmt else cfg, "", "", False), method)
                self.assertIn("interface Loopback0", text)
                self.assertTrue(text.rstrip().endswith("end"))
        method = {"format": "ios_cli", "trim": {"start_at": "(?m)^version ", "stop_after": r"(?m)^end\s*$"}}
        self.assertEqual(cfgrunner.tidy(("version 15\nhostname R1\nend\n", "", "", False), method), "version 15\nhostname R1\nend\n")

    def test_a_running_dynamips_router_that_cannot_be_read_keeps_the_labs_config(self):
        """Fault 26: its console in config mode, or its printout cut: the NVRAM's older `write memory` replaced the lab's config as exported."""
        kept = "!\nversion 12.4\nhostname R1\nrouter ospf 1\n network 1.0.0.0 0.255.255.255 area 0\n!\nend\n"
        nvram = "!\nhostname Router\nend\n"

        def run(dev, before, up=True):
            lab = FakeLab(lab_tree({4: ("X", "c3725", "qemu")}, {4: before} if before else None))
            doors = Doors(clock=dev.clock, lab=lab, devices={4: dev}, up={4} if up else set(), creds={"user": "admin"})
            doors.machine_config = lambda *a: nvram
            r = cfgrunner.Runner(doors, sleep=lambda s: None, clock=dev.clock).export("/t.yaml", [4])["results"][0]
            return r, cfgrunner.saved(lab.tree, 4)

        def cut():
            dev = device_for(EXPORT["c3725"], Clock())[0]
            dev.running = "!\nversion 12.4\nhostname R1\n"
            return dev

        def in_config_mode():
            dev = device_for(EXPORT["c3725"], Clock())[0]
            dev.mode = "config"
            dev.out.clear()
            dev.say(dev.prompt())
            return dev
        for name, make in (("cut", cut), ("config mode", in_config_mode)):
            with self.subTest(name):
                r, now = run(make(), kept)
                self.assertEqual(now, kept)                                       # what the lab kept is still there
                self.assertNotEqual(r["result"], "exported")
                self.assertNotIn("write memory", r["reason"])
                r, now = run(make(), None)                                        # no config kept before: the NVRAM is all there is
                self.assertEqual((r["result"], now), ("exported", nvram))
                self.assertIn("write memory", r["reason"])
        r, now = run(cut(), kept, up=False)                                       # stopped: the NVRAM is the only way to read it
        self.assertEqual((r["result"], now), ("exported", nvram))

    def test_a_slow_console_that_answered_two_enters_does_not_end_a_capture_at_the_spare_prompt(self):
        """Fault 35: no answer to the first Enter for 16 s, so Enter was pressed again; the lines then answered one at a time.
        The spare prompt was taken as the end of each command and every capture was one answer early: the config kept was
        `set cli screen-length 0` and its answer, called exported."""
        def slow(cls, running):
            class S(cls):
                q = None

                def send(s, data):
                    s.q = s.q if s.q is not None else []
                    s.q.append((max([s.clock.t + 0.5, 16] + [x[0] + 0.5 for x in s.q[-1:]]), data))

                def recv(s, timeout):
                    s.q = s.q or []
                    if not s.out and s.q and s.q[0][0] <= s.clock.t + timeout:
                        at, data = s.q.pop(0)
                        s.clock.t = max(at, s.clock.t)
                        Device.send(s, data)
                    return super().recv(timeout)
            dev = S(Clock(), running=running)
            dev.out.clear()
            return dev
        for fam, cls in (("vsrx", Junos), ("vyos", Vyos), ("vtedge", Plain)):
            with self.subTest(fam):
                run = "".join(f"set system x{i}\n" for i in range(60))
                dev = slow(cls, run)
                lab = FakeLab(lab_tree({4: ("X", fam, "qemu")}))
                cfgrunner.set_config(lab.tree, {"op": "set_config", "node": 4, "config": run})
                doors = Doors(clock=dev.clock, lab=lab, devices={4: dev}, up={4})
                doors.timeout = lambda lab: 300
                doors.machine_config = lambda *a: (_ for _ in ()).throw(cfgrunner.Unreachable("none"))
                r = cfgrunner.Runner(doors, sleep=lambda s: None, clock=dev.clock).export("/t.yaml", [4])["results"][0]
                self.assertEqual(cfgrunner.saved(lab.tree, 4).strip(), run.strip(), r)
                self.assertNotIn("much shorter", r["reason"])

    def test_an_echo_cut_by_a_log_row_or_a_console_that_does_not_echo_still_exports(self):
        """Reader of fault 35: the prompt counted only behind the echo of the line as one piece, so an IOS log row printed
        inside the echo (no `logging synchronous`) or a console that does not echo waited the whole step and failed."""
        run = "!\nversion 15\nhostname R1\n" + "".join(f"interface Lo{i}\n" for i in range(5)) + "end\n"

        class LogInEcho:
            logged = False

            def say(self, text):
                if text == "show running-config" and not self.logged:     # one log row, once (always: see the test below)
                    self.logged = True
                    text = "show run\r\n*Mar  1 00:01:02.123: %LINK-3-UPDOWN: Interface Gi0/1, changed state to up\r\nning-config"
                super().say(text)

        class NoEcho:
            echo = False
        for kind in (LogInEcho, NoEcho):
            with self.subTest(kind.__name__):
                dev = device_for(EXPORT["viosl2"], Clock())[0]
                dev.__class__ = type("X", (kind, type(dev)), {})
                dev.running = run
                lab = FakeLab(lab_tree({4: ("X", "viosl2", "qemu")}))
                doors = Doors(clock=dev.clock, lab=lab, devices={4: dev}, up={4}, creds={"user": "admin"})
                r = cfgrunner.Runner(doors, sleep=lambda s: None, clock=dev.clock).export("/t.yaml", [4])["results"][0]
                self.assertEqual(r["result"], "exported", r)
                self.assertEqual((cfgrunner.saved(lab.tree, 4) or "").strip(), run.strip())

    def test_an_echo_however_it_is_drawn_or_cut_never_reaches_the_saved_config(self):
        """Fault 35, four readers: a message printed inside the echo left `show r` and `unning-config` as the saved config's first
        rows (glued or on its own row, known or not, at any character); NX-OS's `!Command: show running-config` was taken for
        the echo; a console that redraws, wraps or scrolls its line was refused. The Enter now goes after the echo: whatever
        stands in front of it is never read."""
        def run(name, style, host=None, echo=True, again="", slow=False, enter_echo=True, beside="", late=0):
            dev, kept = device_for(EXPORT[name], Clock())
            ask = [s["send"] for s in EXPORT[name]["steps"] if "send" in s and s["send"] not in ("8", "exit")][-1]
            if host:
                dev.prompts = {k: v.replace("R1", host).replace("root@vmx", "root@" + host) for k, v in dev.prompts.items()}
                dev.out = bytearray()
                dev.say(dev.prompt())
            seen = {"n": 0}

            class Drawn(type(dev)):
                def echoes(self, new):
                    if new == ask and self.echo:
                        seen["n"] += 1
                        seen["at"] = self.clock.t
                        new = style(new, self.prompt().split("\n")[-1])
                    super().echoes(new)

                def send(self, data):
                    # a message between the whole echo and its Enter (with no echo it cannot be told from the config: kept)
                    if data == b"\r" and self.line == ask and self.echo:
                        self.say("[  OK  ] Started x.")
                    if data == b"\r" and self.line == ask and late:              # its echo, or the rest of it, only now
                        self.say(ask[-late:])
                    super().send(data)
                    if data.decode() == ask:
                        self.say(beside)

                def command(self, line):
                    if line == ask and again:                     # what it draws at the Enter itself
                        self.say(again.replace("PROMPT", self.prompt().split("\n")[-1]).replace("LINE", line))
                    super().command(line)
            dev.__class__ = Drawn
            dev.echo, dev.enter_echo = echo, enter_echo
            lab = FakeLab(lab_tree({4: ("X", name, "qemu")}))
            doors = Doors(clock=dev.clock, lab=lab, devices={4: dev}, up={4}, creds={"user": "admin"})
            doors.machine_config = lambda *a: (_ for _ in ()).throw(cfgrunner.Unreachable("none"))
            r = cfgrunner.Runner(doors, sleep=lambda s: None, clock=dev.clock).export("/t.yaml", [4])["results"][0]
            reads = 1 if cfgrunner.ends_itself(EXPORT[name]) else 2           # (one without an end mark is always read twice)
            self.assertEqual((r["result"], (cfgrunner.saved(lab.tree, 4) or "").strip()), ("exported", kept.strip()), r)
            self.assertEqual(seen["n"], reads if echo else 0)                  # never asked a second time for its echo
            self.assertLess(dev.clock.t, 8 if echo and not slow else 30, "waited for an echo that had come")
        names = [n for n, m in sorted(EXPORT.items()) if any("capture" in s for s in m.get("steps") or [])]
        self.assertGreater(len(names), 40)
        glued = lambda k, msg: lambda t, p: t[:k] + msg + "\r\n" + t[k:]
        msgs = ("[  123.456789] eth0: link becomes ready", "[  OK  ] Started Session 4 of user vyos.",
                "\r\n*Mar  1 00:01:02.123: %LINK-3-UPDOWN: Interface Gi0/1, changed state to up")
        styles = {"redrawn at each key": lambda t, p: "".join("\r" + p + t[:i] for i in range(1, len(t) + 1)),
                  "drawn again behind a message": lambda t, p: t[:5] + "\r\n[  OK  ] Started x.\r\n" + p + t,
                  "a bell": lambda t, p: "\x07" + t, "a late prompt": lambda t, p: "\r\n" + p + t}
        for name in names:
            for msg in msgs:
                with self.subTest(name, printed=msg):
                    run(name, glued(0, msg))
            for what, style in styles.items():
                with self.subTest(name, drawn=what):
                    run(name, style)
            with self.subTest(name, echo=False):
                run(name, None, echo=False)
            for late in (6, 99):
                with self.subTest(name, echo=False, late=late):
                    run(name, None, echo=False, late=late)
            for beside in ("", "[  OK  ] Started x.\r\n"):        # reader of 56bb521: its first row went with the line typed
                with self.subTest(name, echo=False, enter_echo=False, beside=beside):
                    run(name, None, echo=False, enter_echo=False, beside=beside)
            for again in ("PROMPTLINE\r\n", "[  OK  ] Started x.\r\nPROMPTLINE\r\n"):     # (RouterOS; IOS behind a message)
                with self.subTest(name, at_its_enter=again):
                    run(name, lambda t, p: t, again=again)
        for name in ("vyos", "nxosv9k", "viosl2"):
            for k in range(len("show running-config") + 1):           # at every character, its blanks and its end included
                for msg in msgs:
                    with self.subTest(name, k=k, printed=msg):
                        run(name, glued(k, msg), slow=k > len("show running-config") - 3)     # (cut in its last 3: waited for)
        for name, style in (("viosl2", lambda t, p: t[:80 - len(p)] + "\r\n" + t[80 - len(p):]),
                            ("vmx", lambda t, p: t[:80 - len(p)] + " \r" + t[80 - len(p):]),
                            ("c3725", lambda t, p: t[:79 - len(p)] + "\r" + p + "$" + t[74 - len(p):])):
            with self.subTest(name, drawn="wrapped or scrolled at the screen's edge"):
                run(name, style, host="h" * 62)

    def test_a_line_whose_answer_is_kept_gets_its_enter_on_a_console_that_never_stops_printing(self):
        clock, sent = Clock(), []

        def recv(timeout):                                         # a message every second, for ever
            clock.t += 1
            return b"[  OK  ] Started x.\r\n" if b"\r" not in sent else b"hostname R1\r\nend\r\nR1#"
        con = cfgrunner.Console(types.SimpleNamespace(recv=recv, send=sent.append, close=lambda: None), clock=clock)
        con.ask("show running-config")
        self.assertEqual(sent, [b"show running-config", b"\r"])
        self.assertLess(clock.t, 60)
        con = cfgrunner.Console(Ios(Clock(), running="hostname R1\nend\n"), clock=Clock())     # sent and kept in one step
        con.link.mode, con.ask = "priv", mock.Mock(side_effect=con.ask)
        cfgrunner.run_steps(con, [{"send": "show running-config", "expect": "(?m)^R1#$", "capture": "config"}], step_s=2)
        con.ask.assert_called_once()

    def test_leave_never_types_its_word_at_a_login_field(self):
        typed = []
        con = types.SimpleNamespace(buf="Login incorrect\nvEOS1 login: ", gone="", type=typed.append,
                                    find=lambda *a, **k: (_ for _ in ()).throw(cfgrunner.Silent("x")))
        cfgrunner.leave(con, 3, {"format": "eos_cli"})
        self.assertEqual(typed, [])                                            # never a login as user "exit"

    def test_a_failure_sentence_shows_the_prompt_never_the_line_typed_after_it(self):
        self.assertEqual(cfgrunner.shown_part("R1(config)#username admin secret 0 Plain-Pw"), "R1(config)# ...")
        self.assertEqual(cfgrunner.shown_part("R1#"), "R1#")
        self.assertEqual(cfgrunner.shown_part("snmp-server community S3cret RW"), "a line that is not a prompt")
        con = cfgrunner.Console.__new__(cfgrunner.Console)
        con.seen = "R1(config)#\nR1(config)#username admin secret 0 Plain-Pw\n"
        self.assertEqual(con.tail(), "R1(config)# ...")

    def test_a_session_found_signed_in_gets_its_settings_back(self):
        import devdefs
        restore = devdefs._read("paloalto")["export"]["restore"]
        self.assertIn("set cli op-command-xml-output off", [s.get("send") for s in restore])

    def test_an_unexpected_fault_is_said_without_its_class_or_path(self):
        self.assertNotIn("Error", cfgrunner.UNEXPECTED)
        self.assertNotIn("/", cfgrunner.UNEXPECTED)

    def test_a_log_line_in_the_second_read_of_a_family_without_an_end_is_not_config(self):
        """Fault 28: VyOS, Junos and RouterOS: the read with a kernel line in it was the longer, so it was kept, and nothing was said."""
        whole = "".join(f"set interfaces dummy dum{i} address '10.0.{i}.1/32'\n" for i in range(5))
        log = "Dec 15 10:00:00 vyos kernel: eth0: link down\n"

        def run(second, fmt_dev="vyos"):
            class Reads(Vyos):
                reads = 0

                def command(self, line):
                    if line == "show configuration commands":
                        self.reads += 1
                        self.running = whole if self.reads == 1 else second
                    super().command(line)
            dev = Reads(Clock())
            lab = FakeLab(lab_tree({4: ("X", fmt_dev, "qemu")}))
            doors = Doors(clock=dev.clock, lab=lab, devices={4: dev}, up={4}, creds={"user": "admin"})
            r = cfgrunner.Runner(doors, sleep=lambda s: None, clock=dev.clock).export("/t.yaml", [4])["results"][0]
            return r, cfgrunner.saved(lab.tree, 4), dev.reads
        r, now, reads = run(whole + log)
        self.assertEqual(reads, 2)
        self.assertEqual(now, whole)                                           # the log line is not the lab's config
        for fmt in ("junos_set", "vyos_set", "routeros_script", "sros_classic", "junos_hierarchical"):
            with self.subTest(fmt):
                self.assertEqual(cfgrunner.tidy((whole + log, "", "", False), {"format": fmt}), whole)
        # two reads that really differ: the longer is kept, as before, and the sentence says they differed
        r, now, _ = run(whole + "set interfaces dummy dum9 addr\n")
        self.assertEqual(r["result"], "exported")
        self.assertIn("differ", r["reason"])

    def test_a_log_line_in_the_middle_of_a_dynamips_printout_is_not_config(self):
        """Fault 53: c1710, c3725 and c7200 name no format, so the log-row filter was skipped and the row was saved as config.
        (Fixed with fault 28's filter for every format but the `_cli` ones; this test is the one for these three.)"""
        text = ("!\nversion 12.4\nhostname R1\n*Mar  1 00:01:02.123: %LINK-3-UPDOWN: Interface FastEthernet0/0, changed state to up\n"
                "interface Loopback0\n ip address 1.1.1.1 255.255.255.255\n!\nend\n")
        for name in ("c1710", "c3725", "c7200"):
            with self.subTest(name):
                got = cfgrunner.tidy((text, "", "", False), EXPORT[name])
                self.assertNotIn("%LINK", got)
                self.assertIn("interface Loopback0", got)
                self.assertTrue(got.rstrip().endswith("end"))

    def test_banner_rows_that_look_like_a_date_or_a_message_stay_in_a_dynamips_config(self):
        """Reader of faults 28 and 53: the wide log-row filter (any row starting `Mon DD HH:MM:SS`, any `%X-n-Y:` row) ran for
        the three Dynamips routers too (they name no format): banner rows were dropped and the config saved as exported."""
        text = ("!\nversion 12.4\nhostname R1\nbanner motd ^C\nDec 24 18:00:00 - lab closed until Jan  2 08:00:00\n"
                "%WARN-1-ACCESS: authorised users only\n^C\n"
                "*Mar  1 00:01:02.123: %LINK-3-UPDOWN: Interface FastEthernet0/0, changed state to up\n"
                "interface Loopback0\n ip address 1.1.1.1 255.255.255.255\n!\nend\n")
        for name in ("c1710", "c3725", "c7200", "viosl2"):
            with self.subTest(name):
                got = cfgrunner.tidy((text, "", "", False), EXPORT[name])
                self.assertIn("Dec 24 18:00:00 - lab closed until Jan  2 08:00:00\n", got)
                self.assertIn("%WARN-1-ACCESS: authorised users only\n", got)
                self.assertNotIn("%LINK", got)                    # a real log row still goes (fault 53)

    def test_log_rows_of_every_timestamp_go_and_banner_rows_stay_in_every_ios_family(self):
        """Second reader of faults 28 and 53: the narrow filter (a date and a `%X-n-Y:`) kept the log rows of the other
        timestamp settings (uptime, days, none, a sequence number) in the saved config. One rule now: the wide filter
        outside banner blocks (text between the banner command's delimiters), nothing filtered inside one."""
        head = ("Building configuration...\n!Command: show running-config\n! Command: show running-config\n!!\n"
                "version 15.2\nhostname R1\n")
        logs = ["*Mar  1 00:01:02.123: %LINK-3-UPDOWN: Interface Fa0/1, changed state to up",
                "Mar  1 00:01:02.123 UTC: %LINK-3-UPDOWN: Interface Fa0/2, changed state to up",
                "*Mar  1 2026 00:01:02.123: %LINK-3-UPDOWN: Interface Fa0/3, changed state to up",
                "00:01:02: %LINK-3-UPDOWN: Interface Fa0/4, changed state to up",
                "1d02h: %SYS-5-CONFIG_I: Configured from console by console",
                "%LINK-3-UPDOWN: Interface Fa0/6, changed state to up",
                "000123: *Mar  1 00:01:02.123: %LINK-3-UPDOWN: Interface Fa0/7, changed state to up"]
        kept = ["Dec 24 18:00:00 - lab closed until Jan  2 08:00:00", "%WARN-1-ACCESS: authorised users only",
                "00:01:02: %LAB-5-NOTE: ask the lab desk", "2026 Dec 24 18:00:00 lab %LAB-1-CLOSED: closed",
                "1d02h: %SYS-5-CONFIG_I: sign in with your own name",
                "*Mar  1 00:01:02.123: %LINK-3-UPDOWN: a row of the banner^C",
                "Mar  1 00:01:02.123 UTC: %LINK-3-UPDOWN: an EOS banner row",
                "Dec 24 18:00:00 - a sign-in text", "Dec 24 18:00:00 - a line in use"]
        text = (head + logs[0] + "\nbanner motd ^C\n" + "\n".join(kept[:4]) + "\n^C\n" + logs[1] + "\n"
                "banner exec ^Cone row^C\n" + logs[2] + "\nbanner login #\n" + kept[4] + "\n#\n" + logs[3] + "\n"
                "banner incoming ^C\n" + kept[5] + "\n" + logs[4] + "\nbanner motd\n" + kept[6] + "\nEOF\n" + logs[5] + "\n"
                "aaa authentication fail-message ^C\n" + kept[7] + "\n^C\nline con 0\n vacant-message ^C\n" + kept[8] + "\n^C\n"
                "interface Loopback0\n ip address 1.1.1.1 255.255.255.255\n" + logs[6] + "\n!\nend\n")
        own = cfgrunner.tidy(("hostname R1\nTime: 10:00\nend\n", "", "", False), {"format": "ios_cli", "drop_lines": "^Time:"})
        self.assertEqual(own, "hostname R1\nend\n")                      # a definition's own rows to leave out still go
        unended = head + "banner motd ^C\nlab closed\n" + "\n".join(logs) + "\ninterface Loopback0\n!\nend\n"
        # every other command that holds text, whatever its sign (third reader): its rows stay, a message behind it goes
        for opens, ends in ((" banner ^C", "^C"), ("ip admission auth-proxy-banner http ^C", "^C"), ("menu M prompt ^C", "^C"),
                            ("menu M title #", "#"), ("menu M prompt #", "#"), ("a later command \x03", "\x03"), ("ip auth-proxy auth-proxy-banner http %", "%"), ("macro name M", "@"),
                            ("banner motd x", "x"), ("a later command ^C", "^C"), ("banner motd \x03", "\x03")):
            with self.subTest(opens):
                held = head + opens + "\n" + kept[0] + "\n" + ends + "\n" + logs[0] + "\nend\n"
                got = cfgrunner.tidy((held, "", "", False), EXPORT["viosl2"])
                self.assertIn("\n".join(("", opens, kept[0], ends, "end", "")), got)
        for closed in ("banner motd #hello#", "banner motd ^Chello^C", "a later command ^Chello^C", "description one ^C"):
            with self.subTest(closed=closed):                        # nothing is held: the message goes
                got = cfgrunner.tidy((head + closed + "\n" + logs[0] + "\nend\n", "", "", False), EXPORT["viosl2"])
                self.assertIn("\n" + closed + "\nend\n", got)
        for name in ("c1710", "c3725", "c7200", "vios", "viosl2", "csr1000v", "cat9kv", "xrv", "nxosv9k", "veos", "arubacx"):
            with self.subTest(name):
                got = cfgrunner.tidy((text, "", "", False), EXPORT[name])
                for row in logs:
                    self.assertNotIn(row + "\n", got)
                for row in kept:
                    self.assertIn(row + "\n", got)
                self.assertIn("interface Loopback0\n", got)
                got = cfgrunner.tidy((unended, "", "", False), EXPORT[name])   # its end never came: the filter stays on
                self.assertIn("lab closed\n", got)
                for row in logs:
                    self.assertNotIn(row + "\n", got)

    def test_a_cut_printout_longer_than_the_config_kept_before_is_read_again(self):
        """Fault 52: the config had grown (20 lines kept, 100 now); a printout broken off at 50 was longer than the kept one, so it
        was stored as whole with no second read and nothing said."""
        lines = [f"set interfaces dummy dum{i} address '10.0.{i}.1/32'\n" for i in range(100)]
        whole, kept = "".join(lines), "".join(lines[:20])

        class Reads(Vyos):
            reads = 0

            def command(self, line):
                if line == "show configuration commands":
                    self.reads += 1
                    self.running = "".join(lines[:50]) if self.reads == 1 else whole
                super().command(line)
        dev = Reads(Clock())
        lab = FakeLab(lab_tree({4: ("X", "vyos", "qemu")}, {4: kept}))
        doors = Doors(clock=dev.clock, lab=lab, devices={4: dev}, up={4}, creds={"user": "admin"})
        r = cfgrunner.Runner(doors, sleep=lambda s: None, clock=dev.clock).export("/t.yaml", [4])["results"][0]
        self.assertEqual(dev.reads, 2)
        self.assertEqual(cfgrunner.saved(lab.tree, 4), whole)
        self.assertIn("differ", r["reason"])


class ReadsEndInTime(unittest.TestCase):
    """Audit 12-13, D2-09, cases (b) and (c) and the bound: a read held the page, the console and an export thread for the
    lab's whole script timeout, five minutes or a day."""

    def read(self, dev, n="vios", step_s=300.0, creds=None):
        try:
            return cfgrunner.read_running(console(dev, dev.clock), EXPORT[n], creds or {}, step_s)
        except cfgrunner.ConfigError as e:
            return e

    def test_a_console_left_in_a_configuration_mode_is_said_at_once(self):
        for mode in ("R1(config)#", "R1(config-if)# ", "RP/0/0/CPU0:ios(config-bgp-nbr)#", "(Aruba7005) [mynode] (config) #"):
            class At(Ios):
                prompts = {**Ios.prompts, "user": mode, "priv": mode}
            dev = At(Clock())
            got = self.read(dev)
            self.assertIsInstance(got, cfgrunner.Busy, mode)
            self.assertIn("configuration mode", str(got))
            self.assertLessEqual(len(dev.typed), 1, mode)                     # at most the Enter that asks for the prompt
            self.assertLess(dev.clock.t, 3, mode)
        dev, kept = device_for(EXPORT["vios"], Clock())                       # the plain prompt is read as before
        self.assertEqual(self.read(dev), kept)

    def test_another_mode_is_left_after_three_looks(self):
        dev = Vyos(Clock(), running="set system host-name r1\n")
        dev.mode = "config"
        dev.out.clear()
        dev.say(dev.prompt())
        got = self.read(dev, "vyos")
        self.assertIsInstance(got, cfgrunner.Busy)
        self.assertIn("vyos@vyos#", str(got))
        self.assertLessEqual(dev.clock.t, 50)
        self.assertEqual(set(dev.typed), {""})

    def test_a_log_message_behind_the_prompt_never_holds_a_finished_printout(self):
        m = EXPORT["vios"]

        class Later(Ios):
            """What it prints some seconds after the command that shows its config: [(seconds, text)]."""
            later, script, held = (), (), False

            def command(self, line):
                super().command(line)
                if line in self.show:
                    self.later = [(self.clock.t + s, text) for s, text in self.script]
                    self.hold = self.held

            def prompt(self):
                return "" if getattr(self, "hold", False) else super().prompt()

            def recv(self, timeout):
                if not self.out and self.later and self.later[0][0] <= self.clock.t + timeout:      # it comes while one waits
                    at, text = self.later.pop(0)
                    self.clock.t = max(self.clock.t, at)
                    self.say(text)
                return super().recv(timeout)
        log = "\n*Mar  1 00:01:02.123: %SYS-5-CONFIG_I: Configured from console by console\n"
        for times in ([0.1], [0.1 + n for n in range(400)]):                  # one message; one every second, for good
            with self.subTest(messages=len(times)):
                clock = Clock()
                dev, kept = device_for(m, clock)
                dev = type("D", (Later,), {"script": [(s, log) for s in times]})(clock, running=dev.running)
                self.assertEqual(self.read(dev), kept)
                self.assertLess(clock.t, 12)
        # a config line that looks like a prompt, a log message, and the rest of the config a second later: never cut there
        clock = Clock()
        dev, kept = device_for(m, clock)
        head, tail = dev.running.split("\n", 1)
        dev = type("D", (Later,), {"script": [(0.1, log), (1.1, "banner-end\n" + tail + "R1#")], "held": True})(clock, running=head + "\nNOTICE#")
        got = str(self.read(dev))
        self.assertIn("banner-end", got)
        self.assertIn("NOTICE#", got)

    def test_no_wait_of_a_read_is_longer_than_its_bound(self):
        class Stuck(Ios):
            def command(self, line):
                if line in self.show:
                    self.say("version 15\n --More-- ")
                    self.hold = True
                else:
                    super().command(line)

            def prompt(self):
                return "" if getattr(self, "hold", False) else super().prompt()
        dev = Stuck(Clock())
        self.assertIsInstance(self.read(dev, step_s=86400.0), cfgrunner.Silent)
        self.assertLess(dev.clock.t, 630)
        silent = Ios(Clock())
        silent.prompts = {k: "" for k in Ios.prompts}
        silent.out.clear()
        self.assertIsInstance(self.read(silent, step_s=86400.0), cfgrunner.Silent)
        self.assertLess(silent.clock.t, 80)

    def test_an_empty_enable_secret_is_typed_as_one(self):
        """D2-04: a factory-fresh ASA 8 asks for it and takes Enter; not set at all is still said."""
        for creds, works in (({"enable": ""}, True), ({"enable": None}, False)):
            clock = Clock()
            dev, kept = device_for(EXPORT["asa"], clock, enable="")
            got = self.read(dev, "asa", creds=creds)
            self.assertEqual(got == kept, works, got)


class FreshMikrotik(Mikrotik):
    """RouterOS 7 at its first sign-in: after the login it asks for a new password twice, fields that end in `>`."""
    def __init__(self, *a, **k):
        self.newpw = []
        super().__init__(*a, **k)

    def answer(self, line):
        if self.mode == "newpw":
            self.newpw.append(line)
            if len(self.newpw) >= 2:
                self.mode = "exec"
            return
        was = self.mode
        super().answer(line)
        if was == "login" and self.mode == "exec":
            self.mode = "newpw"

    def prompt(self):
        if self.mode == "newpw":
            return "repeat new password> " if self.newpw else "new password> "
        return super().prompt()


class NewMikrotik(FreshMikrotik):
    """A CHR 7.25.3 never signed in to (12-21): its first sign-in offers the licence text, then a new password that Ctrl-C skips. The
    password is asked again at each sign-in until one is set, the licence only once."""
    def __init__(self, *a, **k):
        self.licence = None
        super().__init__(*a, **k)

    def answer(self, line):
        super().answer(line)
        if self.mode == "newpw" and not self.newpw:
            self.licence = self.licence or "ask"
            if self.licence == "done":
                self.say("Change your password (Ctrl-C to skip)\n")

    def send(self, data):
        if self.mode == "newpw" and self.licence == "ask":               # one key, no Enter needed
            if data[:1] in (b"n", b"N"):
                self.licence = "done"
                self.say("\n\nPress F1 for help\n\nChange your password (Ctrl-C to skip)\n" + self.prompt())
            data = data[1:]
        super().send(data) if data else None

    def key(self, ch):
        if ch == "\x03" and self.mode == "newpw":
            self.mode = "exec"

    def prompt(self):
        if self.mode == "newpw" and self.licence == "ask":
            return "Do you want to see the software license? [Y/n]:"
        return super().prompt()


class Hq(Ios):
    """A router whose console sits in user mode (`HQ>`), as the site's IPsec lab left it (A28)."""
    name, prompts = "HQ", {"user": "HQ>", "priv": "HQ#", "config": "HQ(config)#"}

    def command(self, line):
        if line == "show crypto ikev2 sa" and self.mode == "priv":
            self.say("Tunnel-id Local          Remote         fvrf/ivrf   Status\n1         10.0.0.1/500   10.0.0.2/500   none/none   READY\n")
            return
        super().command(line)


class OneConsole:
    """The service's doors a check uses: one console, the device's saved settings."""
    def __init__(self, dev, clock, creds):
        self.dev, self.clock, self.creds = dev, clock, creds

    def console(self, lab_id, nid, tenant):
        import contextlib
        return contextlib.nullcontext(console(self.dev, self.clock))

    def settings(self, lab_id, nid):
        return self.creds


class ChecksAtThePrivilegedPrompt(unittest.TestCase):
    """A28 (12-21): a check ran in the mode the console was in; on a Cisco device in user mode every `show crypto ...` answered
    "% Invalid input" and the check failed for a reason that is not the lab's."""

    def test_enable_first_with_the_saved_secret_and_back_to_user_mode_after(self):
        clock = Clock()
        dev = Hq(clock, enable="s3cret")
        out = cfgrunner.command_at_prompt(OneConsole(dev, clock, {"user": None, "password": None, "enable": "s3cret"}), LAB_ID, 1, 0,
                                          cfgrunner.prompt_method("vios"), "show crypto ikev2 sa", 10)
        self.assertIn("READY", out)
        self.assertNotIn("Invalid input", out)
        self.assertNotIn("s3cret", out)
        self.assertEqual(dev.mode, "user")                              # left as it was found

    def test_a_secret_nobody_gave_is_said_in_words(self):
        clock = Clock()
        dev = Hq(clock, enable="s3cret")
        with self.assertRaises(cfgrunner.NeedsLogin) as e:
            cfgrunner.command_at_prompt(OneConsole(dev, clock, {"user": None, "password": None, "enable": None}), LAB_ID, 1, 0,
                                        cfgrunner.prompt_method("vios"), "show crypto ikev2 sa", 10)
        self.assertIn("enable secret", str(e.exception))
        self.assertNotIn("show crypto ikev2 sa", dev.typed)

    def test_which_families_go_to_their_privileged_prompt(self):
        for t in ("vios", "iol", "c7200", "veos", "asav"):
            self.assertIsNotNone(cfgrunner.prompt_method(t), t)
        for t in ("linux", "vpcs", "nosuch"):
            self.assertIsNone(cfgrunner.prompt_method(t), t)


class NothingTypedIntoAQuestion(unittest.TestCase):
    """Audit 12-13, D2-01 and D2-07: the runner typed its sign-out word into a password dialog whose fields end in `>`
    (a READ set RouterOS's new password to `/quit`), and typed Enter at once into a console a person had left at a
    question (`Proceed with reload? [confirm]`: the read reloaded the router)."""

    def test_a_first_sign_in_that_asks_a_new_password_is_refused_and_given_no_word(self):
        clock = Clock()
        dev = FreshMikrotik(clock, user="admin", password="", running="# x\n")
        with self.assertRaises(cfgrunner.NeedsLogin) as e:
            cfgrunner.read_running(console(dev, clock), EXPORT["mikrotik"], {"user": "admin", "password": ""}, step_s=30)
        self.assertIn("new password", str(e.exception))
        self.assertEqual(dev.newpw, [])                                  # not `/quit`, not an Enter: nothing

    def test_a_new_routeros_is_read_and_configured_past_its_first_questions(self):
        """A29 (12-21): a fresh CHR 7 never got its startup config: the delivery stopped at the licence question. No password is set."""
        clock = Clock()
        dev = NewMikrotik(clock, user="admin", password="", running="# x\n/ip address\n")
        got = cfgrunner.read_running(console(dev, clock), EXPORT["mikrotik"], {"user": "admin", "password": ""}, step_s=30)
        self.assertIn("/ip address", got)
        self.assertEqual((dev.newpw, dev.mode), ([], "login"))
        r, dev = self.given(NewMikrotik, "/system identity set name=CHR-ONE\n")
        self.assertEqual((r["result"], dev.newpw), ("applied", []), r)
        self.assertEqual(dev.commands, [("/system/identity", "set name=CHR-ONE")])

    def test_a_licence_question_that_is_not_ours_or_never_ends_is_given_no_word(self):
        for signed_in, typed in ((False, []), (True, ["", "admin+ct512w", ""])):
            clock = Clock()
            dev = NewMikrotik(clock, user="admin", password="")
            if not signed_in:                                            # a person signed in and is at the question
                dev.mode, dev.licence, dev.out = "newpw", "ask", bytearray()
                dev.say(dev.prompt())
            sent, send = [], dev.send
            dev.send = lambda data: dev.say(dev.prompt()) if dev.licence == "ask" and sent.append(data) is None else send(data)
            con = console(dev, clock)
            con.screen = dev.prompt()                                    # the recorder's replay, as on the server
            with self.assertRaises(cfgrunner.Busy):
                cfgrunner.read_running(con, EXPORT["mikrotik"], {"user": "admin", "password": ""}, step_s=30)
            self.assertEqual((dev.typed, sent), (typed, [b"n"] * 4 if signed_in else []))

    def given(self, make, text):
        """What a first boot's delivery does to a new RouterOS -> (its result, the device)."""
        clock = Clock()
        dev = make(clock, user="admin", password="")
        m = APPLY["mikrotik"]
        r = cfgrunner.Runner(Doors(dev, clock, creds={"user": "admin", "password": ""}), sleep=lambda s: setattr(clock, "t", clock.t + s),
                             clock=clock)._type_in(LAB_ID, 1, m, m["steps"], text, 0, 60)
        return r, dev

    def test_leave_never_types_its_word_at_a_password_field(self):
        clock = Clock()
        dev = FreshMikrotik(clock, user="admin", password="")
        dev.mode, dev.out = "newpw", bytearray()
        dev.say(dev.prompt())
        con = console(dev, clock)
        con.find([cfgrunner.NEW_FIELD], 2, terminal=True)
        cfgrunner.leave(con, 3, EXPORT["mikrotik"])
        self.assertEqual((dev.newpw, dev.typed), ([], []))

    def test_a_read_never_types_into_a_question_or_a_half_typed_line(self):
        for screen in ("R1#reload\nProceed with reload? [confirm]", "R1#write erase\nErasing the nvram filesystem will remove all "
                       "configuration files! Continue? [confirm]", "R1#copy run start\nDestination filename [startup-config]?",
                       "R1#reload", "user@host:~$ rm -rf x", "Delete the file? [yes,no] (yes) ", "Save and exit (y/n)?  [n] ",
                       "Continue? [yes]: ", "Do you want to continue (y or n)", "Are you sure (yes or no)? "):
            clock = Clock()
            dev, _ = device_for(EXPORT["vios"], clock)
            dev.out = bytearray()                                        # it printed nothing since: only the recorder's replay shows it
            con = console(dev, clock)
            con.screen = screen
            with self.assertRaises(cfgrunner.Busy, msg=screen):
                cfgrunner.read_running(con, EXPORT["vios"], {}, step_s=30)
            self.assertEqual(dev.typed, [], screen)
        clock = Clock()
        dev, kept = device_for(EXPORT["vios"], clock)
        dev.out = bytearray()
        con = console(dev, clock)
        con.screen = "R1#show clock\n*10:00:00.000 UTC Sun Dec 13 2026\nR1#"           # a plain prompt: read as before
        self.assertEqual(cfgrunner.read_running(con, EXPORT["vios"], {}, step_s=30), kept)

    def test_a_yes_no_question_that_names_a_password_is_never_given_the_password(self):
        """Audit 12-13, D2-10: NX-OS asks "enforce secure password standard (yes/no) [y]:" on a fresh boot; it read as a
        password field and the saved password was typed as its answer."""
        q = "Do you want to enforce secure password standard (yes/no) [y]:"
        self.assertIsNone(cfgrunner.PASSWORD.search(q))
        self.assertTrue(cfgrunner.PASSWORD.search("Password:"))
        clock = Clock()
        dev, _ = device_for(EXPORT["vios"], clock)
        dev.out = bytearray()
        con = console(dev, clock)
        con.screen = "---- System Admin Account Setup ----\n" + q
        with self.assertRaises(cfgrunner.Busy):
            cfgrunner.read_running(con, EXPORT["vios"], {"password": "s3cret"}, step_s=30)
        self.assertEqual(dev.typed, [])

    def test_a_script_timeout_of_zero_never_makes_every_wait_zero(self):
        """D2-09: a lab whose script timeout is 0 (its details accept it) gave every config wait 0 s: every read failed."""
        tree = lab_tree({1: ("R1", "vios", "qemu")})
        lab = types.SimpleNamespace(tree=tree)
        for value, want in (("0", cfgrunner.STEP_S), ("5", 30.0), ("600", 600.0)):
            tree.getroot().set("scripttimeout", value)
            self.assertEqual(cfgrunner.Service().timeout(lab), want, value)

    def test_the_door_asks_the_recorder_for_the_screen_before_any_key(self):
        srv = socket.socket()
        srv.bind(("127.0.0.1", 0))
        srv.listen(1)
        self.addCleanup(srv.close)
        got = bytearray()

        def serve(conn):
            c, _ = conn
            c.settimeout(2)
            try:
                while bytes(cfgrunner_replay()) not in got:
                    got.extend(c.recv(4096))
                c.sendall(b"R1#reload\r\nProceed with reload? [confirm]")
                while True:
                    data = c.recv(4096)
                    if not data:
                        break
                    got.extend(data)
            except OSError:
                pass
            c.close()

        def accept():
            while True:
                try:
                    conn = srv.accept()
                except OSError:
                    return
                threading.Thread(target=serve, args=(conn,), daemon=True).start()
        threading.Thread(target=accept, daemon=True).start()
        with front_of(srv, None, here=True):                             # no record there: the replay is what is left
            with self.assertRaises(cfgrunner.Busy):
                with cfgrunner.Service().console(LAB_ID, 4, 7) as con:
                    cfgrunner.read_running(con, EXPORT["vios"], {}, step_s=5)
        time.sleep(0.1)
        self.assertEqual(bytes(got), cfgrunner_replay())                 # the replay asked, then not one key

    def test_no_key_is_typed_into_a_question_at_the_end_of_a_long_boot(self):
        """Readers 12-15, Q1-Q3: the recorder replays up to 256 KB of the boot. A replay late, slow or stalled half-way was
        taken for the screen, and the record was read from its first page, the boot's oldest text: the question at the end
        was not seen, and Enter confirmed the reload. From this server and from another machine."""
        asks = b"R1#reload\r\nProceed with reload? [confirm]"
        boot = b"a line of the device's boot, or of a show command typed on it\r\n" * 5000
        for here in (True, False):
            for name, late, rate, most in (("late", 1.2, None, None), ("never", None, None, None), ("slow", 0, 250000, None),
                                           ("stalled", 0, None, 100000)):
                with self.subTest(here=here, replay=name):
                    rec = record_of(self, boot + asks)
                    srv, got = recorder(self, rec, late, rate, most)
                    with front_of(srv, rec, here):
                        with self.assertRaises(cfgrunner.Busy):
                            with cfgrunner.Service().console(LAB_ID, 4, 7) as con:
                                cfgrunner.read_running(con, EXPORT["vios"], {}, step_s=1)
                    self.assertEqual(bytes(got).replace(cfgrunner_replay(), b""), b"")

    def test_a_screen_that_could_not_be_read_is_never_one_that_shows_nothing(self):
        """Neither the replay nor the record came: the console is not typed into. A lab that records nothing is no such case."""
        for records in (True, False):
            srv, got = recorder(self, record_of(self, b""), None, None, None)
            with front_of(srv, None, False), patch.object(sys.modules["conrecm"], "lab_records", lambda lab_id: records):
                if records:
                    with self.assertRaises(cfgrunner.Unreachable):
                        with cfgrunner.Service().console(LAB_ID, 4, 7):
                            pass
                else:
                    with cfgrunner.Service().console(LAB_ID, 4, 7) as con:
                        self.assertEqual(con.screen, "")
            self.assertEqual(bytes(got), cfgrunner_replay())

    def test_a_part_of_a_replay_is_never_the_screen_when_the_record_is_not_answered(self):
        """Readers 12-15, V4: one bad link carries both: the middle of the boot was taken for the screen, and Enter typed."""
        asks = b"R1#reload\r\nProceed with reload? [confirm]"
        boot = b"a line of the device's boot\r\n" * 8000
        for size in (None, len(boot + asks)):
            srv, got = recorder(self, record_of(self, boot + asks), 0, None, 100000)
            with front_of(srv, None, False, size=size), self.assertRaises(cfgrunner.Unreachable):
                cfgrunner.screen(srv.getsockname()[:2], LAB_ID, 4)
        srv, got = recorder(self, record_of(self, boot), 0, None, None)                    # all of it came: that is the screen
        with front_of(srv, None, False, size=len(boot)):
            self.assertIn("a line of the device's boot", cfgrunner.screen(srv.getsockname()[:2], LAB_ID, 4))
        rec = record_of(self, boot)                                                        # and a record switched off says so
        srv, got = recorder(self, rec, 0, None, 100000)
        with front_of(srv, rec, False, off=True):
            self.assertIn("a line of the device's boot", cfgrunner.screen(srv.getsockname()[:2], LAB_ID, 4))

    def test_a_replay_shorter_than_what_was_printed_is_asked_of_the_record(self):
        """V5: a pause behind an older prompt was taken for the end of it."""
        head, asks = b"booting\r\nR1#", b"reload\r\nProceed with reload? [confirm]"
        rec = record_of(self, head + asks)
        for size in (None, len(head + asks)):
            srv, got = recorder(self, rec, 0, None, len(head))
            with front_of(srv, rec, False, size=size):
                self.assertIn("[confirm]", cfgrunner.unanswered(cfgrunner.screen(srv.getsockname()[:2], LAB_ID, 4)), size)
        srv, got = recorder(self, record_of(self, head), 0, None, None)
        with front_of(srv, None, False, size=len(head)):                                   # whole: no record is asked
            self.assertEqual(cfgrunner.screen(srv.getsockname()[:2], LAB_ID, 4), "booting\nR1#")

    def test_a_replay_that_stops_at_the_length_an_old_report_gave_is_asked_of_the_record(self):
        """Fault 29: another machine's last report said how long the record was some seconds ago; a replay that paused (0.5 s)
        behind an old prompt at exactly that length was `whole`, and the `[confirm]` printed since was not seen."""
        head, asks = b"booting\r\nR1#", b"reload\r\nProceed with reload? [confirm]"
        rec = record_of(self, head + asks)
        srv, got = recorder(self, rec, 0, None, len(head))
        with front_of(srv, rec, False, size=len(head)):                                   # the report is older than the record
            self.assertIn("[confirm]", cfgrunner.unanswered(cfgrunner.screen(srv.getsockname()[:2], LAB_ID, 4)))
        srv, got = recorder(self, record_of(self, head), 0, None, None)                    # nothing printed since: the same screen
        with front_of(srv, record_of(self, head), False, size=len(head)):
            self.assertEqual(cfgrunner.screen(srv.getsockname()[:2], LAB_ID, 4), "booting\nR1#")

    def test_a_line_typed_and_taken_back_again_is_no_line(self):
        """V3: checks, experiments and the push were refused until someone pressed Enter. One moved about in is still one."""
        for raw, want in ((b"root@h:~# ls\x08\x08\x1b[K", ""), (b"root@h:~# reboot" + b"\x08" * 6 + b"\x1b[K", ""), (b"R1#sh\x08 \x08\x08 \x08", ""),
                          (b"R1#show\x1b[4D\x1b[4P", ""), (b"root@h:~# reboot\x08\x08\x08", "reboot"), (b"root@h:~# ls\x08\x08\x1b[2C", "ls"),
                          (b"root@h:~# ls\x08\x08\x1b[2C\x1b[K", "ls"), (b"R1#sh\x08 \x08", "s"), (b"\x1b[32mR1#\x1b[0msh", "sh"),
                          (b"R1#x\x1b[9999C\x1b[9999Cy", "y")):
            with self.subTest(raw):
                with front_of(None, record_of(self, b"boot\r\n" + raw), True):
                    text = cfgrunner.Service().record(LAB_ID, 4)
                self.assertNotIn("\x1b", text)
                last = cfgrunner.unanswered(text)
                self.assertEqual(last.strip()[-len(want):] if want else last, want)
                srv, got = recorder(self, record_of(self, b"boot\r\n" + raw), 0, None, None)
                with front_of(srv, None, False, size=len(raw) + 6):
                    self.assertEqual(cfgrunner.screen(srv.getsockname()[:2], LAB_ID, 4), text)

    def test_a_half_typed_line_longer_than_the_screen_is_still_a_half_typed_line(self):
        """Fault 36: bash goes on in a new row at 80 columns (a blank and a lone CR); only that row was judged, it showed no prompt,
        and the Enter that followed ran the half command. Bytes as a real bash printed them (TERM=vt100, 80 columns)."""
        raw = b"\x1b[?2004hvyos@vyos:~$ echo a" + b" ba" * 20 + b"  \r" + b"ba" * 3 + b" ba" * 17 + b" b"
        wire = cfgrunner.Console(types.SimpleNamespace(), clock=lambda: 0)
        wire.wire.draws = True
        text = cfgrunner._shown(wire._feed(raw))
        self.assertGreaterEqual(len(text.split("\n")[0]), 80)                    # the row above is as wide as the screen
        self.assertIn("vyos@vyos:~$ echo a", cfgrunner.unanswered(text))
        self.assertIn("vyos@vyos:~$ echo a", cfgrunner.unanswered("boot\n" + text))
        self.assertIn("vyos@vyos:~$ echo", cfgrunner.unanswered("vyos@vyos:~$ echo " + "x" * 62 + "  \n" + "y" * 80 + "  \n" + "z" * 30))   # two rows over
        out = "a long line of output that runs on and on to the width of the screen and a bit " + "more"          # 84 wide
        self.assertEqual(cfgrunner.unanswered(out + "\nR1#"), "")                # a long line, then a prompt alone: nothing typed
        self.assertEqual(cfgrunner.unanswered(out + "\nvyos@vyos:~$ "), "")
        self.assertIn("R1#show run", cfgrunner.unanswered(out + "\nR1#show run"))     # and a half-typed line behind it still is
        self.assertEqual(cfgrunner.unanswered("vyos@vyos:~$ ls\r\nfile\r\nvyos@vyos:~$ "), "")

    def test_a_long_command_entered_then_a_fresh_prompt_is_not_a_half_typed_line(self):
        """Reader of fault 36: a command entered whose echo row is 80 columns or more (a terminal wider than 80), that printed
        nothing, then a fresh prompt: the two rows were joined and read as a line not entered, and every Enter was refused."""
        for screen in ("R1#show running-config | include ip route 10.20.30.0 255.255.255.0 192.168.10.1 name branch\r\nR1#",
                       "root@host:~# cp /var/lib/libvirt/images/base-image-ubuntu-22.04.qcow2 /srv/backup/images/\r\nroot@host:~# ",
                       "vyos@vyos:~$ cat /config/scripts/a-file-with-a-rather-long-name-on-purpose.sh >> /tmp/x\r\nvyos@vyos:~$ "):
            with self.subTest(screen[:20]):
                self.assertGreaterEqual(len(screen.split("\r\n")[0]), 80)
                self.assertEqual(cfgrunner.unanswered(screen), "")
                self.assertIn("sh ver", cfgrunner.unanswered(screen + "sh ver"))   # one typed on the fresh prompt still is

    def test_a_fresh_prompt_is_told_from_the_rest_of_a_long_line_by_the_prompt_the_line_was_typed_at(self):
        """Second reader of fault 36: a prompt alone was judged by its looks, so `[root@host ~]# `, `/ # `, `(Cisco Controller) >`...
        after a long entered line were a line not entered (every Enter refused), and a wrapped rest `name#`, `[0-9]`, `50%`
        was a fresh prompt (an Enter ran the half line). The long row begins with its prompt: that one, or one changed in
        between (same first and last character), below it is fresh; anything else is the rest of the line."""
        long = "cp /var/lib/libvirt/images/base-image-ubuntu-22.04.qcow2 /srv/backup/images/of-the-whole-lab/"
        for at, now in (("R1#", "R1#"), ("[root@host ~]# ", "[root@host ~]# "), ("[admin@MikroTik] > ", "[admin@MikroTik] > "),
                        ("/ # ", "/ # "), ("~ $ ", "~ $ "), ("(Cisco Controller) >", "(Cisco Controller) >"),
                        ("PS C:\\Users\\admin> ", "PS C:\\Users\\admin> "), ("[root@f5:Active:Standalone] config # ",) * 2,
                        ("R1#", "R1(config)#"), ("root@host:~# ", "root@host:/srv# "), ("/ # ", "/srv # "),
                        ("[admin@MikroTik] > ", "[admin@MikroTik] /ip address> "), ("[root@host ~]# ", "[root@host srv]# "),
                        # SR OS marks unsaved changes; a shell the line itself opened (third reader)
                        ("A:vRR# ", "*A:vRR# "), ("*A:vRR# ", "A:vRR# "), ("A:vRR>config>router# ", "*A:vRR>config>router# "),
                        ("*A:vRR>config>router# ", "*A:vRR# "),
                        ("user@host:~$ ", "root@3fa2c1d09b7e:/# "), ("user@host:~$ ", "/ # "), ("user@host:~$ ", ">>> "),
                        ("user@host:~$ ", "[root@host srv]# "), ("<configuration> ", "root@vmx> ")):
            with self.subTest(at=at, now=now):
                self.assertEqual(cfgrunner.unanswered(at + long + "\r\n" + now), "")
                self.assertTrue(cfgrunner.unanswered(at + long + "\r\n" + now + "sh ver"))    # typed on it: still seen
        for at in ("R1#", "vyos@vyos:~$ ", "[root@host ~]# ", "/ # ", "(Cisco Controller) >"):
            for rest in ("a", "$", "name#", "x]", "v1.2>", "[0-9]", "50%"):
                with self.subTest(at=at, rest=rest):
                    first = at + "x" * (80 - len(at))
                    self.assertIn(at.strip(), cfgrunner.unanswered(first + "\r\n" + rest))

    def test_a_row_of_inserts_cannot_grow_without_end(self):
        """Fault 24: a device printing ESC[9999@ again and again on one row made every look take 25 s and 20 M characters."""
        for n in (1, 300):
            with self.subTest(n=n):
                row = cfgrunner._drawn("$ " + "\x1b[9999@" * n)
                self.assertLessEqual(len(row), 4000)
        self.assertEqual(cfgrunner._drawn("abcd\x1b[2D\x1b[2@XY"), "abXYcd")                  # a normal insert is as before
        self.assertEqual(cfgrunner._drawn("ab\x08\x1b[2@c"), "ac b")
        self.assertEqual(cfgrunner._drawn("x" * 4100 + "\x1b[1D\x1b[3@"), "x" * 4100)       # text is never cut, only the blanks stay out

    def test_the_end_of_a_record_is_read_whatever_its_length(self):
        """Q1, the record itself: one page, several, its middle dropped (4 MB kept), a telnet word cut at its end."""
        line = b"a line of the device's boot\r\n"
        for size in (0, 100, 70000, 300000, 5 << 20):
            for page in (1 << 18, 1 << 20):
                with self.subTest(size=size, page=page):
                    rec = record_of(self, line * (size // len(line)) + b"Continue? [yes/no]: ")
                    with front_of(None, rec, True, page):
                        text = cfgrunner.Service().record(LAB_ID, 4)
                    self.assertEqual(text[-20:], "Continue? [yes/no]: ")
        rec = record_of(self, b"")
        with front_of(None, rec, True):
            self.assertEqual(cfgrunner.Service().record(LAB_ID, 4), "")  # it printed nothing yet: that is known
        with front_of(None, None, True):
            self.assertIsNone(cfgrunner.Service().record(LAB_ID, 4))     # not recorded: not known

    def test_a_question_is_known_in_every_way_a_device_writes_it(self):
        """Readers 12-15, Q4: only choices in one pair of brackets were; "[Y]es, [N]o, [A]sk later:" got Enter."""
        for text in ("Save? [Y]es/[N]o:", "Save? [Y]es/[N]o/[S]ave all/[C]ancel:", "improve\nthe product? [Y]es, [N]o, [A]sk later: ",
                     "Are you sure you want to continue connecting (yes/no/[fingerprint])? ", "override x? (y/n [n]) ",
                     "Are you sure? y/n: ", "Please type 'yes' or 'no': "):
            self.assertTrue(cfgrunner.unanswered(text), text)

    def test_a_log_message_behind_a_question_never_hides_it(self):
        """Q5: an interface went down after the question, and Enter was typed into it. Nor is a message behind a prompt, or
        a line already entered, something a person has left there."""
        for log in ("*Dec 15 10:00:00.123: %LINK-3-UPDOWN: Interface GigabitEthernet0/1, changed state to up",
                    "00:00:10: %SYS-5-CONFIG_I: Configured from console by console",
                    "2026 Dec 15 10:00:00 sw1 %ETHPORT-5-IF_UP: Interface Ethernet1/1 is up",
                    "RP/0/0/CPU0:Dec 15 10:00:00.1 : ifmgr[2]: %PKT_INFRA-LINK-3-UPDOWN : Interface up", "[   12.345678] eth0: link up",
                    "2026 Dec 15 10:00:00 switch %$ VDC-1 %$ %ETHPORT-5-IF_UP: Interface Ethernet1/1 is up",
                    "Dec 15 2026 10:00:00-05:00 HUAWEI %%01IFNET/4/LINK_STATE(l)[1]:The line protocol has entered the UP state."):
            for text in ("Proceed with reload? [confirm]", "Continue? [yes/no]: yes", "R1#reload"):
                self.assertEqual(cfgrunner.unanswered(f"{text}\n{log}\n"), text, log)
                self.assertEqual(cfgrunner.unanswered(f"{text}{log}\n"), text, log)                 # on the same row (V1, V6)
                self.assertEqual(cfgrunner.unanswered(f"{text}{log}\n{log}\n"), text, log)
            self.assertEqual(cfgrunner.unanswered(f"R1#show run\n{log}\n\n"), "", log)              # entered: still at work
            self.assertEqual(cfgrunner.unanswered(f"R1#\n{log}\n"), "", log)
        self.assertEqual(cfgrunner.unanswered("R1#*Dec 15 10:00:00.123: %SYS-5-CONFIG_I: Configured from console"), "")

    def test_a_line_typed_and_not_entered_is_known_at_every_kind_of_prompt(self):
        """Q6: not at a prompt with a space or a sign in front, nor behind a question. And what is none of these stays so."""
        for text in ("[admin@MikroTik] > /system reset-configuration", "*A:Dut-A# admin reboot now", "FGT # execute factoryreset",
                     "FGT (global) # end", "<HUAWEI>reboot fast", "[HUAWEI]undo x", "[root@h ~]# reboot", "root@:~ # reboot",
                     "[admin@MikroTik] > /file remove [find]", "root@h:~$ echo $", "*A:Dut>config>router# shutdown",
                     "(Cisco Controller) >reset system", "Continue? [yes/no]: yes", "Proceed with reload? [confirm]y",
                     "[2.7.0-RELEASE][root@pfSense.home.arpa]/root: reboot", "[root@bigip1:Active:Standalone] config # reboot",
                     "root@(bigip1)(cfg-sync Standalone)(Active)(/Common)(tmos)# reboot", "* X440.1 # reboot",
                     "(Aruba7005) [mynode] #reload", "(Aruba7005) *[mynode] (config) #end", "[admin@MikroTik] <SAFE> /system reboot",
                     "<HUAWEI>Reboot", "[HUAWEI]Quit", "R1#  reload", "PS C:\\Users\\Administrator> Restart-Computer",
                     "C:\\Program Files>shutdown /r"):
            self.assertTrue(cfgrunner.unanswered(text), text)
        for text in ("[2.7.0-RELEASE][root@pfSense.home.arpa]/root: ", "[root@bigip1:Active:Standalone] config # ", "* X440.1 # ",
                     "root@(bigip1)(cfg-sync Standalone)(Active)(/Common)(tmos)# ", "(Aruba7005) [mynode] #", "[admin@MikroTik] <SAFE> ",
                     "[admin@MikroTik] <SAFE> /ip address> ", "[admin@MikroTik] <SAFE> /ip/address> ", "PS C:\\Users\\Administrator> ",
                     "C:\\Program Files>", "[INFO]Starting services", "[ok]done", "<name>Foo</name>", "R1#   ",
                     "R1#", "R1#R1#", "[admin@MikroTik] > ", "[admin@MikroTik] /ip address> ", "*A:Dut# ", "*A:Dut>config>router# ", "FGT # ", "[HUAWEI]", "<H3C>", "root@h:~$ ", "login: ", "Password: ",
                     "100% done", "Loading:100% complete", "[  OK  ]", "Press RETURN to get started!",
                     "R1#show running-config\n", "root@h:~# sleep 100\n", "Continue? [yes/no]: no\n\n"):
            self.assertEqual(cfgrunner.unanswered(text), "", text)


def record_of(test, data):
    """A device's record as the recorder keeps it (the real store), `data` printed in this boot."""
    import conrec
    tmp = tempfile.mkdtemp()
    test.addCleanup(shutil.rmtree, tmp, True)
    rec = conrec.Record(tmp, LAB_ID, 4)
    rec.new_boot()
    for i in range(0, len(data), 1 << 16):
        rec.write(data[i:i + (1 << 16)])
    return rec


def recorder(test, rec, late, rate, most):
    """The recorder's front: the newest 256 KB on request, `late` seconds later (None: never), at `rate` bytes a second
    (None: at once), at `most` so many (it stalls) -> (its socket, the bytes typed)."""
    srv, got, tail = socket.socket(), bytearray(), bytes(rec.tail())[:most]
    srv.bind(("127.0.0.1", 0))
    srv.listen(8)
    test.addCleanup(srv.close)

    def serve(c):
        mine, asked, sent = bytearray(), None, 0
        c.settimeout(0.02)
        while True:
            try:
                data = c.recv(4096)
                if not data:
                    break
                mine.extend(data)
                got.extend(data)
            except socket.timeout:
                pass
            except OSError:
                break
            if asked is None and cfgrunner_replay() in mine:
                asked = time.time()
            if asked and late is not None and time.time() - asked >= late and sent < len(tail):
                upto = len(tail) if rate is None else int(rate * (time.time() - asked - late))
                try:
                    c.sendall(tail[sent:upto])
                except OSError:
                    break
                sent = max(sent, min(upto, len(tail)))
        c.close()

    def accept():
        while True:
            try:
                c, _ = srv.accept()
            except OSError:
                return
            threading.Thread(target=serve, args=(c,), daemon=True).start()
    threading.Thread(target=accept, daemon=True).start()
    return srv, got


def front_of(srv, rec, here, page=None, size=None, off=False):
    """The service's parts round a recorded console: `here` = the record is this server's (1 MB a page), else another
    machine's (256 KB a page). `rec` None: nothing is recorded, or not answered. `size`: what that machine last said was
    printed; `off`: recording is switched off."""
    core, conrecm = types.ModuleType("core"), types.ModuleType("conrecm")
    core._remote_node = lambda lab_id, node: (None, None)
    core.console_lock = lambda tenant, node, target=None, lab_id=None: threading.Lock()
    core.console_dial = lambda tenant, node, lab=None: srv.getsockname()[1]
    conrecm.REPLAY, conrecm.served, conrecm.here = cfgrunner_replay(), lambda *a: True, lambda *a: here
    conrecm.lab_records = lambda lab_id: True
    conrecm.length = lambda *a: size
    most = page or (1 << 20 if here else 1 << 18)
    conrecm.read = lambda lab_id, node, boot=None, offset=0, limit=1 << 20, target=None: (
        {**rec.read(boot, offset, min(limit, most)), "info": [{**b, "off": off} for b in rec.boots()]} if rec else {"missing": "no console record"})
    return patch.dict(sys.modules, {"core": core, "conrecm": conrecm})


def cfgrunner_replay():
    return bytes([255, 250, 82, 255, 240])


class RealSocket(unittest.TestCase):
    """The default door on a real TCP console (a port of this test's own): the console's one lock is held for the
    conversation, telnet's opening words are stepped over, and the socket is closed afterwards."""

    def test_an_export_over_a_tcp_console_through_the_services_own_door(self):
        import socket, time
        srv = socket.socket()
        srv.bind(("127.0.0.1", 0))
        srv.listen(1)
        port = srv.getsockname()[1]
        self.addCleanup(srv.close)
        dev, kept = device_for(EXPORT["vios"], Clock(), enable="en4ble")
        closed = threading.Event()

        def serve():
            c, _ = srv.accept()
            c.sendall(b"\xff\xfb\x01\xff\xfb\x03\xff\xfd\x18")           # WILL ECHO, WILL SGA, DO TERMINAL-TYPE
            c.settimeout(0.02)
            while True:
                if dev.out:
                    data, dev.out = bytes(dev.out), bytearray()
                    c.sendall(data)
                try:
                    got = c.recv(4096)
                except socket.timeout:
                    continue
                except OSError:
                    break
                if not got:
                    break
                dev.send(got)
            c.close()
            closed.set()
        threading.Thread(target=serve, daemon=True).start()
        core = types.ModuleType("core")
        locks = {}
        core._remote_node = lambda lab_id, node: (None, None)
        core.console_lock = lambda tenant, node, target=None, lab_id=None: locks.setdefault((lab_id or tenant, node, target), threading.Lock())
        core.console_dial = lambda tenant, node, lab=None: port
        held = []
        with patch.dict(sys.modules, {"core": core}):
            with cfgrunner.Service().console(LAB_ID, 4, 7) as con:
                held.append(locks[(LAB_ID, 4, None)].locked())          # keyed by its lab: another lab's node 4 is another console (A2)
                text = cfgrunner.read_running(con, EXPORT["vios"], {"enable": "en4ble"}, step_s=20)
        self.assertEqual(text, kept)
        self.assertEqual((held, locks[(LAB_ID, 4, None)].locked()), ([True], False))
        self.assertTrue(closed.wait(5))

    def test_a_console_nobody_listens_on_is_said_at_once(self):
        import socket
        port = held_port(self)                           # bound, never listening: refused, and no other run can take it
        core = types.ModuleType("core")
        core._remote_node = lambda lab_id, node: (None, None)
        core.console_lock = lambda tenant, node, target=None, lab_id=None: threading.Lock()
        core.console_dial = lambda tenant, node, lab=None: port
        with patch.dict(sys.modules, {"core": core}):
            with self.assertRaises(cfgrunner.Unreachable) as e:
                with cfgrunner.Service().console(LAB_ID, 4, 7):
                    pass
        self.assertIn(cfgrunner.NO_ANSWER, str(e.exception))
        core._remote_node = lambda lab_id, node: (object(), {"host": "192.0.2.1", "port": 1, "reason": "node-a is offline"})
        with patch.dict(sys.modules, {"core": core}):
            with self.assertRaises(cfgrunner.Unreachable) as e:
                with cfgrunner.Service().console(LAB_ID, 4, 7):
                    pass
        self.assertIn("node-a is offline", str(e.exception))


class NoBuiltInLogin(unittest.TestCase):
    def test_the_services_own_modules_are_never_loaded_from_here(self):
        with patch.dict(sys.modules):
            for name in ("core", "engine", "live", "auto", "cluster", "conrecm"):
                sys.modules.pop(name, None)
            d = cfgrunner.Service()
            for call in (lambda: d.lab("/t.yaml"), lambda: d.rel_of(LAB_ID), lambda: d.running(None, 0), lambda: d.tenant(LAB_ID, 1),
                         lambda: d.settings(LAB_ID, 1), lambda: d.machine_config(LAB_ID, 1), lambda: d.state_put({})):
                with self.assertRaises(cfgrunner.ConfigError):
                    call()
            self.assertIsNone(d.record(LAB_ID, 1))
            self.assertIsNone(d.folder(LAB_ID, 1))
            with self.assertRaises(cfgrunner.ConfigError):
                with d.console(LAB_ID, 1, 0):
                    pass
            self.assertIsNone(cfgrunner.Runner(d).booted(LAB_ID, 1, "m1", {"result": "applied", "boot": 1.0}))     # nothing started, nothing said
            self.assertFalse({"core", "engine", "live", "auto", "cluster", "conrecm"} & set(sys.modules))

    def test_the_module_holds_no_user_name_or_password_of_any_device(self):
        with open(cfgrunner.__file__, encoding="utf-8") as f:
            src = f.read()
        for word in ("admin", "cisco", "root", "vyos", "Juniper", "eve", "password123", "Passw0rd", "Test123"):
            self.assertIsNone(re.search(rf"[\"']{word}[\"']", src), word)

    def test_what_is_typed_is_only_the_steps_the_config_and_the_settings(self):
        clock = Clock()
        dev, kept = device_for(EXPORT["vios"], clock, user="lab", password="s3cret", enable="en4ble")
        cfgrunner.read_running(console(dev, clock), EXPORT["vios"], {"user": "lab", "password": "s3cret", "enable": "en4ble"})
        allowed = {"", "lab", "s3cret", "en4ble", "enable", "exit"} | {str(s.get("send")) for s in EXPORT["vios"]["steps"]}
        self.assertTrue(set(dev.typed) <= allowed, set(dev.typed) - allowed)


if __name__ == "__main__":
    unittest.main()


class AuditOfDecember8(unittest.TestCase):
    class Con:
        """A console that answers line n with answers[n]."""
        def __init__(self, answers):
            self.answers, self.gone, self.buf, self.n = answers, "", "", 0

        def type(self, line):
            self.n += 1
            self.gone, self.buf = self.answers.get(self.n - 1, ""), self.answers.get(self.n, "")

        def listen(self, t):
            pass

        def wait(self, rx, t):
            pass

    def test_refused_lines_are_named_by_number_never_by_their_text(self):
        """M69: a refused line's text (a password in it) went into the result's sentence, the lab's activity and every
        open browser. M70: a config of which lines were refused was recorded as "applied"."""
        lines = "\n".join(["hostname R1", "username admin secret S3cr3t!", "interface x", "ip address 10.0.0.1"] + ["bad"] * 30)
        answers = {2: "% Invalid input detected", 3: "% Incomplete command", **{n: "% Invalid input" for n in range(5, 35)}}
        got = cfgrunner.run_steps(self.Con(answers), [{"send_lines": True}], {}, lines, 1.0)
        self.assertEqual(got["lines"], 34)
        self.assertEqual(got["refused"][:3], [2, 3, 5])
        self.assertEqual((len(got["refused"]), got["refused_n"]), (20, 32))           # all counted, the first 20 named
        self.assertNotIn("S3cr3t!", repr(got))

    def test_a_read_that_fails_half_way_leaves_the_console_as_it_was_found(self):
        """M68: a paging prompt or a timeout raised past the leave: the console stayed signed in, in enable mode."""
        left = []
        method = {"steps": [{"expect": "#"}, {"send": "show run"}]}
        with mock.patch.object(cfgrunner, "reach", lambda *a: 2), mock.patch.object(cfgrunner, "leave", lambda con, depth, m: left.append(depth)), \
                mock.patch.object(cfgrunner, "run_steps", mock.Mock(side_effect=cfgrunner.Silent("it stopped at --More--"))):
            with self.assertRaises(cfgrunner.Silent) as c:
                cfgrunner.read_running(object(), method, {})
        self.assertEqual(left, [2])
        self.assertIn("--More--", str(c.exception))                               # the read's own error is the one told


class FamilyRefusals(unittest.TestCase):
    """Audit 12-13, D2-05: only the common refusal words were read: a VyOS "Invalid command" line and Junos's "load
    complete (1 errors)" passed as applied."""
    def test_a_familys_own_words_count_per_line_and_in_an_expect(self):
        con = AuditOfDecember8.Con({2: "  Invalid command: [set foo]", 3: "ok"})
        vy = [s for s in devdefs.apply_method("vyos")["steps"] if "send_lines" in s][0]
        got = cfgrunner.run_steps(con, [{"send_lines": True, "refused": vy["refused"]}], {}, "set a\nset foo\nset b", 1.0)
        self.assertEqual((got["refused"], got["refused_n"]), ([2], 1))

        class Con:
            last, before = "", ""
            def __init__(self, buf):
                self.buf = buf
            def type(self, line):
                self.last = line
            def find(self, rxs, t, terminal=False):
                for i, rx in enumerate(rxs):
                    m = rx.search(self.buf)
                    if m:
                        return i, m
                raise cfgrunner.Silent(self.buf)
            def take(self, m):
                self.before, self.buf = self.buf[:m.start()], self.buf[m.end():]
        class Errs(Junos):                                                     # and the user is told (round 3, D2-05)
            def say(self, text):
                super().say(text.replace("load complete", "terminal:3:(8) syntax error: foo\nload complete (2 errors)")
                            if getattr(self, "saved", None) is False and self.mode == "config" else text)
        for name in ("vmx", "vsrx", "vsrx30", "junipervrr"):
            r, _ = Apply.run_apply(self, name, dev=lambda clock: Errs(clock))
            self.assertEqual(r["result"], "partial", (name, r))
            self.assertIn("error", r["reason"])
            self.assertNotIn("foo", r["reason"])
            self.assertEqual(Apply.run_apply(self, name)[0]["result"], "applied", name)
        for name in ("junipervrr", "vmx", "vmxvcp", "vqfxre", "vsrx", "vsrx30"):
            st = [s for s in devdefs.apply_method(name)["steps"] if "refused" in s][0]
            got = cfgrunner.run_steps(Con("terminal:3:(8) syntax error: foo\nload complete (2 errors)\n"), [{"expect": st["expect"], "refused": st["refused"]}], {}, "", 1.0)
            self.assertEqual(got["refused_n"], 2, name)
            got = cfgrunner.run_steps(Con("load complete\r\n[edit]\n"), [{"expect": st["expect"], "refused": st["refused"]}], {}, "", 1.0)
            self.assertEqual(got["refused_n"], 0, name)

    def test_the_common_words_for_a_line_not_taken(self):
        for text in ("% Command incomplete.", "% Incomplete command.", "Command rejected: Bad VLAN list", "%Command rejected: not a convertible port.",
                     "% 10.0.0.0 overlaps with GigabitEthernet0/0", "% Cannot redistribute into itself", "% Error: no such group",
                     "% Address 10.0.0.1 is already in use", "%Failed to apply", "  % Not supported here: feature not available"):
            self.assertTrue(cfgrunner.REFUSED_LINE.search("R1(config)#x\n" + text + "\n"), text)
        for text in ("%Warning: portfast should only be enabled on ports connected to a single host: hubs cannot be used",
                     "% Warning: the command failed over to its default", "%LINK-3-UPDOWN: Interface Gi0/1 failed, changed state to down",
                     "*Mar  1 00:01:02.123: %PKI-4-NOCONFIG: cannot save", "% Interface Gi0/1 IPv4 disabled and address(es) removed due to enabling VRF X",
                     "% Generating 1024 bit RSA keys, keys will be non-exportable...", "% Access VLAN does not exist. Creating vlan 10",
                     " description link that cannot overlap"):
            self.assertFalse(cfgrunner.REFUSED_LINE.search("R1(config)#x\n" + text + "\n"), text)


class Loader(Device):
    """NX-OS 9000v at its boot loader (G step 5, finding 2): `dir` lists its flash, `boot bootflash:<file>` boots."""
    first_mode = "loader"
    prompts = {"loader": "\rloader >" + " " * 71 + "\b" * 71}     # the raw bytes of the real switch (12-25, boot-2.log)

    def __init__(self, clock, files=("nxos64-cs.10.5.2.F.bin",)):
        self.files, self.booted_with = files, None
        super().__init__(clock)

    def command(self, line):
        if line == "dir":
            self.say("bootflash::\n\n  .rpmstore\n  evt_log_snapshot\n" + "".join(f"  {f}\n" for f in self.files) + "  platform-sdk.cmd\n\n")
        elif line.startswith("boot "):
            self.booted_with = line


class AtTheBootLoader(unittest.TestCase):
    """A family with a `loader` part (nxosv9k) is watched at every start through twinax (live.power calls started(), with
    or without day-0 files: review of parts 3 and 4, item 2); at its loader prompt the one system image on its flash is
    booted, nothing is typed before that prompt or into a device that came up on its own."""
    def setUp(self):
        self.clock = Clock()
        self.sleep = lambda s: setattr(self.clock, "t", self.clock.t + s)

    def runner(self, template, dev, records):
        tree = lab_tree({1: ("NX", template, "qemu")})
        self.doors = Doors(dev, self.clock, lab=FakeLab(tree), records={1: records})
        return cfgrunner.Runner(self.doors, sleep=self.sleep, clock=self.clock)

    def boot(self, r):
        r.started(LAB_ID, 1)
        for t in threading.enumerate():
            if t.name == "boot-loader":
                t.join(10)

    def test_a_switch_at_its_loader_boots_the_one_image_on_its_flash(self):
        dev = Loader(self.clock)
        real = ("No autoboot or failed autoboot. falling to loader \r\n\r\n\r\n\r\n                Loader Version 5.9.3.94\r\n\r\n"
                "\rloader >" + " " * 71 + "\b" * 71)      # the raw record at the loader, backspaces included (12-25, boot-2.log)
        looks = iter(["Booting\n", "Booting\nNo autoboot or failed autoboot. falling to loader\n", real])
        r = self.runner("nxosv9k", dev, lambda: next(looks, real))
        self.boot(r)
        self.assertEqual([t for t in dev.typed if t], ["dir", "boot bootflash:nxos64-cs.10.5.2.F.bin"])
        self.assertEqual([(s["op"], s["result"], s.get("file")) for s in self.doors.said], [("boot_loader", "booted", "nxos64-cs.10.5.2.F.bin")])
        self.assertEqual(r._watched, {f"{LAB_ID}/1": 1})
        self.boot(r)                                       # started again: watched again
        self.assertEqual((r._watched, [t for t in dev.typed if t][2:]), ({f"{LAB_ID}/1": 2}, ["dir", "boot bootflash:nxos64-cs.10.5.2.F.bin"]))

    def test_a_day0_report_starts_no_watch(self):
        """The watch hangs on the start, not on a day-0 report: a service restart (every report said again) types nothing."""
        dev = Loader(self.clock)
        r = self.runner("nxosv9k", dev, "loader > ")
        r.booted(LAB_ID, 1, "m1", {"result": "skipped", "boot": 1765000000.5})
        self.assertEqual(([t.name for t in threading.enumerate() if t.name == "boot-loader"], r._watched, dev.typed), ([], {}, []))

    def test_two_images_or_none_are_said_and_nothing_is_booted(self):
        for files, word in ((("nxos64-cs.10.5.2.F.bin", "nxos64-cs.10.4.1.F.bin"), "lists 2 system images"), ((), "lists no system image")):
            dev = Loader(self.clock, files)
            r = self.runner("nxosv9k", dev, "\rloader >" + " " * 71 + "\b" * 71)
            self.boot(r)
            self.assertEqual([t for t in dev.typed if t], ["dir"])
            self.assertEqual([(s["op"], s["result"]) for s in self.doors.said], [("boot_loader", "failed")])
            self.assertIn(word, self.doors.said[0]["reason"])

    def test_a_switch_that_comes_up_on_its_own_or_a_stopped_one_gets_nothing_typed(self):
        for records in ("Booting\nUser Access Verification\nNX login: ", None):
            r = self.runner("nxosv9k", Loader(self.clock), records)
            t0 = self.clock.t
            self.boot(r)
            self.assertEqual((self.doors.opened, self.doors.said), ([], []))
            if records is None:                            # a boot over (running_record None): looked at, never typed into
                self.assertEqual(self.clock.t - t0, cfgrunner.LOADER_S)

    def test_a_family_without_a_loader_part_is_not_watched(self):
        r = self.runner("veos", Loader(self.clock), "loader > ")
        self.boot(r)
        self.assertEqual((r._watched, self.doors.opened), ({}, []))

    def test_a_loader_part_that_cannot_be_used_is_left_out(self):
        for bad in ({"prompt": "loader >", "list": "dir", "file": "(", "boot": "boot {file}"}, {"prompt": "loader >"}):
            with mock.patch.object(devdefs, "loader_method", lambda name: dict(bad)):
                r = self.runner("nxosv9k", Loader(self.clock), "loader > ")
                with self.assertLogs("twinax.configs", "WARNING"):
                    self.boot(r)
                self.assertEqual((r._watched, self.doors.opened), ({}, []))

    def test_a_newer_start_ends_the_older_starts_watch(self):
        dev = Loader(self.clock)
        r = self.runner("nxosv9k", dev, None)
        looks = []
        def record():
            looks.append(1)
            if len(looks) == 2:
                r._watched[f"{LAB_ID}/1"] += 1             # the device started again while this start was watched
            return "Booting\n"
        self.doors.records[1] = record
        self.boot(r)
        self.assertEqual((len(looks), self.doors.opened), (2, []))


class RunningRecord(unittest.TestCase):
    def test_a_boot_that_ended_is_no_running_record(self):
        """A switch stopped at its loader: its next start must not be answered from that old boot's screen."""
        rows = {"ended": None}
        read = lambda *a, **k: {"boot": 3, "info": [{"n": 3, "bytes": 10, **rows}], "data": b"loader > ", "next": 10}
        with mock.patch.object(cfgrunner, "_part", lambda name: types.SimpleNamespace(read=read)):
            self.assertEqual(cfgrunner.Service().running_record(LAB_ID, 1), "loader > ")
            rows["ended"] = 1765000000.0
            self.assertIsNone(cfgrunner.Service().running_record(LAB_ID, 1))
            self.assertEqual(cfgrunner.Service().record(LAB_ID, 1), "loader > ")
