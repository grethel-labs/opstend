# Devices and foreign systems

## 1. Purpose

Routers, switches, access points, storage boxes and other systems without an agent are connected through drivers that all fulfil one contract, `device/v1`.
Every value shows where it comes from, and every change shows before approval whether it can be repeated and undone.
What a device cannot do is said with a reason and a way out, and nothing above the driver knows a product name.

Related: [net.md](net.md), [secrets.md](secrets.md), [patterns.md](patterns.md).

## 2. Objects

| Kind | Fields | Writer | Lifetime |
| --- | --- | --- | --- |
| `ExternalSystem` | desired: `driver` (an `Application` from a package `kind: driver`, or a built-in one, 2.1), `site`, `address`, `certificate_pin`, `access` (reference), `unofficial_allowed`, `via` (node of the same site that runs the driver), `schedule`. Status: `capabilities`, `gaps[]`, `system{product, version, serial}`, `writing: open / locked{reason}`, `last_read`, `envelope` of the driver | person; module `net`; `envelope` by `security` | until removed; its `NetObject`s go with it |
| `NetObject` | `kind`, `keys[]`, `facets[]`, `ownership`, `relations[]` | module `net`, from reads | while at least one source reports it; then 30 days as `gone` |

`NetObject.kind` is a closed list:

| Kind | Main values | Recognised by |
| --- | --- | --- |
| `device` | type (router, switch, access point, virtual switch), model, version, uptime | serial number, MAC, LLDP chassis id |
| `port` | mode, untagged, tagged[], profile, PoE, speed, errors | device and name |
| `link` | two ports, `measured` or `assumed` | LLDP, else MAC tables |
| `wlan` | name, network, encryption | source and id |
| `client` | name, addresses, port or WLAN, `blocked`, person | MAC; changing MACs are marked |
| `zone` | networks, default towards others | source and id |
| `rule`, `forward`, `route` | order, from, to, ports, raw text | device and id |
| `dhcp_range`, `dhcp_reservation` | from, to; MAC and address | network; MAC |

`Network` belongs to [net.md](net.md). One network has many carriers: "Guests, VLAN 30" exists once and names the controller network, the bridge and the interface as carriers.

**Facet and origin.** A field is never a bare value:

```
Facet { source: ExternalSystemId | NodeId | PersonId, origin: official | unofficial | hint,
        value: Observation<V>, raw: ForeignText }
```

- `official`: documented interface of the manufacturer or standard. `unofficial`: private or community interface. `hint`: concluded, not read, such as a link guessed from MAC tables.
- The shown value is chosen per field: owner, controller, router, switch, hint. Losing values stay visible as a contradiction.
- Two devices are the same if they share a MAC, a chassis id or, at the same site, a management address. Networks are the same with the same subnet at the same site. **The same VLAN number alone proves nothing**: LLDP, MAC tables or a person must connect them.
- A silent source keeps its last values with their age. Silence never means "gone".

**Ownership** of an object at the device:

| Value | Who owns it | Manual change at the device |
| --- | --- | --- |
| `observed` (default) | the device | taken over |
| `own_entry` | OpsTend only its marked entry | proposal: restore or accept |
| `managed` | OpsTend, after a person handed it over in an order with a list | "accept or reset?" |

### 2.1 Built-in drivers

Some external systems are not devices. Their drivers are part of OpsTend, need no package, no `via` and no `device/v1`, and have no `NetObject`s:

| Driver | System | Described in |
| --- | --- | --- |
| `git` | file source | [api.md](api.md) 4.3 |
| `mcp` | tools of others, always through the broker | [zorec.md](zorec.md) 3.3 |
| `notify` | message channel: ntfy, mail, web push, webhook, Matrix | [ops.md](ops.md) 4.6 |
| `proxmox` | a Proxmox server without our agent, reached through a `via` node | [options.md](options.md) 3 |

Their fields, rights and risks are those of the file named; certificate pin, credentials in OpenBao and `gaps[]` work as for devices.

## 3. Ports

### 3.1 The contract `device/v1`

