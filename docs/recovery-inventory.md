# Recovery inventory

For every slot of a [system service](target-architecture.md), what durable state its
provider holds, how a consistent copy is taken, where it goes, what is made again, and who
owns backup and restore. The same text is served, with the newest facts of each step, at
`GET /api/disaster/inventory` (administrators). The source is
`src/opstend/disaster/inventory.py`; a test fails the build when a slot has no entry, and
when an adapter that fills a slot keeps state but marks no volume for backup. **A new
stateful provider needs its entry before it can be enabled.**

What the cluster reports per provider, each apart: the latest backup, the latest copy
outside the fleet, the latest verification of that copy, the latest restore test, and the
latest restore that started from a copy outside. Overdue and failed steps are listed as
problems. A restore test of a local backup is never shown as proof of recovery from
outside storage.

| Slot | Provider | State | Taken how and where | Made again | Owner |
| --- | --- | --- | --- | --- | --- |
| Remote access | built-in WireGuard | hub identity, peers and the keys OpsTend holds, routes, policy | OpsTend's state copy | keys held only by a peer | OpsTend |
| Remote access | your own VPN | yours | not taken | | you |
| Secrets | managed OpenBao | raft storage; AppRole, unseal keys (automatic mode) and TLS key sit in OpsTend's state copy | application backup, then outside storage | leases, tokens | OpsTend; the administrator for human unseal shares |
| Secrets | your own OpenBao or Vault | yours | not taken | | you |
| Users and sign-in | built-in | accounts, second factors, API token keys, revocations | state copy | sessions | OpsTend |
| Certificates | built-in authority | CA and signing key | state copy | node certificates | OpsTend |
| Directory | managed | database, keys, DNS zone | application backup | tickets | OpsTend ([Directory issue](https://github.com/grethel-labs/directory/issues/4)) |
| Time | each host | node configuration | state copy | the time itself | host operator |
| Notifications | built-in | routing, credential references, Web Push identity and subscriptions | state copy | transient messages | OpsTend |
| AI model | managed | settings and keys; model files download again | state copy, application backup | models | OpsTend |
| Backups | restic to S3 or SFTP | location, pins, passwords, keys (in the state copy); the repository | atomic restic snapshots | nothing | the administrator keeps password and recovery code |
| Vulnerability data | managed advisories | none kept; keys made by hand and the service's authority are lost with its volume | not backed up on purpose | the mirror | OpsTend |
| Public entry | managed Caddy | `/data` (ACME account, certificates, keys), `/config`; routes in the state copy | application backup, then outside storage; access logs not | image from its pinned digest | OpsTend; DNS and router cutover are yours |
| Credentials for AI, Shared storage | planned | needs an entry with its state and recovery policy before it is enabled | | | |

Not covered by OpsTend, by design: anything marked *not taken* above, and short-lived
credentials, which are issued again. Later revocations are carried by the state copy,
which is at most ten minutes behind a change; a revocation made in that window is lost if
the site is lost with it, and is made again by the administrator after the restore.
