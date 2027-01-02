# Architecture of OpsTend 2.0

OpsTend runs a fleet of own and rented servers: it installs, updates, moves, backs up and protects applications, and a person always sees what happens and why.
These files are the build specification. They describe what the finished system **is**; the phase table of each file says when a part arrives.
Managed are Linux servers and Proxmox. Windows and macOS only need a browser.

## Reading order

1. [kernel.md](kernel.md), [flow.md](flow.md), [agent.md](agent.md): how anything changes at all; then [contracts.md](contracts.md), [formats.md](formats.md) and [ledger.md](ledger.md): its types, its bytes, and what a person signs
2. [patterns.md](patterns.md), [conventions.md](conventions.md), [enforcement.md](enforcement.md), [repo.md](repo.md): how we build it
3. The file of your area, then the files linked under its purpose

## Who decides what

If two files disagree, the file in this table is right, and the other one is a bug. For a type that is [contracts.md](contracts.md), for bytes [formats.md](formats.md), for meaning the file of the area.

| Question | Authority |
| --- | --- |
| Objects, orders, risk, levels, halt, locks, error kinds, cluster | [kernel.md](kernel.md) |
| Shared types, effects, store commands, ports | [contracts.md](contracts.md) |
| Bytes of everything signed, sealed or read by another program; worked examples | [formats.md](formats.md) |
| Order of steps, way back, `StopProof`, crash test | [flow.md](flow.md) |
| What a server does and checks itself, allowlist, rescue tool | [agent.md](agent.md) |
| When a command counts as reading | [commands.md](commands.md) |
| Packages, applications, instances, machines, place, trial | [apps.md](apps.md) |
| Which machine is meant; a machine made for one application | [machines.md](machines.md) |
| When something counts as done, what every error must offer | [results.md](results.md) |
| Memory: promise, pressure, guards that exist already | [memory.md](memory.md) |
| Choices: trust in rented servers, Proxmox without an agent, own image of the entry, start with too little memory, another provider, limits of the inner CA | [options.md](options.md) |
| Volumes, disks, storage places, marks, fencing, deletion of data | [storage.md](storage.md) |
| Backups, restore, paper code, emergency package, vault; rebuild after a total loss | [backup.md](backup.md); [recovery.md](recovery.md) |
| Addresses, publications, gateways, VPN, paths | [net.md](net.md) |
| Devices, built-in drivers, `device/v1` | [devices.md](devices.md) |
| People, groups, roles, sign-in, names, certificates, time | [identity.md](identity.md) |
| Values of secrets, OpenBao, broker, rotation, redaction | [secrets.md](secrets.md) |
| Envelope, openings, entry types, who signs, outer machine, cryptography | [security.md](security.md) |
| Lost keys, new history, one confirmation for several servers, silent servers, joining | [ledger.md](ledger.md) |
| Findings, incidents, updates, flaws, messages; logs and reports | [ops.md](ops.md); [logs.md](logs.md) |
| HTTP API, descriptions, error sub-kinds of the areas, command line, MCP | [api.md](api.md) |
| Pages, drafts, navigation, languages | [web.md](web.md) |
| Runs, tools, tasks and powers of the assistant | [zorec.md](zorec.md) |
| Folders, crates, contracts, releases, trust in packages | [repo.md](repo.md) |
| Guide, translated pages, online demo, threat model, list of capabilities | [documentation.md](documentation.md) |
| Rules for code, and the tool that checks each | [conventions.md](conventions.md), [enforcement.md](enforcement.md) |

## One server is enough

OpsTend runs completely on a single server with a single disk. A second server, a second disk, a vault or a copy outside the house is **recommended, never demanded**:

- No setup, release, update or deletion waits for one. Where a rule asks for "another place", a fleet with one place uses that one.
- What is then not protected is said once, in plain words, where the person decides; the finding about it can be marked as intended without an end.
- A check that would be made from another server is made from the own one, and its result says "seen from inside".

## Numbers used everywhere

