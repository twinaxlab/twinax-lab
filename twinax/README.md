# twinax (Network Emulation & Simulation Toolkit)

**twinax** is the web app at `http://server-1/`: GNS3-style workspace (menus, device list, canvas,
inspector, status bar, bottom drawer for consoles, captures and the activity log), right-click menus, one Settings
window, lab browser, save points and device snapshots, Light and Dark themes with an accent, symbol styles and live effects.
It talks to a lab engine in this service that keeps open labs in memory and pushes every change to every browser
over a WebSocket (`/api/twinax/ws`): edits take 3-7 ms.

- App: `/` (sign-in `/login`, an open lab at `/lab/<folder>/<name>`, design system `/ds`). The EVE-compatible API
  (`/api/...`) stays
- API: `/api/twinax/...`
- Source of the app: `app/` (Svelte 5 + Vite 8), built into `www/app/` by `deploy.sh`
- Vendor and product names (Cisco, Juniper, Fortinet and others) are trademarks of their owners, used only to name the
  devices and images you bring; twinax lab is not affiliated with or endorsed by them and ships no vendor image

| twinax endpoint | What it does |
|---|---|
| `GET /lab/live`, `POST /lab/op`, WS `/ws` | lab engine: snapshot, one edit, live channel (events, presence, selections) |
| `GET /lab/ifaces`, `GET /devices`, `GET /lab/traffic` | port names, device list, packets/s per interface |
| `/snap/node[...]`, `/snap/points[...]`, `/snap/jobs` | device snapshots (QEMU with RAM via the serial-console monitor), save points |
| `/labs/overview`, `/labs/rename`, `/labs/move`, `/labs/clone`, `/labs/trash`, `/labs/restore`, `/labs/empty-trash`, `/labs/folder[...]` | lab browser (Restore puts a trashed lab back in the folder it came from) |

## The service and its older panel

The service adds link quality, link suspend/resume, hot links, packet capture,
config sets, a NAT cloud, a lab timer and a server overview. It runs as its own service.

- Panel: `http://server-1/static/`
- API: `http://server-1/api/twinax/...`, authorised by the normal session cookie
- Install or update: `./deploy.sh` (copies this folder to server-1 and runs `install.sh` with sudo)
- On the server: code in `/opt/twinax`, data in `/var/lib/twinax`, `systemctl status twinax`

## API

Log in (`POST /api/auth/login`) and send the `unetlab_session` cookie. POST requests need the
header `X-Requested-With: twinax` and a JSON body. Every call acts on the lab the user has open; pass
`lab` (for example `/PFE/PFE.yaml`) in the query string or body to name one explicitly.

