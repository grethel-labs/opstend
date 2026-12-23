# Interfaces and the standards they follow

Every way into or out of OpsTend, and the published standard or official interface it
uses. Where none exists, it says so, and why. Checked on 4 December 2026; a change to an
interface must update this page.

## Into OpsTend

| Interface | Standard | Notes |
| --- | --- | --- |
| Web app and API | HTTPS (TLS 1.2 and 1.3), REST with JSON, described in **OpenAPI 3.1** at `/api/openapi.json` | [API reference](api.md) |
| Versions and changes | **Semantic Versioning**; an operation to be removed is announced with the `Deprecation` (RFC 9745) and `Sunset` (RFC 8594) headers and `deprecated` in the OpenAPI description | [compatibility](../compatibility.md); none was deprecated in 1.0; `GET /api/network/modules` is since 4 December 2026 |
| API tokens | **Bearer tokens** (RFC 6750) | the secret is an Ed25519 key; only its public half is stored |
| Second factor | **TOTP** (RFC 6238), recovery codes | tested against the RFC's vectors |
| Sign-in through your identity provider | **OpenID Connect** Authorization Code flow with **PKCE** (RFC 7636, S256), discovery, keys from **JWKS** (RFC 7517), asymmetric signatures only | groups map to roles; the local emergency account stays |
| Approving from a notification | a link with an **HMAC-SHA256** signature, one job, one account, four hours, once | [notifications](../notifications.md#approving-from-the-notification) |
| AI programs | **Model Context Protocol** 2026-07-28 and 2025-11-25 … 2024-11-05, Streamable HTTP | [MCP](../mcp.md); `ask_zorec` hands Zorec a question or a task |
| Zorec as an agent for other agent systems | **Agent2Agent (A2A) 1.0**, JSON-RPC 2.0 binding: Agent Card at `/.well-known/agent-card.json`, `SendMessage`, `GetTask`, `ListTasks`, `CancelTask` at `/a2a`, `A2A-Version: 1.0`, the AI access as a **Bearer** token (RFC 6750) | no streaming and no push notifications (the card says so; those methods answer with A2A's own errors); no signed Agent Card. [Use Zorec from Hermes and other agents](../agents.md) |
| Instructions for other agents | **Agent Skills** (`SKILL.md`), packed as an **Agent Plugins 1.0** package (`plugin.json` and `skills/`) | the connection is not in the package: Agent Plugins forbids credentials in it and allows no variables in addresses. Tested with Hermes Agent 0.23.3 |
| Monitoring | **Prometheus text exposition** 0.0.4 at `/metrics` | read with any API token |
| Desired state | YAML described by **JSON Schema** 2020-12: [apply](apply.schema.json), [adapters](adapter.schema.json) | editors check files with it |
| Adapters from repositories | **Compose Specification** and Containerfiles are read to draft an adapter | the adapter format itself is OpsTend's own |
| Images built from source | the **Dockerfile** format, built by `podman build` (Buildah) as an **OCI** image (`--format=oci`) with the **OCI annotations** `org.opencontainers.image.source`, `.revision` and `.version`; the source is GitHub's archive of one commit (`codeload.github.com`), recorded by **SHA-256**; the image is named by its **image ID** (the SHA-256 digest of its configuration) in the adapter's `image_id` | [building from source](../adapters.md#building-from-source); a build gets no secrets and no SSH agent (`RUN --mount=type=secret`, `--mount=type=ssh`) |
| Installed app | **Web App Manifest** and a service worker (PWA) | |
| Published applications (the public entry) | **HTTP/1.1** (RFC 9110, RFC 9112) and **HTTP/2** (RFC 9113) over **TLS 1.2 and 1.3** with the name in **SNI** (RFC 6066); **WebSocket** (RFC 6455, and RFC 8441 over HTTP/2); `Strict-Transport-Security` (RFC 6797); address ranges in **CIDR** notation (RFC 4632) | served by Caddy; no HTTP/3; [Publishing an application](../publishing.md) |
| Releases | **Sigstore** signature of `SHA256SUMS`, SLSA build provenance, **CycloneDX** SBOMs | checked before every self-update |

## Between nodes

| Interface | Standard | Notes |
| --- | --- | --- |
| Transport | **mutual TLS 1.3**, X.509 certificates from the cluster's own CA | the node id is in the certificate |
| Built images | an **OCI** image layout archive (`podman save --format oci-archive`, `podman load`) over the same mutual TLS, with a one-time ticket from the leader; kept only if its image ID is the one asked for | no registry |
| Agreement | the **Raft** algorithm (Ongaro, Ousterhout 2014), own implementation | messages are JSON over HTTPS |
| VPN | **WireGuard** | `wg` and `ip`, no wg-quick hooks |

## Out of OpsTend

| System | Standard or official interface | Notes |
| --- | --- | --- |
| Proxmox VE | the official **Proxmox VE REST API** with API tokens | certificate pinned |
| Linux machines | **OpenSSH** with pinned host keys; the distribution's package manager (apt, dnf, zypper, apk, pacman); **systemd** or OpenRC | commands run through an allowlist, never a shell string |
| Containers | **OCI** images and runtime through **Podman**; networks and firewall with **nftables** | |
| VMs on Linux | **libvirt** (`virsh`) | |
| Network sources | see [below](#network-sources) | [network sources](../network-sources.md) |
| Notifications: ntfy | the **ntfy publish API** (JSON), Bearer token | |
| Notifications: e-mail | **SMTP** (RFC 5321) with **STARTTLS** (RFC 3207) or implicit **TLS** (RFC 8314), plain-text messages (RFC 5322) with `Auto-Submitted` (RFC 3834) | certificates checked |
| Notifications: browsers | **Web Push** (RFC 8030), messages encrypted for the browser (**RFC 8291**, `aes128gcm` RFC 8188), the sender identified by **VAPID** (RFC 8292) | the RFC 8291 example reproduced byte for byte in the tests |
| Notifications: webhooks | **Standard Webhooks** (HMAC-SHA256 over id, time and body; `webhook-id`, `webhook-timestamp`, `webhook-signature`) | verified against the specification's example |
| Language models | **OpenAI Chat Completions** (also local servers), the **Anthropic Messages API** through the official SDK, **Ollama**'s chat API; tool calling in each | |
| Model service run by OpsTend | [grethel-labs/inference](https://github.com/grethel-labs/inference) 1.3.0: **OpenAI Chat Completions** (`GET /v1/models`, `POST /v1/chat/completions`) over **TLS** with the service's own certificate authority, **Bearer** key (RFC 6750); connection data from `inference connect --format json`; images by **OCI** digest; models from **Hugging Face** over HTTPS, checked by **SHA-256** | the default; any adapter that meets the [ai-model contract](#ai-model-run-by-opstend) can take its place. [Model service](../model-service.md); the start is followed in the service's log, which has no standard format |
| Certificates for published applications | **ACME** (RFC 8555) with the **HTTP-01** check or **TLS-ALPN-01** (RFC 8737), through Caddy; the directory is Let's Encrypt or any authority that speaks ACME, with its root certificate in PEM | no DNS-01 check; names not in public DNS get a certificate from Caddy's own authority |
| Secrets of applications | the **OpenBao / HashiCorp Vault HTTP API**: KV version 2, AppRole, Shamir unseal; TLS with the server certificate pinned | [Secrets and OpenBao](../secrets.md) |
| Backups outside the fleet | **restic** repositories on the **S3 API** or **SFTP** | encrypted before they leave |
| Vulnerability data: a service | [grethel-labs/advisories](https://github.com/grethel-labs/advisories): `POST /v1/report` with a list of packages (OSV ecosystem names) or a **CycloneDX** document (written by Trivy), `GET /v1/status`, `GET /readyz`; for the advisories of applications `GET /v1/repositories/github/{owner}/{name}/advisories` (GitHub's **repository security advisories**, forwarded), `POST /v1/query` (the **OSV** query by GIT repository and tag, forwarded) and `POST /v1/threats` (**CISA KEV** and **FIRST EPSS** for CVE ids); the only source of vulnerability data, OpsTend asks no public service itself; **Bearer** key (RFC 6750) over **TLS** (RFC 8446 or 5246) with your own authority; run by OpsTend (advisories 0.3.0): HTTPS only, the service's own authority read with `advisories connection` (JSON: `url`, `ca_pem` as **PEM**, RFC 7468), the address in the certificate's subject alternative names (**X.509**, RFC 5280) | tested against a stand-in for the service and against a server with a generated authority in CI, and against advisories 0.2.0 run by OpsTend on lab machines |
| Releases | the **GitHub REST API**; when its limit for addresses without an account is used up, the release pages (`releases/latest`) and their **Atom** feed (RFC 4287) | downloads are verified the same way |
| Diagrams | **PlantUML** | |

## Network sources

Every network source keeps one contract (`opstend.network.sources.NetworkSource`, see
[network sources](../network-sources.md#for-developers)): it declares what it reads and
which changes it can make, and makes no other. Certificates of HTTPS sources are pinned
when the source is added; answers are read as data, never followed as redirects.

| Source | Standard or official interface | Notes |
| --- | --- | --- |
| Linux routers | **iproute2** JSON (`ip -j`), the **dnsmasq** lease file, **nftables** (its own table `inet opstend_router`, stateful rules) | tested in the lab |
| Proxmox firewall | the official **Proxmox VE API** (`/api2/json`, an API token over HTTPS with the pinned certificate of the Proxmox system): `/cluster/firewall/{options,rules,groups,aliases,ipset}`, `/nodes/{node}/firewall/{options,rules}`, `/nodes/{node}/{qemu,lxc}/{vmid}/firewall/{options,rules}`, `/cluster/resources` | read only, derived from every Proxmox system OpsTend uses; tested on a lab Proxmox VE 9.2.2, against answers written from the Proxmox VE 9.2 API documentation and against answers recorded there |
| SNMP | **SNMPv3** (RFC 3411-3418) with the User-based Security Model (RFC 3414, authentication SHA-2 per RFC 7860, encryption AES per RFC 3826) or **SNMPv2c** (RFC 1901, 3416), GETBULK walks of **IF-MIB** (RFC 2863), **BRIDGE-MIB** (RFC 4188), **Q-BRIDGE-MIB** (RFC 4363), **LLDP-MIB** (IEEE 802.1AB), **ENTITY-MIB** (RFC 6933), **IP-MIB** (RFC 4293), **IP-FORWARD-MIB** (RFC 2096, the interface of the default route); through pysnmp 7.1 | read only; tested in virtual machines on RouterOS 7.24.7 (SNMPv3, SHA-1 and AES-128) and Net-SNMP 5.9 with lldpd on Debian 13 (SNMPv2c and SNMPv3, SHA-256 and AES-128), against recorded walks of both, and against snmpsim answering from a walk written from the MIBs |
| OPNsense | the official **OPNsense REST API** (HTTP Basic with an API key and secret), JSON | read only; tested in a virtual machine on OPNsense 26.7 and against answers recorded there. OPNsense has no read-only API privileges for rules, NAT, VLANs and DHCP; OpsTend only sends `GET` |
| OpenWrt | **ubus over HTTP**: JSON-RPC 2.0 to rpcd through uhttpd (`POST /ubus`, `session login`), as LuCI uses it; the calls an rpcd ACL allows | read only; tested in a virtual machine on OpenWrt 25.12.6 and against answers recorded there |
| MikroTik | the official **RouterOS v7 REST API** (`/rest`, HTTP Basic over HTTPS), JSON | read only; tested in a virtual machine on RouterOS 7.24.7 (CHR) and against answers recorded there |
| UniFi, official API | [official local Network Integration API](https://developer.ui.com/network/v10.6.109/gettingstarted), HTTPS and `X-API-Key` | reads ports, uplinks, clients, networks, and zone-based firewall policy summaries; restart and PoE cycle. Policies are shown by zone because their full filters cannot be represented in OpsTend's path evaluator. Read on real hardware; writes contract-tested |
| UniFi, optional private API | controller web UI API (`/api/s/<site>`); local `X-API-Key` where supported on UniFi OS, or a session cookie with CSRF | **Deviation.** Retains LLDP, port profiles, firmware updates and client blocking. Write actions have not been verified on real UniFi hardware |

## Slot contracts

What must hold to fill a [system service slot](../target-architecture.md#slots-instead-of-fixed-dependencies).
What OpsTend and grethel-labs provide for a slot is only the default. This section says,
per slot, what anything else must keep to take its place, how OpsTend checks that, and
what it does not check. For `ai-model` and `vulnerability-data` an adapter of your own
that meets the contract can be chosen, and it says so with `provides: [<slot>]`; for
`public-entry` it is an image or a reverse proxy of your own. OpsTend checks the
contracts in code (`opstend.model_service.contract`, `opstend.vulndata.contract_problems`,
`opstend.entry.image`) and refuses what misses part of one, saying which part.

### ai-model, run by OpsTend

An adapter can be chosen under **Settings → Zorec & AI → Model service run by OpsTend**
when all of the following hold:

1. **It says what it is:** `provides: [ai-model]`.
2. **It may run in production:** shipped with OpsTend (`curated`) or approved by a person
   (`approved`). A drafted adapter runs only in a sandbox.
3. **One API port, in your network:** across all its services, exactly one port is
   published (`exposure: lan`, TCP). That port is the API. No port is published to the
   internet (`exposure: public`), except one TCP port that the same service names in its
   environment as `GATEWAY_PUBLIC_PORT`: the AI gateway's port for people's own API keys
   ([People's own AI API keys](../ai-keys.md)). Other services may have internal ports.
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
   - `local_model`, only without `model`: the model a gateway's local engine loads at
     start, chosen and sized the same way. A gateway names its models itself (for
     example `local:qwen3.5-4b`), so Zorec does not ask for this value: it takes the
     model the action `connection` marks as `default`. The memory OpsTend reserves is
     what the model needs plus the memory of the services beside the one the setting
     names with `service` (the gateway's own share).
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
  fit the host and reserves their memory plus 512 MB (plus a gateway's own share). It
  serves the model service and the AI gateway with an engine (`inference-gateway`,
  `inference-gateway-vulkan`). Without it, the application reserves the adapter's
  `resources`.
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
| `GET /v1/repositories/github/{owner}/{name}/advisories` | GitHub's published security advisories of the repository, as GitHub's REST API gives them (a list). Only for the advisories of applications; 404 or 501 means the service cannot answer this, and the versions card says to update it |
| `POST /v1/query` with an OSV query (`{"package": {"ecosystem": "GIT", "name": <repository URL>}, "version": <tag>}`) | OSV's answer (`vulns[]`). Only for the advisories of applications |
| `POST /v1/threats` with `{"cves": [...]}` (at most 1,000) | `threats[]` with `cve`, `kev{listed, date_added, due_date, ransomware}` and `epss` (`{score, percentile}` or `null`). Only for the advisories of applications; without it they keep the KEV and EPSS known before |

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
- for HTTPS: have an action `connection` that prints one JSON object with `url`
  (`https://`, on the published port) and `ca_pem` (the authority's certificate, PEM),
  and optionally `names`; OpsTend runs it in a one-off container beside the service
  after the install and after every update, change, restore or move, and trusts only
  that authority. A setting `names` (optional) receives the address OpsTend reaches the
  service at, for the certificate. Once an authority is known for the application,
  OpsTend does not fall back to plain HTTP;
- name every image by its digest;
- have a setting `api_key` of type `secret` with `generate: true` and an `env`: OpsTend
  makes the key up, keeps it sealed, and the service accepts it as its first key.

### password-manager

Only the adapter `vaultwarden` fills this slot. OpsTend reads from it through the
application's second service `vault-client`
([grethel-labs/vault-client](https://github.com/grethel-labs/vault-client), whose README
states the question and the sealed answer): per read one one-off container beside it, the
sign-in of OpsTend's own account on standard input, nothing left unlocked and no port
opened. It runs where one-off exchanges run, which is Podman; on Proxmox LXC OpsTend says
`unsupported`. An adapter of your own is not supported for this slot.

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
| start sealed in exactly like OpsTend's image: read-only root file system, the capabilities `CHOWN`, `SETUID`, `SETGID`, `FOWNER`, `DAC_OVERRIDE`, `KILL`, `NET_BIND_SERVICE` and no others, no new privileges, its own user range, a 64 MB `/tmp` | both commands above run with these options (taken from the plan that deploys the entry), without a network, with empty folders in place of the volumes |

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
      "max_upload_mb": 1024,
      "blocked_paths": ["/admin"]
    }
  ]
}
```

| Field | Meaning |
| --- | --- |
| `format` | `1`. It changes only if a field changes its meaning; fields may be added |
| `hostname` | the full host name to serve, lowercase, never with `*` |
| `upstream` | IPv4 address and TCP port to send the requests to, as things are now: it follows an application that moves and a virtual machine that gets another address |
| `scheme` | `http` for applications and most targets; `https` where the person said the target answers over HTTPS itself (its own certificate, which the entry does not check). TLS towards the internet is the proxy's |
| `application` | the application's id in OpsTend; empty for a virtual machine, host or address |
| `access` | address ranges (CIDR) that may open the name; empty means anyone. Enforcing it is the proxy's job |
| `max_upload_mb` | the largest request body the entry was added with |
| `blocked_paths` | paths this name does not open, each with everything below it, in any case and spelling; often empty. Refusing them is the proxy's job |

The list is complete. A name that is withdrawn or removed, or whose application is
removed, closed off or no longer offers the port, is **not in the list, and the proxy
must stop serving it**: that is how withdrawing works with a proxy of your own, including
the withdrawal OpsTend proposes for an application with an exploited vulnerability. Read
the list as often as you need that to take effect. There is no file and no notification.

What stays yours: certificates, the proxy's own configuration and updates, passing on
the `Host` header and WebSocket upgrades, and that the proxy can reach `upstream` (a
port offered to the local network is bound to its host's address; OpsTend sets no
firewall rule for a proxy it does not run). OpsTend does not look at what the proxy
serves; it counts every application in the list as reached from the internet. Without
an entry and without *I run a reverse proxy myself* the list is empty (`provider` is
`none`): public entries that are still stored are served by nothing.

### Sign-in in front of publications

The slot `identity` (the system service *Users and sign-in*) can also check sign-in for
the public entry OpsTend runs. The oldest running application in production whose
adapter says `provides: [identity]` and has a `forward_auth` block does it:

```yaml
forward_auth:
  service: server                 # answers the checks; plain HTTP
  port: 9000                      # offered with exposure lan or public
  path: /outpost.goauthentik.io/auth/caddy
  prefix: /outpost.goauthentik.io/
  copy_headers: [X-Authentik-Username, X-Authentik-Groups, X-Authentik-Email]
```

**What the entry does** for a name that asks for sign-in: requests under `prefix` go to
the identity service as they are (its sign-in pages and callbacks). Every other request
is first sent as `GET <path>` with the original method and address in
`X-Forwarded-Method` and `X-Forwarded-Uri` (plus `X-Forwarded-Proto` and
`X-Forwarded-Host`), its cookies and headers, and without its body. A 2xx answer lets
the request through, with the `copy_headers` of the answer set on it; the entry removes
those headers from the client's request first, so they cannot be forged. Any other
answer (a redirect to the sign-in page, 401, 403) goes back to the person as it is. When
the identity service does not answer, the name answers **503** and lets nobody through.

**What the adapter must offer**, as actions run in a one-off container beside the
service. OpsTend appends `--` and the arguments; nothing comes on standard input; the
answer is the panel envelope `{"format": 1, "data": ...}` on standard output:

| Action id | Arguments | Must |
| --- | --- | --- |
| `guard-add` | `<hostname> <groups>` | protect the name; `<groups>` is a comma-separated list (lowercase letters, digits, `.`, `_`, `-`) or empty for everyone who can sign in. Adding a name again replaces its groups |
| `guard-remove` | `<hostname>` | stop protecting the name; succeed when it is not protected |
| `guard-list` (read) | none | `data`: a list of `{"hostname": ..., "groups": [...]}` of every name it protects |
| `groups-list` (read, optional) | none | `data`: a list of `{"name": ...}`; the publish form offers them |

A guard is added before the name opens (a refused one stops the job) and removed after
the name is withdrawn or removed. The reconciler asks `guard-list` every ten minutes and
proposes the job `entry.guards` for names that are missing or left over. A drafted
adapter with `forward_auth` runs only on nodes with the node feature `entry-sign-in`.

A name can also ask for sign-in at some of its paths only (`paths` with the mode
`sign_in` and `path_groups`, [closed paths](../publishing.md#closed-paths)): the guard is
then added for the name as above, and the entry asks only for requests under those paths.

**API.** `sign_in` in `POST /api/publications` (`{"mode": "none" | "required",
"groups": [...]}`; unset: `required` for a web name open to everyone when a provider
exists, else `none`), `PUT /api/publications/{id}/sign-in` (a job) and
`GET /api/publications/sign-in-groups`.

## Services an application uses

An application says which services of the fleet it uses with `uses` in its
[adapter](adapter.md), and nobody types an address or a key:

```yaml
uses:
  - slot: vulnerability-data   # or: ai-model
    required: false            # true: not installed or started without it
    service: app               # the service of the application that gets the variables
  - slot: ai-model
    scope: local               # local (default), subscription or cloud
  - slot: directory
    scope: read                # read (default) or manage; see "The Directory" below
```

Only `ai-model`, `vulnerability-data`, `ai-engine` (with `many: true`) and `directory`
can be used; any other id is refused when the adapter is checked, and the error lists the
ones that can. Each slot is named once.

**How far the key of the AI model service reaches.** `scope` (for `ai-model`, and for
`directory` as described below; for `vulnerability-data` it is refused, its key can only
read) is one of `local` (default: the
models of this machine), `subscription` (also the AI subscriptions signed in to the
gateway) or `cloud` (also cloud models). Anything above `local` lets the application spend
your subscriptions and the credit behind them, so it is said in plain words when the
application is installed, is shown on its page, and a person has to approve it: the install
job always waits for approval, and a later connection that would give a farther key (a
service that came after the application, a changed `scope`) is a job that waits for a
person whatever the automation rules say. Changing the `scope` in the adapter is the same
job; it gives a new key and switches the old one off after the change worked. A key that is
only replaced at the scope a person approved (it was refused, or the service moved) needs
no new approval.

**What the application gets.** On installation, and again whenever something changes,
OpsTend gives the named container (all of them when `service` is empty):

| Variable | Value |
| --- | --- |
| `OPSTEND_<SLOT>_URL` | The base address of the service (`<SLOT>` is the slot in capitals with underscores: `VULNERABILITY_DATA`, `AI_MODEL`) |
| `OPSTEND_<SLOT>_TOKEN` | A key made for this application alone. It is a secret of the application: sealed, never shown, never logged |
| `OPSTEND_<SLOT>_CA_FILE` | Path of a file with the certificate authority to trust (`/run/secrets/opstend-<slot>-ca.pem`); only for a service that speaks TLS with an authority of its own |

The key is sent as `Authorization: Bearer <key>`. The application's network stays
closed: its outbound proxy (or, with internet access, its network) may reach the one
address and port of the service and nothing else there, in the proxy and in the host's
workload firewall. The service must be reachable at an IPv4 address.

The application and the service may run on the same host. A service with the two key
actions publishes its ports on a network that Podman does not isolate from the others
(Podman would drop an application's connection to a published port of its own host);
OpsTend's firewall closes it instead, so that only connections to a published port get in,
and of the applications on that host only
from one that was given this way (or may reach the local network).

**When something changes.** OpsTend keeps what it wired with the application and
compares it with the services as they are. When a service moves or its address changes,
the application is connected again (job `workload.rewire`, a backup first, tried on a
copy of the data, back on failure) and keeps its key. When the service is another one
(its authority changed) or refuses the key, the application gets a new key and the old
one is switched off after the change worked. **Give new keys** (`POST
/api/workloads/{id}/rewire` with `rotate`) does that on purpose. When the application is
removed, its keys are switched off and deleted; a service that cannot be asked at that
moment is asked again until it answers.

**When there is no such service.** The application page and the preview say so, in the
reader's language. With `required: false` (the default) it starts without the service
and is connected when one is there; with `required: true` it is not installed or started.

**Older nodes.** An application that uses a service runs only on hosts whose OpsTend
keeps it wired (node feature `service-uses`). While an older node is in the fleet,
nothing is wired and an adapter that names a service is not stored: an older node would
refuse it.

**What a service must offer** so that OpsTend can give each application a key of its
own. OpsTend never hands on its own key. The service is an adapter OpsTend runs, with two
actions of the adapter (see `actions`), run in a one-off container beside the service:

| Action id | Command | Must |
| --- | --- | --- |
| `client-key-add` | the action's command, then `--scope <scope> --` (only for the AI model service: `local`, `subscription` or `cloud`, nothing else is ever passed), then the name of the client | make a key that opens this service only, with the least right it needs (read; for the AI model service no farther than the scope), and print it alone on the **first line** of its output. A name that exists already is refused (exit 1) |
| `client-key-revoke` | the action's command, then the same name | switch that key off, and no other, without a restart. It must succeed when the key is switched off already or the service never saw the name (for example after its data was made anew), so that OpsTend can repeat it until it knows it was heard |

The name is made by OpsTend (`<application>-<8 hex digits>`; lowercase letters, digits and
dashes, at most 63) and is new for every key, also after a failed try; a service may use a
name only once. It is appended as the last argument, and a command should end in `--` so that the name
is never taken for an option; the advisories service has the actions `client-key-add` (`advisories key add --scope read --`)
and `client-key-revoke` (`advisories key revoke --scope read --if-exists --`), the AI
gateway `client-key-add` (`gateway client-key-add`, OpsTend adds `--scope <scope> -- <name>`) and
`client-key-revoke` (`gateway client-key-revoke`). OpsTend asks `GET <url>/models` with the
key to see that the gateway still accepts it (200; 401 for a revoked key). When a try to
make a key fails, OpsTend switches that name off again. When a service has lost its keys,
it refuses the application's key; OpsTend finds that (it asks the service with the key
every ten minutes), proposes the job `workload.rewire` and the application gets a new key.

The service finds the key by comparing in constant time, and keeps the keys apart per
client. A service whose adapter does not have the actions yet is reported to the person ("needs an
update"), and the application is not given a shared key instead.

### The Directory

`uses: [{slot: directory}]` gives an application the FreeIPA of the integration
*Directory*. OpsTend does not run it, so OpsTend makes the application's account itself,
through its own account there (*Make OpsTend's account* under System services,
Directory). The name is `opstend-<application>-<8 hex digits>`, at most 32 characters
(FreeIPA's default limit for user names), and new for every account, like the keys
above.

| `scope` | Account | `OPSTEND_DIRECTORY_URL` | Way there |
| --- | --- | --- | --- |
| `read` (default) | a system account (`uid=<name>,cn=sysaccounts,cn=etc,<base DN>`), made with `sysaccount_add` and a random password | `ldaps://<directory host name>:636` | a network of its own that leads to exactly that address and port 636 and nowhere else (no HTTP proxy carries LDAPS) |
| `manage` | a user (`uid=<name>,cn=users,cn=accounts,<base DN>`) in the group `opstend-applications` | `https://<directory host name>/ipa` (JSON-RPC) | the outbound proxy, to that address and port 443 |

Besides `OPSTEND_DIRECTORY_URL`, `_TOKEN` (the password) and `_CA_FILE` (the Directory's
authority, mode 0444), the application gets `OPSTEND_DIRECTORY_BIND_DN` (its account's
DN) and `OPSTEND_DIRECTORY_BASE_DN` (such as `dc=example,dc=org`). Every container of the
application, its outbound proxy and the one-off containers of its panel commands have an
entry in `/etc/hosts` for the Directory's host name, so the name resolves without the
fleet's DNS and certificates and FreeIPA's Referer check see the right name. The one-off
containers also get the same variables, secrets and networks as the service.

**What `read` may read.** The system account has no rights of its own: it reads what
FreeIPA lets every signed-in account read. With FreeIPA's default permissions that is,
under `cn=accounts`, of people `uid` and `cn` (*System: Read User Standard Attributes*),
`mail` (*System: Read User Addressbook Attributes*), `ipaUniqueID` (*System: Read User
IPA Attributes*) and `memberOf` (*System: Read User Membership*), and of groups their
names and `member` (*System: Read Groups*, *System: Read Group Membership*). Whoever
narrowed these permissions narrows what the application sees.

**What `manage` may do.** The group `opstend-applications` holds the role *OpsTend
applications* with the privileges *User Administrators*, *Group Administrators* and
*OpsTend applications: read DNS* (the permission *System: Read DNS Entries*) and
*OpsTend applications: add and remove hosts* (the permissions *System: Add Hosts*, *System: Remove
Hosts* and *System: Manage Host Enrollment Password*, for a machine that joins with a one-time
password; not the whole of *Host Administrators*); hosts are readable by every account. OpsTend's own account may not make roles - that would let it
raise its own rights - so the role, the group and the privilege are made with the
administrator's login of *Make OpsTend's account*, together with the privilege *System
Accounts Administrators* for OpsTend's role. A fleet whose account was made before this
needs *Make OpsTend's account* once more. `manage` is said in plain words before the
application is installed and needs a person's approval, like an AI key above the least.
FreeIPA marks a password set by an administrator as expired: OpsTend changes it once
through `/ipa/session/change_password` before the application gets it, asks every ten
minutes whether the account still signs in, and gives a new account after 60 days,
before FreeIPA's default of 90 lets the password run out.

**Limits.** System accounts need FreeIPA 4.13 or later; an older one refuses `read`
with a clear reason. An application on an older OpsTend node is not given the Directory
(node feature `directory-uses`). The account goes when the application is removed or
no longer uses the Directory; a Directory that cannot be asked then is asked again until
it answers.

## Not built

**WebAuthn** passkeys; **ACME** certificates for OpsTend's own web app (published
applications have them); changes to
network devices through SNMP, OPNsense, OpenWrt or MikroTik; SNMP traps. See the
[roadmap](https://github.com/grethel-labs/opstend/blob/main/ROADMAP.md).
