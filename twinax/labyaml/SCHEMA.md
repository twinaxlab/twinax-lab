# twinax lab file, schema version 1

One YAML file per lab (`<lab>.yaml`). Read and written by `twinax/labstore.py` (contract C1); the YAML subset is
`twinax/labyaml/yamlsub.py`. A `.unl` (EVE-NG XML) is import/export only: `labstore.read` accepts one,
`labstore.convert_unl` turns one into a YAML file (the `.unl` stays as it was), `labstore.export_unl` writes one.

**Rule: nothing is ever dropped.** What the schema has a place for is written readably; anything else (an element or an
attribute twinax does not know) is kept under `extra:` with its position, and comes back out of `export_unl` where it
was. `convert_unl` reads its own output back and returns the list of anything that differs (`[]` for every lab tested).

## Example

```yaml
# twinax lab file, schema version 1 (twinax/labyaml/SCHEMA.md)
version: 1
id: "8389f4fd-5044-466e-bccc-9cb9c2bfee39"
name: ui-preview
meta:
  author: Ana
  version: 1
  scripttimeout: 600
  lock: 0
  description: |-
    Two PCs and a firewall
  body: "<p>workbook</p>"
topology:
  nodes:
    - id: 1
      name: PC1
      type: vpcs
      template: vpcs
      image: ""
      ethernet: 1
      icon: Desktop.png
      config: 0
      left: 220
      top: 300
      interfaces:
        - {id: 0, name: eth0, type: ethernet, network_id: 1}
        - {id: 1, name: eth1, type: ethernet}
    - id: 2
      name: PC2
      type: vpcs
      template: vpcs
      left: 420
      top: 300
      interfaces:
        - {id: 0, name: eth0, type: ethernet}
  networks:
    - {id: 1, type: bridge, name: LAN, left: 430, top: 320, visibility: 1, icon: lan.png}
  links:
    - endpoints: ["PC1:eth1", "PC2:eth0"]
      id: 2
      type: bridge
      name: Net-PC1iface_1
      left: 320
      top: 300
      visibility: 0
      icon: lan.png
objects:
  textobjects:
    - id: 1
      name: txt 1
      type: text
      html: "<div>hello</div>"
  pictures:
    - id: 1
      name: diagram
      type: image/png
      width: 640
      height: 480
      base64: |
        iVBORw0KGgoAAAANSUhEUgAA...
      map: |-
        <area shape='rect' coords='1,2,30,40' href='telnet://{{IP}}:{{NODE1}}'>
  configs:
    - id: 1
      text: |
        hostname PC1
```

## Top level