| Call | Body / query | What it does |
|---|---|---|
| `GET /status` | | Version and available update, load, RAM, disk, every running node, NAT cloud state |
| `GET /lab` | | Nodes (status, CPU, RAM, uptime), networks, and every interface with its live state and quality |
| `POST /link/quality` | `node, iface, delay_ms, jitter_ms, loss_pct, rate_kbit, scope` | netem on that interface; all zero clears it; `scope: "network"` applies to every port on the same network |
| `POST /link/state` | `node, iface, up` | Suspend or resume a link |
| `POST /link/hot` | `node, iface, network` | Rewire an interface while the node runs (`network: 0` disconnects); the lab file is updated too |
| `POST /capture/start` | `node, iface, seconds, filter, label` | Record to a pcap on the server |
| `GET /capture`, `POST /capture/stop` | `id, delete` | List, stop, delete |
| `GET /capture/download` | `id` | Download the pcap |
| `GET /capture/live` | `node, iface, filter` | Stream a pcap: `curl -s -H "Cookie: ..." URL \| wireshark -k -i -` |
| `GET /configs`, `POST /configs/save` | `name, export` | Named snapshots of every node's startup-config (`export` pulls running configs first) |
| `POST /configs/restore` | `name, activate` | Put a set back into the lab; nodes boot from it after wipe + start |
| `GET /configs/download`, `POST /configs/upload`, `POST /configs/delete` | `name`, `nodes` | Move sets to and from your PC |
| `POST /timer` | `minutes` | Export configs and stop the lab's nodes when time is up; `0` cancels |
| `POST /admin/natcloud` | `enable, block_lan` | NAT cloud on `pnet9` (network type **Cloud9**), 172.29.129.0/24 with DHCP |
| `POST /admin/stop` | `tenant, node` | Stop a running node of any user (omit `node` for all) |
| `POST /admin/fixpermissions` | | Run the fix-permissions step |
| `GET /node/ready` | `node, tcp` | Is the node usable: process up and console showing a prompt, or `tcp=ip:port` open |
| `POST /node/exec` | `node, command, wait_s, expect` | Type a command on the node's telnet console and return the output; `expect` (regex) gives `pass` |
| `POST /lab/check` | `checks: [{name, node, command, expect}]` | Run verification commands and report pass/fail per check |
| `POST /lab/reset` | `config_set, start` | Stop all nodes, wipe their disks, optionally load a config set and start again |
| `GET /labs/to` | `as=gns3\|containerlab\|netlab` | The lab for another tool: `{name, data (base64), notes}`; the notes say what stays here |
| `GET /labs/file` | `as=unl` | The whole lab as one file (YAML, or `.unl`): `{name, text}` |
| `POST /topology/import` | `path, name, replace`, `file` or `topology` | A lab created from a lab file's text (a netlab topology's too: its addresses and OSPF are planned here; a Cisco Modeling Labs YAML, a VIRL `.virl` or a Kathará `lab.conf`, their startup configs included), or from the JSON document below; `left_out` says what was not brought |
| `POST /labs/apply` | `lab, file, dry` | The lab made what a twinax lab file says: made from it when there is none; else changed to match by the editor's own edits (matched by name, unchanged devices keep running, a part the file leaves out is left as it is). `dry`: the plan only |
| `GET /labs/testbed` | | The lab as a pyATS testbed: `{name, text}` (each device on its console port, telnet) |
| `GET/POST /lab/rights` | `everyone, users` or `clear` | Who can use this lab: none, view, run, edit or admin per account and for everyone else; no list = as each role and folder lock allow |
| `GET /ssh` | | The SSH console server: its port, or why it is off |
| `GET /topology/export` | | The devices and cables as one JSON document |
| `GET /web`, `POST /web/open`, `POST /web/close` | `ip, port, scheme, label, network, host_ip` | Open a port on the server that leads to a device's web page, usable only from the caller's IP |
| `GET /images`, `POST /images/delete` | `type, name` | Installed images and their sizes; delete a QEMU image folder |
| `POST /admin/ksm` | `enable` | Memory page merging on or off (savings are in `/status`) |
| `GET /token`, `POST /token`, `POST /token/revoke` | `name` | API tokens. Send `Authorization: Bearer <token>`; no cookie or `X-Requested-With` needed |
| `ANY /eve/api/...` | | The EVE-compatible API (`eveapi/`) for old clients, authorised by an API token |

### Added in batch 3

| Call | Body / query | What it does |
|---|---|---|
| `GET /web/nodes` | | Every node's web endpoint (console port + 10000), learned address, state and, if it failed, why |
| `POST /web/node` | `node, address, port, scheme` | Per-node overrides; empty string clears one |
| `POST /web/node/open` | `node` | Learn the address, join the node's network from an isolated gateway, relay the port; tries 443 then 80 |
| `POST /web/node/allow` | `node, user, password` | FortiGate: enable https/http/ping on the interface that refused, over the console |
| `GET /web/browser`, `POST /web/browser/open`, `POST /web/browser/close` | `network` | Chromium container on a lab network (768 MB cap, stops after 30 idle minutes) |
| `GET /store/catalogue` | `q, vendor, type, installed` | Images grouped by product, with their names and icons |
| `GET /lab/version` | | Changes when anyone saves the lab; the canvas polls it to redraw live |
| `GET/POST /groups`, `POST /groups/start`, `POST /groups/stop` | `name, nodes` | Named node groups |
| `GET/POST /schedule`, `POST /schedule/delete` | `group, action, in_minutes or daily_at` | Start or stop a group later or every day |
| `POST /git/commit`, `GET /git/log`, `GET/POST /git/remote` | `message, export`, `url` | Topology and configs into a Git repo per lab; optional remote with a deploy key |
| `GET /inventory` | `format=ansible\|json` | Inventory from learned or set addresses |
| `GET/POST /workbook`, `POST /workbook/run` | `tasks`, `task` | Task text with checks; run them for pass/fail |
| `POST /configs/push`, `GET/POST /configs/autopush` | `node, name`, `node, enable` | Type a node's saved config into its console, now or after each boot (for FortiGate, which cannot be configured at boot) |

