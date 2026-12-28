# What OpsTend is

**English** · [Deutsch](de/konzept.md) · [Français](fr/concept.md) · [Italiano](it/concept.md) · [Español](es/concept.md)

**OpsTend is a self-managing system for a fleet of computers.** Servers, mini PCs, virtual
machines and containers – at home, in the office, on a rented server – run as one system.
It watches itself, repairs, updates and secures what runs on it, and asks you only when a
person should decide.

The goal is that running many computers in several places takes no more effort than
running one:

1. **You add a machine.** It joins the fleet and takes over its share of the work.
2. **You add software.** An adapter – built with AI – connects it to OpsTend: installing,
   settings, monitoring, updates, backups, control and adapting it to your environment.
3. **The fleet looks after it.** Problems are noticed and fixed, within rules you set.
4. **A break-in stays inside.** Software runs sealed in and cannot reach the system around it.

![The idea: one app, a cluster that watches, decides and acts, sites with sealed applications and their adapters](diagrams/concept-light.svg)

The picture shows the idea. How far each part is today is listed below – this list is the
project's single source of truth, and it only counts what runs on real systems.

<!-- generated:pillars (scripts/docs_reference.py) -->

<a id="fleet"></a>

## One fleet, across sites

*✅ works* · Servers, mini PCs, VMs and containers at home, in the office and on a VPS are operated as one system from one simple app.

**Works today**

- Add Linux machines (any distribution and architecture) and Proxmox VE by network search, one login, a file (`opstend apply`) or the API.
- A machine at another site only carries out - it gets the same updates, backups and applications, cannot decide anything about the others, and holds neither the cluster's data nor the key to its secrets.
- Machines elsewhere join through OpsTend's own WireGuard service (movable, fails over by itself), your own VPN server, or any VPN they are already in.
- Several nodes share the work; the cluster survives the loss of its leader. Proxmox nodes can be joined into an HA cluster.
- Machines can be removed; their certificate is refused from then on. Certificates renew themselves.
- One web app for phone and desktop, in English, German, French, Italian and Spanish. Its browser tests run in Chromium, Firefox and Safari's engine (on Linux, not on real Macs, iPhones or Windows PCs).
- Network sources share one interface, and several at once are joined by MAC address, LLDP and address. A Linux machine that routes between networks shows its networks, VLANs and DHCP clients, and traffic between them is blocked or allowed again as a job.

**Not yet**

- OPNsense, OpenWrt, MikroTik and SNMP were tested on virtual machines, not on hardware switches, firewalls or access points; UniFi inventory via both APIs ran on a real console; UniFi write actions have not been verified on hardware.
- For now OpsTend manages Linux only. Windows and macOS machines are not managed; they are for operating OpsTend in the browser.
- Rights per site (who may operate which location).
- SNMP, OPNsense, OpenWrt and MikroTik only read; changes go through UniFi and Linux routers.

<a id="self-maintenance"></a>

## Servers and applications maintain themselves

*🟡 partly* · OpsTend notices problems and fixes them on its own, within rules, budgets and a kill switch you control.

**Works today**

