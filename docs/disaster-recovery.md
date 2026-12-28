# Disaster recovery

**English** · [Deutsch](de/wiederherstellung.md) · [Français](fr/reprise-apres-sinistre.md) · [Italiano](it/ripristino-dopo-disastro.md) · [Español](es/recuperacion-ante-desastres.md)

OpsTend runs on the machines it looks after, so it has to survive losing some of them.
This page says what to set up once, and what to do when something is gone.

## Set it up once

Open **Settings → OpsTend backup** and choose **Create recovery code**.

- The code is shown **once**. OpsTend does not keep it. Put it into your password manager
  or write it down, and keep it **outside the fleet**.
- From then on the leading node saves OpsTend's state by itself: at most ten minutes
  after a change, and at least once a day.
- Every node keeps the newest copies, also machines at other sites, in
  `/var/lib/opstend/recovery/`. They cannot read them.

Until there is a code, the start page reminds you.

When every machine can be lost at once - all of them in one house - keep a copy
elsewhere too. With [storage outside the fleet](backups.md#outside-the-fleet) set up,
the newest copy goes there by itself, within minutes and without waiting for a backup of
an application, and is read back. Without it, download the newest copy on that page now
and then and keep it with the code.

The page, and the first steps, call OpsTend's own backup ready only when losing the
machines leaves a copy that can be read: with storage, a copy there from the last three
days that passed its check; without, copies at two places or more. Otherwise the page says
what is missing. A secrets service run by OpsTend that has no backup yet gets one offered
for your approval at once, rather than at night: the backup stops it for a moment.

### What a copy holds

| Held | Not held |
| --- | --- |
| Accounts, second factors, API token keys | The data of your applications (see [backups](backups.md)) |
| Settings, policy, integrations, notifications | Measurements and inventory older than the copy (they are read again) |
| Applications and their adapters, backup records | What was decided after the copy was made |
| The audit log of every controller, with its chain of hashes | Entries made after the copy |
| OpsTend's own access data (among it the way into OpenBao and to the storage outside the fleet), the key that opens it, the cluster's certificate authority | The secrets of applications and services: OpenBao keeps them, backed up like an application |

Whoever opens a copy controls the fleet. That is why it is only ever stored encrypted:
a new key pair per recovery code (X25519), AES-256-GCM for the content. The cluster
holds the public half only, so it can write copies that nobody can open without the code,
not even a node that was broken into.

A copy holds every data key that was in use when it was made. After [replacing the data
key](security.md#replacing-the-data-key), a new copy is made right away. Older copies
still open with the same recovery code and contain what was stored then.

### The audit log

Each controller writes a log of its own. The leader takes all of them into the copy. A log
it cannot get (the controller does not answer, or runs an older version) is named in the
web app under OpsTend's own backup, and the copy is made without it. Of a log larger than
50 MB (before compression) the newest part is kept, and the web app says so.

A restore gives the restored controller its log back: the next entry, `cluster.restore`,
follows on the chain of the copy and names where it ended. The log the fresh installation
had is renamed to `audit-before-restore-<time>.db`, not deleted. The logs of the other
controllers are in the folder `audit-restored` of the data directory, readable only by root
and the service. A chain that does not check out is restored as it is and reported; it
does not stop the restore.

OpsTend removes no entry unless you choose a storage location for finished years (below). It
says so on the start page when a log passes 500 MB, or when its disk has little room beside it.

### Finished years, in a storage location

**Settings → OpsTend backup → Audit log** chooses one of your [storage locations](backups.md),
or nowhere (the default). The choice is a job a person approves. From then on, when a
controller holds entries of a year that is over, OpsTend proposes the job **Move old audit
log entries**; the automation setting for backups says whether it waits for you.

Each controller does everything for its own log: it writes one file for the year, copies it
to the location, reads it back from there, checks its chain, and only then removes those
entries, in one step with an entry `audit.archived` in its own log. No node can make another
remove anything. If anything fails, everything stays and the next run is safe. The entries of
the running year are never moved. A controller that runs an older OpsTend, cannot be reached
or does not get storage credentials keeps its log: the job says which and why, and the log
entry of the step says `partial`. If no controller could move anything, the job fails. Logs filed in
`audit-restored` after a restore are not moved.

The log page and a job's history say up to which year entries were moved out and where.
Switching the choice off, or changing it, brings nothing back and deletes nothing. If you
remove the location, the start page says that files are still there. Restoring a copy made
before a year was moved out brings those entries back; the next run finds the same file in
the storage, reads it and only removes the entries again. OpsTend versions older than the one
that put the audit log into the copy cannot check the chain of a log that was shortened.

### Reading a file without OpsTend

The location is an ordinary [restic](https://restic.net) repository. With its address and its
password (shown when you added the location):

```sh
restic -r <repository> snapshots --tag opstend-audit
restic -r <repository> restore <snapshot> --target audit
```

A file is named `opstend-audit-<node>-<year>-<end>.jsonl.gz`: gzip, one JSON object a line.
The first line says which node and year it is, what the first entry follows (`follows`) and
the hash of the last one (`ends`). `follows` of one year is `ends` of the year before; the
oldest entry still on the controller follows `ends` of the newest file. To check a file:

```python
import gzip, hashlib, json, sys

lines = [json.loads(line) for line in gzip.open(sys.argv[1], "rt")]
head, entries = lines[0], lines[1:]
prev = head["follows"]
for e in entries:
    fields = ("at", "actor", "action", "target", "job_id", "outcome", "detail")
    body = json.dumps({k: e[k] for k in fields}, sort_keys=True, separators=(",", ":"))
    assert e["prev"] == prev and e["hash"] == hashlib.sha256(f"{prev}\n{body}".encode()).hexdigest()
    prev = e["hash"]
assert len(entries) == head["entries"] and prev == head["ends"]
print("the chain holds:", len(entries), "entries")
```

## One controller is left

With three controllers, OpsTend keeps working when one is lost. When two are gone, the
last one cannot decide alone: nothing can be changed, and the app says so.

With two nodes, both are controllers, but the one that joined later has **half a vote**.
If it is lost, the older one keeps working alone. If the older one is lost, the newer one
does not take over by itself: it waits until the older one is back, or until you confirm
with the command below that it may carry on alone. **Cluster and roles** says for each
node what happens if it fails.

If the others come back, wait for them; nothing needs to be done. If they are **gone for
good**, run this on the controller that still runs:

```sh
sudo systemctl stop opstend
sudo opstend recovery quorum
sudo systemctl start opstend
```

- It keeps everything this node had heard of, including jobs waiting for their time.
  Jobs that were running are marked as failed.
- Changes that only the lost controllers had accepted are gone.
- It refuses while another controller still answers.
- It also refuses when this node does not hold the key for some stored secrets. That can
  only happen to a controller that was away while the [data key was
  replaced](security.md#replacing-the-data-key). Run it on another surviving controller,
  or restore from a copy.
- When it is back in charge, OpsTend makes the others voters again if they return.

If the machines that kept the application backups are gone too, copies [outside the
fleet](backups.md#outside-the-fleet) bring the data back.

## No controller is left

You need a copy and the recovery code. Install OpsTend on a fresh machine as usual and
**do not set it up** as a new OpsTend. Then take one of these ways.

### From the storage outside the fleet, in the app

With [storage outside the fleet](backups.md#outside-the-fleet) set up, the newest copy is
there. You need what you entered in **Settings → Storage** for one of the locations: S3
(server address, bucket, folder, access and secret key), SFTP (server, port, user,
folder, host key and private key), WebDAV (address, kind of server, user, folder,
password), Internxt (account e-mail address, password, folder), rclone (the remote you
pasted) or a REST server (address, folder, user and password, the server's certificate if
it has no known one). Also the repository password OpsTend showed then, and the recovery
code. Internxt is built and unit-tested here, but it has not been checked with a real
account yet.

1. Open the link the installer printed. On the first screen choose **Restore my
   OpsTend**.
2. Choose the kind of storage, enter it and the repository password, then **Look for
   copies**. For Internxt, OpsTend asks for the two-factor code only if Internxt wants
   one. OpsTend lists the copies there with time and size; the newest is chosen.
3. Enter the recovery code. To take the place of a certain lost controller, open **Take
   the place of another lost controller** and enter its name; empty means the first
   controller in the copy. Choose **Restore**.
4. The machine restarts with the restored state. Sign in with your account as before.

The setup code guards this screen like every other first step. The storage's details,
its password and the recovery code are used for this one restore: OpsTend does not keep,
log or show them. The copy is checked like a file given to `opstend recovery restore`:
its size is bounded, and it has to open with the recovery code. Nothing on the machine
changes until it does.

### From the storage outside the fleet, on the command line

Without a browser, `opstend recovery fetch` lists the copies there and saves one (the
newest, or the one named with `--copy`). It uses the restic OpsTend installs, and for
rclone-based kinds the pinned rclone OpsTend installs. The repository password comes
from `--password-file` or `RESTIC_PASSWORD`, S3 keys from `AWS_ACCESS_KEY_ID` and
`AWS_SECRET_ACCESS_KEY`, a WebDAV or REST server's password from `--login-file` or
`OPSTEND_STORAGE_LOGIN`, Internxt's password from `OPSTEND_STORAGE_LOGIN` and its
two-factor code (only if asked) from `OPSTEND_STORAGE_CODE`; what is missing, it asks for.

```sh
# S3
sudo opstend recovery fetch --s3 https://s3.example.com/bucket/folder --list
sudo opstend recovery fetch --s3 https://s3.example.com/bucket/folder
# SFTP
sudo opstend recovery fetch --sftp backup@storage.example.com:/srv/opstend \
  --host-key "ssh-ed25519 AAAA…" --ssh-key-file /root/storage-key
# WebDAV (--vendor nextcloud, owncloud … if it is one of those)
sudo opstend recovery fetch --webdav https://cloud.example.com/remote.php/dav/files/me \
  --user me --path opstend
# rclone: a file with the remote, as `rclone config show` prints it
sudo opstend recovery fetch --rclone-config /root/remote.conf --path opstend
# Internxt
sudo opstend recovery fetch --internxt me@example.com --path opstend
# restic REST server (--cacert for a certificate that is not from a known authority)
sudo opstend recovery fetch --rest https://nas.example.com:8000 --user me --path opstend
```

It saves `opstend-state-….opr` into the current folder (`--to` names another one, made
if it is not there) and never overwrites a file; if the same copy is there already, it
says so. Then restore it as below.

### From a file

Take the newest `.opr` file from the folder `recovery` of any node that survived, the one
you downloaded, or the one `opstend recovery fetch` saved.

1. See what the copy is, without a code: `opstend recovery show opstend-state-….opr`
2. Restore it. Name one of the lost controllers; the new machine takes its place, so
   that surviving machines recognise it:

   ```sh
   sudo systemctl stop opstend
   sudo opstend recovery restore opstend-state-….opr --as <name of a lost controller>
   sudo systemctl start opstend
   ```

   It asks for the recovery code. `--code-file` reads it from a file instead.
3. Sign in with your account as before.

### Two machines are never the same controller

Two machines with the name of one controller would both claim its vote. Before anything
is written, the restore looks whether another machine already is the controller you
named. It uses the cluster's certificates from the copy, so only machines of this cluster
count.

**While the cluster still works, nothing is restored.** First the restore asks the other
nodes of the copy, its controllers first. If one of them follows a leader that a majority
follows, it stops: *"The cluster still works: a leads it with 2 of 3 controllers. Do not
restore from a copy: it would undo what the cluster decided since the copy was made. To
replace b, open Cluster and roles, choose Remove next to it and approve, then add the new
machine with Connect a node."* A copy would start a new history and throw away what was
decided since. Replace the controller in the running cluster instead: open **Cluster and
roles**, choose **Remove** next to the lost controller, then **Create preview** and
**Approve and run**. Add the new machine with **Connect a node**; OpsTend gives it the
vote by itself. This comes first, also when the old controller still runs.

When the cluster does not work, the restore looks for the controller itself:

1. **Its last address.** If the controller still answers there with its own certificate,
   the restore stops: *"b still answers at 192.0.2.12 as this controller. Restore it only
   when that machine is switched off for good: stop OpsTend there or switch it off, then
   try again."* Each address gets three seconds; one that does not answer, or where
   something else answers, is fine to replace.
2. **The other nodes of the copy.** First its controllers, then up to 32 other nodes it
   knows, those seen last first. A copy made right after a restore or `recovery quorum`
   names this controller as the only one, while the others may run the cluster again by
   now. Each node that answers within five seconds says what it knows:
   - it heard from that controller in the last 90 seconds: another machine still runs
     as it. Switch that machine off, wait two minutes, and try again.
   - a machine was restored as it, or joined as it, **after the copy was made**: that
     machine is the controller now. If it is gone for good, restore from a newer copy;
     the node that answered keeps them in `/var/lib/opstend/recovery/`. Every
     restore and every join is recorded in the cluster's state for this.

When everything was checked, it says with whom: *"Checked with a, c: no other machine is
b."* When nobody could be asked - the old address and the other nodes are silent,
as after a real disaster - the restore goes on and says that it could not check. Then it
is up to you that the old machine stays switched off.

There is no option to restore past a refusal. Each one rests on something a machine of the
cluster said, and each has a way out that needs none: replace the controller in the
working cluster, switch the other machine off, or take a newer copy. Going past it would
only make two machines with one identity. The same check runs on the first screen of a
fresh installation (**Restore my OpsTend**); there a refusal is shown in your language.

What to expect:

- Machines that survived connect again by themselves. OpsTend's own VPN comes back on
  the new machine with the same keys and address. If your router forwards the VPN port
  to a fixed address, point it at the new machine, or give the new machine the old
  address.
- Jobs that were scheduled are **cancelled**: they may have run since the copy was made.
- Applications that were on the lost machine are shown as broken. **OpsTend does not
  start them with empty data.** Restore each from a backup on a machine that survived
  (open the application, **Backups**). Those on the machine the new one replaced say
  that their data is not on their host any more: bring their newest copy back from
  outside the fleet (**Settings → Storage**) if no machine kept one, then restore it.
  Tested on 2 December 2026: a whole site lost, OpsTend and an application restored on
  a fresh machine from the copies outside.
- Backups made after the copy are not listed. The copy is at most ten minutes older
  than the last change, if saving worked.

## What a recovery cannot bring back

A copy is a picture of one moment. Recovering from it brings back that moment, not the
fleet as it was when the site was lost. Tested live on 13 December 2026 (a whole site
destroyed, recovery onto fresh machines from the storage outside only):

| Lost by design | Why, and what to do |
| --- | --- |
| Everything decided after the newest copy: at most ten minutes of changes on the machines, and as much as the time since the newest copy that reached the storage outside | OpsTend sends each new copy of its state outside by itself, without waiting for the next backup of an application. Look at the age shown under **Settings → Off-site**. |
| **Revocations after the copy**: an API token, account, second factor or machine that was revoked or removed since works or is listed again. Tokens and accounts made since are gone | After a restore, OpsTend says so on the start page for two weeks. Look at Accounts, API tokens and Cluster and roles and remove again what should stay gone. Replace the [data key](security.md#replacing-the-data-key) if a machine was removed because it could not be trusted. |
| The data of applications made after their last backup (OpenBao's secrets among them) | Backups run daily. A public entry is backed up again as soon as a new name went live, so that its certificates are not lost. |
| Your DNS records and router forwarding for the public entry | They are not in OpsTend. Point the names at the replacement entry host (or give it the old address). Until the name answers there, OpsTend refuses to serve it again and says which record is missing. |
| Jobs that were scheduled or running | They are cancelled or marked failed: they may have run since. |

Applications are never started with empty data. OpenBao, an application that held data
and a public entry whose backup is missing stay stopped and say why; restore each from the
copy outside (**Settings → Off-site**, then **Restore**).

## Why returning controllers cannot take over

Controllers that were given up do not know it. Two of them together would still be a
majority of the *old* cluster. So every recovery starts a new **history**, a number
that every message between nodes carries:

- messages from an older history are refused;
- a node that hears of a newer one stops voting at once and takes over that history,
  with all its data, as soon as its leader reaches it;
- of two recoveries, the later one counts.

One case no software can prevent: if the returned old controllers can reach each other
but **not** the recovered one, they work as the old cluster until they reach it. What
they decide in that time is discarded. Run `recovery quorum` only when the others are
really gone, or switch them off.

## Practise it

A backup is only as good as the last time it worked. `opstend recovery show FILE --open`
asks for the code and checks that the copy opens. It changes nothing.

Both ways were tested on virtual machines of the lab on 30 November 2026: two of three
controllers switched off and recovered, then switched on again; and all three
controllers lost, restored onto a new machine from a copy held by a machine at another
site, with the applications' data brought back from backups.
