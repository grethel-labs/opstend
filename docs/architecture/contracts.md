# Contracts

The types, effects, store commands and ports that several areas share, in Rust, so that they can be built at the same time.
What they **mean** stands in the file of the area; the signed bytes stand in [formats.md](formats.md). Types lie in the crate `contracts`, ports in `ports`, schemas and examples in `contracts/` (C-1 to C-8 of [conventions.md](conventions.md)).
Left out here are derives, comments and maximum lengths. Every `String` has a maximum of 256 bytes, every `Text` of 4 KB, every list of 256 entries, unless another number stands beside it.

## 1. Basic types

```rust
pub struct Uid<K>(Uuid, PhantomData<K>);       // made as version 7, read as 1 to 8; FleetId, NodeId, OrderId, InstanceId, AppId, VolumeId ... are aliases
pub struct Name(String);                       // 1 to 63: a-z 0-9 and -, starts with a letter
pub struct Word(String);                       // 1 to 63: a-z 0-9 _ and ".", for names the program fixes: operations, steps, fields, sub-kinds
pub struct Digest(String);                     // "sha384:..." or, for images, "sha256:..."
pub struct Time(i64);                          // UTC seconds; in JSON RFC 3339
pub struct Seconds(u32);  pub struct Bytes(u64);  pub struct Revision(u64);  pub struct Position(u64);

pub struct History { counter: u32, digest: Option<Digest> }          // None only before the first key entry
pub struct Epoch   { history: History, number: u64 }                 // compare(): Less | Equal | Greater | Fork
pub struct Term    { history: History, number: u64 }

pub enum Observation<T> { Known { value: T, source: Source, at: Time, until: Time }, Unknown { reason: UnknownReason } }
pub enum Source { Node(NodeId), System(Uid<ExternalSystem>), Person(Uid<Person>), Store }
pub enum UnknownReason { Expired, Silent, NotSupported, NotReadYet, Unreadable, Contradiction }

pub enum Can { Yes, No { reason: TextId, remedy: Option<Next> }, Unknown { reason: UnknownReason } }
pub struct OpaqueFields(Vec<u8>);              // canonical JSON object, at most 64 KB; no reading function in pure crates

pub struct Failure { kind: ErrorKind, sub: Option<Word>, text_id: TextId, params: BTreeMap<Word, String>,  // at most 16
                     undone: Vec<Undone>, next: Vec<Next>, retry_after_s: Option<Seconds> }
pub struct Undone { text_id: TextId, params: BTreeMap<Word, String>, complete: bool }
pub struct Next { who: Who, text_id: TextId, params: BTreeMap<Word, String>, operation: Option<Word>, target: Option<Target> }
pub enum Who { Person, Administrator, Program, System, Nobody }       // Nobody: nothing to do, the text says why
pub struct Target { kind: KindName, uid: Uuid }   // KindName: enum of the 35 kinds
```

```rust
pub struct TextId(String);                     // "area.name"; the sentence stands in the texts of the area
pub struct KeyId(Digest);  pub struct ClientKey(String);  pub type FactName = Word;  pub struct Uuid(String);
pub struct Actor { who: ActorKind, session: Option<Uuid>, language: String }
pub enum ActorKind { Person(Uid<Person>), Program(Name), Zorec(Uid<Run>), Rule(Uid<Rule>), System }
pub enum Origin { Person, Rule, Program, Zorec, Tighten }
pub enum Answer { NotNow, Never, Differently(Text) }                         // to a proposal
pub struct Signature { signer: KeyId, method: Method, alg: Alg, value: Vec<u8>, authenticator_data: Option<Vec<u8>>, client_data_json: Option<Vec<u8>>,
                       joint: Option<Joint> }
pub struct Joint { ledger: Digest, once: Digest }                            // one touch for both: formats.md 3.2
pub struct Signed<T> { signed: T, signatures: Vec<Signature> }               // formats.md 3
pub struct Confirm { plan_digest: Digest, proof: Option<Proof> }             // None means click
pub enum Proof { Approval(Signed<OrderList>), Once(Signed<OnceProof>), Ledger(Vec<LedgerEntry>), Both { entries: Vec<LedgerEntry>, once: Signed<OnceProof> } }
pub struct OrderRef { request: Uuid, plan: Digest }
pub struct OrderList { orders: Sorted<OrderRef> }                            // approval/v1
pub struct OnceProof { history: History, orders: Sorted<OrderRef>, grants: Sorted<Grant> }   // once-proof/v1
pub struct Grant { node: NodeId, request: Uuid, content: Digest, value: Vec<u8> }
pub struct LedgerEntry { signed: EntryHead, body: Option<EntryBody>, signatures: Vec<Signature> }
pub struct EntryHead { history: History, no: u64, previous: Option<Digest>, entry_type: EntryType, body: Digest, until: Option<Time>, plan: Option<Digest> }
pub struct EntryBody { salt: Vec<u8>, subject: Option<Target>, content: OpaqueFields }
pub struct Filter { parent: Option<Target>, labels: BTreeMap<Name, String>, text: Option<String> }
pub struct Page { limit: u16, cursor: Option<String> }                       // limit 1 to 500
pub struct Event { position: Position, target: Target, revision: Revision, gone: bool }
pub struct Found { node: NodeId, native_id: String, kind: KindName, mark: Option<Mark>, state: InstanceState }
pub struct MemoryFact { total: Bytes, own_use: Bytes, reserve: Bytes, claimed: Bytes, free: Bytes }
pub struct PointFact { point: Uid<BackupPoint>, at: Time, verified: bool, place: Target }
pub enum VolumeWay { Clone, Replicate, CopyFiles, None { reason: TextId } }
pub enum PowerState { On, Off, Unknown }
pub enum Method { Passkey, CommandLine, Code, Node }   pub enum Alg { Es256, EdDsa, Rs256, MlDsa65 }
pub enum ErrorKind { Invalid, Unsupported, Denied, NeedsApproval, NotFound, Gone, Conflict, TooOld, Aborted, Busy, Rejected, Unavailable, Timeout, Failed }
pub struct Refused { kind: ErrorKind, sub: Option<Word> }
```

