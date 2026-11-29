# When a host fails

If a host stops answering, OpsTend can start its applications on another host.

| | |
| --- | --- |
| When | the host's node has been silent for **10 minutes**, or the host was removed from the fleet. A reboot or a short network problem starts nothing. |
| With data | from the newest complete [backup](backups.md) on a healthy node; one that failed its restore test is never used. **What changed after that backup is missing.** |
| Without data | the application is started anew; nothing is lost |
| Where | a healthy host in your own network with room, OpsTend running on it |
| Who decides | by default you: Operations offers it and waits for approval. Set **If its host is gone** to *Start it elsewhere by itself* to skip that, or to *Wait for the host*. |

The new copy must pass the application's checks; if it does not, it is removed again,
the application shows as failed, and the next suitable host is tried. A host is only
suitable when the ports the application publishes are free on it (an application with
its own fixed address has its own ports).
An application with a fixed network address takes it along; OpsTend refuses when that
address still answers, because then the old copy is alive.

## When the old host comes back

A host that was only cut off must not run a second copy. As soon as it is back in the
cluster, it **stops and removes its old containers** and releases the fixed address.
It **keeps their data volumes**, so that you can recover what changed after the backup.
Delete them yourself when you no longer need them:
`podman volume ls --filter label=opstend.workload=<application>`.

OpsTend never starts an application elsewhere by itself when the old copy could keep
running unnoticed: when the host was removed from the fleet, or runs a version of
OpsTend too old to stop it. It asks instead and says why.

## Limits, read before choosing "by itself"

- **A host that is cut off from the cluster but still runs keeps serving** until it
  rejoins. Both copies are then active for a while: mail may go out twice, clients may
  write to either. Choose automatic recovery only for applications where that is
  harmless, or where the host cannot be cut off without being down.
- When a returning host boots, its containers start before it has heard from the
  cluster; they run for up to a minute until it stops them.
- Applications with direct paths to each other are recovered one by one; a path only
  works again once both run on the same host.
- Nothing starts elsewhere without a backup if it keeps data. A single-host
  installation has nowhere to recover to.
