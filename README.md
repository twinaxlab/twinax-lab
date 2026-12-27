# twinax lab

twinax lab runs network labs on your own Linux machines. You draw the topology in a browser, start the routers,
switches, firewalls and servers in it, and work on their consoles from the same page. You get it free, with no device
limit, under the Apache License 2.0.

## What it does

- Runs QEMU virtual machines, Cisco IOL, Dynamips, containers and VPCS in one lab, cabled to each other.
- Opens consoles, remote desktops, the packet viewer and device web pages in the browser, so you install nothing on your
  own computer.
- Lists the images a lab lacks, and installs images from the sources you add.
- Lets a lab check itself: workbook tasks and before/after experiments live in the app.
- Spreads labs over several machines. Install the agent on another Linux machine, type its IP address, and it joins as a
  member.
- Brings labs over from EVE-NG, PNETLab, GNS3, containerlab and netlab, and imports lab files from Cisco Modeling Labs.
- Works fully offline. twinax sends nothing about you to anyone and asks you to create no account. Only the desktop app
  looks at GitHub for a new version by itself (`SECURITY.md`).

twinax lab ships no vendor images. Bring your own, along with the right to use them.

## Requirements

- An x86-64 (Intel or AMD) machine running Linux with systemd
- Hardware virtualisation (KVM) for virtual machines
- Python 3.10 to 3.14

On first start the agent installs what each device type needs through the machine's own package manager.

## Install

Download the packages for your system from the Releases page. Every machine gets the agent. The machine that serves
the app gets the master as well.

| System | Agent | Master |
|---|---|---|
| Debian-based, Ubuntu-based | `sudo apt install ./twinax-agent_<version>_all.deb` | `sudo apt install ./twinax-master_<version>_all.deb` |
| Red Hat-based | `sudo dnf install ./twinax-agent-<version>-1.noarch.rpm` | `sudo dnf install ./twinax-master-<version>-1.noarch.rpm` |
| Any other | unpack `twinax-agent-<version>.tar.gz`, then `sudo sh install.sh` | the same with `twinax-master-<version>.tar.gz`, after the agent |

On Red Hat-based systems, import the signing key from the Releases page once before you install:
`sudo rpm --import twinax-rpm-key.asc`.

Then open `http://<the master's address>/` and sign in as `admin` with the password `twinax`. The app asks you for a
new password right away.

Forgot the administrator password? As root on the master, `python3 /opt/twinax/accounts.py admin admin` asks for a new
one. The last word is the account's name.

To add a member, install the agent on it, open **Machines > Add machine** in the app and type its IP address.

## Build from source

The server's packages need the app, which needs Node.js 22 and its libraries once: `cd twinax/app && npm ci`.

```
tools/build-agent-deb.sh    tools/build-agent-rpm.sh    tools/build-agent-tar.sh
tools/build-master-deb.sh   tools/build-master-rpm.sh   tools/build-master-tar.sh
```

The app lives in `twinax/app` (Svelte). The server and the agent are Python, in `twinax/`. You'll find the native
helpers' sources in `twinax/native` and the full Dynamips source in `tools/` (GPL-2.0).

## Contributing

Open an issue for a bug or an idea. Send changes as a pull request and sign off every commit (`git commit -s`).
`CONTRIBUTING.md` has the rules and the tests to run. Report security problems privately, as `SECURITY.md` explains.

## Licence

Apache License 2.0 (`LICENSE`). `NOTICE` lists the third-party parts and their licences. `TRADEMARKS.md` covers the name
and the logo.