Every signed type also has the fields `format` and `fleet`; `format` accepts its own name only. `Sorted<T>` is a list in the order [formats.md](formats.md) demands, each key once; another order is refused, not repaired.
`Signature::made_over(purpose, digest)` applies the rule of `joint` and says over which digest the signature must have been made. Every `Verifier` starts with it.
**Unknown fields** are refused in what a person or leader signs. `EntryHead`, `EntryBody`, `Receipt` and `Failure` with what they hold keep them in `unknown`, so digests still fit after an update or its way back. Such a field is passed on and never changes a decision.
A failure over HTTP is the type `Problem` of [api.md](api.md) 3; `Failure` is the one inside. `Problem.next` is a `NonEmpty<Next>`, a list that cannot be built without an entry; `Failure.next` may be empty.
`Fork` means equal counter and other digest. It is never treated as less or greater.
`Effect` is the closed enum with one variant per row of 5. `AnyObject` is the closed enum with one `Object<K>` per kind that has a form; it writes `kind`, `EntryType` the one of the ten types in [security.md](security.md) 2.2, `Purpose` the one of the rows in [formats.md](formats.md) 2. `LedgerView` is the trait by which types here ask the checked ledger: `node_key(node)`, `entry(no)`, `is_closed(no)`, `declares_dead(no)`. Only `LedgerState` of the crate `ledger` implements it, and only `Ledger::verify` makes one.
**JSON:** structs are objects with `snake_case` names, and fields of the types `Seconds` and `Bytes` end in `_s` and `_bytes`. Enums without fields are texts. Enums with fields are objects with the variant in `kind` (C-2); a single unnamed value stands in `value`, such as `{"kind": "node", "value": "…"}`. So no variant has a field of its own called `kind`. `Option` is left out when empty.

## 2. Objects, changes, orders

### 2.1 Object head

```rust
pub struct Object<K> { name: Name, uid: Uid<K>, revision: Revision, generation: u64, parent: Option<Target>,
    managed_by: Option<Target>, spec: K::Spec, status: K::Status, binding: Option<Binding>, deleting: Option<OrderId>, holds: Vec<Hold>, unknown: OpaqueFields }
pub struct Binding { system: Uuid7, native_id: String, mark: Mark }
pub struct Mark { fleet: FleetId, owner: Target, created_by: OrderId }
pub struct VolumeMark { mark: Mark, volume: VolumeId, package: String, class: DataClass, epoch: Epoch }   // DataClass: Keep | Download | Cache; storage.md 2.1
pub struct Hold { by: Target, reason: TextId, until: Option<Time> }
pub struct Condition { kind: Word, state: Observation<bool>, text_id: TextId, params: BTreeMap<Word, String>, waits_for: Option<Target>, helps: Option<Word> }
```

| Rule | |
| --- | --- |
| One writer | orders write `spec`, only the owning module writes `status` |
| Claim | a module that needs something of another kind creates an object of that kind; the owner fills its `status` |
| Statement | an expired `Known` is read as `Unknown { Expired }` |
| Strict | an unknown field is `invalid` in a request and kept in `unknown` in stored data |
| Size | 64 KB; larger is refused, never shortened. Long texts are files addressed by digest |
| Mark without object | shown and assignable, never deleted automatically |

### 2.2 Change and plan

```rust
pub enum Change {
    Create { object_kind: KindName, name: Name, spec: OpaqueFields },
    Update { target: Target, expected: Revision, patch: OpaqueFields, remove: Vec<String> },   // RFC 7396 on spec; what it writes as null stands in `remove` as JSON pointer
    Delete { target: Target, expected: Revision, keep_data: bool },
    Invoke { target: Target, expected: Option<Revision>, operation: Word, input: OpaqueFields },
}
```

An order holds 1 to 64 changes of one or more kinds. `describe` checks each against its schema; the module turns it into its own strict type before `plan`.

```rust
pub struct View { at: Time, objects: Vec<AnyObject>, facts: Vec<Answered>, ids: Vec<Uuid7> }          // Answered { query: FactQuery, answer: Observation<Fact> }
pub enum FactQuery {
    Object(Target), ByParent { object_kind: KindName, parent: Target },
    Capability { node: NodeId, key: Word }, Memory(NodeId), Image { node: NodeId, digest: Digest },
    VolumeWay { volume: VolumeId, to: NodeId }, NewestPoint(Target), Reach { target: Target, circle: Word }, Ledger(Target),
}
pub enum Fact { Object(AnyObject), Objects(Vec<AnyObject>), Can(Can), Memory(MemoryFact), Present(bool), Way(VolumeWay), Point { newest: Option<PointFact> }, Reach(bool), Entry { no: Option<u64> } }

pub struct Plan { steps: Vec<Step>, back: Vec<BackStep>, premises: Vec<Premise>, effects: Vec<Effect>, locks: Vec<Lock>, claims: Vec<Claim>,
    ledger: Vec<LedgerDraft>, once: Vec<OnceNeed>, lines: Lines, duration: Seconds, way_back: WayBack, tightens: bool }
pub struct Premise { target: Target, revision: Revision }
pub struct Lock { target: Target, mode: LockMode }                           // Alone | Shared
pub enum Claim { Memory { node: NodeId, owner: Target, ram: Bytes, gpu: Option<(Name, Bytes)>, until: Option<Time> }, IdRange { node: NodeId, owner: Target, size: u32 } }
pub struct LedgerDraft { entry_type: EntryType, subject: Option<Target>, content: OpaqueFields, until: Option<Time>, says: TextId }
pub struct OnceNeed { node: NodeId, step: Word, content: Digest }
pub struct Lines { interruption: Line, data: Line, openings: Line, way_back: Line, cost: Line }   // Line { text_id, params }
pub enum WayBack { Exact, Compensating, None }
```

