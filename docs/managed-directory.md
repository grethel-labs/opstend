# Grethel Labs Directory as a system service

The first-run wizard selects Grethel Labs Directory by default. Prepare one deployment on
the fleet's controller and a dedicated private host or VM using the
[Directory deployment profiles](https://github.com/grethel-labs/directory/tree/main/deploy).
The Directory runbook covers the private DNS namespace, the client network boundary,
time synchronization, independent administrative access and encrypted off-host recovery.

Get the CA through the Directory console or pinned management SSH. Verify its SHA-256
fingerprint over the certificate in DER form. On the controller, make the CA readable by
the OpsTend service user and add the endpoint to `/etc/opstend/opstend.yaml`:

```yaml
managed_directory:
  hostname: ipa01.ipa.home.arpa
  address: 10.96.0.10
  realm: IPA.HOME.ARPA
  ca_file: /etc/opstend/directory-ca.pem
  ca_sha256: "<verified lowercase hex fingerprint>"
```

Set up the root-owned `opstend-directory.service` systemd unit on that controller.
When started, the unit must start or reconcile the already prepared deployment and return
success only after its DNS, time and authenticated FreeIPA checks pass. Use a fixed
deployment and keep hypervisor, SSH and FreeIPA administrator credentials in protected
host files.

Reload OpsTend's configuration by restarting its service. A fleet that selected Directory
gets a proposed setup job when the controller has the configuration above. For an existing
fleet, open **Applications → System services → Set up Grethel Labs Directory** on that
controller. Review the endpoint, realm and node and approve the job. OpsTend starts the
fixed unit, verifies the private HTTPS connection and reports Directory under
**Run by OpsTend**. The first bootstrap and CA handoff are host preparation steps.

## The Directory in its own VM

OpsTend can also run the Directory itself, in a VM on a Proxmox VE server that is a node of
the fleet. Open **Applications → System services → Linux directory, DNS and certificates
→ Run the Directory in its own VM**, choose the server, its bridge, the VM's address with
prefix, the gateway and, if wanted, name servers (empty: the server's own). The default
name is `ipa01.ipa.home.arpa`. Review the preview and approve the job. It has two steps:

1. **The VM** (`directory.vm`): the server's agent makes a Rocky Linux 9 VM with the next
   free id from 9300 (`opstend directory-vm`). OpsTend adds it as a node without a vote
   and marked `role=directory`, so no application is ever placed there.
2. **FreeIPA** (`directory.realm`): OpsTend makes the administrator and Directory Manager
   passwords and seals them at once (`directory-admin`, `directory-manager`). The VM's
   agent runs `opstend directory-serve`: it installs the realm in the FreeIPA container
   the Directory project pins, with the host network, a read-only root and a data
   volume. The install options travel on stdin into a Podman secret that is removed once
   the realm runs. The VM's firewall opens HTTPS, LDAP(S), Kerberos, kpasswd and DNS only
   to the VM's own network, the VPN, the local networks it reaches and the fleet's nodes.
   OpsTend pins the CA certificate the VM returns over the node's own channel, selects
   the Directory and makes its own account `opstend` there.

FreeIPA needs port 8443 in that VM, so the OpsTend node there serves its web app only to the
VM itself (`listen.web: 127.0.0.1:18443`). Other machines reach the node over the cluster port
as usual, and it cannot be made a controller. Before anything is installed, the second step
names a port of FreeIPA that is already taken, and by what.

When the second step fails, the job takes the VM and both passwords away again, so a
new try starts clean.

Every night self-management backs the Directory up with the job **Back up the
Directory** (`directory.backup`). FreeIPA keeps running: the VM runs `ipa-backup --data
--online` in the container (`opstend directory-serve` with `backup`) and moves the result
into the volume `opstend-directory-realm-backup`. Another healthy Linux node copies that
volume into its backups like an application's, as `directory-realm`: a restic repository
whose password OpsTend keeps sealed, so each night adds only what changed. The newest
seven are kept. After a failed backup the next try waits six hours; without any backup,
or after two days without one, it runs at once and not only at night. An application
named `directory-realm` stops the job instead of mixing its backups with the Directory's.

### The whole state

The nightly backup holds people, groups and DNS, but not the keys of the certificate
authority or the configuration. So once a week, and after the image or the authority
changed, the same job also copies the whole data volume, as `directory-realm-full`; the
newest two are kept. Most of it is copied while FreeIPA runs, then **the Directory stands
still** for what changed meanwhile: sign-ins with its accounts and names in its zone fail
for that moment. Before it stops, the VM sets a timer that starts it again after 30
minutes should the job not, also when the controller is lost. A copy during which the
Directory had started again, or had to be killed, is removed, and the last good one stays.
A VM with an earlier version of OpsTend is refused before anything is stopped, and so is a
copy that does not hold what a realm cannot be without.

The copy also holds the FreeIPA image the Directory runs, saved before anything stands
still: a registry removes old versions, and the data alone could then not be started. A
restore loads that image from the copy, checks that it is the same one and never asks the
registry. A newer version pinned by OpsTend is for new Directories only; an installed one
keeps its image.

Because it holds those keys, the whole state is never kept on a machine that is only
managed, and on a node at another site only when no node here can keep it; the preview of
the job then says so. The night's data backup counts even when the whole copy fails. That
one is tried once a night, after three failures only once a week, and a finding names the
reason.

### Outside the fleet

Both kinds go to the storage locations like the backups of applications
([Backups](backups.md#outside-the-fleet)), encrypted, with the same rules for how many are
kept and the same check of the copy. The page of the Directory says when each last got
there, or *never*. A Directory OpsTend does not run is **not** backed up by OpsTend.

### After losing the VM or every machine

1. If every machine is lost, restore OpsTend first ([recovery](disaster-recovery.md)).
   Signing in to OpsTend does not need the Directory.
2. A lost machine is still listed, and one with its name cannot join. **Cluster and
   roles → Remove** it (the list of the Directory's copies stays), then add the new one.
   Do the same for the Directory's old VM before step 4 makes a new one of that name.
   Delete that VM too if it still exists: OpsTend makes no second Directory while the old
   address answers or the VM is there, even shut down.
3. **Settings → Storage → What is there**: **Bring back** the newest copy of *the
   Directory* with the whole state, and the newest data backup made after it. They go to
   one of your nodes; the Directory's VM is never given access to a storage location. Only
   copies a node holds now are offered.
4. **Run the Directory in its own VM**, choose the copy under **Start from**. It must have
   the same host name and the same address (FreeIPA holds it in its DNS zones); it starts
   with the image the copy was made with. A different name or address, or a server with
   another processor architecture, is refused before anything is created.

The newest data backup made after the whole copy is taken in by default (`ipa-restore
--data`), so that people deleted or locked since then do not come back; the preview names
both times. It is refused when another FreeIPA version made it, and while a newer one than
any node holds lies in a storage location only. OpsTend selects the restored Directory only
after that data is in.

To put back a data backup into a running Directory by hand, put a backup's `ipa-data/`
files back into the data volume as
`/var/lib/ipa/backup/<name>/`, owned like `/var/lib/ipa`, and run `podman exec -i
directory-ipa ipa-restore --data --online /var/lib/ipa/backup/<name>`. It reads the
Directory Manager password and then `yes` from standard input; with `--unattended` it
refuses to run without the password as an argument. FreeIPA keeps running. This was
tried in the lab: a person deleted after the backup was there again. The page then shows the VM, and **Show the administrator password**
shows the password of `admin` for the FreeIPA web interface. Only an administrator can do
that, in the web app and not with an API token, and every time is recorded in the audit
log.

## OpsTend's own account

OpsTend reads and changes the Directory with an account of its own. Under
**Applications → System services → Linux directory, DNS and certificates**, enter a
Directory administrator's name and password once and choose **Make OpsTend's account**.
OpsTend signs in with that login, makes the role `OpsTend` with the privileges *DNS
Administrators*, *Host Administrators*, *Host Enrollment*, *Group Administrators* and
*User Administrators*, makes the user `opstend` and gives it a password only OpsTend
knows. The administrator's login is used for this task only and kept nowhere. The
account's password is sealed with the cluster key like a Proxmox token, so OpsTend can
use it while OpenBao is down. OpsTend replaces it every 30 days by itself. The page then
shows the numbers of people, groups, DNS zones, hosts and certificates.

The account belongs to the Directory it was made in. After switching to another
Directory, make it again there. Making it again in the same Directory gives the account
a new password. A controller configuration with `username` and `password_file` still
takes precedence for reading.

## Nodes elsewhere

A node outside the local network (a VPS, the public entry) reaches only OpsTend through
the site VPN. When a Directory is selected, OpsTend runs the job **Let every node reach
the Directory**: the VPN hub lets those nodes through to the Directory's address on TCP
53, 88, 389, 443, 464 and 636 and UDP 53, 88 and 464, and nothing else, and the nodes
route that one address into the tunnel. The job follows the Directory: a new address
replaces the old one, and turning the Directory off removes it. A node that was down
gets its routes when it is back. The hub must itself reach the Directory's address, and
the Directory must accept requests from the hub's address.

## Names in the Directory's DNS

With OpsTend's account in place, the job **Update the names in the Directory's DNS**
gives every node, host and application with a port in the local network a name in the
Directory's zone, the domain of its host name: with `ipa01.ipa.home.arpa` that is
`node1.ipa.home.arpa` or `jellyfin.ipa.home.arpa`. Only private addresses
(10.0.0.0/8, 172.16.0.0/12, 192.168.0.0/16, 100.64.0.0/10) get a name; a name is the
thing's name in lowercase, letters with marks spelled in ASCII (`Öffentlicher Eingang`:
`oeffentlicher-eingang`, `Café`: `cafe`), other characters as dashes. The job reads every
record back.

OpsTend changes only the records it made itself and keeps a list of them in its store.
A name that already has records OpsTend did not make (the Directory's own names, a record
a person added) is left alone and shown as taken; so is a name two things of the fleet
want, such as a host and an application of the same name. Renaming or removing a thing
moves or removes its name with the next job. After switching to another Directory, the
names are made in the new zone and removed from the old one.

A live public entry whose name lies in the zone is kept by the same job and the same list
([publishing](publishing.md#a-name-in-the-directorys-zone)). For an entry published before
OpsTend did this, the job adds the record only where nothing answers for the name yet: no
record of any kind, no `*` record above it, and nothing of the fleet with that name.

## Nodes resolve the Directory's zone

The job **Let the nodes resolve the Directory's names** makes every node ask the
Directory for the names in its zone, and only those (`opstend resolver-apply`, run by
the agent as root):

- With systemd-resolved, a drop-in `/etc/systemd/resolved.conf.d/opstend-directory.conf`
  sets the Directory as server for the zone only (`Domains=~ipa.home.arpa`).
  systemd-resolved reads it as its own user: a directory the agent makes for it gets the
  permissions of the one above (not the agent's umask 0077), and a `resolved.conf.d` that
  only root can read (left by earlier versions) is opened the same way; the job's
  output lists it under `repaired`. The containers' drop-in directory is handled alike.
- Otherwise the Directory goes first in `/etc/resolv.conf`, inside a block marked
  `# OpsTend Directory`, with a one-second timeout; the servers the node had stay behind
  it, so other names still resolve when the Directory is down.
- A `/etc/resolv.conf` that another program links (NetworkManager, resolvconf,
  netconfig) is left alone, and the job says so.

Containers keep the servers the node had before the Directory. Podman's DNS
(aardvark-dns) forwards a name it does not know to the node's first server and passes on
its answer, and the Directory refuses every name outside its zone; without this, no
container on the node could resolve a public name. So, on a node without
systemd-resolved, the job also:

- gives every Podman network with DNS on the node the servers of `/etc/resolv.conf`
  outside OpsTend's block, in order, at most three (`podman network update --dns-add`,
  live, without restarting a container). Internal networks and an application's way to
  the Directory get them too: a network's servers only tell aardvark-dns, which runs on
  the host, where to forward. They open no way out of the network, and aardvark-dns
  forwards nothing for a container that is only on internal networks. Loopback
  addresses and IPv6 link-local addresses are not given to containers.
- writes `/etc/containers/containers.conf.d/50-opstend-directory-dns.conf`
  (`[containers]` `dns_servers = [...]`, mode 0644) for containers created later;
- keeps those servers for the node, so that the networks OpsTend creates there later
  get them too (`podman network create --dns`). The job's result shows them
  (`containers`: the servers and how many networks it changed).

What it added to which network is recorded in `/etc/opstend/directory-dns.json`; turning
the Directory off (or a server the node no longer has) drops exactly that, and the
drop-in goes. Running the job again changes nothing. Names of the Directory's zone are
not resolved inside containers: applications that use the Directory get its address as
a hosts entry (`--add-host`). A node whose `/etc/resolv.conf` has no server besides the
Directory has nothing to give: the job says that its containers cannot resolve public
names. With systemd-resolved nothing of this is needed, and nothing is written.

After setting it, the node looks up the Directory's own name. When that fails, the node
is put back as it was at once and the job waits for a person. The node then also asks the
Directory directly, and the job's error says which case it is: no answer reached the node
(its route through the VPN hub, or a firewall on the way), the Directory refused it (the
node's address is not among the Directory's clients), the Directory does not know the
name, or the Directory answers but the node's own resolver did not ask it. With
systemd-resolved the error also quotes its own answer for the name and its protocols (DNS
over TLS, DNSSEC); the job's output keeps where it sends names (global and per link). A
node elsewhere gets it
only once the VPN lets it reach the Directory's DNS over UDP and TCP. Turning the
Directory off takes the setting out of every node again.

## Hosts in the realm

For every Linux host that is a node's machine and already resolves the Directory's zone,
OpsTend proposes **Enroll {host} in the Directory**. The proposal waits for a person,
because it changes who can sign in on the host. The job:

1. asks the host for its own fully qualified name (`hostname -f`). A host without one is
   refused with that message; OpsTend never renames a machine, so a Proxmox VE server
   keeps its name.
2. makes the host entry through OpsTend's account, with a one-time password and without
   a DNS record (names come from the DNS job). A host the Directory knew before loses
   its old key first.
3. runs `opstend realm-apply` on the host through the agent: it installs the FreeIPA
   client from the system's packages when it is missing (Debian, Ubuntu, Fedora, RHEL
   and its rebuilds) and enrolls with `ipa-client-install --no-ntp --no-dns-sshfp
   --mkhomedir`. Time keeping stays as it is; people of the Directory get a home
   directory at their first login.
4. reads back a Kerberos ticket with the new host key. When that fails, the host leaves
   the realm again and the entry the job made is removed.

A host that is already in the Directory's realm is only checked and keeps its key; a
host in another realm is left alone. OpsTend never makes a host leave a realm it did not
join. When a host is removed from OpsTend, the job **Remove {host} from the Directory**
deletes its entry and key.

The one-time password reaches the host on stdin and is in no job, log or result.
FreeIPA's own `ipa-join` takes it as an argument, so local users of that host could see
it in the process list for the seconds of the enrollment; it is valid once, for this
host only, and only until the enrollment uses it.

## Changes and the sign-in

The sign-in service (identity) reads people and groups from the Directory at its own
times, every couple of hours. After a change made **through OpsTend** (a command of the
Directory's pages that succeeded), OpsTend has it read the Directory at once: the change
takes effect within seconds. Right after another change the next read waits, so that it
can take up to about a minute and a half; many changes in that time are read together. It
also waits while a job works on the sign-in application. Changes made directly in the
Directory still arrive only at the next regular read.

What this takes effect on:

- A new person can sign in, and a group can be used, right after the read.
- Taken out of a group: the next sign-in check for that group refuses. A session or token
  an application already holds lasts until it runs out.
- Locked: the person cannot sign in, and their sessions at the sign-in service are ended.
  Sessions and tokens that applications hold themselves may last until they run out.

## When the Directory does not answer

OpsTend looks at the selected Directory every few minutes. Once it has not answered
three times in a row, the incident **The Directory does not answer** opens with the
time it stopped. Sign-ins with Directory accounts, names in its zone and joining hosts
may fail meanwhile; signing in to OpsTend itself does not depend on it, and nodes still
resolve other names. The incident closes by itself when the Directory answers again.
`/api/directory` shows the same time as `unavailable_since`.

Zorec reads the Directory with the tool `directory_overview`: whether it answers, its
counts, the names OpsTend keeps in its zone, the nodes that ask it for names and the
hosts enrolled in its realm. It never sees a password.

## Switching providers

To change providers, use **Connect external FreeIPA** and provide its independently
verified CA. Zorec or a program can prepare the change; whoever approves it then confirms
that they compared the CA fingerprint. The original managed realm remains on its host. Clients and identities
continue to belong to the realm in which they were enrolled.