- Every node checks its applications every 30 seconds; after three failures OpsTend restarts them, or deploys them again when parts are gone. Restarts that do not help become rarer – after three, the next one waits 1, 3, 6, then always 12 hours – and you are told why.
- A node that hears no controller for 90 seconds looks after its own machine only, within the automation rules, keeps a journal of what it did and hands it to the cluster's log when it is back. Tested with three OpsTend processes and on lab machines, also when a node restarts while cut off.
- Failed nodes lose their roles to healthy ones; the VPN service moves by itself.
- Security scans of Linux hosts, ranked by what is actively exploited; security updates run as jobs in the maintenance window. Updates are looked up and installed on Debian, Ubuntu, AlmaLinux, Fedora, openSUSE, Alpine and Arch, tested with real updates on lab machines.
- OpsTend updates itself from the app, one controller at a time with the leading one last, with signature check and going back when the new version does not answer. Tested on lab machines with two published releases.
- The newest backup of every application is copied to storage outside the fleet (S3 or SFTP), encrypted, sending only what changed, and can be brought back. Tested with S3 and SFTP on lab machines.
- Copies outside the fleet are read back and compared with what was recorded when they were sent (after each copy and every week, or on demand); the newest verified copy of each application and of OpsTend's own state is kept when old copies are thinned out, and a copy that fails the check is reported. Restores name their copy by its whole snapshot name. Recovery drills are recorded with the recovery point and time they reached. Tested live against S3 (Garage) on a lab machine, including a damaged object.
- OpsTend saves its own state, encrypted for a recovery code only you hold, to every node and, with storage outside the fleet set up, outside it. With one controller left it carries on; with none, it is restored onto a new machine. Applications whose data is gone are never started empty. Both ways tested on lab machines, also after losing a whole site.
- Applications are backed up every night to another host, with a stop of a few seconds at most for small data; OpsTend restores the newest backup in a sealed sandbox to prove it works, and can put an application back to any backup.
- On your own machines too, each backup stores only what changed, encrypted with restic on the host that keeps it, and only what changed crosses the network.
- Applications update themselves - rebuilt images and fix releases in the maintenance window, newer versions after asking. Each version must first work on a copy of the data; if it fails for real, data and the exact old version come back. Tested live, including a database migration.
- Each offered version of an application shows its release notes since the running version, from the public GitHub, GitLab.com or Codeberg repository its image or adapter names, with Markdown changelogs as a fallback, with lines about breaking changes, migrations and security marked. Security advisories of the application itself (GitHub and OSV) that the running version is in become findings ranked with the scan's, and make an update that fixes them more urgent - a newer version still waits for you.
- When a host is gone for 10 minutes, its applications can start on another host from their backups, after asking or by itself. A host that returns stops its old copy and keeps its data. Tested by powering off a machine.
- If no other host qualifies, the incident names the available hosts and explains what each lacks. A real network outage between two Linux nodes confirmed that the incident appears and clears when the host returns.
- Security updates are told apart on every supported distribution - apt and dnf mark them, openSUSE Leap through its security patches; on Alpine, openSUSE Tumbleweed, Arch and Arch Linux ARM OpsTend compares each update with its vulnerability data. When that data cannot be reached, the host says so and nothing is installed as a security update. Arch, which supports only complete upgrades, upgrades completely when a security update is waiting.
- Before a host update OpsTend takes a way back - a Proxmox snapshot when the host is a VM or container of a Proxmox VE it manages, a snapper snapshot on openSUSE - and goes back to it when the package manager fails, the host does not answer after the update, or a service fails that did not fail before. On a Proxmox guest that runs an OpsTend node, the node first lends its vote and the applications stop, so going back loses no decision of the cluster and no application data; this is tested with real cluster processes and on lab machines, also when the update fails and when the node leads the cluster.
- Ubuntu 24.04 with an opted-in ZFSBootMenu setup can boot a copy of the pre-update root while keeping OpsTend and application data on separate datasets. Tested in a lab VM after a failed package update.
- When the automation policy allows it, a known exploited vulnerability can trigger withdrawal of an application's public entry. Verified on a lab machine with a controlled finding and real Caddy.
- For a pinned image with a floating tag, OpsTend can match application advisories when its verified OCI revision identifies a single release version on GitHub.

**Not yet**

