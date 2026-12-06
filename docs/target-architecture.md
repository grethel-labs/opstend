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

Everything the system needs is a **slot** with a replaceable provider: built in, run by
OpsTend as an application, or your own external one. **Applications → System services**
shows for each slot what fills it now, which applications offer it and whether OpsTend
uses each of them. *(exists)* marks what works today, *(not built)* what does not; the
[roadmap](https://github.com/grethel-labs/opstend/blob/main/ROADMAP.md) has the status.

| Slot | Built in (fallback) | Run by OpsTend | External |
| --- | --- | --- | --- |
| Remote access | WireGuard hub inside the OpsTend nodes *(exists)* | NetBird *(not built)* | your own WireGuard server, or hosts already connected through any VPN *(exists)* |
| Secrets | encrypted store in the cluster *(exists)* | OpenBao *(exists)* | your OpenBao or HashiCorp Vault *(exists)* |
| Identity (users, groups, sign-in) | OpsTend's own accounts *(exists)* | FreeIPA as directory, authentik for sign-in *(not built)*; an OpenID Connect provider you run as an application is used like an external one *(exists)* | any OpenID Connect provider, groups mapped to roles *(exists)*; an LDAP directory *(not built)* |
| Certificates and DNS | cluster CA for OpsTend only *(exists)* | FreeIPA *(not built)* | your CA and DNS *(not built)*; published applications get certificates from any ACME authority, see *Public entry* |
| Time | each host's own time service *(exists)* | an NTP service *(not built)* | your NTP server *(not built)* |
| Notifications | Web Push to the browsers you allow *(exists)* | an ntfy server from an adapter *(exists)* | ntfy, e-mail (SMTP) or a webhook *(exists)* |
| AI model | none: Zorec works without *(exists)* | the model service on your hardware, or the AI gateway *(exists)* | an external API *(exists)* |
| Credentials for AI | none | the credential broker *(not built)* | none |
| Backups | every night to another host of the fleet *(exists)* | none | a copy outside the fleet on S3 or SFTP *(exists)* |
| Vulnerability data | OpsTend asks osv.dev, KEV and EPSS itself *(exists)* | the advisories service *(exists)* | advisories run elsewhere, or a service of your own with the same contract *(exists)* |
| Shared storage | none | a storage pool *(not built)* | none |
| Public entry | none: nothing is published *(exists)* | Caddy on an entry node, certificates by ACME, open or limited to address ranges, without sign-in in front *(exists)* | your own reverse proxy; OpsTend lists the routes for it *(exists)* |

**Why the built-in providers stay.** Every slot keeps its built-in provider, also when
an application fills it: OpsTend must be able to manage and repair the fleet while a
service application is down, and restoring a service must never depend on that
service. So the WireGuard hub runs inside the OpsTend nodes, the encrypted store in the
cluster keeps OpsTend's own secrets and its way into OpenBao, OpsTend's own accounts
keep working next to any sign-in provider, and the cluster CA covers OpsTend only.

1. **No chicken-and-egg.** Whatever restoring a service needs is never only inside it.
   Access to OpenBao stays in the built-in store; a local emergency account works without
   the identity service.
2. **A service that fails leaves management usable**, and OpsTend says what is
   unavailable.
3. **Switching providers is a job** with a preview, a check and a way back.

An adapter declares what it **provides** (`provides: [<slot>]`), and each slot has a
contract that anything filling it must keep
([Interfaces → Slot contracts](reference/interfaces.md#slot-contracts)). Services kept in
their own repositories (advisories, inference) ship their adapters and reach OpsTend as
ordinary adapter updates. **Not built:** adapters that declare what they **require**; an
application that requires OIDC getting a client created at the provider, filled in and
removed with it; identity groups mapped to the roles of applications (they map to
OpsTend's own roles); VMs as a runtime for services.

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
4. Slots in the adapter format (`provides` and a contract per slot: done); identity
   (OIDC sign-in to OpsTend with groups, the emergency account stays: done), OpenBao
   (done), the model service (done), the credential broker (not built), `requires` (not
   built).
5. FreeIPA and authentik as services run by OpsTend (not built). FreeIPA in practice
   needs its own VM, so VMs must become a runtime for services.

## OpenBao

Built: OpenBao run by OpsTend or your own OpenBao or Vault, with both ways of unsealing
and permissions per node ([Secrets and OpenBao](secrets.md)).

**Unsealing.** OpenBao starts sealed after every restart. Both ways exist:

- **Automatic** (default): OpsTend unseals it. Convenient, but whoever takes over a
  controller can then open OpenBao too.
- **Manual:** a person unseals it. Safer, and still easy: a message to the phone, one
  page to paste the key (OpsTend only passes it on and never keeps it), one key or
  for example 2 of 3 shares with the progress shown, and the list of applications that
  wait.

**Permissions per node, in the web app.** By itself a node gets only what the
applications on it need, and that moves with them. A person grants anything more, per
node and area, to read or to read and change, with a warning for external nodes. Each
node shows what it may do and why; grants and use are logged. Taking a grant away stops
future access. What was already read may still be on the node, so OpsTend then asks to
change the secret.
