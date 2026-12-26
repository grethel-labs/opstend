# Secrets and OpenBao

**English** · [Deutsch](de/geheimnisse.md) · [Français](fr/secrets.md) · [Italiano](it/segreti.md) · [Español](es/secretos.md)

**OpenBao holds the secrets of applications and services. OpsTend keeps only its own
access data built in: what it needs to sign people in, reach and change hosts, notify, restore backups,
and open or restore OpenBao.** There is one place for secrets, and repairing or
restoring OpenBao never needs OpenBao. **Settings → Secrets.**

OpenBao is run by OpsTend as a system service, or it is your own OpenBao or HashiCorp
Vault. Secrets never appear in jobs, logs, Zorec's context or answers of the API.

## What lives where

| Secret | Where | Why |
| --- | --- | --- |
| Passwords and keys of applications (generated or entered) | OpenBao, `opstend/apps/<application>/` | the secrets of applications |
| Keys of AI providers, of the model service OpsTend runs, of the vulnerability data service | OpenBao, `opstend/services/…` | the secrets of services; only OpsTend reads them |
| OpsTend's way into OpenBao (AppRole), the unseal keys in automatic mode, OpenBao's own TLS key | built in | open and repair OpenBao |
| Credentials and repository password of the storage outside the fleet | built in | restore OpenBao from its backup outside the fleet |
| Passwords of the backup repositories of applications, OpenBao's among them | built in | restore an application or OpenBao from its backup, without OpenBao |
| Proxmox tokens, the VPN hub's key, credentials of network sources | built in | reach and change hosts |
| Notification tokens, the key of approval links, the Web Push key | built in | tell people that OpenBao is down and let them approve the repair |
| The sign-in provider's client secret, second factors | built in | people can sign in |

