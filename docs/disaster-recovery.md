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
| Stored secrets, the key that opens them, the cluster's certificate authority | |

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

You need a copy and the recovery code. Take the newest `.opr` file from the folder
`recovery` of any node that survived, use the one you downloaded, or fetch it from the
storage outside the fleet with [restic](https://restic.net) (`apt install restic`, or
your distribution's package) - the repository's password is the one OpsTend showed when
you set it up:

```sh
# S3: also AWS_ACCESS_KEY_ID and AWS_SECRET_ACCESS_KEY; SFTP: -r sftp:user@host:/path
export RESTIC_REPOSITORY=s3:https://s3.example.com/bucket/prefix RESTIC_PASSWORD=…
restic restore latest --tag opstend-state --target /root/opstend-copy
find /root/opstend-copy -name 'opstend-state-*.opr'
```

1. Install OpsTend on a fresh machine as usual. **Do not set it up** in the browser.
2. See what the copy is, without a code: `opstend recovery show opstend-state-….opr`
3. Restore it. Name one of the lost controllers; the new machine takes its place, so
   that surviving machines recognise it:

   ```sh
   sudo systemctl stop opstend
   sudo opstend recovery restore opstend-state-….opr --as <name of a lost controller>
   sudo systemctl start opstend
   ```

   It asks for the recovery code. `--code-file` reads it from a file instead.
4. Sign in with your account as before.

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