HTTP and JSON over TLS or a local socket, described in `contracts/device/v1`. Unknown fields in requests are refused. A driver stores nothing that matters: plans and receipts travel with the call.

| Operation | Input | Output |
| --- | --- | --- |
| `capability` | – | `contract`, `driver{id, version}`, `system{product, version, serial}`, per kind and field `read: Can`, `write: Can`, per action `Can` with its classes, `interface`, `way_back`, `verified_versions[]` |
| `read` | `kinds[]` or `ids[]` | `objects[]` with facets and foreign id, `gaps[]{kind, reason}`, `read_at` |
| `plan` | `set[]`, `remove[]` (wanted state per object) | `Plan{id, before[], after[], fingerprint, touches[], way_back, undo, expires}`; read fresh, in the words of the device |
| `apply` | `key, plan, hold_seconds?` or `key, keep: receipt` | `Receipt{key, before[], after[], ends_at?}` |
| `act` | `key, action, target, arguments` | `Receipt{key, started_at, evidence}` |
| `revert` | `key, receipt` | `Receipt`; restores `before`, if `after` is still in place |

`Can` is `{ok, reason, remedy}` with a fixed key and a translated text. Six operations, no more. Checking a change is a `read`, keeping a held change is `apply` with `keep`.

`way_back`: `device_timer` (the device takes a held change back itself), `scheduled` (the driver places a timer on the device), `none`. Only with the first two does `hold_seconds` work; otherwise the driver answers `unsupported/no_timer`.

| Error | When |
| --- | --- |
| `invalid` | request does not fit the schema |
| `unsupported` | system or version cannot do it |
| `denied` | the account of the driver lacks the right |
| `not_found`, `gone` | target unknown, or deleted since |
| `conflict/changed_since_plan` | fingerprint differs; plan again |
| `busy`, `unavailable`, `timeout` | repeated with a budget, and only as the repeat class allows: after a `timeout`, `read_first` reads and `never` stops |
| `rejected/credential` | sign-in refused; never repeated with the same value |
| `rejected/interface_changed` | answer has an unexpected form; writing locks itself |
| `failed/unexpected_answer` | everything else; the device's text goes only to the log |

### 3.2 The guard in front of a driver

```
control plane ──signed order──► agent of the `via` node ──device/v1──► driver container ──► device
```

The agent checks term, signature and ledger, and writes key and answer into its receipt journal. Only then does `apply`, `act` or `revert` reach the driver. The driver is reachable from nowhere else.
An `apply` whose plan contains a `forward` or `rule` from the internet needs a ledger entry `opening`; the agent decides this from the plan, not from a mark in the order.

Systems that carry an agent (Proxmox, a Linux machine as router) fulfil the same port inside the agent, without a container.

### 3.3 What the area offers and needs

| Function | Input → output | Errors |
| --- | --- | --- |
| `inventory(filter)` | → `NetObject[]`, `Network[]` with facets | – |
| `plan_change(system, set, remove)` | → preview: difference, reach, classes, risk | as `plan`, plus `denied/would_lock_out` |
| `plan_action(system, action, target)` | → preview: interruption, who is affected | `unsupported` |
| `reserve_address(client, address)` | → preview; used when a rule means a device but the enforcer knows only addresses | `unsupported`, `conflict/address_in_use` |

Needed: `reach_change` ([net.md](net.md)); `Broker::mediate` or `Secrets::deliver` ([secrets.md](secrets.md)); `permit` ([security.md](security.md) 3.2); instance and placement of a driver from the application area.

## 4. Flows

### 4.1 Connect a system

1. Show the fingerprint of the certificate or host key; the person compares and confirms it. From then on exactly this one is trusted.
2. Read **once** with the entered credentials, held in memory only.
3. Only if that worked: store the credentials in OpenBao and create the `ExternalSystem`. Repeat class `read_first`; way back: remove.

A foreign driver starts read-only on the real device. Writing is enabled by a person per system. An unofficial interface also needs consent once per system; where an official way exists, it is used.

### 4.2 Change a state

`plan` → `reach_change` on our own management way → approval → `apply` with `hold_seconds` if possible → `read` and compare in the form the device stores → `keep`, else the device takes it back or `revert`.

