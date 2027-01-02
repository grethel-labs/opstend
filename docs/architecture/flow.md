# Flow engine

## 1. Purpose

The flow engine turns the stored state of an order into the next action, and an answer into the next state.
It is pure; the kernel's shell stores and sends.
One flow covers move, update, restore, install and runtime change, so the order of stopping, copying and starting exists once.

## 2. Objects

The engine owns only the type of `Order.run`, which the kernel stores.

| `OrderRun` field | Meaning |
| --- | --- |
| `flow, version` | which definition; a version stays in the code until no order uses it |
| `direction` | `forward` or `back` |
| `cursor` | the current step in this direction |
| `attempt` | 0, 1, 2 … within the step |
| `seq` | rises with **every** new key, never falls, also when the direction changes |
| `intents[]` | keys stored before sending, with term |
| `steps[], back[]`, `facts` | 2.1; results that later steps need |
| `turned` | the turning point's intent is stored |
| `owed[]` | clean-up for silent nodes that nothing else depends on. It takes the lock again and touches only what carries this order's identifier |
| `paused` | `waiting(reason, until)` or `halted(reason, buttons)` |
| `cancel` | a person asked to stop |

### 2.1 Step definition

| Field | Values |
| --- | --- |
| `name` | unique in the flow |
| `target` | one node, or `kernel` for a store command. Several targets are several steps |
| `does` | a named operation with typed fields; required facts are parameters of the type |
| `kind` | `reversible`, `turning`, `forward_only` |
| `repeat` | `safe`, `read_first`, `never` |
| `observe` | operation that answers `already(value)`, `not_yet`, `unknown`; required for `read_first` and `never` |
| `limit`, `patience` | run time of one attempt; total time for transient errors |
| `bounds` | limits for values known only at run time |
| `proof` | ledger entry or once-proof the server will demand |
| `in_use` | the step touches something people use; before the first such step an order may go back to `waiting(person)` |

A flow has at most one `turning` step. Before it all steps are `reversible`, after it `forward_only`. `back[]` is an explicit list of steps, each with `if_intended: <forward step>`: it runs when that step's **intent** was stored, not only when it succeeded.

### 2.2 Key and receipt

| | Content |
| --- | --- |
| Key | `order / direction / step / attempt` |
| Receipt | [contracts.md](contracts.md) 2.4: key, `seq`, `begun`, result, times; signed by the server's node key, in its `journal` before it answers |
| Answer to "what became of key K, `seq` S?" | `done(receipt)`, `running`, `never_received`, `unclear` |

`unclear` means: begun, no receipt, and not running any more; or the server's journal has a gap ([agent.md](agent.md) 4.3).

**Late messages cannot act.** The agent keeps the highest `seq` per order. A known key returns its receipt; an unknown key with a `seq` not above the highest is refused with `conflict/changed_since_plan`.
- Before it answers `never_received`, it writes a `tombstone` for this key and `seq`.
- `close_order` stops running steps, writes a `tombstone` for the whole order and returns its last receipts.
- Calls count only in the newest session; `hello` opens one and names the orders ended since the last.

### 2.3 `StopProof`

`{subject, epoch, how, at, boot_id}` with private fields. A driver reports `Ended {clean, killed}`; the agent turns it into a signed receipt. Only this evidence is stored and sent, and `StopProof::verify` is the only way to the type.

| `how` | Evidence | Valid only if |
| --- | --- | --- |
| `exited` | receipt of the server that held the epoch, also for an instance that never started | "epoch ended" was in its journal before |
| `powered_off` | receipt of the host, naming the machine by its mark, or the power control of the machine, read back as off | autostart is off or the server is fenced |
| `lease_expired` | lease record of the leader ([agent.md](agent.md) 4.5) | the instance had a lease, and its server has confirmed the present history |
| `declared_dead` | approval of a person naming the server | the same order closes the server's ledger entry with `dead: true` and revokes its certificate; on return it may only be taken apart |

A proof **spends its epoch**: afterwards the server starts the subject only with a higher one. `NoHolder` replaces it under the condition in [kernel.md](kernel.md) 4.3.
For storage shared by several servers, `exited` and `declared_dead` are not enough: storage (`Fence`), host or power supply must provide the proof ([storage.md](storage.md) 4.3).

