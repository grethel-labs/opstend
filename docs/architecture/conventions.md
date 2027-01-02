# Coding conventions

Rules for all code of OpsTend 2.0. Each rule has an id, one sentence and, where it helps, an example.
`enforcement.md` says for every id which tool checks it, in which pipeline step, and which violation proves the check.

- **Class n** names the class of real errors a rule exists for (list at the end).
- What a formatter decides is not written here. rustfmt uses the defaults of the [Rust style guide](https://doc.rust-lang.org/style-guide/).
- Patterns are in `patterns.md`. This file does not repeat them.

## General

**G-1 Language.** Code, identifiers, comments, commits and docs are English, and identifiers are ASCII.

**G-2 One word per concept.** Use the words of the shared vocabulary: an *order* is not also a job, task or request.

**G-3 No warnings.** A warning fails the build, and all tools are pinned to an exact version, so that new warnings arrive in a pull request of their own.

**G-4 Exceptions are visible.** Breaking a rule needs the narrowest `#[expect(lint, reason = "...")]` or `oxlint-disable-next-line rule -- reason`, and an entry in `enforcement/exceptions.toml`.

```rust
#[expect(clippy::disallowed_methods, reason = "this is the system clock")]  // GOOD
#![allow(clippy::all)]                                                      // BAD
```

A scanner alert is repaired in the code. It is never dismissed.

**G-5 Size.** A Rust file has at most 400 lines of code without its tests, a function 60; a TypeScript file 300, a function or component 120. Comments and blank lines do not count.

**G-6 Public repository.** No internal address, host name, person, domain or provider appears anywhere; examples use `example.org`, `192.0.2.0/24`, `198.51.100.0/24`, `203.0.113.0/24` and `2001:db8::/32`.

**G-7 Generated code** is never edited by hand, and the pipeline generates it again and compares.

**G-8 No conflict markers.** A line of a committed text file never starts with `<<<<<<< ` or `>>>>>>> `. A line of `=` alone is a heading and stays allowed.

## Rust

Base: the [Rust API Guidelines](https://rust-lang.github.io/api-guidelines/checklist.html). Their ids stand in brackets.

### Names, modules, visibility

**R-1 Every crate inherits the workspace lints** with `[lints] workspace = true`. Only `crypto` has its own table.

**R-2 Names say what, not how.** Conversions are `as_` (free), `to_` (costs) and `into_` (consumes); getters have no `get_` [C-CONV, C-GETTER]. Units belong in the type (`Duration`, `Bytes`), not in the name.

**R-3 Own types for own things.** Identifiers, names, addresses and sizes are newtypes with private fields; a `String` or `u64` with a meaning does not cross a function border [C-NEWTYPE, C-STRUCT-PRIVATE]. *Class 7, 8*

```rust
fn stop(node: &NodeId, instance: &InstanceId)   // GOOD
fn stop(node: &str, instance: &str)             // BAD: two arguments can be swapped
```

**R-4 One module, one file** `name.rs` with its folder `name/`, never `mod.rs`; no wildcard import except `use super::*` in tests.

**R-5 Private first.** Start private, then `pub(crate)`; `pub` is only what another crate uses.

**R-6 Layers.** A crate depends only on the layers below it: `edge`, `modules`, `kernel`, `contracts`. Modules do not know each other, and nobody above the drivers depends on a driver. Drivers know only the crate `ports`, never the core of an area. *Class 2*

**R-7 Crates that decide are pure.** A pure crate has no runtime, no files, no network, no clock, no randomness, no locks and no hash map; the same input gives the same output. *Class 6, 20*

**R-8 What must be proven is a type.** The proof has private fields and no `Default` or `Deserialize`; a secret has no `Debug`, `Display` or `Serialize` and clears its memory when dropped ([zeroize](https://docs.rs/zeroize/latest/zeroize/)). *Class 13, 16*

```rust
/// ```compile_fail,E0277
/// println!("{:?}", contracts::Secret::new("x".into()));
/// ```
pub struct Secret(String);
```

### Errors

**R-9 No error is dropped.** `let _ =` on a `Result`, `map_err(|_| ...)` and `Err(_)` are banned, and so is everything that turns an error silently into "no", empty or zero: `ok`, `unwrap_or`, `unwrap_or_default`, `map_or` and `if let Ok` on a `Result`. Handle it, pass it on, log it with its source, or return `Unknown`. On an `Option` these methods are free. *Class 1, 5*

```rust
let free = disk.free().map_err(StoreError::from)?;    // GOOD
let free = disk.free().unwrap_or_default();           // BAD: "not readable" becomes "full"
```

**R-10 Product code does not panic.** No `unwrap`, `expect`, `panic!`, `unreachable!`, `todo!`, no `v[i]` and no `&s[a..b]`; use `get`, `let ... else` or a type that makes the case impossible. *Class 6*

**R-11 Errors are data.** Each crate has one error enum, built with [thiserror](https://docs.rs/thiserror/latest/thiserror/); each variant maps to one of the 14 error kinds and keeps its `source`. No `anyhow`, no sentence for people. *Class 5, 9*

```rust
#[derive(Debug, thiserror::Error)]
pub enum StoreError {
    #[error("order {id} changed since it was read")]      // for the log, English
    Conflict { id: OrderId },
    #[error("database is not reachable")]
    Unavailable { #[source] source: rusqlite::Error },
}
```

**R-12 Every case is named.** A `match` on an enum has no `_` arm, so a new variant forces a decision. For a foreign open enum use `if` or `matches!`. *Class 1, 15*

```rust
match seen { Known { value, .. } => use_it(value), Unknown { reason } => ask(reason) }  // GOOD
match seen { Known { value, .. } => use_it(value), _ => healthy() }                     // BAD
```

### Types at the borders

**R-13 Parse once.** Bytes and JSON become a strict type at the border; `serde_json::Value` stays there, and text from foreign systems is `ForeignText`. Fields we do not know travel as `OpaqueFields`, which pure code passes on and never reads. Never read text that is meant for people; ask for a machine format. *Class 2, 7*

**R-14 Numbers keep their value.** Convert with `From` or `TryFrom`, not with an `as` that can cut or change the sign. Release builds check overflow. *Class 12*

**R-15 Arguments explain themselves.** At most one `bool` and six arguments; otherwise an enum or a struct with named fields [C-CUSTOM-TYPE].

```rust
restart(app, Drain::Yes, Backup::No)   // GOOD
restart(app, true, false)              // BAD
```

### Async

Base: [Tokio](https://docs.rs/tokio/latest/tokio/macro.select.html) on cancel safety, [shutdown](https://tokio.rs/tokio/topics/shutdown), [Mutex](https://docs.rs/tokio/latest/tokio/sync/struct.Mutex.html) and [spawn_blocking](https://docs.rs/tokio/latest/tokio/task/fn.spawn_blocking.html).

**R-16 Any future may be dropped at any `.await`.** Between two awaits nothing may be half done that is not on disk. Each `select!` has a comment `// cancel safe: why` above it. `recv`, `accept` and `read` are cancel safe; `read_exact`, `read_to_end`, `write_all` and a queued `lock` are not. *Class 6*

```rust
// cancel safe: recv loses nothing, cancelled() has no state
tokio::select! {
    message = inbox.recv() => handle(message).await,   // the work runs in the arm, not in the branch
    () = stop.cancelled() => return,
}
```

**R-17 No lock over an `.await`.** Shared state sits behind `std::sync::Mutex` for a few lines, or has one owner task and a channel. A `tokio::sync::Mutex` only guards an I/O resource. Two locks are never held together. A span guard is not held over an await either. *Class 20*

**R-18 No blocking in async code.** SQLite, hashing and large files go to the bounded blocking pool; a loop that never ends gets its own named thread. `async fn` without an `.await` is not async. *Class 12*

**R-19 Everything has a limit.** Each queue has a capacity, each call to the outside a deadline, each collection that grows with the fleet a maximum, each answer from outside a size limit. Each node and each external system has a queue of its own, and full means `busy`. One helper repeats calls: only `unavailable` and `timeout`, with growing pauses and a budget; after repeated failure it rests, and the object shows the next attempt. *Class 9, 12*

**R-20 Each task has an owner.** Tasks start on a `JoinSet` or `TaskTracker`, stop through a `CancellationToken`, and somebody waits for their end. A long-running task has a name and a supervisor that restarts it with a budget. A task that ends without being asked is an incident. No bare `tokio::spawn`. *Class 6, 9*

**R-21 Logs are data.** Only `tracing`, never `println!`; values are fields, every action carries `order`, `step` and `attempt`, and an error is logged once, where it is handled. The CLI prints through its one output module. *Class 5, 16*

```rust
tracing::warn!(order = %key.order, step = key.step, error = %err, "step not confirmed"); // GOOD
tracing::warn!("step {} of {} failed: {err}", key.step, key.order);                       // BAD
```

### The outside world

**R-22 Time, waiting and randomness are inputs.** `now()`, `sleep` and new identifiers come from the ports `Clock` and `Ids`; pure code gets the value as an argument. Durations are measured with a monotonic clock. *Class 6, 20*

**R-23 Configuration is read once** at the start into a checked type. Later code does not read the environment. *Class 19*

**R-24 No shell.** Programs start through the module `process` of the crate `sys`: absolute path, argument list, cleared environment, deadline, limited output, killed and reaped when the future is dropped. Secrets go through a file descriptor, never through arguments or the environment. Tokio leaves a dropped child [running by default](https://docs.rs/tokio/latest/tokio/process/struct.Command.html). *Class 7, 16*

```rust
Program::new(NFT).arg("-j").arg("-f").arg("-").input(rules).deadline(TEN_SECONDS)  // GOOD
Command::new("sh").arg("-c").arg(format!("nft -f {path}"))                         // BAD
```

**R-25 No `unsafe`.** It is forbidden everywhere except in `crypto`, which is also the only crate that calls aws-lc-rs directly. There each block has a `// SAFETY:` comment.

**R-26 Files have an owner.** Writing goes through the atomic writer (temporary file, sync, rename, sync of the folder); creating, renaming and deleting files elsewhere is banned. Deleting a tree needs an `OwnedPath`, which exists only for what OpsTend created. Root code opens paths without following links. *Class 8, 10*

### Dependencies

**R-27 Only what is used.** A dependency is declared once in the workspace and used by each crate that names it.

**R-28 A new dependency is a decision.** The pull request says why std or an existing crate is not enough. Licence, source, known flaws and yanked versions are checked; a flaw is ignored only with reason and end date.

## TypeScript and React

Base: [Rules of React](https://react.dev/reference/rules), [You might not need an effect](https://react.dev/learn/you-might-not-need-an-effect), [typescript-eslint](https://typescript-eslint.io/rules/).

**W-1 Types are not bent.** No `any`, no `!`, no `as` that narrows, no `@ts-ignore`. Unknown data passes a check at the border. Indexing gives `T | undefined`. *Class 1*

**W-2 Every case is named.** A `switch` on a union lists all members, also when it has a `default`. *Class 1, 15*

**W-3 One way to the server.** Only `src/data` calls the network, through the generated client and hooks built with [`queryOptions`](https://tanstack.com/query/latest/docs/framework/react/guides/query-options). Query keys, `staleTime` and invalidation stand there and nowhere else. Mutations are never repeated without an idempotency key. *Class 3, 9*

```tsx
const nodes = useNodes();                                                         // GOOD
const nodes = useQuery({ queryKey: ["nodes"], queryFn: () => fetch("/nodes") });  // BAD in a page
```

**W-4 The server's value is not copied.** Server data stays in the query cache, derived values are computed while rendering. A form holds only what the person changed; new server data never overwrites that, the form says that the value changed meanwhile. *Class 3*

```tsx
const name = draft.name ?? node.name;                        // GOOD
useEffect(() => { setName(node.name); }, [node.name]);       // BAD: the input is lost
```

**W-5 Effects only connect to something outside** React, have a clean-up, and list all dependencies. To reset a component, change its `key`. *Class 3*

**W-6 No memo by hand.** `useMemo`, `useCallback` and `memo` are the job of the [React Compiler](https://react.dev/learn/react-compiler/introduction). Code follows the Rules of React, or the compiler skips it silently.

**W-7 The browser stores preferences and encrypted drafts only**, through one module. The key of a draft comes from the server with the session and is never stored. No secret, token or other fleet data. *Class 3, 16*

**W-8 Four states.** Every view that loads shows loading, empty, error and content through one element. Stale data says its age, and `unknown` is never drawn as healthy or as zero. *Class 1, 3*

**W-9 Nothing moves under the finger.** Space is reserved before content arrives, a list keeps its order while it is used, keys are ids and not positions, focus stays. *Class 3*

**W-10 Elements come from the design library.** No own `<button>`, `<input>`, `<select>`, `<textarea>` or `<a>`, no literal colour, each element with its id. Pages work at 390 px and with the keyboard.

**W-11 Props and server data are `readonly`.** Components do not change what they are given.

**W-12 Modules.** Named exports only, no import cycles, no HTML from strings.

## SQL and migrations

Base: [STRICT tables](https://www.sqlite.org/stricttables.html), [WAL](https://www.sqlite.org/wal.html), [PRAGMA](https://www.sqlite.org/pragma.html), [ALTER TABLE](https://www.sqlite.org/lang_altertable.html).

**S-1 SQL lives in the store crate.** Others call commands in the words of the domain (`approve_order`), never a query.

**S-2 One way to open a database.** `journal_mode=WAL`, `synchronous=FULL`, `foreign_keys=ON`, `trusted_schema=OFF` and a busy timeout are set on every connection and read back. `NORMAL` can lose a confirmed write at a power cut. *Class 6, 10*

**S-3 Every table is `STRICT`**, columns are `NOT NULL` unless empty has a meaning, and references are foreign keys. Times are `INTEGER` seconds in UTC, as the type `Time`, named `..._at`. *Class 1*

**S-4 Writes start with `BEGIN IMMEDIATE`** and are short; no `.await`, network or file work happens inside. *Class 20*

**S-5 SQL is a constant.** Values are always bound; a query text is never built with `format!`. Reading a growing table has a `LIMIT` and an index. *Class 7, 12*

```rust
tx.execute("UPDATE orders SET state = ?1 WHERE id = ?2 AND state = ?3", params![next, id, seen])?; // GOOD
tx.execute(&format!("UPDATE orders SET state = '{next}'"), [])?;                                    // BAD
```

**S-6 A migration is a numbered file that never changes after its merge.** It runs in one transaction, after a copy of the database. There is no way down. The copy is the way back only until the new version is confirmed, and until then that version only reads. Afterwards an older version runs on the current database (S-7); the copy then serves only a restore by a person ([kernel.md](kernel.md) 4.4). *Class 10, 15, 19*

**S-7 Changes take two releases:** first add and write both, later remove. So the version before works on the database of the next one and keeps what it does not know. Changing a table follows the 12 steps of SQLite: new table, copy, drop, rename. `PRAGMA foreign_keys` has no effect inside a transaction, so the runner switches it off before and runs `foreign_key_check` before the commit. *Class 15*

## Contracts

Base: [JSON Schema 2020-12](https://json-schema.org/draft/2020-12/json-schema-core), [OpenAPI 3.1](https://spec.openapis.org/oas/v3.1.1.html), [RFC 9457](https://www.rfc-editor.org/rfc/rfc9457.html).

**C-1 The schema comes first.** `contracts/` is the source; Rust types are written by hand and compared, the TypeScript client is generated.

**C-2 Small profile.** Objects are closed (`additionalProperties: false`), a choice has the field `kind`, every string and list has a maximum, every field has a description. Free names exist only in a map with a maximum of entries, a pattern for the names and one type for the values, such as `params`. `format` is only an [annotation](https://json-schema.org/draft/2020-12/json-schema-validation), so a strict form needs a `pattern`. No references to the network. *Class 7, 12*

**C-3 Unknown fields: refuse what asks, keep what is stored.** A request with an unknown field is `invalid`. A stored object or an answer from a newer version is read, and its unknown fields survive writing. An answer therefore has two types: a strict one that the sender and the examples use, and a reading one that keeps unknown fields. *Class 15, 19*

```rust
#[serde(tag = "kind", deny_unknown_fields)]
enum Op { Flush {}, Stop { grace_ms: u32 } }   // GOOD
enum Op { Flush,    Stop { grace_ms: u32 } }   // BAD: serde accepts unknown fields for `Flush`
```

**C-4 Names.** Fields are `snake_case`, times are RFC 3339 in UTC, durations and sizes name their unit (`grace_ms`, `retry_after_s`, `size_bytes`), identifiers are strings.

**C-5 Versions grow.** Within a major version only optional fields, new operations and new capabilities are added. A new value of an enum needs a capability that the other side announced. Too old is the answer `too_old`, never a guess from an error text. *Class 15*
`CHANGES.md` of every version says `Not released.` until the first release that ships it, then `Released.` for ever. Before that, fields, values and examples may still change; the merge base decides, so no change frees itself. A release with an open contract is refused.

**C-6 One error shape.** HTTP errors are `application/problem+json` with `type`, `title`, `status`, `detail`, `instance`, and our members `kind` (one of 14), `sub`, `text_id`, `params`, `undone`, `next`, `retry_after_s`, `fields[]` (input errors); their form stands in [api.md](api.md) 3.2. Programs read `kind`, never `detail`. Raw text of a foreign program stays in the log. *Class 5*

**C-7 Examples are the proof.** Each schema has `good/` and `bad/` examples; good ones come back unchanged, bad ones are refused by every language. Merged examples of a released major version stay forever. *Class 15*

**C-8 Every operation** says its risk, its repeat class and whether it needs approval. *Class 6, 11*

## Tests

**T-1 The name is the promise:** `stop_keeps_data_when_agent_restarts`, not `test_stop_2`. The body is given, when, then, with one reason to fail.

**T-2 A bug becomes a test first.** It fails on the old code, and the pull request shows that.

**T-3 Fakes pass the suite of the real system.** A hand-written fake of a foreign system without the conformance suite is not used; recorded answers say system and version. *Class 2, 20*

**T-4 No waiting for time.** Tests move a fake clock or wait for a condition; a pure test that takes ten seconds is stopped, and a test that leaves tasks or processes behind fails. *Class 20*

**T-5 No second try.** A test that is sometimes red is an error with an issue. *Class 20*

**T-6 Random tests repeat.** They print their seed, and the [failure files of proptest](https://proptest-rs.github.io/proptest/proptest/failure-persistence.html) are committed.

**T-7 No sleeping tests.** `#[ignore]` needs a reason, `.only` and `.skip` are banned.

**T-8 Every flow passes the crash test,** before, during and after every step. A pull request runs a fixed sample, the milestone every case. *Class 6, 13*

**T-9 A test states a result, not a path.** No test counts calls of a mock where it can read the state afterwards. There is no target for coverage; [cargo-mutants](https://mutants.rs/) shows what the tests miss.

**T-10 Helpers live inside the test module.** Files in `tests/` put everything into `#[cfg(test)] mod name { ... }`; only there is `unwrap` allowed.

## Texts and translations

**X-1 No text for people in code.** Code names a text id and parameters; the text lies in the module's `texts/`, English first. *Class 5*

**X-2 Whole sentences.** Never join fragments; placeholders have names.

```
GOOD  order.waiting = "{node} waits for {order}."
BAD   t("waits for") + " " + order
```

**X-3 Five languages, always complete:** English, German, Spanish, French, Italian. A pull request brings English and German; before a release all five are there. A different placeholder is always an error. A text still missing on the integration branch is shown in English. Only packages of others may miss a language; then English is shown and marked.

**X-4 Stored objects keep id and parameters,** and each reader gets their own language. Numbers, dates and plurals are formed with [`Intl`](https://developer.mozilla.org/docs/Web/JavaScript/Reference/Global_Objects/Intl); a count chooses a key such as `.one` or `.other`.

**X-5 Say what happens.** A button names the action, an error says what went wrong, what was undone and what comes next. Simple words, no internal terms. *Class 5*

## Commits, pull requests, branches

**P-1 Titles follow [Conventional Commits](https://www.conventionalcommits.org/en/v1.0.0/)**, plus the type `security`. The title says the effect for a person; a breaking change has `!`. Pull requests are squashed, so the title becomes the commit.

```
GOOD  fix(net): a refused port names the application that holds it
BAD   fix: update ports.rs
```

**P-2 Branches** are `type/short-words`, start from the integration branch and live a few days.

**P-3 One pull request, one purpose,** at most about 800 changed lines without generated files, texts and examples. Moving code and changing it are two pull requests.

**P-4 Honest state.** Each pull request says one of: tested by hand on the real path, tested by tests only, not tested.

**P-5 A rule changes alone.** Changes to `enforcement/`, lint settings and pipelines do not travel with product code. Settings are compared by content: a new dependency in the root `Cargo.toml` is no change of its lint table. These additions may travel, because they only follow the code:

| Addition | Together with |
| --- | --- |
| the row of a new crate in `layers.toml`, or the removal of its `planned` | this crate |
| a new `place` in `exceptions.toml` | exactly the file it names, the line that includes this file, manifests and lock file |
| the removal of a crate's row | the deletion of this crate |
| the removal or lowering of an entry in `exceptions.toml` | the repair that makes it unnecessary |
| the lock file of the violations; the proof column of `enforcement.md` | anything |

## Docs and comments

**D-1 Comments say why.** What the code does stands in its names. `TODO` carries an issue number; code is deleted, not commented out.

**D-2 Public items of `contracts` and of ports are documented:** what it does, errors, repeat class.

**D-3 Docs state what is,** in the same pull request as the change. No history, no plans, no claim that no test backs; the mark `(unproven)` is allowed.

## Error classes

1 statement without measurement · 2 foreign system differs · 3 interface jumps or loses input · 5 error without cause · 6 interruption and change of leader · 7 rights and hardening ·
8 wrong thing hit · 9 foreign outage · 10 backup only looks good · 11 approvals · 12 load and memory · 13 data ownership and stop · 15 mixed versions · 16 secret leaks · 19 setting lost · 20 concurrency, friendly fakes.

Conventions do not prevent class 4 (network path), 14 (acting only on events), 17 (probe differs from operation) and 18 (missing ability of a runtime). Patterns and tests on real systems do.