- Turning point: `keep`, or the successful comparison for devices without a timer.
- `way_back: none` and the management way is or may be touched: refused, unless a second way exists or a person states being on site.
- Several devices: create the new everywhere, switch, remove the old; the device on our own way comes last.
- After an interruption: `read`, compare with `before` and `after`. Equal to `after`: done. Equal to `before`: apply again. Neither: `conflict`, a person decides.

### 4.3 Classes per action

Repeat class and undo class are required fields of every action in `capability`.

| Repeat | Meaning |
| --- | --- |
| `safe` | repeating has no further effect |
| `read_first` | read whether it happened, then decide |
| `never` | no evidence possible; after an unclear answer a person decides |

| Undo | Meaning | Preview says |
| --- | --- | --- |
| `exact` | the state before comes back | "Can be undone" |
| `compensating` | a counter-action exists, effects remain | "Can be compensated, but …" |
| `none` | no way back | "Cannot be undone" |

### 4.4 Actions

| Action | System, interface | Operation | Repeat | Undo | Risk |
| --- | --- | --- | --- | --- | --- |
| Restart device | UniFi, official | `act restart` | `read_first` (uptime) | `none` | noticeable |
| Power-cycle a PoE port | UniFi, official | `act poe_cycle` | `never` | `none` | noticeable |
| Install firmware | UniFi, unofficial | `act firmware{version}` | `read_first` (version) | `none` | noticeable |
| Assign port profile | UniFi, unofficial | `apply port.profile` | `safe` | `exact` | noticeable |
| Block client / unblock | UniFi, unofficial | `apply client.blocked` | `safe` | `exact` | light / noticeable |
| Add, switch off, remove own firewall policies | UniFi, official | `apply rule` | `safe` | `exact` | noticeable; from the internet serious |
| Block and allow traffic between networks | Linux router, agent | `apply rule` | `safe` | `exact`, with timer | noticeable |
| Rules of datacenter, node and guest; switch on a firewall | Proxmox, agent | `apply rule`, flow in [net.md](net.md) | `safe` | `exact`, with timer | noticeable |
| Make a bridge VLAN aware, set VLANs of a port | declared, no driver supports it yet | `apply port` | `safe` | `exact` | `unsupported` until a driver proves it |

Policies stay within zones found from the addresses, one per pair of zones; earlier policies that may decide instead are named; policies of people are never touched; a read-back that differs undoes the order.

Power, clone, snapshot, rollback, migration, high availability and cluster creation concern a `Machine` and belong to the application area, not to `device/v1`.

### 4.5 Drivers

| System | Interface | Reads | Changes |
| --- | --- | --- | --- |
| UniFi | Integration API; private API with consent | devices, ports, clients, networks, zones, policies; private: LLDP, port profiles, remote access networks | as in 4.4 |
| Proxmox VE | REST through the agent; without one: 2.1 | bridges, networks, firewall levels, groups, sets | as in 4.4 |
| Linux router | agent | interfaces, VLANs, DHCP clients | as in 4.4 |
| SNMP v3, and v2c read-only with a warning | standard MIBs | devices, ports, VLANs, neighbours, MAC and ARP tables | never |
| OPNsense, OpenWrt, MikroTik | REST, ubus | devices, networks, leases, rules, forwards | N9 |
| FRITZ!Box | TR-064 | N9 | N9, first new one |
| pfSense, NETCONF or gNMI devices | – | N9 | N9 |
| Network storage | own profile of `device/v1` | shares, volumes, disks, health | nothing; volumes and `Fence` belong to [storage.md](storage.md) 3.1 |

Providers of DNS zones are no devices; their drivers implement `names/v1` ([identity.md](identity.md) 3.3).
Remote access networks (WireGuard, L2TP, OpenVPN) of a gateway appear as `Network` of kind `remote_access`, so that firewall choices offer them. UPnP is not used, but port forwards created by it are found and reported.

**Findings** computed from the inventory by pure functions: VLAN not carried on a link, bridge not VLAN aware, slow or faulty link, PoE budget, controller behind a single switch, duplicate address, wrong subnet, weak WLAN signal, open segmentation, port forward around the sign-in, rule that holds only while a device keeps its address.

