# Operations

**English** · [Deutsch](de/betrieb.md) · [Français](fr/exploitation.md) · [Italiano](it/gestione.md) · [Español](es/operacion.md)

## Updating a cluster

Update all nodes within a short time. Releases before 0.13 cannot read fields that a
newer node stores, so a node that stays behind may stop checking its applications until
it is updated. From 0.13 on, nodes ignore stored fields they do not know. OpsTend only
starts applications elsewhere by itself when their host runs a version that can stop its
old copy.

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
    user `opstend@pve` and an API token, and keeps only the token (encrypted).
- **External host** (a VPS, a server at another site): OpsTend first looks for its VPN
  service. If there is none, it creates one on the best-placed node (wired, fast link,
  free capacity; the reasons are shown) and then connects the new host to it.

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

## Proxmox high availability

**Systems → Proxmox clusters** shows quorum, votes and protected VMs and containers. Select two or more
added standalone nodes and join them into one cluster: OpsTend checks versions, names,
clocks and that joining nodes are empty, creates the cluster, joins the nodes and keeps
one connection with all members as fallbacks. The page of each VM or container has a **High availability**
card that says what is missing before you can turn it on:

- **3 votes** (three nodes, or two plus a QDevice – set up the QDevice with `pvecm qdevice`),
- its disks on **shared storage** or on **ZFS with replication**.

## Configuration as a file

`opstend apply -f cluster.yaml` describes nodes, hosts, Proxmox, HA clusters and
applications, shows what would change and applies it. Running it again changes nothing.
Secrets come from environment variables or files, never from the YAML itself. See
[reference/apply.md](reference/apply.md).

## API access

Create tokens under **Settings → API access** and send them as
`Authorization: Bearer <token>`. See [reference/api.md](reference/api.md).

## Connect systems by file

The web app is enough for most setups. For configuration management you can instead edit `/etc/opstend/opstend.yaml` (see `packaging/opstend.example.yaml`) and put each
secret in its own file under `/etc/opstend/secrets/` with mode 0600:

- **Proxmox:** create a user `opstend@pve` and an API token; grant `PVEAuditor` for
  read-only, add `PVEVMAdmin` for power, snapshot and clone actions, `PVEDatastoreUser`
  for backups.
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

Security patches for hosts install in the maintenance window. Everything else (OpsTend,
Proxmox, firmware) runs as one coordinated rollout that you start under **Updates**.

### Updates of Linux machines

Each node fetches its machine's package lists every six hours (after a failure, every
hour), then looks which updates wait. When it cannot tell, because the lists have not
arrived for a day, the package manager fails or a needed program is missing, **Systems**
and **Updates** say so instead of showing "no updates".

| Distribution | Updates found and installed | Security updates told apart | Installs by itself (default) |
| --- | --- | --- | --- |
| Debian, Ubuntu | yes | yes | security updates |
| AlmaLinux and other RHEL relatives, Fedora | yes | yes | security updates |
| openSUSE | yes | no | all updates |
| Alpine | yes | no | all updates |
| Arch (needs `pacman-contrib` and `fakeroot`; the installer brings them) | yes | no | nothing; start updates under **Updates** |

Each machine can be set otherwise on its page (**Systems → the machine → Updates**):
*automatic* (the default above), *security updates*, *all updates* or *only when I start
them*. Distributions that do not mark security updates offer no *security updates*: there,
installing everything is the way to close known holes, and doing nothing the alternative.
Whatever a machine installs by itself runs in the maintenance window and follows the
automation rules (kill switch, budgets).

Which **known flaws** the installed packages have is a separate question, answered by
the security scan (see [Vulnerability data](vulnerability-data.md)): for Debian, Ubuntu,
Alpine, AlmaLinux, Rocky Linux, Red Hat Enterprise Linux, SUSE and openSUSE. For
**Fedora** and **Arch Linux** nobody publishes data that can be checked package by
package; these machines get their updates, and the Security page shows them as not
checked.

### Rebooting a machine

When an installed update takes effect only after a reboot (apt, dnf, zypper say so),
OpsTend proposes rebooting the machine; by default a person approves it. A reboot can
also be started on the machine's page. It is done when the machine reports a new boot
and its OpsTend node has reported again since. OpsTend refuses, already in the preview,
a reboot that would leave too few controllers to decide. A controller may reboot itself:
another one carries the job on and waits, without rebooting it twice.

A package update is not rolled back. If a later step of the same rollout fails, the job
says that what was installed stays. On Ubuntu and Debian, OpsTend tells `needrestart`
not to restart it in the middle of an update
(`/etc/needrestart/conf.d/opstend.conf`); updated system libraries reach OpsTend at its
next restart.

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

A rollout updates one controller at a time: nodes without a vote first, the leading
node last. On each node OpsTend

1. checks the Sigstore signature of the release against OpsTend's release workflow, and
   the package against the signed checksum;
2. installs it beside the running version, switches, and restarts;
3. waits until the new version answers, otherwise switches back;
4. restarts the host agent, and reports how it went.

The rollout waits for each node to report the new version. If one cannot be updated, it
stops and shows why; that node runs the old version. When the leading node restarts, the
new leader carries the rollout on. On a node itself, `sudo opstend self-update` does the
same, and `journalctl -u opstend-self-update` shows what an update from the app did.

**Versions up to 0.21 could not update themselves from the app.** Update each node once
by running the installer again (see [Install](#install)).

## Troubleshooting

| Symptom | Look at |
| --- | --- |
| Web app not reachable | `systemctl status opstend`, `journalctl -u opstend` |
| Actions fail with "not allowed through the agent" | the command is not on the allowlist – by design |
| Node stays "suspect" | the node can reach the leader's cluster port (47471/tcp, mutual TLS)? |
| No leader, or "too many controllers cannot be reached" | a majority of controllers must be up; if they are gone for good, see [disaster recovery](disaster-recovery.md) |