The digest of a plan covers the changes and the risk too: [formats.md](formats.md) 6. The risk is the highest of all effects, those of the plan and of each step in both directions; an area may raise it. A plan that does not show an effect of a forward step in its own `effects` has no digest.

**How facts reach pure code:** the module lists them in `needs`, the kernel reads them from the store, the agents or another area, and calls `plan` with the result. `plan` may ask once more by returning `Err(NeedMore(Vec<FactQuery>))`, at most three times. A missing fact is `Unknown`, never left out: `View::fact(query)` gives `Unknown` also for an expired answer and for one that does not fit the question.

### 2.3 Order and step

```rust
pub struct Order { id: OrderId, number: u64, wish: Wish, preview: Plan, plan_digest: Digest, risk: Risk, approvals: Vec<Approval>, state: OrderState,
    run: Option<OrderRun>, outcome: Option<Outcome>, left_to_do: Vec<Next>, undo_until: Option<Time>, successor: Option<OrderId> }
pub struct Wish { changes: Vec<Change>, flow: Word, flow_version: u16, requested_by: Actor, origin: Origin, reason: Text, because_of: Option<Uid<Finding>>,
    not_before: Option<Time>, in_window: Option<Uid<Window>>, bundle_day: Option<Time>, parent: Option<OrderId> }
pub struct Approval { by: Uid<Person>, how: ApprovalKind, plan_digest: Digest, at: Time, void: Option<Time> }     // Click | Passkey | CommandLine | Rule
pub enum OrderState { Waiting(WaitFor), Running, Returning, Halted { reason: Failure, buttons: Vec<Button>, tries_again: Option<Time> }, Ended }
pub enum WaitFor { Person, Window, Lock(OrderId), Node(NodeId), Memory(NodeId), Date(Time) }
pub enum Button { Resume, GoBack, ServerGone(NodeId), AcceptAsIs }
pub enum Outcome { Succeeded(Success), TakenBack, Failed { left: Left, cut_off_by: Option<OrderId> }, Declined(Answer), Resolved, Superseded }   // Left: Unchanged | Unclear
pub struct Success { changed: NonEmpty<Changed>, measured: NonEmpty<Measured> }   // private; `of` and reading refuse it unless each target was measured later than its last change
pub struct Changed { target: Target, at: Time }
pub struct Measured { target: Target, what: Line, source: Source, at: Time }      // what a person says is no measurement: results.md 1
pub enum Risk { Light, Noticeable, Serious }

pub struct Step { name: Word, target: StepTarget, does: Operation, kind: StepKind, repeat: Repeat, observe: Option<Operation>, in_use: bool,
    limit: Seconds, patience: Seconds, bounds: Vec<Bound>, needs: Vec<FactName>, proof: Option<ProofNeed>, effects: Vec<Effect> }      // ProofNeed: Entry(EntryType) | Once
pub struct BackStep { step: Step, if_intended: Word }
pub enum StepTarget { Kernel, Node(NodeId) }
pub enum StepKind { Reversible, Turning, ForwardOnly }
pub enum Repeat { Safe, ReadFirst, Never }
pub struct Bound { field: Word, allowed: BoundSet }                          // OneOf(Vec<String>) | Range(u64, u64)
pub struct StepKey { order: OrderId, direction: Direction, step: Word, attempt: u32 }
```

```rust
pub struct OrderRun { flow: Word, version: u16, steps: Vec<Step>, back: Vec<BackStep>, direction: Direction, cursor: u16, attempt: u32, seq: u64,
    intents: Vec<Intent>, facts: BTreeMap<FactName, StepFacts>, turned: bool, owed: Vec<StepKey>, paused: Option<Paused>, cancel: bool }
pub struct Intent { key: StepKey, seq: u64, term: Term, at: Time, answer: Option<StepAnswer> }
pub enum Paused { Waiting { on: WaitFor, until: Option<Time> }, Halted { reason: Failure, buttons: Vec<Button>, tries_again: Option<Time> } }
pub enum Direction { Forward, Back }
pub enum StepAnswer { Became(Became), Observed(Seen), Stored(StepFacts), Refused(Failure), Silent }   // Seen: Already(StepFacts) | NotYet | Unknown
```

`Operation` is one closed enum with a variant per row of 8 and of later slices; each variant has an own input struct. So a step with missing fields does not compile.

### 2.4 Receipts and proofs