## 3. Ports

### 3.1 Offered

`start`, `next`, `record`, `request` and `flows`, see [contracts.md](contracts.md) 3. A test in the build holds every definition of `flows` against the crash suite.

### 3.2 Needed

The store, `AgentLink` with `ask`, `run`, `cancel`, `close_order`, and planners of the modules; planners fill the steps and never send.

**Shell loop:** `next` → store the intent → send → `record` → store. After a restart or change of leader it first sends `Ask` for every intent without an answer, **at once**, where the application stands still first, and again every 5 s for a minute.

### 3.3 How answers are treated

| Answer | Before the turning point | After it, or on the way back |
| --- | --- | --- |
| `done(ok)` | next step | next step |
| `running` | wait; cancel when `limit` is over | the same |
| `never_received`, or an error with `begun: no` that may pass | new attempt | the same |
| `unclear` with `safe` | new attempt | new attempt |
| `unclear` with `read_first` | `observe`: `already` → next, `not_yet` → new attempt, `unknown` → wait, then halt | the same |
| `unclear` with `never` | halt | halt |
| `unavailable`, `busy`, `timeout` with `begun: yes` | as `unclear` | the same |
| trial `passed`, `failed`, `inconclusive` | continue; go back; `waiting(person)` | – |
| `patience` over | go back | halt; tries again after 1, 5, 10, 30 minutes, then doubling to one day |
| every other error | go back | halt with the reason |
| node silent | wait within `patience`, then go back | `halted` with `server_gone`; goes on by itself when the node is back |

`patience` is 10 minutes while the application runs and **2 minutes while it is stopped**.
Before the direction changes, the open step is settled: `done`, `never_received` or `unclear`. On a silent server it stays open, and `close_order` goes to `owed[]`, like every back step there that no later one needs.
`halted` keeps the locks and always offers a button: `resume`, `go_back` before the turning point, `accept_as_is`, and for a silent server `server_gone`.

**`server_gone`:** a person confirms that the server is off or lost; this puts `powered_off`, `lease_expired` or `declared_dead` into the order. On the way back it stands for the missing proof. After the turning point the order ends as `failed/unclear`, and *Start elsewhere* follows as its `successor` with the same locks and the same confirmation. Its preview offers the data of `old` and the newest point of the lost server, with each loss.

## 4. Flows

### 4.1 The common flow

`old` is the instance that holds the run right, `new` the one to be started; they may be on the same server. Each phase is one or more steps. Operations: [apps.md](apps.md) 3.3 (`image`, `instance`, `trial`, `check`), [net.md](net.md) 3.2, [secrets.md](secrets.md) 3.2, [storage.md](storage.md) 3.4, [backup.md](backup.md) 3.3.

| Phase | Step: operation (target) | Repeat | Undone by |
| --- | --- | --- | --- |
| **1 Fetch** | `claim_memory` (kernel) | `safe` | release claim |
| | own machine only: `machine.create`, `machine.join` (its host), [machines.md](machines.md) 2 | `read_first` | `machine.remove` |
| | `image.fetch` for new **and** old version (new) | `safe` | – |
| | `secrets.grant`, `net.prepare`, `instance.prepare` (new) | `safe` | remove what this order created |
| | `volume.precopy`, repeated at most 5 times (new) | `safe` | drop copy |
| **2 Try** | `trial.run` on a copy (new) | `read_first` | remove trial |
| **3 End** | `net.close` (gateway, old) | `safe` | `net.switch`, `net.open` (old) |
| | `instance.stop` (old): first store "epoch ended", then stop parts in reverse order, each with its own grace | `safe` | see way back |
| **4 Prove** | `instance.stop_proof` (old) → `StopProof` | `safe` | – |
| **5 Hand over** | `backup.point` or `volume.hold` of the old data (old) | `read_first` | `volume.release` |
| | `volume.take(StopProof)`: copy the rest, compare (new) | `read_first` | drop copy; the old data was not touched |
| | `grant_run_right(StopProof, epoch + 1)` (kernel) | `safe` | see way back |
| **6 Start quietly** | `instance.start(epoch, quiet)` (new) | `safe` | as phase 5 |
| | `check.inside` (new) | `safe` | – |
| **7 Switch** | `net.switch(epoch, audience: check)` (each carrier) | `safe` | `net.close` (new) |
| | `check.outside` (gateway or second server; with one server its own agent, through the published address) | `safe` | – |
| **8 Open** | `net.open`, `instance.leave_quiet` (new) | `safe` | **turning point**: none |
| **9 Keep** | `instance.keep` (old): role `kept`, openings end; `net.clean_up`, `secrets.withdraw_grant` (old) | `safe` | – |

