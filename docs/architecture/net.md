# Network

## 1. Purpose

Every application has its own fixed address and name, independent of container and server.
One entry, the *Publication*, says who may reach what from where; all it needs is created and removed with it.
It runs without the control plane, and a change that locks people out undoes itself.

Related: [devices.md](devices.md), [identity.md](identity.md), [secrets.md](secrets.md), [patterns.md](patterns.md).

## 2. Objects

Module `net`. Status comes only from receipts and measurements, as `Known | Unknown`.

| Kind | Desired fields | Status fields | Lifetime |
| --- | --- | --- | --- |
| `Service` | `target: application / machine / node / address`, `site`, `ports[]{name, number, protocol}`, `pool: home / fleet`, `placement: behind_node / direct / shared`, `caller: preserve / proxy_v2 / hidden` | `ipv4`, `ipv6`, `carrier`, `epoch`, `audience: none / check / all`, `reach[]` | outlives the application; the address rests 30 days after final deletion |
| `Gateway` | `site`, `side: outer / inner`, `nodes[]` (1 or 2), `listeners[]`, `driver` | `config_digest`, `certificates[]{issuer, not_after}`, `errors[]` | until removed |
| `Publication` | see 2.1 | `state`, `parts[]`, `waits_for`, `reach`, `bypasses[]`, `still_served_by[]`, `requests` (count per 5 minutes) | until removed; can be published again after withdrawal |
| `Network` | `site`, `vlan`, `subnets[]`, `kind: lan / internal / tunnel / remote_access`, `zone`, `pool{range, exclude[]}`, `ownership` | `carriers[]{system, ref}`, `free`, `conflicts[]` | while a source reports it or OpsTend owns it |
| `NetRule` | derived from an `Opening`, never typed: `opening` or `tier: protect / default`, `from`, `to`, `ports[]`, `until` | per enforcer `effective / missing / unsupported`, `last_used`, `denied` | that of its `Opening` |
| `VpnPeer` | `kind: node / person_device / foreign`, `public_key`, `ends_at` (node), `hub_order[]`, `dials: auto / peer / hub`, `access: fleet / home`, `targets[]` (services), `person`, `expires` | `last_handshake`, `via`, `psk_age`, `revoked_at` | revoked peers stay on the revocation list |

**Addresses.** A `Service` has one IPv4 and one IPv6. IPv4 comes from `home` (a free range outside DHCP) or `fleet` (a private network). IPv6 comes from a private prefix, one /64 per site, and enters DNS only where measured as reachable. At another site both change; only the name stays.
`shared` (node address and port) is the fallback. `direct` (own card in the home network, for device discovery) bypasses the forwarding and is a large opening.

### 2.1 Publication

| Field | Values |
| --- | --- |
| `name` or `port` | full host name in lower case without `*`, or public port and protocol |
| `service`, `service_port` | target |
| `circles[]` | `home`, `vpn`, `internet` |
| `sign_in` | `required` (default) or `none` with a reason |
| `allowed_from[]` | address ranges; empty means everyone in the circle |
| `paths[]` | `{prefix, rule: blocked / sign_in / open, groups[]}`; `groups[]` narrows `sign_in` for everything below; the package proposes closed paths |
| `issuer` | `public`, `internal`, `own_acme{url}` |
| `tls` | `end_at_outer` (default) or `pass_through` (ends at the inner gateway) (unproven) |
| `target_check` | `public_ca`, `own_ca`, `exact{fingerprint}`, `none` with a reason |
| `limits` | upload 1 GB, request head 10 s, idle 5 min, new connections per sender |

Who may enter is the `AppAccess` of the target ([identity.md](identity.md)); all groups follow from it.

States:

```
draft → checking → building → verifying → published ⇄ suspended
            ↘ waits_for(person | part)           ↘ withdrawing → withdrawn → (draft | removed)
```

`suspended`: closed by the system, back with one click. `withdrawn`: closed by a person, needs a new approval. `waits_for` carries an instruction.
`parts[]` holds `{kind: name_inner / name_outer / certificate / route_inner / route_outer / sign_in / vpn_target / rule_source / rule_target, where, mark, users[], state}`. A part is recorded **before** it is created.

## 3. Ports

### 3.1 What the area needs

