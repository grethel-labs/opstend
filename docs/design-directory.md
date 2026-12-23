# Design: the Directory as a working part of the fleet

Status: design, 2026-12-12. Owner request: "Setze alles um und sorge dafür, dass das
Directory perfekt mit allen anderen OpsTend-Systemen zusammenspielt."

## Why

Today OpsTend only proves that the selected FreeIPA is the real one (private address,
hostname, pinned CA) and links to its web interface. Nothing in the fleet uses it:
nodes ask public resolvers, an external node (the public entry) cannot reach it, no
fleet name exists in its DNS, hosts are not enrolled, and the System services page shows
no numbers because OpsTend has no account there. The Directory is meant to be the
fleet's place for Linux identities, private DNS and private certificates; it has to be
fed and used by OpsTend the way OpenBao and the vulnerability data service are.

## Goals

1. Every node of the fleet reaches the Directory: local nodes through the local network,
   external nodes through the site VPN, limited to the Directory's own ports.
2. OpsTend has its own scoped account in the Directory, made once from an administrator
   login that is used only for that and kept nowhere. Its password is OpsTend access data
   (sealed with the cluster key, like Proxmox tokens), so DNS and enrollment keep working
   while OpenBao is down.
3. The Directory's DNS knows the fleet: nodes, hosts and applications with a LAN address
   get names in the realm's zone; OpsTend adds, changes and removes only the records it
   made itself, as jobs with a preview and a readback.
4. Nodes resolve the realm's zone through the Directory without depending on it for any
   other name (split DNS where the host's resolver supports it).
5. Linux hosts are enrolled in the realm as jobs and leave it when they are removed.
6. People and groups of the Directory are managed from OpsTend as jobs.
7. The Directory is backed up with the fleet, watched (incident when it does not answer),
   and Zorec can answer questions about it.
8. OpsTend sets the Directory up by itself (decision on how is the owner's, see below).

## Non-goals

- Signing in to OpsTend with Directory accounts. That is the identity slot (authentik or
  OIDC); the Directory feeds it through LDAPS later.
- Replacing OpsTend's own cluster CA or its emergency sign-in. Both stay independent.
- Public DNS. Published applications keep their public names at the entry.

## Anti-goals (failure even if it works)

- A node that cannot resolve public names because the Directory is down.
- OpsTend deleting or changing a DNS record, host or account it did not make.
- An administrator password of the Directory stored anywhere, logged or sent to Zorec.
- External nodes that can reach more of the local network than the Directory's ports.

## Approaches considered

**Reachability.** (a) Give external nodes access to the whole local network: too wide,
breaks the "private by default" rule. (b) Extend the hub's existing *passages* (single
ports a restricted peer may reach) with UDP and a fixed set of Directory ports, and add
the Directory's address to the external node's WireGuard routes. **Chosen: (b)**; it is
the same mechanism the public entry already uses.

**Names on nodes.** (a) Point every node's resolver at the Directory: everything breaks
when it is down. (b) Split DNS: only the realm's zone goes to the Directory.
(c) Only `/etc/hosts` entries for the Directory itself. **Chosen: (b)** with systemd-resolved;
on hosts without it, the Directory is put first in `/etc/resolv.conf` with a one-second
timeout and the former servers behind it, so public names still resolve when it is down.
The setting is selectable per fleet (zone only / off).

**Account.** (a) Use the administrator account: far too much power. (b) A password file
on each controller (what exists today): manual, and not on new controllers. (c) A
one-time task, like the Proxmox token: the administrator login lives in memory only for
the task that makes a role `OpsTend` with the needed privileges and a user `opstend`.
**Chosen: (c)**; (b) stays possible.

**Running the Directory.** FreeIPA needs capabilities OpsTend's container floor drops
(it changes users and runs systemd and Kerberos). (a) OpsTend creates and runs a
dedicated VM, as the lab's Directory is run by hand today. (b) A narrow exception in the
container floor for the signed Directory image. **Open: the owner decides.** Parts 1–7
work with either, and with a FreeIPA of your own.

## Design

### Part 1: reachability

- `vpn.system.Passage` gets `protocol` (`tcp` default, or `udp`); the hub's nft rule
  uses it. Older nodes read passages without the field as TCP.
- `directory.passages(rt)` returns, for every restricted peer that belongs to a node, the
  Directory address on TCP 53, 88, 389, 443, 464, 636 and UDP 53, 88, 464. The VPN
  manager adds them to the hub's passages and the Directory's `/32` to that peer's
  allowed IPs on the external node.
- The hub must route to the Directory. When it cannot (probe from the hub node), the
  page says so with what to do.

### Part 2: OpsTend's account

- `POST /api/directory/account` starts an in-memory task with an administrator name and
  password. It logs in, makes (or finds) role `OpsTend` with the privileges *DNS
  Administrators*, *Host Administrators*, *Host Enrollment*, *Group Administrators* and
  *User Administrators*, makes user `opstend` with a random password, gives it the role,
  logs in as it to replace the one-time password, and seals the password as secret
  `directory-account` of owner `integration/directory`. Then it logs out and forgets the
  administrator login.
- `freeipa.FreeIPA` signs in with that account when no `username`/`password_file` is
  configured. The counts on System services then show.
- The account's password is replaced every 30 days by OpsTend itself (job of category
  `system`).

