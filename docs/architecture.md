# Architecture

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="diagrams/architecture-dark.svg" />
  <img src="diagrams/architecture-light.svg" alt="OpsTend architecture: web app and automation run unprivileged; a small root agent runs allowlisted commands; state is replicated with Raft over mutual TLS" width="760" />
</picture>

- **Unprivileged service, tiny root agent.** The web app, API and automation run as `opstend`; a root agent on a local socket runs only allowlisted commands.
- **One replicated state.** Raft over mutual TLS; secrets encrypted with a cluster key that joining nodes receive sealed to their own key.
- **Every change is a job.** Preview with a fingerprint, approval or policy, leader-fenced execution, readback, rollback and a hash-chained audit trail.

Security in detail: [Security](security.md).
What is verified: [ROADMAP.md](https://github.com/grethel-labs/opstend/blob/main/ROADMAP.md).

Where the code itself is going (layers, contracts, stages): [the inner
architecture](design-code-architecture.md). Its rules are checked by
`tests/test_architecture.py`.

## One node

Each machine runs two processes:

| Process | User | Purpose |
| --- | --- | --- |
| `opstend serve` | `opstend` | Web app, API, Raft, job engine, self-management, collectors, Zorec |
| `opstend agent` | root | Runs allowlisted commands for `opstend serve` over `/run/opstend/agent.sock`; no network |

Hosts that are not OpsTend nodes are managed over their APIs (Proxmox) or SSH with a
pinned host key (Linux); network devices are read through network sources.

## State and jobs

- **Replicated state** (`core/store.py`): a versioned document store on SQLite. Every
  member of the consensus keeps a full copy; managed nodes get only a view
  (`cluster/views.py`). Writes are Raft log entries; followers and managed nodes forward writes to
  the leader over mutual TLS.
- **Jobs** (`core/jobs.py`): every change. Preview with a fingerprint of what each step
  does (its parameters) and the facts it depends on (an application's host, whether it is
  stopped) → approval (person or policy), refused when either changed since → run on the
  leader, fenced by the Raft term → readback → rollback of completed steps on failure.
  All transitions go to the hash-chained audit log (`core/audit.py`).
- **Policy** (`core/policy.py`): autonomy per category (report, propose, do it),
  budgets and cooldowns per target, maintenance windows in local time, kill switch.

## Cluster

- **Raft** (`cluster/consensus.py`): leader election, log replication, snapshots,
  single-member voter changes, non-voting learners. A node asks before it calls an
  election, and no voter that hears a leader with a majority agrees: a node that moved
  or has a broken link leaves the others as they are. Whoever answers for a node has to
  show that node's certificate, whatever the address leads to.
- **Votes** (`cluster/quorum.py`): in an even voter set the voter that got its vote
  last has half a vote, so a split never ties; a group decides with more than half of
  the weight. Every change of voters, or of who has the half vote, is checked so that
  the groups that decide before and after it always share a voter.
- **Placement** (`cluster/placement.py`): 1, 2 (the newer with half a vote), 3 or 5
  voters spread across sites;
  web (2), collector and discovery (one per site), scanner, backup and Zorec
  (prefers GPU) on the nodes with room. Existing placements stay where possible.
- **Membership** (`runtime.py`): heartbeats; nodes silent for 30 s are suspect,
  for 90 s down, counted from no earlier than the start of the current leader's term;
  roles move and the voter set follows the plan one member at a time.
- **Enrollment** (`cluster/enrollment.py`, `cluster/node.py`): the first node
  creates the cluster CA. A join token carries the CA fingerprint, a one-time secret
  and the issuer's address. The joining node pins the CA, pins every request to the
  issuer's web certificate once the CA has signed for it, proves the token with an
  HMAC over its certificate request and accepts only a certificate for its own key.
- **Discovery** (`cluster/discovery.py`): beacons from new agents and scans of
  configured private subnets for Proxmox, UniFi consoles and SSH.
- **Rollouts** (`cluster/rollout.py`): waves with canary, dependency order (leaves
  before core devices), quorum safety and a health gate; failures pause and roll back.

## Moving services

The **VPN hub** (`vpn/manager.py`) and **applications** (`workloads/move.py`) move as jobs.
Both prepare the new host first, switch in one short step and go back on failure. A
replicated, expiring marker keeps the VPN's own repair loop out of a running move.
Application data travels directly between the two nodes (`/cluster/volume/*`), as a tar
stream with container user IDs, translated into the target's user namespace.

## Runtime backends

Everything the controller does with an application's units goes through one interface,
`Backend` in `workloads/backends`: create and remove them from a plan, start (its
outbound proxy first), stop, restart and change their restart policy, read their state
and logs, check ports and run health checks from inside the application's network, run
one-off commands, open consoles, and look at secrets, volumes, user ID mappings and image
digests. `backend_for(workload, host)` picks the backend. There are four: Podman, Proxmox
containers, Proxmox VMs and libvirt VMs.

Podman (`backends/podman.py`) is the default. It owns every Podman argument list for
applications, and `plan.py` builds its create and remove plans. A test
(`tests/test_backend_boundary.py`) keeps new Podman argument lists out of the other modules.

With Podman, the agent also looks at the bridge of each application network in its round
(`workloads/forwarding.py`): a network that leads outside has to forward, an internal one
must not. Where the kernel says otherwise, the agent logs what it found and sets the value
right, at most three times an hour per network. Where it is not clear what would be right,
or this computer forwards nothing at all, it only logs it.

`proxmox_lxc` runs each service of an application as a Proxmox container made from its OCI
image. The controller sends the plan to the root command `opstend lxc-guest` on the server
(`proxmox/lxc_guest.py`), and the firewall rules of the containers are set through the
Proxmox API.

The two VM backends (`Kind.VM`) are `proxmox_vm` (Proxmox QEMU) and `libvirt_vm`
(libvirt/KVM on a plain Linux host; a host without KVM offers containers only). An application of a VM runtime has
a guest of its own: a Debian 13 VM from a pinned cloud image (checked against the checksum
Debian publishes; a mismatch is refused), small by default and adjustable, with the
application's data on a second disk so that snapshots and backups hold it. cloud-init
installs the guest agent and Podman, and the guest joins the fleet as a managed node
without a vote. The application's containers then run inside it through the Podman backend
of that node, so a VM backend is that backend plus making, running, backing up and
removing the guest (`workloads/backends/vm.py`). Proxmox is reached through its API; the
two things the API cannot do for a token (import the image into a VM, write the cloud-init
snippet) are the fixed root command `opstend guest-vm`, which only touches VMs it made
(`libvirt-vm` is its counterpart for libvirt). Root-side preparation on a host
(`hostprep`, `isolation`, `ingress`, `transfer` of volumes) is still Podman's alone.

### Moving between runtimes

`workloads/relocate.py` moves an application from one backend to another; the jobs are in
`relocate_job.py` (`workload.relocate`, `relocate_back`, `relocate_clean`, all of the
category that waits for a person). The new units are made stopped, the volumes are copied
with the volume export/import of `transfer.py` (a Proxmox container's volume is addressed
as `lxc:<id>/<volume>` and read through `pct mount`), the old units stop for the last
pass, the address moves, and the new units start and must pass the health check (which
waits and retries). The old copy stays stopped for the hold time. The way back copies back
what was written meanwhile, starts and checks the old copy, notes it, and only then takes the
new place away; a failure or an ended job before that note leaves the application in the new
place. An old copy is deleted only once the new place is seen to hold the data. For a guest (container or VM) the host's published ports
become a forwarder container in the guest (`guest_forward.py`, its own non-isolated
network), which also gives the public entry its way in (`manager.forward_ports`). A VM
target is made first (`Target.prepare`: the guest joins as a host without a vote) and is
the new side from then on. `relocate_offers.py` only proposes; `onboarding/guests.py`
adopts existing Proxmox guests as managed nodes without a vote.

A change that no job works on any more (the leader changed, or OpsTend restarted) is
settled by the next leader (`runtime_resume.py`), once nothing of the earlier job acts.
Before the new units had started, they go and the old ones start. Where the new units had
run for up to ten minutes, they are stopped, their data stays until “Clean up”, and the old
ones start with theirs. Nothing starts before the other copy is seen to be stopped. Where
that cannot be seen, the new copy ran longer, or the change was noted by an earlier version,
a person chooses the place under Jobs and log. Until then nothing of the application is
started by hand, and it is not moved to another computer when its own is gone.

## Integrations

| Adapter | Reads | Acts |
| --- | --- | --- |
| Proxmox VE (REST, API token) | nodes, storage, guests, NICs/VLANs, snapshots, bridges, apt updates | power, snapshots, vzdump backup, clone, migrate, console link |
| Linux (agent or SSH) | OS, arch, package manager, init, bridges, Podman, libvirt, updates, installed packages | power, libvirt snapshots, restic backups, clone, live migration, package upgrades |
| Network sources (below) | devices, ports, LLDP, clients, networks and VLANs, firewall rules, port forwards, DHCP leases, each as far as the source can | what each source declares |

## Network sources

`network/sources/__init__.py` holds the contract every network source keeps: an id, a
type, a name and a site; the parts it `reads` and the `actions` it can carry out; a
`snapshot()` that returns devices, networks, clients, leases, firewall rules, port
forwards and the parts it could not read; `act()` and `undo()` for the declared actions
only; errors as one of five problems. The kinds: UniFi (`adapters/unifi.py`), SNMP,
OPNsense, OpenWrt and MikroTik (`network/sources/`), and Linux routers
(`network/router.py`). `network/sources/registry.py` lists the kinds that can be added,
with their fields, and builds a source from the configuration file or from what was added
in the web app (kind `network_source` in the store, secrets sealed).

On the leader, `network/modules.py` reads every source at once, keeps the last answer of
one that fails, and `network/sources/merge.py` joins the reports by MAC address, LLDP
chassis id, address and subnet, with controllers before routers before SNMP. The result
replaces devices, networks, clients, firewall rules and port forwards in the store; what
each source last did is kept in the store for every node to show. A `network.*` job goes
to a source of the device that declares the action (`actions.LiveBackend.source_for`).

## Network model

`network/graph.py` joins all of the above by MAC address, LLDP and uplink data into one
graph. `network/analysis.py` checks it (VLAN not carried, bridge not VLAN-aware, slow
or faulty links, PoE budget, voters behind one switch, duplicate IPs, wrong subnet,
weak Wi-Fi, open segmentation) and `network/graph.explain` follows a path through
VLANs and the gateway firewall. `network/plantuml.py` turns the graph into PlantUML
with `@hook` and `@tooltip` directives; the browser renders it with excaliplant.

## Zorec

`zorec/assistant.py` answers from a bounded snapshot of the fleet. Without a model it
uses rules for the common questions. With Claude (Anthropic SDK) or a local model
server it answers freely; suggested changes are validated against the action registry
and become job previews.
`zorec/agent.py` is the loop for models that can use tools: they look things up
themselves, on the server, over OpsTend's MCP tools.
