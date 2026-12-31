# Design: OpsTend runs the Directory in its own VM

Part 8 of [the Directory design](design-directory.md). Owner's decision on 2026-12-13:
OpsTend runs the Directory in a VM of its own, not as a container with a security exception.

## Why

Today the Directory (FreeIPA) only works when someone has staged a deployment by hand,
as the lab's Directory was staged on the lab server. A fleet without that has to bring its own FreeIPA.
Part 8 lets a person get a Directory from OpsTend with one job. Everything parts 1–7
built then works with it from the start, without anyone typing an administrator password:
- reach
- account
- DNS names
- split DNS
- enrollment
- people
- incident

## Goals and non-goals

- One job, **Run the Directory in its own VM**, asked for on System services. It asks a
  person before it starts.
- FreeIPA runs as the Directory project's pinned container image, inside the VM. That is
  how the hand-staged Directory runs today, and it follows the owner's rule that services run as their own
  containers.
- The VM becomes an OpsTend node that does not vote and runs no applications. OpsTend
  then updates, watches and backs it up like any other node.
- OpsTend makes the administrator and Directory Manager passwords itself and keeps them
  sealed. It makes its own account right away. A person can have the administrator
  password shown once, for FreeIPA's own interface.
- Nightly backup of the Directory (moved here from part 7).
- Not in scope:
  - Replicas.
  - Moving the hand-staged Directory into the new VM: it keeps running as it is.
  - Proxmox systems that are not also OpsTend nodes. Those need OpsTend on the Proxmox
    host first, which on-node adoption already offers.

## Approaches

- (a) **Chosen.** The Proxmox host's own agent creates the VM with `qm`, as a root
  command. Advantages:
  - It needs no new privilege for OpsTend's Proxmox token.
  - It can hand cloud-init a host key that OpsTend made, so the VM's SSH key is pinned
    from its first boot.
- (b) Through the Proxmox API with OpsTend's token. Disadvantages:
  - It needs `Datastore.AllocateTemplate` and guest-agent file reads. The token cannot
    widen its own role, so existing fleets would need a root login again.
  - The host key would have to be read through the guest agent, which Rocky blocks by
    default.
- (c) The Directory project's own `bin/service apply`. Rejected: it brings Ansible and
  OpenTofu into OpsTend for one service.

## How it works

### 8a: the VM

Root command `opstend directory-vm` on a Proxmox host that is an OpsTend node. It reads
JSON from stdin, with `action` set to `create`, `status` or `remove`:

1. **Image.** It downloads the pinned Rocky Linux 9 GenericCloud image into the host's
   `import` storage and checks its SHA-256 before it uses the image.
2. **VM.** It runs `qm create` with:
   - the next free VM id from 9300 upwards;
   - 2 cores, 6 GiB memory and a 32 GiB disk, with `import-from` the image;
   - `agent: 1` and `onboot: 1`;
   - the bridge, address, prefix and gateway the person chose (defaults are the bridge
     and gateway of the Proxmox host's own address).
3. **Cloud-init.** A user-data snippet (`snippets` storage, mode 0600) holds:
   - the host name;
   - a user `opstend-setup` with passwordless sudo and a one-off public key;
   - the SSH host key OpsTend made;
   - `ssh_deletekeys: false`;
   - a last command that disables cloud-init, so a later change of the VM's
     configuration never replaces the host key.

   After the first boot the snippet is removed and `cicustom` is cleared.
4. **Join.** OpsTend adds the VM as a node through the usual SSH installer
   (`onboarding.linux`), with the pinned host key and the one-off key. Labels:
   `voter: no` and `role: directory`. Placement puts no applications there. After the
   join, the one-off key is removed from the VM. The node's web app listens only on
   `127.0.0.1:18443`: FreeIPA needs 8443 (its certificate authority), and nobody outside
   needs the web app of a node without a vote.

`remove` exists only for the job's own undo. It stops and destroys a VM that this job
created and that holds no realm yet.

### 8b: FreeIPA in the VM

Root command `opstend directory-serve` on the Directory VM, with `action` set to
`install` or `status`:

- It prepares Podman with the existing `hostprep`.
- It writes a Quadlet `directory-ipa.container`:
  - the pinned image `ghcr.io/grethel-labs/directory-freeipa@sha256:…`, the Directory
    project's unchanged copy of FreeIPA's own (the registry it comes from removes old
    ones). An installed Directory keeps the image it has;
  - host network, `--systemd=always`, a read-only root and a data volume;
  - `AddHost` pins the host name to the VM's address: by itself the name would also
    resolve to the link-local IPv6 address, which `ipa-server-install` refuses (found
    in the lab).
- The administrator and Directory Manager passwords come over stdin and go into Podman
  secrets. They never appear in arguments or logs.
- First start: `ipa-server-install --unattended --setup-dns`, with forwarders set to
  the VM's resolvers and the realm and domain the person chose (defaults
  `ipa.home.arpa`, host `ipa01.ipa.home.arpa`).
- The VM's firewall opens the Directory's ports (HTTPS, LDAP/LDAPS, Kerberos, kpasswd,
  DNS over TCP and UDP) to the fleet's networks only.
- It waits until `ipactl status` is healthy, then prints the CA certificate.

The job then pins that CA, which came over the agent's own channel and not from a first
contact. It selects the Directory (`connect_managed`) and makes OpsTend's own account
with the administrator password in memory (part 2's code). Both passwords stay sealed as
`directory-admin` and `directory-manager` (owner `integration/directory`). **Show the
administrator password** on System services reveals the first one once per request and
is audited.

### 8c: nightly backup

Built as: `directory-serve backup` moves the result of `ipa-backup --data --online` into
the volume `opstend-directory-realm-backup` (newest only, always `ipa-data/`), and the job
copies that volume with the applications' backup machinery (`backup-store` begin/commit,
`pull_volume`) as the backups of `directory-realm`. A full offline backup and a restore
job are not built yet; restoring is documented in docs/managed-directory.md.

Job `directory.backup`, proposed nightly by self-management. The VM's agent runs
`opstend directory-backup`. It runs `ipa-backup --data --online` inside the container,
so there is no outage, and packs the result. The archive goes into OpsTend's backup
storage like an application's backup, encrypted with the fleet's backup key. The last 7
backups are kept. A full offline backup (`ipa-backup` without `--online`) is offered as
a job a person starts, because it stops FreeIPA for a few minutes.

## Testing

- Unit tests for every root command (command lines, snippet content, refusals) and for
  the jobs.
- Lab: a throwaway OpsTend on the lab server, with VM ids of a range of their own for the Directory VM. The
  whole chain runs, from creating the VM to OpsTend's account, a DNS name and a backup.
- Live on the owner's fleet only after the lab run.

## Calls made by the builder

- VM ids start at 9300, so they do not mix with the lab's range and the
  hand-made Directory.
- The VM uses Rocky Linux 9, as the Directory project does. The image digest is pinned
  in OpsTend and updated with the Directory project's pin.
- The Directory VM is a node without a vote, so losing it never costs the cluster its
  quorum.
