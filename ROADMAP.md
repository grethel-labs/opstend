# Roadmap

This file is the single place for status and plans. It says what is built, how it is
verified, and what comes next. "Verified" means tested against the real thing;
"contract-tested" means tested against recorded API or command output. **"Done" means it
runs on real systems.** What works only in the demo is not done.

Every item serves one of the ideas in [What OpsTend is](docs/concept.md).

## Status by idea

<!-- generated:status (scripts/docs_reference.py) -->

| Idea | Today | What is missing |
| --- | --- | --- |
| [One fleet, across sites](docs/concept.md#fleet) | ✅ works | UniFi is connected through the configuration file and tested only against recorded data. Linux is the only managed operating system; Windows and macOS machines are not managed. Rights per site (who may operate which location). Removing a machine from the fleet and revoking its certificate. A retired machine stays listed as down. |
| [Servers and applications maintain themselves](docs/concept.md#self-maintenance) | 🟡 partly | Updating applications to new versions (test in a sandbox, switch, roll back). Scheduled backups of applications with restore tests. Today only a manual backup of a Proxmox guest exists. Starting an application elsewhere when its host dies. Rebooting hosts and withdrawing public access automatically. |
| [Any software, through adapters built with AI](docs/concept.md#adapters) | 🟠 early stage | AI that builds the adapter for any software – reading its documentation, writing the adapter and improving it in the sandbox until the checks pass. Adapters that also carry updates, backup and restore, control actions and adaptations. Backup paths are recorded but not yet used. |
| [Sealed environments – a break-in stays inside](docs/concept.md#isolation) | ✅ works | VMs and containers you create yourself in Proxmox or libvirt use your networks as you configured them. A kernel flaw that breaks out of a container also breaks this boundary; run software you do not trust at all in a VM. |
| [You stay in control, with or without AI](docs/concept.md#control) | ✅ works | Passkeys or a second factor for signing in. Notifications on the phone for incidents and pending decisions. |

**Only in the demo so far** (real systems refuse these in the preview):

- `backup.run` – run a scheduled backup
- `deploy.apply` – deploy an analyzed repository directly (use the application catalog)
- `host.bridge_vlan_aware` – make a Linux bridge VLAN-aware
- `host.reboot` – reboot a host
- `publication.withdraw` – withdraw public access
- `unifi.firewall_block` – add a UniFi firewall rule
- `unifi.port_vlans` – change the VLANs of a UniFi port

<!-- /generated:status -->

## Next, in this order

1. **Adapters built with AI** (the central idea, today only at its beginning): from a
   project's documentation and container files, a model writes the adapter; the sandbox
   runs its checks; the model improves it from the results until they pass; a person
   approves it. The adapter format grows by **updates** (where new versions come from),
   **backup and restore** (what, how, and how to check a restore) and **control actions**.
2. **Application life cycle** using those fields: new versions tested in a sandbox, switched
   over, rolled back when checks fail; scheduled backups with restore tests.
3. **Retire machines:** remove a node from the fleet, revoke its certificate (it must not
   reach the cluster port again) and move its applications first.
4. **Resilience:** start applications on another host from their backup when a host dies;
   memory-free moves of applications with paths between them.
5. **Acceptance on real hardware:** Proxmox 9, two Linux servers (amd64, arm64), a UniFi
   gateway, switch and access point; record every action's result here.
6. **UniFi** in the web app, then live port VLANs and firewall rules; public access
   (publications) as jobs, so exposed vulnerable services can be withdrawn automatically.
7. **Fleet comfort:** passkeys or a second factor, rights per site, phone notifications,
   QDevice and ZFS replication for Proxmox, adoption by pairing code.
8. **Catalog:** Mosquitto needs a user name and password setting; today it refuses all
   clients unless anonymous access is allowed.

## Built

| Area | State | Verification |
| --- | --- | --- |
| Job engine (preview, approval, fencing, readback, rollback), audit chain, policy | done | unit tests |
| Raft control state, placement, voter changes, learners, join tokens, mTLS | done | unit tests + **three real processes**: join, replication, leader failure and re-election (`pytest -m cluster`) |
| Coordinated rollout planner and runner | done | unit tests |
| OpsTend self-update (Sigstore, atomic switch, health gate, rollback) | done | unit tests; first real run with the first signed release |
| Proxmox adapter | done | contract-tested |
| Linux adapter (apt, dnf, zypper, apk, pacman; systemd, OpenRC; Podman, libvirt) | done | contract-tested; installer runs on 6 distributions × amd64/arm64 in CI and on armv7, ppc64le, s390x, riscv64, 386 under QEMU |
| UniFi adapter | done | contract-tested |
| Network graph, insights, path explanation, excaliplant topology | done | unit + browser tests |
| Security scans (Trivy/OSV, KEV, EPSS, exposure, hardening) | done | unit tests |
| Self-management: reconciler, policy, budgets | done | unit + API tests. **Correction:** until 2026-11-29 this row said "done" while applications were checked only in the demo, and quarantine and backup triggers had no live action |
| Application health checks and self-repair | done | unit tests; **live**: a stopped, a frozen and a deleted container each repaired without anyone, working again after 100–114 s |
| Workload isolation (host firewall, allowlist proxy, explicit LAN access) | done | unit tests; **live**: from containers the host, other nodes and the Proxmox API are unreachable; firewall set before containers after a reboot. **Correction:** before 2026-11-29 containers could reach their host and the LAN, and the allowlist proxy ran out of memory |
| Drafting from a repository (rule-based analyzer, validator, hardened Podman) | partly | unit + browser tests; no model writes adapters yet |
| Zorec (rules, Claude, local models) | done | unit + browser tests (rules); model providers contract-only |
| Web app (PWA, de/en, light/dark, phone) | done | 23 browser tests (desktop and phone) |
| Release pipeline (versioning, Sigstore, provenance, multi-arch install tests) | done | installs on armv7, ppc64le, s390x, riscv64 under QEMU passed. **Correction:** 386 failed on every release up to 0.7.1 (no standalone Python for it); since then the installer uses the distribution's Python there, tested in a 32-bit container |
| Applications: catalog, sandboxes, drafted adapters, isolated networks, devices | done | unit + browser tests; **live**: whoami, Uptime Kuma, Mosquitto on the lab cluster – reachable on the LAN, no internet from their network, unprivileged host UIDs, back after reboot |
| Consoles (host, container) with `@zorec`, VM screens (noVNC) | done | browser tests (demo); **live** across nodes and with Proxmox VNC |
| Zorec AI settings, permissions, model search, large context, UI actions | done | unit + browser tests; **live** with Qwen3.6-35B-A3B and Gemma 4 26B |
| Lab cluster (3 Debian 13 VMs on Proxmox, installed with `install.sh`) | running | found and fixed: split cluster after a crash during join, election storms, agent socket permissions, container user namespaces, read-your-writes |
| Adding hosts in the web app (network search, one-time login, join command) | done | unit + browser tests; **live**: Linux hosts and three Proxmox VE 9.3 nodes (one root login each) |
| Site VPN for external hosts (WireGuard hub with virtual address, move, failover) | done | unit tests; **live** behind a NAT lab router: planned move 0.6–0.8 s without tunnel traffic (4 of 4), failover after a hard stop of the hub's VM 86 s |
| Proxmox HA clusters (join nodes, per-guest HA with checks) | done | contract + browser tests; **live** on nested PVE 9.3: cluster formed from the app, HA guest restarted on another node about 2 minutes after its node was killed |
| Moving applications between hosts (pre-copy, short stop, rollback, fixed address) | done | unit tests incl. two agents over sockets; **live**: Uptime Kuma with 150 MB data, checksum identical, 5 s unreachable on its fixed address, address restored after reboot; rollback seen on a real failure |

### Lab reference (verified on 2026-11-28)

| Item | Result |
| --- | --- |
| Model server | Strix Halo (Radeon 8060S, 128 GB unified memory), llama.cpp b12835 on Vulkan/RADV |
| Qwen3.6-35B-A3B (UD-Q4_K_XL, MTP) | 70–95 tokens/s generation, ~1,300 tokens/s prompt processing at 20K tokens, 256K context; passes all model-search checks |
| Gemma 4 26B-A4B (Ollama, ROCm) | passes the checks at 32K context; slower and not reliable beyond its window |
| Zorec answer (fleet question, 131K window) | 6–8 s including page navigation and a diagram |

## Archived

The previous implementation (Steward/RC1) is kept at tag `archive/rc1-steward`.
