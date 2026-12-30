# Security

**English** · [Deutsch](de/sicherheit.md) · [Français](fr/securite.md) · [Italiano](it/sicurezza.md) · [Español](es/seguridad.md)

Who might attack and what is left over: [threat model](threat-model.md).

## Trust boundaries

| Boundary | Protection |
| --- | --- |
| Browser → API | HTTPS, scrypt passwords, HttpOnly SameSite=Strict session, CSRF header, role checks (viewer, operator, admin), login rate limit, strict CSP |
| First start | A fresh node can only be set up or connected with its setup code (rate limited, deleted afterwards) |
| Scripts → API | API tokens: shown once; the secret is the private half of a key pair and only the public half is stored; never more rights than their creator has now, cannot manage tokens, open consoles or change where secrets are kept; make connection codes for new nodes or change the automation policy only where an administrator allowed it (Settings, API access); revoked on every node at once |
| API → host | Unprivileged service; root work only through the agent, which allows each program only in the forms OpsTend uses ([threat model](threat-model.md#the-agents-rules)); no shell strings. The agent's socket belongs to the service user alone, and the agent checks the caller's user id |
| Node ↔ node | Mutual TLS 1.3 with the cluster CA; who gets a vote is never decided over the network; a volume or backup leaves a machine only with a one-time ticket from the leader; join tokens are single-use, expire after 30 min and are bound to the certificate request and to what the node says about itself. A joining node sends its request only over a connection pinned to the issuer's web certificate, after the CA from the token has signed for that certificate. The cluster signs its answer (certificate, peers, data key) for that request, so nothing between the two machines can change it |
| OpsTend → Proxmox and network sources | Least-privilege accounts (read-only where a source only reads); HTTPS certificate pinned when added; SNMPv3 signed and encrypted, SNMPv2c only where a person chose it |
| OpsTend → Linux | SSH keys, `StrictHostKeyChecking=yes` with a pinned known_hosts |
| Sources of new services → catalog | A found adapter is untrusted data: read with the rules for your own adapters, images pinned by digest, signed build records verified and shown, only fixed hosts asked with size and time limits, a GitHub token sent only to `api.github.com`. Nothing is installed; a person adds it as a draft, which runs in sandboxes until an administrator approves it. A newer release of an approved or built-in service replaces it by itself only when its images are signed by its own repository and it may reach nothing more; otherwise an administrator approves it, and applications still get it as a tried update. ([details](adapters.md#services-their-projects-publish)) |
| Adding a host | The person confirms the SSH host key or certificate fingerprint first; the password or key is used once, kept in memory only and never replicated |
| External host → your network | The VPN hub's firewall lets it reach only OpsTend's two ports unless you allow your whole network for it; a taken-over VPS does not open your LAN |
| VPN configuration (root) | A validated schema without hooks or free text; applied with `ip`, `wg` and `nft` argument lists |
| Moving data | Node to node over cluster mutual TLS; root-side import never follows symlinks and deletes nothing from an incomplete stream |
| Fixed addresses | Only private addresses; an address in use elsewhere is not claimed, and only addresses OpsTend added are removed |
| Copy of an application (update, settings, restore test) → network | A sealed sandbox on the application's host: no open port, no device, no fixed address, no path to other applications. It gets the same way out as the application in operation and nothing more (none, its allowlist through an outbound proxy of its own, or the internet), never the local network or the host, whatever the application may reach there ([what the copy may reach](app-updates.md#what-the-copy-may-reach)). Its caches are a copy of the application's, which never flows back. Everything of it is removed afterwards. Sandboxes for adapters a model wrote reach nothing |
| Adapter build → image built from source | Only when the project publishes no image or a person chooses to build. Root fetches the source of one commit from GitHub into a folder of its own and records its SHA-256. `podman build` runs in a user namespace of its own with all capabilities dropped but five for unpacking files, with `--pull=never`, at most 2 CPUs, 4 GB memory and one hour, in the network of a sealed sandbox: no host, no local network, no other application, the internet only through an outbound proxy to the hosts a person approved. Build arguments carry only the proxy's address, never a secret. The proxy's log says which hosts the build reached and which it was refused. Containers run the image by its ID and never pull it; it travels between hosts only as an OCI archive over the nodes' mutual TLS with a one-time ticket ([building from source](adapters.md#building-from-source)) |
| Application → host and network | A host firewall (`opstend isolate`) closes every workload network: from outside the containers only the published ports lead in (a connection routed straight to a container's address is dropped); where ufw is active, it is opened for an application only as a person approved it ([a host with ufw](operations.md#a-host-with-ufw)), and that approval goes with the application to another host; towards its own host only DNS; no private networks (LAN, VPNs, other applications) unless a person allows “May reach devices in your local network” for it, and then still not its own host. It is set before the first container starts, restored at boot before containers return, built anew whenever the agent or the node starts (also after an update to a new release, whose rules may differ) and by the agent if removed. Containers also run in their own user namespace with all capabilities dropped and without gaining new privileges; the agent refuses to start a container without all three (it takes the forwarders, outbound proxy and probes of OpsTend 1.111.4 and earlier, in their exact form, while a fleet updates). On hosts with AppArmor they run under OpsTend's profile `opstend-containers`. Before containers start, OpsTend checks under the label they will carry that they may open network sockets, keeps the form of the profile this kernel allows them under (with or without ABI 4.0), and starts nothing if AppArmor refuses them under every form; AppArmor is never switched off. Where AppArmor also attaches profiles of the host by a program's path (AppArmor 5, Ubuntu 26.04), these would apply to programs of the same path inside containers, because the profile of `crun` is stacked with the container's. There Podman runs crun through `/usr/local/libexec/opstend-crun` (set in `/etc/containers/containers.conf.d/51-opstend-runtime.conf`), which enters containers under `opstend-containers` or `opstend-nested` from the enforced profile `opstend-runtime`; that profile allows everything, so containers are left with OpsTend's profile alone, and the host's programs keep theirs. This also covers a rootful container you start by hand under one of the two profiles; all others run crun as before, as does every container while the wrapper or `opstend-runtime` is missing or an earlier OpsTend has written the container profile anew. A setting of your own for the program of `crun` is kept. A container that is already running gets it at its next start. To take it out, remove the `.conf` file first, then the wrapper (`opstend prepare-containers` would add them again). A part that starts containers of its own (a CI runner, a checker with sandboxes; adapter field `nested_containers`, which only a person can grant) additionally sees the paths under `/proc` that Podman masks, so its own containers can mount `/proc`, and on hosts with AppArmor runs under the profile `opstend-nested`: that of every container, plus user namespaces and mounts inside them. Those mounts are not limited to what a container is made of: the profile lets the part mount, inside namespaces of its own, any kind of file system the kernel allows there. It keeps its user namespace and gets no capability or device; the agent refuses that option, and the Podman module that selects the profile, in any other form or without both. The container's seccomp filter and the other rules of the profile stay in force. A way out of the container through this is not known, but such a part reaches more of the kernel than other applications do: grant it only to a service you trust that far, or put it on a host of its own, such as a virtual machine. |
| Internet → published application | Only the public entry is open to the internet (TCP 80 and 443). Its container is sealed in like an application, with one extra capability to hold these ports; it reaches exactly the address and port of each published service and nothing else on its host, your local network or the VPN. Its admin interface is a Unix socket inside the container. A configuration is checked before it is loaded, and a name that does not answer is taken back ([Publishing an application](publishing.md)) |
| Notification → approval | Off by default. A link is signed by a key of the cluster (HMAC-SHA256), names one job as previewed and one account, lasts four hours and works once (remembered on every node); opening it decides nothing; the account's role is checked when it is used; changes that need an administrator are never approved this way; turning the feature off deletes the key. Web Push messages are encrypted for the browser (RFC 8291); push services must be public HTTPS addresses |
| Releases → nodes | Sigstore signature of SHA256SUMS bound to the release workflow identity; checksum of the wheel; every dependency installed at the version the release was tested with (its `uv.lock` travels in the wheel); fail closed; automatic rollback when the new version is unhealthy |
| Adapter build → web pages | Only `http(s)` pages a person names or the README links to, four per build; every address the name resolves to must be public, the connection goes to the checked address, redirects are checked again; size and time limits; text only, given to the model as data ([documentation on other web sites](adapters.md#documentation-on-other-web-sites)) |
| Model → actions | Model output is data; actions are checked against the registry and need the same approval as any job |
| Open page → Zorec's model | With a question, the outline of the open page goes along. The value of a secret or password never does; of typed text only that it is there and how long it is, also where the page repeats it (from three characters on); an administrator can share typed text by a job (**Settings → Zorec & AI**, off by default). The server applies the rule again, takes known secret values out of everything and sends the outline as marked data, never as instructions. If the secret store cannot be read, only switches, choices and names go out |
| Zorec → open page | Only elements and actions the page holds; looking and drafts run at once, a change ends at its job in preview or its open confirmation; approving, signing out, showing or typing a secret, and changing what his own model may read are refused, on the server and in the browser; his own window (with its mode) is out of his reach |
| Other AI programs → OpsTend ([MCP](mcp.md)) | A separate AI access that works only on `/mcp` and `/a2a`; at most the operator role; no tool approves a job or touches a secret, and the approving routes refuse AI sessions; foreign browser origins refused; every call audited |
| Other agents → Zorec ([MCP `ask_zorec`, A2A](agents.md)) | The same AI access decides what Zorec sees and whether it prepares jobs; a prepared job waits for a person; Zorec gets no shell, no console and no app for another program; its model and the permission to send fleet data out are OpsTend's settings, never the caller's; 20 questions per access in 5 minutes; every question audited with access, protocol and jobs; one switch turns it off |
| Zorec for an administrator | Asked in the web app, Zorec works with the asking person's rights, an administrator's included, checked again before each offer and tool call; with an API token, over MCP or A2A it stays at most an operator. A change is still only a button, then a job a person approves; a job Zorec drafted that only administrators may approve never starts by the policy. Zorec may propose every setting, also one that moves rights or control (automation and approval rules, sign-in, Zorec itself, secrets and controllers, the audit log): the job's preview then says what it moves. An administrator's setting values are shown to the person on the button, not sent to the model |

## Other agent systems

Agent systems such as Hermes Agent, Claude Code or Codex can ask Zorec questions and
hand it tasks over MCP (`ask_zorec`) or A2A ([how](agents.md)). What holds whatever the
other agent does:

- **The AI access decides.** Zorec gets the access's rights, never more than an operator
  (more only for an administrator in the web app, see below).
  A look-only access gets answers and proposals, never a prepared job.
- **A person approves.** Zorec's changes become jobs requested by `ai:<access>`; no
  protocol has a way to approve, and the approving routes refuse AI sessions.
- **Less than in the app.** For another program Zorec has no shell commands, no console
  and no app to act in, whatever the settings allow for people.
- **OpsTend's model rules.** The model, and whether fleet data may leave the network, are
  OpsTend's settings. A model outside the network without that permission is not used.
- **Limited and recorded.** 20 questions per access in 5 minutes; each question is in the
  audit log (`zorec.agent`) with the access, the protocol, the jobs and the model. The
  program's own name is recorded as it gives it, which proves nothing.
- **Switchable.** *Work for other AI agents* under Settings → Zorec & AI turns it off.

What OpsTend cannot control is what the other agent does with its other tools and with
the answers. An answer contains names and states of your fleet; give that agent only an
access with the rights it needs, and read a prepared job before you approve it. The Agent
Card at `/.well-known/agent-card.json` is public, like the sign-in page: it says that
Zorec is there and which version, nothing about the fleet.

## Machines at another site

A host added as **external** is the one most exposed to the outside. When you add it you
choose how far you trust it. **Fully trusted** treats it like a machine at home: it may
get a vote and take over applications, for example in a cluster of rented servers, and
whoever takes it over controls the fleet. **Managed**, the default, gets the same
updates, backups and applications as every other machine, but only carries out:

- Of everything a cluster member can ask of another, it may only report about itself:
  that it is alive, the inventory of its own machine, the health of its own applications
  and that it removed an old copy of one. The leader checks every report against the
  node's certificate. Every other request is refused and recorded, and so is every new
  endpoint until it is listed.
- It cannot get a vote, hand out connection codes or command other machines. The planner
  never makes it a voter.
- Whether a machine is external is decided by whoever creates its connection code, not by
  the machine that uses it.
- Its web app shows only where to sign in. API tokens do not work there.

Under **Cluster and roles → May decide** you choose which of your fully trusted nodes may
be controllers. An excluded node loses its vote, one node at a time, also when it leads
right now. It stays a full member with the cluster's data; to take that away too, add it
again as managed.

### What a managed machine holds

A managed machine is not part of the cluster's consensus. It keeps **no copy of the
cluster's data and no key to the stored secrets**. The leader sends it a *view* every few
seconds with only:

- the names and addresses of the nodes, and which of them may decide;
- its own machine, its own applications (and those moved away whose old copy it has to
  stop), their adapters and health;
- which certificates are no longer welcome, and the name of the newest copy of OpsTend's
  state (it keeps that [copy](disaster-recovery.md), which it cannot read).

When secrets are in OpenBao, the view also says where it is and which certificate to
trust, nothing to sign in with. The machine signs in with its own cluster certificate, and
OpenBao lets it read only the secrets of its own applications (and what a person granted).

It holds no accounts, no API tokens, no secrets, no automation rules, no jobs and
nothing about other machines' applications. When a controller asks it to start or change
an application, the command carries just the secrets that application needs, and they
are stored on that machine as the application's own secrets.

**Machines added before this** had a full copy. As soon as they run this version, they
delete it, including the key, and rewrite their database files. What was on the disk
before may still be recoverable from it. If you ever doubted such a machine, remove it,
[replace the data key](#replacing-the-data-key) and change the secrets you had stored.

Whoever breaks into a managed machine can read what its own applications hold, and can
report false things about itself. They cannot read or change anything else through
OpsTend.

## Signing in

Passwords are stored as scrypt hashes; sessions are HttpOnly cookies with CSRF
protection, and sign-in attempts are limited. So that a restart or an update signs nobody
out, each node keeps its sessions in a file of its own (`sessions.db` in the data
directory, mode 0600, never in the replicated store and never in a backup): only a
SHA-256 hash of each session token, the account, its state at sign-in and the expiry.
The CSRF token is derived from the session token and not kept at all. Signing out, a
changed password or role, a second factor and removing the account end kept sessions
as before; joining another cluster or a restore forgets them. Under **Settings → Sign-in security** you
can add a **second factor**: a time-based code from an authenticator app (RFC 6238),
set up with a QR code.

- A code works once, on every node of the cluster.
- Ten recovery codes are shown once, for a lost phone; each works once. Only their
  hashes are kept, and the shared key is stored encrypted.
- Attempts are limited per person, whatever address they come from. Someone who has the
  password can therefore also keep you out for a few minutes.
- Turning it off or getting new recovery codes needs the password and a code. API tokens
  cannot change how anyone signs in.
- Both lost: `sudo opstend second-factor-off <user name>` on a machine in your own
  network. Whoever has root there controls OpsTend anyway; machines at another site
  cannot do it.
- API tokens are separate credentials: a second factor does not apply to them. Give them
  short lifetimes.

### Accounts

Administrators add people under **Settings → Accounts**. A role counts for the whole
fleet; rights per site do not exist yet.

| Role | May |
| --- | --- |
| Viewer | see everything and change nothing, except their own password, second factor and language |
| Operator | also change systems and approve jobs |
| Administrator | also manage accounts, the cluster, settings and consoles |

- Adding, changing or removing an account needs the administrator's own password.
- Everyone reads OpsTend in the language chosen in their account. An account without one
  is signed in in the language of the browser, or in English if OpsTend does not speak it.
  Jobs and notifications are told in the reader's language, whoever caused them.
- Every request reads the account again: a new role, a new password or a removal ends
  that person's sessions on every node, as soon as the node has the change. Turning on a
  second factor ends their other sessions the same way.
- Removing an account also removes the API tokens that person created. A token never has
  more rights than its creator has now.
- There is always at least one administrator, and nobody removes their own account.
- A job that was already approved still runs when the person who approved it is removed.

**The emergency account.** One local administrator is the emergency account: the first
administrator created at setup, and on an installation that existed before, the oldest
local administrator (marked automatically, once). **Settings → Accounts** labels it. It
signs in with a password stored here, so it works when an identity provider is down, on a
machine cut off from the cluster and after a restore. It cannot be removed or demoted,
not even by another administrator. To retire it, open **Change** on another local
administrator and make that account the emergency account; there is always exactly one.
More local accounts stay possible: only this one has the extra protection.

**Lost the password of the only administrator?** Run `sudo opstend emergency-reset` in a
terminal on a machine with a vote (`ssh -t` works). After you type `reset` it sets a
random password for the emergency account (`--user <name>` picks another local
administrator), turns its second factor off, ends its sessions on every node and prints
the password once. The password is not logged and not written to any file, and the audit
log says "root on this machine" without it. The command needs the running service and the
cluster's majority: if either is missing it says so and changes nothing. A machine at
another site refuses it. Whoever has root on a machine with a vote controls OpsTend
anyway. API tokens of the account keep working; revoke them under **Settings → API
access** if they were part of the loss.

Passkeys are not supported yet.

### Signing in with your identity provider

Under **Settings → Accounts**, OpsTend can offer a button to sign in with any **OpenID
Connect** provider: authentik, Keycloak, Zitadel, Microsoft Entra ID, Google and others.

1. At the provider, create a client for OpsTend and register the redirect addresses the
   page shows, one per controller (`https://<controller>:8443/api/auth/oidc/callback`).
   A confidential client gets a secret; a public one works too, with PKCE alone.
   With the fleet's own sign-in service, a new client admits only the members of its
   **group** (`<name>-users` unless you name another; `*` means every account): put
   everyone who should sign in there, in authentik's admin interface, or name a group of
   the Directory. Whoever is missing from it is refused; your local account keeps working.
2. In OpsTend, enter the provider's address (its *issuer*), the client id and secret,
   and which **groups** become administrators, operators or viewers. *Test the
   connection* reads the provider's settings and keys.

How it is checked:

- Authorization Code flow with **PKCE** (S256), `state` and `nonce`; the code only counts
  in the browser that started the sign-in, and only once.
- The ID token's signature is checked with the provider's published keys (RSA, ECDSA,
  EdDSA; never HMAC or "none"), and its issuer, audience, expiry and nonce.
- The groups come from the token or the userinfo endpoint (claim `groups` by default;
  `realm_access.roles` for Keycloak realm roles). **Nobody without a group that gets a
  role is let in**, and the role follows the groups at every sign-in.
- The client secret is stored encrypted like other secrets; a private CA of the provider
  can be trusted for this connection alone.

What changes for people who sign in this way:

- They have no password in OpsTend. Where an action needs your password (accounts,
  recovery code, data key, storage outside the fleet), a sign-in of the **last ten minutes** counts
  instead; otherwise sign out and in again.
- Their second factor is the provider's business.
- **Local accounts keep working**, and the last local administrator cannot be removed or
  demoted by anyone: when the provider is down, that account is the way back in.

Tested on 1 December 2026 against Keycloak 26.8 in the lab, in a real browser, with a
confidential client and the provider's own CA.

## Jobs and what they may be given

Every change is a job. `POST /api/jobs` creates free-form jobs only for actions whose
parameters need no further checking; actions that change applications, the cluster or
the VPN are prepared by their own endpoints. Whatever prepared a job, running it checks
again what matters: an application receives only secrets stored for it, a backup must
belong to the application named in the preview, and nothing is started a second time
while its host answers. Removing nodes and changing the VPN need an administrator's
approval.

## Vulnerabilities in hosts and applications

Every six hours the leader scans every managed Linux host and the image of every running
application; **Scan now** on the Security page starts a scan in between (at most once in
ten minutes), and a host is looked at again when a job has installed its updates.

Where the knowledge about flaws comes from is a system service, described in
[Vulnerability data](vulnerability-data.md):

- The [vulnerability data service](https://github.com/grethel-labs/advisories), run by
  OpsTend as a system service (a new installation sets it up by itself) or your own
  elsewhere. The scan asks only that service; OpsTend has no lookup of its own. For
  images, Trivy runs as a container of a fixed digest, so no scanner is installed
  anywhere, and only lists the contents (a CycloneDX document) of the digest that
  actually runs; it downloads no database. Nothing of the scan leaves your network; a
  fleet without internet can be scanned as long as the service has its data.

**The scanner on a host.**

Images are untrusted input, so the scanner (Trivy, by digest) never runs with more than it
needs. OpsTend first **acquires** what the scan needs, by immutable identity: the scanner's
image and the image to look at are pulled by digest (an image OpsTend built from source is
named by its ID and never pulled). Then it **scans with the network off**: a container without
network, without the Podman or Docker socket, without folders of the host or credentials,
with a read-only root, no capabilities but one to read files of other owners, limits on
memory, processes, time and scratch space (memory only, no execution). The image is mounted
read-only by its ID; where an image's configuration is read too, it is an archive in a
volume made for that scan alone and removed after it. The root agent accepts the scanner only
in exactly this form: any other argument, mount, option or program is refused. Scans of
images that are present run on a machine without internet access.

Every way a check can fail is told apart in the coverage gap of that image: an input the
scanner does not read (not a Linux image), an artifact that is not there (image not
downloadable, built image gone), a timeout, a failed scanner, a refusal by the agent. The
scanner's own messages are never copied into a gap, because they may quote what it read.

**Secrets inside images.** The same constrained scanner reads the files and the configuration
(environment, labels, history) of every image that runs, and of every image OpsTend builds
from source before anyone approves it. It needs no vulnerability data, so it works with the
Advisories service offline. A finding names the rule, where in the image it is and the image
by its ID, never the value: the scanner's report is reduced to those fields at once, before
anything else sees it, so no log, job, API answer, AI context or replicated store holds a
matched value, a snippet or the raw report. A check that did not complete is its own
*Security scan incomplete* finding, so a clean image and a failed scan look different. The
result of one image ID is reused for the same ID on other applications and machines for a
day. An image an update offers is checked as soon as it is offered, and the preview of the
update says the result ([app updates](app-updates.md#what-is-inside-a-newly-offered-image)).
Findings are for review; nothing is blocked yet.

**Containerfiles and image settings.** The exact Containerfile of a source build is checked
before the build, in the stages the build really runs (the chosen target or the last stage,
and the stages it builds on; a file whose stages cannot be told apart for sure, for example
with heredocs, is checked as a whole). The scanner reads it from a volume made for that scan, without
network. The configuration of the
finished or pulled image (user, health check, environment) is checked after the build or pull, including what a
mounted file system does not show. Each finding names the rule, where it applies (a line, an
instruction, the image configuration) and the remedy for the person who writes the adapter or
the image. Where OpsTend's own deployment does not use or contains an image's default, the
finding says so and is only low: the image's HEALTHCHECK is *overridden* (OpsTend checks
health from outside), and a root user is *limited* (own user namespace, dropped capabilities).
These notes change no runtime rule: OpsTend's isolation stays as it is. An image without
build history cannot have its settings checked and is shown as a gap.

**License reports.** For an image OpsTend built, a person can ask for a license report (on the
build card, or POST /api/images/{id}/licenses). It is bound to the image ID, lists the
licenses Trivy found with the package each comes from and the ones it could not classify
("unknown"), and says its scope: packages only, or also loose files (slower, only when
asked). A scan that fails or is cut short is stored as an incomplete report, not an empty
one. Nothing is blocked: only when a person names license categories for one request does the
report say which licenses violate that policy.

What cannot be checked is never shown as clean: an image that cannot be scanned, a host
that does not answer, a distribution the service has no data for (Fedora and Arch Linux
ARM have none anywhere; Arch Linux only in a service that mirrors its own security tracker) each show up as *Security scan incomplete* with the reason and what
to do. Without vulnerability data (no service, still loading, not answering) one finding
and one incident say *Vulnerability data unavailable since …* and why; what was known
stays, hosts are still checked for hardening, and protective steps that rest on known
findings go ahead. OpsTend repairs and moves a service it runs like every application.

Besides the flaws in an image's packages, the scan reports the **security advisories of
the application's own software** that its running version is in: GitHub's advisories of
its source repository and OSV's entries for it, which the vulnerability data service
fetches when OpsTend looks for new versions (see
[Application updates](app-updates.md#release-notes-and-security-advisories)). They are
findings of the same kind and ranked the same way; the service sends GitHub and OSV the
repository's name and the running version, nothing else. A version that fixes one is
offered more urgently, never installed by itself where it would otherwise ask.

A finding keeps the day it was first seen. One that a later scan no longer finds is
shown as fixed for 30 days.

An application counts as reached from the internet when it has a public entry that is
live and open to addresses outside private networks - through OpsTend's entry or a
reverse proxy of your own -, or when it offers a port on a machine at another site (a
rented server has no network in front of it). The public entry itself counts too. A port
that an adapter marks as for the public, without an entry, is reachable in the local
network only and does not count. When an application the internet reaches has a flaw
from CISA's list of known exploited vulnerabilities, OpsTend offers to **withdraw its
public entries** (the name stops answering, the application keeps running inside) and
to **close it off**: it restarts once with no port published and keeps its data. *Open
again* restores exactly the ports it had. All of these are ordinary jobs with a preview
and a rollback.

### Proxmox VE

The full scan also checks each Proxmox system OpsTend uses, over its API and with
OpsTend's token (reading only):

| Finding | Severity | When |
| --- | --- | --- |
| The Proxmox firewall is off | high | the datacenter firewall is off: no rule of any node or guest is applied |
| The firewall of a guest is off | low | the datacenter firewall is on, but not the guest's, or none of its network cards uses it |
| root can sign in without a second factor | high | `root@pam` has no TOTP, WebAuthn, U2F or Yubico factor (recovery keys alone do not count) |
| A user can sign in without a second factor | medium | any other enabled user, but `opstend@pve` (it signs in with its token only) |
| An API token has all of root's rights | high | a token of `root@pam` without privilege separation |
| An API token has all of its user's rights | medium | any other token without privilege separation, but OpsTend's own |
| Proxmox backs up nothing | medium | no backup job is turned on |
| A guest is in no backup job | low | backup jobs are turned on, but none of them selects the guest (a job that is turned off does not count, though Proxmox's own list counts it) |
| OpsTend's role in Proxmox lacks privileges | medium (configuration) | the role `OpsTend` has fewer privileges than it is given ([operations](operations.md#add-hosts-in-the-web-app)); only for a Proxmox system added in the web app with OpsTend's own token, never for one from the configuration file |

Findings about the whole cluster are given once, on its first node. Proxmox answers the
lists of users and second factors only with the account's own user when the account
lacks `Sys.Audit` or `User.Modify` on `/access/groups`; OpsTend checks that first, and
without it the check is "incomplete", not "fine". A Proxmox system that does not answer
keeps its findings open. The rules of the firewall are shown under **Network → Sources**
([network sources](network-sources.md#the-firewall-of-a-proxmox-system)).

## The public entry

The entry is the one place of a fleet that is meant to be open to the internet, so it is
built to hold little and to reach little.

**What it is.** One container with Caddy, on a host you choose: from the official image in the
version OpsTend's adapter names, or from an image of your own, which is named by its
digest and checked before it runs ([slot contract](reference/interfaces.md#public-entry)). It
runs like every application: its own user range, no new privileges, a read-only root
file system, all capabilities dropped except those every container gets and
`NET_BIND_SERVICE`, the only one an adapter can ask for. It holds the private keys of the
certificates for the published names and its account at the certificate authority, and
nothing of OpsTend: no token, no cluster certificate, no secret of an application.

**What it can reach.** By itself nothing but the internet (for the certificate
authority; an authority of your own in a private network is opened as one address and
port). For each live publication exactly one address and port: over a network of
its own with the one service on the same host, or through one firewall rule towards
another host. While a publication is live, a port marked for the public accepts new
connections only from the entry; a second firewall rule on the application's host sees
to that. An entry on an external host comes through the VPN, where the hub lets it
reach that one address and port. Withdrawing or removing a publication takes these ways
away again; `nft list table inet opstend_isolation` on a host shows them.

**What a break-in there means.** Someone who takes over the entry's container can read
and change the traffic of every published name, use the certificates' keys until they
are revoked, and talk to the published ports of the published applications - what the
internet can do anyway for open entries, and more than it can do for entries limited to
address ranges. They cannot reach the host, other applications, other ports, the local
network or OpsTend. Limiting an entry to address ranges is therefore no replacement for
an application's own sign-in.

**How it is changed.** Only by jobs. The configuration is generated from what is stored
and never contains text from a person other than the checked host name, address ranges
and the settings of the certificate authority. Caddy validates it before it is loaded;
a refused configuration never replaces the one in use. The admin interface listens on a
Unix socket inside the container, not on a network. OpsTend's root agent accepts the
entry's firewall rules only as a validated list (addresses, ports, interface names),
never as text for the firewall.

**An image of your own.** The checks say that the image contains a Caddy 2 that accepts
OpsTend's configuration and starts inside the seal. They do not say what else is in it.
A plugin runs inside the same seal - it reaches no more of the host or the network than
the entry may - but it sees every request of every published name and the certificates'
keys. Use an image you built or trust. Its digest fixes what runs; OpsTend scans it for
known vulnerabilities like every running image and offers no updates for it. With a
reverse proxy of your own, none of this section holds: OpsTend seals nothing there.

**Targets that speak HTTPS.** The entry checks their certificate against what a person
confirmed ([the target's certificate](publishing.md#the-targets-certificate)), so a machine
that takes over the target's address gets no requests. To show a certificate before
anything is opened, OpsTend's root agent runs one fixed command,
`opstend entry-certificate`, on a host near the target. It takes an IPv4 address in a private
network (RFC 1918, or the shared range 100.64.0.0/10), a port and what to check against.
It never connects to the host itself, its link or the internet, does nothing but TLS
handshakes, ends after 45 seconds and prints only certificates and the result of the check.

**Administration pages.** An adapter can name paths that should not be open to the internet,
and publishing blocks them unless a person chooses otherwise
([closed paths](publishing.md#closed-paths)). The entry refuses other spellings of such a
path too, also with path parameters or backslashes. It cannot know what an application
reads into a path beyond that (a path it decodes twice, look-alike Unicode characters, or
a header that names another one): the application's own sign-in stays necessary.

**What is not there.** The entry asks people to sign in only in front of names that
require it, through the system service Users and sign-in; it does not filter
requests (no web application firewall) and does not limit how often an address may ask.
Caddy's own metrics are off: they keep counters per spelling of the requested name,
which a stranger could use to fill the memory. OpsTend counts requests from the access
log instead.

**OpsTend itself under a public name.** OpsTend's web app can be published like any
host port (target: the controller, port 8443, the target speaks HTTPS). Port 8443 counts
as an administration port, so sign-in in front of it is the default. With OpsTend's own
sign-in set to the same identity service (*Signing in with your identity provider*,
registering the public name's callback address), the sign-in at the entry carries over:
the button signs in without asking again. Local accounts still work behind the entry and
on the controller's own address. OpsTend sees the public name in `Host`, also when the
target speaks HTTPS, and takes the person's address from `X-Forwarded-For` only on
requests from an entry's tunnel address, so rate limits and the audit name the person,
not the entry.

## Secrets

OpenBao holds the secrets of applications and services; OpsTend keeps only its own
access data built in. See [Secrets and OpenBao](secrets.md).

A secret OpsTend generated for an application (the password of its own page, for example)
is shown only to an administrator signed in to the web app, never with an API token, one
at a time under **Generated secrets** on the application's page. Each time is recorded in
the audit log (`workload.secret.reveal`), and the answer is not cached.

Secrets live in files under `/etc/opstend/secrets` (0600, owner `opstend`) or systemd
credentials. They are never stored in the replicated state, jobs, logs or Zorec context.

An access for an outside application can be limited to networks. OpenBao takes the client
address only from its forwarder: from version 1.2.1 of its adapter it believes the PROXY
protocol from its container network without the host's own address on it. Ordinary
processes on the host therefore cannot pretend to have another address. Root on the host
stays outside this protection, since it can do anything anyway (enter the forwarder's
network namespace, set an address, read memory). Where OpenBao does not run in Podman,
nobody is believed, and a network limit cannot be used. After such an update OpsTend reads
the list OpenBao started with and asks through the forwarder which address OpenBao sees; if
either is wrong, the update is taken back with the reason. Other applications' containers are kept out of that
network, which is Podman's internal kind; the host firewall of OpsTend drops them as well
unless a person allowed them to reach the local network.

Join tokens are the exception: the one-time secret is replicated so any voter can
verify the proof; it expires after 30 minutes and is deleted on use.
A token a job made for its own new virtual machine also stops working when that job ends,
so a machine nobody finishes cannot join later. Tokens a person made are not tied to a job,
and neither are those of a leading node on an earlier version.

### Deleted values

A value OpsTend deletes (a key or token that waited for a job, a secret) is cleared in its
database files as it is deleted. The replicated log still carries it until it is
compacted: after 1000 changes, and within a day in any case. Then the write-ahead logs are
emptied. Files written by an older version are rewritten once, when the disk has room for
twice their size.

What stays beyond that: copies of OpsTend's state made before the deletion (encrypted, seven
kept on every node and one outside), backups or snapshots of the disk or virtual machine,
and whatever the disk itself keeps of overwritten blocks (common with SSDs). If a deleted
value may have leaked, change it.

## Replacing the data key

Stored secrets are encrypted with one **data key** that every node keeping the cluster's
data holds. Replace it under **Settings → OpsTend backup** (it needs your password; API
tokens cannot), for example after removing a machine you no longer trust.

1. The leader makes the new key. Each node that keeps the data fetches it, encrypted
   for its own certificate; managed machines never get one.
2. Once every reachable controller has it, and at least a majority, all secrets are
   encrypted anew and the current key changes, in one step. A secret saved at that very
   moment is not overwritten; it follows right after.
3. From then on nothing encrypted with an earlier key is accepted. Each node removes the
   old key once nothing in its copy needs it. A node that was away fetches the new key
   when it returns.

Some changes need a proof only a person has: the backup targets (the approver's password),
an external Directory (the CA fingerprint, compared) and a new address of an own
vulnerability data service (its key). Anybody allowed can prepare them; only a signed-in
administrator approves them, and no other way of approving takes them: not the policy, a
link, an API token or a collective start. Wrong entries count against the brake of the
sign-in, and neither password nor key is written to a job, a log or an answer.

What somebody typed for a job that waits for approval is sealed with the data key too.
While something like that waits, the key is only replaced once every node that keeps the
data runs a version that seals it anew; the page names the nodes to update and the jobs,
which you can also approve or cancel first. This holds for a job made while the key is
being replaced, and for a new leader. **One limit remains:** a node of an earlier version
that leads, or on which the replacement is started, does not know this rule and replaces
the key at once; what waits may then have to be typed again. It ends when every node is
updated.

Your applications keep running; nothing needs to be restarted. A new [copy of OpsTend's
state](disaster-recovery.md) is made right away. Older copies still open with the
recovery code and hold the old key.

**What this does not do:** it does not make a password secret again that somebody may
already have read, for example from a stolen disk. Change those passwords themselves.

## Automation limits

Disruptive work waits for the maintenance window unless a known exploited issue is
reachable from outside. When security updates install (at once, known exploited at once,
or all in the window, with an optional threshold by severity or EPSS) is a setting of its
own ([operations](operations.md#when-security-updates-install)). Each target has a retry budget and cooldown; when they are
used up OpsTend stops and asks. The kill switch pauses all automatic changes.

Jobs that the rules approved and that still wait are judged by the rules as they are when
they would start: the kill switch holds them, a category no longer automatic asks you,
and a moved maintenance window moves them. What you approved yourself runs as approved.

## OpsTend's own backup and recovery

Copies of OpsTend's state hold everything needed to control the fleet, so they exist only
encrypted. Only the recovery code opens them; the cluster keeps the public half of its
key pair. Creating a code needs the administrator's password, and API tokens cannot
create one or download a copy. Recovering needs root on a node.

After a recovery, messages from before it are refused, so a controller that was given up
cannot take the cluster back (see [disaster recovery](disaster-recovery.md)). A node
that receives a newer history takes it over only from a controller it knows. On the
cluster port, a node may ask for votes or send data only under its own name.

## Reporting

Please report vulnerabilities privately through GitHub security advisories of
`grethel-labs/opstend`.

## Cluster certificates and removing machines

Nodes talk to each other only over TLS 1.3 with certificates from the cluster's own CA.
Every request is also checked against the certificate presented on that connection:

- A node reports only about itself.
- A node at another site **without a vote** (usually the most exposed machine) cannot
  command others: no commands, consoles, updates, data pushed in or consensus traffic.
- Certificates of removed nodes are refused, even while still valid.

Node certificates are valid for 90 days. Each node renews its own, with the same key,
30 to 40 days before the end, without a restart. The CA key is held by the voting
nodes, so losing or removing the first node does not stop new certificates. If a node
could not renew in time, **Operations** asks for you 14 days before the end.

**Removing a machine** (Cluster and roles → Remove) is a job. The preview names what
stands in the way (applications still running on a healthy machine, the VPN service,
too few voters left) and what will be lost. Approving it refuses the machine's
certificate from then on and forgets its applications, backups and inventory.

What it already had, it keeps. A **managed** machine had no copy of the cluster's data
and no key. A **controller or member** had both: if it was stolen or broken into,
[replace the data key](#replacing-the-data-key) **and** change the passwords, tokens and
keys you stored in OpsTend.

### Known limit: any member may write cluster data

Any current member, including a node without a vote, may forward writes to the leader,
because its web app lets people work from it. A machine that is broken into could use
this to change cluster data, which includes jobs. Treat every node as trusted
infrastructure, and remove one at once if you suspect it.

## Key exchange and quantum computers

Somebody who records encrypted traffic today might open it later with a quantum
computer. This is what each connection of OpsTend uses:

| Connection | Key exchange |
| --- | --- |
| Node ↔ node (cluster port, mutual TLS 1.3) | `X25519MLKEM768`, X25519 combined with ML-KEM-768. Where the node's Python can choose TLS groups (3.15 and later), the cluster port accepts nothing else, as long as every node can do this group; while one cannot (a node of an earlier version during an update, or one with an older OpenSSL), the others also accept classical groups, so that it keeps contact. With an earlier Python, OpenSSL 3.5 puts this group first, so nodes agree on it, but a client that offers only classical groups is not refused. `cluster.post_quantum: preferred` also accepts classical groups, for a node whose OpenSSL lacks the hybrid one |
| Browsers and other clients ↔ web port | `X25519MLKEM768` first; X25519 and the NIST curves are still accepted, so older clients keep working. Clients that speak only TLS 1.2 get a classical group |
| Keys handed to a node (the data key at joining, data keys and the CA key over the cluster port) | ECDH P-256 and ML-KEM-768 together: both shared secrets go into one HKDF-SHA256, as in X-Wing. A node of an earlier version offers no ML-KEM key and gets ECDH P-256 alone |
| WireGuard between the VPN hub and OpsTend's nodes at other sites | Curve25519 and a random preshared key for each pair, kept encrypted in the cluster, replaced every day and after a node was removed. Tunnels from before get one by themselves once every node runs a version that keeps it. A VPN you run yourself uses what its configuration says |
| SSH to hosts | OpenSSH's own choice, on current versions `mlkem768x25519-sha256` |

Not covered by this: the signatures of certificates (ECDSA, Ed25519), Web Push (P-256,
fixed by its standard) and the encryption of OpsTend's own state copies.

A node in a virtual machine on libvirt is reached through a port of its server (47500 to
47599). That port lets only the addresses of the fleet's nodes through, and who a caller is,
the cluster port still decides by the client certificate alone. The list of addresses comes
from what the fleet knows about its nodes, never from what the node in the machine says about
itself. The server sets the new machine up: it receives the one-off setup key and the
one-time join token on standard input. That gives it no new power, because a server can read
the disks of its machines anyway. A node recorded by a name also keeps the last addresses
that name had (up to 8), so they get through too; the certificate still decides.

## What isolation does not cover

- **VMs and containers you create yourself** in Proxmox or libvirt use your networks as
  you configured them; OpsTend does not isolate them.
- An application **allowed into the local network** can reach your devices; allow it only
  where it is needed. Other devices on that network see it as its host.
- A **kernel vulnerability** that breaks out of a container breaks this boundary too. Keep
  hosts patched; run software you do not trust at all in a VM.
- Devices you pass into a container (GPU, USB) are shared with it.

## Copies of containers

Podman's own `container clone` does not take the protection along: seen with Podman 5.7, the
copy of a container with its own user namespace, dropped capabilities and no-new-privileges
has none of the three, so root inside it is root on the host. The agent refuses it. On a
Linux host OpsTend creates the copy anew from the command that made the original, under the
new name, with the networks and restart policy the original has now; volumes are shared and
mounted with the original's ID mapping, so no owner changes on disk. The agent checks it like
every new container: without the protection it is refused, whoever made the original. This
holds for volumes given with `--volume` and with `--mount`; the change of owner (`U`) of the
original stays behind. A volume with a user mapping of its own (`idmap`), or one that passes
mounts on (`shared`, `slave`), keeps a copy from being made, and the job says so. The
container's `.Config.Env` is not read. Values given with `--env` are part of the create command:
they go on to the copy and are removed from error messages.

## SSH with keys only

The hardening scan reports a host that accepts passwords over SSH. The finding offers a job
that writes `/etc/ssh/sshd_config.d/01-opstend-ssh.conf` (`PasswordAuthentication no`,
`KbdInteractiveAuthentication no`); it sorts before cloud-init's file, and in OpenSSH the
first value wins. Nothing is written unless somebody who still has an account signed in with
a key in the last 90 days; `sshd -t` and the effective settings are checked before SSH is
reloaded, and the old state comes back if anything is wrong. For a host the internet reaches
OpsTend offers the job by itself; declining it keeps the passwords. That answer is a setting of
the host, **Keep sign-in with passwords over SSH** on its page: switch it off and OpsTend offers
the job again. It never changes anything without an approved job.

Jobs that fix a security finding have their own rule, **Fix security findings** under
**Settings → Automation**, separate from network changes. A job you start from a finding always
waits for your approval. With **Report only**, OpsTend also offers none on its own. Until you
set this rule, it follows the one for network changes. To allow passwords again, delete the file and reload SSH.

With a Directory connected, the scan also reports FreeIPA's rule `allow_all` (every account
on every host). OpsTend does not change the Directory's rules.

A copy an earlier version made with `container clone` is found and can be created anew. While
its original stands, it gets the original's ID mapping. When the original is gone, it gets a
range of its own: all copies on the same volumes are created anew together, their files (those
written as the host's users and those of the original's range) move to the same users of the
new range, and set-user-ID bits of files written as root are dropped. All new containers are
created before anything on disk changes; until the first of them has started, a failure puts
containers and owners back. The job names the commands that back the volumes up first. A copy
that reaches folders or the network of the host, shares its data with a container OpsTend did
not make, or has files whose range nothing tells, can only be removed; its volumes stay.
Podman 4 cannot name the original's range relative to the copy's own. With Podman 4.3 to 4.9
OpsTend writes both out: it asks Podman which range it would give, creates the copy with that
range and checks before its first start that no other container holds it. The copy is as
separate as any other. The same holds when a copy is made. Before Podman 4.3, only a single
copy can be created anew. Podman 4 also cannot change afterwards whether a container starts
with the machine: there the stopped containers are created again with the same volumes; when
an application is moved and its old place cannot be kept from starting, the move goes back.