| Port and function | Input → output | Errors |
| --- | --- | --- |
| `NodeNet::capability` | `node` → per feature `{ok, reason, remedy}` | `unavailable` |
| `NodeNet::read` | `node, document` → `Observation<Document>` as the kernel reports it | `unavailable`, `timeout` |
| `NodeNet::plan` | `document, epoch` → `NetPlan{diff, digest, cuts_management}` | `invalid`, `unsupported`, `too_old` |
| `NodeNet::apply` | `plan, confirm_within, permits[]` → `Receipt` | `conflict/changed_since_plan`, `conflict/stale_epoch`, `needs_approval`, `denied/would_lock_out` |
| `NodeNet::confirm` | `receipt`, over a **new** connection → `Receipt` | `gone` (already taken back) |
| `NodeNet::measure` | `Probe{from, to, port, question}` → `Observation<Reach>` | `unsupported`, `timeout` |
| `Names::*`, `Certs::obtain`, `SignIn::ensure_guard`, `ensure_client` | [identity.md](identity.md) 3 | there |
| `access_of(target)` ([identity.md](identity.md) 3.4) | → `AppAccess[]` | `not_found` |
| `permit(opening)` ([security.md](security.md) 3.2) | → `LedgerPermit` | `needs_approval`, `gone` |
| `Endpoint::of(instance)` | → `{node, internal_address, ports[]}` | `not_found`, `unavailable` |
| `Device::*` | [devices.md](devices.md) 3 | there |

Documents held by each node, always whole, with epoch: `addresses`, `forwarding`, `filter`, `tunnel`, `gateway`. The last confirmed version is loaded before any application starts.

### 3.2 What the area offers

| Function | Input → output | Errors |
| --- | --- | --- |
| `reserve_service` | `target, site, ports` → `Service` | `conflict/address_in_use`, `unavailable/exhausted` |
| `prepare` | `service, node` → `Receipt`: documents ready, address not carried | `unavailable` |
| `close` | `service, node` → `Receipt`: audience `none`, address let go | `unavailable` |
| `switch` | `service, node, epoch` → `Receipt` naming service, address, epoch; audience `check` | `conflict/stale_epoch`, `conflict/address_in_use` |
| `open` | `service, epoch` → the same; audience `all` | `conflict/stale_epoch` |
| `clean_up` | `service, node` → `Receipt` | `unavailable` |
| `plan_publication` | `Publication` → preview: parts, obstacles, bypasses, risk | `invalid`, `conflict/name_taken`, `denied/bypasses_sign_in` |
| `who_reaches(target)`, `where_may(source)` | → ways with reason, enforcers, last use | `not_found` |
| `trace_path(from, to, port)` | → `Path` (4.7) | `not_found` |
| `reach_change(change)` | → who gains, who loses, `cuts_management: yes / no / unknown` | `invalid` |
| `may_go_down(target, duration)` | as in [kernel.md](kernel.md) 3.2 | – |

Events: `net.service.moved`, `net.reach.changed`, `net.rule.not_effective`, `net.bypass.found`, `net.publication.withdrawn`, `net.change.reverted`.

## 4. Flows

| Operation | Repeat | Turning point | Way back |
| --- | --- | --- | --- |
| Move address | `safe` | `open` | old carrier, until `open` |
| Publish | `read_first` | none; it opens last | withdraw |
| Withdraw | `safe` | none | publish again, with approval |
| Change node network | `safe` | `confirm` | timer on the node |
| Switch on a firewall | `safe` | `confirm` | timer on the node |
| Move the VPN hub | `read_first` | all peers see it | old hub, until then |
| Add person device | `never` (QR code is shown once) | none | revoke |
| Rotate pre-shared keys | `read_first` | both ends confirmed | old key until then |

### 4.1 Forwarding and move

The node that carries the address maps `address · protocol · port` to the current instance. The rest is dropped. Applications send from their own fixed address. This also holds on a bridge that filters, and for callers of the same network.

Steps and epoch are those of the common flow ([flow.md](flow.md) 4.1). `switch` asks with ARP or ND whether the address is free (a ping is not enough), carries and announces it. Open connections break once.

### 4.2 Gateways

| | Outer | Inner |
| --- | --- | --- |
| Where | node with ledger role `outer`: a rented server (preferred) or an own VM | one or two nodes per site |
| Serves | only names with circle `internet` | every web name of the site |

One certificate per name, no wildcard. Driver: Caddy, also as an own image ([options.md](options.md) 4); an existing reverse proxy gets the list of routes and closed paths. Both gateways apply the same rules.
The agent builds the gateway configuration from ledger entries. Where a target is, it believes only two sources:

- target on our node: the carrier's receipt of `switch` or `open`, signed with its node key, for this service and epoch;
- `target: address`: address, port and `target_check` from the signed entry itself. Our last node before the device checks them too.

**Moving or updating a gateway** is the common flow, with configuration, certificates and rules in place before `switch`. A silent node does not stop the others; one that left the fleet is dropped from `parts[]`.

Access log: 20 MB per file, 5 files, 30 days. Missing security headers are added; `Strict-Transport-Security` only after a public certificate was seen working.