- `net.open` is the turning step; `instance.leave_quiet` follows it as `forward_only`. Both repeat until done.
- **Quiet** means: no way out, no bindings to other services, scheduled work off where the package can switch it. If a package declares that it cannot start this way, `instance.start` is the turning point and the preview says so.
- **Until phase 8** the address answers the check only.
- **Without proof** in phase 4 nothing becomes valid and nothing is overwritten; precopies are never valid by themselves.
- Phase 9 does not delete. A later maintenance order deletes old data after the retention (default 14 days, 0 to 365), and only as [storage.md](storage.md) 4.4 allows: a newer state is verified at another place, or at the only one there is. Without such a point the data stays, with a finding.

**Way back**, in this order, each hanging on the intent in brackets: take the address from `new` (`net.switch`) → stop and prove **whoever holds the run right now**, old or new, started or not → grant to `old` with epoch + 1 → start `old` → check inside (all `instance.stop`) → `net.switch` to `old` with this epoch, `net.open` (both `net.close`) → release the hold → keep the data of `new` as `replaced` → remove what phase 1 created.
Before phase 8 only checks wrote there. Data that people wrote, as in a `branch`, is never deleted by a flow or a rule ([apps.md](apps.md) 4.6).

### 4.2 Variants

| Flow | Phases | Difference |
| --- | --- | --- |
| Install | 1, 2 if wanted, 5 (`NoHolder`), 6, 7, 8 | way back removes only what this order created; the name is free again |
| Update, settings, less memory | all | less memory only after a trial that `passed` |
| Move, runtime change | all without 2 | same version, no trial |
| Restore | all | phase 5 uses `backup.load` with the chosen `BackupPoint` instead of `volume.take`; today's state is saved before, which can be switched off with a warning (then it rests 7 days on the server); openings are never wider than today |
| Back, after a successful update | 1, 3 to 9 | the kept data and release become valid; today's data stays as `branch`; the preview names what was written since |
| Start, restart, forced restart | 3 to 6, 8 | the same instance; stop, prove, grant epoch + 1, start |
| Single file | 1, then write beside and exchange | the application keeps running where the package allows it |
| Start elsewhere | 1, 4, 5, 6, 7, 8 | no old server to ask; proof by power, lease or declaration; data by `backup.load` from the newest verified state or from a running copy, and the loss is in the preview. Way back: holder `none`, `last_holder` stays remembered with its data, and a button starts it there again |
| Promote a pilot | 1, 5 (`NoHolder`), 7, 8, 9 | the same release with the same digests is taken over, not rebuilt; the preview offers the address it will have |

How old data stays untouched in phase 5 is chosen in the preview: `clone`, `copy`, or `in_place` after a verified backup point (then the way back restores the point and takes as long).
If the outer machine is lost too, making a new one is a sub-order before phase 1.

### 4.3 Other flows

One atomic action on one object is an order with a single step. For all flows:

- **Once-proofs:** the preview fetches a random value from every server involved (`challenge`); one signature covers the sorted list `(server, content, value)`, and a ledger entry if the order needs one; each server redeems its part at once and stores "allowed: this content, this order, once" until the order ends. The 5 minutes count until redemption. Bytes: [formats.md](formats.md) 3.2 and 5; silent servers: [ledger.md](ledger.md) 4.
- **Deletion** compares the mark at the real thing, is `safe` ("already gone" is done), and is the turning point. Obstacles are checked first.

### 4.4 What a flow author supplies