### Part 3: names in the Directory's DNS

- Zone: the realm's DNS domain (`realm.lower()`, checked with `dnszone_show`).
- Wanted records: each node `<name>` → its address; each host `<name>` → its address;
  each production application with a LAN port → the address its ports are bound to.
  Names are lowercased DNS labels; a name that is not a valid label, or that two things
  want, is left out and reported.
- OpsTend keeps the records it made under `directory/records` (replicated). It never
  touches a record it did not make; a name already taken by someone else is reported.
- A reconciler proposal (category `system`) creates the job *Update the Directory's DNS
  names*, whose preview lists each record added, changed or removed, whose readback
  reads every record back, and whose rollback restores the previous values.

### Part 4: names on nodes

- Root command `opstend resolver-apply` (JSON on stdin: `zone`, `servers`, `mode`).
  With systemd-resolved it writes `/etc/systemd/resolved.conf.d/opstend-directory.conf`
  (`DNS=` and `Domains=~zone`) and restarts resolved. Without it, it rewrites
  `/etc/resolv.conf` only inside a marked block and keeps the former servers after the
  Directory. `mode: off` removes exactly what it wrote. It never follows symlinks.
  Containers keep the former servers: Podman's DNS asks only the first server and passes
  on the Directory's refusal of every other name. Every Podman network with DNS gets them
  as upstream (`podman network update --dns-add`), a containers.conf drop-in gives them
  to containers created later, and the leader keeps them per node for the networks it
  creates there later (`--dns`).
- The leader applies it to each node through its agent when the Directory, its zone or the
  mode change, and checks with a lookup of the Directory's own name.

### Part 5: hosts in the realm

- Job *Enroll {host} in the Directory* per Linux host: OpsTend makes the host entry with
  a one-time password through its account, then runs `ipa-client-install` on the host
  through the agent with the password passed on stdin (never as an argument), the
  Directory's CA file and fixed server. Readback: the host's keytab works (`kinit -k`).
  Removing a host from OpsTend proposes *Remove {host} from the Directory*.
- Agent commands are new allowlist entries with tests that refuse dangerous variants.

### Part 6: people and groups

- The Directory page in OpsTend lists users and groups (from the account), and offers
  *Add person*, *Lock*, *Unlock*, *Add to group*, *Remove from group* as jobs. A new
  person's first password is shown once to the person who made it.

### Part 7: operations

- Backups: moved to part 8. The Directory's own backup (`ipa-backup`, run by the
  Directory project's `bin/service backup`) needs root inside the Directory's guest and
  takes IPA offline briefly; OpsTend can run it as a nightly job only once it runs the
  Directory itself. Until then the Directory project's own backup to off-host Restic
  storage stays in charge (`docs/adr/0003-directory-recovery.md` there).
- Watch: the observation loop raises an incident after three failed observations and
  clears it when the Directory answers again.
- Zorec: a read-only tool `directory_overview` (state, counts, records OpsTend keeps).

### Part 8: OpsTend runs the Directory

Waits for the owner's decision (VM or container exception).

It includes the nightly Directory backup as a job (see part 7).

## Order and testing

Parts 1+2 first (one PR), then 3+4, then 5, 6, 7. Each part is tested on throwaway lab
VMs (a range of their own) with a real FreeIPA before it is merged, and then on the owner's
cluster (the lab server and the public server) once no other agent uses it.

## Calls made by the builder

- The account's password counts as OpsTend access data (`integration/directory`),
  because DNS and host enrollment must keep working while OpenBao is down.
- Split DNS is the default; "off" is the only other choice. "All names through the
  Directory" is not offered on hosts with systemd-resolved.
- Records for applications use the application's name, not the adapter's.
