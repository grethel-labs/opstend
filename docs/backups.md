# Backups of applications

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

1. The data is copied while the application runs.
2. The application stops, only what changed since step 1 is copied, and it starts again.

So the copy is consistent, also for databases, and the stop is short: 0.8 seconds for a
Postgres database of 67 MB in the lab. The time grows with how much changes during the
first copy and with the number of files.

## The restore test

A backup only counts once it has been restored. The test starts the application from
the backup in a **sealed sandbox**: no open port, no network beyond its own, no device.
It therefore cannot send mail or sync with anything. The application's checks must pass
and its containers must stay up. A failed test shows what the application's log said
and stays under **Operations → needs you** until a newer test passes or you delete that
backup.

## Restoring

**Restore** first backs up today's data, then puts back the data *and the version* of
the application as they were in the backup. If that fails, OpsTend returns to today's
data and version. The place (host, address, network rules, devices) stays as it is now.

If all of an application's data is gone from its host (a replaced disk, a rebuilt
machine), there is nothing left to save first, and the restore goes ahead without it.
OpsTend never creates missing data volumes anew: a repair or redeploy stops and asks you
to restore, because an application with empty data would look healthy and would be
backed up over the good backups.

These are backups of your applications. OpsTend's own state has [its own
copies](disaster-recovery.md).

## Where the files are

On the host that keeps them, under `/var/lib/opstend-backups/<application>/<backup>/`,
one folder per data volume, readable by root only. Files carry the user IDs from inside
the container, so a backup can be restored on any host.

## Limits today

- **Not encrypted at rest**, and only on hosts of your fleet. Whoever has root on the
  keeping host can read them. Keep a copy elsewhere if losing the fleet would hurt.
- Every backup is a full copy: three backups of 10 GB need 30 GB. OpsTend does not yet
  check the free space before it starts; a backup that runs out fails and is removed.
- With a single host, backups stay on that host and do not survive its loss.
- Only data volumes the adapter marks are covered. Virtual machines and containers you
  manage in Proxmox have their own backup job there.
- When a host fails, applications can [start elsewhere](resilience.md) from these backups.
