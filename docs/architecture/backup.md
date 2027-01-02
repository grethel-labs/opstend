# Backup and restore

## 1. Purpose

Backup keeps checked states of every application, of the control plane and of other systems, and brings each of them back, also on other hardware.
Every source has its own key, and one paper code opens all of them without OpsTend.
Who only stores a backup cannot read it, and the vault keeps what the fleet deletes.

Related: [storage.md](storage.md), [flow.md](flow.md), [secrets.md](secrets.md), [identity.md](identity.md), [agent.md](agent.md) (rescue tool), [ledger.md](ledger.md), [formats.md](formats.md) (code, package, key files).

## 2. Objects

| Kind | Desired | Status | Lifetime |
| --- | --- | --- | --- |
| `BackupSource` | `what, contents, schedule, keep, repositories[] {target, role: first / mirror / own / vault, keep?}, with_image, limit` | `key_id, recipients[], last_ok, damaged[], thinning_held_by[], package, measured {duration, size}` | with the thing; afterwards until its last point is gone |
| `BackupPoint` | `holds[], note` | see 2.2 | until thinned or finally deleted |

Written by module `backup`; agents report facts.
`what`: `application`, `database`, `directory`, `secrets_store`, `control_plane`, `machine`, `workstation`, `external`, `images` (self-built), `audit`.

**Contents** come from the package field `backup {consistency: live / pause / command, include[], exclude[], export {command, load}, proof}`. Exclusions are listed. A package with a `keep` volume and no source cannot be installed. A `branch` is a `BackupSource` of its own, with its own verified point. A foreign thing may say "back this up yourself"; it is shown as not secured.

### 2.1 Keys

Each source has a random 256-bit key K, made by root on its server. K opens the repository of this source only. It is sealed with age (ML-KEM-768 with X25519) to:

1. the public part of the paper code,
2. the server itself and its deputies (`Node.status.deputies`).

Each server has a **seal key**, held by root and signed by its node key; recipients are checked against the ledger entry `node` or `key`. The sealed file `keys/<repository>.age` lies beside the repository and in the emergency package, `secrets.age` with the same recipients in the point. The control plane holds them only sealed. Before a seal key changes, its server reseals what it can open.
**New K:** when a deputyship ends, a server leaves or counts as taken over, every repository whose K it could open gets a successor with a new K. The old one is only read and thinned out.

### 2.2 Point

| Part | Content |
| --- | --- |
| `data` | folders of the volume, and the database export |
| `point.json` | package, release, settings, data format, used number range, processor type, what was left out |
| `secrets.age` | the secrets this state needs |
| `image` | images by digest, in the same repository, so equal parts are stored once. Deselected, the point says "program only from the internet" |

Status: `taken_at, arrived_at (by the storing side), state, copies[] {target, state, arrived_at, checked_at}, tests[] {at, kind, verdict, duration}, export, suspicion`.
State per copy: `writing → incomplete | complete → checked`, later `damaged` or `gone`. `tested` needs a passed start. Nothing but `checked` or `tested` is **verified**.

## 3. Ports

### 3.1 Needed: `Repository` (restic, version 0.20 or later, shipped by us)

| Function | Input → output | Errors |
| --- | --- | --- |
| `init` | `target, key` → identifier; by one server, which holds the lane of the target | `conflict/identity_mismatch`, `unavailable` |
| `write` | `paths, tags, limit` → point with `complete / incomplete` | `busy`, `unavailable`, `unavailable/exhausted`, `failed` |
| `list` | → points, also unknown ones | `rejected`, `failed/repository_damaged` |
| `check` | `share of data to read` → verdict | `failed/repository_damaged`, `timeout` |
| `read` | `point, paths, to` → files, holes kept | `not_found`, `failed/repository_damaged` |
| `copy` | `points[], from, to` → points in the other repository, same K | as `write` |
| `thin` | `points[]` → receipt | `denied`, `busy` |
| `unlock` | only own server, process gone | `busy` |

Later a driver `pbs` for Proxmox Backup Server shows points of whole machines, makes one before risky orders, and test-restores one a month.
Exit code 3 of restic is ambiguous: it gives `incomplete`, never success.