```rust
pub struct Receipt { fleet: FleetId, node: NodeId, key: StepKey, seq: u64, begun: bool, result: StepResult, content: Digest,      // StepResult: Ok(StepFacts) | Failed(Failure)
    started_at: Time, ended_at: Time, boot_id: Uuid }
pub type SignedReceipt = Signed<Receipt>;
pub enum Became { Done(Box<SignedReceipt>), Running, NeverReceived, Unclear }     // NeverReceived only after the tombstone is on disk
pub enum StepFacts { None, Instance(Observation<InstanceState>), EpochEnded(EpochEnd), Images(Vec<Digest>), Check(CheckResult), Powered(PowerState),
    Carries { service: Uid<Service>, address: String, epoch: Epoch }   // receipt of net.switch and net.open; gateways believe only it
    /* later slices add variants */ }
pub struct NodeOrder { fleet: FleetId, term: Term, order: OrderId, plan_digest: Digest, flow: Word, version: u16, node: NodeId, deadline: Time,
    proofs: Vec<ProofRef>, steps: Vec<NodeStep> }                             // ProofRef: Entry(u64) | Once(OrderId); sent as Signed<NodeOrder>
pub struct NodeStep { name: Word, direction: Direction, does: Operation, bounds: Vec<Bound>, epochs: Option<(Epoch, Epoch)>, expected_mark: Option<Mark>, effects: Vec<Effect> }   // lowest and highest epoch this step may carry
pub struct StepCall { session: Uuid, key: StepKey, seq: u64, values: BTreeMap<Word, String>, evidence: Vec<StopEvidence> }
pub struct LeaseRecord { subject: Target, epoch: Epoch, node: NodeId, last_request: Time, waited_from: Time, stop_grace: Seconds, term: Term }
pub struct EpochEnd { subject: Target, epoch: Epoch, ended: Ended, started_ever: bool }
pub enum Ended { Clean, Killed }                                             // all a driver may say

pub trait Verifier: Send + Sync { fn verify(&self, purpose: Purpose, digest: &Digest, signature: &Signature) -> Result<KeyId, Refused>; }   // also follows `joint`

pub enum StopEvidence { Receipt(SignedReceipt), Lease(Signed<LeaseRecord>), Declared { closes: u64 } }
pub struct Leader { term: Term, key: KeyId }                                  // known from checked leader grants; without one no lease proves anything
pub struct Expected<'a> { fleet: FleetId, subject: Target, epoch: &'a Epoch, holder: NodeId, history: &'a History, now: Time, leader: Option<&'a Leader>, ledger: &'a dyn LedgerView }
pub struct Nobody<'a> { fleet: FleetId, subject: Target, earlier: &'a [(NodeId, Epoch)], ledger: &'a dyn LedgerView }   // for NoHolder: each earlier holder signed the end of its epoch or of a higher one
impl StopProof { pub fn verify(evidence: &StopEvidence, by: &dyn Verifier, expected: &Expected) -> Result<StopProof, Refused> }
```

`StopProof`, `NoHolder`, `LedgerPermit`, `CheckedBackup`, `OncePermit`, `DeletePermit`, `Fence` and `OwnedBy` have private fields, one public `verify` each, and neither `Deserialize` nor `Default`. Stored and sent is only the evidence. `Declared` names the ledger entry `close` of the server, which carries the person's signature; it says `dead: true` and ended the newest entry of the server, and the node must have no key in force any more. `StopProof::verify` accepts exactly the expected epoch.

## 3. Traits of the control plane

`Pending<'a, T>` is the boxed future of P1 in [patterns.md](patterns.md) and lies in `ports`. Below, `-> async T` stands for it, and `R<T>` for `Result<T, Failure>`.