`GET /node/ready` and `/lab` also report `boot_s`, the seconds from start to the first prompt.

### Command line

`cli/twinax`, downloaded as `twinax` (needs `TWINAX_URL` and `TWINAX_TOKEN`; the older `TWINAX_*` names still work): `deploy FILE [--start --wait S]`, `destroy`, `export`, `status`,
`ready`, `check`, `reset`, `configs save|restore|git`, `apply FILE [--lab L --dry-run]`, `testbed LAB [-o FILE]`. Files are YAML or JSON. Run `cli/twinax -h` for details.

### Consoles over SSH

`ssh -p 2222 <user>@<server>` with the twinax password: `list` shows the running devices of the labs the account may run,
`open <device>` (or `<lab>/<device>`) joins its console, Ctrl+] comes back to the prompt; `ssh -p 2222 -t <user>@<server> open R1`
goes straight to one. It needs python3-asyncssh (the packages recommend it); `TWINAX_SSH_PORT` sets another port.

### Tests

`tests/run.sh` runs the live tests against the server on a throwaway lab `/evp-test.yaml`; it needs an API token in
`tests/.token`. Slow FortiGate tests run only when named: `tests/run.sh test_web_fortigate_page`.

### Added in the "next batch"

| Feature | Where | Notes |
|---|---|---|
| Docker nodes | "Add node" > Docker | Images from the image store (Containers). Clicking a Docker node opens a shell in the browser. Containers get NET_ADMIN and NET_RAW. |
| Browser terminal | Node right-click > Terminal in browser | Console of any telnet node, or a shell on a Docker node. `/static/term.html` over a WebSocket at `/api/twinax/term`. |
| In-browser Wireshark | Link control > Live | termshark on the node interface, in a browser tab. |
| Roles, folder lock, quotas, account validity | Settings > Users and access | Roles admin / editor / user; RAM and CPU quotas checked on node start; valid from / until. |
| Rights per lab | Lab > Lab details > Who can use this lab | Look, run, change or admin per account; the role stays the ceiling; administrators are never limited. |
| Shared running lab | Settings > Users and access > "shares the running lab of" | Puts a user in another user's pod. |
| Chat and video calls | Lab sidebar > Chat and calls | Calls need the `https://` address (browser rule for camera and microphone). |
| Branding | Settings > Branding | Logo, name, accent colour on login, menu bar and tab. |
| Backups | Settings > Backups | Labs, users and pods, twinax data; images optional; daily schedule with retention; restore takes a before-restore backup first. Files in `/var/lib/twinax/backups`. |
| Node templates | Settings > Node templates | Copies of built-in templates with your defaults; images go in `/var/lib/twinax/images/qemu/<name>-<version>/`. |
| Custom MAC | Automation > Nodes > MAC | First interface MAC on any QEMU node; applies at the next start. |
| Link colours and styles | Right-click a link on the canvas | Colour, width, dashed or dotted; saved with the lab. |
| Rich text | Edit a text box on the canvas | Toolbar: bold, italic, underline, colours, size, lists, links. Unsafe content is removed on save. |

twinax's own web front (`webfront/`) serves the app, and its own API answers old EVE-compatible clients (`eveapi/`).

## Things to know

- Link quality applies to traffic delivered **to** the chosen interface. For both directions of a link,
  apply it to both ends or use `scope: "network"`.
- Host interfaces are named by user and node number only, so two labs of the same user share
  them. twinax refuses live actions on a lab while a different lab of that user is running.
- Suspending a link drops its traffic; the device still sees the port as up.
- Device addresses are learned from ARP. A device that has sent nothing since twinax started shows "no address" until it does, or until one is set in Settings.
- A FortiGate refuses web access on interfaces without `allowaccess https`; twinax explains this and can enable it.
- Link quality and suspend state are lost when a node restarts (the interface is recreated).
- With `block_lan` on, lab nodes on the NAT cloud reach the internet but not private networks or the
  host (ping and DHCP excepted).