### 3.2 Needed: others

[Storage](storage.md): `TargetDriver`, `way`, `volume.hold`, `volume.release`, `volume.create`. [Secrets](secrets.md): `snapshot`. [Identity](identity.md): `backup(data / full)`. [Apps](apps.md): `instance.stop`, `instance.start`, `trial.run`, `exec`. [Kernel](kernel.md): `snapshot()`. [Security](security.md): `verify`. Agent: streams, held area `backup_plan`.

### 3.3 Offered

| Function | Input → output | Errors |
| --- | --- | --- |
| `backup.point` | `source, reason, StopProof?` → point, at least `complete` in the first repository | as `write` |
| `backup.verify` | `point, depth: names / data / start` → `passed, failed, inconclusive` with facts | `busy`, `timeout` |
| `points(source)` | → timeline with events, fastest verified place, measured duration | – |
| `restore_plan(target, point, parts)` | → data steps, lost data, verdict of 4.7, for *Restore* of [apps.md](apps.md) 3.3 | `invalid`, `unsupported`, `unavailable` |
| `open(point, mode)` | → read-only files, or the application beside | `denied`, `needs_approval` |
| `reseal(source, recipients)` | on a server that holds K, or by the rescue tool → new sealed file | `denied`, `needs_approval/proof_missing` |
| `backup.load` | `point, parts, to` → new volume in state `copy`, compared; step of a restore | as `read`, `unavailable/exhausted` |
| `newer_than(volume, moment)` | → `CheckedBackup` or reason | – |
| `repository.forget` | `repository, DeletePermit` → receipt | `needs_approval/proof_missing`, `busy` |
| `may_go_down(target, duration)` | as in [kernel.md](kernel.md) 3.2 | – |

## 4. Flows

| Operation | Repeat | Turning point | Way back |
| --- | --- | --- | --- |
| Back up | `read_first` (by tag) | – | point stays `incomplete` |
| Copy to another target | `safe` | – | partial files go |
| Thin out | `read_first` | deletion after the 30 days | until then the mark is removed |
| Restore application or machine | as [flow.md](flow.md) 4.2 | opening | today's state, 14 days |
| Restore file or folder | `safe` | exchange | old file beside it, 14 days |
| Change the code | `read_first` | entry `key` | none |
| Rebuild the fleet | `read_first` | entry `key` with new history | none |

### 4.1 Backing up

1. Prepare: export, pause or stop, following the 60-second rule of [storage.md](storage.md) 4.1. Without a snapshot a second pass runs while stopped.
2. Write to the **first repository**: on another server, else another disk, else the same disk. The last two bring the finding `only_one_place`, which says what the loss of this server or disk would take. A person can mark it as intended without an end.
3. Release and start again. This always runs, also after an agent restart.
4. Check, transfer to the other targets, check there, thin out.

An unreachable target delays only its own copy. A database is also exported weekly and before each major version, and the export is checked by loading it into an empty database (unproven). Without it the source shows "other processor: no".

| Source | Special rule |
| --- | --- |
| `directory` | data nightly; full copy weekly with the keys of its CA; both leave the site |
| `secrets_store` | snapshot with `key_id`; its unseal key enters the emergency package sealed to the code |
| `control_plane` | the emergency package, never a copy of the running disk |
| `machine` | own: data disk only; foreign: whole disks |
| `workstation` | one per person and project |
| `external` | configuration or files, through their driver |

Without the control plane the agent follows its last plan into the first repository, and transfers and deletes nothing.

### 4.2 Storing side

