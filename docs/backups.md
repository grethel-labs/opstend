# Backups of applications

**English** · [Deutsch](de/backups.md) · [Français](fr/sauvegardes.md) · [Italiano](it/backup.md) · [Español](es/copias-de-seguridad.md)

OpsTend backs up the data of every installed application whose adapter marks data to
keep, proves that the backups restore, and can put an application back to any of them.

## What happens, and when

| | Default |
| --- | --- |
| How often | every night (between 01:00 and 05:00 in the time zone of the maintenance window) |
| Where | on another healthy host: the one that already keeps earlier backups, else one at the same site |
| How long | the newest 3 scheduled backups; 1 from before a restore; manual ones until you delete them. The newest backup that passed a restore test always stays |
| Restore test | the newest backup once a week |

Change this per application under **Backups** on its page. A backup that is more than
one interval overdue, for example because the machines were off at night, runs right
away. Scheduled backups and tests follow the automation policy (category *backup*,
automatic by default); the kill switch stops them.

## How a backup is made

1. What changed since the previous backup is copied while the application runs.
2. The application stops, only what changed since step 1 is copied, and it starts again.
3. The host that keeps the backups stores them with [restic](https://restic.net), in a
   repository of the application's own. The application already runs again meanwhile.

So the copy is consistent, also for databases, and the stop is short: 0.8 seconds for a
Postgres database of 67 MB in the lab. The time grows with how much changes during the
first copy and with the number of files.

**Then OpsTend looks whether the application came up again**, for up to 30 seconds: every
container has to be seen running three times in a row without having started again in
between. If it did not, the backup is kept all the same, complete and restorable, and the
job fails and says that the application is down. The application's health shows it at once,
and it is not backed up again for that. The copy outside follows as usual.

**When the other host is away for a moment**, for example because OpsTend restarts there
for its own update, the same copy is made again from the start. While the application
runs, OpsTend keeps trying for 10 minutes. While it is stopped for the last copy, there is
one limit for the whole stop and all its volumes: once a try fails, OpsTend starts new tries
for 2 minutes and no longer, and a try already under way is not cut off. So the stop can
last those 2 minutes plus the copying itself. Then the application starts again as it was,
and the job says that the copy did not take place. The same holds for moving an application
to another host.

When no other host can keep a backup, it stays on the application's own host. The job that
made it says so in its result, and whether the second host is only away or there is none. The
application's **Backups** section says the same. Such a backup does not survive the loss of
that machine.

When a storage location outside takes the copy by itself, the job says that the copy follows instead.

While OpsTend stops its own OpenBao for a backup or an update, jobs that need a secret wait with their start, and that job waits for those already running (at most 2 hours).

**Each backup adds only what changed.** Only what changed crosses the network, and restic
stores data that is already in the repository once. Seven nightly backups of a volume of
1.3 GB in which little changes need about 1.3 GB in the repository (less, as restic
compresses) and 1.3 GB for the newest backup as plain files (see below), plus what
changed - not seven times 1.3 GB. Next to every backup the application shows the size of
its data and how much of it was stored for the first time. The first backup of an
application on a host sends and stores everything; so does the first one after the
application moved to another host.

restic is installed from the host's packages when it is missing. A keeping host where it
cannot be had, or one that runs an older OpsTend, keeps full copies as plain files as
before.

**Encrypted.** The repository is encrypted with a password that OpsTend makes with the
application's first backup and keeps sealed like every secret, in its own store also when
[OpenBao](secrets.md) keeps the application's secrets. The keeping host gets it for one
operation at a time and never stores it, so a backup that is not the newest cannot be
read from that host's disk alone.

**Kept sound.** After every backup restic checks the repository on the keeping host: its
structure and that the data is there, without reading the data back. A damaged repository
takes a new backup without complaint and leaves out what it believes to hold already, so
without the check that backup would look saved and miss data. Deleting a backup, by hand or
because it is older than what is kept, removes its snapshot and the data no other backup
uses. The restore test reads the backup's data itself.

**A damaged repository is set aside.** If the check after a backup finds the repository on
the keeping host damaged, OpsTend renames it as it is (`.repository-damaged-<time>`), starts
a fresh one and writes the newest backup into it whole, from `.current/`: the application is
not stopped again. The application's page and a notification name the machine and the room
the old one takes, and the audit log records it. Older backups are still read from it. No
rule removes anything of them; you can delete them one by one, or all of it at once with
**Delete the damaged backups**, which says which backups exist only there.

The backup fails instead, and nothing is moved, when there is not enough room for a whole
backup beside the old repository, or when the repository is damaged again within 30 days (also after you
deleted the old one):
then the disk of that machine is probably failing. Check it, or keep the backups on another
machine or in a storage location. A keeping host that still runs an older version of OpsTend
checks nothing this way; until it is updated, OpsTend removes nothing old there by itself
and says so.

If you checked or repaired the disk, its cable or its memory, press **I checked the disk:
start a new repository** on the application's page and approve the job: a fresh repository
is started, the damaged one is kept and the application is backed up at once.

**Nothing old goes while a repository does not pass the check.** Before OpsTend removes
old backups by itself, on the keeping host or in a storage location, restic checks the
repository: its structure and that the data is there, without reading the data back. In a
damaged repository restic would remove older backups, perhaps the last whole ones, and
newer ones may miss data although they were reported as saved. So nothing is removed, and
OpsTend says so until a check passes: on the application's page (keeping host), under
**Settings → Storage** (storage locations) and as a notification, again each week. The
repository takes more room in the meantime. A repository that is only in use or out of
reach is not called damaged; nothing is removed until it could be checked. You can still
delete a backup yourself. The check costs time where the storage is far away: over SFTP
with 100 ms round trip it took about 110 seconds, whatever the size, about as long as the
clearing itself.

**Nothing is left unseen.** With every backup the keeping host says which backups of the
application it holds that no record there names. Every machine is also asked once a day,
and right after OpsTend starts: also one that keeps no new backups any more, for example
after the application moved. One whose record lives on another machine is a leftover and
is removed. Anything else - for example after OpsTend's own state was restored from an
older copy - is listed as *Found without a record* and kept until you delete it; it cannot
be restored, as its version is not known. Once a machine holds nothing of the application
any more, the newest backup it kept as plain files (`.current/`) is removed too.

**Removing an application.** When you keep its data, its backups, its secrets and its
record stay too, so that it can be brought back. When you remove it with its data, its
backups on your machines go as well: on every machine that holds one, also where the
application only ran, together with their records and their password. Shortly after, its
own secrets go too, wherever they are kept (also in OpenBao), and OpsTend forgets the
application. A machine that is away at the time is emptied when it is back, and until then
no new backup of an application of the same name is kept there. Copies outside the fleet
stay; delete them there if you no longer need them. Applications removed with their data
by an earlier version are treated the same once after the update.

## The restore test

A backup only counts once it has been restored. The test starts the application from
the backup in a **sealed sandbox**: no open port, no device, no local network, nothing of
the host or other applications. It reaches what the application reaches in operation
and nothing more, like the copy an [update](app-updates.md#what-the-copy-may-reach) is
tried on: an application without internet has none in the test, one with an allowlist
gets the same allowlist through an outbound proxy of its own. So the test of an
application that may send mail through an allowed host could send mail too. It gets a
copy of the application's downloads (volumes with `backup: false`) and waits for a first
start that takes long. The application's checks must pass and its containers must stay
up. A failed test shows what the application's log said
and stays under **Operations → needs you** until a newer test passes or you delete that
backup.

The downloads are measured before they are copied. When a copy would leave the host less
free space than it keeps for its applications (2 GB, or a tenth of the file system if
that is more), or when the copy breaks off, the downloads are **not staged**: the test
restores the backup's data and checks that it came back complete, but does not start the
application, which would only download everything again onto the same host. The backup
then shows **Data restored, not started**, and the job says which volumes came back, how
large they are, which downloads were left out and why (for example *A copy needs 36.0 GB;
the host has 20.0 GB free and keeps 2.0 GB of that for its applications.*). That is no
failure: nothing is wrong with the backup, but its application was not tried. The sandbox
never gets the application's own volume, not even to read: the application in operation
keeps serving and nothing of it is changed. To have the whole test again, give the host
room for a second copy of the downloads. Until a later test starts the application again,
it is also listed under **Operations → Insights**: not an incident, nothing to do right
away. An [update](app-updates.md#how-an-update-runs) cannot be tried without its
downloads either; a person may approve it without the trial.

The scheduled test takes the newest backup of the application as it runs now, never one
an update made for itself. It never runs at the same time as another job on the same
application: a test that falls into an update or a move waits for it, and an update or a
move waits for a test that runs. When the waiting test finds its backup removed, or the
application on other images than the backup, it is **skipped** and the job says why
(*Skipped: the application was updated after this backup was made; its next backup is
tested.*). A skipped test is no failure; the next backup is tested.

## Restoring

**Restore** first backs up today's data, then puts back the data *and the version* of
the application as they were in the backup. If that fails, OpsTend returns to today's
data and version. The place (host, address, network rules, devices) stays as it is now.

This also works for an application that crashes on the data it has: today's data is copied
with the application stopped, it is not started again before the backup is put back, and
where the restore is taken back, an application that did not come up before is not asked
to. If today's data cannot be saved at all, nothing changes. The page then offers
**Restore without saving first**, a job only a person can approve: what is there now is
lost.

If the backup is gone from the machine that kept it - a replaced disk, a rebuilt host -
**Restore** brings the copy back from a storage location and restores it, as one job. The
preview names the place: the copy that passed a check last, else the newest, of those that
can be reached. With several, the page lets you choose. Where a storage is damaged
(see *A damaged copy* below), a copy the damage does not touch comes first; one of
unknown extent is taken only if there is no better one, and the preview says so; one that
lacks data is never taken.

A restore brings back data and software, never more access than today: who may reach the
application (its ports, host names, network rules and what was closed off), what was let
through the firewall and the keys of the services it uses are those of today. A port that
only the older version has gets at most what a new installation would give it. An
application you stopped runs only to be checked and is stopped again.

If all of an application's data is gone from its host (a replaced disk, a rebuilt
machine), there is nothing left to save first, and the restore goes ahead without it.
OpsTend never creates missing data volumes anew: a repair or redeploy stops and asks you
to restore, because an application with empty data would look healthy and would be
backed up over the good backups.

**Restoring OpsTend's own OpenBao.** Access data stored after the backup would be lost
while OpsTend keeps pointing at it. Next to the backup list you choose what becomes of it,
and the question you approve names the entries:

- **write back new and changed entries** (preset): they stay as they are now.
- **write back new entries only**: what the backup has gets the value of the backup. Choose
  this when a value was overwritten by mistake.
- **as they were at the backup**: nothing is written back.

OpsTend reads these entries before the restore, keeps them only in memory, and writes what
differs once OpenBao is open again; until then no secret is taken from it. Entries deleted
since the backup come back. Only the entries OpsTend manages are compared. Programs
outside OpsTend whose access was made or renewed since the backup cannot sign in any more
- the question names them; give them a new one. If OpenBao is unsealed by hand, somebody
has to do that within 30 minutes. If nothing could be written back, the application's page
names the entries: restore the backup taken before this restore to get them. While this
runs, OpsTend stores nothing in OpenBao and says so to whoever tries; what another program
stores there then may be lost.

These are backups of your applications. OpsTend's own state has [its own
copies](disaster-recovery.md); with storage outside the fleet set up, its newest copy -
encrypted for the recovery code - goes there too, tagged `opstend-state`.

## Outside the fleet

The Directory OpsTend runs in its own VM goes to the storage locations too, both its
nightly data backup and the weekly copy of its whole state
([The Directory in its own VM](managed-directory.md#the-whole-state)).

Backups on your own machines do not help when all of them are lost, burn or are stolen.
Under **Settings → Storage** you keep one list of **storage locations**, and every
application's newest backup is copied to each of the locations you choose as **backup
targets**, with [restic](https://restic.net):

- **Encrypted before it leaves.** The first location gets a repository password made by
  OpsTend and shown once; keep it with your [recovery code](disaster-recovery.md). All
  locations share this password, so one password next to the recovery code is enough.
  With it, restic reads the copies even without OpsTend. OpsTend keeps it with its own
  access data, so it can restore OpenBao from there too. A location that holds a
  repository already asks for that repository's password instead.
- **Only what is new is sent**, and identical data is stored once.
- **Six kinds of location:**
  - **S3**: AWS and compatible services such as Garage; give a region only if your
    provider asks for one.
  - **SFTP**: you enter the server's host key (`/etc/ssh/ssh_host_ed25519_key.pub` on the
    server); OpsTend connects only to a server with exactly that key.
  - **WebDAV**: a server such as Nextcloud or ownCloud; use an app password where the
    server offers one. Without https the form warns that the password travels readable.
  - **rclone**: paste one remote as `rclone config show` prints it, for any cloud drive
    rclone reaches. Options that start programs or read files of the machine, and types
    that reach the machine's own disk (`local`, `alias`, `union` and the like), are
    refused, and the message names the key or type.
  - **Internxt**: the account's e-mail address, its password and a folder. If the account
    uses two-factor sign-in, OpsTend asks for a code once. It needs an Internxt plan that
    allows rclone. **Internxt is built and unit-tested, but it has not been checked with
    a real account yet.** Internxt hands out a new token on every call, so OpsTend runs
    one operation at a time on such a location and keeps the newest token; if the token
    is lost, it signs in again by itself, or asks for the two-factor code under **Sign in
    again** while the other targets carry on.
    Another way is Internxt's own WebDAV server, an application in the catalog ("Internxt
    WebDAV"): add it, then enter it as a **WebDAV** location with the port and address its
    action "Show the connection data" names, and the user name and password from its page
    under "Generated secrets" (button "Show"; showing one is recorded in the audit log).
    All copies then pass the machine that runs it, and the image puts the Internxt
    password on a command line inside its own container. The direct way above stays the
    recommended one.
  - **REST server**: a restic REST server (`rest-server`) reached over https, with a user
    and password, and the server's certificate if it is not from a known authority.
    Safest with `--append-only` on the server: then nobody who takes over a machine can
    delete older copies.
- **Tested before it is kept.** Adding or changing a location tests it from every one of
  your machines that may copy, and keeps it if at least one reaches it. The list shows
  per location whether it was reached, how many machines reach it, when it was last
  tried, and the free room where the storage can tell. **Test now** repeats the test;
  every location is also tested once a day. A backup is kept on a machine that reaches
  all of the application's targets, where there is one.
- **Backup targets, each with its own retention.** The backup targets are an ordered
  list; each keeps its own number of daily, weekly and monthly copies (7, 4, 6 by
  default), independent of what stays on your machines; the two newest always stay. A
  target that is down does not hold up the others. A location that refuses deleting (**This storage refuses deleting**, set for an
  append-only server or a key that may not delete) is never thinned out by OpsTend; the
  server decides how long copies stay. A location that is a backup target cannot be
  removed until you take it out of the rules.
- **Per application:** on the application's page, under **Backups**, **Copies outside the
  fleet** is *to all backup targets*, *none*, or *to chosen storage only*.
- **Which machines:** only your own copy backups out. A [managed
  machine](security.md#what-a-managed-machine-holds) never gets the storage's
  credentials, so backups are kept on your own machines while storage outside is set up.
- **A storage that does not answer:** before anything is sent or read, the machine asks
  the server at its address a few times within a minute; if nothing answers, the job fails
  and says so, and the copy is tried again soon. This cannot be asked for remotes through
  rclone or behind a web proxy. Copies that wait for a storage outside never take all
  places: a backup on your own machines can always start beside them, and the copy of
  OpsTend's own state holds up nothing of any application.
- **Warnings:** the page says when copies to a target have not worked for a day, and when
  less than a tenth of a location is free.
- **Before this page existed:** a fleet that had one S3 or SFTP target keeps it as the
  first location and first backup target by itself; nothing is copied again.
  `/api/offsite` answers as before for that target.

Each copy is a job like any other, runs by itself under the *backup* rule, and a failed
one is shown under **Operations**. OpsTend's own state goes to every backup target too.

**Bring data back:** **Settings → Storage → What is there**: choose the location, then
**Look** lists every copy, also those OpsTend no longer lists. **Bring back** puts one on
one of your machines; then **Restore** it on the application's page. If an application
is gone, install it again first. A copy brought back is a backup of its own (*Brought
back from outside*), beside the backup it was made of if that is still kept, which stays
as it is. On a fresh machine without OpsTend, [recovery](disaster-recovery.md) reads
every kind of location.

**Safest setup:** give OpsTend a key that may write but not delete, and turn on object
lock for the bucket (or run the REST server append-only). Then even somebody who takes
over one of your machines cannot destroy older copies. Thinning out then fails (and says
so in the log) unless you mark the location as refusing deletion; let the storage expire
old objects instead.

### A damaged copy

OpsTend checks the repository in a storage location after every copy it sends there, also
one it may not delete from: its structure and that the data is there, without reading the
data back. When that check, or reading a copy back, finds damage, every copy there says
what that means for it, on the application's page and under **Settings → Storage**:

- *Affected by the damage there*: it holds data that is lost or wrong. A backup that is
  affected as soon as it is sent is reported as failed.
- *Not touched by the damage found (not read back)*: none of the damage found is part of
  it. Whether all its data reads back is only known once it is checked.
- *Read back and whole, although the storage there is damaged*: every file of it was
  restored and checked. Reading a copy back in a damaged repository reads all of that copy,
  which takes its size in free room on the machine meanwhile.
- *Extent of the damage unknown*: the damage does not let restic tell which copies it
  touches.

A notification names the applications, and the recovery pages do not count an affected
copy or one of unknown extent. Other storage locations are not affected.

1. **The simple way:** press **Start a new folder** on that location under **Settings →
   Storage** and approve the job. OpsTend makes a folder named after the day inside the
   damaged one, puts it in that one's place in the backup targets, copies its own state
   there at once and sends the newest backup of each application again. The job says
   about how much that is; until you remove the old location, both take room at the
   provider. The old location gets no new copy and no more reminders; what is there can
   still be brought back. Removing it says which copies exist only there. The new folder lies
   inside the old one: never delete the whole old folder at the provider, or the new copies
   are gone too. The job and the removal name the new folder.
   For Internxt, or where the provider allows no further folder, add a new storage location
   yourself and make it the backup target.
2. **Only if you need an older copy that exists nowhere else,** repair the damaged
   repository with restic and the repository password. The first command names the damaged
   files (use the full ID it prints):

   ```sh
   restic -r <repository> check --read-data
   restic -r <repository> repair packs <pack-id>
   restic -r <repository> repair snapshots --forget
   ```

   A repaired copy **lacks** what was damaged. For copies sent by this version of OpsTend,
   reading one back notices that and says so; for older copies it cannot, so check after
   restoring that the application has all its data. Once the
   repository passes the check again, old copies are cleared away again as usual, also
   older ones that are still whole. Copy those elsewhere first if you need them.

## Where the files are

On the host that keeps them, under `/var/lib/opstend-backups/<application>/`, readable
by root only:

- `.repository/` - the restic repository with every backup of the application.
- `.current/` - the newest backup as plain files, one folder per data volume. The next
  backup sends only what changed since, and the newest backup is restored and tested from
  here without unpacking it.
- `<backup>/` - an older backup, unpacked from the repository while it is restored, tested
  or copied outside the fleet, and removed afterwards. Backups made by OpsTend 1.0, and
  copies brought back from outside, are such folders too, one full copy each; they are
  restored as they are, and go when they are deleted or older than what is kept.

Files carry the user IDs from inside the container, so a backup can be restored on any
host. The application's host keeps, under `.sent/`, the list of files (names, sizes,
times; no content) it last sent, to know what changed for the next backup.

## Applications in Proxmox containers

The data of a Proxmox container can be read only while the container is stopped. Such an
application therefore **stands for the whole copy** of a backup or of a change of runtime;
the preview says for about how long. Its first automatic backup waits for the night. If the
copy breaks off, the application is started again.

An update is tried on a copy first, and the restore test works, in a **sealed sandbox**:
the trial containers have no network card. LXC gives each an empty network of its own and
one cable into a network namespace made for that trial, which holds a bridge and nothing
else: no interface of the server, no route, no forwarding. So they reach each other and
nothing else, also where the Proxmox firewall is off. This is checked before and after each
start; where it cannot be shown, nothing starts. A trial container gets an ID range, a
number and an address of its own, the memory, CPU and process limits of the application,
and it never appears in lists or backups. Only one trial runs on a server at a time, and
none where it would leave the server short of memory or disk space.

Volumes the adapter leaves out of backups (downloads such as models or media) cannot be
read while the application runs. In a sealed copy they start empty; a copy that then fails
is no verdict either.

Such a copy **cannot reach the internet**, whatever the application may:

- An application without a way out is tried like any other: a copy that fails stops the
  update, and the restore test counts. The offer then has **Update without a trial**,
  which makes no copy at all and says so.
- One that needs the internet may fail only for that. Such a failure is no verdict: the
  change goes on, and the job says that it was tried without a way to the internet. No restore test is proposed
  for it by itself.
- Where no copy can be made (too little room, a server with an older release of OpsTend),
  the job says why.

Because of this, a change of an application in a Proxmox container still waits for a
person, who approves it knowing that it goes on without a trial where none is possible.
The backup right before stays the way back.

## Limits today

- The newest backup is also kept as plain files (`.current/`): whoever has root on the
  keeping host can read it, and it needs its size once more beside the repository.
  Older backups are encrypted there; copies outside the fleet are encrypted.
- Restoring or testing an older backup unpacks it on the keeping host first, which needs
  its size in free space for that time. OpsTend does not check the free space before it
  starts; a backup or restore that runs out fails, and a failed backup is removed.
- With a single host, backups stay on that host and do not survive its loss unless
  they are copied outside.
- Only data volumes the adapter marks are covered. Virtual machines and containers you
  manage in Proxmox have their own backup job there.
- When a host fails, applications can [start elsewhere](resilience.md) from these backups.