**Phases:** N0 contracts, lab, list of today's abilities · N1 one server, one application, whole circle · N2 moves and cluster · N3 Proxmox and all base systems · N4 network, devices, sites, sign-in, directory · N5 envelope, ledger, self-care, updates · N6 web complete, Zorec · N7 shadow run beside 1.x · N8 takeover, server by server · N9 new abilities.
**Stops:** 1 after N1: does the model carry? 2 after N6: can it do everything 1.x can?

**Test levels:** 1 static · 2 pure logic · 3 killed at every step · 4 contracts and versions · 5 drivers, one suite for fake and real · 6 cluster and split network · 7 real host · 8 lab with whole systems and takeover from 1.x · 9 interface · 10 attack · 11 load · 12 Zorec · 13 built-in errors: do the tests find them?

## Assumptions

Worked with, but not yet confirmed by the owner:

| | Assumption |
| --- | --- |
| A1 | Storage and backup are part of OpsTend, without a container of their own |
| A3 | Fixed addresses and envelope come first; all device functions of today before stop 2 |
| A5 | Version 1.x gets "hand over server" |
| A6 | A trial reaches only targets named for trials |
| A7 | The emergency account does serious things only with the paper code, and after 48 hours if it has the code alone |
| A8 | Messages over public channels name no person, server or application unless chosen |
| A9 | OpsTend can return to every earlier version above the safety floor, with a list of lost settings |

## Open points

Everything marked `(unproven)` in the files. A phase ends only when its rows have a proof or a changed design.

| Point | File | Proof needed | Phase |
| --- | --- | --- | --- |
| Seven processor architectures; size limits of the agent | agent | build and start on each; measured memory | N0, N1 |
| Identity of a machine made by an order: its key does not exist yet when the person confirms | machines | decision: its host vouches for the key, within the rights of the host | N3 |
| HTTP/2 with reversed roles | agent | prototype with both directions, loss and restart | N2 |
| Certificate of the agent connection with ML-DSA | identity | the TLS library accepts it on both sides; otherwise ECDSA, bound by the node key | N1 |
| Build time with about 60 crates | repo | measured in the gate | N1 |
| Flow on real runtimes: late writes, foreign restarts, side effects | flow | crash suite with power cuts on real hosts | N1, N2 |
| Memory reserve of 15 % | memory | load test on 1, 8 and 64 GB | N1 |
| Night cost of starting every backup; loading every export | backup | measured with many sources | N1, N2 |
| Signing by building a second time | repo | two equal builds on different computers | N5 |
| Store of the cluster; limits on parallel actions | kernel | same suite against both candidates; load test | N2 |
| Fixed address beside ufw, firewalld, Proxmox firewall | net | suite on each enforcer | N1, N3 |
| Application containers of Proxmox, shared graphics card in a machine | apps | whole driver suite | N3 |
| `Fence` at real storage boxes | storage | frozen and resumed server on each box | N4 |
| VPN between sites and for people through the hub, behind routers without forwarding | net | connection stands; hub reads and forges nothing | N4 |
| Sealed files of the type `mlkem768x25519` in our library | formats | opens `keys-example.age` and a file of the age tool, and the reverse | N1 |
| Passkeys of real devices, one touch for entry and once-proof | formats | each algorithm in real browsers | N5 |
| `pass_through` of TLS at the outer gateway | net | real sender visible, both pages work | N4 |
| `Person.id` as subject in authentik | identity | change of the directory without a new account | N4 |
| Name constraints in the CA of FreeIPA | identity | public name signed with its key is refused by browsers and OpenSSL, also on iPhone, Mac and Android | N4 |
| Writing to UniFi on hardware | devices | real console | N4 |
| `sudo` bound to the SSH session, other ways closed | identity, security | attack test on every distribution | N5 |
| Probe under every MAC system | security | each side attacked from inside | N5 |
| Log service within its memory limit over months | ops | long run | N5 |
| First view in 5 s on a slow line; map above 150 nodes; `can` for 500 targets | web, api | load test, people | N6 |
| Time targets, tool profiles and limits of Zorec | zorec | series K and B | N6 |

Without a specification so far, and needed before N5: the model service, paid subscriptions, sources of the catalogue.
