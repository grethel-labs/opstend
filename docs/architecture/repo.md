# Repository, crates and releases

## 1. Purpose

The repository shows by its folders who may know whom, so a program can check every border.
Programs, web app, contracts and lab are one workspace with one version.
Software of others reaches us only through published contracts.

Related: [conventions.md](conventions.md), [enforcement.md](enforcement.md), [patterns.md](patterns.md).

## 2. Objects

This area owns no kind, only files with a fixed meaning.

| File | Content | Writer |
| --- | --- | --- |
| `contracts/<name>/<major>/` | schema, `good/`, `bad/`, `CHANGES.md` | person, as a contract change (4.3) |
| `contracts/formats/v1/` | examples of [formats.md](formats.md) 11 and their script | as above |
| `contracts/kinds/<area>/<kind>.yaml` | description of a kind ([api.md](api.md) 2.1) | the area |
| `enforcement/layers.toml` | the tables of section 2.2 and 2.3 as data; `planned` marks a crate that does not exist yet | the row of a new crate comes with the crate; a changed or removed row comes alone (P-5) |
| `images.lock` | every foreign image: name, version, digest, mirror, licence, date tested | the daily update run |
| `release.json` | version, digests of all outputs, contract versions, safety floor, settings an older version loses | the release run |
| `web/src/api/generated/`, `contracts/api/v2/openapi.json` | the only generated files that are checked in | generator; compared by the gate (G-7) |

### 2.1 Folders

```
contracts/     kinds, api, agent, package, device, broker, operations, errors, events
crates/
  pure/        decides; no input or output
  base/        input and output that several programs share
  drivers/     one foreign system each
  kernel/      shell of the kernel
  modules/     shell of each area
  edge/        HTTP, MCP, A2A: translates, never decides
  agent/       net part, root parts, rescue tool, command line
  zorec/       shell of Zorec
  services/    service kit, broker
  bin/         programs: the only composition roots
  tools/       xtask, opstend-kit, fakes, lab runner
web/           app, generated client; TypeScript only here
extensions/    our drivers for external systems; each builds one container
packages/      packages needed for setup: secrets store, gateway, directory, sign-in
lab/           scenarios as data
enforcement/   rules as settings, violations, exceptions
docs/  packaging/
```

The folder **is** the layer. `xtask layers` reads the path of each crate and refuses a dependency that the table does not allow.

### 2.2 What each folder may depend on

| Folder | Own crates from | External crates only here |
| --- | --- | --- |
| `pure` | `pure`, as in 2.3, without cycles | only `serde`, `sha2` (digests without a key), `thiserror`, `zeroize` |
| `base` | `pure`, `base` | `store`: rusqlite · `crypto`: aws-lc-rs, age · `socket`: hyper · `http`: rustls, hyper, reqwest |
| `drivers` | `contracts`, `ports`, `base` without `store`; never another driver | client libraries of the foreign system |
| `kernel` | `pure`, `base` | – |
| `modules` | `pure`, `base` | – |
| `edge` | `pure`, `base` | axum · `mcp`: rmcp |
| `agent` | `pure`, `base`; `root-*` also `agent/root-common`; root crates never `http` | `cli`: clap |
| `zorec` | `pure`, `base` | rmcp as client |
| `services` | `pure`, `base`, `service-kit` | axum |
| `bin` | everything except `tools` | – |
| `tools` | everything except `bin`; nobody depends on `tools` except as a development dependency | – |
| `extensions` | `contracts`, `service-kit` | client libraries of the device |

Nobody needs the shell of another layer, because the ports lie in a pure crate.

### 2.3 The crates

Package names carry the prefix `opstend-`. "+" means: besides `contracts`. A crate arises with its phase (section 8), never empty.

**`crates/pure/`**

