# Storage

## 1. Purpose

Storage gives every application a volume on its server, made with the native means of that server, and moves it without two writers.
It knows disks, network storage and storage providers, and offers all of them through one interface on every server.
It is a module of the control plane plus a part of the agent, without a container of its own (assumption A1).

Related: [backup.md](backup.md), [flow.md](flow.md) (order of steps, `StopProof`), [agent.md](agent.md), [apps.md](apps.md), [security.md](security.md), [patterns.md](patterns.md).

## 2. Objects

Module `storage`. Desired fields are written by orders, status by the module from receipts and observations.

| Kind | Desired | Status | Lifetime |
| --- | --- | --- | --- |
| `Disk` | `use: allowed / reserved / never` (default `never` until a person allows it), `replace` | `node, serial, wwn, kind, size, slot, health, health_source, wear, encrypted, unlock: tpm / remote / code / none` | while a server reports it; then 30 days as `gone` |
| `StorageTarget` | `kind, address, access` (reference), `delete_access` (optional reference), `site, max_parallel, quota`, `keep` (optional: own retention, [backup.md](backup.md) 4.2) | `capabilities[], reachable_from[], free, refuses_delete: always / until / no, lane_holder, checked_at` | until removed; refused while it holds the only verified copy of something |
| `Volume` | `owner, class, size_limit, folders[] {name, purpose or person, quota}, running_copy {to, every}, accepted_risks[] {what, by, at}` | `node, driver, binding, mark, epoch, state, used, promised, holds[], snapshot: Can` | until deleted under 4.4 |

`StorageTarget.kind`: `server` (repositories on a server of the fleet), `disk`, `nas`, `s3`, `webdav` (without TLS only as [options.md](options.md) 6), `sftp` (only with a stored host key), `rest` (restic), `rclone`, `provider` (a storage service reached only through its own program, pinned and run by us, one operation at a time).
Only `disk` and `nas` can carry working data; the others carry repositories and files. A `server` target may be rented: it stores, but cannot read.

`Volume.class` comes from the package: `keep`, `download`, `cache` ([apps.md](apps.md) 2). Each application has one volume per class, and its named volumes are folders in it, so one snapshot is one moment.

Fields, not kinds: storage class, pool, share and snapshot. File sharing for people is an application with an opening `data` on the volume; a volume knows no protocol.

### 2.1 Ownership mark

The mark is stored **on the thing itself**: as a property of the dataset, a tag of the logical volume, a field of the guest disk, or a file in the root of the folder.

| Field | Meaning |
| --- | --- |
| `fleet, volume` | identifiers of fleet and object |
| `owner, package` | application and package identifier. Another package does not get the volume, even with the same application number |
| `class` | as above |
| `epoch` | `(history, number)`, highest that attached it for writing |
| `created_by` | the order that created it; a late clean-up removes only what carries its own order |

The UUID of a file system is never a mark, as cloned disks share it. A missing or unreadable mark gives `Unknown`, never "empty": nothing is created, deleted or written there.

### 2.2 States of a volume

```
creating → ready ⇄ attached ⇄ handed_over → kept → deleted
              ↘ copy (not valid) → ready | dropped
any → unknown (no fresh observation) → the earlier state
```

| State | Meaning |
| --- | --- |
| `copy` | target of `precopy` or a running copy; can never be attached for writing |
| `handed_over` | its run right has moved on; read-only at most; a way back attaches it with a higher epoch |
| `kept` | `replaced`, with the date until which it stays, or `branch`, without a date |

### 2.3 Health of a disk

`good`, `weak`, `failing` or `Unknown`. Sources: SMART and NVMe data, errors and scrubs of ZFS, Btrfs and mdadm, Redfish behind a RAID controller. A disk in a USB case without data is `Unknown`, not good.

| Health | At once, without asking | Proposed |
| --- | --- | --- |
| `weak` | back up all sources on it, place no new volume there, stop thinning of repositories there | move volumes, replace the disk, with serial number and slot |
| `failing` | also: a second copy of the repositories that lie there | move first |

## 3. Ports

### 3.1 Needed: `VolumeDriver` (in the agent)

One driver per mechanism. All changing functions carry the step key and are read back.

