# Interfaces and the standards they follow

Every way into or out of OpsTend, and the published standard or official interface it
uses. Where none exists, it says so, and why. Checked on 4 December 2026; a change to an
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
| Model service run by OpsTend | [grethel-labs/inference](https://github.com/grethel-labs/inference) 0.1.0: **OpenAI Chat Completions** (`GET /v1/models`, `POST /v1/chat/completions`) over **TLS** with the service's own certificate authority, **Bearer** key (RFC 6750); connection data from `inference connect --format json`; images by **OCI** digest; models from **Hugging Face** over HTTPS, checked by **SHA-256** | the default; any adapter that meets the [ai-model contract](#ai-model-run-by-opstend) can take its place. [Model service](../model-service.md); the start is followed in the service's log, which has no standard format |
| Secrets of applications | the **OpenBao / HashiCorp Vault HTTP API**: KV version 2, AppRole, Shamir unseal; TLS with the server certificate pinned | [Secrets and OpenBao](../secrets.md) |
| Backups outside the fleet | **restic** repositories on the **S3 API** or **SFTP** | encrypted before they leave |
| Vulnerability data: built in | the **OSV** API (`/v1/querybatch` with paging, `/v1/vulns`) and schema, **CVSS** 3.x vectors, the **CISA KEV** feed (conditional requests), the **FIRST EPSS** API; Trivy's JSON report for images | [Vulnerability data](../vulnerability-data.md) |
| Vulnerability data: a service | [grethel-labs/advisories](https://github.com/grethel-labs/advisories): `POST /v1/report` with a list of packages (OSV ecosystem names) or a **CycloneDX** document (written by Trivy), `GET /v1/status`, `GET /readyz`; Bearer key, TLS with your own authority | tested against a stand-in for the service, not yet against the service itself |
| Releases | the **GitHub REST API**; when its limit for addresses without an account is used up, the release pages (`releases/latest`) and their **Atom** feed (RFC 4287) | downloads are verified the same way |
| Diagrams | **PlantUML** | |

## Slot contracts

What an application must offer to fill a [system service slot](../target-architecture.md#slots-instead-of-fixed-dependencies).
The applications of grethel-labs are the default; an adapter of your own that meets the
contract can be chosen in their place, and it says so with `provides: [<slot>]`. OpsTend
checks the contract in code (`opstend.model_service.contract`,
`opstend.vulndata.contract_problems`) and refuses an adapter that misses part of it,
saying which part.

### ai-model, run by OpsTend

An adapter can be chosen under **Settings → Zorec & AI → Model service run by OpsTend**
when all of the following hold:

1. **It says what it is:** `provides: [ai-model]`.
2. **It may run in production:** shipped with OpsTend (`curated`) or approved by a person
   (`approved`). A drafted adapter runs only in a sandbox.
3. **One API port, in your network:** across all its services, exactly one port is
   published (`exposure: lan`, TCP). That port is the API. No port is published to the
   internet (`exposure: public`); other services may have internal ports.
4. **Pinned images:** every service names its image by digest
   (`registry/name:tag@sha256:…`), the same rule as for every system service.
5. **A key OpsTend generates:** a setting of `type: secret` with `generate: true`. It is
   named `api_key`, or it is the adapter's only generated secret. OpsTend makes it up at
   installation, seals it, and sends it as the Bearer key (RFC 6750) with every request.
   The service must refuse requests without it; OpsTend does not test that.
6. **Nothing else to fill in:** every other required setting has a default. OpsTend fills
   only these, when the adapter has them:
   - `model`: the model to load. If it lists `options`, one of them is chosen; otherwise
     it is free text (letters, digits and `._:/@+-`, at most 200 characters). If there
     is no `model` setting, the service decides.
   - `names` (string): the address or names clients use, for example for the service's
     own certificate. The host's address is the default.
   - `context` (number): the context window in tokens.
7. **An OpenAI-compatible API:** `GET <url>/models` lists the models (`data[].id`), and
   `POST <url>/chat/completions` answers. Before Zorec uses the service, OpsTend asks for
   its models and one short answer (at most 16 tokens) with the key. If either fails, the
   job stops and Zorec stays as it was.
8. **Where the API is:** either
   - an action `connection` (`actions: [{id: connection, …}]`) whose command prints one
     JSON object: `url` (`http://` or `https://`, the base of the API, for example
     `https://10.0.0.5:9444/v1`), optionally `ca_pem` (the PEM certificate authority
     OpsTend trusts for exactly this source), and optionally `models` (a list of ids, or
     of objects with `id`, `context_tokens` and `default`). If `models` is given, the
     model chosen must be in it; or
   - no such action: then the person enters the address of the API. It must use
     `http://` or `https://`, the host's address (or one of the `names`) and the API port.
     The default is `http://<host>:<port>/v1`. Plain HTTP is accepted because the port is
     reachable only in your network. HTTPS without `ca_pem` must use a certificate the
     node already trusts. If the service names its model otherwise than the `model`
     setting (a file or repository), the model it offers first is used.

9. **Optional: where each model runs.** An entry of `GET <url>/models` may say
   `class`: `local` (in your network), `subscription` or `cloud` (questions leave your
   network). OpsTend then asks with `?scope=local`, `?scope=subscription` (local and
   subscriptions) or `?scope=cloud` (all) and checks the permission to send fleet data
   out per model; a server that does not know `scope` lists all its models. Entries with
   `alias: true`, `visible: false` or `in_aliases: false` are not chosen automatically,
   and `scores.performance` (0-100) ranks the models to try. Without `class`, the whole
   source counts as in your network.

Optional extras, which only the adapters of grethel-labs have today:

- **A model table** shipped with OpsTend (`catalog/inference-models.json`). It gives the
  download size and the memory each model needs. With it, OpsTend offers only models that
  fit the host and reserves their memory plus 512 MB. Without it, the application
  reserves the adapter's `resources`.
- **A start OpsTend reads in the log:** the download progress lines of the model service.
  With them, the job shows how far the download is, stops when it has not moved for 30
  minutes, and waits as long as the size needs at 1 MB/s plus 30 minutes. Without them,
  the job waits for the API port to open: at most 2 hours, and it stops earlier when the
  container is gone or has stopped (four checks in a row, 15 seconds apart).

### vulnerability-data

**The API** (a service you connect, or one OpsTend runs). Every request carries
`Authorization: Bearer <key>`; JSON in and out.

| Request | What OpsTend needs from the answer |
| --- | --- |
| `GET /v1/status` | `ready` (boolean); `ecosystems[]` with `name` and `loaded` (boolean) and `updated` (RFC 3339); optional `progress` (0 to 1 or 0 to 100) while it loads |
| `GET /readyz` | 200 when loaded, 503 while it loads (asked only when `/v1/status` has no `ready`) |
| `POST /v1/report` with `{"packages": [{"ecosystem", "name", "version"}]}` | `findings[]` and `coverage[]`, below. Ecosystems are OSV names (`Debian:12`); names are source packages for Debian, Ubuntu and Alpine |
| `POST /v1/report` with a CycloneDX JSON document (`bomFormat: "CycloneDX"`, as Trivy writes it) | the same, for its `components`: the contents of an image |

- `findings[]`: `package{ecosystem, name, version}`, `cve` (or `id`), `summary`,
  `severity{level: critical|high|medium|low|unknown}`, `fixed[]`,
  `kev{listed}`, `epss{score}` (0 to 1) or `null`.
- `coverage[]`: per ecosystem asked, `ecosystem`, `source` (`mirror`, `upstream` or
  `none`: anything else counts as `none`), `updated`, `packages`, and optionally
  `newest` (`YYYY-MM-DD`, the newest advisory of exactly this release; a release silent
  for a year is reported as no longer supported). Contents it cannot look up are
  counted under `unmapped:<purl type>`.
- Errors: 401 or 403 for a wrong key, 413 for a request too large (OpsTend sends
  halves), 429 with `Retry-After`, 503 while it loads, otherwise
  `{"error": {"code", "message"}}`.
- Before OpsTend uses a service it asks for an old `openssl` of a release the service
  mirrors and expects findings.

**An adapter OpsTend runs** must in addition:

- be curated or approved (a draft runs only in a sandbox);
- offer `vulnerability-data` in `provides`;
- have exactly one service that publishes a port: the API above, plain HTTP inside the
  application's sealed network or HTTPS;
- name every image by its digest;
- have a setting `api_key` of type `secret` with `generate: true` and an `env`: OpsTend
  makes the key up, keeps it sealed, and the service accepts it as its first key.

## Not yet

Not built (see the [roadmap](https://github.com/grethel-labs/opstend/blob/main/ROADMAP.md)):
**WebAuthn** passkeys, **ACME** certificates, **SNMP** and **LLDP** for network devices,
and moving UniFi reads to Ubiquiti's official Network API once it covers what OpsTend
reads and can be tested on real hardware.
