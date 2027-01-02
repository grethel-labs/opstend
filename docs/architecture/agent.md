# Agent and rescue tool

## 1. Purpose

The agent carries out orders on one server and proves what it did.
It holds the desired state on disk, so the server starts, protects and heals itself without the control plane.

## 2. Objects

It owns no kind and reports facts. On its disk, readable by root only:

| Record | Content |
| --- | --- |
| `journal` | only grows, separate from everything replaceable: receipts ([flow.md](flow.md) 2.2, 90 days beyond their order), every `tombstone`, every "epoch ended", redeemed once-proofs, and the marks: highest proven term and `roster_no`, highest epoch per subject, `seq` per order, ledger number |
| Held entry | `{area, name, value, revision, authority (order or ledger number), epoch}`, signed |
| Ledger | the signed entries; a user of this server sees only what concerns it |
| Others | last two confirmed versions (4.8); healing budget; chained root log |

### 2.1 Parts

One static file is agent, `opstend` command line and rescue tool.

| Part | Rights | Life |
| --- | --- | --- |
| Net part | none; TLS, facts, streams, event buffer of 50 MB | always |
| Root part `net` | `CAP_NET_ADMIN` only | started by its socket in the service manager, ends after 60 s idle |
| Root part `general` | root: services, packages, runtimes, accounts, disks | the same; once at boot |
| Root part `commands` | root in a cage, or console | only while a session runs |

Root parts treat it as hostile.

**Three keys:** the *node key* is held by root, stands in the ledger entry `node`, and signs receipts, log heads and the two others. The *link key* of the net part serves TLS. The *seal key* (ML-KEM-768 with X25519), held by root, opens what is sealed to this server ([backup.md](backup.md) 2.1). Both last at most 90 days and stand in `Node.status.keys`, never in the ledger.

## 3. Ports

### 3.1 Offered: `AgentLink`

JSON over HTTP/2 with TLS and hybrid post-quantum key exchange. In N1 the agent dials and asks for work; from N2 on either side may dial and the agent is the HTTP/2 server (unproven). A host for its guests, and the outer machine for controllers, may pass the connection on unread.

Functions: [contracts.md](contracts.md) 4. `hello` opens a session, compares marks and names ended orders. Large data travels beside orders, with a ticket.

### 3.2 Signed order

| Part | Fields |
| --- | --- |
| `NodeOrder`, signed once per order, node and term | fleet, term with history, order, `plan_digest`, flow, deadline, proofs; `steps[]` of both directions with bounds, epochs (from, to), expected mark, effects |
| `StepCall` | session, key, `seq`, values inside the bounds, evidence |

A `StopProof` as evidence is signed by the node key of the issuing server, and the receiving agent verifies it. Exceptions: `lease_expired` is signed by the leader, `declared_dead` rests on a person's order.

**Checks before acting**, each with its refusal:

1. Form, size, unknown fields → `invalid`; unknown operation in **any** step, back steps too → `unsupported`
2. Signature, fleet, grant, term → `rejected/signature`, `conflict/stale_term`
3. Key and `seq` → stored receipt, or `conflict/changed_since_plan`
4. `Halt` and detachment → `busy/halted`, `denied/detached`
5. Values inside the bounds → `invalid`
6. Own computation of the effect → free, covered by the ledger, or `needs_approval/proof_missing`
7. Baseline and node policy → `denied/below_baseline`, `denied/node_policy`
8. Mark and epoch at the real thing → `conflict/identity_mismatch`, `conflict/stale_epoch` ([machines.md](machines.md) 1)

Then: intent to disk → action → receipt to disk → answer. A task is `accepted → running → done | failed | interrupted`.

### 3.3 Needed: drivers of the base system

Functions, errors, families and their differences: [contracts.md](contracts.md) 7.

On Proxmox without a subscription the page offers the free package source. Architectures: amd64, arm64, riscv64, ppc64le, s390x, arm/v7, 386 (unproven).

## 4. Flows