| Function | Input → output | Errors |
| --- | --- | --- |
| `capability` | `node, pool` → `Can` for snapshot, clone, send difference, quota, grow online, sparse files | – |
| `find` | `node` → things with a mark, and things without | `unavailable` |
| `create` | `volume, size` → binding; mark written before first use | `unavailable/exhausted`, `unsupported`, `conflict/identity_mismatch` |
| `attach` | `volume, epoch, mode: write / read` → path or device | `conflict/stale_epoch`, `conflict/identity_mismatch`, `busy` |
| `detach` | `volume` → receipt | `busy`, `timeout` |
| `measure` | `volume` → `Observation{used, promised, free, files}` | `timeout` |
| `grow` | `volume, size` → receipt | `unsupported`, `unavailable/exhausted` |
| `hold`, `release` | `volume, reason, until` → `Hold` (snapshot); `Hold` → receipt | `unsupported/no_snapshot`, `unavailable/exhausted` |
| `clone` | `Hold` or `volume` → new volume in state `copy` | as `hold` |
| `send`, `receive` | `volume or Hold, since?` → stream with digest; stream → `copy` | `timeout`, `failed`, `conflict/identity_mismatch` |
| `fence` | `volume, node, epoch` → `Fence`: this node can no longer reach the shared storage, read back | `unsupported`, `unavailable` |
| `delete` | `volume, OwnedBy, DeletePermit` → receipt | `needs_approval/proof_missing`, `conflict/identity_mismatch`, `busy` |

### 3.2 Needed: others

| From | Function |
| --- | --- |
| kernel | `grant_run_right` (volume, epoch and instance in one entry), locks, `can`, `may_go_down` |
| agent | `Disks::list, health, free, prepare(disk, proof)`; `open_stream(volume)` |
| backup | `newer_than(volume, moment)` → `CheckedBackup` or reason |
| security | `covers`, once-proof for disks, change of owner and early deletion |
| secrets | `Access` of a target |
| net | opening server → server for the stream |

`DeletePermit` is a proof type with private fields. It is built only from a redeemed once-proof, a ledger entry `close` with `delete` ([ledger.md](ledger.md) 4), or the allowlist conditions ([agent.md](agent.md) 4.1, row 8) of 4.4.

### 3.3 Needed: `TargetDriver`

| Function | Input → output | Errors |
| --- | --- | --- |
| `capability` | → put, get, list, delete, object lock, checksums, `max_parallel` | `unavailable` |
| `probe` | `from node` → reachable, writable, deletable; asked before each run and, when a target is saved, from every server that will use it; limit 20 s | `unavailable`, `rejected/credential`, `timeout` |
| `put`, `get`, `list`, `delete` | files by name; `put` never overwrites | `unavailable`, `timeout`, `rejected`, `unavailable/exhausted`, `denied` |
| `usage` | → used, free | `unsupported` |

Configurations of `rclone` are refused if they contain a type or key that runs a command or reads local files (`*_command`, `*_file`, `env_auth`, `local`, `alias`, `combine`, `union` over them).

### 3.4 Offered

| Function | Input → output | Errors |
| --- | --- | --- |
| `volume.create, grow, split, delete` | order steps → receipt | as 3.1 |
| `volume.precopy` | `volume, to` → copy with remaining difference | `unavailable`, `timeout` |
| `volume.take` | `volume, StopProof or NoHolder, Fence?, to` → compared copy, or the same volume if it stays | `conflict/stale_epoch`, `failed` |
| `volume.hold, release` | as 3.1 | as 3.1 |
| `volume.replicate` | `volume, deputy, every` → running copy | `unsupported`, `denied` |
| `way(volume, measured, free, caps)` | → `copy / clone / in_place` with stop time and space (4.1), pure | `unavailable/exhausted` |
| `target.check, discover` | → reachability per server; repositories and points found | as 3.3 |
| `may_go_down(target, duration)` | as in [kernel.md](kernel.md) 3.2; `no` names volumes and repositories whose only verified copy is there | – |

A target gives a finding when it is silent for a day or less than 10 % is free.
Events: `storage.disk.weakened`, `storage.pool.filling`, `storage.volume.found`, `storage.target.silent`.

## 4. Flows

