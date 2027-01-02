# Operations

**English** · [Deutsch](de/betrieb.md) · [Français](fr/exploitation.md) · [Italiano](it/gestione.md) · [Español](es/operacion.md)

## Updating a cluster

Update all nodes within a short time. Releases before 0.13 cannot read fields that a
newer node stores, so a node that stays behind may stop checking its applications until
it is updated. From 0.13 on, nodes ignore stored fields they do not know. OpsTend only
starts applications elsewhere by itself when their host runs a version that can stop its
old copy.

## Run waiting jobs now, tonight or at a set time

On the **Jobs** page, a job that waits for an approval or for the maintenance window has a
**Run …** button, and **Run all waiting jobs …** starts every such job in one block. Both
ask when: **now**, **in the next maintenance window** (shown with its real time) or **at a
set time** in the time zone of the maintenance window. A time in the past is refused.

- You first see each job with its target and what it does. The confirmation carries exactly
  those jobs and their fingerprints: a job that changed or appeared in between is skipped,
  and the answer says why. Failed, running and finished jobs are never touched.
- Each job keeps its own approval rights: a job you may not approve (administrator-only
  changes, or changes only a person signed in may approve) is skipped with the reason.
- Your choice is yours: the rules that put automatic jobs into the window leave a job you
  moved where you put it. The audit log records who chose what (`job.start_at`).
- Moving changes the time, not who approved the job. A job the policy approved stays the
  policy's, and the page shows who moved it ("moved by"). The kill switch holds such a job
  even after you moved it. To run it anyway, open it and approve it yourself: you become its
  approver (`job.approve`) and it runs.
- Jobs run in their usual order, one after another where they touch the same target: what a
  person approved goes before what the automation approved, otherwise the older one first.

API: `GET /api/jobs/waiting` (the list with fingerprints), `POST /api/jobs/{id}/start` and
`POST /api/jobs/start` with `{"when": "now" | "window" | "at", "at": "2026-12-20T02:30"}`.
`POST /api/jobs/{id}/approve` works as before.

A job a person prepared with a button Zorec offered says **Prepared by Zorec** on its page
and in its `job.preview` entry of the log (`drafted_by`); the person stays the one who asked
for it. What the job tells when it fails: [notifications](notifications.md).

## A computer is restarted or updated alone

A job that restarts a computer, installs its updates or updates OpsTend on it does not start while another job works on an application there, and such a job does not start while the computer is being restarted or updated. This includes virtual machines: whoever works on an application in one also counts as working on the machine under it. Jobs on different applications of one computer still run side by side. A waiting job says which computer and which job it waits for. What a person approved does not queue behind the automation's own jobs. A job that brings an application back after its computer failed only waits for the computer it goes to. If a restart must be now, the page of the waiting job offers "Restart anyway": a job of its own that only a person approves, after seeing which jobs it cuts off; it takes the place of the waiting one. For an update there is no such choice: end the job that is in the way.

A computer also checks for itself right before it restarts: while packages are being installed or updated on it, by OpsTend or by anybody else, it refuses, the job says why, and the same "Restart anyway" is offered there. A restart of OpsTend or of its agent does not cut a package installation off, and if a computer was left half installed (it lost power, say), OpsTend finishes the installation before the next one and says so on the job. If you end a job while a computer of it does not answer, that computer is no longer held for it; the others stay held until its command is over. Where the computer is a virtual machine that OpsTend made and its server says it is switched off (not paused or hibernated), nothing waits for it.

## End a running job

A job that hangs or takes very long can be ended from its page (operator; administrator
for administrator-only jobs; a person signed in, not a token or an AI). You first see what
it leaves behind: the step under way, what is taken back, what stays.

A command that may be cut off halfway is stopped at once: the download of a container
image, the copy of a backup outside the fleet and the vulnerability scan of an image. It is
asked to end, and killed ten seconds later if it has not. The copy then removes its own
temporary access data and hands back a renewed storage sign-in; the backup says at that
storage that this copy was ended, and earlier copies stay. A copy that does not react at all
is killed with its access data removed, and a sign-in renewed just then is lost: sign in to
that storage again. The scan's container is removed. Every other command
is waited for - packages, disks, data, a restore, and anything not marked - each within its
own time limit, so no other job works on its target meanwhile. A machine reached over SSH,
or one that runs an earlier version of OpsTend, cannot stop a command; it is waited for too.
Work another system does by itself (a task on Proxmox, an update on another node) is not
stopped. The job ends as **Ended by** you; pressing again while it takes back stops that too.
If a command that was waited for then finishes, the job says when, and whether it did so
without an error; the rest of the job was not done, so check the target. Where nobody can tell (the machine is gone, the time limit passed, the
target was freed early), it asks you to check the target.

After a restart of OpsTend, or when another controller takes over, a command may still run
on a machine. The job stays running and its target stays taken until the machine says it is
gone, or until the command's time limit has passed; then the job carries on or fails as
usual. A node that counts as down (nothing heard of it for 90 seconds) is not waited for:
its roles and, later, its applications go to others in any case. If you cannot wait, for instance because the machine is off, end the job a second
time: the warning says what may happen, and the record names you.

An update of OpsTend waits for running jobs its restart would cut off. A job whose
steps carry on after a restart (the updates of a host, a reboot) does not hold it up; an
application's deployment or update does.

If running jobs held up an update of OpsTend, the failed update offers **Update anyway**:
a job of its own, which names them and which a person approves. It ends exactly those
jobs first; one that has not ended after ten minutes is cut off by the restart. A job
that has held up more than one update shows under **needs you**.

## After a restart cut an update off

A node that restarts in the middle of an application's update leaves the application
`failed`. OpsTend starts it again by itself, under your rule for restarts: by itself, or
as a job that waits for your approval. The start gives its data to its containers first
and makes missing containers again; it starts nothing when a volume is gone. After three
starts that did not work, it asks you. An application you stopped, one that failed for
another reason, and one that another job changed meanwhile are left alone. Cut-off
restores and moves are not part of this.

## Who holds the memory of a machine

The page of a Linux machine that OpsTend's agent runs on shows who holds its memory: one bar with required services, production, people's machines, what OpsTend does not know, test, throwaway, graphics memory (GTT), what no process accounts for, and what is free. Below it stands what the kernel would end first today, with its score and adjustment, and what it ended for lack of memory in the last 30 days. Other guards that run there (earlyoom, systemd-oomd) are named. Zorec and MCP clients read the same with `memory_guard_status`.

The page also previews what would be ended first with OpsTend's order, and names what already guards the machine (earlyoom's settings, units and scripts that set the order, limits on slices).

Where a timer of your own already sets this order, the page shows what taking it over would change: for each guest the value it has now and the one OpsTend would set (a stopped guest has no value measured), and what OpsTend does not know, which would stay as an entry of its own. It is a preview from that moment; nothing is changed by looking. **Take over** starts a job that a person approves: OpsTend's timer then applies the order instead of yours. Your files stay untouched (a copy is kept in `/etc/opstend/memory-guard/replaced/`), your timer is only switched off, and earlyoom keeps running with your settings; OpsTend does not manage it there. Each value OpsTend would not give by itself is kept unless you leave it out. Exactly one of the two orders acts at any moment, also after a crash or a restart, and OpsTend's ranker failing switches yours on again. Switching your timer on again by hand is respected: OpsTend then writes nothing and the page says so. **Switch back** brings your setup back. A value kept for a group counts for that whole path on the machine only, never inside a guest or container; for a session or a transient run it counts for its folder (`session-*.scope`). A setup whose start line names a file that is neither run nor read as a script or settings (a log, say) cannot be taken over. Where your service does not start on the way back, OpsTend's order goes on and the job says so.

Looking changes nothing on the machine. Command lines are not read. A part OpsTend cannot read is called not known ([design](design-memory-guard.md)).

### Setting the order

**Set OpsTend's order** on the page (and the job OpsTend offers once per machine under the findings) sets what the kernel ends first when memory runs out: required services and the machine's basic services last, then production, people's machines, what OpsTend does not know (left as the kernel has it), test work, and throwaway work first. The job always waits for a person, also under automatic approval. Declined, it is not offered again. Undo, or **Take OpsTend's order away**, gives back the values that were there before. While it is on, OpsTend keeps the list of what it made itself (applications, sandboxes) current without a new job; each change is in the audit log.

