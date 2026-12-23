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
| [One fleet, across sites](docs/concept.md#fleet) | ✅ works | OPNsense, OpenWrt, MikroTik and SNMP were tested on virtual machines, not on hardware switches, firewalls or access points; UniFi inventory via both APIs ran on a real console; UniFi write actions have not been verified on hardware. For now OpsTend manages Linux only. Windows and macOS machines are not managed; they are for operating OpsTend in the browser. Rights per site (who may operate which location). SNMP, OPNsense, OpenWrt and MikroTik only read; changes go through UniFi and Linux routers. |
| [Servers and applications maintain themselves](docs/concept.md#self-maintenance) | 🟡 partly | Hosts without managed Proxmox, Snapper or the supported ZFSBootMenu layout have no way back. A ZFSBootMenu host whose agent stays unreachable needs recovery from its console. Physical hardware is still unverified. Storage locations (several backup targets of the kinds S3, SFTP, WebDAV, rclone, Internxt and restic REST server, each with a way to recover from it) ran on lab machines on 13 December 2026 with SFTP, WebDAV, an rclone remote and a restic REST server, including recovery on a new machine. Internxt has not been tried with a real account yet and needs an Internxt plan that allows rclone. On Arch Linux ARM, packages that only it builds (its kernels, board and own-repository packages) have no vulnerability data: they are listed as not covered and their updates are not told apart. Advisories still require an exact version from the image or its verified GitHub revision. Publishing an application through an entry node runs on a real fleet with certificates from Let's Encrypt and public DNS; a router that forwards ports 80 and 443 to an entry at home has not been tried. Publishing a virtual machine, a host or a private address, and forwarding TCP and UDP ports from the entry, are tested with stand-ins only, not yet on real hosts. The checks of Proxmox VE itself (its firewall, second factors, API tokens, backups and OpsTend's role) and its firewall as a read-only network source ran on a lab Proxmox VE 9.2.2 (14 December 2026) and are tested against answers recorded there. The lab firewall had no rules yet, and the update of OpsTend's role has not had its first approved run. |
| [Any software, through adapters built with AI](docs/concept.md#adapters) | 🟡 partly | Images built from source come from GitHub, GitLab.com, Codeberg and forges you name (Forgejo, Gitea, GitLab), also from private repositories with a read-only token that only the building host reads. Updates of such a source are not looked up yet. |
| [Sealed environments – a break-in stays inside](docs/concept.md#isolation) | ✅ works | VMs and containers you create yourself in Proxmox or libvirt use your networks as you configured them. A kernel flaw that breaks out of a container also breaks this boundary; run software you do not trust at all in a VM. |
| [You stay in control, with or without AI](docs/concept.md#control) | ✅ works | Rights per site - a role counts for the whole fleet. Passkeys. |

**Only in the demo so far** (real systems refuse these in the preview):

- `host.bridge_vlan_aware` – make a Proxmox bridge VLAN-aware (not yet tried on a real host; the page says how to do it in Proxmox)
- `network.firewall_block` – add a firewall rule through a network source (Linux routers block between networks with `router.block`)
- `network.port_vlans` – change the VLANs of a switch port (never tried on real devices)

<!-- /generated:status -->

## Release 1.0

The owner asked on 1 December 2026 for a complete, mature system with tests and high
usability, released as 1.0 only when that can be done in good conscience, and for every
interface to the outside to follow a standard. 1.0 is released when **every box below is
ticked**, each verified on lab machines and recorded under *Built*. After 1.0, every
function is reviewed again in turn for what is still missing (see *After 1.0*).

On 3 December 2026 the owner widened 1.0: the services OpsTend needs live in their own
public repositories with their own versions, reach their own 1.0 after tests on lab
machines, and OpsTend 1.0 runs them. Services that are software of others with
configuration (a reverse proxy) are built into OpsTend instead.

Real hardware is not available yet: everything is tested on virtual machines of the lab.
Where only real hardware can tell (UniFi devices, arm64 servers, real Macs and phones),
1.0 says so plainly instead of claiming it.

### Function

- [x] **Sign-in with your identity provider:** OpenID Connect with groups mapped to
  roles, for OpsTend; the local emergency account stays.
- [x] **Secrets in OpenBao** as a slot: run by OpsTend or external, unsealed by itself or
  by a person (easy manual mode), permissions per node issued in the app.
- [x] **No action that only works in the demo:** rebooting hosts live; changing the
  VLANs of a switch port, making a Proxmox bridge VLAN-aware and firewall rules through
  a network source other than a Linux router are refused on real systems, with the
  reason. The other UniFi changes (restart, firmware, PoE, port profile, blocking a
  client) are offered and were never tried on UniFi hardware.
- [x] **Network sources** (formerly network modules): one interface; UniFi on it; a
  Linux router as the second source, tested in the lab.
- [x] **Notifications by e-mail (SMTP) and Web Push**, next to ntfy and webhooks; a
  decision can be approved from the notification through a signed one-time link.
- [x] Per machine: which updates install by themselves.
- [x] OpsTend as an MCP server; Zorec calls tools; the model service in its own repository.
- [x] **Vulnerability data as a slot:** from the vulnerability service
  ([grethel-labs/advisories](https://github.com/grethel-labs/advisories): the OSV API
  over a local mirror, with KEV and EPSS), run by OpsTend or elsewhere; with the service
  the search works without internet.
- [ ] **Vulnerability data only from the advisories service** (owner's decision of
  6 December 2026: system services in OpsTend's own containers, no built-in twin): a new
  installation sets the service up by itself (policy area *Set up and repair system
  services*), a fleet that used the removed built-in lookup gets a switch job that waits
  for approval, the advisories of applications come through the service too, and without
  data every scan, card and decision says *unavailable since …* and why. The catalog
  carries advisories 1.1.0 (Arch Linux, the repository and KEV/EPSS questions). Built,
  tested and run on lab machines, except moving the service to another host.
- [x] **Public entries:** an application published through HTTPS from an entry node,
  certificates by ACME, withdrawing live.
- [x] **The model service run by OpsTend:** grethel-labs/inference as the managed
  provider of the AI model slot, models from a fixed table, installed without AI.
- [x] **The services at their own 1.0:** advisories and inference, each tested on lab
  machines. advisories 1.0.0 and inference 1.0.0 vendored unchanged (#160). On lab
  machines the inference engine, the AI gateway without local models and the
  vulnerability data service were each updated from 0.3.0 to 1.0.0 as an adapter
  update, tried on a copy first; then the engine answered a chat and refused a request
  without a key, the gateway reported 1.0.0, and a scan of five hosts and eleven images
  went through advisories over HTTPS, every target checked.

### Standards

- [ ] **Every external interface listed with the standard it follows**, in
  `docs/reference/interfaces.md`, and deviations fixed. Known today: webhooks without a
  signature (to follow Standard Webhooks), UniFi through its unofficial API where an
  official one exists, no metrics endpoint.
- [x] **Metrics in the Prometheus/OpenMetrics format** for nodes, jobs and applications.
- [x] **A software bill of materials (CycloneDX)** with every release.

### Quality

- [x] **Own security review:** threat model; every API route checked against every role
  and against AI sessions; dependency audit in CI; the agent's allowlist fuzzed; findings
  fixed or documented.
- [x] **Usability pass:** every page on a phone and in both languages; accessibility
  checked with axe in the browser tests; every error says what to do.
- [x] **Scale:** 200 simulated machines and 50 applications; pages and API stay fast.
- [x] **Soak:** 8 hours with failures injected (node loss, slow links, full disk, the
  external host cut off), the daily jobs triggered and the memory trend measured.
  5 December 2026, 09:40 to 17:40 UTC, 0.47.3 on five nodes, sampled every two minutes:
  no restart and no error outside the node that was stopped. The daily jobs ran twice
  (9 backups each, each restored in a sandbox, a security scan through advisories, the
  update check, the mirror refresh), all succeeded. Node loss, a slow link (1 Mbit/s,
  +300 ms, 3 % loss) and a full disk (98 %) each lasted 15 minutes and healed. The cut
  of the external host missed its WireGuard link in the window and was repeated after
  it: its node was suspect after one minute, down after two and healthy a minute after
  the cut, but the host stayed healthy on the pages; fixed (#165) and checked with the
  cut once more. The service's memory per node ended between 130 and 323 MB and moved
  by at most 11 MB in the last 3 h 40 min; earlier it grew in steps at a leader
  election, the job rounds and a large mirror refresh. A first run on 0.35.2 passed (2 to 3 December 2026, five nodes, 12 injected failures all
  healed, no restart, no error outside the injected cut); the box is ticked by
  a run on the code that becomes 1.0.
- [x] **Upgrades:** from every minor release of the last two months to 1.0, through the
  app. 5 December 2026, on lab VMs: the newest patch of every minor from 0.2 to 0.46,
  and 0.47.0 (46 versions), each installed with its own installer, set up, then
  updated to 0.47.1: all 46 came up healthy with their data. 24 versions (0.22.1 and
  newer) updated through the app. 0.32.1 and 0.33.0 update through the app when their
  address still has GitHub API requests left: they ask only the API, the fallback to
  the release pages came in 0.34.4 (#117). In the lab about ten machines share one
  public address and used its 60 requests an hour, so these two took the installer, as
  the app says; re-run twice to 0.47.3, each time right after the limit had reset, they
  found it used up again and took the installer again, healthy with their data. Through
  the app they updated on 2 December 2026, when the limit was free. 0.2 to 0.21 (20
  versions) cannot update from the app and were updated once with the installer, as the
  app says. 0.47.1 updated to 0.47.3 through the app in 30 s, healthy, and the
  five-node lab from 0.47.3 to 0.47.4, the code of 1.0, in 85 s, one node after the
  other, all healthy. 0.47.2 to 0.47.4 only add #162, #163 and #165 and change no
  stored data. A first run to 0.35.2 on 2 December
  found that a fresh node looked too old to update itself for its first minute (#115,
  fixed).
- [x] **Install from the documentation alone** on a fresh VM, in German and English.
  5 December 2026, 0.47.1 on two fresh Debian 13 VMs. English: the install command from
  the start guide, the printed fingerprint matched the certificate served, the setup
  link, "A new OpsTend", the first account. German: the same install, then "Connect to
  my existing OpsTend" with a connection code from Cluster and roles → Connect a node;
  the node joined and the existing account signed in. Fixed on the way: a host without
  Proxmox showed its local storage as 0 / 0 GB (#162). Also fixed before the release
  candidate: long text pushed pages wider than a phone, and a host chosen by a person
  skipped the placement checks (#161); the leader rewrote every node's OpenBao policy
  every 15 s (#163). Earlier runs on 2 December (Debian 13 in English, Ubuntu 24.04 in
  German) found the start guide without the install command and the certificate check,
  the first account always German and a chosen language not kept (#114, fixed).
- [x] Recovery from losing controllers; off-site backups; data key replacement; slow
  links; updates of seven distributions.

### Release

- [x] Compatibility ([docs/compatibility.md](docs/compatibility.md)): the API, the MCP
  tools, the configuration and the file formats of 1.0 recorded and checked by
  `tests/test_contract.py`; deprecations marked with `Deprecation`/`Sunset` (RFC 9745,
  RFC 8594).
- [x] Changelog for 1.0: [docs/releases/1.0.0.md](docs/releases/1.0.0.md), placed before the
  list of changes in the release.

### After 1.0

Reviewed one function at a time, in a loop: what is missing, what is hard to use, what
is not tested well enough. Already known: the storage pool (grethel-labs/storage),
managed Directory and authentik deployment, NetBird run by OpsTend, the credential broker for
AI, sign-in through an LDAP directory, adapters that declare what they require (an OIDC
client created for an application), certificates, DNS and time from a provider other
than OpsTend's own (see [target architecture](docs/target-architecture.md)), passkeys (need a domain name), rights per site,
applications that belong together, changes through SNMP, OPNsense, OpenWrt and
MikroTik (they read; see *Built*), QDevice and ZFS replication, acceptance on real hardware.

**Servers and applications maintain themselves**

- **Host-update rollback on bare metal and ZFS roots: waits for hardware.** Ubuntu
  24.04 with ZFSBootMenu is built and passed in a lab VM
  ([operations](docs/operations.md#zfsbootmenu-on-ubuntu-2404)). It is not verified on
  physical hardware, and there is no machine to verify it on, so this is not worked on
  now: neither the acceptance nor recovery for other boot layouts. Recovery when the
  agent stays unreachable still needs console access. Closed as
  [issue #215](https://github.com/grethel-labs/opstend/issues/215); it opens again
  when a physical test machine exists.
- [ ] **Applications in Proxmox containers and VMs.** Every operation on an
  application's containers goes through one runtime interface (`workloads/backends`),
  with Podman as its first backend. Proxmox LXC from OCI images is the second (an
  application's parts as unprivileged containers in the pool `opstend`, offered only
  where the Proxmox firewall enforces the way out); published ports, the public entry
  and paths to other applications for containers, libvirt and Proxmox QEMU come next.
  The OpsTend controller can move into its own Proxmox container with a way back held by
  the server (built, tested on a throwaway controller in the lab, not yet moved on the
  real one; [guide](docs/core-in-container.md)).
  [Issue #306](https://github.com/grethel-labs/opstend/issues/306)
- [x] **Security updates on Arch Linux ARM.** No ARM-specific feed exists, so packages
  Arch Linux also builds (95 % of `core` and `extra` have the same version) are checked
  against the Arch Linux security tracker; the kernels, board packages and own
  repositories of Arch Linux ARM are listed as not covered. Verified on an emulated
  aarch64 lab machine with the vulnerability data service (advisories 1.1.0).
  [#216](https://github.com/grethel-labs/opstend/issues/216)
- [x] **Release notes from other forges and changelog files.** Versions include notes
  from GitLab.com, Codeberg and Markdown changelogs. Verified through the live update API
  on the lab server with glab, Forgejo and Grafana. [#217](https://github.com/grethel-labs/opstend/issues/217)
- [x] **Application advisories when the exact running version is unknown.** Match a
  verified OCI revision from a pinned image to a single GitHub release version.
  Verified on the lab server with `uv:latest` and advisories 1.1.0.
  [#218](https://github.com/grethel-labs/opstend/issues/218)
- [x] **Public entry with Let's Encrypt and public DNS.** Two applications of a real
  fleet are published through its entry node at another site under names in public DNS.
  Let's Encrypt issued their certificates on 13 and 15 December 2026, so its own check
  reached the entry from the internet. Read again on 23 December 2026 through the public
  address: the certificate is valid and from Let's Encrypt, HTTPS answers, HTTP redirects
  with 308. The reading client was a machine of the fleet, not one in a third network.
  [#219](https://github.com/grethel-labs/opstend/issues/219)
- [x] **Automatic withdrawal of public access.** On a Debian VM on the lab server, a
  controlled finding triggered a policy-approved job. The Caddy route stopped
  answering from outside the application network. The application kept running
  and another public route stayed available. [#220](https://github.com/grethel-labs/opstend/issues/220)

**Any software, through adapters built with AI**

- [x] **Source builds from private repositories.** The pinned commit is fetched with a
  read-only token held in OpenBao that only the building host reads, and it stays out of
  the sealed build, the logs and the jobs. On lab VMs, a private Forgejo repository was
  built, run and passed its health check; a wrong token ended the build with a clear
  sentence. Private GitHub and GitLab.com repositories are covered by tests only (they
  need an account of the owner). [#221](https://github.com/grethel-labs/opstend/issues/221)
- [ ] **New services from where their projects publish them.** Built: the catalog looks in
  sources a person chooses (default: GitHub repositories of grethel-labs with the topic
  `opstend-service`; also container images by their labels and Docker Hub namespaces),
  reads the adapter of the latest release, pins its images by digest, verifies their
  signed build records and offers them apart from the built-in ones; a person adds one as
  a draft, which runs in sandboxes only until approved ([how](docs/adapters.md#services-their-projects-publish)).
  Tried against the real GitHub, ghcr.io and Docker Hub from a workstation; open: a run on
  the lab fleet, cosign signatures in the registry (today the GitHub build record), listing
  the packages of a ghcr.io organisation, a release file with pinned images for advisories.
- [x] **Source builds for another CPU architecture.** A QEMU-enabled builder can
  supply a Linux amd64 or arm64 target when a native builder has no room.
  On the lab server, built for arm64 on an amd64 VM, imported the same image ID into a
  separate Debian ARM64 VM and ran it in a sealed container.
  [#222](https://github.com/grethel-labs/opstend/issues/222)

**Secrets: OpenBao only** (owner, 6 December 2026). OpenBao holds the secrets of
applications and services; OpsTend keeps only its own access data built in - what it
needs to sign people in, reach and change hosts, notify, restore backups, and open or restore OpenBao
([secrets](docs/secrets.md)). Built: a new OpsTend sets OpenBao up by itself on a
suitable host, approved by the first account's choice on the setup screen; an updated fleet is offered the move as a job (all
or nothing, read back first); with OpenBao down, jobs that need a secret wait and say
why, and OpsTend recovers OpenBao on another host and follows its address; the
built-in store is no choice for applications any more. Tried live on fresh machines: a
new installation, your own OpenBao, the move of a fleet updated from 1.9.0 (with a
controller left on 1.9.0, and OpenBao stopped during the move), OpenBao down, its host
switched off. Open: moving from an OpenBao OpsTend runs to your own one (and back) once
secrets are in it.

Host requirements for applications and individual services are checked when OpsTend chooses
a host and again before deployment. Live placement on two Linux nodes verified host labels,
Podman requirements and deployment on the eligible node. When an application has no eligible recovery host, the incident
names the other hosts and explains what they lack. A network outage between two lab nodes
confirmed that the incident appears and clears when the node returns. With Inference 1.2.0,
OpsTend offers scoped emergency grants and a fleet-wide switch for AI gateways. The switch
was exercised through approved jobs on a live CPU gateway. The AI engine can run on a
separate host. A two-node Linux fleet answered through the gateway with the engine on
the other node. The combined setup wizard and automatic certificate renewal when moving
an engine remain open in the [design](docs/design-requirements.md).

### Private directory and CA

[Grethel Labs Directory](https://github.com/grethel-labs/directory) provides FreeIPA with
Linux users and groups, host enrollment, the private DNS zones and a private CA.
New fleets select it during first start and can choose their own FreeIPA server or skip
the connection. Administrators can connect an existing FreeIPA endpoint under Applications → System services.
OpsTend verifies the private address, hostname and pinned CA and links to the native
administration interface. With a Directory administrator's login, used once, OpsTend
makes its own account there (role `OpsTend`: DNS, hosts, host enrollment, people and
groups), keeps its password as access data and replaces it every 30 days; the page then
shows the Directory's numbers. Nodes elsewhere reach the Directory through the VPN hub,
on its own ports only, kept up to date by a system job. OpsTend's own access and cluster
certificate authority stay independent. The design for the remaining parts is in
[docs/design-directory.md](docs/design-directory.md).

A joining node inherits the fleet's choice and uses the existing Directory server.
Joining a node is independent of installing or moving a fleet-wide system service.
When the controller has a prepared private Directory deployment, OpsTend proposes a
system job during setup. Existing fleets can start the same job from System services.
The job starts the controller's Directory unit, verifies the pinned CA and registers the
managed provider. An external FreeIPA connection can take over without removing the
managed realm. See [the controller handoff](docs/managed-directory.md).


- [ ] Prepare the dedicated host and pinned Podman profile directly from OpsTend.
  Review the private subnet, upstream resolvers, client networks and backup target before provisioning.
  Bind the job to the fleet's provider slot and retain the same workload ID across retries
  and leader changes.
- [x] OpsTend's own scoped account, made once from an administrator's login, rotated by itself.
- [x] Nodes elsewhere reach the Directory through the VPN hub, limited to its ports.
- [ ] Names of nodes, hosts and applications in the Directory's DNS, kept by jobs.
- [ ] Nodes resolve the realm's zone through the Directory (split DNS).
- [ ] Enroll Linux hosts in the realm as jobs, and remove them with the host.
- [ ] People and groups managed from OpsTend as jobs.
- [ ] Nightly Directory backups with the fleet's, an incident when it does not answer, Zorec tools.
- [ ] Integrate certificate changes with approval, live readback and recovery. Keep private
  keys where they are used. Connect authentik through restricted LDAPS.
- [ ] Qualify the managed profile through fresh install, CA continuity after restore, Linux
  enrollment across sites and a denied request from outside the approved networks.

### Zorec for application management

[Design and acceptance plan (German)](docs/de/zorec-anwendungen-plan.md). A need,
software name or project link becomes a comparison, a decision and, when authorized,
an operating application. Use the same job path for the app, HTTP API and MCP.

- [ ] Guide people through the catalog and existing application actions. Allow Zorec to
  prefill validated settings and follow the job to its result.
- [ ] Compare candidates with Open Source first. Verify publisher, license, maintenance,
  security and deployment fit. Reuse the additional security scans below and record
  what could not be checked.
- [ ] Run comparable sealed trials and install an approved adapter privately. Prove the
  chosen functions, data persistence, backup and recovery on disposable lab machines. An approved
  compatibility job already checks startup, stability and adapter checks on a sealed copy.
  Whoami and Paperless-ngx with Redis passed on a Debian lab VM.
- [ ] Wire supported identity providers, groups and application roles. Connect system
  services and configure private, VPN or explicitly approved public access.
- [ ] Add typed actions for operating applications and managing users across them.
  Enforce scoped grants, current policy and live readback in Full automation via HTTP
  and MCP. Verify the approval, refusal and rollback paths in the lab. Separate operator
  grants already cover the exact installed application, host and power or backup action.
  Verified a scoped REST backup, an MCP restart and refusal after revocation with Gitea.

### Decided for after 1.0

On 3 December 2026 OpsTend was compared with similar projects: Proxmox Datacenter
Manager, Cloudron and YunoHost, Coolify and Dokploy, Foreman/Katello, Uyuni and Rudder,
remote management tools, and AI agents for home labs. None of them combines preview,
approval, readback and rollback across hypervisor, Linux, network and applications, so
that core stays OpsTend's own; around it, OpsTend builds on existing projects instead of
writing its own. The owner let the decisions be taken by one rule: **what is convenient
and what is safe are combined; where they cannot be, it is a setting, and the safe choice
is the default.** Each item is done only when it runs in the lab.

**Vulnerability coverage**

- **Trivy's own scanner next to the Advisories service** (issue 235): measured on 13
  December 2026 with the same image digests, see
  [the evaluation](docs/design-trivy-vs-advisories.md). Trivy adds no confirmed
  findings for Alpine, npm, PyPI, Go or Debian images; the service finds 132 more on
  Debian. **Decided: production stays on Advisories.** Open for a later decision:
  measure Java, .NET, Ruby, Rust and distributions OSV lacks, and add Debian's tracker
  to the service if unfixed issues matter.

**Ways in**

- **Ansible collection** `grethel_labs.opstend`, in its own public repository with its
  own versions, published on Ansible Galaxy. It uses only the documented API with an API
  token; every call becomes a job. `--check` shows the preview, a second run without
  changes changes nothing. Approval in a playbook: wait (default), fail or detach.
  Modules for the whole desired state, hosts and their updates, Proxmox, applications,
  their backups and secrets (set, never read), jobs, policy, users and tokens,
  notifications, network rules, OpsTend's own update and questions to Zorec; a dynamic
  inventory of the fleet; an event source for Event-Driven Ansible that checks the
  webhook signature; roles that install the first node and join further ones. Tested
  with `ansible-test`, against `opstend demo`, against the OpenAPI description of every
  supported version, with Molecule on Debian, Ubuntu and AlmaLinux, and in the lab.
  Built in three steps: `apply`, `info`, inventory and the roles first; hosts,
  applications, backups, secrets and jobs second; Zorec, events and the rest third.
- **What the API needs for it:** a preview that leaves no waiting job; the job engine's
  idempotency key accepted from callers; an endpoint for everything the app can do.
- **API tokens never approve a job they created.** Instead each token gets its own rules
  for what runs without a person; by default nothing that changes something.
- **A command line for people:** `opstend login`, then hosts, apps, jobs, updates and
  security as in the app, `opstend jobs approve`, `opstend ask` for Zorec; tables for
  people, `--output json` for scripts; checked against the OpenAPI description.
- **Desired state from Git:** OpsTend fetches the `apply` file from a repository with a
  read-only key; every new commit becomes a job with a preview, approved by the rules.
  Changes made in the app are shown as a difference; OpsTend never writes to the
  repository. What a file leaves out is only removed where it says so, with approval.
  Secrets stay in OpenBao. Requiring signed commits is a setting, off by default,
  because every change goes through preview and approval anyway.
- **Alerts in:** Alertmanager webhooks and CloudEvents 1.0, a token per source, matched
  to a host or application as an incident, closed when the source resolves it.
  OpsTend also ships alert rules for Prometheus and Grafana dashboards for its own
  metrics, checked with `promtool`.

**One provider per slot**

On 6 December 2026 the owner decided: system services run as OpsTend's own containers
wherever that is possible and sensible, and OpsTend itself uses them, so the system is
easier to understand. A slot that has a container run by OpsTend gets no built-in twin,
so there is no double upkeep of two similar systems; external providers stay
selectable. What stays built in is core, not a twin of a service: the CA for the nodes'
mutual TLS, the bootstrap that opens and restores OpenBao, one local emergency sign-in,
and the host agent with its Podman repair path. Repairing a service container must never
need that same service ([target architecture](docs/target-architecture.md#slots-instead-of-fixed-dependencies)).

Directory, OpenBao and vulnerability data belong to the fleet. A joining node receives
the provider selection and managed workload references from the cluster. Installing,
moving, replicating or recovering those services follows the service's own policy.
The host agent and node certificate are set up for each node.

- **Secrets:** OpenBao only; only OpsTend's own access data, which opens and restores it,
  stays built in (built).
- **Vulnerability data:** the advisories service only (built).
- **Identity:** an identity container that OpsTend itself uses for sign-in, with one
  local emergency account.
- **Remote access:** the WireGuard hub as a system-service container.

**Building on existing projects**

- **Hardening checks with OpenSCAP** profiles from the distribution instead of OpsTend's
  own rules; OpsTend's own rules stay where no profile exists (Alpine, Arch).
- **Whole-VM backups from Proxmox Backup Server:** OpsTend shows each VM's last backup,
  reports VMs without one, starts one before risky jobs where no snapshot is possible,
  and restores each VM once a month in a network without connections to see it start.
  No backup format of its own.
- **Signatures of container images** (Sigstore) are checked whenever the publisher
  signs; requiring them is a setting per application.
- **The audit trail out** through syslog over TLS (RFC 5424, RFC 5425) or OpenTelemetry
  logs, resent from where it stopped, with each entry's checksum so that the receiver
  can verify the chain.
- **The own Raft implementation stays** (no extra service on every node); a soak with
  injected failures runs every night, and a checker shows from the recorded runs that no
  two nodes ever held different committed entries.

**Safer when it acts on its own**

- **Rings on top of today's rollout waves:** each host and application is early, normal
  (default) or late, with a waiting time between rings; a failed check or an incident in
  an earlier ring stops the later ones.
- **A snapshot before a VM's own updates:** taken, updated, rebooted if needed and
  checked at once; a failed check returns the VM to the snapshot. On bare metal only
  with btrfs or ZFS; otherwise the page says that a failed host update is not rolled
  back.
- **Zorec at the shell keeps every mode** (off, confirm, read-only, everything not
  blocked). Added: where a fixed action exists, Zorec proposes the job instead of the
  command; before the first changing command on a VM in the highest mode OpsTend takes a
  snapshot and offers to return to it; the mode is chosen per host, separately for
  console and chat, confirm by default, and the highest mode on a controller has to be
  switched on for it.
- **Approval by a second person** for chosen kinds of actions: on by default for
  deleting with data, opening to the internet and changing roles once there are two
  administrators; off with one. The person who created a job does not approve it.

**More software**

- **A larger, tested catalog:** templates from other collections are read in, completed
  into adapters, tried sealed, approved by a person and tested every night in the lab
  (start, back up, restore, update from the previous version). Each entry shows when and
  with which version it last passed, and its source. Only collections whose licence
  allows it; checking the licences comes first.
- **A public adapter register:** a repository with an adapter and test data per
  application; a pull request starts the schema check and a sealed trial; the index is
  signed and checked like releases. Open to contributions from the start, in three
  tiers: checked by Grethel Labs, from the community, your own; which tiers an
  installation offers is a setting, only the checked ones by default. The app can save
  your own adapter as a file for a pull request; it uploads nothing by itself.
- **Building from a repository:** Buildah in a sealed sandbox that reaches only the
  package sources it names, images in a registry run by OpsTend as a system service,
  scanned by Trivy before they start, rolled out through the normal application update;
  a branch can get its own preview environment with a copy of the data.

**Proof**

- **A monthly report** as PDF and JSON: time from release to installation of security
  updates per host, open findings by urgency, hardening per host, the last passed
  restore per application and VM, who approved what and what ran by the rules,
  incidents and repairs. It helps with auditors and insurers; it is not a certification.

**A single server**

- Setup asks for the size; with one server it asks for a backup target outside or warns
  clearly that everything depends on one disk, and the warning stays on the overview
  until a target is set.
- A nightly lab test: install one server, start an application, back up outside, delete
  the server, restore on a new one.
- Growing from one to two to three servers without rebuilding is tested and described:
  the second server becomes the backup target, the third gives a majority.
- A page that says what one server gives and what it does without.

**Order of work** after the 1.0 list above: the API additions and the command line;
the Ansible collection (first step) and desired state from Git; rings with snapshots,
the audit trail out, alerts in and the nightly soak; the catalog and the adapter
register; whole-VM backups, the report with OpenSCAP, the second person and image
signatures; building from a repository and the rest of the collection. Only when someone
asks: SCIM 2.0 (accounts locked at once instead of at the next sign-in) and a provider
for OpenTofu and Terraform (it would bring Go into the project; desired state from Git
covers the same wish).

**Decided against:** managing Windows and macOS workstations (a product of its own) and
Kubernetes as OpsTend's base (too heavy for a single server; a cluster can be connected
later as a managed system).

## Built

| Area | State | Verification |
| --- | --- | --- |
| Job engine (preview, approval, fencing, readback, rollback), audit chain, policy | done | unit tests |
| Raft control state, placement, voter changes, learners, join tokens, mTLS | done | unit tests + **three real processes**: join, replication, leader failure and re-election (`pytest -m cluster`). Half votes (two nodes never tie): property tests of every failure set for 1-5 voters and of every change of voters, a random Raft simulation with failures and changes of voters, two real processes; **live** on 2026-12-14 with two VMs: the newer node deleted, the older one kept deciding and removed it as a job; the older node deleted, the newer one decided nothing until `opstend recovery quorum`, then led and removed it as a job |
| Coordinated rollout planner and runner | done | unit tests |
| OpsTend self-update (Sigstore, atomic switch, health gate, rollback) | done | unit tests; **live** on 2026-11-30: four nodes from 0.22.0 to 0.22.1 through the app in 75 s - the node at another site first, one controller at a time, the leader last, the new leader carrying on; an update whose health check cannot pass went back to 0.22.0 after 93 s and said why. **Correction:** until 0.22.0 this row said "done" although it could not work: nothing looked for new releases; a rollout could update every controller at once; the update request ended with the restart it caused; the host agent kept the old code; a job whose leader restarted stayed "running" forever |
| Security updates of hosts | done | contract-tested on six package managers; **live** on 2026-11-30 on Debian 13: real security updates found within 90 s and installed, also on the node at another site. Other distributions not yet live |
| OpsTend's own backup and disaster recovery | done | unit tests, browser test; **live** on 2026-11-30: two of three controllers switched off, the last one recovered; the others switched on again never led, took over and became controllers again within 40 s. All three lost: restored on a new VM from a copy held by the node at another site; sign-in, the VPN and that node came back by themselves; applications without data were not started, and came back with their data from backups. **Corrections found live:** the command `opstend` was not on the path, so the documented `sudo opstend …` commands failed; a repair or redeploy created missing data volumes anew and would have started an application empty (and later backed that up); on Debian, Podman was installed without `aardvark-dns`, so on a fresh host applications with a database could not start (the lab hosts had it from the lab's own setup) |
| UniFi Network API and API key support for the private adapter | inventory live; writes contract-tested | The official local API covers inventory, zone firewall policy summaries, restart and PoE cycle. The same network source can use the key for private API features on compatible UniFi OS consoles and retains existing local password authentication. Live on 2026-12-11: both key modes read 5 devices, 28 ports, 10 clients, 18 networks and 377 firewall policies on a UniFi OS console with no reported gaps. Found and fixed: OpenSSL strict mode rejected the older pinned self-signed certificate. Write actions remain contract-tested. |
| Proxmox adapter | done | contract-tested |
| Proxmox VE itself as findings and its firewall in the network model (#306, part 1): the firewall of the datacenter, nodes and guests (security groups expanded, aliases and IP sets as written) as the read-only network source `proxmox-firewall:<cluster>`; the security scan checks the firewall, second factors, API tokens without privilege separation, backup jobs and OpsTend's role; the role `OpsTend` has every privilege of Proxmox VE 9.2 and a role made with fewer is brought up to date by a job that always waits for a person and names the privileges it adds | built, not yet live | unit tests against answers written by hand from the Proxmox VE 9.2 API documentation and against answers recorded from Proxmox VE 9.2.2 in the lab (P0, read as root with `pvesh`); the role update through the fixed root command `opstend proxmox-token` with a fake agent. Run by OpsTend 1.58.1 on the lab Proxmox VE 9.2.2 on 14 December 2026: every read answered, the findings matched the system (firewall off, no backup job, root and two token users without a second factor, tokens without privilege separation, the role short of 18 privileges). That run found the role update withdrawn by the next round (#368) and a second-factor finding for users without a password (#369). The lab firewall had no rules, and the role update has not had an approved run yet |
| Applications as VMs, on Proxmox (QEMU) and libvirt (#306, P4): a guest of its own from a pinned Debian 13 cloud image (checksum checked, mismatch refused), the data on a second disk, cloud-init with guest agent and Podman, joined as a managed node without a vote, the containers inside it through the Podman backend; its address from the guest agent; backup and restore of the guest with its data disk; removal with purge | built, Proxmox part live in the lab, not yet offered | unit tests (fake `qm`/`pvesh`/`virsh`, fake fleet); run on the lab Proxmox VE (throwaway VMs, driven through the real root command, real image download and checksum, real first boot with the pinned host key, address from the guest agent): the guest made with its data disk mounted, Adminer healthy inside it and reachable over the LAN, stop and start with the container back, backup and restore of the data disk (a marker file removed and restored), removal with purge left no disk, snippet or VM. Not run: joining the real fleet (the running service lacked this code), libvirt (no libvirt on the lab host), registration as a selectable runtime (waits for the runtime registry of the LXC phase) |
| Proxmox firewall written by OpsTend (#306, P7): a job `proxmox.firewall` sets options, rules, aliases, IP sets and groups on the datacenter, a node or any guest (also one OpsTend did not create), idempotent, with a preview of the difference that only a person approves; the first enabling proves that the web interface, SSH, OpsTend's ports and everything else the host serves (listening sockets read by the agent, ports of OpsTend's workloads, bridge-only listeners such as a container bridge's DNS) stay open from where they are reachable today (adding rules at the top where needed; a person can narrow or close a port in the preview), and after the change asks again: a TCP connection per service port and a real DNS query for port 53 and is made with a deadline: the host's agent arms a timer (`opstend proxmox-firewall`) that restores the options by itself unless OpsTend confirms after it still reaches the API and every machine it reached before; before the first enabling, and while the firewall is on, a person sees which networks keep access and why, adds more (from the network sources, or typed) and takes some out (#713); a first enabling is confirmed by OpsTend or, usual in the web app, by the person who tried it from their place, and that wait outlives a restart of OpsTend (#713); a finding offers the safe enabling when OpsTend's guests exist and the firewall is off; `firewall_job.egress_only` for workloads | built; guest level live | unit tests (fake Proxmox, proof, timer logic, job); **live on the lab Proxmox VE 9.3.1 on 2026-12-19, guest level only** (two throwaway containers, through `pvesh` and the real root command): options, rules, alias and IP set written and read back, a second run changed nothing, a first enabling left unconfirmed was taken back by the host's timer after its deadline, one confirmed, one taken back at once when a machine was lost. The datacenter and node level were only previewed (read only), never enabled on a real system. The rules for container bridges and published ports were checked in private network namespaces that copy the chain layout of `pve-firewall` (not with the real service) |
| Applications as unprivileged Proxmox containers made from their OCI images (#306, part 3): the runtime `proxmox-lxc` next to Podman, chosen per application in the install flow and preselected on a Proxmox host where it is offered; its own ID range, read-only root, only the adapter's capabilities, secrets as root-only files (never in the container settings), one outbound proxy per application, commands inside only as the adapter's own programs with an audit line; offered only where the data centre firewall enforces the way out | built, live on the lab server except the firewall | unit tests with a fake Proxmox; run through the real backend on the lab server (advisories with its outbound proxy): create, start, check, one-off command and refusals, logs, update with the volume moved, backup and restore of the data volume, removal with and without purge. Follow-up (live on the lab server the same way): the rules of each container are made through the Proxmox API with the firewall write layer (the container starts closed), the secret starter is a static program shipped in the wheel for amd64 and arm64 (checksum checked; a compiler is only the fallback), and the checks after a start wait for the service. Not tested: the way out limited by the guest firewall (the lab's data centre firewall is off, so only the rule text is checked), the web form with a real runtime, devices, and the installed agent (the lab runs an older OpsTend); no public entry for these containers yet |
| Moving an application between runtimes, offers, adopting guests (#306, P5): a job (`workload.relocate`, always a preview a person approves) moves an application between Podman on the host, a Proxmox container and a VM: the new units are made while the old ones run, the data is copied twice (the second pass while the old units are stopped; the existing volume export/import, with `lxc:` volumes read from the container), then the switch, a health check that waits and retries, and the old copy kept stopped for a hold time (default 14 days, 0 to 90; 0 deletes at once) with a one-click way back that brings back what was written meanwhile; any failure returns to the old copy by itself. The old host address and ports keep working through a forwarder in the guest and the public entry reaches applications in guests; the reconciler proposes the cleanup when the hold time ends. OpsTend only offers (never does) a container for a Podman application on a Proxmox host, stateless first, and a declined offer stays declined. Proxmox guests are adopted as managed nodes without a vote (setup login through the guest agent or one the person gives, pinned host key, removed after the join). Moving out of an application's own VM is refused | built; container move and guest-agent adoption live | unit tests; **live on the lab server (throwaway VMs)**: Mosquitto moved from Podman to a container in about 23 s, data and owner IDs kept, old address still open, old copy stopped, way back in about 13 s with data written meanwhile, a forced failed check returned to the old copy, hold 0 cleaned at once with the address open, removal left nothing; a Debian VM adopted through the real guest agent with a pinned host key, own login and sudo of the guest untouched. **Not run:** the join through the real running service (a stand-in checked the request: no vote, managed), moves into VMs (only unit tests), the web dialogs against a real service, the Directory DNS name, the public entry through the guest forwarder with the data centre firewall on; UDP ports are not forwarded |
| Linux adapter (apt, dnf, zypper, apk, pacman; systemd, OpenRC; Podman, libvirt) | done | contract-tested; installer runs on 6 distributions × amd64/arm64 in CI and on armv7, ppc64le, s390x, riscv64, 386 under QEMU |
| UniFi adapter | done | contract-tested |
| Network graph, insights, path explanation, excaliplant topology | done | unit + browser tests |
| Security scans (Trivy/OSV, KEV, EPSS, exposure, hardening) | done | unit tests. **Correction:** until 2026-12-01 the images of applications were scanned only in the demo; now Trivy (pinned digest, run as a container on the leader) scans every image that runs. **Live** on 2026-12-01: 872 findings on 7 applications, no gaps. **2026-12-13:** the scanner runs constrained and offline (acquire, then scan without network, agent accepts only that form); secrets in image files and configuration, Containerfile and image-setting checks (with what the deployment overrides) and on-request license reports, all live on a lab VM; deployment gates and the update preview for registry digests are still open |
| Closing off an application with an exploited flaw that the internet reaches | done | unit tests; offered on its own when a finding is in the KEV list and a port is public or the host is at another site. **Live** on 2026-12-01: Whoami closed off - its port refused, the container running; opened again - port answers |
| Self-management: reconciler, policy, budgets | done | unit + API tests. **Correction:** until 2026-11-29 this row said "done" while applications were checked only in the demo, and quarantine and backup triggers had no live action |
| Commands of the software and changing settings | done | unit tests; **live**: two commands from an AI-built adapter ran in one-off containers against its database; a changed setting was proven on a data copy and took effect |
| Application updates: found by tag and digest, tried on a data copy in a sealed sandbox, switched, rolled back with data and exact images | done | unit + API tests; **live**: Miniflux 2.2.3 → 2.3.5 (schema 99 → 135, data kept, 80 s); Postgres 19 failed in the sandbox with its own error quoted, running containers untouched |
| Starting applications elsewhere when a host fails; fencing the returning host | done | unit tests; **live**, a VM powered off: VPN hub moved after about 75 s; after 10 minutes an application started elsewhere from its backup (data as of the backup), one without data without loss; when the VM returned it removed its old copies and kept the volume. Found and fixed in that test: a host with the port already taken was chosen; a failed attempt showed the application as running; the returning node, one build behind, could not read a new stored field and did not fence |
| Mixed versions | done | unit tests; stored objects now tolerate newer fields. **Correction:** releases before this one refuse unknown fields, so nodes on them can fail while the cluster is updated; update all nodes soon after each other |
| Phone notifications (ntfy, webhook), outdated offers withdrawn | done | unit + browser tests; **live**: an ntfy server whose adapter the model wrote from pasted instructions received the test and, after two minutes, one message for four waiting items. Found live and fixed: offers whose reason was gone waited forever |
| Network modules: one interface, UniFi and a Linux router on it | done | unit and API tests; **live** on 2026-12-01 with a Debian 13 VM as router between two VLANs (40, 41) with DHCP clients: its networks, VLAN ids, the clients with their names and the router itself shown; traffic from VLAN 40 to 41 blocked as a job (answers to connections from 41 still pass), allowed again, blocked again, the router rebooted - the block was back. **Found and fixed live:** the rules were not restored after a reboot of a router without VPN or containers; the restore refused interfaces that come up after it; a block also dropped answers to connections from the other side; the view showed a change only after the next inventory. UniFi is on the same interface and still tested only against recorded data |
| Network sources: SNMP (v2c and v3; IF-, BRIDGE-, Q-BRIDGE-, LLDP-, ENTITY-, IP- and IP-FORWARD-MIB), OPNsense (REST API), OpenWrt (ubus over HTTP) and MikroTik (RouterOS v7 REST) reading through their official interfaces; any of them added in the web app with its own fields and a pinned certificate, or in the configuration file; several sources joined by MAC address, LLDP chassis id, address and subnet; a change offered only where a source declares it; `integrations.unifi` and the `unifi.*` action names taken over | done on VMs, not on hardware | unit tests against answers written by hand from each official documentation, corrected where real systems differ, and against answers recorded from each system (`tests/data/network/recorded/`, with documentation addresses); SNMP also against snmpsim, v2c and v3 with a wrong key refused; merge, configuration take-over, API and browser tests. **Live** on 2026-12-04 and 05 on lab VMs, with VLAN 30 on each: OpenWrt 25.12.6 (x86-64), OPNsense 26.7 (nano), MikroTik RouterOS 7.24.7 (CHR) over REST and over SNMPv3, Net-SNMP 5.9 with lldpd on Debian 13 (SNMPv2c and v3), each added in the web app with the least rights the docs name; the same router over REST and SNMP shown as one device with the RouterOS id; a withheld right shown under Could not read; a wrong password or key refused before anything was stored; a removed source's devices gone after the next read; `integrations.unifi` taken over with a warning. Found live and fixed: OpenWrt and OPNsense joined into one device through the loopback MAC 00:00:00:00:00:00; OPNsense's loopback, pflog and enc interfaces shown as ports, its automatic rules as rules and its anti-lockout redirects as port forwards; the upstream network shown as a network and its neighbours as clients (OpenWrt, OPNsense, RouterOS, SNMP); RouterOS clients dropped behind a server running lldpd; SNMP never recognising a router (wrong `ipForwarding` OID), giving Linux's uname line as model and the last LLDP neighbour of a port; the deprecated `GET /api/network/modules` answering with the new ids. Not on hardware switches, firewalls or access points; UniFi changes not on real UniFi hardware |
| E-mail, Web Push and approving from the notification | done | unit tests incl. the example of RFC 8291 byte for byte and a VAPID token checked as RFC 8292 says; API tests of every way a link must not work; **live** on 2026-12-01: e-mail through a real mail server (a self-signed STARTTLS certificate refused with a clear message); the reboot of a machine at another site approved from the link in that e-mail in a browser without signing in - the machine rebooted, the same link refused afterwards; Web Push through Mozilla's real push service, received and decrypted as a browser does, a waiting reboot arrived with its link and was rejected through it on another node. Not tried: a phone's browser (needs a trusted certificate in the lab) |
| Secrets of applications in OpenBao (run by OpsTend or your own), unsealed by OpsTend or by a person | done | unit tests against a fake OpenBao; **live** on 2026-12-01: OpenBao 2.7.2 set up by one job on a lab machine, 10 secrets moved into it, applications redeployed with their secrets from it; restarted: sealed, shown as needing a person, opened with 2 of 3 keys (a wrong key refused), keys shown exactly once; switched to automatic: unsealed by OpsTend 10 s after a restart. **Found and fixed live:** OpenBao 2 has no file storage; setting it up while the port was already open lost the race; a slow first answer would have lost the unseal keys (now kept first, generous time limits); OpenBao's calls held up the cluster's messages so another node took the job over (now in threads); the store refused documents without ciphertext after the data key had been replaced; with OpenBao stopped, closing an application off removed it and could not build it up again - now every rebuild checks its secrets first and stops without a change. **Access per node**, live: each node signs in with its cluster certificate; lab2 read the secrets of its application itself while it was rebuilt (the leading node only checked their metadata, as OpenBao's audit log shows), lab1 and lab3 were refused; a grant let lab1 read them at once, taking it away refused it again. Found and fixed live: OpenBao 2 accepts audit devices only from its configuration; right after unsealing it answered 500 until its storage had elected itself |
| OpenBao holds the secrets of applications and services; only OpsTend's own access data stays built in; set up by itself on a new installation, offered as a move to an updated fleet, recovered on another host | 🟡 partly | unit, API and browser tests against a fake OpenBao and a real TLS connection to a pinned certificate; OpenBao's memory measured live (about 25 MB open, under 50 MB at its peak). Not yet tried live end to end |
| A fleet of 200 machines and 50 applications stays quick | done | `opstend demo --scale 200`: 200 machines with 800 VMs and containers, 800 findings, 50 applications. API tests: the data of every page in 1-160 ms (limit in CI: 2 s); browser tests: every page within 0.1-1.2 s, the map with every VM in 1 s (limit: 6 s). Simulated in the demo: real machines at this number have not been tried |
| No action that only works in the demo | done | unit and API tests. Rebooting machines and closing off applications are live (separate rows); deploying an analyzed repository through the API now drafts an adapter and starts it in a sandbox, like the catalog (live since 2026-12-01). Building from a public GitHub commit now also runs on real Linux hosts, with approval for the build's outbound hosts. On two lab nodes, a sandbox started from the built image and OpsTend carried the same image to the destination before a move. Making a Proxmox bridge VLAN-aware, changing the VLANs of a switch port and adding firewall rules through a network source other than a Linux router are refused on real systems, with the reason and how to do it by hand; the other UniFi changes are offered and were never tried on UniFi hardware; withdrawing a public entry is live (see *Public entries*) |
| Accessibility of every page (WCAG 2.2 AA, checked by axe) | done | browser tests: every page in German, English and the dark design on the desktop, and on a phone without sideways scrolling - 138 checks. **Found and fixed:** the green status colour had too little contrast (4.3:1), the Zorec button and the controller switches had names that differ from what they show (voice control could not find them), meters had no names, tables that scroll on a phone could not be reached with the keyboard, links in text were told apart by colour alone, the network map called itself an image although its machines can be chosen, the current step of wizards was unreadable in the dark design; on an iPhone two pages scrolled sideways (tooltips escaping scrolling tables, a long command, card headers that did not wrap) |
| Access to OpenBao for applications outside OpsTend (read-only AppRoles below `apps/<name>/`, values shown once or revealed on record) and OpsTend's own rights for it, given once by the host agent over OpenBao's local socket and revoked at once ([design](docs/design-app-access.md)) | 🟡 not tried live | unit and API tests against a fake OpenBao that, like 2.5.3 and newer, refuses generate-root on the network (policy paths, only the compiled policy, the root token revoked when a step fails and never outside the agent, no ID, token or value in state, audit or logs), browser test in the demo. The agent's sequence ran against real OpenBao 2.7.3 (the image of the owner's installation) in rootless Podman with the catalog's old and new configuration. Not yet on a managed host (rootful Podman, `--userns=auto`) nor the adapter update 1.0.1 → 1.1.0 of a running OpenBao: first on the owner's installation for the workstation service |
| Every error says what to do | done | all 187 error answers of the API read through: those people see name the next step (ask an administrator, start it first, choose another backup, set OpenBao up under Settings), two that reached people untranslated are now in both languages; the rest are answers between nodes |
| Second factor at sign-in (TOTP, recovery codes, emergency off by root) | done | unit tests incl. the RFC 6238 vectors, browser test; **live**: a code used on one node was refused on another, recovery codes worked once, root on a node turned it off |
| User accounts: viewer, operator, administrator; changes count on every node | done | unit tests, including a viewer account against every writing API route |
| One local emergency account (marked, protected, a way back when its password is lost: `sudo opstend emergency-reset`) | done | unit and API tests: the mark for the first administrator and, once, for the oldest one of an installation from release 1.0.0 or the current release; a record with the mark read and written back as an older node does; no removal, no demotion, hand-over to another administrator; the request carried out once, refused on a node without a vote, on a cut-off node and for accounts that are not local administrators, sessions of the account ended on the other node, no password in log, audit entry or file. **Live** on 2026-12-06 on three controllers and a managed node without a vote (Debian 13 VMs, release 1.8.1 updated to this version through the installer): the setup account was marked within a minute of the update, a node of 1.8.1 wrote the document back with the mark and removed the holder (the leader marked the oldest administrator again within 10 s); `emergency-reset` on a follower with a vote took 2 to 5 s, the printed password signed in on every controller, the second factor was off, old sessions on the other controllers ended, the audit entry held no secret and no password-shaped text was in the log or data directory; refused on the node without a vote, for an operator and an unknown name, with the service stopped (nothing changed, request withdrawn) and on a cut-off node (**found and fixed**: the command then waited for nobody and said the service did not answer); on a phone-sized browser the page showed the label and sentence in English and German |
| Managed (external) nodes only carry out; volume copies need a ticket; only public keys of API tokens are stored | done | attack tests that failed before; **live**: 24 attempts with the external node's certificate against three controllers refused; backup and restore test across nodes and on the external node; the external node removed, wiped and added again |
| Managed nodes hold only a view | done | unit tests; **three real processes** whose managed node's database files are searched for the leader's password hash and token keys; **live** on 2026-11-30: a node with a full copy (14 secrets, accounts, jobs, data key) kept only 4 node entries, its host and its app after updating; every secret value, hash and key searched for in all its files was gone; installing, checking and removing an app on it worked; 24 attacks with its certificate refused; quorum recovery reached it |
| Choosing controllers in the app | done | unit and browser tests; **live** on 2026-11-30: the leading node excluded - another led 12 s later; allowed again, three voters within 14 s |
| Replacing the data key for stored secrets | done | unit tests, browser test; **three controllers and a managed node as real processes**; **live** on 2026-11-30: replaced with one controller stopped (switched after 3 s; it fetched the key when it returned and dropped the old one); all 14 secrets unchanged, the old key opens none of them; the managed node got no key; a new recovery copy followed within a minute and opens with the code; an app restarted and its backup passed a test restore; a second replacement started on a follower took 10 s |
| Slow and broken links between places | done | unit tests; **live** on 2026-11-30 with shaped network cards: **found and fixed**: a controller back after an outage never caught up at 2 Mbit/s (every message had 1 s; the 0.9 MB state was sent again and again, 12 MB in 90 s, and the stuck node called an election every few seconds); afterwards caught up at 1 Mbit/s within 10 s with no election; external node at 1 Mbit/s, +300 ms, 3 % loss: install and a 15 MB backup; link cut 4 min mid-backup: app kept running, backup finished |
| Updates from older versions | done | **live** on 2026-11-30: 0.2.0 to 0.26.1 with the installer; a three-node cluster from 0.22.0 to 0.26.0 through the app, apps and a backup made before kept working. **Found and fixed**: the job failed although all nodes were updated, because a new leader asked a restarting node again; repeated from 0.26.0 to 0.26.2: succeeded |
| Updates of Linux machines on seven distributions | done | unit tests; **live** on 2026-11-30 on Ubuntu 24.04, AlmaLinux 10.3, Fedora 43, openSUSE Tumbleweed, Alpine 3.22 and Arch in one cluster (Debian before): counts matched each package manager and all were installed through the app. **Found and fixed**: package lists were never fetched (46 waiting updates on Alpine shown as none; always none on Arch without checkupdates); no security update recognised with dnf 5 (Fedora: 0 instead of 99); Ubuntu's needrestart restarted OpsTend in the middle of its update; a failed rollout called installed updates rolled back |
| Which updates a machine installs by itself, chosen per machine | done | unit and API tests; **live** on 2026-12-01: Alpine set to all (52 updates) and Debian to security only (4) by default, each became a job for the maintenance window; a security-only run on Debian installed exactly the four security packages. **Correction:** until 0.28 "security updates" on Debian and Ubuntu installed every update, as apt has no switch for it |
| Rebooting machines as jobs | done | unit tests; **live** on 2026-12-01: the external node, a controller, and the leading controller itself rebooted through jobs (18-27 s); for the leader, the next leader took the job over and waited. **Found and fixed live:** the new leader first asked the machine that was rebooting about itself and failed; a node counted as back with its state from before the reboot. A reboot with one controller already down was refused, now already in the preview |
| Own security review: threat model, every route against every role and AI sessions, the agent's rules, dependency audit | done | [threat model](docs/threat-model.md); tests of every API route for signed-out callers, viewers, operators, API tokens and a model's session; the agent's rules against 170 known escapes and 20 000 random variations; `pip-audit` and `npm audit` in CI. **Found and fixed:** the agent let a taken-over service user become root in eleven ways (a program from `/tmp`, `cat /proc/self/root/…`, `ip netns exec`, apt hooks, `systemctl link`, host folders or `--privileged=true` in containers, `podman --runtime`, bind-mounted volumes, `restic dump`); the screen route checked its role by hand. **Live** on 2026-12-01: 495 commands of the lab's agents during normal work, none refused; the eleven escapes refused by the live agent |
| Standard interfaces: signed webhooks, metrics, schemas, SBOMs | done | unit tests incl. the Standard Webhooks example vector; **live** on 2026-12-01: a webhook from the lab verified by the official `standardwebhooks` library, a tampered copy refused; `/metrics` from a lab controller checked by Prometheus's `promtool`, which found a wrongly typed counter and timestamps rounded to 6 digits (fixed; CI now runs promtool); built-in adapters valid by the published JSON Schema |
| OpsTend as MCP server (both protocol generations) | done | unit tests, browser test; **live** on 2026-11-30 with certificate checking: official SDK 2.3 (2026-07-28 and 2025-11-25) and SDK 1.30 (2025-11-25); an AI-prepared job waited, could not be approved with the AI access, ran after a person approved it; certificate renewed on an install upgraded from 0.26.3 |
| Host management through Zorec and scoped automation ([#212](https://github.com/grethel-labs/opstend/issues/212)) | done | **Live** on disposable Debian 13 VMs on 9 December 2026. A signed-in admin installed, edited and removed a node in Chromium and saw a free name proposed when the hostname was taken. Scoped REST installed another node with its short hostname. An unscoped request and a mismatched fingerprint were refused. MCP waited for approval in Careful mode and edited and removed the joined node in Full automation. The removal preview blocked removing the leader. |
| Zorec calls tools over the internal MCP server | done | unit tests incl. the wire formats of OpenAI-compatible servers, Ollama and Claude; **live** on 2026-11-30 with Qwen 3.6 35B: answers in 2-5 s after looking things up, a restart offered as a button. Found and fixed live: it called the backup schedule a backup, and a security question took 27 s on 171 findings (now 3 s). Found by tests: model errors left the MCP client wrapped and would have been server errors; questions matching a rule never reached the model. Ollama and Claude were not tried live |
| Zorec as an agent for other agent systems (`ask_zorec` over MCP, A2A 1.0, a plugin and skill for Hermes Agent) | built | unit and API tests (rights per access, approval, audit, external permission, limits, A2A methods and errors); end-to-end against `opstend demo` over HTTPS with the official MCP SDK (both protocol generations) and an A2A client; Hermes Agent 0.23.3 against `opstend demo` on 2026-12-04: its MCP client connected with the certificate file and called `ask_zorec`, the plugin validated and its skill loaded, its A2A client got answers in one conversation. On lab machines on 2026-12-05, with Hermes Agent 0.23.3 and a 35B model: MCP connected and listed every tool; `ask_zorec` prepared a real job from an application's name, a person approved it and it ran; an unknown application and a plain question ended with "Nothing was prepared"; a look-only access was told so with the page link; Hermes' own A2A tool got a completed task; the audit log held the question, each tool Zorec called and the approval; switching agents off refused MCP and A2A; the 20th question in five minutes got 429 while another access kept working; a revoked access got 401 |
| Zorec as an agent in Paperclip ([#247](https://github.com/grethel-labs/opstend/issues/247); connector for Paperclip's `process` adapter, `request_id` for `ask_zorec`) | built | unit tests; **live** on 2026-12-13 on two lab VMs (Paperclip 2026.1207.0, OpsTend from the branch, a stand-in model, not a real one): the issue's example from assignment to a restart that a person approved in OpsTend and the verified readback in the same issue; a failed restart reported with its next step; a rejected preview; a run cut off after the job (state deleted) asked again and got the same job, no duplicate, one comment; an opt-in incident issue opened and closed on recovery; a scheduled review; a revoked access ended at once; a look-only access only proposed. Not yet: a real model, the HTTP adapter, a rolled-back change and two companies on one fleet were not run live |
| Backups outside the fleet (restic; S3 or SFTP) | done | unit tests, browser test; **live** on 2026-11-30 against Garage (S3) and an SSH server on a VM outside the fleet: all six applications with data copied by themselves; a wrong host key refused; no readable data on the server; a backup deleted locally was brought back from S3 and restored, the database as before. Found and fixed live: copies in parallel failed on the repository lock; the pause after one copy held up the next one; a change of storage did not copy again |
| Verification of copies outside the fleet, protected newest verified copy, recorded recovery drills (#263, #259) | done | unit tests with real restic, browser test; **live** on 2026-12-13 on a lab VM against Garage (S3): after each copy the application's backup and OpsTend's own state copy were read back, compared with the recorded checksum and marked verified by themselves; a damaged object was found by a thorough check and reported (job failed, record, Off-site page, inventory); with five newer unverified snapshots and `keep-last 2` the verified copy stayed; it was brought back by its whole snapshot name, a prefix was refused; a drill was recorded with recovery point and time and shown in the web app. Open: restore after the repository was repaired, PBS, full drill on fresh hosts |
| Actions that nobody carries out | done | **Correction:** until 2026-11-30 an application action missing from the live code was reported as done although nothing happened; found live while building the off-site copies, now an error, and a test checks that every action is handled |
| Trust chosen apart from location (managed or fully trusted); setups checked by tests | done | scenario tests; **live**: an external node added as fully trusted got a vote and the CA key 40 s after a local voter stopped, a change committed through the VPN; added again as managed it holds no CA key |
| System services and applications in their own colours; online demo; write your own adapter | done | unit and browser tests; the published demo clicked through |
| Automation rules apply to waiting jobs | done | unit test; **live** on 2026-11-30: found with real Debian security updates; after the fix, the waiting update ran as soon as the window was open. **Correction:** until then a job the rules had scheduled for the maintenance window kept that time and ran whatever had changed since - also with the kill switch on |
| Checks behind free-form jobs | done | unit + API tests. **Correction:** until 2026-11-29 someone with operator rights (for example an operator API token) could create jobs directly that skipped the checks of their pages: point an application at any stored secret, "recover" a running application so that fencing removed the original, or restore another application than the preview named. Update; if operator tokens were given to others, change stored passwords and keys |
| Removing machines, certificate checks per request | done | unit tests + **three real processes**: a removed node with its still-valid certificate is refused on five endpoints of both others and learns it was removed; **live**: a stale lab node removed |
| Certificate renewal, CA key on all voters | done | three real processes + **live** forced renewal. **Correction:** until 2026-11-29 node certificates (90 days) were never renewed, so every cluster would have stopped 90 days after setup, and only the first node could add nodes. **Upgrade every node before its certificate ends** (`openssl x509 -enddate -noout -in /var/lib/opstend/cluster/node.crt`) |
| Application backups: nightly to another host, restore tests in a sealed sandbox, restore with a safety backup first, retention | done | unit + API tests; **live** with Miniflux + Postgres (67 MB): stopped 0.8 s; a feed added later was gone after restoring; a backup with one file removed failed its test with the cause quoted and "needs you"; a scheduled backup and its restore test ran without anyone |
| Local backups that store only what changed (a restic repository per application on the keeping host, two passes that send only changes over mutual TLS, password sealed in OpsTend's store, backups of 1.0 still restored) | done | unit tests, browser test, real restic 0.14.0 and 0.20.0 in CI (8 MB of data: the second backup sent 28 bytes and added 3–5 kB); **live** on lab machines with builds of PR #170: two backups added 13.6 MB, then 0.42 MB, the application stopped about 1 s each time; restore tests, restoring, deleting, the way back before an update and the copy outside the fleet worked. **Found and fixed live**: a copy brought back from outside took over the record of a backup that was still kept, and its snapshot stayed behind unseen (1.0 did the same with folders); a copy brought back is now a backup of its own. Leftovers were looked for only where the next backup was kept; now every machine is asked once a day and after a start: retested on 2026-12-06 on 11 nodes, the leftover of the earlier bug was removed within 10 minutes of the update, and a planted folder without a record was shown as found and deleted through the app |
| Job dispatch (one job per application at a time) | done | unit tests. **Correction:** until 2026-11-29 an approved job started beside whatever else ran on the same application (found live: two restore tests broke each other), and only the leader's page showed what needs a person |
| Containers on Debian 13 / Ubuntu 24.04+ (AppArmor) | done | **Correction:** until 2026-11-29 every image that switches users with gosu (Postgres, MariaDB and many more) hung forever on such hosts, so most applications with a database never started; only single-container apps had been tested. Fixed with OpsTend's own container profile; **live**: Postgres starts and shuts down cleanly with no-new-privileges and AppArmor on |
| Application health checks and self-repair | done | unit tests; **live**: a stopped, a frozen and a deleted container each repaired without anyone, working again after 100–114 s |
| Workload isolation (host firewall, allowlist proxy, explicit LAN access) | done | unit tests; **live**: from containers the host, other nodes and the Proxmox API are unreachable; firewall set before containers after a reboot. **Correction:** before 2026-11-29 containers could reach their host and the LAN, and the allowlist proxy ran out of memory |
| Adapters built with AI (draft, rules, sealed trial, improvement from results, approval) | done | unit + browser tests; **live** with Qwen3.6-35B on the lab: linkding (5 attempts, 2 min) and Miniflux with Postgres (4 attempts, 2.5 min), approved, installed, signed in with the chosen password; from a running trial the host, other nodes, Proxmox, the model server and the internet were unreachable and nothing was left behind |
| Drafting from a repository without AI (rule-based analyzer) | partly | unit + browser tests |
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
| Vulnerability data as a slot (the advisories service run by OpsTend or elsewhere; until December 2026 also a built-in lookup) | done | unit + API tests; **live** on 2026-12-04 with OpsTend 0.42.3: advisories 0.2.0 run by OpsTend on a lab node, a full scan of five hosts and eleven application images through the service in 20 s, every target checked, data 2.8 hours old |
| Vulnerability data only from the advisories service (set up by itself, switch job for fleets that used the built-in lookup, application advisories through the service, *unavailable since …* everywhere, category *system* in the policy) | built | unit + API + browser tests (desktop and phone width); **live** on 2026-12-06 with a development build on an eleven-node lab fleet that used the built-in lookup: the switch job mirrored only what the fleet runs (Debian, Alpine, openSUSE and the languages; first load 1 min 42 s, 442 MB downloaded, 0.7 GB of disk), a host without room was refused before installing, a stopped service showed *unavailable since …* and was scanned again a minute after OpsTend restarted it, and Arch updates were told apart as `arch-audit` does with a pre-release build of the service. Not live yet: moving the service to another host |
| Public entries (Caddy on an entry node, ACME, withdrawing live) | done | unit tests, real Caddy against Pebble in CI; **live** on a build of the branch (see PR #138) and again on 2026-12-04 with OpsTend 0.42.3: entry set up on the node at another site, an application at home published, HTTPS answered, HTTP redirected with 308, security headers; withdrawn (no connection), restored, removed (no connection, nothing left). On 2026-12-10 a controlled finding triggered automatic withdrawal with real Caddy and Podman on a Debian VM on the lab server. The app stayed up and the other route answered. Since 13 December 2026 two applications of a real fleet run behind the entry with certificates from Let's Encrypt and public DNS (#219). Not live: a router forwarding 80/443 |
| The model service run by OpsTend (grethel-labs/inference from its adapter, models from a fixed table, or the AI gateway) | done | unit + API + browser tests; **live** on development builds of PR #139: inference 0.1.0 with qwen3-0.6b installed in one job, Zorec answered with it, going back restored the previous models; on 2026-12-04 with OpsTend 0.42.3: the AI gateway 0.2.0 as the model service, Zorec connected through it; on 2026-12-12 (#278) **one step** on a lab VM without a GPU: Inference 1.5.0 engine with qwen3-0.6b sized to 16384 tokens and the gateway installed and wired in one job, checks 2/2 each, Zorec answered through the gateway with the engine's context and a 4096-token reply budget. Sizing for GPUs (GTT/VRAM) is unit-tested only |

### Lab reference (verified on 2026-11-28)

| Item | Result |
| --- | --- |
| Model server | Strix Halo (Radeon 8060S, 128 GB unified memory), llama.cpp b12835 on Vulkan/RADV |
| Qwen3.6-35B-A3B (UD-Q4_K_XL, MTP) | 70–95 tokens/s generation, ~1,300 tokens/s prompt processing at 20K tokens, 256K context; passes all model-search checks |
| Gemma 4 26B-A4B (Ollama, ROCm) | passes the checks at 32K context; slower and not reliable beyond its window |
| Zorec answer (fleet question, 131K window) | 6–8 s including page navigation and a diagram |

## Archived

The previous implementation (Steward/RC1) is kept at tag `archive/rc1-steward`.