| Operation | Repeat | Turning point | Way back |
| --- | --- | --- | --- |
| Join a server | `read_first` | ledger entry `node` | undo by inventory list |
| Leave | `read_first` | close entry | join again |
| Update agent | `safe` | confirmation | timer, 5 min |
| Update the system | `read_first` | restart into it | `Rollback` |
| Restart server | `read_first` (by `boot_id`) | the restart | – |
| Change accounts, network, filter | `safe` | confirmation | timer, 5 min |
| Update the control plane (carrier) | `read_first` | confirmation | timer, 10 min |

### 4.1 The allowlist

Only this needs no proof. **Everything else, also every unknown operation and field, needs one**.

| # | Free | Limit checked by the agent |
| --- | --- | --- |
| 1 | read; probe | never secrets; logs redacted |
| 2 | tighten; halt up to `changes` | a true subset of what is open; `everything` needs a person's proof |
| 3 | start, stop, move known instances and machines; restart the server | only between a server and its deputies |
| 4 | install and update a package | publisher in the ledger, not below the safety floor, small rights only |
| 5 | small openings from the signed package | never something an outer gateway reaches |
| 6 | settings and actions the package names | effect stays in the enclosure |
| 7 | system updates from existing sources | nothing new, nothing removed |
| 8 | back up, verify, copy, restore beside, thin out, clean up | never below the retention; kept data only as [storage.md](storage.md) 4.4; never a `branch` |
| 9 | renew certificates and keys | same names, same rights |
| 10 | create guests from our templates; set our mark on a guest without one | never more rights than the host, only at its site |

**Ledger entries** (lasting, signed by a person, numbered, chained): `key, node, site, publisher, account, device, opening, package, test, close`. They permit states, not steps ([security.md](security.md) 2.2).
**Once-proof** (one act): bound to order, content, server and the server's random value, which waits 5 minutes for redemption and dies with a restart ([flow.md](flow.md) 4.3). Until a passkey is registered, the signed word of the control plane replaces it, and the root log says so.
The agent judges **ways**: what an outer gateway reaches is "from the internet".

### 4.2 Desired state held locally

| Areas | Written by |
| --- | --- |
| `addresses, forwarding, filter, tunnel, gateway` | network |
| `names, accounts, time, trust, credentials` | identity, secrets |
| `instances, budget` | applications |
| `backup_plan, healing, monitoring, carrier, halt` | storage, operation, kernel |

- An area is replaced whole; a single entry changes only by a step of a signed order, and keeps its authority.
- It counts as done when the **effective** value, as its user sees it, is the desired one.
- The agent writes only own files or marked sections, never through links. A foreign change is reported, and overwritten only if it widens access.

### 4.3 Boot without the control plane

1. Load the signed state. The agent is **unsure** if the journal is damaged, the state is older than the journal says, a machine generation number changed (a snapshot was loaded), or `hello` names higher marks than its own. Then it takes over the higher marks, answers `unclear` for older keys, and starts nothing with a run right before the control plane or a person there answers.
2. Protection: profiles, filter and forwarding in one go. Failure: no application starts; SSH and management stay open.
3. Check the time. Implausible: start what runs, accept no new proofs.
4. Names, tunnel, secrets store, then required system services.
5. The control plane, which needs nothing of this list to answer, then `may_start`: wanted here, epoch not ended, address answers nowhere else. The controllers are asked first: any may say no, only the leader yes, signed for a fresh random value.

| `recovery` of the application | Without an answer |
| --- | --- |
| `off`, `ask` | starts after 30 s |
| `automatic` | waits; after 10 minutes `on_no_answer` decides ([apps.md](apps.md) 4.6) |

6. Probe the enclosures, then healing and backup.

Autostart stays off in Podman, libvirt and Proxmox, except for guests in mode `observe` and the control plane's guest.

### 4.4 Healing

Without an order: `restart`, `reapply`, `free_space` (own caches and old images), `tighten`. Every check runs each 30 s. A restart keeps its epoch, and follows only if the instance ended by `itself`.
Budget: 3 attempts within 60 minutes, then pauses of 1, 3, 6 and always 12 hours, with the reason shown. It stops in halt `automation`.

