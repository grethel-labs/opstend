# Applications, machines and runtimes

## 1. Purpose

This area turns a signed package into a running application: proposal, place, memory promise, trial, start, update and removal.
Containers, guests and whole machines follow one model and one flow ([flow.md](flow.md)).

## 2. Objects

| Kind | `spec` | `status` |
| --- | --- | --- |
| `Package` (immutable) | `id, version, digest, kind, publisher, body` | `signature, trust, rights[], scan[]` |
| `Application` | `package, values, overrides, bindings[], place, run, recovery, on_no_answer, rank, ring, prove_for, update, keep_days` | `state, releases[], run_right, id_range, conditions[]` |
| `Instance` | `application, release, role, machine, driver, volumes[], epoch, limits, expires` | `units[] {state, restarts, ended {by, how, code}}, checks[], effective, envelope` |
| `Machine` | `kind, management, driver, node, cpu, memory, disks[], nics[] (up to 8, own routes), devices[] (USB, display, serial), image, gpu, zone, run, recovery, rank` | `binding, state, capabilities[], guests[], run_right, envelope` |

`envelope` is written by the security area ([security.md](security.md) 2), everything else by this one.

Fields, not kinds: **Release** `{number, digests, values, secret_versions, limits, rights, proven, suspect}`, immutable · **MemoryClaim** `{owner, node, memory, gpu, until}` · **IdRange** `{owner, start, size, state}` · **Binding** `{provider, type, scope, inputs, events, group_roles}` → `{address, ca, credential, valid_until}` · **Kept application**: an `Application` in state `removed_kept` with release, values, secrets, volumes and address together.

| Field | Values |
| --- | --- |
| `run` | `running`, or `stopped {by, reason}`; survives restart, update, backup, restore and move |
| `recovery` | `off`, `ask` (default), `automatic`; see 4.6 |
| instance `role` | `live` (at most one), `pilot`, `trial`, `kept {replaced or branch}`, `build` |
| `rank` of application and machine | `required, production, people, unknown, test, throwaway, first_to_go`; who gives way under memory pressure ([memory.md](memory.md) 2). Found guests start as `unknown` |
| machine `kind` | `server, app, shared, workstation, appliance, workshop, foreign` |
| `management` | `observe`, `maintain` (agent inside), `own` |
| `trust` | `ours`, `checked`, `foreign`, `self_built` |
| data `class` | `keep`, `download` (can be fetched again), `cache`; in the first 14 days all count as `keep` |

### 2.1 States of an application

| From → to | Trigger |
| --- | --- |
| – → `installing` → `running` | install order, turning point passed |
| `installing` → `failed_install` | way back finished; buttons **correct**, **again**, **discard** |
| `running` ↔ `stopped` | change of `run` |
| `running` ↔ `degraded` | a required check fails, or an optional part is missing |
| any → `unknown` | no fresh observation; nothing is deleted or recreated from it |
| any → `removing` → `removed_kept` or gone | removal order |
| `removed_kept` → `installing` | install again with data |

While an order works on an application, its state names order and step and asks nobody to check anything, whoever leads.

### 2.2 Package

A signed OCI artefact, so a package needs no own server. Strict: an unknown field is refused with its line.

| Group | Fields |
| --- | --- |
| Identity | `apiVersion, kind (app, machine, driver, module, look, language), id, version, summary, notes, architectures` |
| Parts | `units[]` with image by digest, command, environment, volumes, secrets, devices, limits, health, start order; program variants |
| Values | `settings {type, default, minimum, secret, generate, form (plain, argon2id), from, help, trial value}`, `files[] {path, text}`, `first_start {download_gb, wait}` |
| Needs | `requires {memory, disk, cpu_features, runtime and kernel version, devices, reach, labels}`, `prefers {with, apart_from}`, `uses` |
| Offers | `ports, web, panel, provides, sign_in (oidc, forward_auth, none), closed_paths, proxy_protocol, actions {input, preview, role, secret, read}` |
| Rights | `egress, devices, neighbours, nested_containers`, each with `purpose` and `trial` |
| Life | `data {class}, checks, stop_grace, quiet_start {possible, enter, leave}, secrets.reload, update {auto, restores_from}, build` |
| Backup | `backup {consistency: live / pause / command, include[], exclude[], export {command, load}, proof}`; meaning in [backup.md](backup.md) 2. Required as soon as a volume has class `keep` |