A basic service is one a package brought (no list of names), for example cron, the journal or Proxmox's daemons. One that holds more than 5 % of the memory and more than 512 MiB, or uses the graphics card, is left as it is, so a service that runs away is still found.

A machine where a unit, a script or earlyoom's settings already set such an order is left alone, and so is one without systemd.

What OpsTend itself starts there and throws away again (builds, checks of images, trial copies of updates, restores and reviews) also gets **one memory ceiling together**: without a choice a quarter of the memory, at least 8 GB and on a small machine at most half, with no swap. Above it the kernel ends something inside that group and nothing else, and the entry says so. A build or copy that alone needs more than half of the ceiling runs outside it, as before. Nothing is refused. The page of the machine tells the ceiling and changes it with a job (another value, none, or OpsTend's own again); a machine whose order was switched on before gets it that way. Sandboxes a person installed are not limited by it, nor are VMs and containers of the machine, nor graphics memory. It needs Podman with systemd managing the groups; elsewhere there is none.

On the machine this writes `/etc/opstend/memory-guard.json`, a small program in `/usr/local/lib/opstend-memory-guard/` that a timer runs every 30 seconds, and a drop-in for OpsTend's own services. The timer needs neither the agent nor OpsTend, so the order keeps working when they do not. To take it away by hand:

```sh
sudo systemctl disable --now opstend-memory-rank.timer
sudo /usr/bin/python3 /usr/local/lib/opstend-memory-guard/rank.py restore
sudo rm -r /usr/local/lib/opstend-memory-guard /etc/opstend/memory-guard.json \
  /etc/systemd/system/opstend-memory-rank.{service,timer} \
  /etc/systemd/system/opstend{,-agent}.service.d/50-memory-guard.conf \
  /etc/systemd/system/opstend-throwaway.slice
sudo systemctl daemon-reload
```

### The early guard

Without it, only the kernel acts, when nothing is left. **Add the early guard** (offered where OpsTend's order is set, and once as a job under the findings) lets [earlyoom](https://github.com/rfjakob/earlyoom) act a little before that, in the same order: first it asks what is ended first to stop, later it ends it. The job always waits for a person. It installs the package where it is missing and writes its own settings beside yours; a machine where earlyoom is already set up (also by an own unit or drop-in), or where systemd-oomd or nohang runs, is left alone. A job that failed or was declined is not offered again by itself; the button stays.

The levels are computed once for the machine, when it is switched on, from the memory in use then: it asks at 5 % of the memory (at least 2 GiB) and ends at 2 % (at least 1 GiB), within earlyoom's limit of 10 % and 5 %. The page and the job say at about how much. Graphics memory (GTT) that grows later, or other large changes in what is in use, make it act later than that; switch it off and on again to compute the levels anew. It acts only when swap is nearly full as well (less than 90 % free), so that what can still be moved to swap is moved first.

**Take the early guard away** removes OpsTend's settings; the package stays installed, and its service runs or not as it did before. By hand:

```sh
sudo rm /etc/systemd/system/earlyoom.service.d/opstend.conf /etc/opstend/memory-guard-early.json
sudo systemctl daemon-reload
sudo systemctl restart earlyoom   # or, if it was off before: sudo systemctl disable --now earlyoom
```

### What was ended

The page of the machine lists what was ended for lack of memory in the last 30 days, by the kernel or by the early guard, and says whether the machine was out of memory or one part hit its own limit. OpsTend keeps the last 20 per machine, the audit log has each batch, and one message per machine tells about them, at most one in six hours for the same application and, unless a system service or production is newly hit, one an hour for a machine (the next one says how many more there were); test and throwaway work only go to the log. An application that was ended in the past week says so on its own page. Only the name of a process, its size, the time and what it belonged to are kept, never a command line. What a process belonged to is known for an end by the early guard only while OpsTend's order is set. The early guard's log line also carries the command line, so a name is taken from it only for a process OpsTend had seen running under that name; otherwise it says that the process is not known. The message and the page also name the three groups that held the most memory just before (guest, container, unit or login sessions), with how much each grew in the hour before and with graphics memory taken from the system (AMD) counted. Where OpsTend's order is not on, or it was not looking then, that is said to be not known. A guest or application that still does not run because of it is listed under **Needs you** with its cause, and with a job **Start … again** that only a person starts; a guest comes before what runs on it, and other notices about it (the Directory not answering) name the cause. Before the job starts anything it measures the free memory again and does nothing where too little is free (what starting takes, plus the early guard's level to spare); **Start all the same** on the failed job prepares one start without that check. With ballooning or an unknown need, that is said and not guessed. The notice goes once the thing runs again, however it was started, or a person stopped it. Nothing is started by itself.

Two notices come before that, under **Needs you**, and change nothing. One when a machine
stays short of memory for five minutes (under a tenth available, at most 8 GB; small
machines less; at once when almost nothing is left): it names the three that hold the
most, and graphics memory where it can be read. One when the VMs that run or start with a
machine are held more at least (their ballooning minimum, else all of their memory) than
it has; the machine's page shows that number beside what they may take at most.

## Certificates

Nodes renew their certificates themselves (see [security](security.md#cluster-certificates-and-removing-machines)).
**Versions up to 0.11 never did:** a cluster set up with them stops working 90 days later.
Upgrade every node before then. `sudo openssl x509 -enddate -noout -in
/var/lib/opstend/cluster/node.crt` shows the date. To renew early, set
`cluster.renew_within_days: 90` on a node, wait two minutes, then remove the line and
restart.

## OpsTend's own backup

Set it up right after the installation: **Settings → OpsTend backup**. Without it, losing
most controllers means setting everything up again. If all your machines are in one
place, also set up [storage outside the fleet](backups.md#outside-the-fleet): OpsTend's
newest copy then goes there with the backups of your applications. See
[disaster recovery](disaster-recovery.md).

## Requirements

Measured on a one-machine installation with 1 GB of memory:

- **OpsTend** itself (web app, automation and the root agent) used about 250 MB: the
  service about 180 MB, the agent about 75 MB. A controller of a larger fleet uses more
  (about 350 MB were measured on one with several machines and applications).
- **OpenBao**, the secrets service OpsTend runs, used about 25 MB once open and under
  50 MB at its peak with hundreds of secrets; OpsTend reserves 128 MB for it
  ([details](secrets.md#memory-and-small-installs)).
- So **one machine with 1 GB** runs OpsTend and OpenBao. Plan the memory of your
  applications on top; OpsTend places an application only on a host with room for it.
- Disk: OpsTend needs a few hundred MB; OpenBao's data stays at a few MB.

## Install

```sh
curl -fsSL https://github.com/grethel-labs/opstend/releases/latest/download/install.sh | sudo sh
```

The installer detects architecture, distribution and init system, verifies the release
(checksum; Sigstore signature when `cosign` is installed), installs into
`/opt/opstend/releases/<version>` with its own Python (on 32-bit x86, where none is
published, with the distribution's Python 3.12 or newer), creates the `opstend` user and
starts `opstend` and `opstend-agent`. Re-running it upgrades and keeps the previous
version for rollback. Options: `--version X`, `--join <code>`, `--apply <file>`,
`--name`, `--address`, `--demo`, `--wheel <file>` (air-gapped), `--no-service`.

Tools it needs and does not find (such as `curl`, or `checkupdates` and `fakeroot` on
Arch Linux) come from the distribution's package manager. Arch Linux supports only
complete upgrades, so there this upgrades the whole system (`pacman -Syu`). Where
firewalld runs (by default on openSUSE, Fedora and their relatives), the installer opens
port 8443 (web app) and port 47471 (cluster) for good; without them a connected machine
would never be heard of.

At the end it prints a **setup link** with the one-time setup code, and the
fingerprint of the node's web certificate.

## First start

Open the setup link. Choose what this machine should be:

- **A new OpsTend** – create the administrator account. This machine starts the cluster.
  OpsTend then runs its secrets service, OpenBao, by itself on a suitable host - nothing
  to do; or tick **Use my own OpenBao or Vault instead** ([secrets](secrets.md)).
- **Connect to my existing OpsTend** – paste a connection code from your OpsTend
  (**Cluster and roles → Connect a node**, valid once for 30 minutes). The machine
  restarts as a member; sign in with your existing account.

The setup code protects a fresh machine: without it nobody else on the network can
claim it or connect it elsewhere. `sudo opstend setup-code` shows it again. It stops
existing once the machine is set up.

### Other ways to connect a machine

| From | How |
| --- | --- |
| Your OpsTend, machine already installed | **Hosts → +** finds it (“waiting to be connected”); confirm its certificate fingerprint and enter its setup code |
| Your OpsTend, nothing installed | **Hosts → +** installs it over SSH, see below |
| The new machine's terminal | the install command from **Connect a node** (`install.sh --join …`) |
| A file | `install.sh --apply setup.yaml`, or `opstend apply` – see [reference/apply.md](reference/apply.md) |
| A script | `POST /api/onboarding/connect` with an API token – see [reference/api.md](reference/api.md) |

## Add hosts in the web app

**Hosts → +** is the normal way. Two choices:

- **In my network:** OpsTend searches the private networks it knows. Pick a result, confirm
  the fingerprint it shows (compare it with the host's console), enter a login once.
  - *Linux:* OpsTend installs itself over SSH and joins the node to the cluster.
  - *Proxmox VE:* enter the root password once. OpsTend creates the role `OpsTend`, the
    user `opstend@pve` and an API token, and keeps only the token (encrypted). The role
    has every privilege of Proxmox VE 9.2 (the same as the built-in `Administrator`), as
    decided, so OpsTend can manage Proxmox as a whole. A role made by an earlier version
    has fewer: the security scan says which are missing, and on a Proxmox VE server
    OpsTend runs on, self-management offers a job that gives the role all of them
    through the same fixed root command, one job per Proxmox system. The command makes
    OpsTend a new token and keeps the earlier one; OpsTend stores the new one, checks the
    role with it, and only then removes the earlier one (`opstend proxmox-token --prune`).
    That job always waits for a person, whatever the automation settings say, and its
    preview names the privileges it adds.
  - *Proxmox VE under an OpsTend node* (OpsTend installed on the Proxmox server itself)
    needs no password: OpsTend notices Proxmox VE there and proposes to use it as a
    Proxmox system, as a system service job (**Settings → Automation → Set up and repair
    system services**). The fixed root command `opstend proxmox-token` creates the same
    role, user and token; the pinned certificate comes from `/etc/pve`. Its packages
    count once, where OpsTend installs them.
- **External host** (a VPS, a server at another site): OpsTend first looks for its VPN
  service. If there is none, it creates one on the best-placed node (wired, fast link,
  free capacity; the reasons are shown) and then connects the new host to it.

Zorec can open the page from chat and fill in known addresses and SSH usernames. The
OpsTend node name defaults to the short hostname. To review or change it first, choose
**Suggest a node name**. In **Cluster and roles**, Zorec can open the edit or removal
dialog for a node. Review and confirm the preview in the app. Scripts and AI programs
can use [grants for a host operation](mcp.md#manage-hosts).

Passwords and private keys are used for that one task. They are never stored. You can
also copy a one-line command and run it on the host yourself.

### The site VPN

Plain **WireGuard** in the kernel. One *hub* node serves it, with a virtual address in
your LAN and its key in the vault. If your router has no port forward and the external
host has a public address, your side dials out, so nothing changes on the router.

| Option | Why not (for this job) |
| --- | --- |
| Tailscale | needs Tailscale's coordination service and an account |
| Headscale / NetBird | self-hosted, but need a coordination server (NetBird also an identity provider and relays) that must be reachable from outside and kept highly available |
| Nebula | needs a publicly reachable lighthouse and its own certificate authority |
| **WireGuard** | one small kernel interface per host, no extra service; OpsTend already manages the keys, addresses and failover that the others add a server for |

WireGuard alone has no NAT hole punching: one side needs a reachable address or a port
forward. If both sides are behind NAT, use a VPS as the hub or one of the options above.

**What an external host may reach:** by default **only OpsTend** (the web app, port 8443,
and the cluster port 47471 of your nodes). Nothing else in your network, not even other
services on the VPN node. Allow **My whole network** per host only for hosts you trust like
your own, such as a second site. Change it under **Network → VPN** (a previewed job).

So SSH, OpenBao and the vulnerability data service on your nodes stay closed to such a
host, on purpose. A *managed* host never needs them: SSH goes from your network to the
host, never back; vulnerability data is looked up by the leading node; and a secret the
host cannot read from OpenBao itself is passed on by the leading node for that one step.

On the host, OpsTend hands the WireGuard settings to `wg` through a short-lived file that
only root can read, in `/etc/wireguard`. That is the folder Ubuntu's AppArmor profile for
`wg` allows, so the profile stays enforced. If WireGuard refuses the settings, the step
shows what `wg` said (keys are never repeated).

### Your own VPN instead

For an external host, choose how it reaches your network:

| Choice | You provide | OpsTend does |
| --- | --- | --- |
| OpsTend's VPN (default) | nothing | creates or reuses its WireGuard hub, restricts the host to OpsTend |
| My own WireGuard server (wg-easy, a WireGuard container or VM, OPNsense, Fritz!Box …) | the client configuration your server made for this host | applies it with the same validated root command; refuses `PostUp`/`PreDown`/`Table`/`SaveConfig`; narrows `0.0.0.0/0` to your LAN |
| Already connected (NetBird, Tailscale, OpenVPN, ZeroTier …) | the host's address in that VPN | nothing to the VPN |

Choose **how far you trust it**: *managed* (the default) only carries out; *fully
trusted* may get a vote and take over applications. A cluster made only of rented servers
needs trusted members to survive the loss of one ([setups](reference/scenarios.md)).

Before the host joins, OpsTend checks **both directions**: the new host reaches the
cluster port (47471) and the web port (8443, needed to join) of every node, and your
network reaches the host's SSH port. The cluster port towards the new host cannot be
checked yet, because nothing listens there before it joins. If a check fails, OpsTend says
which address is missing – for a mesh VPN usually a network route or routing peer for your LAN,
for your own WireGuard server a route to its client network. Who may reach what is then
your VPN's job; OpsTend's firewall rules only apply to its own VPN.

If OpsTend sees a VPN server among your VMs and containers (wg-easy, NetBird, Tailscale,
Headscale …),
it points to it. The same choice exists in `opstend apply` (`vpn.type`).

The hub can be **moved** under **Network → VPN** (tunnels stay up). If its node fails,
the cluster moves it by itself. External nodes never vote in the cluster.

## Where an application runs

OpsTend picks the host with the most room unless you name one. A host takes an
application when it has the memory, the CPU, the right processor architecture and the
requested devices, and when the ports the application publishes are free. Before it
offers a host, OpsTend asks the host what already listens there: a program such as `sshd`
on every address of the host (`0.0.0.0`) blocks that port on every address, including an
application's fixed address; a program on one address blocks only that address.

- An application's CPU is a ceiling, not a share of its own. A small machine takes an
  application that asks for as many CPUs as the machine has, as long as memory is free.
- When no host fits, the message says what the application needs and what each host
  lacks, for example *only 475 MB memory free, 1024 MB needed*. A host that has not been
  measured yet says so instead of being called full.
- When a port is taken, the message names the port and the program that holds it, and
  what you can do: choose another host, give the application a fixed address (its ports
  are then its own), or let the program use another port or only one address, for
  example `ListenAddress` in `sshd_config`. Nothing is cut: an application is never
  started on a port that is taken.
- A port every managed host uses itself (22 for SSH, 8443 and 47471 for OpsTend) is
  published on a free port from 20000 on instead, where Podman publishes on the host's
  address; an application with a fixed address keeps its own. A new Gitea is told that
  address and port, so its clone address is right (its settings *Address for SSH clones*
  and *Port for SSH clones*). A move or recovery to another host updates them while they
  still hold what OpsTend wrote, and the job says so before; existing clones need the new
  address. A Gitea installed earlier keeps what its own configuration says; its page
  offers to set the right address where the settings are still empty.
- Gitea from the catalog answers SSH with its own server (`START_SSH_SERVER`): the image's
  `sshd` needs a right (`SYS_CHROOT`) that applications do not get.
  Gitea starts that server only after its first setup in the browser. Until then OpsTend
  does not ask SSH to answer and the application's page says to finish the setup; after
  that it checks SSH, and says so if it does not answer.

### A host with ufw

ufw refuses what is forwarded and what arrives from a container network: published ports are
not reached from other computers, and containers cannot resolve names or reach anything
outside. firewalld does not need this: Podman tells it about its networks.

Where ufw is active, the job that installs an application (or applies its network rules) names
what it opens for it: name resolution, its released ports and, if it has internet access, its
way out. It is opened only where a person approves the job; an approval policy opens nothing.
For an application installed earlier, its page says what does not work and offers one job that
covers all such applications of the host.

What is approved is the application and its ports, not an address: the rules follow its
networks when they are made again and go when they go. They carry the comment
`opstend-app <application>`. A rule of your own, allowing or refusing the same, is left as it
is, and only rules with that comment are ever removed.

The approval goes with the application. Where it is moved or restored to another host with ufw,
the job says what opens there; a recovery after a host failed opens the same there, never more,
and says so. On the host it left, the rules go when its old copy is removed there.

## Images when an application is set up anew

Changing an application's network or connections, closing it off and opening it again replace its containers. OpsTend first downloads the images that are missing, while the old containers still run, with Podman and in virtual machines as in Proxmox containers. If one cannot be had, the job says why and nothing is changed. An image that is already on the server under its digest is not asked for again, so such a change works while the registry cannot be reached. Closing an application off never waits for a registry first.

## The memory limit of an application

On the application's page, under Settings, each service has its memory limit. A change is a job that says the old and the new value, is first tried on a copy and restarts the application.

- A higher limit is taken only as far as the server still has memory free for applications. Where the copy does not fit beside the running application, the change can be made without the trial; a person approves it, and the backup made right before is the way back.
- A lower limit is taken only if the application passes on the copy. Too little memory often does not crash an application, it only stalls it, so a copy that does not pass changes nothing, also in a Proxmox container where the copy has no internet. Where no copy can be made, no service is given less than it uses now, or less than suggested where its use cannot be read. What it uses now is what it holds itself and in shared memory, or what Podman counts where that is more; the file cache the machine can take back is not added. Shared memory counts only where OpsTend's agent on the host can say it. An application that runs out of memory afterwards names the choice in its diagnosis. Where a Proxmox container's copy fails only because it has no internet, move the application to Podman, change it there and move it back.
- An update of the application's description and a restore keep the chosen limit. "Reset to default" goes back to the value the application suggests.
- Only a person chooses it, not an AI program. Zorec can fill in the field; you press the button.
- Applications with a virtual machine of their own cannot be changed yet.

## The port of an application

On the application's page, under Settings, each published port can be given another number on the server, or be reset to the one the application suggests. Inside, the application keeps its own port.

- A change of the port alone is a job that names old and new port. No copy is tried and the data is not touched: the application is stopped for a moment, and if the new port does not answer, the old one comes back.
- Bookmarks, and apps on phones or televisions that use the old port, need the new one. Where the application is published, the same job brings the public entry up to date; the links on OpsTend's pages and the monitoring follow by themselves.
- Applications that use this one are connected again by steps of the same job. If one of them fails, the new port stays, the job names that application, and OpsTend proposes it again.
- A port that something else on the host holds is refused before the job is made. Only a person chooses a port, not an AI program.
- Not changeable yet: the public entry, the sign-in service, secrets management, the vulnerability data, AI engines, and applications in a Proxmox container or a virtual machine of their own. An application with a chosen port cannot move into one of those until the port is reset.

## Remove an application and get back to its data

Removing an application keeps its data unless you delete it: its data folders, its backups,
its passwords and, for one in a virtual machine of its own, that machine, switched off and not
started with its server. The job that removes it names what goes and what stays.

Under **Applications**, **Kept data** lists what is still there, with the computer, the machine
and since when. **Install again**, or installing an application under the same name, takes that
data up as it was: the same version, settings and passwords, on the same computer. Change them
afterwards. Only its fixed address may be given anew. To start without the data, choose another
name. **Delete data** removes it for good; whether its backups go too is asked separately. Where they stay, the application stays listed
with them: install one of the same name again, then restore a backup on its page. It gets the
passwords OpsTend made back; a password you typed you type again, and a restore warns where it
differs. No retention rule takes these backups away, only you.

A virtual machine OpsTend made that no application points at any more is named when you install
under its name. It is taken up again only if this fleet made it and at most one set of old
passwords can belong to it, and only when a person asks for it.

## Data a restore without saving overwrote

**Restore without saving first** (on the application's page, under **Backups**) makes no backup of what is there now. OpsTend still keeps a copy of it for 7 days, on the server the application runs on. The job says before you approve it whether there is room for that copy; if it promised the copy and cannot make it when it runs, it changes nothing. The page lists the copies, with **Put back** and **Delete now**. They are in no backup, trial copy or move: after a move, a copy stays on the old server until its week is over. For applications in Proxmox containers or virtual machines of their own, no copy is kept.

A restore that overwrote several volumes (a database and files, say) keeps one copy of each; they are one entry on the page and go back together, never singly, or the application would hold a state that never was. **Put back** asks for a job that you approve like any other. It stops the application, keeps what it holds now for 7 days if there is room (the job says which), puts the copies back and starts the application again if it was running. If it does not start, the job says so and names the copies. By hand, put back every copy of that restore before you start the application. The same by hand: stop the application in OpsTend, then on its server, with the application's id as `APP` and the data's name (the page shows it) as `NAME`:

```sh
sudo podman volume ls --filter label=opstend.aside=APP     # the kept copies
sudo podman ps --all --format '{{.Names}} {{.Mounts}}'      # which volume belongs where
sudo opstend volume-aside-back opstend-aside-ID opstend-APP-NAME --replace
```

What the volume holds now is replaced; the copy stays. The files move to the user range of the application's container, also when that changed since the copy was made. Start the application in OpsTend.

## Move applications

On an application's page choose **Move to another host**. OpsTend prepares the new host
and copies the data while the application runs, stops it only for the last changes,
starts it on the new host and runs its checks. If any step fails, it runs on the old
host again. The old volumes stay there as a safety copy.

- Give a LAN application a **fixed address** to keep the same address across moves.
- The interruption is the time the application needs to stop and start. An application
  that ignores the stop signal is ended after 30 s; it usually keeps answering until then.
- This is not memory live-migration: open connections are dropped. For VMs without any
  interruption use Proxmox migration.
- Both hosts must run OpsTend, and applications with direct paths to other applications
  cannot be moved.

A virtual machine on a host with libvirt also needs `qemu-img` and a tool that makes the
cloud-init disk (`genisoimage` or `xorriso`). Where one is missing, the offer and the preview
name the package to install first.

A virtual machine on libvirt sits behind libvirt's network `default`, which translates
addresses: only its server reaches it. The server therefore passes each TCP port of the
application that is meant for the local network or the public on to the machine, whether the
application was moved there or installed into it. It listens on the same address and port as
for a container on that server. It opens that port in firewalld or ufw and closes it again
when the application goes; a rule that was there before stays. Rules of your own in nftables
are not changed: OpsTend names the ports to accept. The address of the machine is reserved in
libvirt's network, and that network starts by itself. UDP ports, and an application with an
address of its own, are not reached from other computers in a libvirt machine; the preview
says so.

The machine is also a node of your fleet, and behind that network only its server would reach
it. Its server therefore passes one port from 47500 to 47599 on to the machine's cluster
port, and the other nodes reach it there, whichever of them leads. Only the addresses of your
nodes get through: the forwarder closes every other connection, and an active firewalld or
ufw is opened for those addresses alone. A node that joins or leaves is added to or taken
from the list. The first setup of a new machine runs from its server too, so no SSH port is
opened on the network. The server needs a version of OpsTend that can do this. The leader
tries a way that works again every five minutes; after three misses it asks the server to set
it up once more. While it does not get through, the node's page says so.

An application moved into a Proxmox VE virtual machine keeps its ports on that server in the
same way. The machine gets its address by DHCP: reserve it in your router, otherwise the
application can no longer be reached after the address changes.

**Installing into a Proxmox VE virtual machine** takes some minutes; the job's page says what
it waits for, and after three minutes without an answer what the common reasons are. The machine
gets its address by DHCP unless you give a fixed one with its prefix; the gateway is the server's
own unless you name another. An address that is in use or does not fit the network is refused
before anything is made. When such a first installation fails and nothing of it is left, install
again under the same name.
OpsTend never makes a second machine of the same name. If the failed installation left an unfinished one, installing again offers to delete it first: the job names its number and always waits for a person.

**Following a new address.** A virtual machine that OpsTend made with libvirt gets its
address by DHCP. When the address changes, the fleet follows: the machine's server must have
seen the new address on the machine's network card, and the node must answer there with its
own certificate and no longer at the old one. Within the same network this runs by itself,
under the area **Follow a machine's new address** of Settings → Automation: set it to ask and the job waits for
you. Another network, more than one candidate, repeated changes or an address you wrote into
the node's configuration always wait for a person, and an address the fleet knows as
something else is never taken over. The job points the fleet and the passed on ports at the
new address and writes it into the node's configuration file. A fleet of one node follows its
own address only where the old one is on none of its interfaces and exactly one other in the
same network is. Machines on Proxmox VE are not followed: reserve their address in your
router.
A running application in the machine is set up again by the same job where it still listens on the old address only; a stopped one has to be deployed again before it starts.
For a fleet of one node the old address must have been gone and the new one there, on the card the default route leaves by, for three minutes; its applications’ own addresses never count. An address you write into its configuration becomes a job you approve.

**A node's address changed** (a new router, for example). A node that finds its address on
none of its interfaces tells the others. It is followed once a connection to the new address
answers with its own certificate, the old one no longer does, and that stayed so for three
minutes: within the same network by itself (**Follow a machine's new address**), otherwise a
person approves the job. Several nodes are one job. Where so many moved that no node leads,
a node that reaches no other looks for them on the cluster port of its own private network
(at most a /22; switch off with `cluster.search_moved_nodes: false`). What the search cannot
find, say on one machine as root: `opstend node-address <node> <address>`. An address
written as a name is left alone, and IPv6 addresses are not followed. Check the firewall of
Proxmox VE, your router's rules and the web certificate yourself: their own pages and jobs
do that.

Applications that listen on the machine's address are then set up again, each by a job of its
own, so that one that fails holds up no other. A failed one is tried three times; after that,
deploy it again on its page. The same holds for a fleet of one node. Services your applications
use, the public entry and the Directory's names follow the new address. An address you typed
yourself (in a setting of an application or as the target of a publication) stays as you wrote
it.
Those applications the job named run with its approval. One that had already failed, or that was installed after the approval, gets a job that waits for you. So does one whose settings, or
anything else in its record that setting it up takes over, changed after the approval.

A move into a virtual machine says in its job which voting nodes do not reach the new machine:
while one of them leads, OpsTend cannot manage the application in it.

**A move that was cut off while the leading node does not reach the new Proxmox VE machine**
(the lead changed during the move, and the machine's network is only behind its server) is
waited for five minutes; the job says until when. Then, for an application without data,
OpsTend switches off the machine this move made, through the server's Proxmox VE API, sees
that it is off, takes the application back to its old place and removes the machine. It
switches off no other machine: its name, tag and notes must say that this job made it for
this application. For an application with data nothing is switched off; the two offers,
keep the new place or take it back, are made then.

**A move that was cut off before its new virtual machine was finished** leaves the
application running in its old place. The new leading node looks on the server for the
machine this job made for this application, and offers “Clean up” for it; nothing was ever
stored there. Clean up comes before the next move. Where the server does not answer, or it
is not certain which machine it is, OpsTend names the place to look at and deletes nothing.

A published application moves into a Proxmox VE machine too: before anything starts there,
its ports are kept to the public entry at both places, and public access is down while it
moves. Refused for now: a move into a libvirt machine for a published application, a UDP
port in use, or an application that other applications reach directly or as a service (or that
reaches them directly); into a libvirt machine also with an address of its own, or where
rules of your own in nftables keep its port closed; into a Proxmox VE machine also for an
application that reaches the internet directly and has a port on its host.

**Remove and delete data** takes a virtual machine made for the application with it, also
when the machine no longer starts or answers, as long as its server confirms that it is the
one OpsTend made for this application, and the old copy a move left behind. Everything that
could stand in the way is checked before the first deletion; a job that stopped halfway can
be started again.

## Proxmox high availability

**Systems → Proxmox clusters** shows quorum, votes and protected VMs and containers. Select two or more
added standalone nodes and join them into one cluster: OpsTend checks versions, names,
clocks and that joining nodes are empty, creates the cluster, joins the nodes and keeps
one connection with all members as fallbacks. The page of each VM or container has a **High availability**
card that says what is missing before you can turn it on:

- **3 votes** (three nodes, or two plus a QDevice – set up the QDevice with `pvecm qdevice`),
- its disks on **shared storage** or on **ZFS with replication**.

## Who keeps access when the Proxmox firewall is on

**Systems → Proxmox clusters → Firewall → Turn on safely** first shows **Who keeps access**: the
networks that still reach SSH and the web interface of the Proxmox hosts afterwards, each
with the reason (somebody signed in to OpsTend or over SSH from there in the last 30 days,
is connected now, or the hosts are in it). For a network somebody named, the list and the preview
say who and when, with a link to the job, also months later; for a public address they also say
that somebody signed in from there. OpsTend keeps this itself, once the job has worked, and
drops it when the network leaves the list, also when you take it out in Proxmox. A network
OpsTend knows no reason for says **reason not known, was there already**. Every other network is closed. Before the preview
you can add networks:

- what your [network sources](network-sources.md) know and is not in the list yet, with its
  name; an isolated network is marked as such;
- any address or network you type. OpsTend does not know every network that is handed to
  people who dial in (remote access from a phone, a WireGuard server): a UniFi source with
  the private features names those of its gateway, other sources do not. If yours is not in
  the list and you want to reach the hosts from there, type that network;
- a public address, only by typing it. People who came from one are shown, but get no access
  by themselves.

The list is the datacenter's IP set `opstend-management`. It stays on the same page while the
firewall is on: add or take out networks there, always as a job with a preview. Then only
what you add comes in; a network somebody came from without access is offered with the
reason. You cannot take out the network you work from, nor one OpsTend reaches the hosts
from. A node has no list of its own and takes the datacenter's. The step also lists what the
hosts serve besides OpsTend and from where it stays reachable.

**Who confirms that the firewall stays on** is chosen in the same step. In both cases OpsTend
turns it on, checks for about two minutes that everything is still reached, and the host
itself turns the firewall off again when nobody confirms in time.

While it checks, OpsTend looks every ten seconds at the connections of the host. A short
visit that your program closed again between two looks leaves no trace there, so the message
names the networks it saw no new connection from, not the networks that cannot get in.

Who confirms:

- **You** (set when you ask for it in the web app, 10 minutes, 3 to 30 possible): OpsTend then
  waits for you. The page and the job show until when. Open SSH and the web interface of the
  hosts from where you work and press **I can get in**. OpsTend checks once more with new
  connections and then leaves the firewall on. If it no longer reaches a host itself, it takes
  the firewall back even though you confirmed. Only a person signed in to the web app can
  press the button, not an API token, Zorec or another AI. How it ended stays under
  **Systems → Proxmox clusters**, also for a page opened only later: the firewall stays on, was
  taken back (with the reason from the job), or, when the job ended without saying so, OpsTend
  cannot tell. It is there for each account until that person says **I have seen this**, and
  until the next enabling or change of the same level.
- **OpsTend** (5 minutes unless you change it): it confirms after its own checks. They show
  that OpsTend still reaches the hosts, not that you do.

While OpsTend waits for you, other jobs for the same Proxmox system wait too. If OpsTend
restarts meanwhile, it goes on waiting. You can confirm yourself once every node runs an
OpsTend version that knows this; until then the page says which nodes are missing.

A change that OpsTend took back completely ends as **Rolled back** and says that nothing is
left to do: it read the level again and it holds what it held, the host's timer is dealt with
and the nodes log as before. When any of that is not certain, the job ends as **Failed** and
asks you to check.

Rules and lists that such a job could not take back, because Proxmox did not answer, do not
have to be deleted by hand. The job notes what it writes before it writes it. Once Proxmox
answers again and the datacenter firewall is off, OpsTend proposes **Take away what turning the
firewall on left behind** under **Jobs**. The preview names every entry that goes and every one
that stays, with the reason (changed since, used by a rule that stays, was there before). Only a
person can approve it, it never turns a firewall on, and a declined proposal does not come back.
It needs `pve-firewall` 4.2-7 or newer (every Proxmox VE 8 and 9 has it).
Not included: the log level of the nodes, rules of a guest, and jobs from before this version.

Through the API the same is `management` and `management_remove` of a firewall change,
and `confirm` (`person` or `opstend`) with `deadline` in seconds
([reference](reference/api.md)).

## Replacing the local AI model

The models an engine can load are a table of the running installation, kept in the
replicated store rather than in a release. **Settings, Inference, Models** shows it: the
origin (suggested by the release or added), the size, which model the engine runs with
which profile, and what is downloaded. After an OpsTend update, the models of the new
release are added as suggestions. Nothing is removed.

**Add from Hugging Face**: enter a repository, and **Look up** shows the commit, the
license, each GGUF file with size, SHA-256 and quantization, the MTP heads, and the memory
each profile would need on the host. For a finetune, choose its base model under **Same
architecture as**. Its options and reviewed chat template are taken; the template in the
file never is. **Prepare** creates a job: the engine pins the files to the Hub, downloads
them into quarantine and checks them while the running model keeps answering. Only then
is the model in the table.

**Replace the model** is a job with fixed steps. A person approves it, and no AI decides
anything in it:

1. **Prepare**: download and check. The old model keeps answering.
2. **Switch**: the old model is unloaded, then the new one is loaded. The AI pauses for
   about one to two minutes. Two models are never in memory at once.
3. **Standard battery** with fixed thresholds: the model is offered, a German question
   gets its known answer, a tool call is well formed, the JSON reply parses, and a fact
   in the middle of a prompt of about 32,000 tokens is found. Writing speed reaches at
   least 80 % of the old model's (at least 20 tokens/s when none is remembered), the
   first token comes within 3 s, and the host keeps more than 12 GiB of memory free.
4. **Keep or go back**: if everything passed, Zorec uses the new model and the old
   model's files are deleted. If a check fails, the old model is loaded again with its
   previous profile. Zorec stays on it, and the new files stay for inspection.

**Switch to fast/long** changes only the profile: **fast** (MTP head, 262,144 tokens of
context, the default) or **long** (no MTP, up to the model's maximum, 1,048,576 tokens
for Qwen4). Nothing is deleted, and nothing is downloaded unless the engine is missing a file
of the model (then the job fetches it first).

An engine's setting `model` applies only to the first installation. After that,
**Change settings** refuses another value: the model changes only through this job.

Zorec can propose the same job. If details are missing, it asks at most three questions
in one message: what the model is for, whether speed or context matters more, and any
wishes on size or quantization. A person always approves the job (an administrator),
never Zorec itself.

## Configuration as a file

`opstend apply -f cluster.yaml` describes nodes, hosts, Proxmox, HA clusters and
applications, shows what would change and applies it. Running it again changes nothing.
Secrets come from environment variables or files, never from the YAML itself. See
[reference/apply.md](reference/apply.md).

## API access

Create tokens under **Settings → API access** and send them as
`Authorization: Bearer <token>`. See [reference/api.md](reference/api.md).

## People's own AI API keys

People in the Directory group `ai` (or an administrators' group) make their own keys for
the fleet's local AI models on the page **My API keys**; a key stops working within
minutes after its owner leaves the group. An administrator publishes the gateway's port
for these keys as `ai.example.org`, without a sign-in page. See
[People's own AI API keys](ai-keys.md).

## Connect systems by file

The web app is enough for most setups. For configuration management you can instead edit `/etc/opstend/opstend.yaml` (see `packaging/opstend.example.yaml`) and put each
secret in its own file under `/etc/opstend/secrets/` with mode 0600:

- **Proxmox:** create a user `opstend@pve` and an API token; grant `PVEAuditor` for
  read-only, add `PVEVMAdmin` for power, snapshot and clone actions, `PVEDatastoreUser`
  for backups.
  With `PVEAuditor` (`Sys.Audit` and `VM.Audit`) OpsTend also reads the Proxmox firewall
  (read only) and checks Proxmox itself: firewall, second factors, API
  tokens and backup jobs ([security](security.md#proxmox-ve)).
- **Network sources** (UniFi, SNMP, OPNsense, OpenWrt, MikroTik): under
  `integrations.network`; what each needs on the device is in
  [network sources](network-sources.md#what-each-kind-needs-on-the-device).
- **Linux:** for this machine set `local: true`; for others create an `opstend` user
  with an SSH key and pin its host key in `/etc/opstend/known_hosts`.

Restart with `systemctl restart opstend`.

## Cluster size

Nodes take roles on their own. Three or more nodes keep working when one fails.
Names must be unique; a machine whose name is taken is refused rather than replacing
the other one (use another name on the first-start screen or `--name`).

## Updates

Security patches for hosts install in the maintenance window, or at once as the setting
for security updates says (see below). Everything else (OpsTend, Proxmox, firmware) runs
as one coordinated rollout that you start under **Updates**.

### OpsTend's own update

OpsTend proposes the update of itself: one rollout across all nodes to the newest release
that has been out for a day (**Settings**, **Automation**, 0 to 14 days). A person approves
it; under **Update OpsTend itself** you can let it run by itself in the maintenance window.
A newer release replaces a proposal that still waits; an approved or running rollout is
never replaced or doubled. A release you turn down, or whose rollout fails, is not proposed
again, only a newer one. **Operations** says how far the fleet is behind.

### Going back to an earlier version

`sudo sh install.sh --version <earlier>` first asks the running OpsTend which stored
settings that version would not keep, such as blocked paths of a published name, and names
them. It goes back only with `--lose-newer-settings`, also when it cannot check (OpsTend is
not running on this machine). An update that goes back by itself is never stopped; what was
no longer kept is said on **Operations** and on its job.

### Updates of Linux machines

OpsTend fetches each machine's package lists every six hours (after a failure, every
hour), also on machines it reaches only over SSH, then looks which updates wait. When it cannot tell, because the lists have not
arrived for a day, the package manager fails or a needed program is missing, **Systems**
and **Updates** say so instead of showing "no updates".

On Arch, OpsTend keeps its copy of the package lists in `/var/cache/opstend/checkupdates`,
where a reboot does not empty it, and never runs `pacman -Sy`, which would leave a
partly upgraded system. Until the first copy is there, the machine's page says the lists
are being fetched. In an unprivileged container, pacman's download sandbox does not
work: the machine's page asks to add the line `DisableSandbox` to `/etc/pacman.conf`.
A missing `fakeroot` is said the same way.

| Distribution | Updates found and installed | Security updates told apart | Installs by itself (default) |
| --- | --- | --- | --- |
| Debian, Ubuntu | yes | yes, marked by apt | security updates |
| AlmaLinux and other RHEL relatives, Fedora | yes | yes, marked by dnf | security updates |
| openSUSE Leap, SUSE Linux Enterprise | yes | yes, through security patches (`zypper patch --category security`) | security updates |
| openSUSE Tumbleweed | yes | yes, from OpsTend's vulnerability data | security updates; all updates while that data is missing |
| Alpine | yes | yes, from OpsTend's vulnerability data | security updates; all updates while that data is missing |
| Arch (needs `pacman-contrib` and `fakeroot`; the installer brings them) | yes | yes, from the Arch Linux security tracker | nothing; start updates under **Updates** |
| Arch Linux ARM | yes | yes for packages Arch Linux also builds (from the Arch Linux security tracker); not for its own packages | nothing; start updates under **Updates** |

**Debian, Ubuntu and Proxmox VE** install with `apt-get full-upgrade`, as Proxmox VE
requires. A plain `apt-get upgrade` holds back every update that needs a new package (a
new kernel, a new dependency of `pve-manager`) and leaves the machine partly updated;
those updates are listed and installed too, and new packages they bring show as *new*.
Such an update may also remove packages: **Updates** names them, the job's preview lists
them, and only a person signed in to OpsTend can approve it, never the automation rules.
The update stops before it changes anything if apt would remove a package that was not
approved; without approved removals, apt itself is told to remove nothing.

Each machine can be set otherwise on its page (**Systems → the machine → Updates**):
*automatic* (the default above), *security updates*, *all updates* or *only when I start
them*. Whatever a machine installs by itself runs in the maintenance window and follows
the automation rules (kill switch, budgets).

**Where the package manager does not mark security updates** (Alpine, openSUSE
Tumbleweed, Arch), OpsTend compares each waiting update with the findings of its
security scan: an update fixes a security issue when a known flaw of the installed
version is fixed in the version the update brings. Alpine's advisories name the source
package (`openssl` for `libssl3`), so the packages built from it count too. In the mode
*security updates* OpsTend installs exactly those packages (`apk upgrade <packages>`,
`zypper update <packages>`). **Arch** supports only complete upgrades: when one waiting
update fixes a security issue, OpsTend upgrades everything (`pacman -Syu`), and without
one it waits; the job says so before it runs.

When that comparison is not possible - the packages were never compared, the last scan
of the machine did not complete, its result is older than a day, or the vulnerability
data could not be reached - the machine's page says why, and nothing is installed as a
security update. On *automatic*, Alpine and openSUSE Tumbleweed then install all updates,
as they did before OpsTend could tell security updates apart; chosen on purpose,
*security updates* installs nothing until the data is there again.

On openSUSE and Alpine, *automatic* meant all updates up to OpsTend 1.0.0; it now means
**security updates** where OpsTend can tell them apart. Machines whose mode was chosen on
their page keep it. To keep installing everything, choose *all updates* on the machine's
page. Arch stays at *only when I start them* on *automatic*, because a security update
there still brings every other update.

Which **known flaws** the installed packages have is answered by the security scan (see
[Vulnerability data](vulnerability-data.md)): for Debian, Ubuntu, Alpine, AlmaLinux,
Rocky Linux, Red Hat Enterprise Linux, SUSE, openSUSE and, through its own tracker,
Arch Linux and, package by package, Arch Linux ARM. For **Fedora** nobody publishes data
that can be checked package by package; these machines get their updates, and the
Security page shows them as not checked. On **Arch Linux ARM** the packages that only it
builds (the kernels called linux-aarch64 and the like, the boot files of the boards, its
own repositories alarm and aur, and anything no repository has) are listed in a note
on the Security page, *Packages that no vulnerability data covers*; their updates are
never called security updates, and the rest of the machine is classified as on Arch Linux.

### The way back of an update

Before OpsTend installs the updates of a machine, it takes a way back where one exists,
and the job's preview shows it:

| The machine | Way back | Going back |
| --- | --- | --- |
| a VM or container on a Proxmox VE that OpsTend manages (recognised by its network cards) | a Proxmox snapshot of the guest, `opstend-update-<job>` | rolls the guest back to the snapshot and starts it |
| openSUSE or SUSE Linux Enterprise with a btrfs root managed by snapper (their default) | a snapper pre and post snapshot, described "OpsTend update" | `snapper rollback` and a reboot |
| Ubuntu 24.04 with an opted-in ZFSBootMenu layout | a named copy of the pre-update root | select the copy for the next boot and reboot |
| other hosts | none | none: the preview says "No way back on this host: …" before anyone approves |

Where a Proxmox storage keeps disks as files (a directory, NFS or CIFS), OpsTend makes the
disks of its virtual machines in the `qcow2` format, which can take snapshots. Machines it
made there earlier have `raw` disks and no way back; they are not converted.

The update is followed by a check: if the update asks for a reboot, the machine reboots
(unless that would leave too few controllers, or the update ran at once outside the
maintenance window and the [setting](#when-security-updates-install) is not *Install at
once*; then the reboot is proposed later); its
agent must answer and its OpsTend node, if any, be healthy again within 15 minutes; and
no service may have failed that did not fail before (on systemd machines), and every
Podman container that is not OpsTend's own, starts with the machine (`--restart=always`)
and ran before must run again. If the
package manager fails or the check fails, OpsTend goes back. Once the update proved
good, the snapshots of earlier updates are removed; the newest stays as the way back
until the next update proved good.

When an OpsTend node runs on a Proxmox guest, going back to its snapshot would also turn
back its copy of what the cluster decided. So before the snapshot:

- **Its vote is lent.** The node stops voting; another node that may vote takes its
  place where there is one, otherwise the other controllers decide alone until it is
  back. If it leads the cluster, another controller takes over the lead and carries the
  job on. The snapshot is taken only once the node holds the decision that it no longer
  votes. After going back it catches up from the others like any node without a vote,
  and it gets its vote back once it is healthy. A cluster with a single controller hands
  its vote and the lead to another node that may vote; without one, the machine has no
  way back, and the preview says why.
- **Its applications stop.** OpsTend stops the applications on the machine and removes
  their containers (their data stays), so that going back loses nothing they wrote. They
  start again after the check, or after going back. The preview names them and the
  expected stop time: as long as at the last update of the machine, or about ten
  minutes, longer when the machine has to reboot. If other applications run there than
  when the update was prepared, nothing is changed.

The snapshot that stays says in its description to exclude the node as a controller in
OpsTend before going back to it by hand. snapper leaves `/var`, and so OpsTend's data,
alone; nothing is lent or stopped there. When a snapshot cannot be created, nothing is changed, the job says why, and for a week the next updates of the
machine run without a way back, as their preview says.

If a machine does not come back after going back to its snapper snapshot, choose that
snapshot in its boot menu. Within one rollout, a machine whose update proved good keeps
it when a later machine fails; the job says that what was installed there stays.

#### ZFSBootMenu on Ubuntu 24.04

Prepare the machine using the [Ubuntu ZFSBootMenu guide](https://docs.zfsbootmenu.org/en/v3.1.x/guides/ubuntu/uefi.html).
The running system must be a dataset named `POOL/ROOT/NAME` with `mountpoint=/` and
`canmount=noauto`. ZFSBootMenu must boot the pool's `bootfs` by default. Keep
`/boot`, the operating system and `/var/lib/dpkg` in that dataset. Put
`/etc/opstend`, `/opt/opstend`, the configured OpsTend data directory,
`/var/lib/containers` and `/var/lib/opstend-backups` on mounted persistent datasets of
the same pool outside `POOL/ROOT`. Keep other application data and custom storage
locations on persistent datasets as well. Verify from the console that the machine
can boot an alternate environment before enabling OpsTend rollback.

Enable the layout as root with `zfs set org.opstend:rollback=zfsbootmenu POOL`.
The next inventory read checks the layout. The job preview shows whether a copy
will be taken. On failure, a reachable agent selects the saved environment and
OpsTend verifies that the machine boots it. If the agent stays unreachable or a
reboot is refused, use ZFSBootMenu to select the environment named in the job.
The update keeps its old environment until the next successful update. A saved
environment in use and snapshots with dependent datasets are retained.
The rollback was verified on an Ubuntu lab VM. Physical hardware and unattended
recovery from an unbootable host are still open.

### When security updates install

Under **Settings → Automation → Security updates** you choose when security updates
install: those of Linux machines, and updates of applications that fix a security
advisory ([application updates](app-updates.md#release-notes-and-security-advisories)).

| Setting | Runs at once | Waits for the maintenance window |
| --- | --- | --- |
| *Install at once* | every security update | nothing |
| *Known exploited at once, the rest in the window* (default) | fixes of flaws on the list of known exploited vulnerabilities (KEV), and those at or above the threshold | the rest |
| *All in the window* | nothing | every security update, even fixes of known exploited flaws |

The **threshold** belongs to the default and is off until you set it: also at once are
updates that fix a flaw of at least *critical* (or *high*) severity, or whose EPSS
probability of being exploited soon is at least the value you choose (for example 10 %).
On a machine, only flaws for which a fix is released count. A policy saved before the
setting existed keeps the default.

*All in the window* leaves a flaw that attackers already use open until the window, with
a weekly window up to seven days; the app says so where you choose it, and the job says
so in its reason. It does not touch protection: an application the internet reaches
that has a known exploited flaw still loses its public access, or is closed off, at once.

The setting changes only **when** an update runs, never **whether**. The automation
level of the area still applies (with *Propose*, a person approves; the job and the
message say that it is urgent and why), and so do budgets, cooldowns and the kill switch.
A newer major version of an application is never installed by itself. Each job names the
rule in its reason, for example *Runs now: fixes CVE-… (known exploited)*, *Runs now:
fixes a critical flaw, CVE-… (your setting)* or *Waits for the window on Sun 03:00 (your
setting: all in the window)*. A job that waits already follows a changed setting at the
next round of self-management.

### Rebooting a machine

When an installed update takes effect only after a reboot (apt on Ubuntu and Proxmox VE,
dnf, zypper say so; on Debian, a kernel installed since the machine started),
OpsTend proposes rebooting the machine; by default a person approves it. A reboot can
also be started on the machine's page. It is done when the machine reports a new boot
and its OpsTend node has reported again since. OpsTend refuses, already in the preview,
a reboot that would leave too few controllers to decide. A controller may reboot itself:
another one carries the job on and waits, without rebooting it twice.

While it waits, the job says until when. If the machine is not back by then (15 minutes
after it was restarted, also when another controller took the job over meanwhile), the job
says what it saw: the machine does not answer, it still runs the same start, or its OpsTend
node has not reported again, and where to look.

A Proxmox server that OpsTend runs on is one machine, whether you pick it under its own
name or as the Proxmox node: the OpsTend there restarts it and refuses while packages are
installed. When that OpsTend does not answer, or there is none, Proxmox restarts the
server, and the preview says that running installations cannot be checked.

Controllers can run as virtual machines or containers on the server you restart. When that
takes away the majority, the preview names them and says that OpsTend can change nothing
until they are back, and the restart always waits for a person, also where reboots are
approved automatically.

Shutting down, restarting, suspending, rolling back to a snapshot or moving a container
(which stops it) is refused like a reboot when a controller runs inside it and too few
would be left to decide.

Without a way back, installing an update never reboots the machine; the reboot is a job
of its own and waits for the maintenance window. With a way back, the check after the
update reboots the machine when the update runs in the window or a person started it.
An update that runs at once outside the window (see
[when security updates install](#when-security-updates-install)) reboots right away only
with *Install at once*, and only when that leaves enough controllers to decide: within its
check, or as a reboot of its own after an update without a way back. Otherwise the reboot
waits for the window, and the reason says so. The preview of a security update says which
applies.

On Ubuntu and Debian, OpsTend tells `needrestart`
not to restart it in the middle of an update
(`/etc/needrestart/conf.d/opstend.conf`); updated system libraries reach OpsTend at its
next restart.

Ubuntu 26.04 confines `who` with an AppArmor profile that does not let it read the user
database. Ubuntu's login message and `needrestart` run `who`, so every SSH login and every
package installation left denials in the kernel log. OpsTend's agent adds the one missing
read rule (`include <abstractions/nameservice-strict>`) to `/etc/apparmor.d/local/who`,
the place AppArmor provides for additions, and loads the profile again. The profile stays
in force; a profile that already allows it is left alone.

Tested on 30 November 2026 on virtual machines of the lab with Debian 13, Ubuntu 24.04,
AlmaLinux 10.3, Fedora 43, openSUSE Tumbleweed, Alpine 3.22 and Arch: the numbers
matched each package manager, and all waiting updates were installed through the app.

### Updating OpsTend

The leading node asks GitHub every six hours whether there is a newer release, or when
you choose **Check now**. Where many machines share one internet address and GitHub's
API limit for it is used up, it reads the release pages instead; downloads are verified
the same way either way. To switch that off, set `updates.check: false`;
`updates.channel: preview` also offers pre-releases (see
[configuration](reference/config.md)).

**Major versions.** An installation updates itself only within its own major version: a
1.x installation takes 1.x releases, however many later ones there are. A new major
version is told once on the Updates page, with a link to its notes, and never proposed as
an update. To take it anyway, name it: `sudo opstend self-update --version 2.0.0`. The
command for a new node installs the version the fleet runs; `install.sh` from a 1.x release
without `--version` installs the newest 1.x.

A rollout updates one controller at a time: nodes without a vote first, the leading
node last. On each node OpsTend

1. checks the Sigstore signature of the release against OpsTend's release workflow, and
   the package against the signed checksum;
2. installs it beside the running version, announces the restart five minutes ahead (see
   below), switches, and restarts. The web app connects again by itself, and nobody is
   signed out: sessions survive the restart;
3. waits until the new version answers, otherwise switches back;
4. restarts the host agent, and reports how it went.

The rollout waits for each node to report the new version. If one cannot be updated, it
stops and shows why; that node runs the old version. When the leading node restarts, the
new leader carries the rollout on. On a node itself, `sudo opstend self-update` does the
same, and `journalctl -u opstend-self-update` shows what an update from the app did.

**The five minutes before a restart.** The web app shows "OpsTend updates to … in 4 min
59 s" to everyone signed in on that node, and Zorec knows of it. Meanwhile the leading
node starts no job that a restart would interrupt; those say so and start after it. Jobs
still running when the time is up may finish first, for up to 30 minutes, and the web app
says until when; the job of the rollout names them. If one still runs then, OpsTend does
not restart: the node stays on its version, the rollout stops there and says which jobs
were in the way, and the jobs that waited start. Start the update again once they are
done. A job that carries on by itself after a restart (such as the update of a machine)
holds nothing up. The preview of an update names the jobs that are in the way already.
Only for tests, `updates.announce_seconds` in `/etc/opstend/opstend.yaml` shortens the
announcement (10 seconds at least); leave it at 300 everywhere else.

**A node that is not leading** waits in the same way, and just as long, for copies it is
part of: a backup it stores, or data another node fetches from it to test an update. The
job of the rollout names them too, once the leading node runs this version of OpsTend or
a later one.

**OpsTend's helper containers change in the maintenance window.** The port forwarders
OpsTend runs beside applications have their health checked every minute. When its agent
starts after an update, a machine with Podman 5.3 or newer gives forwarders made by
earlier versions that interval in place. Older Podman cannot: OpsTend then makes those
forwarders anew, as a job in the next maintenance window (automation area *Maintain
OpsTend's helper containers*; by default it runs by itself there). Each port is away for
a moment. Such changes never happen silently at an agent's start.

**Versions up to 0.21 could not update themselves from the app.** Update each node once
by running the installer again (see [Install](#install)).

### A service that keeps failing to start

systemd and OpenRC start the service again five seconds after a failed start, and never
give up. After ten failures in a row (about 90 seconds, the time an update waits for an
answer) the service waits before it ends: 10, 20, 40, 80, 160, then 300 seconds. The log
says why and when the next try comes; systemd calls the service active meanwhile. A
restart by you or by an update starts it at once, and a new version counts from zero.
Errors at import and a process ended by a signal are still retried every five seconds.

## Whether an application is reached from outside its computer

A computer asks its own ports past its own firewall, so that says nothing. Another
managed computer with a wire in the same network therefore opens a connection to each
published port of a running application: one that answered is asked again after about five
minutes, one that did not with every health round (30 seconds). One computer asks; a
second joins in once that one gets no answer. After three
rounds without an answer the application shows a warning that names the address and the
computer that asked; when no published port of a computer answers, that is one message for
the computer. Nothing is restarted or changed for it: look at the firewall of that
computer and the network in between.

An application in a container or virtual machine of its own is asked where its ports are
offered: at the server that passes them on, or else at the machine's own address, where the
server it runs on may ask too. That server gets to the machine without your network in
between, and the diagnosis says so where nobody else asked. Where a forwarder passes the
port on (in front of a container or machine of its own, and for an application without a
full way out), it is the forwarder that answers: the diagnosis says that what is behind it
could not be seen from outside.

What is **not** checked, and the diagnosis of an application says so:

- a fleet with one computer, or a computer no other one shares a network with;
- ports only certain addresses or networks may open, when the asking computer is not one
  of them;
- UDP ports;
- a virtual machine with an address of its own where a firewall of the virtualisation may
  stand before it, and sandboxes;
- the way in from the internet: the asking computer is in the same network.

## Whether anything gets out of the applications

Each computer also looks whether what its applications send can leave it: does its kernel
pass packets on (`ip_forward`, and the forwarding of the applications' bridges), is there a
default route, and do its outbound proxies still reach anything. Nothing is sent to the
outside to find out. Only what stays so for ten minutes is said, so a router that restarts
or a short outage says nothing, as one message for the computer. The proxies count only for
applications with an allowlist, and only with failures to several destinations and nothing
reached in between. Computers without an OpsTend node of their own are not looked at.

## Troubleshooting

| Symptom | Look at |
| --- | --- |
| An application does not start: the range of user ids is too small | installing an application on that host offers to widen the `containers` line of `/etc/subuid` and `/etc/subgid`; the preview names the old and the new range. The range keeps its first id, stays clear of every other line of both files and of the ids of accounts, and running containers keep the ids they have. Where that is not safely possible (several lines, no room, a file that cannot be read), nothing is offered: widen it by hand |
| Web app not reachable | `systemctl status opstend`, `journalctl -u opstend` |
| Actions fail with "not allowed through the agent" | the command is not on the allowlist – by design |
| Node stays "suspect" | the node can reach the leader's cluster port (47471/tcp, mutual TLS)? |
| No leader, or "too many controllers cannot be reached" | a majority of controllers must be up; if they are gone for good, see [disaster recovery](disaster-recovery.md) |