| Crate | Job | May depend on |
| --- | --- | --- |
| `contracts` | types of all contracts and kinds, errors, `Known`/`Unknown`, `OpaqueFields`, `Secret` (clears its memory), `SecretRef`, `ForeignText`, `SignedReceipt`, `StopProof`, `Verifier` | – |
| `ports` | every port a driver implements, and the reading traits between areas, in the one form of P1 | – |
| `describe` | reads kind descriptions; checks input; derives OpenAPI, tool schemas, words of the request reader | – |
| `ledger` | chain, entries, allowlist, `covers`; the checks that agent and control plane must compute alike: conditions of deletion, true subset, distance | – |
| `flow` | engine: `next`, `record`; feature `crash`: fake world and enumeration of 4.5 in [flow.md](flow.md), for tests only | – |
| `kernel-core` | order states, risk, rules, levels, halt, locks, budgets, `Store` commands, `Module`, `Kernel` | + `describe`, `flow`, `ledger`, `ports` |
| `apps-core` | package check, rights list, place, memory promise, flows of applications | + `flow`, `kernel-core`, `ports` |
| `net-core` | publication, `reach_change`, paths, device plans | same |
| `identity-core` | rights, access, names, certificates | same |
| `secrets-core` | states of secrets, rotation | same |
| `storage-core` | volumes, disks, targets | same |
| `backup-core` | sources, points, retention, restore map | same |
| `ops-core` | findings, incidents, updates, waves, analyses | same |
| `security-core` | openings, envelope, probes | same, + `ledger` |
| `agent-core` | checks of a `NodeOrder`, own effect computation, boot and healing rules | + `ledger`, `flow`, `ports` |
| `zorec-core` | run states, request reader, budgets, tool profiles, claim check, marks for foreign text | + `describe`, `kernel-core` |

**`crates/base/`**

| Crate | Job | May depend on |
| --- | --- | --- |
| `sys` | `Clock`, `Ids`, random values, supervisor, shutdown, blocking pool, start-up configuration; atomic writer, `OwnedPath`; programs without a shell; tracing, metrics, `redact/v1` | `contracts` |
| `crypto` | digests, ML-DSA, passkey proofs, sealing, `age` files, paper code (HKDF, BIP 350), package tar; implements `Verifier` | `contracts` |
| `socket` | HTTP over a local socket, without TLS, with the identity of the other process | `sys` |
| `http` | TLS, client and server with limits and deadlines | `crypto`, `socket`, `sys` |
| `store` | SQLite: opening, migrations, three databases `control`, `agent`, `zorec` behind Cargo features | `sys`, `kernel-core`, `agent-core`, `zorec-core` |
| `client` | client of the HTTP API for command line, Zorec and tools | `http`, `describe` |
| `linux` | parts all distributions share: systemd, nftables, WireGuard, disks, accounts, envelope, measuring | `sys`, `ports` |

`store` is the one database driver; it lies in `base` because three programs use it. If the cluster store chosen before N2 brings SQLite itself, that one library gets a line of its own in `deny.toml` and `layers.toml`; only `store` may depend on it.

**`crates/drivers/`** (ports in `ports`)

| Crate | Implements |
| --- | --- |
| `os-linux` | base systems of the five families, one module each, one test series for all |
| `os-proxmox` | base system, guests and network parts of Proxmox |
| `podman`, `libvirt` | `ContainerRuntime`, `MachineDriver` |
| `volumes` | `VolumeDriver` for ext4 and XFS folders, Btrfs, ZFS, LVM-thin, `qcow2`, iSCSI, NFS and SMB |
| `targets`, `restic` | `TargetDriver`; `Repository` |
| `caddy`, `wireguard-hub` | gateway ports |
| `agent-link` | `AgentLink` |
| `openbao` | `vault/v1` |
| `freeipa`, `authentik` | `directory/v1`, `signin/v1` |
| `names` | `certs/v1`, `names/v1`: certificate authority and DNS providers |
| `device-http` | `device/v1` towards containers |
| `registry` | fetching and checking packages |
| `connectors` | `git`, `Notifier`, `Advisories`, `LogStore`, `PowerSource`, one module each |

