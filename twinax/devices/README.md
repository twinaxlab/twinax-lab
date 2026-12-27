# Device definitions

One file per device family, `<family>.yaml`, read by `twinax/devdefs.py` with twinax's own YAML reader
(`labyaml/yamlsub.py`: no folded `>` blocks, quoted text on one line, flow `{...}` maps of plain values only;
a file outside that is refused, and a unit test reads every file). The text here is twinax's own. Run
facts (CPU, RAM, NIC model, interface naming, console type, QEMU options, boot helpers) keep the values existing
labs were made with, so a lab behaves the same after the move; each family was then checked against the vendor's
public documentation listed below, where that documentation states them. `tools/devdefs-coverage.py` proves the facts match for every family, on both
CPU vendors (exit 0 = all 172 families present and identical).

## File layout

- `kind` is the builder type (`qemu`, `iol`, `dynamips`, `vpcs`, `docker`).
- `display` holds the name, icon and description shown to the user; `defaults` the run facts.
- `variants.intel` / `variants.amd` override fields for one CPU maker. An unknown maker uses Intel; a family
  without a variant for this maker uses the other one, the same order the old template folders were read in.
  An empty variant (`amd: {}`) means the field is absent on that maker, which is itself a fact (for example
  no pinned QEMU version, so the default QEMU runs).
