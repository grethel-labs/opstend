# Pattern catalogue

OpsTend is built from known patterns. This file says which ones, what problem each solves **here**, where it applies, and when not to use it.
A pattern that is not in this list needs a reason in the pull request; a pattern from the "not used" list needs a change of this file first.

Every pattern names its *evidence*: how a reader, or better a machine, sees that it was followed.

## Overview

| # | Pattern | Problem it solves here | Where |
| --- | --- | --- | --- |
| P1 | Ports and adapters | the core must not know Proxmox, apt or authentik | every border of `kernel` and `modules` |
| P2 | Pure core, thin shell | decisions that cannot be tested without a server | every planner, the flow engine, the ledger |
| P3 | Saga with compensation and turning point | a change across servers that stops half way | every flow |
| P4 | Reconciler | state that is only followed up when an event arrives | agent: its own server; control plane: the fleet |
| P5 | Capability instead of system name | "is this Proxmox?" spread over the code | everything above the drivers |
| P6 | Proof as a type, type state | an unsafe order of steps that compiles | data, write access, openings, secrets |
| P7 | Parse, don't validate (newtypes) | unchecked text deep in the program | every border |
| P8 | Observation with three values | "no answer" shown as "healthy" | every statement about the real world |
| P9 | Receipt journal (inbox and outbox) | nobody knows whether a step happened | agent and kernel |
| P10 | Idempotency key | a repeated request acts twice | every request that changes something |
| P11 | Fencing: epoch and term | an old leader or an old server still writes | agent, kernel, storage |
| P12 | Repository with domain commands | SQL and replication leak into the rules | `kernel` store |
| P13 | Anti-corruption layer | foreign fields and quirks spread inwards | one per foreign system |
| P14 | Bulkhead | one slow device stops everything | per node, per external system, per class of work |
| P15 | Retry budget and circuit breaker | endless repetition, locked accounts | every call to something foreign |
| P16 | Ownership mark | clean-up deletes what belongs to somebody else | everything OpsTend creates |
| P17 | One conformance suite per port | the fake is friendlier than reality | every port with more than one implementation |
| P18 | Describe once | page, API, command and Zorec drift apart | object kinds and operations |
| P19 | Supervised tasks | a background task dies unnoticed | every long-running task |

## P1 Ports and adapters

A module declares in `ports.rs` what it needs, in its own words. A driver crate implements it. One place, the composition root of each program, connects both.

```rust
pub trait ContainerRuntime: Send + Sync {
    async fn inspect(&self, id: &InstanceId) -> Observation<InstanceState>;
    async fn stop(&self, id: &InstanceId, grace: Duration) -> Result<StopProof, Failure>;
}
```

**Not when** there is one implementation and no border to the outside: call the function. A trait only for mocking is a sign that P2 is missing.
**Evidence:** dependency test over `cargo metadata`; modules never depend on a driver crate.

## P2 Pure core, thin shell

Planning is a function from values to values. Clock, randomness, files and network come in as values or stay outside. The shell reads, calls the pure function, acts, and stores.

```rust
pub fn next_step(order: &Order) -> Next { /* no clock, no I/O */ }
pub fn record(order: Order, answer: &Answer) -> Order { /* same input, same result */ }
```

**Not when** the work *is* I/O, such as copying a volume. Do not build a pure layer around three lines of glue.
**Evidence:** pure crates have no dependency on tokio, reqwest, rusqlite or `std::fs`, `std::net`, `SystemTime::now`; checked by dependency list and disallowed methods.

## P3 Saga with compensation and turning point

A flow is a list of steps as data. Each step is reversible and has a compensation, or it is the one turning point, or it comes after it and only goes forward.
Before the turning point a failure runs the compensations backwards. After it the flow repeats until it succeeds or asks a person, and never goes back.

```rust
Step { does: Op::FetchData { proof }, undo: Undo::DropCopy, repeat: Repeat::ReadFirst }
Step { does: Op::OpenForAll,         undo: Undo::TurningPoint, repeat: Repeat::Safe }
```