What may run on the outer node and what it must never hold: [security.md](security.md) 4.4.

**Signing name.** Ledger entries and once-proofs are signed only on `sign.<zone>`, an inner name. It has no public record, and the outer gateway neither serves it nor gets its certificate. OpsTend's page itself can be published: [api.md](api.md) 4.2.

Ports never forwarded raw: 22, 80, 443, the control plane port, the VPN port. Other administration ports open to all need an explicit choice.

### 4.3 Publish

1. `checking` (reads only): name, records, ports, sign-in kind, other ways to the application.
2. Approval. Circle `internet` is always serious: a person signs a ledger entry `opening` with name, target, port, sign-in, groups, paths, places, reason, end; for `target: address` also address and `target_check`.
3. `rule_target`, `rule_source` and `vpn_target`: exactly gateway → service and port.
4. `sign_in`: guard at the gateway and, if the application can do it, a client.
5. `route_inner`, `route_outer` with audience `check`: everybody else gets 503.
6. `name_outer`, `certificate`, `name_inner`.
7. `verifying`: from another place, or with one server from that one, through the gateway to the **target**; a 502 or sign-in page proves nothing.
8. Audience `all` → `published`. Otherwise: "not checked from outside".

A new group in the `AppAccess` of an internet publication needs a new signature; a new person in a group does not.

### 4.4 Withdraw

Closing wins over every other order and needs no approval. Order: target rule → gateway route → VPN target → sign-in guard → names → certificate → ledger `close` if a person withdrew.
So the way is shut even if a gateway is silent; it stays in `still_served_by[]`, and the state `withdrawing`, until it confirmed. Parts with other `users[]` only lose this one.

### 4.5 VPN between sites

- WireGuard in the kernel. Sites meet at a hub, by default the outer rented server. After a failure a rule may move it to the next of `hub_order[]`.
- **An outer hub only forwards.** Every tunnel, of sites and of people, ends at a node at home (`ends_at`): the other side holds that node's public key and the hub's name and port as endpoint. The hub passes on UDP packets and can neither read them nor speak for a device (unproven behind a router without forwarding). Without a server at home the tunnel ends at the rented one, and the page says so.
- `ends_at` accepts from each key only its own address, towards its `targets[]`. `access: home` is a large opening.
- Each pair has a pre-shared key, renewed daily over the hybrid post-quantum channel; a person's device keeps its own.
- People: one QR code per device for the ordinary WireGuard app, and a ledger entry `device`.
- Selectable: an existing WireGuard server, a mesh VPN or NetBird, checked in both directions first. What arrives there counts as "from the hub".

**Way to the control plane.** The agent uses TLS directly or through its host, never the tunnel. If neither side can be reached, both dial the outer node, whose agent joins the two connections of ledger nodes and passes the bytes unread; TLS and signatures stay end to end.

**New address of a server.** An agent looks for its controllers at the last known addresses, then as in [agent.md](agent.md) 4.9. Names and rules follow; a new home range needs the entry `site`.

### 4.6 Changes that undo themselves

`reach_change` computes the management way before every change. The node starts a timer on disk (default 5 min), applies, and waits for `confirm`. Without it, or after a reboot, the last confirmed document returns. Devices: [devices.md](devices.md) 4.2.

**Switching on a firewall:** the preview lists who keeps access: people of the last 30 days, guests, container DNS, node services, management networks. A signed-in person confirms (3 to 30 min, default 10; no token, no AI), or a measurement (5 min). Dropping a way in use is a reason to go back. In ufw and firewalld, OpsTend touches only its marked entries.

### 4.7 "Why can I not reach it?"

`Path{result: yes / no / unknown, stations[]}`; each station is `{name, verdict: passes / stops / unknown, reason, remedy, source, at}`.
Order: sender → its envelope and node filter → name → network and VLAN → router and zone → outer gateway → VPN → inner gateway → sign-in and group → target filter → forwarding → application port.
`yes` needs a fresh measurement. `no` names the first station that stops and the narrowest change that helps.
Measurements never come from the same server; with `allowed_from`, a permitted place asks. UDP needs a known question or traffic both ways.

### 4.8 Ways out and into the own house

Default: nothing. One egress proxy per node leads to named internet hosts. It checks the name, refuses private addresses **after** resolving, and logs where each application went and what was refused. The whole home network or internet is a large opening. Where needed, an application reaches the inner gateway for exactly one name, such as sign-in; others get 421.

## 5. Invariants

