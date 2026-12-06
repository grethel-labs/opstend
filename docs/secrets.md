# Secrets and OpenBao

**English** · [Deutsch](de/geheimnisse.md) · [Français](fr/secrets.md) · [Italiano](it/segreti.md) · [Español](es/secretos.md)

Applications need passwords and keys. By default OpsTend keeps them in its own store:
encrypted with the cluster's data key (AES-256-GCM) in the replicated state, never in
jobs, logs or answers of the API. You can keep them in **OpenBao** instead - run by
OpsTend, or your own OpenBao or HashiCorp Vault. **Settings → Secrets.**

## What stays in OpsTend's own store

The way into OpenBao (its address, the certificate to trust, OpsTend's AppRole), the
unseal keys in automatic mode, OpsTend's own secrets (notification tokens, sign-in
settings, the VPN) and the secrets of OpenBao itself. So nothing needed to reach or
restore OpenBao is only inside it.

## OpenBao run by OpsTend

**Run OpenBao** prepares one job: OpenBao 2.7 starts on the host you choose, with a
certificate of its own - not one from the cluster's authority, so its container can
never pass for a node -, OpsTend sets it up (Raft storage, a KV version 2 mount
`opstend`, an AppRole for itself), gives the root token up and moves the secrets of
applications into it. The secrets live at `opstend/apps/<application>/<secret>`.

## Unsealing

OpenBao is sealed after every restart. You choose who opens it:

- **OpsTend, by itself** (default). Convenient. Whoever takes over a controller of
  OpsTend can then open OpenBao too.
- **A person.** Safer. When OpenBao is set up, you get the unseal keys **once**
  (for example 2 of 3 needed) - keep them apart. After a restart OpenBao shows up under
  *needs you*, your phone hears about it, and on **Settings → Secrets** you paste the
  keys, one after another, with the progress shown and the applications that wait.
  OpsTend passes each key on and keeps nothing of it.

You can switch later: to manual mode (you get the keys once, OpsTend deletes its copy)
or back to automatic (you give the keys).

While OpenBao is sealed or cannot be reached, **running applications keep running**.
What would take an application down and build it up again - an update, a change of
settings, a move, closing it off - stops before it changes anything and says why.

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
  change those secrets if that matters.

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

## Your own OpenBao or Vault

**Use your own OpenBao or Vault**: the address, the CA certificate if it is not a public
one, and an AppRole for OpsTend. It needs a KV version 2 mount `opstend` and this policy:

```hcl
path "opstend/data/*"     { capabilities = ["create", "read", "update", "delete"] }
path "opstend/metadata/*" { capabilities = ["read", "list", "delete"] }
path "sys/seal-status"    { capabilities = ["read"] }
```

OpsTend tries it before it saves it, then **Move them into OpenBao**. Unsealing your
own OpenBao is your matter.

## How applications get their secrets

OpsTend gives an application its secrets as Podman secrets, as environment variables or as
files. When a secret changes, OpsTend removes the old Podman secret and creates it anew -
the running container is not harmed by that. Podman rereads an environment secret when a
container restarts, but not a mounted file, so restarting alone would leave the old value in
the file. That does not happen here: OpsTend always replaces the container, and the new one
starts with the new value in both ways.

## Moving back

**Move them back into OpsTend's store** is a job, like the move into OpenBao; each can
be rolled back. Afterwards **Stop using OpenBao** forgets the way in. An OpenBao run by
OpsTend stays as an application until you remove it.

## Standards

The [OpenBao/Vault HTTP API](https://openbao.org/api-docs/): KV version 2, AppRole
sign-in, Shamir unseal, over TLS with the server's certificate pinned.