**Not when** one atomic action on one object is enough: that is an order with a single step, without a flow of its own.
**Evidence:** a flow cannot be registered without passing the crash test, which interrupts before, during and after every step.

## P4 Reconciler

Compare desired with observed state, produce the difference as proposals, act on them, look again. Level-triggered: a lost event costs time, never correctness.
On a server the agent reconciles alone what concerns this server. In the control plane a difference becomes a proposal, and a rule decides whether it becomes an order.

```rust
pub fn diff(desired: &[Unit], seen: &Observation<Vec<UnitState>>) -> Vec<Proposal> // Unknown gives no proposal
```

**Not when** a person wants something once (restart, restore): that is an order. A reconciler never deletes data and never widens access.
**Evidence:** property test: applying the proposals and comparing again yields nothing.

## P5 Capability instead of system name

Code above the drivers asks "can you do this?" and gets `{ok, reason, remedy}`, separately for supported, allowed, possible right now, and last observed.

```rust
match node.can(Capability::SnapshotVolume).await {
    Can::Yes => …, Can::No { reason, remedy } => …, Can::Unknown { reason } => …, // read, do not change
}
```

**Not when** inside a driver: a Proxmox driver may of course know Proxmox.
**Evidence:** a source check refuses names of base systems and products above the driver layer.

## P6 Proof as a type, type state

What must be proven before an action is a parameter of that action. The type has private fields, and only the code that holds the evidence can create it.

```rust
pub struct StopProof { kind: StopKind, epoch: Epoch }            // private fields
impl StopProof { pub(crate) fn from_receipt(r: &Receipt) -> Option<Self> { … } }
pub fn hand_over(volume: &Volume, proof: StopProof, next: Epoch) -> HandOver
```

Used for: `StopProof`, `LedgerPermit` (this opening is signed), `VerifiedImage`, `CheckedBackup`, `Secret`.
Type state (`Draft` → `Previewed` → `Approved`) is used where the states are few and known at compile time.
**Not when** the state is loaded from disk: a stored order is an enum, its transitions are checked by one pure function.
**Evidence:** `compile_fail` tests; a proof never implements `Deserialize` or `Default`.

## P7 Parse, don't validate

Text from outside becomes a strict type once, at the border. Inside, a `NodeId`, `ServiceName`, `HostPort` or `RelativePath` is valid because it exists.

```rust
impl TryFrom<String> for ServiceName { type Error = Invalid; … }   // GOOD
fn open(name: &str) { assert!(check_name(name)); … }               // BAD: the next caller forgets it
```

**Not when** a value is only passed through and shown: then it is `ForeignText`, a type that is never interpreted as a command, a template or an instruction.
**Evidence:** wire types live only in `contracts` and the border; fuzz tests on every parser.

## P8 Observation with three values

```rust
pub enum Observation<T> { Known { value: T, source: Source, at: Timestamp, until: Timestamp }, Unknown { reason: UnknownReason } }
```

There is no conversion to `bool` or `Option` and no default. A caller answers both cases.
**Not when** the value is our own desired state: that is not observed, it is stored.
**Evidence:** no `From<Observation<T>>` for simple types; a test walks every status in the API and asks for source and time.

## P9 Receipt journal

The agent writes the request to disk before it acts and the result before it answers. The control plane stores the wish before it sends and the receipt when it arrives.
After any interruption the question is "what became of key K?" with the answers `done(receipt)`, `never_received`, `unclear`.

**Not when** reading: reads have no journal.
**Evidence:** crash test between act and receipt; a second request with the same key returns the first receipt.

## P10 Idempotency key

Every change carries `order/step/attempt`, API calls carry a client key. The same key with the same content returns the same result; the same key with different content is `conflict`.
The step looks first whether its goal is already reached. Each operation states its repeat class: `safe`, `read_first`, `never`.

**Not when** repetition is meaningless to define, e.g. a power cut by a foreign device without read-back: class `never`, then a person decides.
**Evidence:** crash test repeats every step; the class is a required field.

