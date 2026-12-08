# Target architecture: core, services, applications

This page describes **where** OpsTend is going. What works today is in the
[roadmap](https://github.com/grethel-labs/opstend/blob/main/ROADMAP.md); nothing here
counts as done until it says so there. The owner's version in German is
[Zielbild](de/zielbild.md); change both together.

## Three layers

| Layer | Contents | Rule |
| --- | --- | --- |
| **Core** | controllers, the agent on every host, jobs, adapters, policy, web app | Runs on its own. No service below is needed to manage or repair the fleet. |
| **System services** | VPN, secrets, credential broker for AI, identity, certificates and DNS, time, public entry, AI model, backup storage | Applications themselves (containers or VMs) that OpsTend installs, backs up, updates and seals like any other. Independent applications may use them too. |
| **Independent applications** | everything else | May use services and may offer them. |

## Slots instead of fixed dependencies

Everything the system needs is a **slot** with a replaceable provider: built in (the
fallback), run by OpsTend, or your own external one.

| Slot | Built in | Run by OpsTend | External |
| --- | --- | --- | --- |
| Remote access | WireGuard hub *(exists)* | e.g. NetBird | "already connected" *(exists)* |
| Secrets | none: only OpsTend's own access data, which opens and restores OpenBao | OpenBao, set up by itself *(exists)* | your OpenBao or Vault *(exists)* |
| Identity (users, groups, OIDC/LDAP) | own accounts *(exists)* | FreeIPA as directory, authentik for sign-in | any OIDC or LDAP provider |
| Certificates and DNS | cluster CA for OpsTend only *(exists)* | FreeIPA | your CA and DNS |
| Time | the operating system's | an NTP service | your NTP server |
| Public entry | none: nothing is published | Caddy on an entry node, open or limited to address ranges, without sign-in in front | your proxy |
| AI model | none: Zorec works without *(exists)* | model service on your hardware | external API *(exists)* |

1. **No chicken-and-egg.** Whatever restoring a service needs is never only inside it.
   OpenBao holds the secrets of applications and services; OpsTend keeps only its own
   access data built in - what it needs to sign people in, reach and change hosts,
   notify, restore backups, and open or restore OpenBao. A local emergency account works without the
   identity service.
2. **A service that fails leaves management usable**, and OpsTend says what is
   unavailable.
3. **Switching providers is a job** with a preview, a check and a way back.

An adapter declares what it **provides** and **requires**, which services of the fleet it
**uses** (OpsTend gives it their address and a key of its own; see
[Services an application uses](reference/interfaces.md#services-an-application-uses)), and whether it runs as
containers or as a VM. An application that requires OIDC gets a client created at the
provider, filled in, and removed with it. Identity groups map to roles, including
OpsTend's own. A service kept in its own repository ships an adapter manifest and a few
uniform operations (validate, plan, apply, health, backup, restore, upgrade, remove),
which become ordinary jobs.

## Credentials that AI uses without seeing them

A **credential broker**, a sealed system service, sits between the secrets slot and
anything AI (Zorec or other agents, e.g. over MCP). The AI never receives a value, only
permission to have something done:

- **Web requests:** the broker adds the credential and sends the request only to fixed
  destinations, methods and paths, and removes the secret from the answer.
- **Databases and the like:** short-lived credentials, with the broker holding the
  connection.
- **Not:** arbitrary commands with the secret in an environment variable. A command the AI
  chooses could print or send the value in disguise.

Each permission names who, where, what and for how long; writing may need approval; all of
it is logged.

## System services in OpsTend's own containers

Decided on 6 December 2026: system services run as OpsTend's own containers wherever that
is possible and sensible, and OpsTend uses them itself. There is no double upkeep: a slot
that a container run by OpsTend fills gets no built-in twin. Providers elsewhere stay
selectable.

- **Vulnerability data** is the first slot built this way: the advisories service, which
  a new installation sets up by itself, or your own elsewhere. OpsTend's direct lookup
  (osv.dev, KEV and EPSS asked by the leader) is removed, together with its fallback.
  Without the service there is no data, and OpsTend says since when and why; known
  findings and the protective steps that rest on them stay. Repairing or moving the
  service needs no vulnerability data, so rule 1 above holds. See
  [Vulnerability data](vulnerability-data.md); the status is in the roadmap.
- Self-management sets up and repairs such services in the policy area **Set up and
  repair system services**; with *Careful* it waits for an approval, and the automation
  settings offer it right there. A switch that changes how an existing installation works
  (from the removed lookup to the service) always waits for one.
- The other slots follow one at a time; until a slot is switched, its row in the table
  above stays as it is.

## Installing the AI service without AI

The model service is an independent application that fills the AI slot. It is a
**curated adapter shipped with OpsTend**, not one built by AI: OpsTend checks the
hardware, offers models from a fixed table and downloads them by digest. Zorec is
rule-based until then. Setup offers **no AI, run it here, or an external API**. The
service holds no secrets and can trigger nothing in the cluster.

## Network sources

UniFi is **one** network source among several. Each declares what it can read (devices,
ports, LLDP neighbours, networks, clients, firewall rules, port forwards, DHCP leases)
and change (restart, firmware, PoE, port profiles, VLANs, blocks). The network map and
checks use only these general terms, several sources at once are joined into one
picture, and the app offers only what a source can do. Every source says how it was
tested. Code that changes a network never comes unreviewed from AI.

**Built:** the common contract; UniFi and the Linux router on it; SNMP, OPNsense,
OpenWrt and MikroTik reading through their official interfaces; adding any of them in
the web app; the merge ([network sources](network-sources.md)). **Not built:** changes
through SNMP, OPNsense, OpenWrt and MikroTik (a change needs a documented interface and
a test on a real device); UniFi through Ubiquiti's official Network API, which offers no
firewall rules and port profiles.

## Applications that belong together

- **Bound** (an application and its database): one group, backed up at the same moment,
  restored, moved and recovered together and updated in order. Inside one adapter this is
  already so.
- **Connected** (for example a service that only collects data): a separate application
  with a **connector** (target, port, credential). When the target moves, only the
  connector is reconfigured and checked.

Every path stays explicit, narrow and visible, also across hosts.

## How much a node is trusted

| Level | Which | May and holds |
| --- | --- | --- |
| **Controller** | only nodes you choose, for example at home | decides, holds cluster data and keys, serves the web app |
| **Member** | your own machines at home | as today |
| **Managed** | default for external machines | carries out and reports about itself |

Managed nodes get the **same control** as every other node: updates, patches, backups,
applications, consoles. The level is chosen once when adding a node, with the safe
default. People work on a controller; a managed node's web app only points there.

1. **Done:** managed nodes decide nothing and only report about themselves
   ([security](security.md)).
2. **Done:** they keep no copy of the cluster's data and no data key, and receive only
   what their own work needs, so a break-in there stays there.
3. **Done:** choose in the app which nodes may be controllers.
4. **Done:** the data key for stored secrets can be replaced
   ([security](security.md#replacing-the-data-key)).

## Order

1. ~~Managed nodes without a data copy and key; selectable controllers~~ (done).
2. ~~Network source interface: UniFi and the Linux router on it; SNMP, OPNsense,
   OpenWrt and MikroTik~~ (built; reading only, except UniFi and Linux routers).
3. Application groups and connectors, also across hosts.
4. Slots in the adapter format; first identity (OIDC sign-in to OpsTend with groups, the
   emergency account stays), then OpenBao, the credential broker and the model service.
5. FreeIPA and authentik as services run by OpsTend. FreeIPA in practice needs its own
   VM, so VMs must become a runtime for services.

## OpenBao

Built; see [Secrets and OpenBao](secrets.md). A new OpsTend sets it up by itself as a
system service; an updated fleet is offered the move of its secrets as a job.

**Unsealing.** OpenBao starts sealed after every restart. Both ways exist:

- **Automatic** (default): OpsTend unseals it. Convenient, but whoever takes over a
  controller can then open OpenBao too.
- **Manual:** a person unseals it. Safer, and still easy: a message to the phone, one
  page to paste or scan the key (OpsTend only passes it on and never keeps it), one key or
  for example 2 of 3 shares with the progress shown, and the list of applications that
  wait.

**Permissions per node, in the web app.** By itself a node gets only what the
applications on it need, and that moves with them. A person grants anything more, per
node and area, to read or to read and change, with a warning for external nodes. Each
node shows what it may do and why; grants and use are logged. Taking a grant away stops
future access. What was already read may still be on the node, so OpsTend then asks to
change the secret.