- `get()` returns the fields flat and again as `options.<field>.value`, the shape the builders read.
- `apply` says how a saved configuration reaches the device; `export` how the running one is read back.
- `defaults.slot_modules` (Dynamips families only; twinax's own): for each slot, the modules it takes,
  as `{slot: {module: label}}`, with `""` for an empty slot. A WIC bay n is the node's slot `8 + n`; its ports are numbered
  16 * (8 + n) + port in the lab, as every slot's are (Dynamips itself sees them on slot 0 from port 16 * (n + 1)). The
  older flat `modules` list stays, for labs written with it (imported EVE-NG labs among them). A GNS3 project's `slot<n>` and `wic<n>` come in the same way.

## Transports (`apply` / `export`)

| kind | meaning |
|---|---|
| `none` | no transport: the device keeps its state on its own disk (`state: device_disk`) or on another node (`control_card`) |
| `config_disk` | a disk built before boot: `media` (filesystem, how it is attached, image name), `files` (name to content), `done_marker` the console line that shows the device took it (only a line the device prints because it read the disk, never a prompt or a line every boot prints; a family with no such line has none, and the machine's word that the disk was given stands); `phase: after_boot` adds console `steps` that load it from the disk; `detach_after_done` asks for the disk to be removed after the first boot |
| `console` | `steps` of `expect` (regex) and `send`; `send_lines` sends the saved configuration line by line, waiting for `line_expect`; `capture` keeps the output up to its `expect`; `trim` and `drop_lines` clean the capture |
| `netns_commands` | lines of the saved text that match `select_lines` run inside the container's network namespace |
| `iol_nvram` | the startup configuration is written into, or read from, the IOL NVRAM image file |
| `startup_file` / `console_file` | VPCS reads `startup.vpc`; export saves to a caller-chosen name |
| `dynamips_hypervisor` | Dynamips' own hypervisor commands push and extract the configuration |

`content` names: `startup_config` (the saved text), `vswitch_profile` (see Catalyst 9000V below),
`{"text": ...}` literal text, `{"md5": <content>}` the lowercase MD5 of another content (IOSv's `ios_config_checksum`),
`empty` / `empty_dir`. `media.table: mbr`: a FAT volume inside one partition of an MBR disk (IOS mounts disks only by
their partitions; GNS3's IOSv config disk is laid out the same way).

**Credentials.** `access: node_settings` means the login comes from the node's own settings, entered by the user.
No method carries a built-in user name, password or secret, and no method changes the device's configuration to
get in. The unit tests check that no method holds a login field and that every console method takes its
access from the node's settings. Where the previous platform set a default password on the device (MikroTik,
Catalyst 9000V) or switched console logging off before reading the configuration (NX-OS, IOS XR), twinax does
neither: it filters log lines out of the capture instead.

**Formats.** Export formats match what existing labs already store, so a saved configuration can be applied again:
Junos `set` lines for vMX, vSRX (first generation and 3.0), vQFX and vRR; hierarchical Junos for vSRX current
generation and vJunos; PAN-OS XML; pfSense `config.xml`; RouterOS script; IOS-style text for the Cisco families.

## Console conversations at a first boot

- Catalyst 9000V fallback (the image did not read its disk): `no` to the setup question; when IOS XE asks for an enable
  secret, the one the user set for the node, its confirmation, and `2` (save) at `Enter your selection`; `Press RETURN to
  get started` gets Return (a device that already has a secret goes straight there); `enable`, the copy to
  `startup-config`, `reload`, `no` if it asks to save the running config, one or two `[confirm]` (a stack's active unit
  asks twice), and the apply counts only once `%SYS-5-RELOAD` shows the reload started.
- pfSense: an image whose interfaces are not assigned asks at every boot until they are (VLANs, WAN, LAN, proceed; an
  empty WAN answer only starts the questions again), so the method answers no VLANs, `vtnet0` (the family's virtio NIC)
  as WAN, no LAN, and proceeds; an image that boots to its menu skips those. Option 8 of the menu opens the shell (its
  prompt ends in `: `), the saved `config.xml` is copied from the config CD to `/conf`, `/tmp/config.cache` is removed
  and the firewall restarts, as Netgate documents for an edited `config.xml`.
- MikroTik: the prompt names the menu the console is in (`[admin@MikroTik] /ip/address>`), so each typed line waits for
  any menu's prompt, or for RouterOS's continuation prompt (`\...`) after an export line wrapped with a trailing
  backslash; `/` takes the console back to the top menu before it is left.
- Log lines are filtered by their own shape, a one-digit day padded with a space included (`Dec  5`), and IOS XR's
  optional year and time zone.

## At the boot loader (`loader`)

A family whose device can stop at its boot loader names it: `prompt` (the loader's prompt, a pattern), `list` (what lists
its flash), `file` (a pattern whose group is a system image's name in that listing) and `boot` (the line that boots it,
`{file}` filled in). At every start of such a device through twinax (Start, Reload, a lab's start; with or without a saved
config) twinax reads its console record, typing nothing, for up to 30 minutes, until it shows a login (nothing to do) or
stands at `prompt`; there it types `list` and boots the one image the listing names. A listing
with no image or more than one is said in the lab's activity and nothing is booted. Only `nxosv9k` has one: a Nexus 9000v
started from a startup config that names no system image (`boot nxos ...`), as one given at its first boot, stops at
`loader >` at every later start. twinax never adds that line to the device's config (it changes no device config). A
reboot typed inside the device is the device's own, as on its hardware: it is not watched.

## Boot preparation (inventory row 2)

- IOS XE (CSR 1000V, Catalyst 8000V, ISRv, SD-WAN edges): `iosxe_config.txt` on an ISO 9660 CD-ROM; for c8000v,
  isrv and catc8k the run options already name it `config.iso`.
- Catalyst 9000V: the same ISO also carries `conf/vswitch.xml`, written once per node and kept: board id 20612
  (8-port and UADP) or 20613 (Q200), port count 8 or 24, 25 port entries on ASIC 0, and a random 12-digit
  upper-case hex serial number. Older images only copy the file to bootflash; the `fallback` installs it from the
  console with the enable secret the user set for the node, then reloads once.
- vIOS / vIOS-L2: `ios_config.txt` on a small FAT disk; IOS XRv / XRv 9000: `iosxr_config.txt` on an ISO; Nexus
  9000v and NX-OSv: `nxos_config.txt` on an ISO; ASAv: `day0-config` on an ISO.
- vJunos-router and vJunos-switch: a 1 MB FAT disk labelled `vmm-data` holding `vmm-config.tgz` with
  `config/juniper.conf`, attached as USB storage by the run options (`virtiob.qcow2`).
- vSRX current generation: `juniper.conf` (hierarchical) on an ISO, read at first boot only.
- Nokia SR OS: `config.cfg` on the node's compact flash `cf3:`, named by the boot line's primary configuration.
- PAN-OS: a bootstrap package on an ISO: `config/init-cfg.txt` (mandatory; asks for a DHCP management address),
  `config/bootstrap.xml` (the saved configuration), empty `content/`, `license/` and `software/`.

## Vendor documentation per family

The vendor pages for each family (one link number per page). Where a page states resource or interface figures,
they were compared with the family's facts; the differences are listed in the next section.

| Family | Documentation |
|---|---|
| 128T | [1](https://www.juniper.net/documentation/product/us/en/session-smart-router/) |
| a10 | [1](https://documentation.a10networks.com/) |
| acs | [1](https://www.cisco.com/c/en/us/support/security/secure-access-control-system/series.html) |
| alienvault | [1](https://levelblue.com/documentation/usm-appliance/) |
| alteon | [1](https://support.radware.com/) |
| ampcloud | [1](https://www.cisco.com/c/en/us/support/security/fireamp-private-cloud-virtual-appliance/series.html) |
| android | [1](https://www.android-x86.org/installhowto.html) |
| aos | [1](https://www.juniper.net/documentation/product/us/en/apstra/) |
| apicem | [1](https://www.cisco.com/c/en/us/products/cloud-systems-management/application-policy-infrastructure-controller-enterprise-module/index.html) |
| apstra-aos | [1](https://www.juniper.net/documentation/product/us/en/apstra/) |
| apstra-ztp | [1](https://www.juniper.net/documentation/product/us/en/apstra/) |
| aruba | [1](https://arubanetworking.hpe.com/techdocs/ArubaOS-8.x-Books/AOS-8.x-Virtual-Appliance-Installation-Guide.pdf) |
| arubaamp | [1](https://arubanetworking.hpe.com/techdocs/AirWave/830/webhelp/Content/Installation/Installing_KVM.htm) |
| arubacx | [1](https://arubanetworking.hpe.com/techdocs/AOS-CX/help_portal/Content/home.htm) |
| arubanet | [1](https://arubanetworking.hpe.com/techdocs/AOS-CX/NetEdit/NetEdit_2x_IG.pdf) |
| asa | [1](https://www.cisco.com/c/en/us/support/security/asa-5500-series-next-generation-firewalls/products-installation-and-configuration-guides-list.html) |
| asav | [1](https://www.cisco.com/c/en/us/support/security/virtual-adaptive-security-appliance-firewall/products-installation-guides-list.html) |
| barracuda | [1](https://campus.barracuda.com/product/cloudgenfirewall/) |
| bigip | [1](https://clouddocs.f5.com/cloud/public/v1/kvm/kvm_setup.html) |
| brocadevadx | [1](https://www.broadcom.com/support/fibre-channel-networking/) |
| c1710 | [1](https://www.cisco.com/web/offer/safe/1655_assets/1710_DataSheet.pdf) [2](https://github.com/GNS3/dynamips/blob/master/README.hypervisor) |
| c3725 | [1](https://www.cisco.com/web/ANZ/cpp/refguide/hview/router/3700.html) [2](https://github.com/GNS3/dynamips/blob/master/README.hypervisor) |
| c7200 | [1](https://www.cisco.com/c/en/us/td/docs/routers/7200/configuration/7200_port_adapter_config_guidelines/config/3875In.html) [2](https://github.com/GNS3/dynamips/blob/master/README.hypervisor) |
| c8000v | [1](https://www.cisco.com/c/en/us/td/docs/routers/C8000V/Configuration/c8000v-installation-configuration-guide.html) |
| c9800cl | [1](https://www.cisco.com/c/en/us/products/collateral/wireless/catalyst-9800-cl-wireless-controller-cloud/nb-06-cat9800-cl-wirel-cloud-dep-guide-cte-en.html) |
| cat9kv | [1](https://www.cisco.com/c/en/us/td/docs/routers/C8000V/Configuration/c8000v-installation-configuration-guide.html) |
| cat9kvq200 | [1](https://www.cisco.com/c/en/us/td/docs/routers/C8000V/Configuration/c8000v-installation-configuration-guide.html) |
| cat9kvuadp | [1](https://www.cisco.com/c/en/us/td/docs/routers/C8000V/Configuration/c8000v-installation-configuration-guide.html) |
| catc1k | [1](https://www.cisco.com/c/en/us/td/docs/routers/sdwan/configuration/sdwan-xe-gs-book.html) [2](https://www.cisco.com/c/en/us/td/docs/routers/C8000V/Configuration/c8000v-installation-configuration-guide.html) |
| catc8k | [1](https://www.cisco.com/c/en/us/td/docs/routers/sdwan/configuration/sdwan-xe-gs-book.html) [2](https://www.cisco.com/c/en/us/td/docs/routers/C8000V/Configuration/c8000v-installation-configuration-guide.html) |
| catcontrol | [1](https://www.cisco.com/c/en/us/td/docs/routers/sdwan/configuration/sdwan-xe-gs-book.html) |
| catmanager | [1](https://www.cisco.com/c/en/us/td/docs/routers/sdwan/configuration/sdwan-xe-gs-book.html) |
| catvalid | [1](https://www.cisco.com/c/en/us/td/docs/routers/sdwan/configuration/sdwan-xe-gs-book.html) |
| catvedge | [1](https://www.cisco.com/c/en/us/td/docs/routers/sdwan/configuration/sdwan-xe-gs-book.html) |
| cda | [1](https://www.cisco.com/c/en/us/td/docs/security/ibf/cda_10/Install_Config_guide/cda10.html) |
| cexpresw | [1](https://www.cisco.com/c/en/us/support/unified-communications/expressway-series/series.html) |
| cips | [1](https://www.cisco.com/c/en/us/support/security/ips-4200-series-sensors/series.html) |
| clavisterc | [1](https://docs.clavister.com/) |
| clearpass | [1](https://arubanetworking.hpe.com/techdocs/ClearPass/6.11/Installation-Guide/Content/VirtualAppliances/KVM-ProcessOverview.htm) |
| cms | [1](https://www.cisco.com/c/en/us/support/conferencing/meeting-server/series.html) |
| coeus | [1](https://www.cisco.com/c/en/us/support/security/web-security-appliance/series.html) |
| cpsg | [1](https://sc1.checkpoint.com/documents/PDF/CGNS_KVM_Datasheet.pdf) |
| csr1000v | [1](https://www.cisco.com/en/US/docs/routers/csr1000/software/configuration/csr1000Vswcfg.html) |
| csr1000vng | [1](https://www.cisco.com/en/US/docs/routers/csr1000/software/configuration/csr1000Vswcfg.html) [2](https://www.cisco.com/c/en/us/td/docs/routers/C8000V/Configuration/c8000v-installation-configuration-guide.html) |
| ctxsdw | [1](https://docs.netscaler.com/en-us/citrix-sd-wan/) |
| cuc | [1](https://www.cisco.com/c/en/us/support/unified-communications/unity-connection/series.html) |
| cucm | [1](https://www.cisco.com/c/en/us/td/docs/voice_ip_comm/uc_system/virtualization/virtualization-cisco-unified-communications-manager.html) |
| cue | [1](https://www.cisco.com/c/en/us/support/unified-communications/unity-express/series.html) |
| cumulus | [1](https://docs.nvidia.com/networking-ethernet-software/cumulus-vx/) |
| cup | [1](https://www.cisco.com/c/en/us/td/docs/voice_ip_comm/uc_system/virtualization/virtualization-cisco-unified-presence.html) |
| cvp | [1](https://www.arista.com/en/cg-cv/cv-system-requirements) |
| cyberoam | [1](https://docs.sophos.com/nsg/sophos-firewall/latest/Help/en-us/webhelp/onlinehelp/index.html) |
| dcnm | [1](https://www.cisco.com/c/en/us/support/cloud-systems-management/prime-data-center-network-manager/series.html) |
| dellos10 | [1](https://www.dell.com/support/product-details/en-us/product/smartfabric-os10-emp-partner/drivers) |
| docker | [1](https://docs.docker.com/engine/network/drivers/none/) [2](https://man7.org/linux/man-pages/man1/nsenter.1.html) |
| esxi | [1](https://techdocs.broadcom.com/us/en/vmware-cis/vsphere/vsphere/8-0/esx-installation-and-setup/installing-and-setting-up-esxi/esxi-requirements/esxi-hardware-requirements.html) |
| extremevoss | [1](https://documentation.extremenetworks.com/) |
| extremexos | [1](https://documentation.extremenetworks.com/) |
| fips7 | [1](https://www.cisco.com/c/en/us/support/security/firepower-ngfw-virtual/products-installation-guides-list.html) |
| firepower | [1](https://www.cisco.com/c/en/us/support/security/firepower-ngfw-virtual/products-installation-guides-list.html) |
| firepower6 | [1](https://www.cisco.com/c/en/us/support/security/firepower-ngfw-virtual/products-installation-guides-list.html) |
| fmc7 | [1](https://www.cisco.com/c/en/us/support/security/defense-center-virtual-appliance/products-installation-guides-list.html) |
| forescout | [1](https://docs.forescout.com/) |
| fortinet | [1](https://docs.fortinet.com/document/fortigate-private-cloud/7.4.0/kvm-administration-guide) |
| fpfw | [1](https://help.forcepoint.com/) |
| fpsmc | [1](https://help.forcepoint.com/) |
| freebsd | [1](https://docs.freebsd.org/en/books/handbook/virtualization/) |
| freenas | [1](https://www.truenas.com/docs/) |
| ftd7 | [1](https://www.cisco.com/c/en/us/support/security/firepower-ngfw-virtual/products-installation-guides-list.html) |
| generic | [1](https://www.qemu.org/docs/master/system/invocation.html) |
| hillstone | [1](https://www.hillstonenet.com/wp-content/uploads/CloudEdge-5.5R10-Deployment-Guide-V3.3.pdf) |
| hpvsr | [1](https://support.hpe.com/connect/s/product?kmpmoid=7107831) |
| huaweiar1k | [1](https://support.huawei.com/enterprise/en/routers/ar1000v-pid-21768212) |
| huaweine40 | [1](https://support.huawei.com/enterprise/en/routers/ne40e-pid-15837) |
| huaweiusg6kv | [1](https://support.huawei.com/enterprise/en/security/usg6000v-pid-21431620) |
| infoblox | [1](https://docs.infoblox.com/) |
| iol | [1](https://docs.gns3.com/docs-3.1-en/web-ui/template-preferences-iou) [2](https://github.com/GNS3/gns3-server/blob/master/gns3server/compute/iou/utils/iou_import.py) |
| ise | [1](https://www.cisco.com/c/en/us/support/security/identity-services-engine/products-installation-guides-list.html) |
| isrv | [1](https://www.cisco.com/c/en/us/support/routers/integrated-services-virtual-router/series.html) [2](https://www.cisco.com/c/en/us/td/docs/routers/C8000V/Configuration/c8000v-installation-configuration-guide.html) |
| jspace | [1](https://www.juniper.net/documentation/product/us/en/junos-space-network-management-platform/) |
| jspacelogcollector | [1](https://www.juniper.net/documentation/product/us/en/junos-space-network-management-platform/) |
| jspacepolicy | [1](https://www.juniper.net/documentation/product/us/en/junos-space-network-management-platform/) |
| junipervrr | [1](https://www.juniper.net/documentation/product/us/en/virtual-route-reflector/) |
| kemp | [1](https://support.kemptechnologies.com/hc/en-us) |
| kerio | [1](https://manuals.gfi.com/en/kerio/control/content/) |
| linux | [1](https://www.qemu.org/docs/master/system/invocation.html) |
| logzilla | [1](https://docs.logzilla.net/) |
| macos_simple_kvm | [1](https://github.com/foxlet/macOS-Simple-KVM) |
| mikrotik | [1](https://help.mikrotik.com/docs/spaces/ROS/pages/18350234/Cloud+Hosted+Router+CHR) [2](https://help.mikrotik.com/docs/spaces/ROS/pages/328134/Command+Line+Interface) |
| nd | [1](https://www.cisco.com/c/en/us/support/data-center-analytics/nexus-dashboard/series.html) |
| netropy | [1](https://www.apposite-tech.com/) |
| newimage | [1](https://www.qemu.org/docs/master/system/invocation.html) |
| nsvpx | [1](https://docs.netscaler.com/en-us/citrix-adc/current-release/deploying-vpx/install-vpx-on-kvm.html) |
| nsx | [1](https://techdocs.broadcom.com/us/en/vmware-cis/nsx.html) |
| nxosv9k | [1](https://www.cisco.com/c/en/us/td/docs/switches/datacenter/nexus9000/sw/93x/nx-osv-93-95/configuration/guide/cisco-nexus-9000v-9300v-9500v-guide-93x/m-overview.html) |
| olive | [1](https://www.juniper.net/documentation/us/en/software/junos/cli/topics/topic-map/junos-config-files-loading.html) |
| opnsense | [1](https://docs.opnsense.org/manual/install.html) |
| ostinato | [1](https://ostinato.org/docs/) |
| osx | [1](https://www.qemu.org/docs/master/system/invocation.html) |
| paloalto | [1](https://docs.paloaltonetworks.com/vm-series/deployment/private-cloud/set-up-the-vm-series-firewall-on-kvm/install-the-vm-series-firewall-on-kvm/install-the-vm-series-firewall-using-an-iso) [2](https://docs.paloaltonetworks.com/vm-series/getting-started/bootstrap-the-vm-series-firewall/bootstrap-package) |
| paloion | [1](https://docs.paloaltonetworks.com/prisma-sd-wan) |
| panorama | [1](https://docs.paloaltonetworks.com/panorama/11-1/panorama-admin/set-up-panorama/set-up-the-panorama-virtual-appliance) |
| pfsense | [1](https://docs.netgate.com/pfsense/en/latest/backup/restore.html) |
| phoebe | [1](https://www.cisco.com/c/en/us/support/security/email-security-appliance/series.html) |
| prime | [1](https://www.cisco.com/c/en/us/support/cloud-systems-management/prime-infrastructure/series.html) |
| pulse | [1](https://help.ivanti.com/) |
| riverbed | [1](https://support.riverbed.com/) |
| rsaam | [1](https://community.rsa.com/s/article/RSA-Authentication-Manager-Appliance-Installation-Options) |
| scrutinizer | [1](https://docs.plixer.com/) |
| silveredge | [1](https://arubanetworking.hpe.com/techdocs/sdwan/) |
| silverorch | [1](https://arubanetworking.hpe.com/techdocs/sdwan/) |
| sonicsw | [1](https://github.com/sonic-net/SONiC/wiki) |
| sonicwall | [1](https://www.sonicwall.com/support/technical-documentation/) |
| sophosutm | [1](https://docs.sophos.com/nsg/sophos-utm/utm/9.707/pdf/manual-en.pdf) |
| sophosxg | [1](https://docs.sophos.com/nsg/sophos-firewall/latest/Help/en-us/webhelp/onlinehelp/index.html) |
| stealth | [1](https://www.cisco.com/c/en/us/support/security/stealthwatch/series.html) |
| sterra | [1](https://www.s-terra.ru/) |
| timos | [1](https://documentation.nokia.com/) |
| timos-ng | [1](https://documentation.nokia.com/) |
| timoscpm | [1](https://documentation.nokia.com/) |
| timoscpm-ng | [1](https://documentation.nokia.com/) |
| timosiom | [1](https://documentation.nokia.com/) |
| timosiom-ng | [1](https://documentation.nokia.com/) |
| titanium | [1](https://www.cisco.com/c/en/us/td/docs/switches/datacenter/nexus9000/sw/93x/nx-osv-93-95/configuration/guide/cisco-nexus-9000v-9300v-9500v-guide-93x/m-overview.html) |
| trendmivtps | [1](https://docs.trendmicro.com/all/tip/tps/v4.2.0/en-us/tps_4.2.0_vtps_dg.pdf) |
| uccx | [1](https://www.cisco.com/c/en/us/support/customer-collaboration/unified-contact-center-express/series.html) |
| ucspe | [1](https://community.cisco.com/t5/unified-computing-system-knowledge-base/cisco-ucs-platform-emulator-4-2-2ape1/ta-p/4618767) |
| untangle | [1](https://edge.arista.com/) |
| utm | [1](https://documentation.stormshield.eu/) |
| vcenter | [1](https://techdocs.broadcom.com/us/en/vmware-cis/vsphere/vsphere/8-0/vcenter-installation-and-setup/deploying-the-vcenter-server-appliance/vcenter-server-appliance-requirements.html) |
| veloedge | [1](https://techdocs.broadcom.com/us/en/vmware-sde/velocloud-sase.html) |
| velogw | [1](https://techdocs.broadcom.com/us/en/vmware-sde/velocloud-sase.html) |
| veloorch | [1](https://techdocs.broadcom.com/us/en/vmware-sde/velocloud-sase.html) |
| veos | [1](https://ipv6-eos.arista.com/veos-ceos-gns3-labs/) |
| veosr | [1](https://www.arista.com/en/cg-veos-router/veos-router-system-requirements-kvm) |
| versaana | [1](https://docs.versa-networks.com/) |
| versadir | [1](https://docs.versa-networks.com/) |
| versafvnf | [1](https://docs.versa-networks.com/) |
| vios | [1](https://www.cisco.com/en/US/docs/ios_xr_sw/ios_xrv/install_config/b_xrvr_432_chapter_011.html) [2](https://www.cisco.com/E-Learning/bulk/public/tac/cim/cib/using_cisco_ios_software/cmdrefs/show_running-config.htm) |
| viosl2 | [1](https://www.cisco.com/en/US/docs/ios_xr_sw/ios_xrv/install_config/b_xrvr_432_chapter_011.html) [2](https://www.cisco.com/E-Learning/bulk/public/tac/cim/cib/using_cisco_ios_software/cmdrefs/show_running-config.htm) |
| vjunosevo | [1](https://www.juniper.net/documentation/us/en/software/vJunosEvolved/vjunos-evolved-kvm/vjunos-evolved-kvm.pdf) |
| vjunosevo23 | [1](https://www.juniper.net/documentation/us/en/software/vJunosEvolved/vjunos-evolved-kvm/vjunos-evolved-kvm.pdf) |
| vjunosrouter | [1](https://www.juniper.net/documentation/us/en/software/vjunos-router/vjunos-router-kvm/topics/vjunos-router-kvm-hw-requirements.html) |
| vjunossr | [1](https://www.juniper.net/documentation/product/us/en/session-smart-router/) |
| vjunosswitch | [1](https://www.juniper.net/documentation/us/en/software/vJunos/vjunos-switch-deployment-guide-for-kvm/vjunos-switch-deployment-guide-for-kvm.pdf) |
| vjunosswitch25 | [1](https://www.juniper.net/documentation/us/en/software/vJunos/vjunos-switch-deployment-guide-for-kvm/vjunos-switch-deployment-guide-for-kvm.pdf) |
| vmx | [1](https://www.juniper.net/documentation/us/en/software/vmx/vmx-getting-started/topics/topic-map/vmx-deploying-on-kvm.html) |
| vmxvcp | [1](https://www.juniper.net/documentation/us/en/software/vmx/vmx-getting-started/topics/topic-map/vmx-deploying-on-kvm.html) |
| vmxvfp | [1](https://www.juniper.net/documentation/us/en/software/vmx/vmx-getting-started/topics/topic-map/vmx-deploying-on-kvm.html) |
| vnam | [1](https://www.cisco.com/c/en/us/support/cloud-systems-management/prime-virtual-network-analysis-module-vnam/series.html) |
| vpcs | [1](https://github.com/GNS3/vpcs/blob/master/readme.txt) |
| vqfxpfe | [1](https://github.com/Juniper/vqfx10k-vagrant/blob/master/README.md) |
| vqfxre | [1](https://github.com/Juniper/vqfx10k-vagrant/blob/master/README.md) |
| vsrx | [1](https://www.juniper.net/documentation/us/en/software/vsrx/vsrx-consolidated-deployment-guide/vsrx-kvm/topics/task/security-vsrx-with-kvm-installing.html) |
| vsrx30 | [1](https://www.juniper.net/documentation/us/en/software/vsrx/vsrx-consolidated-deployment-guide/vsrx-kvm/topics/concept/security-vsrx-system-requirement-with-kvm.html) [2](https://www.juniper.net/documentation/us/en/software/vsrx/vsrx-consolidated-deployment-guide/vsrx-kvm/topics/task/security-vsrx-with-kvm-installing.html) |
| vsrxng | [1](https://www.juniper.net/documentation/us/en/software/vsrx/vsrx-consolidated-deployment-guide/vsrx-kvm/topics/task/security-vsrx-with-kvm-installing.html) [2](https://www.juniper.net/documentation/us/en/software/vsrx/vsrx-consolidated-deployment-guide/vsrx-kvm/topics/task/security-vsrx-kvm-bootstrap-config.html) |
| vtbond | [1](https://www.cisco.com/c/en/us/td/docs/routers/sdwan/configuration/sdwan-xe-gs-book.html) |
| vtedge | [1](https://www.cisco.com/c/en/us/td/docs/routers/sdwan/configuration/sdwan-xe-gs-book.html) |
| vtmgmt | [1](https://www.cisco.com/c/en/us/td/docs/routers/sdwan/configuration/sdwan-xe-gs-book.html) |
| vtsmart | [1](https://www.cisco.com/c/en/us/td/docs/routers/sdwan/configuration/sdwan-xe-gs-book.html) |
| vwaas | [1](https://www.cisco.com/c/en/us/support/routers/virtual-wide-area-application-services-vwaas/series.html) |
| vwlc | [1](https://www.cisco.com/c/en/us/support/wireless/virtual-wireless-controller/series.html) |
| vyos | [1](https://docs.vyos.io/en/latest/installation/virtual/libvirt.html) |
| watchguard | [1](https://www.watchguard.com/help/docs/help-center/en-US/Content/en-US/Fireware/basicadmin/fireboxv_about_c.html) |
| win | [1](https://learn.microsoft.com/en-us/windows/whats-new/windows-11-requirements) [2](https://github.com/virtio-win/virtio-win-pkg-scripts/blob/master/README.md) |
| winserver | [1](https://learn.microsoft.com/en-us/windows-server/get-started/hardware-requirements) [2](https://github.com/virtio-win/virtio-win-pkg-scripts/blob/master/README.md) |
| xrv | [1](https://www.cisco.com/en/US/docs/ios_xr_sw/ios_xrv/install_config/b_xrvr_432_chapter_011.html) |
| xrv8102 | [1](https://www.cisco.com/c/en/us/support/routers/8000-series-routers/series.html) |
| xrv9k | [1](https://www.cisco.com/c/en/us/td/docs/routers/virtual-routers/configuration/guide/b-xrv9k-cg.html) [2](https://www.cisco.com/en/US/docs/ios_xr_sw/ios_xrv/install_config/b_xrvr_432_chapter_011.html) |
| zabbix | [1](https://www.zabbix.com/documentation/current/en/manual/appliance) |
| zeus | [1](https://www.cisco.com/c/en/us/support/security/content-security-management-appliance/series.html) |
| zscaler | [1](https://help.zscaler.com/) |

Configuration transports also rely on: [Junos configuration loading](https://www.juniper.net/documentation/us/en/software/junos/cli/topics/topic-map/junos-config-files-loading.html),
[Junos show configuration](https://www.juniper.net/documentation/us/en/software/junos/cli-reference/topics/ref/command/show-configuration.html),
[Cisco IOS show running-config](https://www.cisco.com/E-Learning/bulk/public/tac/cim/cib/using_cisco_ios_software/cmdrefs/show_running-config.htm),
[Cisco console paging](https://community.cisco.com/t5/networking-knowledge-base/show-the-complete-configuration-without-breaks-pauses-on-cisco/ta-p/3115114),
[Dynamips hypervisor](https://github.com/GNS3/dynamips/blob/master/README.hypervisor),
[VPCS](https://github.com/GNS3/vpcs/blob/master/readme.txt).

The VPCS program reads `startup.vpc` in its working directory at startup. For export, the caller supplies a
unique, unused filename in that directory as `{path}`, waits for the save to finish, then reads that file. It must
not use or overwrite `startup.vpc`.

## Where the facts and the vendor pages differ (the lab value is kept)

- c1710: Cisco gives 64 MB as the 1710's maximum RAM; labs use 96 MB.
- vsrx (first generation): Juniper's vSRX KVM requirements ask for 4 GB; labs use 2 GB.
- vsrx30: its run options keep `-nodefconfig`, removed in QEMU 3.1; the family pins no QEMU version.
- vqfxre / vqfxpfe: Juniper's VirtualBox vQFX guide uses an 82540EM NIC; labs use virtio for the RE and e1000 for the PFE.
- vjunosrouter / vjunosswitch: Juniper does not support vJunos nested inside another VM; it asks for 4 cores and
  5 GB. Labs use 4 cores with 6 GB (router) and 16 GB (switch), both above that minimum.
- arubanet (NetEdit): the installation guide asks for 6 vCPUs and 32 GB; labs use 4 vCPUs and 8 GB.
- rsaam: RSA does not support converting its appliance to a QEMU disk; the family is kept for labs that already do.
- paloalto: the KVM ISO page names a `bootstrap-networkconfig.xml` file, while the bootstrap-package pages use
  `config/init-cfg.txt` and `config/bootstrap.xml`; twinax follows the bootstrap-package layout. The previous
  platform had no working apply for this family.
- cat9kv family: Cisco publishes no stand-alone guide for the Catalyst 9000V; the bootstrap file and its
  CD-ROM delivery follow the IOS XE mechanism Cisco documents for the Catalyst 8000V.
- titanium: no current Cisco guide; it uses the Nexus 9000v bootstrap file, as both boot to the same
  "bootstrap configure is applied" message.
- timos family: `timos_license` keeps the default licence URL new nodes were created with; users replace it.
- junipervrr: no reference transport existed for it; twinax loads `set` lines from the console, like the vMX family.
- mikrotik: the previous platform reset the router without replaying the saved script and set a password of its
  own; twinax replays the script and sets nothing.
- pfsense: the previous platform typed its shell commands blind after an empty answer to the interface questions,
  which pfSense answers by asking them again, and never restarted, so the copied file was not what ran; twinax
  assigns the WAN port, copies the file through the menu's shell and restarts the firewall.
- asav, vsrxng, vjunosrouter, vjunosswitch: no console line proves the day-0 disk was read (a prompt and Junos's
  boot commit show at every boot), so no `done_marker` is set and the machine's word that the disk was given stands.

## Corrections

Reference values corrected on purpose (listed in `tools/devdefs-coverage.py`
`CORRECTIONS`, so the coverage check still compares everything else exactly):
- `timosiom-ng` (AMD): the reference ends its QEMU options with a bare `cpu host`; twinax uses `-cpu host`, as on Intel.
- `vwaas` (AMD): the reference escapes the SMBIOS quotes with backslashes, which QEMU would receive literally; twinax uses
  plain quotes, as on Intel.
- `nxosv9k`: the switch boots only with UEFI firmware, which the reference leaves to its platform's builder; twinax names it
  in the options (`-bios OVMF.fd`, replaced at a start by the machine's own firmware).
- `zscaler`: the reference attaches its disk (`mptsasa`) by hand in the options; in twinax the disk's name says its
  controller, as for every disk (`clusterspec.BUS`, `agent/launcher.CONTROLLERS`), so the options no longer name it.
- `paloalto`: 6.5 GB of memory, the least Palo Alto states for a VM-100 on PAN-OS 11, instead of the reference's 4 GB.
- `sonicsw`: the first card is the switch's management port (`eth0`) and its front ports count in fours (`Ethernet0`,
  `Ethernet4`, ...), as SONiC's own virtual switch maps them.
- `generic`, `newimage`: `-cpu host`; without it QEMU shows a CPU too old for RHEL 9 and the systems built on it.
- `sophosxg`: 4.5 GB; Sophos asks for 4 GB, and a machine given exactly that shows the firewall a little less.
- `c9800cl`: 8 GB, Cisco's smallest template. `esxi`: 8 GB, and an e1000e card, since ESXi 7 dropped the e1000's driver.
- `win`: 2 processors, which Windows 11 asks for.
- `vjunosswitch`: 5 GB of memory, as Juniper states for the switch, instead of the reference's 16 GB; it passed every
  check of the device-type tests with 5 GB.

## Disk names

An image's disk file name says what the disk hangs on: `virtio*` a virtio disk, `hd*` and `virtide*` IDE, `sata*` an AHCI
controller, `scsi*` and `lsi*` an LSI SCSI card, `megasas*` a MegaRAID card, `mptsas*` an LSI SAS card. The agent adds
each controller once (`tests/unit/test_disk_buses.py` runs every line through QEMU itself).
