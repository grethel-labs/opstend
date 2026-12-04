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
| **UniFi** | the controller's private API (a deviation, see [interfaces](reference/interfaces.md#out-of-opstend)) | devices, ports with LLDP and PoE, clients, networks, firewall rules | restart a device, install firmware, restart PoE on a port, assign a port profile, block a client | against recorded answers; changes never tried on real UniFi hardware |
| **SNMP** (any managed switch or router) | SNMP v3 or v2c: IF-MIB, BRIDGE-MIB, Q-BRIDGE-MIB, LLDP-MIB, ENTITY-MIB, IP-MIB | devices, ports with VLANs and errors, LLDP neighbours, clients (learned MAC addresses and ARP), VLANs | nothing | against an SNMP agent (snmpsim) answering from a walk written from the MIBs |
| **OPNsense** | the OPNsense REST API with a key and secret | the firewall with its interfaces, networks and VLANs, clients (ARP, NDP), DHCP leases (Kea or Dnsmasq), filter rules, port forwards | nothing | against answers written from the OPNsense 26.7 documentation |
| **OpenWrt** | ubus over HTTP (rpcd JSON-RPC, as LuCI uses it) | the router with its ports and bridge VLANs, networks, DHCP leases, known hosts, wireless clients with their signal | nothing | against answers written from the OpenWrt 24.10 documentation |
| **MikroTik** (RouterOS v7) | the RouterOS REST API | the device with ports, bridge VLANs and native VLANs, LLDP/CDP/MNDP neighbours, networks, clients (bridge hosts, ARP, wireless), DHCP leases, forward-chain filter rules, port forwards | nothing | against answers written from the RouterOS 7 documentation |
| **Linux router** | iproute2 JSON, the dnsmasq lease file, nftables | interfaces with addresses and VLAN ids, DHCP clients, OpsTend's own rules | block traffic from one network to another, allow it again | in the lab on a Debian 13 machine routing between two VLANs |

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

**In the configuration file** (`integrations.network`, secrets in files of mode 0600):

```yaml
integrations:
  network:
    - type: unifi
      name: Home
      url: https://192.0.2.1
      username: opstend
      password_file: /etc/opstend/secrets/unifi-home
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

- **UniFi:** a local account with the role your features need (view-only for reading).
- **SNMP:** an SNMPv3 user with authentication and encryption and a read-only view of
  the MIBs above. SNMP v2c works too; its community travels in plain text, so use it
  only in a network you trust.
- **OPNsense:** a user with an API key whose privileges allow only the pages read
  (*Diagnostics: ARP Table*, *Diagnostics: NDP Table*, *Interfaces: Overview*,
  *Interfaces: VLAN*, *Firewall: Aliases*, *Firewall: Rules*, *Firewall: NAT: Port
  Forward*, *Services: Kea DHCP* or *Dnsmasq*, *Status: System*).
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

## Earlier names

Before network sources, UniFi was set up under `integrations.unifi` and its actions were called
`unifi.*`. Both still work: entries under `integrations.unifi` are read as network
sources of type `unifi` (the log and the **Sources** tab say so), and jobs, policies and
programs that name `unifi.device_restart` and the like run `network.device_restart`.
`GET /api/network/modules` answers like `GET /api/network/sources` and carries a
`Deprecation` header ([compatibility](compatibility.md)).

## For developers

The contract is `opstend.network.sources.NetworkSource`: a source has an `id`, a `type`,
a `name` and a `site`, declares what it `reads` and which `actions` it can carry out,
returns a `SourceSnapshot` (devices, networks, clients, leases, firewall rules, port
forwards, and the parts it could not read) and carries out only the actions it
declares. Errors are one of a fixed set of problems (`unreachable`, `sign_in`,
`permission`, `certificate`, `answer`), so that no answer carries a device's own error
text. A new kind adds a module under `opstend/network/sources/`, an entry in
`registry.types()` with its fields, hand-written answers from the official
documentation under `tests/data/network/` and a row in
[interfaces](reference/interfaces.md#network-sources).

## Not built

Changing devices through SNMP, OPNsense, OpenWrt or MikroTik (these read only);
changing the VLANs of a switch port and adding firewall rules from OpsTend, except
blocks on a Linux router; UniFi through Ubiquiti's official Network API, which does not
offer firewall rules and port profiles; SNMP traps and notifications from network
devices.
