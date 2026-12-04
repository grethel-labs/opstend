# Interfaces and the standards they follow

Every way into or out of OpsTend, and the published standard or official interface it
uses. Where none exists, it says so, and why. Checked on 2 December 2026; a change to an
interface must update this page.

## Into OpsTend

| Interface | Standard | Notes |
| --- | --- | --- |
| Web app and API | HTTPS (TLS 1.2 and 1.3), REST with JSON, described in **OpenAPI 3.1** at `/api/openapi.json` | [API reference](api.md) |
| Versions and changes | **Semantic Versioning**; an operation to be removed is announced with the `Deprecation` (RFC 9745) and `Sunset` (RFC 8594) headers and `deprecated` in the OpenAPI description | [compatibility](../compatibility.md); none is deprecated in 1.0 |
| API tokens | **Bearer tokens** (RFC 6750) | the secret is an Ed25519 key; only its public half is stored |
| Second factor | **TOTP** (RFC 6238), recovery codes | tested against the RFC's vectors |
| Sign-in through your identity provider | **OpenID Connect** Authorization Code flow with **PKCE** (RFC 7636, S256), discovery, keys from **JWKS** (RFC 7517), asymmetric signatures only | groups map to roles; the local emergency account stays |
| Approving from a notification | a link with an **HMAC-SHA256** signature, one job, one account, four hours, once | [notifications](../notifications.md#approving-from-the-notification) |
| AI programs | **Model Context Protocol** 2026-07-28 and 2025-11-25 … 2024-11-05, Streamable HTTP | [MCP](../mcp.md) |
| Monitoring | **Prometheus text exposition** 0.0.4 at `/metrics` | read with any API token |
| Desired state | YAML described by **JSON Schema** 2020-12: [apply](apply.schema.json), [adapters](adapter.schema.json) | editors check files with it |
| Adapters from repositories | **Compose Specification** and Containerfiles are read to draft an adapter | the adapter format itself is OpsTend's own |
| Installed app | **Web App Manifest** and a service worker (PWA) | |
| Published applications (the public entry) | **HTTP/1.1** (RFC 9110, RFC 9112) and **HTTP/2** (RFC 9113) over **TLS 1.2 and 1.3** with the name in **SNI** (RFC 6066); **WebSocket** (RFC 6455, and RFC 8441 over HTTP/2); `Strict-Transport-Security` (RFC 6797); address ranges in **CIDR** notation (RFC 4632) | served by Caddy; no HTTP/3; [Publishing an application](../publishing.md) |
| Releases | **Sigstore** signature of `SHA256SUMS`, SLSA build provenance, **CycloneDX** SBOMs | checked before every self-update |

## Between nodes

| Interface | Standard | Notes |
| --- | --- | --- |
| Transport | **mutual TLS 1.3**, X.509 certificates from the cluster's own CA | the node id is in the certificate |
| Agreement | the **Raft** algorithm (Ongaro, Ousterhout 2014), own implementation | messages are JSON over HTTPS |
| VPN | **WireGuard** | `wg` and `ip`, no wg-quick hooks |

## Out of OpsTend

| System | Standard or official interface | Notes |
| --- | --- | --- |
| Proxmox VE | the official **Proxmox VE REST API** with API tokens | certificate pinned |
| Linux machines | **OpenSSH** with pinned host keys; the distribution's package manager (apt, dnf, zypper, apk, pacman); **systemd** or OpenRC | commands run through an allowlist, never a shell string |
| Containers | **OCI** images and runtime through **Podman**; networks and firewall with **nftables** | |
| VMs on Linux | **libvirt** (`virsh`) | |
| Linux routers | **iproute2** JSON (`ip -j`), the **dnsmasq** lease file, **nftables** (its own table `inet opstend_router`, stateful rules) | [network modules](../network-modules.md) |
| UniFi | the controller's **private API** (`/api/s/<site>`, cookie sign-in) | **Deviation.** Ubiquiti's official Network API (API key) does not yet offer what OpsTend reads (firewall, port profiles); moving reads to it is on the list for network modules. Tested against recorded data only |
| Notifications: ntfy | the **ntfy publish API** (JSON), Bearer token | |
| Notifications: e-mail | **SMTP** (RFC 5321) with **STARTTLS** (RFC 3207) or implicit **TLS** (RFC 8314), plain-text messages (RFC 5322) with `Auto-Submitted` (RFC 3834) | certificates checked |
| Notifications: browsers | **Web Push** (RFC 8030), messages encrypted for the browser (**RFC 8291**, `aes128gcm` RFC 8188), the sender identified by **VAPID** (RFC 8292) | the RFC 8291 example reproduced byte for byte in the tests |
| Notifications: webhooks | **Standard Webhooks** (HMAC-SHA256 over id, time and body; `webhook-id`, `webhook-timestamp`, `webhook-signature`) | verified against the specification's example |
| Language models | **OpenAI Chat Completions** (also local servers), the **Anthropic Messages API** through the official SDK, **Ollama**'s chat API; tool calling in each | |
| Model service | [grethel-labs/inference](https://github.com/grethel-labs/inference): OpenAI-compatible | |
| Certificates for published applications | **ACME** (RFC 8555) with the **HTTP-01** check or **TLS-ALPN-01** (RFC 8737), through Caddy; the directory is Let's Encrypt or any authority that speaks ACME, with its root certificate in PEM | no DNS-01 check; names not in public DNS get a certificate from Caddy's own authority |
| Secrets of applications | the **OpenBao / HashiCorp Vault HTTP API**: KV version 2, AppRole, Shamir unseal; TLS with the server certificate pinned | [Secrets and OpenBao](../secrets.md) |
| Backups outside the fleet | **restic** repositories on the **S3 API** or **SFTP** | encrypted before they leave |
| Vulnerability data | **OSV** schema and API, **CISA KEV** feed, **FIRST EPSS** API; Trivy | |
| Releases | the **GitHub REST API**; when its limit for addresses without an account is used up, the release pages (`releases/latest`) and their **Atom** feed (RFC 4287) | downloads are verified the same way |
| Diagrams | **PlantUML** | |

## Slot contracts

A slot is a job the whole system needs done once (see [target architecture](../target-architecture.md)).
What OpsTend provides for a slot is only the default. This section says, per slot, what
anything else must keep to fill it, how OpsTend checks that, and what it does not check.

### public-entry

The slot is filled in one of three ways ([Publishing an application](../publishing.md)):

| Provider | What you bring | What OpsTend does |
| --- | --- | --- |
| Caddy run by OpsTend, OpsTend's image (default) | nothing | runs the official image `docker.io/library/caddy` in the version its adapter names, and offers its updates like those of any application |
| Caddy run by OpsTend, **an image of your own** | an image that keeps the contract below | the same, from your image; it offers **no updates** for it |
| **Your own reverse proxy** (any software) | a proxy that reads the list below | sets nothing up on any host; keeps the list |

An **adapter of your own cannot fill this slot**, and OpsTend refuses one that declares
`provides: [public-entry]`. What OpsTend writes for the entry is Caddy's JSON
configuration, and what it uses to load it is Caddy's admin socket; the ports, volumes,
files, the capability and the command of OpsTend's adapter are part of how the entry
stays sealed in, is backed up and is counted. An adapter that kept all of that could
differ only in its image, which is the second row. Other software is the third row.

#### An image of your own

`POST /api/public-entry` and `PUT /api/public-entry/{workload_id}/image` take `image`;
`opstend apply` takes `public_entry.image`. Everything in the first table is checked
when the job is prepared, on the entry's host, before anything is stored or changed. A
refusal is the answer of that request (HTTP 422) and says what is wrong.

| The image must | How it is checked |
| --- | --- |
| be named by its digest: `registry/name@sha256:<64 hex digits>`, optionally with a tag before the `@`; the registry is part of the name | the name itself; a tag alone is refused, because it can point to another image later |
| be fetched by the entry's host | `podman pull` there |
| contain Caddy of the same major version as OpsTend's image (2) and run the command it is given (no entry point that ignores it) | `caddy version` in a container of the image; its first word must be `v2.…`. A container that has not finished after 60 seconds is stopped and counts as no answer |
| contain a Caddy that accepts the configuration OpsTend writes: JSON (not a Caddyfile) with the apps `http` (handlers `reverse_proxy`, `subroute`, `headers`, `request_body`, `static_response`; matchers `host`, `remote_ip`, `not`), `tls` (issuers `acme` and `internal`), `pki`, and `logging` to a file with rotation | `caddy validate --config -` with the configuration this entry would get now, in a container of the image. One line is left out: the file with the root certificate of your own certificate authority, which only the running entry has |
| start sealed in exactly like OpsTend's image: read-only root file system, the capabilities `CHOWN`, `SETUID`, `SETGID`, `FOWNER`, `DAC_OVERRIDE`, `NET_BIND_SERVICE` and no others, no new privileges, its own user range, a 64 MB `/tmp` | both commands above run with these options (taken from the plan that deploys the entry), without a network, with empty folders in place of the volumes |

What the job itself then proves, with the way back if it fails:

| The image must | What happens otherwise |
| --- | --- |
| start with the command `caddy run --config /etc/caddy/opstend.json --resume` and listen on ports 80 and 443 | the entry does not come up; a new entry is removed again, a switched one runs its previous image again |
| offer Caddy's admin interface on the Unix socket `/tmp/caddy-admin.sock`, as the configuration says (`admin.listen`), and load a configuration with `caddy reload --config - --address unix//tmp/caddy-admin.sock` | the step that loads the configuration fails; the same way back |
| keep its data where the official image does: certificates and account keys under `/data` (`XDG_DATA_HOME`), the configuration loaded last under `/config` (`XDG_CONFIG_HOME`), and write nothing else but `/var/log/caddy` and `/tmp` | writing elsewhere fails on the read-only file system. That certificates really are under `/data` is **not checked**; elsewhere they would be missing from the backup |

Switching a running entry to another image is tried on a copy of its data first, like an
update. The entry shows the image and the version that Caddy in the running container
reports (`caddy version`). What OpsTend does not judge: what else is in the image.
Plugins run inside the same seal, but they see every request of every published name.

#### Your own reverse proxy

After *I run a reverse proxy myself* (`PUT /api/public-entry/external`), public entries
are still added, withdrawn and removed in OpsTend, as jobs. OpsTend changes nothing on
any host for them and gives the list:

```
GET /api/public-entry/routes        (any API token or signed-in account)
```

```json
{
  "format": 1,
  "provider": "external",
  "routes": [
    {
      "hostname": "media.example.org",
      "upstream": "192.168.1.21:8096",
      "scheme": "http",
      "application": "jellyfin",
      "access": ["192.168.1.0/24"],
      "max_upload_mb": 1024
    }
  ]
}
```

| Field | Meaning |
| --- | --- |
| `format` | `1`. It changes only if a field changes its meaning; fields may be added |
| `hostname` | the full host name to serve, lowercase, never with `*` |
| `upstream` | IPv4 address and TCP port to send the requests to, as things are now: it follows an application that moves |
| `scheme` | always `http`: the application's port is plain HTTP; TLS towards the internet is the proxy's |
| `application` | the application's id in OpsTend |
| `access` | address ranges (CIDR) that may open the name; empty means anyone. Enforcing it is the proxy's job |
| `max_upload_mb` | the largest request body the entry was added with |

The list is complete. A name that is withdrawn or removed, or whose application is
removed, closed off or no longer offers the port, is **not in the list, and the proxy
must stop serving it**: that is how withdrawing works with a proxy of your own, including
the withdrawal OpsTend proposes for an application with an exploited vulnerability. Read
the list as often as you need that to take effect. There is no file and no notification.

What stays yours: certificates, the proxy's own configuration and updates, passing on
the `Host` header and WebSocket upgrades, and that the proxy can reach `upstream` (a
port offered to the local network is bound to its host's address; OpsTend sets no
firewall rule for a proxy it does not run). OpsTend does not look at what the proxy
serves; it counts every application in the list as reached from the internet.

## Not yet

Not built (see the [roadmap](https://github.com/grethel-labs/opstend/blob/main/ROADMAP.md)):
**WebAuthn** passkeys, **ACME** certificates for OpsTend's own web app (published
applications have them), **SNMP** and **LLDP** for network devices,
and moving UniFi reads to Ubiquiti's official Network API once it covers what OpsTend
reads and can be tested on real hardware.
