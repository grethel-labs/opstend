# Security

## Trust boundaries

| Boundary | Protection |
| --- | --- |
| Browser → API | HTTPS, scrypt passwords, HttpOnly SameSite=Strict session, CSRF header, role checks (viewer, operator, admin), login rate limit, strict CSP |
| First start | A fresh node can only be set up or connected with its setup code (rate limited, deleted afterwards) |
| Scripts → API | API tokens: shown once, stored as a hash, never more rights than their creator has now, cannot manage tokens or open consoles; revoked on every node at once |
| API → host | Unprivileged service; root work only through the agent's allowlist; no shell strings |
| Node ↔ node | Mutual TLS 1.3 with the cluster CA; join tokens are single-use, expire after 30 min and are bound to the certificate request |
| OpsTend → Proxmox/UniFi | Least-privilege accounts; certificate pinned at adoption |
| OpsTend → Linux | SSH keys, `StrictHostKeyChecking=yes` with a pinned known_hosts |
| Adding a host | The person confirms the SSH host key or certificate fingerprint first; the password or key is used once, kept in memory only and never replicated |
| External host → your network | The VPN hub's firewall lets it reach only OpsTend's two ports unless you allow your whole network for it; a taken-over VPS does not open your LAN |
| VPN configuration (root) | A validated schema without hooks or free text; applied with `ip`, `wg` and `nft` argument lists |
| Moving data | Node to node over cluster mutual TLS; root-side import never follows symlinks and deletes nothing from an incomplete stream |
| Fixed addresses | Only private addresses; an address in use elsewhere is not claimed, and only addresses OpsTend added are removed |
| Application → host and network | A host firewall (`opstend isolate`) closes every workload network: towards its own host only DNS; no private networks (LAN, VPNs, other applications) unless a person allows “May reach devices in your local network” for it, and then still not its own host. It is set before the first container starts, restored at boot before containers return and by the agent if removed. Containers also run in their own user namespace with all capabilities dropped. |
| Releases → nodes | Sigstore signature of SHA256SUMS bound to the release workflow identity; checksum of the wheel; fail closed; automatic rollback when the new version is unhealthy |
| Model → actions | Model output is data; actions are checked against the registry and need the same approval as any job |

## Secrets

Secrets live in files under `/etc/opstend/secrets` (0600, owner `opstend`) or systemd
credentials. They are never stored in the replicated state, jobs, logs or Zorec context.
Join tokens are the exception: the one-time secret is replicated so any voter can
verify the proof; it expires after 30 minutes and is deleted on use.

## Automation limits

Disruptive work waits for the maintenance window unless a known exploited issue is
reachable from outside. Each target has a retry budget and cooldown; when they are
used up OpsTend stops and asks. The kill switch pauses all automatic changes.

## Reporting

Please report vulnerabilities privately through GitHub security advisories of
`grethel-labs/opstend`.

## What isolation does not cover

- **VMs and containers you create yourself** in Proxmox or libvirt use your networks as
  you configured them; OpsTend does not isolate them.
- An application **allowed into the local network** can reach your devices; allow it only
  where it is needed. Other devices on that network see it as its host.
- A **kernel vulnerability** that breaks out of a container breaks this boundary too. Keep
  hosts patched; run software you do not trust at all in a VM.
- Devices you pass into a container (GPU, USB) are shared with it.