`Updatable` is implemented by the shells that own the thing: agent for servers, `kernel` for the control plane, `areas` for applications and devices.

**Shells and programs**

| Crate | Job |
| --- | --- |
| `kernel/kernel` | runs orders, leadership, reconciliation, audit log |
| `modules/areas` | one module per area: its `Module` port around its pure crate. A module never uses another one |
| `edge/api`, `edge/mcp` | HTTP, events and the web app as files in the program; MCP and A2A |
| `agent/net-part` | connection to controllers, without rights |
| `agent/root-common` | local socket, checks, journal |
| `agent/root-net`, `agent/root-general`, `agent/root-commands` | the three root parts, apart so that none contains the code of another |
| `agent/rescue`, `agent/cli` | rescue tool; command line with the one output module |
| `zorec/zorec` | runs, model client, tool calls, knowledge |
| `services/service-kit`, `services/broker` | frame of every service; `broker/v1` |
| `bin/opstend` | one static file: agent, command line, rescue tool |
| `bin/control`, `bin/zorec-server`, `bin/broker-server` | one image each |
| `tools/xtask`, `tools/kit`, `tools/testkit`, `tools/lab` | gate; `opstend-kit`; fakes that pass the real suites; lab runner |

**No TLS at root.** The rule holds per crate: neither `agent/root-*` nor a driver handed to a root part has `http`, rustls or axum in its dependency tree; such drivers use `sys` or `socket`. Each part is a process of its own.

### 2.4 Inside an area

| Place | Content |
| --- | --- |
| `contracts/kinds/<area>/` | descriptions |
| `crates/pure/ports/src/<area>.rs` | ports of the area |
| `crates/pure/<area>-core/src/` | `model.rs`, `check.rs`, `plan.rs`, `reconcile.rs`, `flows/` |
| `crates/pure/<area>-core/texts/<language>.json` | sentences of the area |
| `crates/modules/areas/src/<area>/` | `can`, `discover`, `may_go_down`, observations |
| `docs/<area>/` | pages for people ([documentation.md](documentation.md)) |

A port is a trait without an implementation, so it may return a future in a pure crate. Pure code never calls it; the shell does.

**Between areas** there are exactly three ways: an object as a claim; a flow step whose operation stands in `contracts/operations`; a reading trait in `ports`. `kernel-core` offers all three.

## 3. Ports

| Port | Function | Errors |
| --- | --- | --- |
| Gate | `cargo xtask fast`, `cargo xtask layers` → findings with rule id | – |
| Service kit | `Service::start(config)`; gives TLS, identity, access through the broker, `health`, `metrics`, log, `backup`, `restore`, description of its pages | `invalid`, `unavailable` |
| Extension kit | `opstend-kit new, check, test --contract <name>, dev, package` → report | – |
| Signer | two places: the pipeline signs with Sigstore; a computer outside it builds again and signs with ML-DSA only if the result is equal (unproven). The top key is kept offline | `unavailable`, `rejected/signature` |

Published contracts are `api/v2`, `package/v1` and `device/v1`. All others (`agent`, `broker/v1`, `directory/v1`, …) are internal until two implementations pass the same suite. A published major version keeps working at least 12 months after its successor, and its answers name the end.

Other repositories take service kit and contracts by tag and digest; crates are not on crates.io.

## 4. Flows

### 4.1 Extensions and trust

| Package kind | Form | Ours lies in |
| --- | --- | --- |
| `app`, `machine` | package file, optional Compose import; no code for us | service repository or `catalog` |
| `driver` | container with `device/v1` or another published contract | `extensions/` |
| `module` | container with own kinds and **described** pages | service repository |
| `look`, `language` | values and texts, no style sheet, no code | `design`, `web/` |

