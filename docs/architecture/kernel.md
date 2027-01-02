# Kernel

## 1. Purpose

The kernel holds the desired state of the fleet, turns every change into an order, and decides who approves it and when it runs.
It owns orders, rules, epochs, terms, audit log and the cluster of controllers; all other areas are modules.
It carries permissions and never invents them: servers check large openings themselves.

## 2. Objects

### 2.1 Common head of every object

Fields and rules: [contracts.md](contracts.md) 2. Orders write `spec`, the owning module writes `status`; raw facts stay on the server.

### 2.2 Kinds owned by the kernel

| Kind | `spec` | `status` | Life |
| --- | --- | --- | --- |
| `Node` | `name` (unique; a taken name is refused), `site, schedulable (open, draining, maintenance), commands (off, cage, full), ring (early, normal, late), labels` | `role, deputies[]` (copied from the ledger), `voter`, `keys {node, link, seal}, reachable, versions, protocol, capabilities[], memory, boot_id, last_contact, carries_control_plane, rented, cluster {name, quorum}` | joining to leaving |
| `Site` | `name, home_networks, domain, time_sources` | `reachable, members[]` | until empty |
| `Order` | 2.3 | 2.3 | ended ones move to searchable audit files after 90 days or beyond 2,000 |
| `Rule` | `scope, value, holder, actions[], targets, limits, conditions[], window, count, expires` | `used, last_decision, suspended_reason, questions_saved_30d` | until `expires` |
| `Window` | `recurrence (RFC 5545), zone, duration, scope` | `open, next_opening` | until removed; default Sunday 02:00, 3 hours, local time |
| `Halt` | `level, scope, set_by, reason` | `confirmed_by[]` | until released |
| `Note` | `about (uid), text, author, origin (person, zorec, program), confirmed_by` | – | until withdrawn; changes nothing by itself |

Roles, set by a ledger entry: `controller`, `member` (own server, may be a deputy), `managed` (never a deputy), `outer` (carries the outer gateway; never controller or deputy). A rented server is `managed` or `outer`, unless a person trusts it fully ([options.md](options.md) 2).

What may run only once has a **run right**: `{holder: known / none / unknown, epoch, last_holder, members[], serving}`, a kernel-owned field of `Application`, and of `Machine` if it holds its own data. `members[]` are the live instance, its volumes and its service address. Who votes stands in `voter_roster {roster_no, voters[], previous, signatures[]}` (4.3).

### 2.3 Order

One record holds wish, preview, approvals, run and result; fields in [contracts.md](contracts.md) 2.3.
Identifiers of new things are created in the preview; values known only at run time have bounds in it.

States: `waiting(person | window | lock | node | memory | date)`, `running`, `returning`, `halted`, `ended(outcome)`. `running` ends in `succeeded`, `returning` in `taken_back`.

| From → to | Trigger | Condition |
| --- | --- | --- |
| `waiting` → `running` | `start_order` | checks of 4.1 pass **now**, also when it continues; locks and claims in the same entry |
| `running` → `waiting(person)` | trial `inconclusive`, permit expired | only before the first step that touches something in use; gives back locks and claims |
| `waiting` → `ended(declined)` | person: `not_now`, `never`, `differently` | only this suppresses the next proposal |
| `waiting` → `ended(resolved)` | the finding is **measured** as gone | silence is not "gone" |
| `waiting` → `ended(superseded)` | newer order for the target | inherits a decline |
| any approved `waiting` → `waiting(person)` | its approver or requester is **locked** | approvals and redeemed permits void |
| `running` → `returning` | step failed or person cancels, before the turning point | – |
| `running`, `returning` → `halted` | no safe continuation, or patience over | keeps locks; names reason and buttons |
| `halted` → `running`, `returning` | person: `resume`, `go_back`, `server_gone`; or the silent server is back | `go_back` only before the turning point |
| `halted` → `ended(failed)` | person: `accept_as_is`; or `server_gone` after the turning point | `unchanged` or `unclear`; opens a `Finding`; a `successor` takes the locks in the same entry |
| `running`, `halted` → `ended(failed)` | another order cuts it off (4.2) | its facts are void |

A continued order whose premises changed starts again at its first step. When a person leaves in the ordinary way, approved orders run on and are shown; a rule ends with the right of its holder.
Only a signed-in person ends a running order, after a preview of what stays; `set_order_time` moves a waiting one to now, its window or a time.