1. The steps with every field of 2.1, `back[]`, `effects`, locks, claims and the preview lines.
2. Per step one line: what is true after it, and how `observe` sees it.
3. The world model of the crash test, with late writes while stopping, and a planted fault per rule it relies on.
4. Texts for waiting reasons and halted states.

### 4.5 The crash test

The suite drives the real engine against a fake world. Before a release it enumerates all cases; in every pull request it runs a fixed sample.

| Dimension | Cases |
| --- | --- |
| Death of a server | before, in the middle, before the receipt, after the receipt; up to two per run; restart or gone for good |
| Leader | new leader after any step; the old one repeats its command 1, 4 or 8 steps later |
| Messages | lost request, lost answer, duplicate, late arrival after a change of direction, **after `never_received` and after the end**, one-way line |
| Step failure | each step, forward **and back**, once, three times, always |
| Answers | `running`, `unclear`, `observe` unknown |
| Person | writes between all steps; cancels at every step; forces a restart while the order is halted; declares a server gone |
| Agent | its state is set back, its journal damaged |
| Others | `old` and `new` on one server, with the same ports; an older agent; restart of any server at any step; separate gateway server; a second order on the same servers; the application writes while being stopped |

It fails if one of these is violated:

1. Two instances never write the same line of data.
2. Every line confirmed to a person exists in the valid state at the end, or in a named branch after a declared loss.
3. Once no server is silent, every run ends or is `halted` with a button within a fixed number of steps; a dead server has a way out too.
4. At the end exactly one instance answers at the address, or the order says why none does.
5. Nothing that the order did not create is removed.
6. Nothing is open to people before phase 8.

The suite must find these planted faults: data before proof · return after the turning point · open before the check · restart wakes the old version · deposed leader accepted · unclear taken as done · late message accepted · old version started without proof of the new one · silent node taken as stopped · proof valid after a restart · `never` repeated after a timeout · way back without a proof for an instance that never started.

## 5. Invariants

| No. | Invariant |
| --- | --- |
| FLO-1 | `next` and `record` have no side effect and no hidden input |
| FLO-2 | An operation is sent only after its intent is stored |
| FLO-3 | Operations that take over data or a run right cannot be built without `StopProof` or `NoHolder` |
| FLO-4 | After the turning point the direction never changes to `back` |
| FLO-5 | `seq` only rises, over direction, attempts and leaders |
| FLO-6 | An operation of class `never` is begun at most once per approval; `read_first` never again without reading |
| FLO-7 | "Epoch ended" is on the server's disk before the stop begins |
| FLO-8 | A running or halted order holds all its locks; a waiting or ended one none |
| FLO-9 (security) | A proof from a person is bound to content, server and random value, and is used once |
| FLO-10 | The build fails if a registered flow has not passed the crash suite |
| FLO-11 | After `never_received` or the end of an order, none of its older messages acts |
| FLO-12 | Before the first step with `in_use`, every server has accepted its whole `NodeOrder`, back steps too; one that is too old stops the order while nothing has changed |

## 6. Patterns

P2 · P3 · P6 · P9 · P11 · P17 of [patterns.md](patterns.md).

## 7. Test cases

| Level | Cases |
| --- | --- |
| 2 | any answer sequence keeps FLO-4 to FLO-6; `record` twice with the same answer |
| 3 | 4.5 for every registered flow |
| 4 | stored runs of the previous version continue |
| 6 | real store and three controllers: leader killed at every intent; the new one asks within 5 s of its election, and starts nothing before the last command ended |
| 7, 8 | move and update on real runtimes with power cut in each phase |
| 13 | planted faults of 4.5; mutations of engine code |

## 8. Phase

| Phase | Arrives |
| --- | --- |
| N1 | engine, crash suite, install, update, restore of application and file on one server |
| N2 | move, start elsewhere, leader change, leases |
| N3 | runtime change, guests of Proxmox |
| N4 | gateways on other servers, sites, network flows |
| N5 | once-proofs from persons, waves |

## 9. Limits

- Real runtimes, shared storage, foreign restarts and side effects such as sent mail are (unproven); a model showed the logic with two servers.
- Writes inside another service before phase 8 are not taken back; closed bindings during the quiet start reduce them.
- A `declared_dead` server that still runs keeps writing its own copy; the data is kept apart, mails may go out twice.
