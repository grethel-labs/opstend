# Design: storage locations, and backups to several of them

This is a **design**, not a description of what runs. Part 1 is built; its status is in
the [roadmap](https://github.com/grethel-labs/opstend/blob/main/ROADMAP.md). The code
references were read on `main` before Part 1 was built.

Two parts. **Part 1** is specified here: one list of storage locations, backups that go
to several of them, and new kinds (WebDAV, rclone, Internxt, restic REST server). **Part 2**
(working storage: application data on a storage node, such as a small NAS) is only
sketched at the end and gets a design of its own.

## 1. Problem and goals

Today a copy outside the fleet goes to **one** place, S3 or SFTP, set under Settings →
"Storage outside". Where an application's data lives (always the local disk of its host)
and how often it is backed up (on the application's page) are set elsewhere. People with
a cloud drive that speaks neither S3 nor SFTP (WebDAV servers such as Nextcloud, cloud
drives reached through rclone such as Internxt, Google Drive or OneDrive), or with two
NAS systems at two places, cannot use them.

Goals:

1. **One place** for all storage: a list of storage locations, each tested when it is
   added, and rules that say what goes where. The same in the web app, the API (and with
   it MCP) and the recovery command.
2. **Several targets at once**, each with its own retention (the 3-2-1 rule: a copy in
   the fleet, one at another place, one in the cloud).
3. **More kinds:** WebDAV, any rclone remote, Internxt with its own simple form, and the
   restic REST server, including its append-only mode.
4. **Distributed copying, central settings.** The node that keeps a backup sends it to
   each target itself, as today. No service that all data flows through; recovery never
   needs a service that must itself be recovered.
5. Old fleets keep working: the existing S3/SFTP setting becomes the first storage
   location by itself, `/api/offsite` keeps answering.

Not goals: a storage engine of our own; moving application data off the local disk
(that is part 2); copying from one target to another (each copy is made from the fleet).

## 2. What exists today

| Fact | Where |
| --- | --- |
| Backups go every night (or per `BackupPolicy.every_hours`) to another host of the fleet, one restic repository per application there; restore tests in a sandbox | `workloads/backups.py`, `workloads/backup_store.py`, `selfmanage/backups.py` |
| One target outside: `{"target", "secrets", "keep", "set_at"}` in meta `offsite`; secrets sealed as `offsite:<name>` | `workloads/outside.py` |
| The keeping node runs `opstend offsite` as root through the agent; JSON on stdin; strict patterns for every value; S3 or SFTP (pinned host key, login key only in an ssh-agent) | `workloads/offsite.py` |
| A backup's copy state is one dict `Backup.outside` with `to` = `describe(target)`; a different target means "not copied" | `outside.copy_of`, `selfmanage/backups._outside` |
| The reconciler proposes `workload.offsite_push` for the newest backup once per target; OpsTend's own state copy goes along (`state_outside`, meta `copies.OUTSIDE`) | `selfmanage/backups.py`, `workloads/backup_ops.py` |
| The node that keeps a backup is chosen preferring nodes that may copy outside | `backup_ops` placement (`copying and not outside.may_copy(n)`) |
| Restore on a fresh machine: `opstend recovery fetch --s3/--sftp`, and the setup-restore page | `disaster/cli.py`, `api/setup_restore.py` |
| Web: tab "Storage outside" with S3/SFTP buttons | `web/src/pages/Offsite.tsx` |
| The storage slot on the system services page: "cannot provide" | `system_services.py` |

restic has no WebDAV backend of its own; it reaches WebDAV, Internxt and every other
rclone backend through `rclone serve restic --stdio` (`rclone:` repositories). The rclone
Internxt backend exists since rclone 1.73; distributions ship older rclone versions.

## 3. Approaches

- **A. Central settings, distributed copying (chosen by the owner).** Storage locations
  and rules live in the replicated store; the keeping node runs restic (with rclone where
  needed) to each target. No new service; works on every Linux node that may copy.
- **B. A central distributor service.** All backups go to one service, which spreads
  them. Rejected: a bottleneck, data crosses the network twice (also between places), a
  single point of failure, and recovery would need the service.
- **C. Everything inside the storage service (`grethel-labs/storage`).** Rejected for
  now: that service is design only, and recovery must not depend on it. The working
  storage of part 2 uses the same list of storage locations, so nothing is kept twice.

## 4. Design (part 1)

### 4.1 Storage locations

A record of kind `storage_location` in the replicated store:

| Field | Meaning |
| --- | --- |
| `id` | short random id |
| `name` | given by a person ("NAS at place A") |
| `kind` | `s3`, `sftp`, `webdav`, `rclone`, `internxt`, `rest` |
| `target` | the kind's settings without secrets (table below) |
| `secrets` | name → sealed secret id (`storage:<id>:<name>`); `password` is always the restic repository password (4.1.1), a server's own login password is `login` |
| `use` | `backup` now; `data` is reserved for part 2 |
| `append_only` | the location refuses deleting; OpsTend never thins it out (see 4.4) |
| `exclusive` | one operation at a time across the fleet (set by the kind, see Internxt) |
| `checked` | last test: `{ok, at, free_bytes?, total_bytes?, error?}` |

Kinds and their settings (secrets in *italics*):

| Kind | Settings | Reached as |
| --- | --- | --- |
| `s3` | endpoint, bucket, prefix, region; *access_key, secret_key* | as today |
| `sftp` | host, port, user, path, host_key; *ssh_key* | as today |
| `webdav` | url (`https://…`, `http://` with a warning), user, vendor (`nextcloud`, `owncloud`, `infinitescale`, `sharepoint-ntlm`, `rclone`, `other`), path; *login* | rclone type `webdav` |
| `rclone` | path; *remote* (a remote section as `rclone config show` prints it) | rclone, the given type |
| `internxt` | email, path; *login*; a one-time 2FA code at sign-in | rclone type `internxt`; see 4.3 |
| `rest` | url (`https://…`), path, optional pinned CA certificate; user; *login* | restic `rest:` |

Every value that reaches restic or rclone is checked against a strict pattern first, as
today. For `rclone`, the pasted section is parsed into key/value pairs:

- keys `[a-z0-9_]{1,64}`, values one line, at most 8 KB in all;
- **refused types**: those that reach the local disk or other remotes (`local`, `alias`,
  `union`, `combine`, `chunker`, `crypt`, `compress`, `hasher`, `cache`, `memory`) and
  any type rclone does not know;
- **refused keys**:
  - keys ending in `_command`, and `ssh`, `program` (they start programs as root);
  - keys ending in `_file` or `_path` (they make root read or write a file of the node; a
    person has no way to put files there through OpsTend, and each `_file` key has an
    inline twin such as `key_pem` or `service_account_credentials`, which the error names);
  - `use_az`, `use_msi`, `msi_client_id`, `msi_object_id`, `msi_mi_res_id`,
    `kerberos_ccache`, `service_principal_name`, `profile`, `config_profile` (they use
    the machine's own identity);
  - `env_auth`, `key_use_agent` and `use_kerberos` unless `false`, and for
    `oracleobjectstorage` a `provider` other than `no_auth` (they use the machine's own
    credentials);
  - values starting with a quote or backtick (rclone's reader would unquote them over
    several lines). *Builder's call, confirmed in the design.*

The error names the refused key or type and says why.

### 4.1.1 The repository password

**One repository password for all locations** (*my call*: a person keeps one password
next to the recovery code, not one per location; every location holds the same data, so
separate passwords would not protect anything more). The existing `offsite:password`
becomes it on migration; a fleet without one gets one made when the first location is
added, shown once, as today. A location that already holds a restic repository with a
different password may keep its own (`password` in its secrets overrides the shared one);
the add form asks for it only when the test finds such a repository ("There is a
repository already. Enter its password to use it.", as today).

### 4.1.2 Which nodes reach a location

The test on saving runs **from every node that may copy** and records `reachable_from`
(node ids) with the result; it is refreshed when a node joins and once a day. Only the
first node that reaches the storage may create the repository; the others are tested
after it, side by side, and only open it. Two nodes that create a repository in the same
place at once leave keys of two master keys behind, and restic cannot open it anywhere
afterwards (seen in the lab). Copies only open a repository, too. A location is saved
when at least one node reaches it; the page lists the nodes that cannot. A new location
joins the rules before its test but receives no copies until that test has passed. Choosing the node that keeps a backup prefers nodes that reach **all** of the
application's targets, then as today. The copy is always sent from the keeping node (goal
4); a target that node cannot reach is shown as "not reachable from <node>" with a
warning instead of being skipped silently. rclone is pinned for amd64 and arm64; a node of
another architecture counts as not reaching rclone-based kinds. *My call.*

### 4.2 How rclone runs

- rclone is installed by OpsTend itself in a **pinned version with pinned SHA-256 per
  architecture** (amd64, arm64) from `downloads.rclone.org`, into
  `/usr/local/lib/opstend/rclone/<version>/rclone`; fail closed on a mismatch. Not the
  distribution's package (too old for Internxt). The pin moves with OpsTend releases.
- For each operation the remote is written as a config file into the private temporary
  folder of that operation (mode 0600, removed afterwards; the same folder that holds
  the SFTP known_hosts today), and passed with `RCLONE_CONFIG`. restic gets
  `-o rclone.program=<pinned rclone>` and the fixed `rclone.args`; neither comes from a
  person.
- Passwords that rclone wants obscured are obscured with `rclone obscure -` on stdin,
  never on a command line.
- **Write back:** after the operation the agent compares the config file with what it
  was given. If rclone changed it (a refreshed OAuth token, Internxt's rotated token),
  the new section goes back in the answer under `remote`; the controller seals it again
  over the old secret. It never enters a job, a log or a record.
- restic pack size per kind: 64 MiB for `internxt` and `rclone` (fewer, larger files;
  cloud drives are slow with many small ones); restic's default otherwise.

### 4.3 Internxt

The form asks for email, password and folder. Signing in runs rclone's own login on a
node that may copy (`rclone config create … internxt … --non-interactive`, and with 2FA
`--continue --state 2fa --result <code>`): the person is asked for the code only when
Internxt wants one. The result (obscured password, mnemonic, token) is sealed as the
location's `remote`. The account needs a plan that allows rclone (Internxt: Ultimate).

Internxt **rotates the token on every call** (rclone's source: "The refresh endpoint
rotates the token on every successful call. Persist the rotated token"). Whether the old
token stays valid is not documented. Therefore the kind is `exclusive`: the
controller starts at most one operation per Internxt location at a time, fleet-wide, and
each one starts from the newest sealed `remote` and writes it back (4.2). The lock is a
lease per location in the replicated store (`storage_lane`), taken by compare-and-set:
jobs on the leader and requests of the web app on any controller (test, sign-in, saving,
the list of copies) take it alike, and the leader starts no job on a location whose lease
someone else holds. A request waits half a minute for it, then answers 409. A rotated
remote goes back only over the version it was read at, so a newer sign-in always wins;
the sign-in writes only the secrets it owns. A test ends on the node after 100 seconds,
before the controller stops waiting (120), so its rotated token is not lost. If the token
is lost or cannot be refreshed (an interrupted operation, a restored state copy with an
old token, an expired token), OpsTend **signs in again by itself** with the sealed email
and password when the account has no 2FA (*my call*, convenient and safe: no new secret
is involved). Only when Internxt asks for a 2FA code, or the password was changed, OpsTend
raises a **decision** "Sign in to Internxt again" with the form (password, 2FA code); until
then the other targets go on.

The second way the owner asked to keep selectable: **WebDAV through the Internxt CLI**.
The CLI runs as an application from the catalog (`internxt-webdav`), placed on one node
and reachable only inside the fleet; a `webdav` location points at it. The data of every
copy then passes that node: the form says so. The CLI serves beyond localhost
(`webdav-config --host`); the direct way stays the recommended one.

### 4.4 Backup rules

Meta `storage_rules`:

```json
{"backup": {"targets": [{"location": "<id>", "keep": {"daily": 7, "weekly": 4, "monthly": 6}}]}}
```

- Every complete backup of an application with data goes to **each** target in the list
  (after the copy in the fleet, as today). One proposal `workload.offsite_push` per
  (application, location), with the location as a parameter. A failed target is retried
  after `RETRY` and does not hold up the others.
- Per application, `BackupPolicy.outside`: `"all"` (default), `"none"`, or a list of
  location ids. Shown on the application's page.
- `append_only` locations are never thinned out by OpsTend (`forget` is skipped); the
  page says that retention is up to the server. Recommended for the NAS systems with
  the REST server.
- OpsTend's own state goes to each target too (`state_outside` per location; meta
  `copies.OUTSIDE` becomes `{location id: result}`).
- The node that keeps a backup is still chosen preferring nodes that may copy outside.

`Backup.outside` becomes `{location id: {state, at, snapshot, added_bytes?, error?}}`.
A record with the old shape (`{"to": …}`) is read as belonging to the location whose
`describe()` matches it.

### 4.5 Migration

On the first leader start of the new version: meta `offsite` → one location named after
its server (`kind`, `target`, existing secret ids kept, `use: backup`) and rules with that
one target and its `keep`. Meta `offsite` stays as it is (an older node during a rolling
update still reads it); this release does not remove it. Old
`Backup.outside` dicts are read as in 4.4.

### 4.6 Web app

Settings tab "Storage" (the old link `?tab=offsite` opens it):

1. **Storage locations:** a list (name, kind, where, last test, free space if known).
   "Add" opens a form with the kinds as buttons (S3 · SFTP · WebDAV · Internxt ·
   rclone · REST server); each form says in one line what it needs. Saving tests the
   location from a node that may copy and refuses to save a location that fails.
2. **Backups:** the targets in order, each with its retention; per application the
   newest copy on each target ("NAS A ✓ · Internxt ✓ yesterday"). The existing actions
   (copy now, bring back) ask which location.
3. Warnings: a target that failed for a day, or that has less than 10 % free.

Works at 390 px; every text in all five languages.

### 4.7 API, MCP, recovery

- `GET/POST /api/storage/locations`, `PUT/DELETE /api/storage/locations/{id}`,
  `POST /api/storage/locations/{id}/check`, `POST /api/storage/locations/{id}/sign-in`
  (Internxt), `GET/PUT /api/storage/rules`. Changes need the admin role and a confirmed
  identity, as `PUT /api/offsite` does today; a change of the rules prepared without it asks
  the approver for the password. Secrets never come back.
- `GET /api/offsite` keeps its shape (first backup target); `PUT /api/offsite` keeps
  working on that location.
- `opstend recovery fetch` gains `--webdav URL --user U`, `--rclone-config FILE
  [--rclone-remote NAME]`, `--internxt EMAIL`, `--rest URL --user U` (passwords asked or
  from the environment as today). The setup-restore page gets the same kinds.
- The system services page lists every backup target in one sentence each.

### 4.8 Security

- Credentials sealed like every secret; only member nodes get them (`may_copy`).
- No value from a person reaches a command line or a config key unchecked; rclone's
  program and arguments are fixed by OpsTend; option keys that start programs are refused.
- restic encrypts before anything leaves the node, for every kind.
- Append-only REST servers mean a node that is taken over cannot delete older copies:
  the form recommends it.

### 4.9 Testing

Unit tests for every pattern, refused keys/types, migration, rules, proposals per
location, write-back of a changed remote, the exclusive lock. Live in the lab: a WebDAV
server (`rclone serve webdav`), an rclone remote section, a REST server in append-only
mode; a backup goes to all three, the state copy goes along, a copy is brought back and
restored, and `opstend recovery fetch` restores on a fresh VM from each kind. Internxt
needs a real account: it is verified with the owner's account, and stays marked as not
verified live until then.

## 5. Part 2, sketched: working storage

A storage node (for example a small NAS with mirrored SSDs that runs a normal Linux) joins
as an OpsTend node with the role *storage*. It offers folders over NFS, only through the
fleet's encrypted network; a location with `use: data` describes it. Per application
volume a person chooses "local" or that location; databases stay local. OpsTend watches
the disks and the mirror, and backs those volumes up **on the storage node itself** to the
backup targets, so terabytes do not cross the network first. Own design before building.

## 6. Left to the builder

File layout inside `workloads/`, the exact pin update process for rclone, and the
wording of texts within the UX rules. The exclusive lock is built as described in 4.3: a
job lane in `Runtime.dispatch()` and the lease beside it.