| Operation | Repeat | Turning point | Way back |
| --- | --- | --- | --- |
| Create volume | `safe` | – | delete what this order created |
| Grow | `read_first` | the growth | none; shrinking is a move |
| Move volume | as [flow.md](flow.md) 4.1 | opening | old volume, untouched |
| Split mixed data into classes | `read_first` | switch to the new volumes | old volume for 14 days |
| Running copy | `safe` | – | drop copy |
| Prepare a disk | `never` | first write | none; once-proof with serial number |
| Delete volume | `safe` | deletion | none |
| Adopt a found volume | `read_first` | – | remove the mark |

### 4.1 Move

`precopy` repeats while the application runs, at most 5 times or until the rest fits into 30 s. After `StopProof` the rest is sent and **compared**: file list, sizes, and digests of everything changed since the last pass. Only then may the kernel grant the run right.
Attaching for writing with a higher epoch writes that epoch into the mark first. The old volume becomes `handed_over`.

**The 60-second rule** decides how old data stays untouched, for updates as well as for backups. The stop is estimated from the remainder of the last pass and the measured speed.

| Case | Way |
| --- | --- |
| Estimated stop at most 60 s, space available | `copy`, last pass while stopped |
| Longer, or no space for a copy | `clone` or `hold`, if this driver passed all abort cases of its suite on this system |
| Neither possible | `in_place` after a verified backup point; the preview names stop time and way back |

A snapshot that could not be released is a finding; no second one is made.

In a mixed fleet the file owner is rewritten when the target uses another runtime; holes in files stay holes.

Data travels from server to server over TLS, bound to order and digest. Classes `download` and `cache` move last and may be fetched again instead.

### 4.2 Epochs and who may write

| Case | Behaviour |
| --- | --- |
| Epoch lower than the mark or than the highest known to the agent | `conflict/stale_epoch`, no write access |
| Same epoch on the same server | attached again, for example after a restart |
| Cut off from the control plane | running applications go on; nothing is taken over |
| Two lines of data exist | both stay, the one without run right as `branch`; only a person chooses, nothing merges them. A branch is backed up as a source of its own and is never deleted by itself (4.4) |

### 4.3 Shared storage

A number does not stop an old server that can still reach the storage. For storage reached by several servers, `volume.take` therefore requires one of:

- `StopProof{powered_off}`, or
- any other `StopProof` **and** a `Fence` from the storage.

Without `fence` in the driver and without power control, the volume cannot move; the preview says so and names both remedies.

| Storage | Working data | Limits |
| --- | --- | --- |
| Local ZFS, LVM-thin, Btrfs | yes | – |
| Proxmox file storage | yes | every disk is created as `qcow2`; one `raw` disk makes snapshots impossible, later too |
| ext4, XFS | yes | no snapshot: copying needs the stop; quotas only where switched on |
| iSCSI or another block device | yes, one writer at a time | LVM-thin on it; move needs `Fence` |
| NFS 4.2, SMB 3.1.1 | files | only inside the encrypted network. Databases: below |
| Ceph of an existing Proxmox cluster | yes | used, never installed |
| `s3, webdav, sftp, rest, rclone` | no | repositories and files only |

**Databases on a network share** are refused by default. A person can accept it per volume: the preview warns that locks and confirmed writes may be lost when the line breaks, and that only a verified backup helps then. The choice stands in `accepted_risks`, stays visible, and is asked again for each new volume.

### 4.4 Delete

Without a person, a `keep` volume in state `replaced` is deleted only if all hold, and the agent checks each itself:

1. It was replaced at least 14 days ago. A shorter setting needs a once-proof at deletion.
2. A newer state of the same source is verified at another place: signed receipt of another server, or this agent's own read-back from a target. In a fleet with one place only: a verified point in a repository there, outside this volume.
3. The mark matches, no `Hold`, order or point check needs it, and it is no `branch`.

**A branch** holds what people wrote and no other copy has. It is deleted only with a once-proof or `close`, and a backup point **of this branch** verified at another place, or in a fleet with one place only, in a repository there; the other line does not count.

`download` and `cache` may go as soon as nobody uses them. Volumes of a removed application with "keep data" have a reminder, never an end. A volume found without an object is shown and stays.

### 4.5 Running copy and mirrors

Every 1 to 15 minutes, by snapshot and difference, **only to a deputy** of the server, as it is readable there. It shortens the loss after a failure. Running copies and mirrored disks never count as a backup. Synchronous replication is not offered.

### 4.6 Space

