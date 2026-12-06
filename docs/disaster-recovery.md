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
the newest copy goes along with the backups of your applications by itself (the page
shows when it last went). Without it, download the newest copy on that page now and then
and keep it with the code.

### What a copy holds

| Held | Not held |
| --- | --- |
| Accounts, second factors, API token keys | The data of your applications (see [backups](backups.md)) |
| Settings, policy, integrations, notifications | Measurements and inventory older than the copy (they are read again) |
| Applications and their adapters, backup records | What was decided after the copy was made |
| OpsTend's own access data (among it the way into OpenBao and to the storage outside the fleet), the key that opens it, the cluster's certificate authority | The secrets of applications and services: OpenBao keeps them, backed up like an application |

Whoever opens a copy controls the fleet. That is why it is only ever stored encrypted:
a new key pair per recovery code (X25519), AES-256-GCM for the content. The cluster
holds the public half only, so it can write copies that nobody can open without the code,
not even a node that was broken into.

A copy holds every data key that was in use when it was made. After [replacing the data
key](security.md#replacing-the-data-key), a new copy is made right away. Older copies
still open with the same recovery code and contain what was stored then.

## One controller is left

With three controllers, OpsTend keeps working when one is lost. When two are gone, the
last one cannot decide alone: nothing can be changed, and the app says so.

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
there. You need what you entered in **Settings → Off-site** (S3: server address, bucket,
folder, access and secret key; SFTP: server, port, user, folder, host key and private
key), the repository password OpsTend showed then, and the recovery code.

1. Open the link the installer printed. On the first screen choose **Restore my
   OpsTend**.
2. Enter the storage and the repository password, then **Look for copies**. OpsTend
   lists the copies there with time and size; the newest is chosen.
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
newest, or the one named with `--copy`). It uses the restic OpsTend installs. The
repository password comes from `--password-file` or `RESTIC_PASSWORD`, S3 keys from
`AWS_ACCESS_KEY_ID` and `AWS_SECRET_ACCESS_KEY`; what is missing, it asks for.

```sh
# S3
sudo opstend recovery fetch --s3 https://s3.example.com/bucket/folder --list
sudo opstend recovery fetch --s3 https://s3.example.com/bucket/folder
# SFTP
sudo opstend recovery fetch --sftp backup@storage.example.com:/srv/opstend \
  --host-key "ssh-ed25519 AAAA…" --ssh-key-file /root/storage-key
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
  outside the fleet (**Settings → Off-site**) if no machine kept one, then restore it.
  Tested on 2 December 2026: a whole site lost, OpsTend and an application restored on
  a fresh machine from the copies outside.
- Backups made after the copy are not listed. The copy is at most ten minutes older
  than the last change, if saving worked.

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