## P11 Fencing

`Term` says which leader speaks. `Epoch` says who *should* write a volume. Every node remembers the highest it has seen and refuses older ones.
A number alone does not stop an old writer: for shared storage, the end must be proven by storage, host or power (`StopProof`).

**Not when** there is a single owner that cannot move.
**Evidence:** tests with a late old leader and a returning old server.

## P12 Repository with domain commands

The store accepts commands such as `accept_order`, `record_receipt`, `claim_epoch` and answers typed questions. Each command is one transaction and one replicated entry.
No SQL, connection or transaction leaves the store crate.

**Not when** tempted to write a generic `get/put/list<T>`: that moves the rules to the callers.
**Evidence:** rusqlite is a dependency of the store crate alone; the same suite runs against every store implementation.

## P13 Anti-corruption layer

One crate or container per foreign system. It knows the wire format, versions and quirks, and returns our types and error kinds. Foreign text goes to the log, never into a decision.

**Not when** the foreign format is the standard we chose ourselves (OCI, OIDC): use the library's types inside the driver, still not above it.
**Evidence:** recorded real answers as test data per version; nobody outside imports a foreign type.

## P14 Bulkhead

Each node and external system has its own queue with a limit, and each class of work (heartbeat, orders, bulk data, reading) its own share. Queues are bounded, and full means `busy`, not "wait for ever".

**Not when** dividing further gives no isolation: no pool per function.
**Evidence:** test with one node that hangs; the others keep their response time. Unbounded channels are a disallowed method.

## P15 Retry budget and circuit breaker

One component repeats calls, nobody else. `unavailable` and `timeout` are repeated with growing pauses and a budget, `rejected` never, `gone` ends. After repeated failure the breaker opens, and the object says so with the time of the next attempt.

**Not when** inside one server between our own parts: there an error is an error.
**Evidence:** the retry helper is the only place allowed to sleep between attempts.

## P16 Ownership mark

Everything OpsTend creates carries the identifier of its owner on the thing itself. Before stopping, deleting or overwriting, the mark is read at the real system and compared. Shared things know their users and go with the last one.

**Not when** the foreign system has no place for a mark: then the driver says so, and deletion needs a person.
**Evidence:** destructive operations take an `OwnedBy` proof (P6), created only by reading the mark.

## P17 One conformance suite per port

Each port has one test suite as a library function. Fake, recording and real system pass the same suite. Third parties run it through `opstend-kit`.

**Not when** a port has one implementation and no fake.
**Evidence:** a fake that is not registered with its suite does not build.

## P18 Describe once

Kind, fields, operations, risk and texts are described in one place per module. Page, API, command, file format and Zorec's tools are derived from it.

**Not when** a page needs its own design (start page, map, console): it is written by hand and uses the same API.
**Evidence:** generated output is compared in the pipeline; an operation without risk, repeat class or way back is refused.

## P19 Supervised tasks

Every long-running task belongs to a supervisor that knows its name, restarts it with a budget, and ends it in order at shutdown. Cancellation is a normal way out and leaves no half state.

**Not when** work finishes within a request: await it.
**Evidence:** bare `tokio::spawn` is a disallowed method outside the supervisor.

## Not used, on purpose

| Pattern | Why not |
| --- | --- |
| Microservices inside the control plane | one team, one state; distribution costs more than it separates |
| Event sourcing as the main store | the order is one record and the audit log is chained; rebuilding state from events adds migrations without a user |
| CQRS with separate read stores | a few thousand objects fit one SQLite file |
| Global event bus between modules | hides who depends on whom; modules meet through objects and ports |
| Dependency injection framework, service locator | the composition root passes values |
| Actor framework | supervised tasks with bounded channels are enough |
| Generic repository, active record | see P12 |
| Plugins as shared libraries | foreign code runs in an envelope, never in our process |
| Two-phase commit | foreign systems do not take part; P3 and P9 do the work |
| Singleton, global mutable state | breaks P2 and the tests |
