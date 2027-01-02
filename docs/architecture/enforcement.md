# Enforcement of the coding conventions

Which tool checks which rule of `conventions.md`, where, and what proves it. The settings are in the repository root, `enforcement/` and `web/`.

## Principles

- **Red or nothing.** No check warns. `CARGO_BUILD_WARNINGS=deny`, `clippy -- -D warnings`, `oxlint --deny-warnings`.
- **One command** runs the `fast` step locally and in the pipeline: `cargo xtask fast`.
- **Each hard check has a violation** in `enforcement/violations/`. The pipeline runs the tools over this folder and expects exactly the marked findings, one per line.
  A tool update that silently stops reporting turns the build red. A rule without a violation does not count as enforced.
- **Everything pinned:** `rust-toolchain.toml`, `Cargo.lock`, `package-lock.json`, tools by exact version, actions by commit.

Steps: **fast** on each pull request, goal under five minutes (unproven) · **milestone** after each phase, before the final merge, and by hand · **reading** only a person or agent who reviews.

Proof: **shown** `cargo xtask violations` turns the check red with the settings of this repository · **to build** the check does not exist yet, with the phase in which it arrives. N0 needs only the small gate: layers, exceptions, contracts (C-1, C-2, C-3, C-7), secrets and private names, and what is shown already. Every other row comes with the area that needs it. The violations run in their own pipeline job, which `gate` requires.

## General

| Rule | Tool and setting | Step | Violation | Proof |
| --- | --- | --- | --- | --- |
| G-1 | rustc `non_ascii_idents = forbid` | fast | `let größe = 1;` | shown |
| G-1 | English in comments and docs | reading | | |
| G-2 | `xtask words`: names of types, fields and operations in the schemas against the vocabulary and a list of banned synonyms | fast | object `Job` in a schema | shown |
| G-3 | `CARGO_BUILD_WARNINGS=deny` (Cargo), `-D warnings`, `denyWarnings` | fast | crate without `[lints]` | shown |
| G-4 | Clippy `allow_attributes`, `allow_attributes_without_reason`; rustc `unfulfilled_lint_expectations`; oxlint `reportUnusedDisableDirectives`, `unicorn/no-abusive-eslint-disable` | fast | `#[allow(x)]`; `#[expect(x)]` without reason; unneeded `#[expect]`; `/* eslint-disable */` | shown |
| G-4 | `xtask rules`: inner `#![allow]`, a disable without reason, comparison with the list | fast | `#![allow(dead_code)]`; exception without entry | shown |
| G-5 | Clippy `too_many_lines` 60, `excessive_nesting` 5; oxlint `max-lines` 300, `max-lines-per-function` 120, `max-depth` 4 | fast | long function, long file, deep nesting | shown |
| G-5 | `xtask rules`: Rust file 400 | fast | file with 401 lines | shown |
| G-6 | secret scanner; `xtask public`: private addresses outside the example ranges; names compared with a list that is a pipeline secret, never in the repository | fast | a private address or a listed name in a doc; a token in a file | shown; the list of names in the pipeline (unproven) |
| G-7 | generate again, then `git diff --exit-code` | fast | changed line in the client | to build (N1, with the first generated client) |
| G-8 | `xtask rules`: a line of any committed text file that starts with a marker of a merge | fast | a marker left in a document | shown |

## Rust