- Hosts without managed Proxmox, Snapper or the supported ZFSBootMenu layout have no way back. A ZFSBootMenu host whose agent stays unreachable needs recovery from its console. Physical hardware is still unverified.
- Storage locations (several backup targets of the kinds S3, SFTP, WebDAV, rclone, Internxt and restic REST server, each with a way to recover from it) ran on lab machines on 13 December 2026 with SFTP, WebDAV, an rclone remote and a restic REST server, including recovery on a new machine. Internxt has not been tried with a real account yet and needs an Internxt plan that allows rclone.
- On Arch Linux ARM, packages that only it builds (its kernels, board and own-repository packages) have no vulnerability data: they are listed as not covered and their updates are not told apart.
- Advisories still require an exact version from the image or its verified GitHub revision.
- Publishing an application through an entry node runs on a real fleet with certificates from Let's Encrypt and public DNS; a router that forwards ports 80 and 443 to an entry at home has not been tried.
- Publishing a virtual machine, a host or a private address, and forwarding TCP and UDP ports from the entry, are tested with stand-ins only, not yet on real hosts.
- The checks of Proxmox VE itself (its firewall, second factors, API tokens, backups and OpsTend's role) and its firewall as a read-only network source ran on a lab Proxmox VE 9.2.2 (14 December 2026) and are tested against answers recorded there. The lab firewall had no rules yet, and the update of OpsTend's role has not had its first approved run.

<a id="adapters"></a>

## Any software, through adapters built with AI

*🟡 partly* · An adapter connects a piece of software to OpsTend, so that it can be installed, watched, updated, backed up, controlled and adapted like everything else. AI writes it.

**Works today**

- A model writes the adapter from a GitHub repository or pasted instructions, runs it in a sealed sandbox and improves it from the results until its checks pass. A person approves it before it runs in operation. Tested with a local Qwen model on real hosts, for example Miniflux with its database.
- A curated catalog; each adapter describes settings, resources, devices, network access and health checks. The checks drive monitoring and repair.
- An adapter can specify host requirements for the whole application and for individual services. OpsTend explains why a host does not qualify. Placement and deployment were tested on two Linux nodes.
- Without AI, a first draft from a repository's container files, made with fixed rules.
- A catalog application can be tried without production data, credentials or network access. The job reports the exact image digests, the target architecture and the adapter checks. Verified with Whoami and Paperless-ngx with Redis on a Debian lab host.
- Adapters carry what is needed to run the software later - which data to back up, how far updates may go and which maintenance commands it offers. Settings can be changed afterwards, tried on a copy of the data first.
- The build reads documentation pages on other web sites that the person names or the README links to - public addresses only, as text, for the model as information, never as instructions.
- When a project publishes no image, OpsTend builds it from the repository's Containerfile at an exact commit, sealed in, reaching only hosts a person approved through an outbound proxy. The image is scanned, runs by its ID and travels between hosts over OpsTend's own connection; newer release tags are offered as updates, built and tried on a copy first. Build, sandbox start and image transfer tested on two Linux nodes in the lab.
- When no native builder has room, a host with QEMU can build for a Linux amd64 or arm64 target. An amd64-to-arm64 build was imported by image ID and run in a sealed ARM64 lab VM.

**Not yet**

- Images built from source come from GitHub, GitLab.com, Codeberg and forges you name (Forgejo, Gitea, GitLab), also from private repositories with a read-only token that only the building host reads. Updates of such a source are not looked up yet.

<a id="isolation"></a>

## Sealed environments – a break-in stays inside

*✅ works* · Software runs encapsulated, so that a taken-over application cannot reach the system around it.

**Works today**

- Each application runs in containers with their own user namespace, without privileges, with resource limits and its own network.
- A host firewall closes that network - towards its host only DNS; no access to your local network, VPNs or other applications unless you allow it, and never to its own host.
- Outbound access can be limited to named hosts; devices such as GPUs or USB need your approval.
- Machines at other sites reach only OpsTend through its VPN unless you allow more. Secrets are encrypted, and their key can be replaced; the web app runs without root.

**Not yet**

- VMs and containers you create yourself in Proxmox or libvirt use your networks as you configured them.
- A kernel flaw that breaks out of a container also breaks this boundary; run software you do not trust at all in a VM.

<a id="control"></a>

## You stay in control, with or without AI

*✅ works* · Every change is a job you can read before it happens. The assistant Zorec helps, but nothing depends on a language model.

**Works today**

- Preview, approval (by you or your policy), execution, check and rollback for every change, with a tamper-evident log.
- Automation rules with budgets, pauses, maintenance windows and a kill switch.
- Zorec explains, shows, fills in and prepares jobs, with local models or cloud providers, and with permissions you choose. Models that can call tools look facts up themselves, through the same tools other AI programs get. Zorec guides administrators through adding, editing and removing hosts.
- Other AI programs connect over the Model Context Protocol, current and earlier versions, to look, ask Zorec and prepare jobs; they cannot approve one or see a secret. With Full automation and a grant for the exact operation and host, server policy can authorize host changes through HTTP or MCP.
- Paperclip companies can assign work to Zorec through a connector on Paperclip's process adapter (tested with Paperclip 2026.1207.0). Zorec's answers, the jobs it prepares and their outcome come back into the issue; a person still approves in OpsTend.
- Signing in can require a second factor from an authenticator app, with recovery codes.
- Your phone hears about problems and waiting decisions - in the browser (Web Push), through ntfy, by e-mail or a webhook; a waiting change can be approved right from the message, once, through a signed link.
- Everyone has an own account (viewer, operator or administrator); changes to an account count at once on every node.
- An administrator controls whether a gateway may use a fallback provider during a local model outage, per application and model. The fleet-wide switch was tested on a live gateway.
- A gateway can use an AI engine on another host over TLS with its own key and restricted engine ports. A local model answered through this setup on two Linux nodes.
- New fleets select Grethel Labs Directory for private Linux identities, DNS and certificates at setup. A prepared deployment can be activated as an OpsTend system service. You can choose your own FreeIPA server or skip it.

**Not yet**

- Rights per site - a role counts for the whole fleet. Passkeys.

<!-- /generated:pillars -->

## What OpsTend is not

- Not a dashboard that only shows graphs: it acts, and every action is checked.
- Not a general cloud or Kubernetes platform: it is made for homelabs, small offices and
  small fleets, on ordinary Linux machines and Proxmox.
- Not dependent on a vendor or an AI service: the fleet keeps working without a language
  model; AI makes it easier.