## 3. Ports

An error is a `Failure` ([contracts.md](contracts.md) 1). Sub-kinds of kernel and agent; the form and those of the areas stand in [api.md](api.md) 3.2:

| Kind | Sub-kinds |
| --- | --- |
| `conflict` | `changed_since_plan, stale_epoch, stale_term, identity_mismatch, owned_elsewhere, past_turning_point` |
| `needs_approval` | `proof_missing, person_required` |
| `denied` | `below_baseline, node_policy, detached` |
| `busy` | `locked {by, since}, budget_spent, window_closed, halted` |
| `unavailable` | `no_leader, node_silent, exhausted {needs, free, holders[]}` |
| `failed` | `unchanged, unclear, effective_differs` |
| `aborted` | `interrupted` |
| `rejected` | `signature, blocked_digest` |

### 3.1 Needed: `Store`

One command is one atomic entry with the object change, the order state and the audit entry. No SQL, transaction or connection leaves the port.
`apply(command, actor) → Applied {position, revision}` fails with `conflict, invalid, unavailable/no_leader, busy`.

Commands with their fields: [contracts.md](contracts.md) 6.

Reads: `get(kind, uid)`, `list(kind, filter, page)`, `order(id)`, `changes(since) → stream`, each with `{freshness: leader | local}` and the position; `snapshot() → file at one position` (objects, open orders, ledger, audit head).

N1 uses SQLite (WAL, `synchronous=FULL`). Before N2, Hiqlite and OpenRaft with an own store run the same suite; the one that passes is used. Required: at most one leader per term, pre-vote switched on, catching up at 256 kbit/s, no vote for a returning controller that lost confirmed entries.

### 3.2 Needed: `Module` (one per area, compiled in)

`describe`, `can`, `check`, `needs`, `plan`, `reconcile`, `discover`, `may_go_down`; signatures in [contracts.md](contracts.md) 3. `needs` lists facts; the kernel collects them, also from other areas, for the pure `plan`.

### 3.3 Needed: others

`AgentLink` ([agent.md](agent.md) 3.1) · `Ledger.verify`, `Ledger.covers` ([security.md](security.md) 3.2; pure, same code as in the agent) · `Clock`, `Ids` · `rights(session)` ([identity.md](identity.md) 3.4), also without the directory.

### 3.4 Offered

The trait `Kernel` ([contracts.md](contracts.md) 3): preview, submit, the answers and buttons of 2.3, `undo`, `can`, `simulate`, `halt`, `release`, `what_changed`, `watch`. A `confirm {plan_digest, proof}` at submission is the approval of a person's own order.

## 4. Flows

### 4.1 Checks before an order starts

In this order: requester and approver not locked, rights of the requester → `Halt` → always-ask list → rule or level → budget → window → locks → premises → memory.
If premises changed, the plan is computed again; another `plan_digest` asks again and shows the difference.

**Risk** is computed from `effects[]` (closed list: [contracts.md](contracts.md) 5); a module may raise it, never lower it.

| Risk | Effects | A person's own order needs |
| --- | --- | --- |
| `light` | name, schedule, moving an order in time; start, stop, restart of one application; tightening | nothing; undo where possible |
| `noticeable` | install, update, move to a deputy, restore, settings, small opening, reading command | preview and one click |
| `serious` | final deletion, large opening, new server, rights of persons, keys, shortened retention, console, switching commands on, a place that is no deputy | the same click with a passkey |

Rules need `auto`; programs and Zorec need a click, or a rule whose `holder` they are; a repair at level `full` needs neither ([zorec.md](zorec.md) 4.8). `serious` always needs a person.