| key | holds | `.unl` |
|---|---|---|
| `version` | the schema version, `1`. A higher number is refused with "update twinax"; anything else is "not a lab file". | (none) |
| `id` | **the lab id, never changed** by any twinax code (every store, the cluster, save points and git history are keyed by it). Absent when the `.unl` has none. | `<lab id>` |
| `name` | lab name | `<lab name>` |
| `meta` | every other lab attribute, in file order (`author`, `version` (the lab's own version), `scripttimeout`, `lock`, and any unknown one, e.g. `sat`), plus `description` and `body` (the workbook, HTML) as text | `<lab ...>`, `<description>`, `<body>` |
| `topology` | `nodes`, `networks`, `links` (point-to-point cables, see below) | `<topology>` |
| `objects` | `textobjects`, `pictures`, `configs` | `<objects>` |
| `extra` | see "extra" below | |
| `beside` | in an exported file only, see below | |

A key is present exactly when its element is: `nodes: []` is an empty `<nodes/>`, no `nodes` key is no `<nodes>`.

## Attribute maps (nodes, interfaces, networks, text objects, pictures, configs)

Every attribute of the element is a key of its map, **in file order, known or not**: inventory §23 node attributes
(`id, name, type, template, image, icon, console, cpu, cpulimit, ram, ethernet, serial, nvram, delay, config, firstmac,
uuid, left, top, idlepc, slot1..6, qemu_arch, qemu_version, qemu_nic, qemu_options, timos_*, management_address,
remote_id, remote_if, locked, z`), interface attributes (`id, name, type, network_id`, serial `remote_id, remote_if`),
network attributes (`id, type` incl. `bridge`, `ovs`, `pnet0`..`pnet9`, `name, left, top, visibility, icon`). A link's map
has one name of its own, `endpoints`.

Values are text, exactly as in the `.unl`. Text that is a whole number of up to 18 characters is written bare
(`ram: 1024`) and read back as that text; anything that could be misread, or longer, is written `"quoted"` (`"007"`, `""`,
`"4.1.0"`, uuids, `"-machine ..."`). A bare whole number of more than 4000 digits is refused: quote it.
When a file is edited by hand: `true`/`false` are stored as `1`/`0` (the `.unl` convention), an empty value or `null` as
`""`, and a number is stored as written (`1.50` stays `1.50`). Interfaces and networks are written on one line each.

A map has a few names of its own (nodes: `interfaces`, `extra`; text objects: `data`, `html`, `extra`; pictures:
`data`, `base64`, `map`, `extra`; configs: `text`, `crlf`, `raw`, `extra`). An attribute that happens to have one of
these names is kept under that item's `extra.attrs`.

## Cables (`topology.links`)

A two-ended cable is written containerlab-style: `- endpoints: ["<node>:<interface>", "<node>:<interface>"]` (node
name, interface name), then the cable's own network attributes in file order (`id`, `type`, `name`, `left`, `top`,
`visibility`, `icon`, any other). The two interfaces named there carry no `network_id` in their node: the link gives it
(set back as their last attribute). Multi-device LANs, clouds and visible networks stay under `networks:`.

A `<network>` is written as a link only when all of these hold (otherwise it stays under `networks:`, as it is):
`visibility="0"`, an id that is a whole number used by no other network, exactly two interfaces in the whole lab name
it, each end's node name is used once and has no `:`, each end's interface name is used once on its node, `network_id`
is that interface's last attribute, the network has no child elements or text and no attribute called `endpoints`.

Order: links and networks are one list in the `.unl`. On read, links go back among the networks by id (each list keeping
its own order), which is how a `.unl` writes them. When the file had another order, the writer says where each link goes:
`links: {items: [...], extra: {at: [1, 3, 4]}}`, `at` being each link's place among all networks (unknown elements in
`<networks>` not counted). `networks:` is left out when every network is a link (the `<networks>` element is still made).

By hand: a link needs its `id` (a whole number not used by another network); both endpoints must name an existing node
(by a unique name) and an interface on it that has no `network_id` yet. Anything else is refused with the link's place.