Compose and existing Quadlets are imported into this form. Refused with a remedy: privileged mode, host network, host paths, own host ports.
`from` builds a value from others; it is as secret as its most secret part. With `form: argon2id` the hash is made when the value is set, and the server may read only the hash. `files[]` are configuration files up to 16 KB with settings as placeholders; with a secret inside only in memory.
The rights list is computed from the package. Images are scanned for secrets and risky settings; the preview names the finding, never the value.

## 3. Ports

### 3.1 Needed: `ContainerRuntime` and `MachineDriver`

`capability, fetch, apply, start, stop, inspect, watch, remove, exec, logs, console`; machines also `find` and optional `snapshot, rollback, clone, reset, migrate`; signatures in [contracts.md](contracts.md) 7. `stop` reports `Ended {clean, killed}`, never a proof.

Drivers: Podman, containers and virtual machines of Proxmox, libvirt, others later. A driver is selectable only after the whole suite passed on it: start, stop, crash restart, backup, restore, console, publishing, trial, enclosure.
Podman runs as root with an own user namespace per application. The driver uses Podman's local socket, which only the root part can open; units of the service manager start and stop. A copied container without our protection is not started; OpsTend makes the copy anew.

### 3.2 Needed: others

| From | Functions |
| --- | --- |
| [net.md](net.md) 3.2 | `reserve_service`, `prepare`, `close`, `switch`, `open`, `clean_up` |
| [storage.md](storage.md) 3.4 | `volume.create, grow, precopy, take, hold, release`, `way` |
| [backup.md](backup.md) 3.3 | `backup.point, load, verify` |
| [security.md](security.md) 3.2 | `covers`, `distance`, `permit` |
| [secrets.md](secrets.md) 3 | `grant`, `withdraw_grant`, `generate`, `deliver`, `rotate` |
| [identity.md](identity.md) 3.4 | `ensure_login` for applications that sign people in |
| agent | `Limits`, `Enclosure` ([agent.md](agent.md) 3.3) |

### 3.3 Offered

| Function | Input → output |
| --- | --- |
| `propose` | package, link, image or Compose file, wishes → proposal with `plan_digest` |
| `install, change, update, move, restore, promote, back, remove` | digest, deviations → order. This area owns the flow of restoring, [backup.md](backup.md) the data |
| `start, stop(reason), restart` | → light order |
| `place(application)` | → servers with `{ok, reason, remedy}` and points |
| `capacity(node)` | → budget with all holders |
| `run_action(name, input)` | → result; risk from the package, at least `noticeable` if it writes |
| `Endpoint::of(instance)` | → `{node, internal_address, ports[]}` or `not_found`, `unavailable` |
| `bind(inputs), renew, unbind` | → binding |
| steps for [flow.md](flow.md): `image.fetch` · `instance.prepare, stop, stop_proof, start(epoch, quiet), leave_quiet, keep, remove` · `trial.run` · `check.inside, outside` | built on the runtime port; `check.outside` uses `NodeNet::measure`; each → receipt, `trial.run` → verdict of 4.4, `stop_proof` → signed receipt |
| `adopt(machine, mode)`, `lend`, `return` | → order |

Events: `apps.instance.ready, .ended, .unreachable` · `apps.trial.finished` · `apps.release.available` · `apps.place.violated` · `apps.capacity.refused` · `apps.machine.found`.

## 4. Flows

| Operation | Repeat | Turning point | Way back |
| --- | --- | --- | --- |
| Install, update, move, restore, runtime change | per step, [flow.md](flow.md) 4 | opening | compensating |
| Start, stop, restart | `safe` | – | the opposite; each start with a new epoch |
| Remove, keep data | `safe` | none | install again with data |
| Remove finally | `safe` | first deletion | none; once-proof or `close` |
| Adopt a guest | `read_first` | none | remove the mark |
| Package action | as declared, else `never` | its start | as the package says |
| Lend a workshop | `read_first` | – | reset |

### 4.1 Installing and removing