```rust
// flow: pure
pub struct Flow { name: Word, version: u16, arrange: fn(&Plan) -> R<Plan> }   // checks that the plan has the steps of this flow in order
pub fn start(flow: &Flow, order: OrderId, plan: &Plan, now: Time) -> R<OrderRun>;
pub fn next(run: &OrderRun, now: Time) -> Action;
pub enum Action { Ask(StepKey, u64), Send(StepCall), Commit(Operation), Wait(WaitFor, Option<Time>), Halt(Failure, Vec<Button>), End(Outcome) }
pub fn record(run: OrderRun, key: &StepKey, answer: StepAnswer, now: Time) -> OrderRun;
pub fn request(run: OrderRun, what: Request) -> R<OrderRun>;   // Cancel | Resume | GoBack | ServerGone(StopEvidence) | AcceptAsIs
pub fn flows() -> &'static [Flow];

pub trait Module: Send + Sync {
    fn describe(&self) -> &'static AreaDescription;
    fn check(&self, old: Option<&AnyObject>, new: &AnyObject) -> R<()>;              // pure
    fn needs(&self, change: &Change) -> Vec<FactQuery>;                              // pure
    fn plan(&self, change: &Change, view: &View) -> Result<Plan, PlanError>;         // pure; NeedMore | Failure
    fn reconcile(&self, uid: Target, view: &View) -> Reconciled;                     // pure; Done | Later(Time) | Propose(Change) | Blocked(Condition)
    fn can(&self, operation: Word, target: Target) -> async Judgement;
    fn discover(&self, node: NodeId) -> async R<Vec<Found>>;
    fn may_go_down(&self, target: Target, time: Seconds) -> async GoDown;            // Yes | No(reason) | WaitsFor(Target) | Unknown
}
pub trait Store: Send + Sync {
    fn apply(&self, command: Command, actor: Actor) -> async R<Applied>;             // Applied { position, revision }
    fn get(&self, target: Target) -> async R<Read<AnyObject>>;                       // Read { value, freshness: Leader | Local, position }
    fn list(&self, kind: KindName, filter: Filter, page: Page) -> async R<Read<Vec<AnyObject>>>;
    fn order(&self, id: OrderId) -> async R<Read<Order>>;
    fn changes(&self, since: Position) -> async R<EventStream>;                      // `gone` if no longer held
    fn snapshot(&self) -> async R<SnapshotFile>;
}
pub struct AreaDescription { area: Word, kinds: Vec<KindName>, operations: Vec<OperationDescription>, facts: Vec<Word> }
pub struct OperationDescription { name: Word, on: KindName, input_schema: Word, role: Word, risk: Option<Risk>, effects: Vec<Word>, repeat: Repeat, way_back: WayBack, measured: TextId, page: Word }
pub struct Judgement { can: Can, stage: Stage }                                      // Supported | Allowed | Ready | Observed
pub struct Preview { plan: Plan, plan_digest: Digest, risk: Risk, needs: Vec<ProofNeed>, obstacles: Vec<Failure>, expires: Time }
pub enum When { Now, Window, At(Time) }   pub enum HaltLevel { Automation, Changes, Everything }
pub struct ChangeNote { order: Option<OrderId>, at: Time, actor: Actor, text_id: TextId, params: BTreeMap<Word, String> }
// EventStream: stream of R<Event>; SnapshotFile: path and digest of a file in the form snapshot/v1. Command: one variant per row of 6.
// `simulate` arrives in N5; RuleDraft is the spec of `Rule`, QuestionsDelta { before, after, examples[] }.

pub trait Kernel: Send + Sync {
    fn preview(&self, changes: Vec<Change>, actor: &Actor) -> async R<Preview>;      // stores nothing
    fn submit(&self, wish: Wish, key: ClientKey, confirm: Option<Confirm>, actor: &Actor) -> async R<OrderId>;
    fn answer(&self, order: OrderId, answer: OrderAnswer, actor: &Actor) -> async R<()>;   // Approve(Confirm) | Decline(Answer, Text) | Cancel | Button(Button) | SetTime(When)
    fn undo(&self, order: OrderId, actor: &Actor) -> async R<OrderId>;
    fn can(&self, operation: Word, targets: Vec<Target>, actor: &Actor) -> async Vec<Judgement>;
    fn simulate(&self, rule: RuleDraft, days: u16) -> async R<QuestionsDelta>;
    fn halt(&self, level: HaltLevel, scope: Option<Target>, reason: Text, actor: &Actor) -> async R<()>;
    fn release(&self, halt: Uid<Halt>, actor: &Actor) -> async R<()>;
    fn what_changed(&self, target: Target, since: Time) -> async R<Vec<ChangeNote>>;
    fn watch(&self, kinds: Vec<KindName>, since: Position) -> async R<EventStream>;
}
```

## 4. `AgentLink`

| Function | Input → output | Errors |
| --- | --- | --- |
| `hello` | `versions[], grant? {history, term, leader, roster_no, signatures[]}, rosters[], known_marks, ended_orders[]` → `node, versions[], marks, boot_id, addresses[], sure: bool, session` | `conflict/stale_term`, `too_old` |
| `capabilities` | `keys[]` → `Can` each | – |
| `ask` | `session, [(StepKey, seq)]` → `Became` each | – |
| `run` | `NodeOrder` once, then `StepCall {session, key, seq, values, evidence[]}` → `SignedReceipt` or running | those of [agent.md](agent.md) 3.2 |
| `cancel` | `session, key` → accepted | `not_found` |
| `close_order` | `session, order` → last receipts, all steps ended | `busy` |
| `put_desired` | `area, entries[], revision, signature` → revision | `conflict/stale_term`, `invalid`, `needs_approval/proof_missing` |
| `read_desired` | `area` → `desired, applied, effective` per entry | – |
| `watch` | `since` → stream of changed facts | `gone` |
| `challenge` | `order, content[]` → `value, until` each | `busy` |
| `redeem` | `Signed<OnceProof>` → stored permits | `rejected/signature`, `needs_approval/proof_missing` |
| `append_ledger` | `entries[]` → highest number | `rejected/signature`, `conflict` |
| `report_rights` | → signed `{node, history, subjects[] {subject, highest, ended, role: live / branch / none, data_at}}` | – |
| `open_stream` | `console / logs / file / volume, ticket` → stream | `denied`, `needs_approval/proof_missing` |

From the agent to the leader:

| Function | Input → output | Errors |
| --- | --- | --- |
| `join` | `code, node_key, name, addresses[], base_system, versions[]`, signed with the new node key → `waiting`, later all `LedgerEntry` ([ledger.md](ledger.md) 5) | `gone` (code used or too old), `rejected/signature`, `too_old`, `busy` |
| `may_start` | `value, [(subject, epoch)]` → signed `{value, term, answers[]: yes / no / grant_first}` | `unavailable/no_leader` |
| `renew` | `value, [(subject, epoch)]` → signed `{value, term, subjects[]}`, only after a majority was reached following the request | `unavailable/no_leader` |

In S1 exist `hello`, `ask`, `run`, `cancel`, `close_order`, `capabilities`, `watch`.

## 5. Effects

Closed list. The module states them, the kernel computes the risk, and the agent computes its own ones from the operation and refuses if they differ. `Effect::risk` and `Effect::permission` hold the two right columns, and a test compares the list of names with this table. **Proof:** `–` nothing on a server; a number is the row of the allowlist ([agent.md](agent.md) 4.1); otherwise the ledger entry, or `once`.