- **Levels:** `observe` reports and protects, `suggest` asks, `balanced` acts where the area says so, `full` acts everywhere except the always-ask list, and Zorec repairs until a problem is solved. The fleet has one level; a `Rule` overrides it by area, application, server, site or risk with `inherit | observe | suggest | auto`. Narrower wins, then stricter.
- **Always-ask list:** final loss, more rights or a large opening, cost above the limit, real doubt (trial `inconclusive`, update without trial, package removal), danger of locking out. More rights for an application, major versions, `marked_fixes` (only the source calls it a security fix) and the consequences of each source can be switched to automatic; large openings and root never. An application update without a trial needs a signed-in person; servers follow [ops.md](ops.md) 4.4.
- **Second person** for final deletion, opening to the internet and role changes: selectable, off by default.
- **A rule** lasts at most 12 months, for Zorec 90 days, rests after its first failure, and never replaces rights, halt or budget. A command window ([zorec.md](zorec.md) 4.4) is one.
- **Weekly bundle:** a view of orders with one `bundle_day`, or of all that wait; one confirmation over the digests of the chosen ones skips changed ones. Security updates never wait.

**Halt** has three levels: `automation` (rules, Zorec, healing, updates stop; a person's orders run), `changes` (everything stops at the next safe step; only backups that interrupt nothing run), `everything` (also backups and protection). In the first two, tightening, certificates, own firewall rules and memory protection go on. Rollback timers and ways back finish at every level. Any operator may set the first two, also at the server; `everything` needs a person with a proof. Only a person releases it.

**Tightening** has `origin: tighten`, needs no approval and runs during the first two halt levels. Kernel and agent both compute the true subset. Limits: [security.md](security.md) 4.6.

### 4.2 Locks, budgets, reconciliation

Locks are `alone` or `shared` along Site → Node → Machine → Application → Volume, taken together in `start_order`. A waiting order holds none. Orders of a person go before those of automation.
A person may force a restart or update past a lock by an order that names every order it cuts off. The entry that starts it ends the others and takes their locks. Its first step has their servers close those orders ([flow.md](flow.md) 2.2); then it stops the **present** holder anew and grants a new epoch.
Reconciliation runs on the leader, on changes and every 10 to 60 minutes, from the full state. At most 2 actions run per node, 4 per site, 16 in total; protection and recovery go first. A new leader listens 90 seconds before it reconciles; open orders go on at once.

### 4.3 Epoch, term, history

| | Epoch: who writes this data | Term: which leader speaks |
| --- | --- | --- |
| Raised by | `grant_run_right`, + 1 | election |
| Agent keeps | highest seen | highest proven |
| Older value | `conflict/stale_epoch` | `conflict/stale_term` |

Both are pairs `(history, number)`. A history is `(counter, digest)` of its ledger entry `key`. The higher counter wins; the same counter with another digest is refused, and a person decides.

**Leader grant:** an agent accepts a higher term only with `{history, term, leader, roster_no}` signed by a majority of that `voter_roster`. The first roster rests on the ledger; each later one is signed by the majority of the one before and changes **one** vote. The agent refuses numbers below the highest it knows. A controller signs one leader per term, and nothing under an older roster than its newest.

**A proof spends its epoch.** Every start with a run right after a stop, also of the same holder and on a way back, needs `grant_run_right(epoch + 1)` first. It accepts:

| Run right | Evidence |
| --- | --- |
| `known` | `StopProof` of the holder for this epoch; or, for the same holder only, its signed report that it runs as `branch` |
| `none` | `NoHolder`: every earlier holder has signed the end of its epoch, or a higher one. Otherwise a new `StopProof` of `last_holder` |
| `unknown` | nothing |

As soon as a proof is stored, controllers answer `may_start` for that epoch with no.

**After a new history** every run right is `unknown`, and open orders of the older state end as `failed/unclear`. Each server signs its highest epochs, roles and branches; `adopt_run_right` takes the highest epoch reported. What runs keeps running; of two, the lower epoch stops. Nothing starts or moves until every server of the ledger has answered or a person declared it dead.
If agents report marks above those of the store, the store is too old: the controller changes nothing more and offers a new history.

Gateway address and name service have no data; nodes fixed in advance may switch them alone.

### 4.4 Operations of the cluster

| Operation | Steps | Repeat | Turning point | Way back |
| --- | --- | --- | --- | --- |
| Leader change | election → grants → ask for open keys | `safe` | – | – |
| Add controller | ledger entry → copy state → compare digest → vote | `read_first` | – | remove the vote |
| Remove controller | hand over leadership → `set_voter_roster` → close entry | `read_first` | close entry | – |
| Maintenance of a voter | add a caught-up controller → remove this vote → work → back | `safe` | – | vote back |
| Recover without majority | person confirms the others are off → entry `key` with new history ([security.md](security.md) 4.3) → only voter → 4.3 | `never` | new history | – |
| Control plane update | wait up to 30 min for running steps, announce 5 min before → copy the database → timer on the carrier → switch; the new version only **reads** and starts no step → prove → confirm, stored by the carrier first | `read_first` | confirm | old version on its unchanged database |

| Controllers | Votes | One fails |
| --- | --- | --- |
| 1 | 1 | management stops, applications run |
| 2 | the older; the younger keeps a full copy | younger: nothing; older: a person recovers on the younger |
| 3, 4 | 3; a fourth keeps a copy and moves up | no interruption |
| 5 | 5 | two may fail |

A controller without a majority reads, and offers local requests ([agent.md](agent.md) 4.6).

Peers are at most 90 days apart; `protocol` is negotiated per connection; `fleet_level` rises when every controller understands it. After confirmation the copy is no way back: an older version above the safety floor runs on the **present** database if it can read it, and lists lost settings (assumption A9). The copy rests 14 days; restoring it takes a person and a new history. Every version finishes the flows of the one before.

### 4.5 Audit log

One chain per fleet, stored with each change; agents chain their own root operations. Daily, each server signs both heads and puts them into its own backup repository; the vault fetches them past the control plane and reports a contradiction.

## 5. Invariants

| No. | Invariant |
| --- | --- |
| KER-1 | Flow state exists only in the order |
| KER-2 | Every change names an order, a reported fact or an own setting |
| KER-3 (security) | No `serious` order starts without a person's approval, by passkey once one is registered |
| KER-4 (security) | No model, rule or program approves a `serious` or its own order |
| KER-5 | `grant_run_right` without matching evidence and epoch changes nothing, and no evidence works twice |
| KER-6 (security) | A leader without grants of a majority of the newest roster an agent knows gets no change accepted there |
| KER-7 | All checks of 4.1 hold at the start and at every continuation |
| KER-8 | Every waiting or halted order names reason and button |
| KER-9 | `Unknown` never ends a proposal, succeeds or triggers a change |
| KER-10 | Same state and command give the same state on every controller |
| KER-11 | Accepted claims never exceed the budget of a node, except by [options.md](options.md) 5 |
| KER-12 (security) | Changing one audit entry breaks the chain at a head known elsewhere |
| KER-13 | A hanging order never blocks an update of OpsTend |
| KER-14 | Under a new history nothing starts or moves while a server of the ledger is neither heard nor declared dead |
| KER-15 | Before its confirmation a new control plane writes no entry and sends no step |
| KER-16 (security) | An approval of a locked person starts nothing |
| KER-17 | A cut-off order never sends again |

## 6. Patterns

P1 · P2 · P3 · P4 · P5 · P6 · P7 · P8 · P9 · P11 · P12 of [patterns.md](patterns.md).

## 7. Test cases

| Level | Cases |
| --- | --- |
| 1 | SQLite only in the store crate; every operation has effects, repeat class, way back |
| 2 | risk from effects; narrower rule wins; tighten is a subset; random commands keep KER-5, 10, 11 |
| 3 | every operation of 4.4 killed at every step; update that fails after a grant was asked for |
| 4, 5 | schemas; order of the previous version; suite for every store |
| 6 | leader dies in every step and returns; partition; slow line; old controller state; older of two lost after a grant; vote moved unheard; equal counters |
| 9 | one confirmation for own orders; buttons of a halted order; approver locked |
| 10 | invented term or history, replayed approval, plan changed after approval |
| 11 | 10,000 orders, 15,000 findings: below 5 % of one core when idle |
| 13 | mutations of risk, rule and epoch code; planted: proof valid after a restart |

## 8. Phase

| Phase | Arrives |
| --- | --- |
| N1 | objects, orders, risk, one controller, audit chain, halt, return to an earlier version |
| N2 | cluster, leader grants, roster, new history, run right across servers |
| N3 | control plane as a guest with a timer on its carrier |
| N4 | cut-off controller, sites |
| N5 | full ledger proofs, second person, rules with holders, bundles, simulation, vault heads |
| N6 | notes and rules for Zorec |

## 9. Limits

- Until a passkey exists, the control plane's word counts for openings.
- A browser can show A and have B signed; only the command line computes the content itself.
- Store choice and limits on parallel actions are (unproven).