- **One page:** place with reason, who reaches it, rights in sentences, backup, updates, cost, obstacles with remedy. Asked are only required values and large openings. The click on "Install" is the approval.
- **Flaws:** the images are checked before ([ops.md](ops.md) 4.5). A critical or exploited one, or missing, incomplete or outdated data, waits for a person, who sees the list.
- **Values:** minimum of the package, then the person's value, then the default. An update keeps the person's value; if it is below a new minimum, it is raised and named.
- **Discard** removes only what the order created, and the name is free at once.
- **Final removal** checks all obstacles before the first deletion and reaches every place: backups, secrets, names, openings, findings. Proof and silent servers: [ledger.md](ledger.md) 4.
- **ID range:** 65,536 per application, below 2^31, claimed in the kernel, checked against the server before first use. Never used again. Trials use a local pool.

### 4.2 Place

First filters with a reason per server (architecture, device, memory, space, capability, distance), then points (data, separation, wish). `unknown` is not yes.

| Feature | Proposed place |
| --- | --- |
| signed, reachable at home only, or from the internet behind sign-in | container on the server |
| ours or checked, reachable from the internet without sign-in | the **outer machine** ([security.md](security.md) 4.4); or at home a machine of kind `shared` that only the gateway reaches, made on first need |
| foreign, self-built, runs foreign code or own containers | own machine, also when it is published |
| holds keys for others: secrets store, directory, sign-in | container on the server or own machine; never the outer machine |
| no virtualisation or too little memory | container, with the weaker distance shown |

Publishing without sign-in includes the move to this place in the same order. A person may accept the smaller distance for at most 90 days; it stays visible.

### 4.3 Memory promise

Every start needs a claim: [memory.md](memory.md) 1. Starting without enough memory: [options.md](options.md) 5.

### 4.4 Trial

The new release runs on a copy of the data, without the real volume, home network, devices or real secrets of other services. The way out is limited to targets with `trial: true`; "nothing" and "as in production" are selectable (assumption A6). Packages adopted from 1.x keep the way out of production until the field is set. Zorec may add up to 20 checks of fixed kinds (`http, tcp, command, page, same`), run against both; one check by a model at a time in the fleet, none when memory is short.

| Verdict | When | Then |
| --- | --- | --- |
| `passed` | all required checks pass | the order goes on |
| `failed` | a check fails on the copy but not in production | this release is stopped |
| `inconclusive(reason)` | the same check fails in production; blocked target; incomplete copy; no claim; memory pressure; start too long | remedy, at most three new tries, then a question |

It ends early after 2 minutes of high memory pressure, three kernel kills, or when less than 10 % or 2 GB of disk is free. The first start may take the download at 1 MB/s plus 30 minutes, without a known size 2 hours.
A **pilot** is a trial for a person: empty or copied data, an end date, and `promote` or discard.

### 4.5 Updates

- Automatic by default are patch and minor versions of the followed line; major versions and more rights ask ([kernel.md](kernel.md) 4.1).
- `ring` of server and application (`early, normal, late`) and the waiting time between them order the wave; a failure stops it. Security updates do not wait for the weekly bundle.
- The preview lists backup points that only the old version can read (`restores_from`).
- Images stay in the fleet as long as a release, way back or kept application needs them. Neighbours copy them with node certificates, unreachable for applications.
- Self-built: exact commit, no secret and no signing key, named hosts through a proxy that logs, at most 2 processors, 4 GB, 1 hour; provenance and parts list. An image that the project never names stops the build until an administrator allows it. For another processor it is built there or emulated. New commits are followed with the same access; a branch can run beside as a `pilot`.
- Without a model, fixed rules make a first package from the Compose and container files of a repository.
- A `suspect` release is no way back.

### 4.6 Keep running

Checks run from three places: `inside`, `address`, `published`. The state names the failing one. Restarts follow [agent.md](agent.md) 4.4.

**`recovery: automatic`** needs at least three votes and a server whose lease holds ([agent.md](agent.md) 4.5); otherwise it cannot be chosen, and the page says why. With fewer votes later it acts as `ask`. Never for the control plane, secrets store, directory, sign-in or name service.

`on_no_answer` is `branch_after_10min` (default), `branch_now` or `wait`. A **branch** runs after the lease ended, without a run right, reachable on its own site only; the old data is held first.

| The control plane is back, and the run right | Then |
| --- | --- |
| has not moved | the branch is the only line: it becomes `live` with epoch + 1, without a question or restart |
| has moved | the branch stops; both lines stay, and a person chooses |

A branch people wrote to is deleted only with a once-proof or `close`, and a verified backup point **of this branch**.

### 4.7 Machines and taking over

OpsTend finds guests itself and offers for each:

