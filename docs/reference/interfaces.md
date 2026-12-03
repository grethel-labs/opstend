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

## Not yet

Not built (see the [roadmap](https://github.com/grethel-labs/opstend/blob/main/ROADMAP.md)):
**WebAuthn** passkeys, **ACME** certificates for OpsTend's own web app (published
applications have them), **SNMP** and **LLDP** for network devices,
and moving UniFi reads to Ubiquiti's official Network API once it covers what OpsTend
reads and can be tested on real hardware.