| Rule | Tool and setting | Step | Violation | Proof |
| --- | --- | --- | --- | --- |
| format | `cargo fmt --check` | fast | badly formatted file | shown |
| R-1 | Cargo `missing_lints_inheritance` **with** `CARGO_BUILD_WARNINGS=deny`; `xtask layers` allows an own table in `crypto` only | fast | crate without `[lints]` | shown |
| R-2 | Clippy `wrong_self_convention` with `avoid-breaking-exported-api = false`; the rest is reading | fast | `fn into_x(&self)` | shown |
| R-3 | reading; private fields of proofs by `compile_fail` tests | reading | | |
| R-4 | Clippy `mod_module_files`, `wildcard_imports` | fast | `folder/mod.rs`; `use std::fmt::*` | shown |
| R-5 | rustc `unreachable_pub` | fast | `pub fn` in a private module | shown |
| R-6 | `xtask layers`: the folder of each crate and its manifest against `enforcement/layers.toml` | fast | one crate per row of the table | shown |
| R-6 | `xtask layers`: inside `modules/areas` no module uses another one | fast | `use crate::net` in `apps` | to build (N1, with the second area) |
| R-7 | `crates/pure/clippy.toml` (banned files, network, locks, hash maps); Clippy `iter_over_hash_type`; `xtask layers` allows no runtime crate; comparison of both `clippy.toml` | fast | `std::fs::read`, `HashMap`, `Mutex` in a pure crate | shown |
| R-8 | `compile_fail` tests with the error code; `xtask rules` refuses `Deserialize` and `Default` on types marked as proof; `Secret` must clear itself on drop (bound `ZeroizeOnDrop` in a test) | fast | `println!("{:?}", secret)` | shown; that `Secret` clears itself, by a test of the bound |
| R-9 | rustc `unused_must_use`; Clippy `let_underscore_must_use`, `unused_result_ok`, `map_err_ignore` | fast | `let _ = f();`, `f().ok();`, `map_err(\|_\| x)` | shown |
| R-9 | ban of `Result::ok`, `unwrap_or`, `unwrap_or_default`, `map_or`; Clippy leaves the same methods of `Option` alone | fast | `let x = f().ok();`, `f().unwrap_or(0)` | shown |
| R-9 | `xtask rules`: `Err(_)`, `if let Ok`, `let Ok(...) else` | fast | one line each | shown |
| R-10 | Clippy `unwrap_used`, `expect_used`, `panic`, `unreachable`, `todo`, `unimplemented`, `indexing_slicing`, `string_slice`, `exit` | fast | one line each | shown |
| R-11 | Clippy `disallowed_types` for `anyhow::Error`; a test maps each variant to a kind; the rest is reading | fast | function with `anyhow::Error` | shown; the kind test exists in `contracts`, a check over all crates to build (N1) |
| R-12 | Clippy `wildcard_enum_match_arm` | fast | `_ =>` on an own enum | shown |
| R-13 | Clippy `disallowed_types` for `serde_json::Value` | fast | `Value` outside the border | shown |
| R-14 | Clippy `cast_possible_truncation`, `cast_possible_wrap`, `cast_sign_loss`; `overflow-checks = true` | fast | `x as u8` from `u64` | shown |
| R-15 | Clippy `fn_params_excessive_bools` 1, `too_many_arguments` 6 | fast | two `bool`; seven arguments | shown |
| R-16 | `xtask rules`: `select!` without `// cancel safe:` | fast | `select!` alone | shown |
| R-16 | whether the comment is true | reading, crash test | | |
| R-17 | Clippy `await_holding_lock`, `await_holding_invalid_type` | fast | guard over `.await` | shown |
| R-17 | two locks at once, short critical sections | reading | | |
| R-18 | Clippy `unused_async`, `large_futures`, ban of `spawn_blocking` and `thread::sleep` outside the pool | fast | `async fn` without await | shown |
| R-18 | blocking calls inside `async fn` in general | reading, load test | | |
| R-19 | ban of `unbounded_channel`, `mpsc::channel` of std, `reqwest::get`, `Client::new` | fast | one line each | shown |
| R-19 | limits of collections | milestone (load test) | | to build (N1, load test) |
| R-20 | ban of `tokio::spawn`, `task::spawn`, `thread::spawn`; Clippy `infinite_loop` | fast | one line each | shown |
| R-20 | ban of `spawn` of `Handle` and `Runtime`, `spawn_local` | fast | one line each | shown |
| R-21 | Clippy `print_stdout`, `print_stderr`, `dbg_macro` | fast | `println!` | shown |
| R-21 | the order key in each action | fast, test of the agent's log | action without key | to build (N1, with the agent's log) |
| R-22 | ban of `SystemTime::now`, `Instant::now` (std, Tokio), `sleep`, `sleep_until`, `interval`, `Uuid::new_v4`, `now_v7` | fast | one line each | shown |
| R-22 | ban of `interval_at` and of the clocks and random values of chrono, time, jiff, rand | fast | one line each | shown |
| R-23 | ban of `env::var`, `var_os`, `vars` | fast | one line each | shown |
| R-24 | ban of `Command::new` (std, Tokio); in `sys::process` a list of permitted programs without shells and interpreters | fast | `Command::new("ls")`; program `sh` | shown; the list of programs by a test in `sys` |
| R-25 | rustc `unsafe_code = forbid`, also against `#[expect]`; cargo-deny bans `ring`, `openssl-sys`, `native-tls` | fast | `unsafe` block; dependency on `ring` | shown |
| R-25 | in `crypto`: Clippy `undocumented_unsafe_blocks`; direct use of aws-lc-rs elsewhere by `xtask layers` | fast | block without comment | shown with stand-ins; `crypto` itself forbids `unsafe` as long as it needs none |
| R-26 | ban of `fs::write`, `remove_dir_all` (std, Tokio) | fast | one line each | shown |
| R-26 | ban of `File::create`, `create_new`, `options`, `OpenOptions::new`, `remove_file`, `rename` (std, Tokio) | fast | one line each | shown |
| R-26 | links, rights, other ways to delete | milestone (attack level) | | to build (N1, attack level) |
| R-27 | Cargo `unused_dependencies`, `unused_workspace_dependencies` | fast | unused `uuid` | shown |
| R-28 | cargo-deny: advisories, bans, licenses, sources | fast | crate with advisory; git source; `"*"`; second user of rusqlite; a cluster store that brings SQLite gets its own line in `wrappers` | shown; yanked and unsound crates (unproven) |