**Memory** under pressure, and a guard that is there already: [memory.md](memory.md).

### 4.5 Lease

Only applications with `recovery: automatic` have one.

- It lasts 8 minutes from the **sending** of the last confirmed renewal, on a clock that also counts sleep.
- Each renewal carries a random value of the root part. The leader signs the answer only after reaching a majority *after* the request arrived.
- A guard, separate from the agent, holds the deadline for instance **and** service address, takes the address away, ends the instance and reads both back. It alone feeds a hardware or kernel watchdog, which restarts the server if the guard hangs or the end is not proven within a minute.
- Without guard and watchdog, or on a server its host may pause, `Lease.capability` is `no` with the reason, and `automatic` is not offered.
- The leader writes the **lease record** `{subject, epoch, node, last_request, stop_grace}`. `StopProof{lease_expired}` is valid 8 minutes + stop grace + 2 minutes after the last renewal it signed; a new leader waits the whole time from its election. It is not valid for a server that has not confirmed the present history.
- The end of a lease spends the epoch. A restart or a resumed machine voids it.

### 4.6 Local requests

A cut-off controller may ask agents it reaches, signed with its own ledger key: `restart(instance)`, `back_up_now(source)`, `tighten(target)`, `halt` up to `changes`. Nothing else is accepted. The leader adopts them later.

### 4.7 Commands and console

`Node.commands` is `off` (default), `cage` or `full`; the server's own file may limit it further. In the cage a command is root with a read-only file system except named folders, without network unless named, for at most 30 minutes. After a full console the server says so until set up anew. The console and a changing command need a once-proof, or a ledger entry that allows them until its end. By default (`changing: window`) one once-proof, for operation `commands.open {person, minutes}`, permits this person's changing commands for 30 minutes; the agent keeps the clock. A reading command passes **two barriers**: [commands.md](commands.md). On controllers and carriers the local file must allow this too. The shell runs in the context that SELinux or AppArmor gives an administrator here. A session survives 5 minutes offline.

### 4.8 Changes that undo themselves

Store old version and timer on disk → apply → confirmation **over a new connection** → delete the timer. Otherwise, also after a restart: old version.
The **carrier** does the same for the control plane, which only reads until the carrier has stored the confirmation ([kernel.md](kernel.md) 4.4).

**Self-update:** two versions lie side by side; a package installation runs in a unit of its own and goes on. Signatures: [security.md](security.md) 4.7. `stable` is at least 7 days old; at most a third of the servers per day, controllers last. Security updates after 14 days without control plane are selectable, off by default.

### 4.9 Setup, joining, leaving

**Setup** is one order: check and preview → control plane as a guest or on the server, paper code shown once and checked → directory, secrets store, sign-in → first backup and a passkey. The page listens locally by default and needs a code shown on the server; on a rented server it warns when the internet reaches it. Setup runs offline, in the terminal or with `--apply <file>`. What exists: adopt, leave, stop.

**Joining:** by hand, or found by the page (network scan, Proxmox) with one SSH sign-in. First a person confirms the fingerprint of the host key or enters the expected one; only then password or key is sent, and neither is stored. Another host key is refused (`conflict/identity_mismatch`). A network controller the scan finds is offered as a source ([devices.md](devices.md) 4.1). Steps: [ledger.md](ledger.md) 5. For an own server the preview proposes role `member` and deputies. Adopting Proxmox stops nothing.
A server with a new address reports it at `hello`; if all addresses changed, servers look for each other by key in their own network (at most a /22), or `opstend local node-address` sets one.

**Leaving:** `may_go_down` → move or keep applications → inventory list backwards → close the entry.

Servers without an agent: the same file runs over SSH, for reading, updates, single orders. A cloned server notices it and is unsure (4.3). An expired link key may only be renewed.

**Detaching:** by a note the agent looks for every 15 minutes, or `opstend local detach`. Applications run on.

### 4.10 Rescue tool

`opstend local <command>` works as root from stored signed state, without network or control plane. `start` after the epoch ended starts a `branch`.

