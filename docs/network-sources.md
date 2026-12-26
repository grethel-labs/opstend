# Network sources

Everything OpsTend knows about your network comes from **network sources**. A source is
anything that can say which devices and ports there are, which clients are where, which
networks and VLANs exist and which firewall rules apply: a controller, a firewall, a
router, a switch. UniFi is one kind of source among several, and all of them share one
interface. The network pages, the insights, the path check and Zorec work the same
whichever sources you have, and several sources at once are joined into one picture.

## Kinds of source

| Kind | Interface | Reads | Changes | Tested |
| --- | --- | --- | --- | --- |
| **UniFi** | [official local UniFi Network Integration API](https://developer.ui.com/network/v10.6.109/gettingstarted) with an API key; optional private API features on compatible UniFi OS consoles | devices, port speed and PoE state, device uplinks, connected clients, networks and firewall policy summaries; with the private API also LLDP and port profiles | restart a device, power-cycle a PoE port, add firewall policies and remove its own; with the private API also install firmware, assign a port profile and block a client | official and combined API inventory tested on a real console; writes contract-tested |
| **SNMP** (any managed switch or router) | SNMP v3 or v2c: IF-MIB, BRIDGE-MIB, Q-BRIDGE-MIB, LLDP-MIB, ENTITY-MIB, IP-MIB, IP-FORWARD-MIB | devices, ports with VLANs and errors, LLDP neighbours, clients (learned MAC addresses and ARP), VLANs | nothing | in virtual machines on RouterOS 7.24.7 (SNMPv3) and on Net-SNMP 5.9 with lldpd on Debian 13 (SNMP v2c and v3); against an SNMP agent (snmpsim) answering from a walk written from the MIBs and from recorded walks |
| **OPNsense** | the OPNsense REST API with a key and secret | the firewall with its interfaces, networks and VLANs, clients (ARP, NDP), DHCP leases (Kea or Dnsmasq), filter rules, port forwards | nothing | in a virtual machine on OPNsense 26.7; against recorded answers |
| **OpenWrt** | ubus over HTTP (rpcd JSON-RPC, as LuCI uses it) | the router with its ports and bridge VLANs, networks, DHCP leases, known hosts, wireless clients with their signal | nothing | in a virtual machine on OpenWrt 25.12.6; against recorded answers |
| **MikroTik** (RouterOS v7) | the RouterOS REST API | the device with ports, bridge VLANs and native VLANs, LLDP/CDP/MNDP neighbours, networks, clients (bridge hosts, ARP, wireless), DHCP leases, forward-chain filter rules, port forwards | nothing | in a virtual machine on RouterOS 7.24.7 (CHR); against recorded answers |
| **Linux router** | iproute2 JSON, the dnsmasq lease file, nftables | interfaces with addresses and VLAN ids, DHCP clients, OpsTend's own rules | block traffic from one network to another, allow it again | in the lab on a Debian 13 machine routing between two VLANs |
| **Proxmox firewall** (every Proxmox system OpsTend uses) | the Proxmox VE API with the integration's API token | the firewall rules of the datacenter, of each node and of each guest, with security groups, aliases and IP sets | nothing | on a lab Proxmox VE 9.2.2 (with no firewall rules yet), against answers written from the Proxmox VE 9.2 API documentation and against answers recorded there |

A change appears only where a source of that device declares it: the buttons for
restarting a device, installing firmware or blocking a client are shown only for
devices a source can change, and a job for anything else is refused already in its
preview. The **Sources** tab under **Network** shows every source with what it reads,
what it can change, how it was tested and how its last read went.

## Adding a source

**In the web app:** **Network → Sources → Add a network source** (also under
**Settings → Connections**). Choose the kind; the form shows the fields it needs. For an
`https://` address OpsTend first shows the certificate's SHA-256 fingerprint: compare it
with the one the device shows, confirm it, and OpsTend trusts exactly this certificate
from then on. OpsTend then reads the source once with what you entered; only when that
works are the secrets stored, sealed like every other secret. A scan under
**Systems → Add** that finds a UniFi console offers to add it as a network source.

**UniFi:** In UniFi Network, open **Settings → Integrations** to create a key.
Select **UniFi** in OpsTend and enter the key and the controller's HTTPS address.
The site in the controller can be its internal reference (usually `default`), its
display name or UUID. Uncheck **UniFi OS console** when the Network application
serves its integration endpoints directly.

If you need LLDP, port profiles, firmware upgrades or client blocking, select
**Include private UniFi API features**. OpsTend uses the same key for the official
and private APIs of that console. It checks access to both when adding the source.
If the private API refuses the key, clear the checkbox for official features or
choose **Password** for the private API with a dedicated local account. OpsTend
sends each job through one API. Existing password-based sources continue using
their local accounts.

With the private features, OpsTend also reports the networks of the gateway's remote access
VPN servers (WireGuard, L2TP, OpenVPN) as **Remote access (VPN)**, so that the Proxmox
firewall offers them by name. They are not VLANs. The official API lists those servers only
with type, name and whether they are on, without their addresses, so without the private
features they are not reported. Whether either API names the network of **Teleport** is not
known. This was built from the shape of the private API's answers and has not been checked on
a real console.

To switch an app-configured source, add and verify the replacement under a
different name before removing the previous entry. Check the listed capabilities
under **Network → Sources** before switching a setup with jobs that use the private API.

**In the configuration file** (`integrations.network`, secrets in files of mode 0600):

```yaml
integrations:
  network:
    - type: unifi
      name: Home
      url: https://192.0.2.1
      api_key_file: /etc/opstend/secrets/unifi-home
      cert_file: /etc/opstend/certs/unifi-home.pem
    - type: snmp
      name: Basement switch
      address: 192.0.2.5
      version: "3"
      user: opstend
      auth_protocol: sha256
      auth_password_file: /etc/opstend/secrets/snmp-auth
      priv_protocol: aes128
      priv_password_file: /etc/opstend/secrets/snmp-priv
    - type: opnsense
      name: Firewall
      url: https://192.0.2.254
      api_key: "…"
      api_secret_file: /etc/opstend/secrets/opnsense
      cert_file: /etc/opstend/certs/opnsense.pem
```

All fields are in the [configuration reference](reference/config.md).

### What each kind needs on the device

The least each source needs, so that OpsTend can read and nothing more:

- **UniFi:** a local Network Integration API key. For the private API's password mode,
  use a local account with the role your features need (view-only for reading).
  With file configuration, `api_key_file` selects key authentication and
  `unifi_private: true` enables private features. Existing `username` and
  `password_file` settings select cookie authentication.
- **SNMP:** an SNMPv3 user with authentication and encryption and a read-only view of
  the MIBs above. SNMP v2c works too; its community travels in plain text, so use it
  only in a network you trust. RouterOS 7 offers only MD5 and SHA-1 for SNMPv3
  authentication: choose `sha` there, and disable its default `public` community.
  On Linux, Net-SNMP's `snmpd` answers LLDP-MIB through lldpd (`lldpd -x`, AgentX).
- **OPNsense:** a user with an API key and only these privileges (names as in OPNsense
  26.7): *Diagnostics: ARP Table*, *Diagnostics: NDP Table*, *Status: Interfaces*,
  *Interfaces: VLAN*, *Firewall: Aliases*, *Firewall: Rules [new]*,
  *Firewall: NAT: Destination NAT*, *Lobby: Dashboard* (for the name and version), and
  for DHCP leases *Services: DHCP: Kea(v4)* or *Services: Dnsmasq DNS/DHCP: Settings*
  (OPNsense 26.7 hands out addresses with Dnsmasq by default). OPNsense has no
  read-only privileges for rules, NAT, VLANs and DHCP: these allow changes through the
  API too, so keep
  the key as safe as an administrator's password. OpsTend only sends `GET` requests.
- **OpenWrt:** the packages `rpcd`, `uhttpd-mod-ubus` and `luci-mod-rpc` (part of LuCI), an
  rpcd login (`/etc/config/rpcd`) and an ACL file under `/usr/share/rpcd/acl.d/` that
  allows only the calls listed in `opstend.network.sources.openwrt`, read only.
- **MikroTik:** the `www-ssl` service with a certificate, and a user in a group with the
  policies `read`, `api` and `rest-api` only.

A call the account may not make leaves that part empty; the source shows it under
**Could not read**, and the rest is still used.

## How several sources are joined

- **Devices** are the same when they share a MAC address (their own or another of their
  interfaces), an LLDP chassis id or, at the same site, a management address. The
  source that knows most gives the name and the ports: controllers first, then routers
  and firewalls, then SNMP. The others add what it lacks, for example LLDP neighbours.
- **Networks** are the same when they have the same subnet at the same site; a VLAN a
  switch knows without a subnet joins the network of that site with the same VLAN id.
- **Clients** are the same when they have the same MAC address. Where a client is
  plugged in comes from the switch that sees it on a port without a neighbour: a
  controller that sees a printer only through the uplink to an older switch shows it on
  the older switch's port when that switch is a source too.
- **DHCP leases** give clients their address and name when no other source does.
- **Firewall rules and port forwards** are shown as each source reports them, with the
  source named.

A source that does not answer keeps what it reported last, and the **Sources** tab says
so.

## A Linux machine as router

Any Linux machine OpsTend manages (with its agent) can be a router: open it under
**Systems** and tick **This machine routes between networks**. Its networks appear under
**Network → Networks and firewall**, its DHCP clients under **Clients**.

**Block traffic between networks** prepares a job. The rule goes into a table of its
own, `inet opstend_router`, so a firewall you run yourself stays as it is; the whole
table is replaced in one step, and the job can be rolled back. A block stops connections
that start in the first network; answers to connections that start in the other one
still pass. The rules are kept in `/etc/opstend/router.json` and come back at boot.

Changes go through the fixed root command `opstend router-apply`, which takes only
interface names; the agent allows nothing else on the router (see the
[threat model](threat-model.md)).

## Firewall policies on a UniFi gateway

OpsTend can add firewall policies on a UniFi gateway, and remove those it added, through the
official Network API. It is always a job: an administrator approves the preview, and what the
preview shows is exactly what is sent. Prepare one by asking Zorec, or with
`POST /api/network/sources/{id}/firewall/jobs`:

```json
{"name": "Workstation to IoT", "source_addresses": ["192.0.2.10"],
 "destination": ["198.51.100.0/24"], "protocol": "tcp", "ports": ["80", "443"]}
```

- UniFi rules hold between zones. OpsTend finds the zone of each address from the site's
  networks; addresses in several zones become one policy per pair of zones.
- `action` is `allow` (answers come back, the other side opens nothing) or `block`. Blocking an
  address of one of OpsTend's own nodes is refused.
- `enabled: false` adds the policy switched off. `remove` takes the ids of policies OpsTend made
  (`GET /api/network/sources/{id}/firewall/policies` lists them); your own are never touched.
- OpsTend reads the policies back and undoes the job if one is not as shown. Unlike a Proxmox
  host, a UniFi gateway has no timer that takes a change back by itself: if OpsTend loses the
  gateway, only you can undo it, in the UniFi app.
- A policy that comes earlier may decide instead. The preview names the ones you have between
  the same zones; OpsTend does not change their order.

The API key needs write access to the Network application.

## The firewall of a Proxmox system

Every Proxmox system OpsTend uses is also a network source, `proxmox-firewall:<cluster>`:
nobody adds it, and it goes when the Proxmox system goes. It reads only, with the API
token of the Proxmox system (`Sys.Audit` and `VM.Audit` are enough), and changes nothing
in the firewall.

It reads the rules of the datacenter (**Datacenter → Firewall**), of each node and of
each guest, in the order Proxmox applies them: for each node its own rules first, then
the datacenter's, which protect the nodes (not the guests); then each guest's. A rule
that uses a security group stands for the group's rules at that place. Aliases and IP
sets stay as written (`+management`, `admin-pc`). A rule counts as on only when the rule,
its level and the datacenter firewall are on: while the datacenter firewall is off, the
Proxmox default, no rule protects anything, and every rule is shown as off. The
datacenter's rules count as on for a node only while that node's firewall is on, and a
guest's rules only while one of its network cards has the firewall turned on. The
security scan reports a firewall that is off as a finding
([security](security.md#proxmox-ve)). Rules of the type `forward` (traffic routed
through a node) are not shown; they make the firewall a gap.

These rules protect the node or guest they belong to; they do not decide traffic between
networks, so the path between two networks is still judged by the routers and firewalls
between them. A part that cannot be read (a guest on a node that is offline, an IP set
the token may not read) makes the firewall a gap on the **Sources** tab.

## Earlier names

Before network sources, UniFi was set up under `integrations.unifi` and its actions were called
`unifi.*`. Both still work: entries under `integrations.unifi` are read as network
sources of type `unifi` (the log and the **Sources** tab say so), and jobs, policies and
programs that name `unifi.device_restart` and the like run `network.device_restart`.
`GET /api/network/modules` answers as before, with the earlier ids and capability names,
and carries a `Deprecation` header ([compatibility](compatibility.md)).

## For developers

The contract is `opstend.network.sources.NetworkSource`: a source has an `id`, a `type`,
a `name` and a `site`, declares what it `reads` and which `actions` it can carry out,
returns a `SourceSnapshot` (devices, networks, clients, leases, firewall rules, port
forwards, and the parts it could not read) and carries out only the actions it
declares. Errors are one of a fixed set of problems (`unreachable`, `sign_in`,
`permission`, `certificate`, `answer`), so that no answer carries a device's own error
text. A new kind adds a module under `opstend/network/sources/`, an entry in
`registry.types()` with its fields, hand-written answers from the official
documentation under `tests/data/network/`, answers recorded from a real system (with
addresses, MAC addresses and names replaced by documentation values) under
`tests/data/network/recorded/` and a row in
[interfaces](reference/interfaces.md#network-sources).

## Not built

Changing devices through SNMP, OPNsense, OpenWrt or MikroTik (these read only);
changing the VLANs of a switch port; adding firewall rules from OpsTend, except on a
UniFi gateway, a Proxmox system and as blocks on a Linux router; SNMP traps and notifications from network devices.