The built-in part is encrypted with the cluster's data key (AES-256-GCM) in the
replicated state ([replacing the data key](security.md#replacing-the-data-key)). The
page lists it under **OpsTend's own access data**, with counts, never values.

## What each application holds

`GET /api/workloads/{id}/config` lists everything an application is given: its
settings, its secrets (typed, generated, composed), the settings bound to a subscription
credential and the services it uses, with where each value comes from, where it goes
(variable, file, action) and the last changes. A secret's value is never part of the
answer; `set` says whether one is held. `openbao.state` is `ready`, `sealed`, `down`, or
`none` while the fleet keeps its secrets built in. Viewers may read it.

`GET /api/secrets/applications` (administrators) gives one row per application:
counts, the path in OpenBao and its state: `needs_you` (a required value is missing, or
a newer adapter version needs one), `waits` (OpenBao is sealed or down and it holds
secrets) or `complete`; those that need a person first.

`GET /api/workloads/{id}/config/export` (operators) gives the plain settings as a file;
every secret and every value of a subscription is only named in `left_out`. Given back
to `POST /api/workloads/{id}/settings` it changes nothing but what differs.

**Taken over from a sandbox.** When a sandbox is taken into operation, its secrets are
moved under the application (`apps/<application>/`), so that its machine may read them.
This happens shortly after the take-over succeeded; values and ids stay and nothing
restarts. A take-over that fails leaves them where they are. The old place is deleted a
few minutes later; OpsTend remembers it and moves a value back over if OpenBao is restored
from a backup made before. Until a node has been updated, nothing is moved.

## A new OpsTend

Right after the first account is created, OpsTend sets OpenBao up by itself - there is
nothing to do. The setup screen says so; whoever has an OpenBao or Vault already ticks
**Use my own OpenBao or Vault instead**, and nothing is installed.

The job that does it is approved by that choice of the first account, so it also runs
when the policy lets a person decide on deployments, and it is shown under jobs:

1. OpenBao starts on a suitable host, chosen like any system service: with room for it,
   its node healthy and a full member, at home before another site, a controller's
   machine before others. Any Linux host of the fleet can run it; Podman is set up
   with the first application.
2. OpenBao gets a certificate of its own - not one from the cluster's authority, so its
   container can never pass for a node. OpsTend trusts exactly that certificate, so
   OpenBao keeps working when it moves to another address.
3. OpsTend sets it up (Raft storage, a KV version 2 mount `opstend`, an AppRole for
   itself), gives the root token up, and keeps the unseal key in its access data.

OpenBao is an application like any other: sealed in, backed up every night to another
host and, with storage outside the fleet, outside too. When its host is gone, OpsTend
starts it on another host from its backup by itself.

Until it is ready, installing an application that needs a secret says that OpenBao is
being set up. If no host can run it, **System services** and **Settings → Secrets** say
why. When setting it up fails, OpsTend tries again by itself after 10 and then 30
minutes. After the third failed try it stops: one incident under **Operations** names the
step that failed and its last error, and one job waits for you; approving it tries
again. A Proxmox VE without a subscription is recognised: OpsTend proposes switching it to
Proxmox's no-subscription repository as a job with a preview, never silently.

## An updated fleet

A fleet updated from a version that kept the secrets of applications in the built-in
store keeps working exactly as before. After the update OpsTend offers one job, as a
decision for you: run OpenBao and move the secrets into it. Its preview names the host
and how many secrets move.

- Every value is written to OpenBao and **read back** before anything changes in
  OpsTend's store; only then do all secrets switch over together.
- If any step fails, OpsTend deletes what it wrote and the store stays as it was:
  nothing is lost, and the fleet keeps working.
- The job's check confirms that every secret is in OpenBao; a failed later step takes
  the move back.
- While OpsTend is being updated node by node, nothing moves: the offer waits until
  every node that keeps the cluster's data runs the new version, because an older one
  would not read the secrets in OpenBao. Until then the secrets stay where every node
  reads them, and Settings, Secrets names the nodes still to update.

Declined, the offer stays on **Settings → Secrets** (**Run OpenBao**, or **Use your own
OpenBao or Vault**). A fleet that used OpenBao already gets a smaller job for what was
still built in (keys of AI providers and of the vulnerability data service).

## When OpenBao is down

- **Management and repair keep working**: signing in, hosts, the network, notifications
  and jobs use only OpsTend's own access data.
- **Running applications keep running.**
- Starting, moving, updating or changing an application that needs a secret **waits**
  for OpenBao, up to 15 minutes, and says on its job why; then it stops without changing
  anything.
- OpsTend reports an incident and repairs OpenBao: it restarts the container; when the
  host is gone, it starts OpenBao on another host from its newest backup and reaches it
  at the new address. For your own OpenBao or Vault, the incident asks you to look.
- **Stopping an application and starting it again** needs no OpenBao while its
  containers are on its host: its secrets are there already. A stop holds through a
  restart of the machine.
- If a person stopped OpenBao in OpsTend, it stays stopped: the incident says so, and a
  person starts it again.

## Unsealing

OpenBao is sealed after every restart. You choose who opens it:

- **OpsTend, by itself** (default). Convenient. Whoever takes over a controller of
  OpsTend can then open OpenBao too.
- **A person.** Safer. You get the unseal keys **once** (for example 2 of 3 needed) -
  keep them apart. After a restart OpenBao shows up under *needs you*, your phone hears
  about it, and on **Settings → Secrets** you paste the keys, one after another, with the
  progress shown and the applications that wait. OpsTend passes each key on and keeps
  nothing of it.

You can switch later: to manual mode (you get the keys once, OpsTend deletes its copy)
or back to automatic (you give the keys).

## Access per node

Each node signs in to OpenBao with its own cluster certificate (OpenBao's certificate
method, bound to the node's id) and gets a policy of its own:

- **by itself**, a node may read the secrets of the applications on its machine; when an
  application moves, its secrets' access moves with it. A node that is about to start an
  application - the target of a move or of a recovery, a sandbox - may read that
  application's secrets from the moment its job's step begins, and no longer once the step
  is over, unless the application stayed there;
- **more**, a person grants under **Settings → Secrets → Access per node**: an area
  (`apps/<application>/` or one of your own under `opstend/`), to read or to read and
  change, with a reason. Nodes at another site are marked; whoever takes one over can
  read what it was granted;
- taking a grant away counts at once. What the node read before may still be on it -
  change those secrets if that matters;
- the secrets of services (`services/`) are read only by OpsTend. The page refuses a grant
  of this area (and of `subscriptions/`) with a sentence why; one stored before is shown as
  *no longer given* and leaves the node's policy at the next sync, until a person takes it away.
- subscription credentials (`subscriptions/`) and the sign-in of OpsTend's account in
  Vaultwarden (`services/password-manager`) are never given to a node, not even by a grant
  of a wider area: only OpsTend reads them.

When an application is built up on a node, **that node reads its secrets itself**; the
leading node only checks that they are there (from their metadata) and never sees the
values. A node that cannot reach OpenBao at all - at another site, behind the VPN's
firewall - gets the value passed on by the leading node as before; a node that OpenBao
*refuses* never does. OpenBao writes every use down in its audit log
(`/openbao/data/audit.log` in its volume, values hashed).

For your own OpenBao, OpsTend's AppRole needs in addition:

```hcl
path "sys/auth"                       { capabilities = ["read"] }
path "auth/cert/certs/opstend-node-*" { capabilities = ["create", "read", "update", "delete"] }
path "auth/cert/certs"                { capabilities = ["list"] }
path "sys/policies/acl/opstend-node-*" { capabilities = ["create", "read", "update", "delete"] }
path "sys/policies/acl"               { capabilities = ["list"] }
```

and the certificate auth method enabled at `cert/`. Without them, Settings say so, and
the leading node passes the secrets on.

## Applications outside OpsTend

A service that runs elsewhere - the workstation service on a Proxmox host, say - can read
its secrets from OpsTend's OpenBao with an AppRole of its own. **Settings → Secrets →
Access for applications outside OpsTend**:

- **Create access**: a name (`workstation`) and what it may read, each below
  `apps/<name>/`. OpsTend checks every path in code and writes policy and AppRole
  `opstend-app-<name>`: read and list below those prefixes, nothing else, never write.
  Tokens last 15 minutes, at most an hour; the secret ID 365 days unless you choose
  otherwise (0: no expiry), with as many sign-ins as you allow and, if you like, only
  from certain networks. For the OpenBao that OpsTend runs this needs version 1.2.0 of
  its adapter or newer: the forwarder in front of OpenBao then passes each client's
  address on (PROXY protocol). With an older one, or with OpenBao in a guest of its own,
  OpsTend says so and makes no access that could never sign in. Your own OpenBao or Vault
  sees what your network shows it.
- The **role ID and secret ID are shown once**. OpsTend keeps neither; the audit log
  names only the access and what was done. **New secret ID** gives another one and ends
  the earlier ones (or keeps them for a hand-over); the page warns 30 days before one
  expires. **Remove** ends the access at once; its values stay.
- **Values**: an entry below `apps/<name>/` with a field, for example
  `ws-main/anna` with field `password`. OpsTend makes a strong value (32 letters and
  digits, shown once) or you type one. Values are listed by path and field, never by
  value; **Reveal** shows one in the web app and is recorded.
- The name of an application OpsTend runs cannot be used, and the other way round: both
  would share `apps/<name>/`.

OpenBao set up before this existed needs **more rights for OpsTend once**: the page says
so. OpenBao 2.5.3 and newer make a root token without signing in (generate-root) only
where it is allowed explicitly, so version 1.1.0 of OpenBao's adapter adds a **local
socket** in OpenBao's data volume: it belongs to OpenBao's own user (mode 0600), only root
on OpenBao's host reaches it, and only there is generate-root allowed. The network
listener keeps refusing it.

1. **Update OpenBao** to that adapter version on its page (Versions, an ordinary adapter
   update with a backup and a trial on a copy). OpenBao restarts once and is sealed
   afterwards: in automatic mode OpsTend unseals it; in manual mode you unseal it on
   Settings → Secrets. A new installation has the socket from the start.
2. **Give OpsTend the rights**: OpsTend's host agent on OpenBao's host
   (`opstend openbao-rights`, root) makes a one-time root token over the socket with the
   unseal keys (those OpsTend keeps in automatic mode; you type them in manual mode),
   writes OpsTend's own policy as compiled into this version - nothing else, and the
   request cannot name another text - reads it back and revokes the token at once, also
   when a step fails. The token never leaves the agent; nothing of the keys or the token
   is kept.

For your own OpenBao or Vault, add to OpsTend's policy:

```hcl
path "sys/policies/acl/opstend-app-*"  { capabilities = ["create", "read", "update", "delete"] }
path "auth/approle/role/opstend-app-*" { capabilities = ["create", "read", "update", "delete", "list"] }
path "auth/approle/role"               { capabilities = ["list"] }
```

## Your own OpenBao or Vault

Chosen on the setup screen, or under **Settings → Secrets** before OpenBao is in use:
the address, the CA certificate if it is not a public one, and an AppRole for OpsTend.
Nothing is installed. It needs a KV version 2 mount `opstend` and this policy:

```hcl
path "opstend/data/*"     { capabilities = ["create", "read", "update", "delete"] }
path "opstend/metadata/*" { capabilities = ["read", "list", "delete"] }
path "sys/seal-status"    { capabilities = ["read"] }
```

OpsTend tries it before it saves it; secrets that are still built in move in a job you
approve. Unsealing, backing up and restoring your own OpenBao is your matter. Until it
is entered, installing an application that needs a secret says where to enter it.

## How applications get their secrets

OpsTend gives an application its secrets as Podman secrets, as environment variables or as
files. When a secret changes, OpsTend removes the old Podman secret and creates it anew -
the running container is not harmed by that. Podman rereads an environment secret when a
container restarts, but not a mounted file, so restarting alone would leave the old value in
the file. That does not happen here: OpsTend always replaces the container, and the new one
starts with the new value in both ways.

## Memory and small installs

Measured with the image and configuration OpsTend uses (OpenBao 2.7, Raft storage, TLS,
audit log), as the container's memory (cgroup):

| State | Memory |
| --- | --- |
| started, sealed | about 16 MB |
| set up and unsealed | about 25 MB |
| 300 secrets written and read, idle | about 30-33 MB |
| highest seen | under 50 MB |

Its data took under 3 MB on disk. OpsTend reserves 128 MB for it and limits it to that,
so one host with 1 GB of memory runs OpsTend and OpenBao; see the
[requirements](operations.md#requirements).

## Standards

The [OpenBao/Vault HTTP API](https://openbao.org/api-docs/): KV version 2, AppRole
sign-in, certificate sign-in for nodes, Shamir unseal, over TLS with the server's
certificate pinned.
