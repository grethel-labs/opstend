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

### At boot

Before the containers start (`podman-restart.service`), OpsTend loads the
[firewall](security.md) of the applications, so that no port listens without its rules,
and asks the leader which applications of this computer now run elsewhere, or were
left here as the unfinished copy of a move that was cut off. Those stay
stopped; everything else starts. If one belongs here after all (moved back, or the move
given up), it is started as soon as the leader says so.

While a backup is being written into an application, its containers have no restart
rule: a computer that loses power then does not start the application on half the data.

It only asks the other controllers, takes an answer only from the certificate of the one
it asked, believes only the one that leads with a majority,
and waits **at most 6 seconds**. An answer can only keep something from starting, never
start or remove anything: a controller that was taken over could at worst delay your
applications. A single computer asks nobody.

**Availability comes first.** Everything starts as it did before, old copies included,
when:

- no leader answers in time: the host has no connection, or **all computers boot at once
  after a power cut** and no leader is elected yet;
- the host runs Alpine (OpenRC): neither the firewall nor the question comes before its
  containers there;
- the application is a virtual machine or a Proxmox container, which its own system
  starts;
- OpsTend is missing, fails or has not decided within two minutes.

A container that does not start at boot shows as stopped on the computer's page. It takes
nothing from the others: they keep being restarted and are stopped properly at shutdown.
The distribution's unit does not count as failed for it
(`journalctl -u podman-restart` names the container).

If the firewall could not be loaded, the containers start all the same: the computer's
journal says why (`journalctl -u podman-restart`), and the Security page shows it.

OpsTend does this with two files of its own,
`/etc/systemd/system/podman-restart.service.d/opstend.conf` and
`/etc/systemd/system/opstend-boot-containers.service` (at a boot with something to hold
back it starts the other containers, and stops them at shutdown); the distribution's unit
and your own additions to it stay as they are. They do nothing once OpsTend is gone from
the computer, and you may delete them then.

OpsTend never starts an application elsewhere by itself when the old copy could keep
running unnoticed: when the host was removed from the fleet, or runs a version of
OpsTend too old to stop it. It asks instead and says why.

## Limits, read before choosing "by itself"

- **A host that is cut off from the cluster but still runs keeps serving** until it
  rejoins. Both copies are then active for a while: mail may go out twice, clients may
  write to either. Choose automatic recovery only for applications where that is
  harmless, or where the host cannot be cut off without being down.
