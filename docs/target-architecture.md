# Target architecture: core, services, applications

This page describes **where** OpsTend is going. What works today is in the
[roadmap](https://github.com/grethel-labs/opstend/blob/main/ROADMAP.md); nothing here
counts as done until it says so there. The owner's version in German is
[Zielbild](de/zielbild.md); change both together.

## Three layers

| Layer | Contents | Rule |
| --- | --- | --- |
| **Core** | controllers, the agent on every host, jobs, adapters, policy, web app; the CA for the nodes' mutual TLS, the bootstrap that opens and restores OpenBao, one local emergency sign-in, the Podman repair path | Runs on its own. Repairing a service container never needs that same service. |
| **System services** | VPN, secrets, credential broker for AI, identity, certificates and DNS, time, public entry, AI model, backup storage | OpsTend's own containers (or VMs where a container is not enough) that OpsTend installs, backs up, updates and seals like any other application, and uses itself. Independent applications may use them too. |
| **Independent applications** | everything else | May use services and may offer them. |

## Slots instead of fixed dependencies

Everything the system needs is a **slot** with a replaceable provider: run by OpsTend as
one of its own containers, or your own external one. **Applications → System services**
shows for each slot what fills it now, which applications offer it and whether OpsTend
uses each of them. *(exists)* marks what works, *(decided)* what the owner decided and
is not built yet, *(not built)* what is planned without a decision; the
[roadmap](https://github.com/grethel-labs/opstend/blob/main/ROADMAP.md) has the status.

**One provider per slot, run as a container** (the owner's decision). System services
run as OpsTend's own containers wherever that is possible and sensible, and OpsTend
itself uses them, so the system is easier to understand. A slot that has a container run
by OpsTend gets **no built-in twin**: no double upkeep of two similar systems. External
providers stay selectable. What stays built in is **core**, not a twin of a service:

- the CA for the nodes' mutual TLS;
- the bootstrap that opens and restores OpenBao: OpsTend's own access data, which it
  needs to sign people in, reach and change hosts, notify, restore backups, and open or
  restore OpenBao;
- one local emergency sign-in;
- the host agent and its Podman repair path, with the backups of every application on
  another host.

Repairing a service container must never need that same service.

Directory, OpenBao and the vulnerability data service are fleet-wide providers. New
nodes inherit the selected provider and any managed workload reference from the cluster.
Jobs to place, move or recover a provider follow its fleet policy. Each node gets its
own agent and cluster certificate.

| Slot | Core (stays built in) | Run by OpsTend | External | Built-in twin |
| --- | --- | --- | --- | --- |
| Remote access | none | the WireGuard hub as a system-service container *(decided)*; NetBird *(not built)* | your own WireGuard server, or hosts already connected through any VPN *(exists)* | the WireGuard hub inside the OpsTend nodes *(exists; decided to move into the container)* |
| Secrets | OpsTend's own access data, which opens and restores OpenBao | OpenBao, set up by a new OpsTend by itself *(exists)* | your OpenBao or HashiCorp Vault *(exists)* | none; a fleet updated from an earlier version keeps its built-in store until the move into OpenBao, offered as a decision, is approved |
| Identity (users, groups, sign-in) | one local emergency sign-in | an identity container that OpsTend itself uses for sign-in *(decided)*; FreeIPA provisioning and authentik for sign-in *(planned)* | private connection to FreeIPA through Grethel Labs Directory; any OpenID Connect provider, groups mapped to roles *(exists)*; an LDAP directory *(not built)* | OpsTend's own accounts *(exist; decided: only the emergency sign-in stays)* |
| Certificates and DNS | the CA for the nodes' mutual TLS *(exists)* | Directory provisioning *(planned)* | private connection to Grethel Labs Directory; your CA and DNS *(not built)*; published applications get certificates from any ACME authority, see *Public entry* | none |
| Time | none | an NTP service *(not built)* | your NTP server *(not built)* | none; each host keeps the time service of its operating system |
| Notifications | none | an ntfy server from an adapter *(exists)* | ntfy, e-mail (SMTP) or a webhook *(exists)* | none; Web Push to the browsers you allow is a channel of its own *(exists)* |
| AI model | none | the model service on your hardware, or the AI gateway *(exists)* | an external API *(exists)* | none: without a model Zorec works by its rules *(exists)* |
| Credentials for AI | none | the credential broker *(not built)* | none | none |
| Backups | every night to another host of the fleet *(exists)* | none | copies outside the fleet to S3, SFTP, WebDAV, a REST server or any rclone remote, such as Internxt *(exists)* | none |
| Vulnerability data | none | the advisories service, set up by OpsTend itself *(exists)* | advisories run elsewhere, or a service of your own with the same contract *(exists)* | none; without a service the page says since when the data is unavailable |
| Shared storage | none | a storage pool *(not built)* | none | none |
| Password manager | none | Vaultwarden from its adapter; OpsTend reads only what is shared with its own account *(adapter exists; reading is being built)* | none yet | none: without one, credentials of subscriptions are entered in OpsTend |
| Public entry | none | Caddy on an entry node, certificates by ACME, open or limited to address ranges, without sign-in in front *(exists)* | your own reverse proxy; OpsTend lists the routes for it *(exists)* | none: without an entry nothing is published |

**Built:** secrets in OpenBao only, with only OpsTend's own access data built in;
vulnerability data from the advisories service only.

**Decided, not built yet:**

- **Identity:** an identity container that OpsTend itself uses for sign-in, with one local
  emergency account.
- **Remote access:** the WireGuard hub as a system-service container.

Until each of these is built, today's built-in provider keeps working and the page of
system services says which one is in use.

1. **No chicken-and-egg.** Whatever restoring a service needs is never only inside it.
   OpsTend's own access data, which opens and restores OpenBao, is core; the local
   emergency sign-in works without the identity service.
2. **A service that fails leaves management usable**, and OpsTend says what is
   unavailable.
3. **Switching providers is a job** with a preview, a check and a way back.

An adapter declares what it **provides** (`provides: [<slot>]`), and each slot has a
contract that anything filling it must keep
([Interfaces → Slot contracts](reference/interfaces.md#slot-contracts)). Services kept in
their own repositories (advisories, inference) ship their adapters and reach OpsTend as
ordinary adapter updates. Adapters also say which fleet services they **use**. OpsTend
gives the application the service address and its own key
([Services an application uses](reference/interfaces.md#services-an-application-uses)).

**Not built:** adapters that declare what they **require**; an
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
4. Slots in the adapter format (`provides` and a contract per slot: done); identity
   (OIDC sign-in to OpsTend with groups, the emergency account stays: done), OpenBao
   (done), the model service (done), the credential broker (not built), `requires` (not
   built).
5. One provider per slot: secrets in OpenBao only and vulnerability data from the
   advisories service only (done); an identity container that OpsTend signs in with and
   the WireGuard hub as a system-service container (decided).
6. Grethel Labs Directory supplies FreeIPA in a Podman container on a dedicated private
   Linux host, with a Rocky Linux VM profile for the native toolkit. OpsTend selects
   Directory by default at first start and connects once given the private endpoint
   and CA fingerprint. Its own cluster CA and emergency sign-in remain independent.
   Provisioning from OpsTend and authentik are tracked in the roadmap.

## OpenBao

Built: OpenBao run by OpsTend or your own OpenBao or Vault, with both ways of unsealing
and permissions per node ([Secrets and OpenBao](secrets.md)). OpenBao is the only store
for the secrets of applications and services; only OpsTend's own access data, which
opens and restores it, stays built in. A new OpsTend sets OpenBao up by itself; an
updated fleet is offered the move as a job.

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