| | `ours` | `checked` | `foreign` | `self_built` |
| --- | --- | --- | --- | --- |
| Recognised by | our release run | entry in `catalog`, fixed publisher | source entered by an administrator | fleet key or none |
| Updates | by rule | by rule with equal rights | by hand (default) | by hand |
| Changes at devices | by rule | by rule | a person for each order | a person for each order |
| Unsigned | no | no | only by explicit decision | yes, sandbox first |
| Root | in the agent | no | no | only if root enters key and digest on the server |

Steps of a third party: template → `check` and `test` → sign → an administrator enters the source → publisher remembered → preview of rights → sandbox → order. A package names the contract versions it needs; an older fleet says "update OpsTend first" (`too_old`).

### 4.2 Repositories

| Repository | Why separate |
| --- | --- |
| `catalog` | packages of foreign software, references to checked extensions; tested every night in the lab, each entry says "last passed" with version and date; a checked copy ships with each release |
| `design` | element library for all our web pages |
| `inference`, `advisories`, `logs`, `identity`, `directory` | service images with their own rhythm; drivers for them stay here |
| `workstation`, `repo-guard`, `quality-guard`, `tabletop`, `mood`, `excaliplant` | useful without OpsTend |
| `vault-client` | contains a GPL program |
| `ansible` | foreign naming rules: generated modules, roles for first server and joining, event source that checks webhook signatures; tested on three distributions |
| `extension-template`, `.github` | start for others; shared release runs |

### 4.3 Operations

| Operation | Steps | Repeat | Turning point | Way back |
| --- | --- | --- | --- | --- |
| Merge | contract change first → code → `fast` → queue → squash | `safe` | merge | revert |
| Release | build once → test the outputs → sign in two places → publish by digest | `read_first` | publish | next release; raise the floor if unsafe |
| Agent release | own run with own identity; a server accepts the agent only from it | `read_first` | publish | as above |
| `preview → stable` | same digests after at least 7 days without a blocking finding | `safe` | mark | withdraw the mark |
| Update of `images.lock`, daily | look → mirror → install, update and restore in the lab → record → release | `safe` | record | old entry |

**A contract change** holds `contracts/`, `crates/pure/contracts`, what is generated from them, their texts, and the `match` arms the compiler or linter demands. An arm without code behind it yet answers `unsupported`. Anything else comes in the next pull request.

Every foreign image is mirrored to our registry by digest, so a digest deleted by its publisher stays available.

A release is red if one output lacks a signature, `release.json` names a digest that was not tested, or a page, command and tool list differs from the descriptions. It carries a list of all licences; images of applications: [logs.md](logs.md) 2.

### 4.4 Project files

| File | Says |
| --- | --- |
| `SECURITY.md` | report flaws privately; corrections appear in the newest version |
| `README.md` | Apache-2.0; written almost entirely with AI; manages Linux and Proxmox, never Windows or macOS |
| `docs/translations.md` | address and terms per language; languages no native speaker has read |
| Skill for reviews | reads across all areas, tries the change as a newcomer |

## 5. Invariants

| No. | Invariant |
| --- | --- |
| REP-1 | Every crate lies in exactly one folder of 2.1 and depends only on what 2.2 and 2.3 allow |
| REP-2 | A crate without input and output lies in `crates/pure/`, and only there |
| REP-3 | Only crates in `bin/` connect ports with drivers |
| REP-4 (security) | No `agent/root-*` crate, and no driver handed to one, reaches `http` or rustls |
| REP-5 (security) | The agent is accepted only from its own release run and with both signatures |
| REP-6 | `extensions/` uses nothing that a third party cannot use |
| REP-7 (security) | No foreign code is loaded into a process of ours |
| REP-8 | Every foreign image of a release is named by digest in `images.lock` and nowhere else |
| REP-9 | One release has one version and one build; what is tested is what is published |
| REP-10 (security) | More rights, another publisher or a lower version never update by themselves, except rights an administrator has switched to automatic |
| REP-11 | Every kind of change that the rules allow has an order of pull requests in which each one is green |