`unused_dependencies` does not look at `[dev-dependencies]` ([Cargo](https://doc.rust-lang.org/cargo/reference/lints.html)).

## TypeScript and React

| Rule | Tool and setting | Step | Violation | Proof |
| --- | --- | --- | --- | --- |
| W-1 | tsc `strict`, `noUncheckedIndexedAccess`, `exactOptionalPropertyTypes` and ten more; oxlint `no-explicit-any`, `no-non-null-assertion`, `no-unsafe-*`, `ban-ts-comment`, type-aware | fast | one line per option | shown |
| W-2 | oxlint `switch-exhaustiveness-check` with `considerDefaultExhaustiveForUnions: false` | fast | union with `default` | shown |
| W-3 | oxlint `no-restricted-globals`, `no-restricted-imports`; free in `src/data` | fast | `fetch`, `useQuery` in a page | shown |
| W-3 | `staleTime`, keys, idempotency key | reading | | |
| W-4 | oxlint `react/set-state-in-effect`, `react/no-deriving-state-in-effects` | fast | copy in an effect | shown |
| W-4 | the form reports a changed value | fast, test of the form element | | to build (N1, with the form element) |
| W-5 | oxlint `react/exhaustive-deps`, `no-floating-promises`, `no-misused-promises` | fast | `[]` with a used prop | shown |
| W-6 | oxlint `react/rules-of-hooks`, `purity`, `refs`, `static-components`; import ban of `useMemo`, `useCallback`, `memo` | fast | one line each | shown |
| W-7 | oxlint `no-restricted-globals`; free in `src/preferences` | fast | `localStorage` in a page | shown |
| W-8 | test of the loading element; a page without it | fast; reading | | to build (N1, with the design library) |
| W-9 | oxlint `react/no-array-index-key` | fast | `key={i}` | shown |
| W-9 | movement of the layout | milestone (Playwright) | | to build (N1, with the first pages) |
| W-10 | oxlint `react/forbid-elements` | fast | `<button>` | shown |
| W-10 | literal colours: `xtask rules`; phone, keyboard, axe: Playwright | fast; milestone | `#fff` in a component | shown for colours; Playwright to build (N1, with the first pages) |
| W-11 | oxlint `react/immutability` finds assignments, **not** `list.push()`; tsc does, if the type is `readonly` | fast | `p.a = 1` | shown |
| W-12 | oxlint `import/no-cycle`, `import/no-default-export`, `react/no-danger` | fast | one file each | shown |

Also hard without a rule of their own: oxlint category `correctness` with `jsx-a11y`, `no-console`, `no-empty`, `only-throw-error`, `no-deprecated`, `max-params` 4.

## SQL, contracts, tests, texts, pull requests, docs

| Rule | Tool and setting | Step | Violation | Proof |
| --- | --- | --- | --- | --- |
| S-1 | cargo-deny: `rusqlite` with `wrappers = ["opstend-store"]` | fast | second crate with rusqlite | shown |
| S-2 | the store reads the settings back at the start and refuses; test | fast | connection without `foreign_keys` | to build (N1, with the store) |
| S-3 | test over `PRAGMA table_list`: column `strict` is 1 for all tables | fast | table without `STRICT` | to build (N1, with the store) |
| S-3 | empty has a meaning, units | reading | | |
| S-4 | the store offers only a transaction that begins `IMMEDIATE`, in a closure without async | fast (types) | | to build (N1, with the store) |
| S-5 | the helpers of the store take `&'static str`; a test reads the query plan for full scans | fast | `format!` as query | to build (N1, with the store) |
| S-6 | checksum of each merged migration; comparison with the merge base | fast | old file changed | to build (N1, with the store) |
| S-7 | databases of the last releases are migrated and read; the release before runs on the migrated database and loses nothing | milestone | | to build (N1, with the store) |
| C-1 | schema of the Rust type (schemars) against the contract | fast | field missing in Rust | test in `contracts` for the failure shape; violation to build (N0, with the next contract) |
| C-2 | `xtask contracts`: profile | fast | open object, string without maximum, map without limit or name pattern | shown |
| C-3 | bad example with an unknown field for each type and each variant; round trip of a stored object; the reading type of each answer keeps an added field | fast | `{"kind":"flush","x":1}` | shown for one bad example per contract; strict and reading type at each object of a good example, by a test in `xtask`; stored objects to build (N1) |
| C-4 | `xtask contracts`: names and units | fast | `graceMs`; a duration without unit | shown |
| C-8 | `xtask contracts` | fast | operation without repeat class | to build (N1, with the first operation) |
| C-5 | `xtask contracts` against the merge base; the API with an OpenAPI comparison such as [oasdiff](https://github.com/oasdiff/oasdiff) | fast | field removed; new value of a choice without its capability; released version opened again; release with an open version | shown for contracts; the comparison of the API to build (N1) |
| C-6 | test over all routes and error kinds | fast | route answers with plain text | to build (N1, with the first route) |
| C-7 | good and bad examples in Rust and TypeScript; deleted examples against the merge base | fast | example deleted; `Not released.` added in the same change | shown |
| C-7 | `contracts/formats/v1/examples.json` stays as it is once its version is released | fast | changed digest in a released example | to build (N1, before the first release) |
| T-1, T-9 | | reading | | |
| T-2 | field in the pull request | reading | | |
| T-3 | registry of fakes: each names its suite, a test compares | fast | fake without suite | to build (N1, with the first fake) |
| T-4 | nextest: stop after 10 s, `leak-timeout` with `result = "fail"`; ban of `sleep` also in tests | fast | sleeping test; test that leaves a process | shown |
| T-5 | nextest `retries = 0`; Playwright `retries: 0` | fast | setting changed (P-5) | shown for nextest; Playwright to build (N1) |
| T-6 | proptest with failure files; `git status` is clean after the tests | fast | new file not committed | `fast` fails when the tests change the working tree (unproven); proptest to build (N1, with the first random test) |
| T-7 | Clippy `ignore_without_reason`; vitest `no-focused-tests`, `no-disabled-tests` | fast | `#[ignore]`, `it.only`, `it.skip` | shown |
| T-8 | a test compares the list of registered flows with the list of crash suites | fast | flow without a suite | to build (N1, with the first flow) |
| T-8 | the suite: a fixed sample per flow within the time limit of T-4; every case under the profile `milestone` | fast; milestone | step that writes twice | to build (N1, with the first flow) |
| T-9 | cargo-mutants over the pure crates | milestone | six built-in errors of the sample | to build (N1, milestone step) |
| T-10 | Clippy `unwrap_used` with `allow-unwrap-in-tests` | fast | helper with `unwrap` outside the module | shown |
| X-1 | oxlint `react/jsx-no-literals` | fast | `<p>hello</p>` | shown |
| X-1 | text in attributes and in Rust | reading | | |
| X-2 | | reading | | |
| X-3 | `xtask texts`: English and German, same placeholders, no unused id; all five languages before a release | fast; milestone | text missing in German; text missing in French | shown |
| X-4, X-5 | | reading | | |
| P-1 | title against a pattern | fast | `Update stuff` | shown |
| P-2 | | reading | | |
| P-3 | more than 800 lines need the label `large`; generated files, `texts/`, `good/` and `bad/` do not count | fast | big pull request | shown |
| P-4 | exactly one box of the template is ticked | fast | none ticked | shown |
| P-5 | `xtask rules`: changed files, tables of the root manifest by content; beside product code it accepts only the additions named in P-5 | fast | `clippy.toml` with product code; changed row of `layers.toml` with product code; new `place` with a second product file | shown |
| P-5 | tests of `xtask` play the allowed changes: new crate, new exception, new variant of a contract | fast | – | tested in `xtask`, together with a deleted crate |
| D-1 | `xtask rules`: `TODO` without `#number` | fast | `// TODO later` | shown |
| D-2 | rustc `missing_docs` in `contracts` and port crates | fast | public item without docs | shown; `xtask layers` asks each pure crate for the attribute |
| D-3 | links in docs; the rest is reading | fast | dead link | shown |

CodeQL and the image scan run in `milestone` and on the integration branch. Their findings block the milestone and are repaired in the code. If a scanner itself fails to answer, that is shown and repeated, but it does not hold up a correction of type `security`; the next release needs its result.

## Exceptions

An exception has three parts, and the check fails if one is missing:

1. **In the code:** the narrowest `#[expect(lint, reason = "...")]`, or `oxlint-disable-next-line rule -- reason`. `expect` turns red itself when it is no longer needed.
2. **In one list:** `enforcement/exceptions.toml`, with rule, file, number and reason.
3. **The right kind:**

| | `place` | `debt` |
| --- | --- | --- |
| Meaning | the banned call is the job of this file, e.g. the system clock | a broken rule that somebody will repair, with an issue |
| Number | upper limit | exact |
| New entry | with exactly the file it names, or alone (P-5) | **never**: the list starts empty |
| Comparison with the merge base | may grow as above | entries and numbers may only go down |

`xtask rules` counts the exceptions in the source and compares them with the list, and the list with the one of the merge base. Repairing a place without removing the entry is red too, so the list stays true.
The same list holds skips of cargo-deny and ignored advisories; these also need an end date.

**Settings are guarded the same way.** A changed threshold, a removed lint or a removed violation is a change of the rules and comes alone; P-5 lists the few additions that follow the code. Whoever merges reads it. A machine cannot stop a person who may change the machine: branch protection must require the `gate` check, and only the coordinator merges.

Debt that starts empty has a price: a rule that turns out wrong must be changed for everybody, in the open, not bent in one place.

## Limits for size

| What | Limit | Reason |
| --- | --- | --- |
| Rust file | 400 lines of code, without tests, comments and blank lines | one sitting of reading. The sample flow with its rules has about 200. Files of thousands of lines make builders block each other |
| Rust function | 60 | Clippy's default is 100; a step of a flow has one job. A long `match` over named operations stays below when each arm calls a function |
| Nesting, arguments | 5, 6 | deeper code hides the error path; more arguments want a struct (Clippy allows 7) |
| TypeScript file | 300 | a page with its parts fits; what is longer has a second topic |
| Component or function | 120 | JSX is long by nature |
| Pull request | about 800 changed lines | more is not really read |

A file over the limit is split by topic, never into `part2`. Tables of data (mappings, test data) belong in data files.

## Traps of the tools

1. **`allow_attributes` does not see `#![allow]`** at the top of a file. Without our own check that is an open door.
2. **`disallowed_macros` is useless for `tokio::select!`:** it reports inside the expansion, and `#[expect]` does not reach it, neither on the function nor on the module. So R-16 needs our check.
3. **Clippy takes the nearest `clippy.toml` and does not merge.** So pure crates need a complete file of their own, and both are compared.
4. **`missing_lints_inheritance` only warns**, because the crate that forgot the inheritance does not inherit its level either. `-D warnings` for Clippy does not change that; `CARGO_BUILD_WARNINGS=deny` does.
5. **A crate cannot inherit and change one lint.** `crypto` needs a full copy of the table; `xtask layers` compares it.
6. **serde accepts unknown fields for a variant without fields**, while the generated schema says the opposite. `Flush {}` instead of `Flush` repairs it.
7. **`avoid-breaking-exported-api` is on by default** and hides findings in public items, e.g. `wrong_self_convention`. It is off here.
8. **`allow-unwrap-in-tests` covers only test functions and `#[cfg(test)]` modules**, not helpers in `tests/`.