- On a `server` target the repository is append-only. That server checks each file name against its SHA-256 and sets the arrival time, which alone counts. Thinning needs K **and** a short delete window for this source; removed files stay there 30 days as links, and no order shortens that.
- **Retention:** each source has one `keep`, by default 7 daily, 4 weekly, 6 monthly. It applies everywhere, unless a target has its own, for all sources or this one.
- `mirror` (same retention): files are copied without a key, only while nobody writes. Deletions follow after 30 days and a passed check.
- `own` (target with its own `keep`): a repository of its own with the same K. A server that holds K, the one of the source or a deputy, copies the points there and thins out there. A point is marked first and deleted 30 days later.
- A target that refuses deletion is never thinned out, and the page says so. Shortening any `keep` needs a once-proof.
- Always kept: the two newest verified, the last tested, the last one before the first suspicion, and until a person deletes them: points made by hand, and all points of a removed application.
- Thinning is held while a check is missing, old or `Unknown`, something reads, encryption or a break-in is suspected, unknown points exist, the disk is `weak` or the clock unsafe, and for 14 days after a restore.

**Damage:** the repository is set aside, never deleted; a new one begins at once. A second time within 30 days stops this target and asks a person.

### 4.3 Checks and rehearsals

| When | What |
| --- | --- |
| Every point | names and structure, then **restored and started in an envelope without a way out**; the package's `proof` decides. No memory free: `inconclusive`, again next night |
| Weekly | 10 % of the data at each other place is read back |
| Monthly | a changing source is fetched from outside, if it lies there, and started without any registry. A deputy reads a source straight from the vault |
| Every new snapshot of the secrets store | **without the code:** the root part on its server opens it in an empty environment with the key meant for the package, reads a test value, seals the key to the code, signs both digests |
| Every half year, as a reminder that can be switched off | **with the code, by a person:** in one sitting the rescue tool opens the newest package, and one source straight from the vault if no deputy does |
| Yearly | total loss and break-in, in an empty environment with that package |

The page shows both proofs side by side with their dates. Rehearsals touch no real address, device or service.

### 4.4 Paper code and emergency package

One code of 256 random bits. The rescue tool on a person's computer or the terminal at setup makes it; a browser can be chosen, with a warning. It gives two key pairs, for opening and signing; their public parts stand in the ledger. It is stored nowhere; where it may be typed: [recovery.md](recovery.md) 1.

**The sheet**, printed twice: code · where copies lie, with access, or "only on this server" · three lines each for outage, break-in, lost phone · fingerprints of our release key and the first ledger entry · registrar, router, rented server · reading with restic alone. It names no access to the vault and can be split in two.

**The emergency package** `start/<time>-<number>.age` holds all that a new fleet needs ([formats.md](formats.md) 8).

- Signed by the leader's node key and sealed to the code; what the control plane may not see goes in already sealed.
- Within 10 minutes after a change it lies on every own server, then at the targets and in the vault. "Ready" means read back and digest compared; "opened" is said only after the proof with the code.
- Without a place outside the fleet, the page recommends one and offers the package as a download; both can be declined for good. The package is ready and nothing waits.
- Kept: 3 newest, 7 days, 4 weeks, one a month for a year.
- Beside it in clear: label, rescue tool, both signed, and how to read all without OpsTend.

**New code:** entry `key` → servers reseal K → the rescue tool reseals sources without a server. If someone else saw the sheet, all repositories begin anew.

### 4.5 The vault

Optional: a place outside the fleet that **pulls**. It has no open port and no key, and no server holds an access to it.

| Rule | |
| --- | --- |
| Accepts | "fetch now", "show state", "hand out files"; nothing that deletes |
| Checks | names against SHA-256, signatures of log heads and packages |
| Vanished files | stay 90 days; `config`, key files and the last point read by someone else always stay |
| Many files vanish | stops deleting until a person on site decides |
| Full | keeps the old, refuses the new, and reports by its own channel |
| Distance | at least 3 to the source, 4 to the control plane. On a server of the fleet it is called "copy", not "vault" |

A **note box** is a folder at a target, named in the ledger, for signed detach notes.

### 4.6 Restore

It asks what, when and where. Preselected is the newest verified point, or the newest before the first suspicion. Unchecked points are visible, damaged ones not selectable.