| Effect | Fields | Risk | Proof |
| --- | --- | --- | --- |
| `reads` | `target, what` | light | 1 |
| `renames` | `target` (name, label, schedule, note) | light | – |
| `starts` | `instance, role, epoch` | light | 3 |
| `interrupts` | `target, duration_s, people: bool` | light; whole server noticeable | 3 |
| `tightens` | `subject, side` | light | 2 |
| `halts` | `level, scope` | light; `everything` serious | 2; `once` |
| `releases_halt` | `halt` | noticeable, only a person | – |
| `installs` | `package, version?, digest, publisher?` (missing: unknown) | noticeable | 4; unknown publisher `package` |
| `sets_value` | `target, field` | noticeable | 6 |
| `runs_action` | `target, action, writes` | noticeable if it writes, else light | 6 |
| `uses_place` | `target, node, deputy` | noticeable; no deputy serious | 3; `node` |
| `opens` | `subject, side, target, direction, size` | small noticeable, large serious | 5; `opening` |
| `lowers_distance` | `subject, distance, until` | serious | `opening` |
| `replaces_data` | `volume, old_kept_until` | noticeable | 8 |
| `deletes` | `target, final: bool` | `final` serious, else noticeable | `once` or `close`; 8 |
| `cleans_up` | `target` (caches, replaced data) | light | 8 |
| `shortens_keeping` | `target, from_s, to_s` | serious | `once` |
| `gives_volume` | `volume, to_owner` | serious | `once` |
| `prepares_disk` | `disk` | serious | `once` |
| `admits_node` | `node, role, deputies[]` | serious | `node` |
| `removes_node` | `node, dead` | serious | `close` |
| `changes_person` | `person, rights[] (new ones), sudo, on_nodes` | serious; without new rights noticeable | `account` for servers and for `sudo`, else – |
| `changes_key` | `key, how` | serious | `key` |
| `trusts` | `publisher, trust` (five kinds of [security.md](security.md) 2.3) | serious | `publisher` |
| `grants_program` | `program, rights[]` | serious | `opening` |
| `reveals_secret` | `reference` | serious | – |
| `renews` | `target` (certificate, access, node for its keys) | light | 9 |
| `runs_command` | `node, class: reading / changing / console, in_window` | reading noticeable, else serious; inside an open command window noticeable | `opening`; `once` for changing and console without it |
| `changes_network` | `node, cuts_management: yes / no / unknown, widens` | noticeable; `yes` and `unknown` serious | 5; `once` if it cuts or widens |
| `changes_device` | `system, object` | noticeable | `opening` of the driver |
| `updates_system` | `node, restart, way_back` | noticeable | 7 |
| `removes_packages` | `node, names[]` | serious | `once` |
| `goes_below_floor` | `target, version` | serious | `once` |
| `creates_guest` | `node, template` | noticeable | 10 |
| `adopts` | `guest, mode` | noticeable | 10 |
| `updates_opstend` | `part, version` | noticeable | 4 |
| `sends_out` | `target, data_class` | noticeable | – |
| `costs` | `amount` (smallest unit)`, currency` | noticeable; above the limit it always asks | – |
| `exceeds_memory` | `instance, node, missing_bytes, may_end[]` | serious; `start_order` and `claim` take more than the budget only with it ([options.md](options.md) 5) | `once` |

A new effect is a new row here, a new variant, and a class in the allowlist, in the same pull request. An update of an application has `installs`, `interrupts` and `replaces_data`; the highest risk counts.

## 6. Store commands

One command is one atomic entry. Every command has `at: Time` and its new identifiers inside.

| Command | Fields | Refused when |
| --- | --- | --- |
| `submit_order` | `order, client_key, entries[]` (ledger entries this confirmation signs) | same key with other content; an entry as in `append_ledger` |
| `approve_orders` | `[(order, plan_digest, approval)], entries[]`; changed orders are skipped and named. If an entry belongs to a changed one, nothing is stored and the page asks again | as above |
| `decline_order` | `order, answer, reason` | not `waiting` |
| `set_order_time` | `order, when: now / window / at` | not `waiting` |
| `start_order` | `order, locks[], claims[], premises[], cuts_off[]` | lock taken by an order not in `cuts_off`, claim too large, premise changed, approval void, level of halt |
| `pause_order` | `order, WaitFor` | a step with `in_use` was intended |
| `record_intent` | `order, key, seq, term` | not the next step, order not running |
| `record_answer` | `order, key, answer, status[]` | key unknown |
| `halt_order`, `continue_order` | `order, reason, buttons`; `order, request` | button not offered |
| `end_order` | `order, outcome, successor?` | a step is unsettled, except with `accept_as_is`, `server_gone` or an entry in `owed[]` |
| `grant_run_right` | `subject, expected_epoch, holder, evidence: Stop / NoHolder / Branch` | [kernel.md](kernel.md) 4.3 |
| `release_run_right` | `subject, expected_epoch, evidence: Stop` → `none`, `last_holder` stays | as above |
| `adopt_run_right` | `subject, reports[]` | right is not `unknown`; a server neither heard nor dead |
| `void_approvals` | `person` → their waiting orders go to `waiting(person)` | – |
| `claim`, `release_claim` | `Claim` | budget exceeded, range used or retired |
| `append_ledger` | `entries[]` without an order: suspending a key, new history | number, previous digest or signature wrong |
| `put_invitation`, `use_invitation` | `code as digest, site, role, by, until`; `code, node_key` | used, or too old |
| `set_voter_roster` | `voter_roster {roster_no, voters[], previous, signatures[]}` | more than one vote changed, no majority of the one before |
| `put_rule`, `put_window`, `put_note`, `set_halt`, `release_halt` | `object, expected: Revision` | revision differs |
| `report_status` | `module, upserts[] (kind, uid, status, conditions), gone[]` | module does not own the kind, or names a field of `spec` |
| `put_account` | `emergency or program account, secrets as digests` | revision differs |
| `put_session`, `end_sessions` | `session, person, until, digest`; `person or session` | – |
| `put_settings` | `person, own settings` | – |
| `remember_key` | `client_key, digest, answer, until` | – |
| `archive_orders` | `orders[]` | one of them has not ended |