**Serial cables (IOL, Dynamips) are not `links:`.** In the `.unl` a serial cable has no network: each end is an interface
of type `serial` naming the other end (`remote_id` = the other node's id, `remote_if` = its interface id). The YAML keeps
exactly that, as the interface's own attributes, on both ends:

```yaml
      interfaces:
        - {id: 16, name: s1/0, type: serial, remote_id: 3, remote_if: 16}
```

Why not a `links:` entry of kind `serial`: the two halves are two separate elements that a `.unl` writes (and a hand edit or
an older file may leave) independently: an end whose other half is missing, `remote_id="0"` for a free port, an
attribute order of its own. As attributes each half comes back byte for byte; a merged entry could not hold the odd
cases without an `extra` of its own. The lab view (`unl.view`, `Lab.view`) shows both as ints on the interface, only
when the file has them as whole numbers. By hand: write both halves, each naming the other.

## Text objects (`objects.textobjects`)

A `.unl` keeps a text object's HTML as base64 in `<data>`. When that base64 is the exact encoding of UTF-8 text, the file shows
the HTML itself under `html:`; otherwise (not base64, other bytes, an odd encoding) the stored string is kept as it is
under `data:`. Shapes (`type: square`, `circle`, ...) are text objects too. No `data`/`html` key = no `<data>` element.

## Pictures (`objects.pictures`)

Attributes (`id, name, type, width, height`, ...), the image as base64 and the clickable map (`<map>` HTML with
`{{IP}}`/`{{NODEn}}` links) as text under `map:`. Image bytes are written **in the lab file**, as base64 wrapped at 76
characters under `base64:` (joined back without the line breaks); a short image, or one whose stored base64 has
whitespace in it, is kept as it is under `data:`.

Why in the file and not beside it (`<lab>.files/`): every place that copies, moves, trashes, snapshots, versions (git)
or syncs a lab to cluster members handles **one file**; an image beside it would be silently left behind by each of
them until all are taught about the folder, which breaks the zero-loss rule. Size is not the deciding factor at the
sizes labs use (pictures are topology diagrams, typically tens to hundreds of KB; base64 adds a third). A folder beside
the lab can come later as a format addition once those paths copy it; old files stay readable.

## Start configs (`objects.configs`)

One item per `<config id=N>` (node N's start config), in file order, orphans included:

- `text:` the config as plain text, byte for byte, when the stored base64 is the exact encoding of UTF-8 text.
  Multi-line text is a `|` block (`|-` no final newline, `|` one, `|+` more; `|2` when the first line is blank or
  starts with spaces). YAML has no CR in blocks, so:
- `crlf: true` marks a config whose every line ends CRLF: the block holds LF, CRLF comes back on read.
  Any other CR (mixed endings, a lone CR) or a control character: the text is written `"quoted"` with escapes, exact.
- `raw:` anything else, kept exactly as stored: base64 of non-UTF-8 bytes, base64 with line breaks in it, an old file's
  plain-text config. `Lab.startup_config` gives what `unl.startup_config` gives for all of these.

## `extra`

Allowed in the lab, in `topology`/`objects`, in items, and (as `{items: [...], extra: ...}` instead of a plain list) in
a list container. Keys:

- `attrs`: attributes with nowhere else to go (on a container, or named like one of the map's own keys).
- `text`: the element's own text when it is not just layout whitespace.
- `elements`: elements the schema does not know, each kept whole: `{at, tag, attrs, text, children, tail}`; `at` is its
  place among its parent's children (counting everything), so it goes back exactly where it was.
- `order`: only when the known parts were not in the usual order (lab: `description, body, topology, objects`;
  `topology`: `nodes, networks`; `objects`: `textobjects, pictures, configs`; picture: `data, map`).

A second element of a kind the schema holds once (a second `<description>`, `<topology>`, `<data>`), an interface or
network with child elements or text, a config with child elements, and any element followed by text of its own (mixed
content: `<node/>stray<node/>`, kept as its `tail`): all kept whole under `elements`. `order` is a list of those names.

## `beside` (exported files only)

A lab taken away as one file (Export, `twinax export`) also carries what twinax keeps next to the lab's own file; an import
puts it back. A lab in the labs folder never has it, so copy such a file in with Import, not by hand.

| key | what |
|---|---|
| `cables` | the look of each cable: `network<id>`, `node<n>:<interface>\|network<id>`, or `lab` for the default shape |
| `quality` | per link id: `stopped`, `disconnected` per end, `toward` each end its delay, jitter, loss, rate (a fraction is written as text: `"0.5"`) |
| `day0` | per device number, the first-start files its user wrote |

## Layout whitespace

Whitespace-only text between child elements is layout, which `unl.dump` rewrites anyway; it is not kept. Inside an
element with no children, whitespace-only text is kept, whatever the element: `unl.dump` leaves it there, so a `.unl`
holds it (a `.unl` writes `<textobjects>\n      </textobjects>` once the last text object is gone). It goes under that
element's `extra.text` as a quoted string (`text: "\n      "`); an interface or network that holds it is kept whole
under `elements` (it is no longer only its attributes, and never a `links:` cable). Whitespace inside text that is
data (a config, a description, a map, an unknown leaf element) is kept exactly. XML comments are dropped by both `unl.load` and `labstore` (a `.unl` never has them).

## The YAML subset

Block mappings and sequences, one-line `{...}`/`[...]`, plain / `"double"` / `'single'` scalars, `|` blocks, comments.
Refused with a line number (never guessed): anchors, aliases, tags, folded `>` blocks, multi-line plain or quoted
scalars, tabs as indentation, duplicate keys, unknown keys in the schema's own maps. The file is plain YAML that other
tools (PyYAML, yq, containerlab-style tooling) read to the same values.