| # | Statement |
| --- | --- |
| NET-1 | At most one node with a valid run right carries the address of a `Service`; a carrier with an older epoch lets go as soon as it learns of a higher one. |
| NET-2 | A move within one network changes neither name, address nor port. |
| NET-3 (security) | No node accepts a way from an `outer` node without a matching ledger entry; gateway node and target node check it independently; where the target has no agent, the last node before it does. |
| NET-4 (security) | If sign-in is required, no way goes around it, unless a person chose so knowingly. |
| NET-5 (security) | If the sign-in service is silent, the name answers 503. |
| NET-6 (security) | `allowed_from` is accepted only where the real sender is provably seen; otherwise the way stays closed. |
| NET-7 | Removing a publication removes exactly its parts. |
| NET-8 (security) | After withdrawal the target refuses, even if a gateway is silent. |
| NET-9 | An unconfirmed change is gone after its timer and after a reboot. |
| NET-10 (security) | A rule an enforcer cannot hold is never shown as effective. |
| NET-11 | Every chain accepts replies before a drop. |
| NET-12 (security) | A node accepts from an envelope only its own sender address, in IPv4 and IPv6. |
| NET-13 | After a reboot, forwarding, rules, tunnel and gateways work without the control plane. |
| NET-14 | After every change and agent update, rules and forwarding switches are compared with the kernel. |
| NET-15 (security) | Every opening to the internet has a person's signature; no rule, token, link or AI can do it. |
| NET-16 (security) | A gateway sends only to addresses signed by their carrier or a person. |
| NET-17 (security) | `sign.<zone>` is neither served nor certified at an outer gateway, and a signature made on another name is refused. |
| NET-18 (security) | An outer hub or relay sees only encrypted bytes and cannot send in the name of a device or node. |
| NET-19 | New addresses for all servers need no new joining. |
| NET-20 | After a move of a gateway every name that answered before answers again, down to the application; otherwise the order goes back. |

**Without the control plane** only the floating address of the inner gateway and the name service change nodes (VRRP between two named nodes).

## 6. Patterns

P1, P2, P3, P4, P5, P6 (`LedgerPermit`, `StopProof`), P8, P11, P13, P16, P17.

## 7. Test cases

| Level | Case |
| --- | --- |
| 2 | no derived rule without an opening; `reach_change` and `trace_path` agree with the rules |
| 3 | every flow of 4, stopped at each step: no orphaned part, never two carriers |
| 4 | old agent with new documents and the reverse |
| 5 | same suite on nftables, ufw, firewalld, Proxmox firewall: TCP, UDP, IPv4, IPv6, container DNS |
| 6 | gateway moved there and back with two names, one node silent, one removed; split network with two inner gateways; late old leader with a lower epoch |
| 7 | address on a filtering bridge, called from its own network; address held by a machine that answers only ARP; sender visible; HTTP upgrade, upload limit |
| 8 | lock yourself out; reboot during the timer; lose hub, site; two sites behind routers without forwarding; new router with another range |
| 9 | publish and withdraw on a phone; waiting DNS step |
| 10 | forged control plane: no sign-in, other group, wider home range, added peer, name pointed at the router's own page: refused at gateway **and** target |
| 10 | taken-over outer node: sends as a phone and as a node, changes the published page to harvest a signature, reads the relay |
| 10 | encoded and traversing paths (`/%61dmin`, `/x/../admin`, `/;x/admin`) hit the closed path rule; a person outside the groups of a path |
| 11 | 50 publications on a 1 GB node |
| 12 | Zorec explains a broken path, prepares, never opens |
| 13 | built-in errors: target forgotten on withdraw, timer not persisted, reply rule after the drop, hub decrypts |

## 8. Phase

| Phase | Content |
| --- | --- |
| N1 | `Service` with fixed address, forwarding, filter on one Debian node; timer with `confirm` |
| N2 | moving addresses, finding nodes again; agents reach a controller directly |
| N3 | Proxmox, Red Hat, SUSE, Alpine, Arch; LXC and VM behind the forwarding; joining connections at the outer node |
| N4 | `Publication`, both gateways, VPN with hub, person devices, name service switch, path check, egress proxy |
| N5 | ledger enforced at gateway and target; probe in the envelope; automatic closing on an exploited vulnerability |
| N6 | map, pages, Zorec |

## 9. Limits

- The fixed address beside ufw, firewalld and the Proxmox firewall is (unproven); the fallback is `shared`.
- With `tls: end_at_outer` the provider of the rented server can read and change published traffic, including sign-ins; the preview says so. Once proven, `pass_through` is the default for sign-in and OpsTend's page.
- A taken-over control plane can join a permitted group and pass the sign-in.
- If the rented server is down, nothing is reachable from outside. Its provider sees who connects when, and can block it. Overload attacks are not handled.