A pool shows used, promised and free. Above 80 % there is a finding, above 90 % no new snapshot and no trial. Writing steps check the space before the stop, not after it. Only unused images and caches are freed automatically.

### 4.7 Encryption of disks

LUKS2 below the pool, preselected on rented servers and offered at home. Unlocking: TPM, another server of another site, or the code.
The disk key is sealed to the paper code and lies on the unencrypted boot partition of the **same** disk and in the emergency package, so code and screen are enough after a firmware change. Before a firmware or kernel update the agent checks that unlocking will still work. Circles between unlocking servers are refused.
Existing disks are never re-partitioned. An empty disk is offered as ZFS, Btrfs or LVM-thin.

## 5. Invariants

| No. | Invariant |
| --- | --- |
| STO-1 | A volume is attached for writing on at most one server, and only with the highest epoch known there |
| STO-2 | No volume is taken, overwritten or deleted without `StopProof` or `NoHolder` |
| STO-3 | Shared storage additionally needs power proof or `Fence` |
| STO-4 | A missing mark never leads to creating, deleting or formatting |
| STO-5 (security) | A volume is given to another owner or package only with a once-proof |
| STO-6 (security) | No order shortens the 14 days or the second copy for `keep` data without a once-proof |
| STO-7 | A `copy` is never attached for writing and never offered as a backup |
| STO-8 | After an interrupted move the old data is byte for byte unchanged |
| STO-9 | A disk is written only after its serial number in the proof equals the one read |
| STO-10 (security) | Running copies exist only on the server itself and its deputies |
| STO-11 | Missing space is found before the application is stopped |
| STO-12 | `Unknown` health is never shown as good |
| STO-13 (security) | A `branch` is never deleted without a person's proof (once-proof or `close`) and a verified point of this same branch |
| STO-14 | A clean-up owed by an ended order removes nothing that another order created |

## 6. Patterns

P1, P2, P3, P5, P6 (`StopProof`, `Fence`, `DeletePermit`, `OwnedBy`), P8, P9, P11, P13, P16, P17.

## 7. Test cases

| Level | Cases |
| --- | --- |
| 1 | `take` without `StopProof` and `delete` without `DeletePermit` do not compile |
| 2 | random moves, returns and late servers keep STO-1, STO-4, STO-13; circles of unlocking servers |
| 3 | move, split and delete stopped at every step; mark written, binding not yet |
| 4 | marks of the previous version are read; unknown fields survive |
| 5 | one suite for ZFS, LVM-thin, Btrfs, `qcow2`, ext4, iSCSI; targets: silent, full, refuses deletion, wrong password, drops in the middle |
| 6 | two servers at one iSCSI device, one frozen and resumed after the move; two days of input in a branch survive the 14 days; server returns with an old clean-up while a new move to it runs |
| 7 | disk full during copy; sparse file of 100 GB; cloned disk with the same UUID |
| 8 | power cut during `take`; disk pulled; unlocking after a changed TPM measurement |
| 9 | "which disk do I pull?" answered on a phone; warning for a database on a share understood |
| 10 | forged control plane: foreign volume attached, other package under the same number, retention zero, disk without proof, itself as deputy, a branch declared as replaced: refused |
| 11 | 500 volumes, 200 GB on a 1 GB server |
| 13 | built-in errors: epoch compared with `>`, mark ignored, `Fence` not read back |

## 8. Phase

| Phase | Arrives |
| --- | --- |
| N1 | `Volume` on ext4 and one snapshot driver, marks, epoch, hold, delete rules; targets `disk` and one of `s3`, `sftp`, `rest` |
| N2 | move, running copy, `server` targets, deputies |
| N3 | all base systems, disks of guests, Proxmox storages, disk health |
| N4 | `nas`, `webdav`, `rclone`, `provider`, iSCSI with `Fence`, disk encryption |
| N5 | once-proofs enforced for disk, owner and early deletion |
| N6 | pages and map; file sharing per person |

## 9. Limits

- `Fence` at real storage boxes is (unproven); until the suite passes for a box, its volumes do not move by themselves.
- TPM unlocking protects a removed disk, not a stolen server.
- A database on a network share can be damaged by a broken line, also where a person accepted it.
- Until N5 the control plane's word counts where a once-proof is named; the page says so.
- Data written after the last running copy is lost when a server dies.
- Root on a server reads all volumes attached there.