- **A returning host can still start an old copy** in the cases under
  [At boot](#at-boot); it then runs until the host has heard from the cluster and stops
  it, usually within a minute.
- Applications with direct paths to each other are recovered one by one; a path only
  works again once both run on the same host.
- Nothing starts elsewhere without a backup if it keeps data. A single-host
  installation has nowhere to recover to.

## When a node is cut off

A node that has heard from no leader with a majority for about **90 seconds** (as long
as the cluster takes to call a node *down*) acts for **its own machine only**. This
applies to every node: one at another site, and a controller on the smaller side of a
split. The moment it hears a leader again, it stops; anything new from the leader is
acted on only after that.

A node that restarts while cut off (the service or the whole machine) stays cut off,
with the same start time, until a leader's own message reaches it. Starting is no
word from a leader: its own actions wait the same 90 seconds after the start, while the
web app, sign-in and operators' restarts work from the first moment.

While cut off, OpsTend on that node does only what your automation rules, as the node
last received them, let it do without asking:

| | |
| --- | --- |
| Restart | an application of this machine after three failed checks in a row; if parts of it are missing, it is deployed again from its stored definition. Within the retry budget and cooldown, counted on the node on top of the automatic jobs the cluster had run. |
| Firewall | rebuilt around the applications of this machine when the node is cut off and after an application was deployed again (`opstend isolate`). |
| Public entry | an entry on this machine is checked and restarted like any application; Caddy renews its certificates itself while it runs. |
| Backups | only if **Settings → Automation → Backups and interruptions** says so: to the same machine, at the application's usual times, two copies per application. They go into the application's backup repository on that machine and add only what changed, like the cluster's backups; where the node does not hold the repository's password (a node at another site, or an application the cluster never backed up), as a full copy. Once the node is back, the cluster lists them with the application's backups, and they are kept and restored like the others. Off by default: such a copy does not survive the loss of the machine, it takes room there, and the application stops for a moment as with every backup. |
| Kill switch | on: nothing is changed at all. |

It never writes the cluster's data, touches another machine, changes members, roles,
secrets, accounts, networks or adapters, approves or runs jobs, or starts an
application that belongs to another host. The agent on the machine allows nothing it
did not allow before. A node at another site that has not received the automation
rules changes nothing.

Containers keep running throughout, and Podman restarts one that exits, also after a
reboot. An application a person stopped stays stopped through a reboot: stopping it
takes its containers' restart policy away, and starting it gives it back. If its
containers run anyway (started outside OpsTend), the application is shown as running
with a note; for a system service OpsTend offers a job, for a person to approve, that
stops it again.

**Journal.** Everything the node did or refused while cut off is kept in a journal on
the node (`island.json` in its data directory, at most 200 entries, kept across
restarts and reboots). `sudo opstend island` shows it. Once a leader answers, the node
hands the journal over, the leader records each entry once in the cluster's log and
in its own service log, in English ("While cut off … far: Restarted Shop."), and the
node clears it. Health reports are written again
as before. **Jobs and log → Log** lists what nodes did while cut off.

**The web app on a cut-off node** shows on every page since when it is cut off and how
old its data is. Reading works from its own copy of the cluster's data; people sign in
with the accounts and sessions it knows, and roles count as before. A second-factor code
works once, also there; recovery codes need the cluster. A sign-in through an identity
provider works only for an account the node already knows with the same role. Changes
that need the cluster are refused with that reason. Operators can restart an
application of this machine there, and back it up if backups while cut off are on; both
are recorded in the journal. A node at another site has no sign-in, cut off or not: its
page shows the notice, and `sudo opstend island` shows the journal.

The **emergency account** signs in there like every local account. Setting a new password
for it (`sudo opstend emergency-reset`) needs a machine with a vote that is connected to
the cluster; on a cut-off node the command says so and changes nothing.

**Limits.** A node that still hears a leader which has lost its own majority does not
count as cut off until that leader stops sending (a leader without its majority for 90
seconds stops sending to nodes at other sites). If the cluster started one of the
node's applications elsewhere meanwhile, the node stops its own copy when it is back
(see above); an island action still under way finishes first. An application that a
job of the cluster was working on when the link was lost (for example a host update
that stopped it before its snapshot) is left as that job left it: no restart, no
backup, also not by a person.

## Slow or broken links between places

A slow link makes things take longer; it should not make them fail.

- Messages between nodes get time according to their size, down to about 256 kbit/s.
  While data from the leader is still arriving, a node calls no election.
- Every change is checked before it is stored: one that could not be sent to the other
  nodes is refused, and its job says what in it could not be sent. The leader's journal
  says once why a node gets no messages, and again when it answers.
- A node that stops answering is shown as *suspect* after about half a minute and as
  *down* after about 90 seconds. It can look *suspect* for a moment while a large
  transfer fills its link. Applications start elsewhere only after the ten minutes above.
- When the controllers were away together, every report is old once one of them leads
  again. A new leader marks a node *suspect* or *down* only after it could have heard
  from it for that long itself, so the votes stay with the controllers that come back.
- Backups copy the data while the application keeps running, then stop it briefly to
  copy what changed. If the link breaks during the long first copy, the application
  stays up and the backup waits or fails.
- **Limit:** if the link to a node breaks during the few seconds its application is
  stopped for the final copy, the application can stay stopped until the link is back.
- A [managed node](security.md) receives what it needs to know every two seconds: a few
  kilobytes, more with many applications. On a metered link that can reach hundreds of
  megabytes a day.

Tested on virtual machines of the lab on 30 November 2026 by slowing their network
cards: a controller that had been away caught up over 1 Mbit/s within 10 seconds. An
external node at 1 Mbit/s with 300 ms added delay and 3 % loss installed an application
and backed up 15 MB (4 minutes; the application was stopped for 12 seconds). With the
link cut for 4 minutes in the middle of a backup, the application kept running and the
backup finished after the link returned. Real internet links were not tested.