| Mode | OpsTend does |
| --- | --- |
| `observe` | shows, warns; autostart stays as it is |
| `maintain` | also joins the system inside by agent |
| `own` | also starts, stops, changes, backs up, updates |

Adopting writes our mark, then verifies that nothing else changed, also inside. Leaving removes the mark. A guest may have high availability of Proxmox **or** `recovery: automatic`, never both, because Proxmox starts guests without asking for the epoch.
Machines made by an order: [machines.md](machines.md). Machine operations are power, size, snapshot, rollback, clone, console and migration. Clusters, quorum and high-availability rules are shown and changed by orders.
Servers and applications of version 1.x arrive the same way (assumption A5).

**Workshop:** one machine at a time for AI and foreign code, entered by browser terminal or, if chosen, SSH, without an agent inside, 60 minutes by default, at most 8 hours, no secrets, named targets only. Then it is reset. Its results are proposals that no rule approves.

### 4.8 Bindings

Kinds are `service`, `login`, `directory.read` and `directory.manage` (needs approval). A package names what it `uses`; the proposal offers a fitting provider that exists, or installs one as a sub-order that runs first. A package the secrets store itself needs gets its first secrets from the root part of its server, which hands them over once the store answers. `bind` creates an own account at the provider and delivers address, CA and credential as a secret. `renew` keeps the old credential until the new one was used; `secrets.reload` says how the consumer takes it over. `unbind` runs on removal. A provider with consumers is not removed; they are named. Another provider for the same place: [options.md](options.md) 7.

## 5. Invariants

| No. | Invariant |
| --- | --- |
| APP-1 | At most one instance per application holds the run right, and only `live` |
| APP-2 | No instance starts without a claim |
| APP-3 (security) | Only digests are run, and the publisher is checked on the server |
| APP-4 (security) | A trial reaches no production data, device, home network or undeclared target |
| APP-5 | `inconclusive` is never shown as failure of the release or as success |
| APP-6 | `unknown` never leads to deletion or recreation |
| APP-7 | `run: stopped` outlives every flow |
| APP-8 | Discarding removes nothing that existed before |
| APP-9 | Adopting changes nothing except the mark |
| APP-10 (security) | More rights than before wait for a person or an administrator's rule; a critical or exploited flaw at installation waits for a person |
| APP-11 | An ID range belongs to one owner for ever |
| APP-12 (security) | Openings of a `kept` instance have ended |
| APP-13 | An image needed for a way back is not deleted |
| APP-14 | A branch with data of people is never deleted without a proof and its own verified point |
| APP-15 | `automatic` exists only with three votes and a proven lease |
| APP-16 (security) | With `form: argon2id` the password itself never reaches a server of the application |

## 6. Patterns

P1 · P2 · P3 · P5 · P6 · P7 · P8 · P13 · P16 · P17 · P18 of [patterns.md](patterns.md).

## 7. Test cases

| Level | Cases |
| --- | --- |
| 2 | value precedence, composed values, place, verdict table |
| 3 | every variant of flow.md 4.2; removal with a silent server |
| 4, 5 | every 1.x package is read, or refused with its line; driver suites |
| 6 | move with a late answer; two orders for the last memory; control plane away for 20 minutes, with and without a takeover |
| 7, 8 | install, fail, correct, discard; adopt and release a guest; crash restart; stop that ends in a kill; application of 1.x taken over with all data |
| 9 | one-page install with one click; each failure has its three buttons; change of leader during a move |
| 10 | trial that tries to reach out; package with hidden rights; false publisher; image with an exploited flaw; server searched for the password behind `argon2id` |
| 11 | ten updates in parallel without exceeding the budget |
| 13 | mutations of verdict and budget |

## 8. Phase

| Phase | Arrives |
| --- | --- |
| N1 | packages, Podman, install, update, back, trial, remove, budget on one server; an own small test application with a database |
| N2 | move, recovery, place, bindings across servers |
| N3 | Proxmox guests, adoption, machine operations, outer machine |
| N4 | checks from `published`, publishing with move |
| N5 | self-built software, rings, rights rules, flaws before installation |
| N6 | workshop, workstations, drivers as packages |

## 9. Limits

- A trial proves that the new release starts with a copy, not more.
- Quiet start depends on the package; without it, some work may happen before the check.
- Application containers of Proxmox and shared graphics cards in machines are (unproven).