`report_status` creates and changes objects that nobody orders: `Finding`, `Incident`, `BackupPoint`, `Disk`, `NetObject`, found guests, facts of a `Node`.

## 7. Driver ports

Every function returns `Pending<R<…>>`; only the value is shown. Every port has `capability(key: Word) -> Can`. Errors of all: `unsupported, unavailable, timeout, failed`; of changes also `busy`. Ports of [storage](storage.md) 3, [backup](backup.md) 3, [network](net.md) 3.1, [devices](devices.md) 3, [secrets](secrets.md) 3 and [identity](identity.md) 3 stand there and take the same form.

**`ContainerRuntime`** and **`MachineDriver`**

| Function | Input → output | More errors |
| --- | --- | --- |
| `fetch` | `image: ImageRef` → `Digest` | `rejected/signature`, `unavailable/exhausted`, `gone` |
| `apply` | `InstanceDefinition` (or `MachineDefinition`), `mark` → `native_id`; stopped, no autostart | `invalid`, `conflict/identity_mismatch`, `unavailable/exhausted` |
| `start` | `instance, quiet: bool` → `()` | `not_found` |
| `stop` | `instance, grace` → `Ended` | – |
| `inspect` | `instance` → `Observation<InstanceState>` | – |
| `watch` | → stream of `(instance, InstanceState)` | – |
| `remove` | `instance, mark` → `()`; gone already is success | `conflict/identity_mismatch` |
| `exec` | `instance, unit, argv[], stdin?, limit` → `code, out, err` (1 MB each); ending it ends the whole tree | `denied` |
| `logs`, `console` | `instance, since?` → stream | – |
| `find` (machines) | → `Found[]` | – |
| `snapshot, rollback, clone, reset, migrate` (optional) | `instance, name or node` → receipt | – |

Drivers never see an epoch: the agent compares it before the call.

**Which thing is meant:** before each of these functions except `fetch`, `find` and `watch`, mark and `native_id` are compared at the real thing ([machines.md](machines.md) 1).

**Capabilities of a runtime.** Closed list: a new one is a new row here.

| Key | `yes` means | Asked by |
| --- | --- | --- |
| `udp` | UDP ports can be passed on | preview of a publication |
| `caller` | the application can see who asks | `caller` of a `Service`, `allowed_from` |
| `gateway` | a gateway can run in it | place of a `Gateway` |
| `copy_running` | data can be copied while it runs | phase 1 of a move, backup `live` |
| `trial_egress` | a trial reaches its named targets | trial |
| `exec_beside` | a command runs beside it with its data | package actions, export |
| `console` | a console can be opened | console |
| `snapshot` | the whole can be held and brought back | way back of a system update |
| `own_machine` | it makes a machine for one application | place |

The suite of a driver proves each answer at the real runtime: `yes` by doing it, `no` by trying it and failing, each `no` with its remedy. It builds the driver as the program does. The build fails for a key that nothing asks for. The table of answers in the guide is generated from this.

**Base system**

| Port | Functions |
| --- | --- |
| `Packages` | `sources() -> Source[]` · `set_source(Source)` · `pending() -> {updates[], removals[], restart}` · `install([(name, digest)])` · `upgrade(set)` · `held()` |
| `Services` | `read(unit) -> UnitState` · `put_unit(unit, text)` · `start(unit)` · `stop(unit, grace) -> Ended` · `enable(unit, bool)` · `watch()` |
| `Power` | `boot_id()` · `generation() -> Option<Uuid>` · `restart(at)` · `off()` · `suspend()` · `inhibit(reason) -> Guard` |
| `Rollback` | `mark() -> Point` · `return_to(Point)` · `way() -> Snapshot / BootEntry / OldVersion / None` |
| `Filter` | `read() -> Rules` · `apply(Rules)` as a whole · `counters()` |
| `Disks` | `list()` · `health(disk)` · `free(path)` · `prepare(disk, OncePermit)` |
| `Accounts` | `read()` · `apply(Account[])` as a whole · `may_sudo(person, session) -> bool`, asked in the PAM step `account`, fails closed; sign-in refuses a uid that two names share ([identity.md](identity.md) 4.5) |
| `Time` | `plausible() -> Observation<bool>` · `sources()` |
| `Logs` | `read(unit, since, max)` · `follow(unit)` |
| `Mac` | `mode()` · `load(profile)` · `denials(since)` |
| `Limits` | `set(instance, min, low, max)` · `pressure()` · `kills(since)` |
| `Lease` | `arm(subject, address, until, grace)` · `state(subject)` · `capability` is `No` without guard and watchdog |
| `Enclosure` | `apply(instance, permits[])` · `read(instance)` · `probe(instance) -> holds / leaks{sides} / unknown` · `tighten(instance, side)` |

| Family | Packages; services | Mac | Way back of an update |
| --- | --- | --- | --- |
| Proxmox, Debian, Ubuntu | apt; systemd | AppArmor | old kernel entry; with ZFSBootMenu a copy of the root |
| Red Hat, Fedora | dnf or image; systemd | SELinux | `dnf history`, previous image |
| SUSE | zypper or image; systemd | either | snapshot |
| Alpine | apk; OpenRC | AppArmor if present | `unsupported` |
| Arch | pacman, only whole; systemd | AppArmor if present | cached packages |