## 6. Patterns

P1 · P2 · P13 · P17 · P18 of [patterns.md](patterns.md).

## 7. Test cases

| Level | Cases |
| --- | --- |
| 1 | one violation per row of 2.2; cycle in `pure`; file access in `pure`; rustls below `root-common`; an area that uses another one inside `areas`; crate outside the folders; `root-net` depends on `root-general`; second crate with SQLite; generated file changed by hand; image without digest |
| 2 | `layers.toml` equals the crates that exist; played against the gate: new crate, new exception, new variant of a contract, each green, and each red with one foreign file more |
| 6 | long run with disturbances; a checker proves that two controllers never confirmed different entries |
| 4 | published contracts against the last release; old examples stay valid |
| 5 | every driver and fake passes the suite of its port; `opstend-kit` from outside the repository |
| 7 | the static file starts on every base system |
| 8 | fresh setup, update from the last `stable`, restore, all from published digests, without internet where promised |
| 10 | package with a foreign publisher, missing second signature, lower version, agent signed by the wrong run |
| 13 | each rule of `xtask layers` switched off must turn a violation red |

## 8. Phase

| Phase | Arrives |
| --- | --- |
| N0, N1 | 8.1; `os-linux` with Debian only; releases signed by the pipeline |
| N2 | moves, cluster store, long run |
| N3 | other base systems, Proxmox, libvirt |
| N4 | `net` and `identity` in full, `service-kit`, broker in full, `extensions/`, `opstend-kit` |
| N5 | second signing place with an equal build, before the first foreign use; `security` and `ops` in full, `catalog`, `images.lock` run, `stable` |
| N6 | Zorec, MCP and A2A, all pages |

### 8.1 Work packages

A package owns its folders. One person merges and owns the root `Cargo.toml`, `Cargo.lock`, `layers.toml`, `contracts/`, `bin/` and the numbers of the migrations; others hand in changes there.

| Package | Content | After |
| --- | --- | --- |
| P0, alone | workspace, small gate | – |
| P1, alone | [formats.md](formats.md) and [contracts.md](contracts.md) as code: types, effects, operations of S1, `ports`, about 13 kinds | P0 |
| P2 | `flow` with crash suite | P1 |
| P3 | `base/` without `store` | P1 |
| P4 | `ledger`, `agent-core` | P1 |
| P5 | `kernel-core`, `describe`, `store` | P1 |
| P6 | `tools/lab`, `tools/testkit`, test application with a database, written list of all promises | P1 |
| P7 | web frame against an imitated API | P1 |

P2 to P7 run side by side; then N1 in slices, each ending with something a person can see:

| Slice | Result | Side by side |
| --- | --- | --- |
| S1 Frame | one order with one step: command → control plane → agent → container runs → receipt; true again after the agent is killed in between | agent, `linux` · `kernel`, `api`, `cli` · `podman`, `registry` |
| S2 Change | install, update with trial, back, with real data | `apps-core` · `storage-core`, `volumes` · `net-core` |
| S3 Save | back up; restore the application, one file, and everything on an empty server. Starts once `volume.hold` stands | `backup-core`, `restic`, `targets` · paper code, package, `rescue` |
| S4 Finish | usable in the app | secrets, OpenBao (possible beside S2) · pages · start without control plane, healing, halt, one message · setup, accounts, self-update with way back |
| S5 Stop 1 | power cuts on a real server; memory, build time, length of backup tests measured | all |

## 9. Limits

- Folder rules stop wrong imports; only reading finds rebuilt logic of another area.
- Cargo features of `store` must not leak; the gate builds each program alone.
- A root driver can do everything.
- `checked` packages were read by a person only at the first version and when rights grow.
- Build time with about 60 crates is (unproven).