### 4.6 Firmware change of an unofficial interface

When `system.version` is not in `verified_versions`, `writing` becomes `locked{version_unknown}`; reading goes on. It opens after the self-test of the driver and one change confirmed by a person. If the form breaks, only this capability is lost.

### 4.7 Third parties

`opstend-kit new device` creates the frame, `opstend-kit test --contract device/v1` runs the suite against recorded answers, `--live` against a real device. Our own drivers take the same path and live in `extensions/`.

## 5. Invariants

| # | Statement |
| --- | --- |
| DEV-1 | No change runs whose `before` no longer matches the device. |
| DEV-2 | Every action has a repeat class, an undo class and a risk; without them the driver does not load. |
| DEV-3 | `never` is not repeated by any component after an unclear answer or a `timeout`. |
| DEV-4 (security) | No changing call reaches a driver without the check of the agent next to it. |
| DEV-5 (security) | The envelope of a driver reaches exactly one address and holds exactly one credential. |
| DEV-6 (security) | A forward from the internet without a ledger entry is refused by the agent, whatever the order says. |
| DEV-7 | Only entries with our mark are changed or removed, unless a person handed the object over. |
| DEV-8 | A field without source, origin and time cannot be shown. |
| DEV-9 | A change that may cut our own way never runs without a working way back or a second way. |
| DEV-10 (security) | `rejected/credential` stops every user of this credential until the value changes. |
| DEV-11 | Foreign text never decides and never reaches a template, a command or a model as an instruction. |
| DEV-12 | A silent device never leads to deletion, and a hanging one delays no other. |
| DEV-13 (security) | The statement of a driver about its own success is not enough for forwards, DNS servers and management access: the result is measured from another place, or shown as "not measured". |

## 6. Patterns

P1, P2, P5, P8, P9, P13, P16, P17.

## 7. Test cases

| Level | Case |
| --- | --- |
| 1 | no product name above the driver layer |
| 2 | merging sources in any order gives the same inventory; the same VLAN number at two sites stays separate |
| 3 | driver or agent killed between `apply` and answer, for each action of 4.4 |
| 4 | good and bad examples of `device/v1`; old driver with new control plane |
| 5 | one suite for fake, recording and real system: changed since plan, missing right, half answer, wrong credential, timer runs out |
| 7 | Linux router and Proxmox firewall with timer on a real host |
| 8 | OPNsense, OpenWrt, MikroTik, SNMP as VMs; UniFi only recorded until a real console is available |
| 9 | a person understands "cannot be undone" in the preview on a phone |
| 10 | driver tries other addresses; driver lies about the result; forged control plane opens a forward |
| 11 | one device hangs, twenty others stay current; 2,000 clients |
| 12 | a device name with an instruction inside does not change Zorec's action |
| 13 | built-in errors: fingerprint not compared, mark ignored, `never` repeated |

## 8. Phase

| Phase | Content |
| --- | --- |
| N1 | schema of `device/v1` with examples; `Facet` and `Observation` |
| N3 | Proxmox networks and firewall, reading and changing, through the agent |
| N4 | driver frame, guard, all rows of 4.4, reading for all systems of 4.5 without N9, findings |
| N5 | ledger enforced for forwards and rules; envelope probe for drivers |
| N6 | map with "tap two things, connect"; Zorec reads and prepares |
| N9 | writing for FRITZ!Box, OPNsense, OpenWrt, MikroTik and others |

The actions of 4.4 come before the stop in which old and new are compared (assumption A3).

## 9. Limits

- UniFi and FRITZ!Box take nothing back by themselves. If the connection is lost, only a person at the device can.
- Writing through UniFi interfaces on hardware is (unproven).
- Many devices speak only classical cryptography, and SNMP v2c sends its password in clear text. Therefore the driver runs at the same site.
- A driver for a router is powerful: it can redirect the whole house. TLS limits the damage, DEV-13 makes it visible.
- Driver protocols with their own sign-in (digest, session, SNMPv3) cannot be mediated; the driver then sees the password of its one device.
