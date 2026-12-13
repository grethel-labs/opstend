# Recovery inventory

For every slot of a [system service](target-architecture.md), what durable state its
provider holds, how a consistent copy is taken, where it goes, what is made again, and who
owns backup and restore. The same text is served, with the newest facts of each step, at
`GET /api/disaster/inventory` (administrators). The source is
`src/opstend/disaster/inventory.py`; a test fails the build when a slot has no entry, and
when an adapter that fills a slot keeps state but marks no volume for backup. **A new
stateful provider needs its entry before it can be enabled.**

What the cluster reports per provider, each apart: the latest backup, the latest copy
outside the fleet, the latest verification of that copy, the latest restore test, and the
latest restore that started from a copy outside. Overdue and failed steps are listed as
problems. A restore test of a local backup is never shown as proof of recovery from
outside storage.

| Slot | Provider | State | Taken how and where | Made again | Owner |
| --- | --- | --- | --- | --- | --- |
| Remote access | built-in WireGuard | hub identity, peers and the keys OpsTend holds, routes, policy | OpsTend's state copy | keys held only by a peer | OpsTend |
| Remote access | your own VPN | yours | not taken | | you |
| Secrets | managed OpenBao | raft storage; AppRole, unseal keys (automatic mode) and TLS key sit in OpsTend's state copy | application backup, then outside storage | leases, tokens | OpsTend; the administrator for human unseal shares |
| Secrets | your own OpenBao or Vault | yours | not taken | | you |
| Users and sign-in | built-in | accounts, second factors, API token keys, revocations | state copy | sessions | OpsTend |
| Certificates | built-in authority | CA and signing key | state copy | node certificates | OpsTend |
| Directory | managed | database, keys, DNS zone | application backup | tickets | OpsTend ([Directory issue](https://github.com/grethel-labs/directory/issues/4)) |
| Time | each host | node configuration | state copy | the time itself | host operator |
| Notifications | built-in | routing, credential references, Web Push identity and subscriptions | state copy | transient messages | OpsTend |
| AI model | managed | settings and keys; model files download again | state copy, application backup | models | OpsTend |
| Backups | restic to S3 or SFTP | location, pins, passwords, keys (in the state copy); the repository | atomic restic snapshots | nothing | the administrator keeps password and recovery code |
| Vulnerability data | managed advisories | none kept; keys made by hand and the service's authority are lost with its volume | not backed up on purpose | the mirror | OpsTend |
| Public entry | managed Caddy | `/data` (ACME account, certificates, keys), `/config`; routes in the state copy | application backup, then outside storage; access logs not | image from its pinned digest | OpsTend; DNS and router cutover are yours |
| Credentials for AI, Shared storage | planned | needs an entry with its state and recovery policy before it is enabled | | | |

Not covered by OpsTend, by design: anything marked *not taken* above, and short-lived
credentials, which are issued again. Later revocations are carried by the state copy,
which is at most ten minutes behind a change; a revocation made in that window is lost if
the site is lost with it, and is made again by the administrator after the restore.

## Checking copies outside the fleet

A copy outside the fleet counts as recovery material only once it was read back. OpsTend
does that by itself after every new copy, again every seven days, and on demand
(**Settings → Off-site → Check now**, or `POST /api/offsite/verify`). The job
`workload.offsite_verify` asks the node that sent the copy to:

1. open the repository with the stored password and check its structure (restic `check`),
   and read back and hash a part of its data (10 % per run; **thorough** reads all of it);
2. name the copy exactly by the snapshot it recorded when it sent it, and refuse a copy
   that is of another application or backup than the record says;
3. restore the record that travels with the backup (or OpsTend's own copy of the state)
   with restic's `--verify`, compare its SHA-256 and size with what was recorded when it was
   sent, and check its format (a backup's record belongs to the backup; the state opens as a
   copy of OpsTend's state) and that a backup that held data still holds files.

A copy that passes gets the restic tag `opstend-verified`, and its record in the cluster
gets the time. Pruning keeps tagged snapshots (`--keep-tag`), so the **newest verified
copy of each application, and of OpsTend's state, stays however old it gets**, also when
every newer copy is damaged. The tag moves to the next copy that passes, so only one is
kept this way. restic gives a re-tagged snapshot a new name; the record is updated, and a
restore that still holds the old name finds its copy by the application and backup it was
made of. A copy that fails is recorded with the reason, shown under Off-site and in the
inventory as "the last check ... failed", and raised as an incident; the check is tried
again after six hours.

A restore (`Bring back`, `opstend recovery fetch`, the first screen) names the copy by its
**whole** snapshot name, never by a prefix. When the cluster knows the copy it also holds
it against what it recorded (application, backup, checksum of the record); on a fresh
machine, where nothing is recorded, it takes what the storage lists and checks format and
size as before. `opstend recovery fetch --list` marks the copies that were verified.

What is not checked: the copy is not restored into a running application (that is the
restore test, which works on the local backup). A repository that is damaged is not
repaired by OpsTend: restore from the protected verified copy, or run `restic repair`
yourself with the repository password.

## Recovery drills

A drill is recorded in **Settings → OpsTend backup → Recovery drills**, or with
`POST /api/disaster/drills`: what was recovered (the whole fleet, OpsTend's own state, or
one application), whether it came from the storage outside the fleet or a local copy,
whether the service worked again, and three moments: when the data was taken as lost, how
old the copy used was, and when the service worked again. OpsTend works out the two
figures a plan promises, as reached: the **recovery point** (how much was lost: loss minus
age of the copy) and the **recovery time** (how long it took). The newest drill shows in
the inventory, apart from restore tests of local backups; a drill from outside storage is
the only thing that sets "restored from a copy outside". The last 50 are kept in the
cluster's data (`disaster.drills`).

## Where each input is found when the whole fleet is offline

Everything OpsTend keeps about the storage (location, credentials, repository password)
is inside its state copy, and the state copy is what you cannot open without them. So
these inputs have to be on hand **outside** the fleet:

| Input | Where it normally is | Where you find it with every machine gone |
| --- | --- | --- |
| Where the copies are (S3 server, bucket, folder; or SFTP server, port, user, folder) | **Settings → Off-site** | Your own notes, kept with the recovery code. The bucket and its folder are also in your provider's console; the folder of an SFTP server is on that server. A copy of the page text is enough. |
| Trust pin: the SFTP server's host key | **Settings → Off-site**; `/etc/ssh/ssh_host_ed25519_key.pub` on the server | The same file on the server, read over a path you trust (console, or in person); an S3 server is trusted through its public certificate, nothing to keep. The restore connects only to a server with exactly that key. |
| Access to the storage (S3 access and secret key; or the SFTP private key) | Sealed in OpsTend's state | The provider's console (make a new key; **read and list is enough to restore**), or the key file you made for SFTP. |
| Repository password | Shown **once** when the repository was made; sealed in OpsTend's state | Your password manager. Without it nothing in the repository can be read, by OpsTend or restic. |
| Recovery code | Shown **once**; OpsTend never keeps it | Your password manager or paper, outside the fleet. Without it the state copy cannot be opened; the application backups do not need it. |
| Setup code of the fresh machine | Printed by the installer on that machine | The console of the fresh machine. |
| Which copy is the newest verified one, with its time and size | The record, in OpsTend's state | `opstend recovery fetch ... --list` shows every copy there, marks verified ones and lists the time and size. For backups: restic's `snapshots` with the repository password; the tag `opstend-verified` marks the protected copy. |
| What a service was: images, adapter and settings, compatible OpsTend version | The service's record in OpsTend's state, and `opstend-backup.json` inside every application copy | `opstend recovery show opstend-state-….opr` (cluster, OpsTend version, time and format, without the code); after the restore, the application record. The record of an application copy restores with `restic restore <snapshot> --include` of that file. |
| OpsTend itself | The package repository of your distribution | Install the same release or a newer one on the fresh machine, as usual. |

Write down once, in the same place as the recovery code: the storage's location and host
key, the repository password, and a read-and-list credential for the storage. With only
those five items, a machine with nothing else on it can bring everything back (see
[Disaster recovery](disaster-recovery.md)). Your own copy of this table, filled in, belongs
in the safe, not in the fleet.