| Case | Way |
| --- | --- |
| File or folder | read, write beside, exchange; the application runs on where its package allows |
| Look first | "open beside": a copy in an envelope without a way out, ends after one day |
| Whole application, back in time | flow *Restore*; today's state is saved first. Without can be chosen after a warning; the replaced data then stays 7 days on the server |
| Deleted by mistake | removed applications keep data, settings, accesses and address until a person deletes them finally; then from a point |
| Whole server | "replace": a new server takes over role, deputies and sources. Without a deputy the code opens them |
| Directory, secrets store | each with its matching key and release; never by mixing two states |
| OpsTend itself, or everything | from the package, with a new history: 4.7. After a mere move of OpsTend to another guest the old copy stays 14 days (0 to 365), with "back" |

- The preview adds the loss since then and the **measured** duration.
- A restore never gives more access than today. After total loss the ledger decides.
- After opening, "back again" is offered for 14 days. After restoring OpsTend or the secrets store, the start page lists for two weeks what was withdrawn since.
- Reading others' data asks for the passkey once per session.
- Restoring to a server that is no deputy is `serious`. Web, phone and `opstend restore` offer the same; Zorec only prepares.

### 4.7 Rebuild

[recovery.md](recovery.md).

## 5. Invariants

| No. | Invariant |
| --- | --- |
| BAK-1 | Only complete, checked points are offered first or counted as backup |
| BAK-2 (security) | A storing side that is no deputy of the source cannot read it |
| BAK-3 (security) | No order removes the last verified copy without a person's proof, and none shortens the 30 days before deletion |
| BAK-4 (security) | K is never in the control plane unsealed |
| BAK-5 | Release runs after every preparation, also after a crash |
| BAK-6 | The code and one place that still has a copy are enough to read every source, without OpsTend and registries |
| BAK-7 | A package is "ready" only after it was read back, and "opened" only after a person did it with the code |
| BAK-8 | A failed restore leaves today's state unchanged |
| BAK-9 (security) | A restore widens no opening and no right |
| BAK-10 (security) | After a code change no source is left that only the old code opens |
| BAK-11 | `inconclusive` is never shown as passed |
| BAK-12 (security) | Recipients are only the code, the server and its deputies from the ledger |
| BAK-13 (security) | Nothing written after a deputyship ended can be read with a K the former deputy knew |
| BAK-14 (security) | The unseal key leaves its server only sealed to the code, and only after it opened the snapshot it belongs to |
| BAK-15 | Nothing waits for a second server, a second disk or a place outside: a fleet with one place sets up, backs up, updates, restores and deletes |

## 6. Patterns

P1, P2, P4, P6, P8, P9, P11, P13, P16, P17.

## 7. Test cases

| Level | Cases |
| --- | --- |
| 2 | retention over random calendars, with a different `keep` per target |
| 3 | back up, copy, thin, code change, rebuild killed at each step |
| 4 | packages and points of older releases open |
| 5 | repository suite over each target kind; restic alone reads every source |
| 6 | source and storing side separated; two writers; two servers creating one repository; dead lock; former deputy at the successor repository |
| 7 | changed bit, missing file, full target, exit code 3 |
| 8 | every row of 4.6; wrong unseal key: no new package; package opened by a person; [recovery.md](recovery.md) 5; 1.x repositories stay readable, and each storage place keeps its retention |
| 9 | a beginner restores a file on a phone |
| 10 | hostile control plane: erase everything, add a recipient, back-dated points, exchange a package |
| 11 | 200 sources in one night |
| 13 | built-in errors: check always green, release skipped, recipient not verified |

## 8. Phase

| Phase | Arrives |
| --- | --- |
| N1 | sources, points, keys, code, package, targets outside as `mirror` or `own`, test of each point, restore of file and application, rescue tool reads |
| N2 | other servers as storing side, deputies, replace a server, controllers |
| N3 | machines, other hardware |
| N4 | all target kinds, directory and secrets store |
| N5 | vault (first a ready-made pulling container), note box, break-in rebuild, enforced proofs, yearly drill |
| N6 | timeline page, "open beside" for every application |
| later | `pbs` |

## 9. Limits

- Sheet **and** one place together read everything.
- Until N5 a hostile control plane can delete at targets that do not refuse deletion.
- Starting every point costs memory and time at night; the amount is (unproven).
- The vault cannot tell encrypted garbage from good data.
- At an `own` place a taken-over server with K can delete at once, unless the target refuses deletion.