One driver per family passes the same suite. Facts come, best first, from API, own file, machine-readable output, text in `LC_ALL=C`.

## 8. Operations of slice S1

S1 is one order: command line → control plane → agent → a container runs → receipt. The agent is killed at every point, and afterwards everything agrees. In it exist one controller, one server, the emergency account, the role `controller` set at setup, no volumes, no secrets, no address.

```rust
pub struct ImageRef { repository: String, digest: Digest }
pub struct InstanceDefinition { instance: InstanceId, application: AppId, release: u32, role: Role, id_range: Option<IdRange>, units: Vec<UnitDefinition>, stop_grace: Seconds }
pub struct UnitDefinition { name: Name, image: ImageRef, command: Vec<Text>, environment: BTreeMap<String, Text>, mounts: Vec<Mount>, after: Vec<Name>,
    memory_low: Bytes, memory_max: Bytes, tasks_max: u32, read_only: bool, health: Option<Check> }
pub struct Mount { volume: VolumeId, folder: Name, path: String, write: bool }        // empty in S1
pub enum Check { Http { port: u16, path: String, status: Vec<u16> }, Tcp { port: u16 }, Command { unit: Name, argv: Vec<Text> } }
pub struct CheckResult { passed: bool, seen: String, took_ms: u32 }
pub struct InstanceState { phase: Phase, units: Vec<UnitState> }                        // Phase: Missing | Prepared | Running | Stopped
pub struct UnitState { name: Name, running: bool, since: Time, restarts: u32, ended: Option<EndedBy>, memory: Bytes }
pub struct EndedBy { by: EndReason, how: Ended, code: i32, at: Time }                   // Itself | Person | Shutdown | Unknown
pub struct IdRange { start: u32, size: u32 }
pub enum Role { Live, Pilot, Trial, Kept(KeptAs), Build }                               // Replaced | Branch
pub enum Operation { ImageFetch { images: Vec<ImageRef> }, InstancePrepare { definition: InstanceDefinition, mark: Mark }, InstanceStart { instance: InstanceId, epoch: Epoch, quiet: bool },
    InstanceInspect { instance: InstanceId } /* and so on: one variant per row below, with its input; `kind` in JSON is the name of the row */ }
```

| Operation | Runs on | Input → facts | Repeat · observe | Effects | Limit |
| --- | --- | --- | --- | --- | --- |
| `claim_memory` | kernel | `Claim` → – | `safe` | – | – |
| `image.fetch` | node | `images: Vec<ImageRef>` → `Images` | `safe` | `installs` | 30 min |
| `instance.prepare` | node | `definition, mark` → `Instance(Prepared)` | `safe` | `installs` | 2 min |
| `grant_run_right` | kernel | `subject, expected_epoch, holder, evidence` → epoch | `safe` | – | – |
| `instance.start` | node | `instance, epoch, quiet: false` → `Instance(Running)` | `safe` · `instance.inspect` | `starts` | 2 min |
| `check.inside` | node | `instance, checks: Vec<Check>, until_passed: Seconds` → `Check` | `safe` | `reads` | as given |
| `instance.stop` | node | `instance, epoch, grace` → `EpochEnded` | `safe` | `interrupts` | grace + 1 min |
| `instance.stop_proof` | node | `instance, epoch` → `EpochEnded`, also if it never started | `safe` | `reads` | 10 s |
| `instance.remove` | node | `instance, mark` → – | `safe` | `cleans_up` | 2 min |
| `instance.inspect` | node | `instance` → `Instance` | `safe` | `reads` | 10 s |

| Flow of S1 | Steps | Back |
| --- | --- | --- |
| `install` (short) | `claim_memory` → `image.fetch` → `instance.prepare` → `grant_run_right(NoHolder)` → `instance.start` → `check.inside` | `instance.stop` → `release_run_right` (both if the grant was intended) → `instance.remove` → `release_claim` |
| `stop` | `instance.stop` (turning) | – |
| `start` | `instance.stop_proof` → `grant_run_right(Stop)` → `instance.start` → `check.inside` | `instance.stop` → `release_run_right` |
| `restart` | `instance.stop` (turning) → `grant_run_right(Stop)` → `instance.start` → `check.inside` | – |

Without an address for people nothing opens, so `install` and `start` have no turning point here.

**Start of the run:** `Change::Create { object_kind: Application }` and `Change::Invoke { operation: start / stop / restart, input: {} }`. The spec of `Application` in S1 is `{definition: {units[], stop_grace}, run: running / stopped, place: NodeId}`; from S2 on a package gives the definition.
**The agent's side of `instance.start`:** checks of [agent.md](agent.md) 3.2 → epoch above every ended one and not below the highest known → intent in the `journal` → `ContainerRuntime::start` → `inspect` → receipt in the `journal` → answer.
**Values at the start:** history `{1, None}`, term 1, epoch 1 from the first `grant_run_right` with `expected_epoch: None`. Until passkeys exist, the emergency account's click is stored as `Approval { how: Click }`, and no step of S1 needs a proof.
**Errors S1 must show:** `unavailable/node_silent`, `unavailable/exhausted`, `rejected/signature`, `conflict/stale_epoch`, `conflict/changed_since_plan`, `gone` (image), `failed/unclear`.
**Finished when:** the crash suite of [flow.md](flow.md) 4.5 passes for the four flows with one server, and the same kills on a real Podman leave one running container, one receipt per key and an order that ended or offers a button.

**Chosen for N1:** the own test application with a database; way `copy` for data; targets `sftp` and `disk`; Debian; Podman through its local socket; the agent dials.