| Group | Commands |
| --- | --- |
| See | `status`, `why <thing>`, `ledger show`, `log` |
| Applications | `start`, `stop`, `open-package` (backup readable with the paper code) |
| Undo | `rollback network, filter, agent, control-plane`, `setup --undo` |
| By hand | `install <file>`, `put-back <volume>` |
| Fleet | `node-address`, `detach`, `attach`, `leave`, `rebuild --after outage` or `--after break-in` |
| Keys | `code check, change`, `password new`, `passkey remove`, `disk-key` |

`rebuild`: [recovery.md](recovery.md).
`install` repairs OpsTend or brings a newer version: same signatures and safety floor as 4.8, the version before stays for `rollback`, and a second run changes nothing. `put-back` needs the application stopped: the kept data gets today's ID range, and today's data is kept in its place.

## 5. Invariants

| No. | Invariant |
| --- | --- |
| AGT-1 (security) | No large opening, no root way and no final deletion without an entry or a once-proof, whoever asks |
| AGT-2 (security) | Every root part checks signature, term and bounds itself |
| AGT-3 (security) | No unknown operation or field is free; the build fails if one has no class |
| AGT-4 | The intent is on disk before the action, the receipt before the answer |
| AGT-5 | The same key never acts twice, also after the state was set back |
| AGT-6 | No instance starts with an epoch that ended or is older than the highest known |
| AGT-7 | Without control plane an application is stopped only by its lease, memory protection, a higher epoch or a person |
| AGT-8 (security) | Applications start only after protection works |
| AGT-9 | Failed protection leaves SSH and management open |
| AGT-10 | An unconfirmed change of 4.8 is gone after timer or restart |
| AGT-11 | Nothing outside our marks and the inventory list changes |
| AGT-12 (security) | A `StopProof` from a server verifies only with that server's node key |
| AGT-13 | An unsure agent starts nothing with a run right unasked |
| AGT-14 | The lease ends instance and address also when agent or runtime hang |
| AGT-15 (security) | Renewal and `may_start` count only signed by a leader with a majority, for a fresh random value |
| AGT-16 (security) | A reading command changes nothing and shows no secret, even with one barrier off; an unlisted option asks |

## 6. Patterns

P4 · P5 · P6 · P8 · P9 · P11 · P16 · P17 of [patterns.md](patterns.md).

## 7. Test cases

| Level | Cases |
| --- | --- |
| 1, 2 | every operation and field has a class; random operations and fields against the allowlist; no TLS in root parts; effects; subset; lease with drifting clocks |
| 3 | agent killed around every step; power cut while writing state; journal damaged, state set back |
| 4, 5 | agent one version older and newer; schemas; driver suites on recorded and real systems |
| 6 | silent leader, deposed leader that still answers, late messages, one-way line, resumed machine |
| 7 | every family: join, update, restart, timer, leave without traces; console with SELinux and AppArmor enforcing; lease with a frozen agent and a blocked runtime; agent restarted during a package installation; `install` twice and `put-back` without control plane |
| 8 | boot without control plane; machine set back to a snapshot; server switched on during *Start elsewhere*; 1.x server (assumption A5) |
| 10 | `forged-control/v1`; hostile net part, old yes repeated; symbolic links; replayed proof; each reading barrier alone |
| 11 | net part 25 MB, limit 64 MB; agent with a control plane on a server with 1 GB (both unproven) |
| 13 | mutations of allowlist, lease, check order |

## 8. Phase

| Phase | Arrives |
| --- | --- |
| N1 | parts, receipts, orders, desired state, `addresses, forwarding, filter`, boot, healing, self-update with timer, rescue basics; Debian |
| N2 | terms, leases, further servers |
| N3 | Proxmox, other families, carrier, finding servers |
| N4 | other network areas, local requests |
| N5 | ledger enforced, once-proofs, commands, rebuild, detaching |
| N6 | agentless servers, streams for Zorec |

## 9. Limits

- Root on a server controls its agent and its receipts.
- A server set back as a whole while every controller is silent is noticed only by a generation number.
