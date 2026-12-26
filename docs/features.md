# OpsTend in detail

**English** · [Deutsch](de/funktionen.md) · [Français](fr/fonctionnalites.md) · [Italiano](it/funzionalita.md) · [Español](es/funciones.md)

**Works with:** Proxmox VE · Debian · Ubuntu · Fedora · openSUSE · Alpine · Arch · Podman · libvirt · UniFi · SNMP · OPNsense · OpenWrt · MikroTik · WireGuard · Trivy · OSV · KEV · EPSS · Ollama · llama.cpp · vLLM · Claude · OpenAI · Gemini

## What is OpsTend?

**OpsTend is a self-managing system for your computers.** Servers, mini PCs, VMs and
containers – at home, in the office, on a rented server – run as one system with one simple
app. It watches what runs on them, repairs, updates and secures it, and asks you only when
a person should decide. Any software arrives through an **adapter** that AI builds between
that software and OpsTend, which is meant to bring monitoring, updates, backups, control
and adaptation with it. Everything runs **sealed in**, so that a taken-over application
does not take over your system.

## Add hosts, move services, survive failures

- **Bring your own VPN** if you have one: your WireGuard server (wg-easy, OPNsense …), NetBird, Tailscale or any other.
- **Hosts → +** searches your network. Confirm a fingerprint, log in once, done – for Linux
  and Proxmox VE. **External hosts** get a WireGuard tunnel; OpsTend creates the VPN service
  on the best-placed node when there is none yet.
- **Move applications** to another host while they run. The data is copied first, the service
  stops only for the last changes, and a failure puts it back where it was.
- **Proxmox HA:** join standalone nodes into one cluster in the app and see, for every VM and
  container, what it still needs to fail over.

<table>
  <tr>
    <td width="50%"><img src="screenshots/add-host.png" alt="Network search for new hosts" /><br /><sub><b>Network search:</b> pick a host, confirm its fingerprint, log in once.</sub></td>
    <td width="50%"><img src="screenshots/vpn.png" alt="Site VPN with connected external host" /><br /><sub><b>Site VPN:</b> external hosts, handshakes, and moving the VPN service.</sub></td>
  </tr>
  <tr>
    <td><img src="screenshots/move.png" alt="Moving an application to another host" /><br /><sub><b>Move</b> an application, optionally with a fixed address that moves along.</sub></td>
    <td><img src="screenshots/proxmox-clusters.png" alt="Proxmox cluster overview" /><br /><sub><b>Proxmox clusters:</b> quorum, nodes and highly available VMs and containers.</sub></td>
  </tr>
</table>

## Applications in the catalog

Each runs sealed in, with the devices and network access you allow – try it in a sandbox first.

<!-- generated:catalog (scripts/docs_reference.py) -->

| Application | What it does |
| --- | --- |
| [Advisories](https://github.com/grethel-labs/advisories) | Answers which known vulnerabilities affect a list of packages, from a local mirror of OSV, CISA KEV and FIRST EPSS data. |
| [AI gateway](https://github.com/grethel-labs/inference) | One OpenAI-compatible API for local models (llama.cpp on the CPU), your own subscriptions (ChatGPT through Codex, Gemini, Ollama) and cloud APIs with a key, with a management page. |
| [AI gateway (engines elsewhere)](https://github.com/grethel-labs/inference) | One OpenAI-compatible API for your own subscriptions (ChatGPT through Codex, Gemini, Ollama) and cloud APIs with a key, with a management page. |
| [AI gateway (GPU)](https://github.com/grethel-labs/inference) | One OpenAI-compatible API for local models (llama.cpp on a GPU through Vulkan), your own subscriptions (ChatGPT through Codex, Gemini, Ollama) and cloud APIs with a key, with a management page. |
| [Gitea](https://gitea.com) | Git hosting with issues, pull requests and packages. |
| [Home Assistant](https://www.home-assistant.io) | Home automation for lights, sensors and devices. |
| [Inference](https://github.com/grethel-labs/inference) | Language models on your own hardware behind an OpenAI-compatible API (llama.cpp). Runs on the CPU. |
| [Inference (GPU)](https://github.com/grethel-labs/inference) | Language models on your own hardware behind an OpenAI-compatible API (llama.cpp). Runs on a GPU through Vulkan. |
| [Inference engine (CPU)](https://github.com/grethel-labs/inference) | A local language model as a service of its own (llama.cpp on the CPU), used by the AI gateway on any host of the fleet. |
| [Inference engine (GPU)](https://github.com/grethel-labs/inference) | A local language model as a service of its own (llama.cpp on a GPU through Vulkan), used by the AI gateway on any host of the fleet. |
| [Internxt WebDAV](https://github.com/internxt/cli) | Internxt's own WebDAV server. It signs in to your Internxt account and offers the storage as a WebDAV location inside the fleet, as an alternative to the direct way under Settings, Storage. |
| [Jellyfin](https://jellyfin.org) | Media server for films, series, music and photos. |
| [Mosquitto MQTT](https://mosquitto.org) | MQTT broker for sensors and home automation. |
| [OpenBao](https://openbao.org) | Secrets store (the open fork of Vault) that holds the secrets of your applications and services. OpsTend runs it as a system service. |
| [Paperless-ngx](https://docs.paperless-ngx.com) | Scans, recognizes and archives documents. |
| [Public entry (Caddy)](https://caddyserver.com) | The one door from outside. Serves your applications under their host names over HTTPS and gets their certificates. |
| [quality-guard](https://github.com/grethel-labs/quality-guard) | Checks every repository against one house standard: linters, type checkers, tests and structure rules for each language, run sealed in after each push, with the results as commit statuses and pull request checks on GitHub, GitLab or Forgejo. |
| [repo-guard](https://github.com/grethel-labs/repo-guard) | Keeps the dependencies of repositories on GitHub, GitLab or Forgejo current and safe: update pull requests, own tests in a sandbox, review agents, auto-merge by policy. |
| [Uptime Kuma](https://github.com/louislam/uptime-kuma) | Monitors websites and services and notifies you when they fail. |
| [Vaultwarden](https://github.com/dani-garcia/vaultwarden) | Password manager compatible with Bitwarden apps, with sign-in through the Directory account (OpenID Connect). |
| [Whoami test service](https://github.com/traefik/whoami) | Tiny web service that shows request details. Useful to test networks and publishing. |

<!-- /generated:catalog -->

New services that projects publish for OpsTend – by default those of grethel-labs on
GitHub – appear apart from these, with their signatures checked and their images pinned;
you add one as a draft and try it in a sandbox first. Once approved, a service follows its new
signed releases by itself, unless a release may reach more: then an administrator decides
([how](adapters.md#services-their-projects-publish)).

## Why OpsTend?

- **Decisions first, not dashboards.** The start page shows what needs you: incidents, pending approvals and what OpsTend is fixing right now. Every change is a job with a plain-language preview, approval (or your policy), execution, readback and rollback.
- **Proxmox and beyond.** Start, stop, snapshot, back up, clone and migrate VMs, LXC and containers with the same buttons on Proxmox VE, libvirt and Podman – on any Linux distribution and architecture.
- **A network view that connects the dots.** Ports, VLANs, PoE and Wi-Fi from your network sources (UniFi, SNMP, OPNsense, OpenWrt, MikroTik, Linux routers; several at once) joined with Proxmox bridges, the network cards of VMs and containers, firewall rules and WireGuard. OpsTend finds what no single system sees – *a VM tagged VLAN 40 on a port that does not carry it* – and explains paths: *why can't my phone reach the media server?*
- **Applications in sealed boxes.** Each app gets its own network. A host firewall keeps it away from its host and your local network unless you allow it. Internet is off, limited to named hosts, or on – your choice; two apps talk only over a link you create. Containers run in their own user namespace: root inside is an unprivileged user on the host.
- **Applications that update themselves safely.** New versions are first tried on a copy of the data; if one fails for real, data and the exact old version come back ([how](app-updates.md)).
- **A failed host is not the end.** Its applications can start on another host from their backups, after asking or by itself ([how, and its limits](resilience.md)).
- **Backups that are proven.** Every night each application is backed up to another host, stopping it only briefly; OpsTend restores the newest backup in a sealed sandbox to prove it works and can put an application back to any of them ([details and limits](backups.md)).
- **Any software.** Give a GitHub repository or installation instructions: your model writes the adapter, OpsTend tries it in a sealed sandbox, and the model improves it from the results until the checks pass. You approve it before it runs ([how it works and its safety rules](adapters.md)). Without AI, fixed rules make a first draft.
- **Sandboxes before production.** Try an app in a time-limited copy with checks, then take it into operation with one click.
- **Security on its own.** Packages and images scanned with Trivy or OSV, ranked by CISA KEV, EPSS and whether a service is reachable from outside; hardening checks for every host.
- **Self-managing and highly available.** Applications are checked every 30 seconds and repaired, security updates run in the maintenance window, OpsTend updates itself in coordinated waves without losing quorum, and roles move off failed nodes – within budgets, cooldowns and a kill switch. Several nodes share the work; a Raft-replicated state survives the loss of the leader. (Network sources other than Linux routers, and rollouts to UniFi devices, are tested against recorded or hand-written answers only.)
- **Works without AI.** Inventory, scans, updates and self-healing need no model. AI adds answers, guidance and help in consoles – with permissions that show exactly what each one adds.

## Meet Zorec

Zorec knows the live state of your systems and works *in* the app: it opens the right page,
points at the element it talks about, fills in forms for you to check, draws diagrams in a side
panel and prepares jobs that run after your approval – with their progress right in the chat.
<p align="center">
  <img src="zorec/mood-quiet.svg" width="72" alt="calm" /> <img src="zorec/gesture-thinking.svg" width="72" alt="thinking" />
  <img src="zorec/gesture-awaiting-approval.svg" width="72" alt="waiting for you" /> <img src="zorec/gesture-recovered.svg" width="72" alt="recovered" />
  <img src="zorec/mood-critical.svg" width="64" alt="critical" /> <img src="zorec/mood-sleepy.svg" width="64" alt="dozing" /><br />
  <sub>Zorec's face shows what he is doing and how your systems are –
  <a href="zorec.md">all 18 gestures and 10 moods</a>.</sub>
</p>

In a host or container console, type `@zorec` and a question: it reads the screen, explains,
and proposes commands that run in your shell only when you press Enter. Before the screen
goes to the model, keys, tokens and the values of the secrets of the applications that the
console reaches are taken out. If one of those secrets cannot be read at that moment (for
example, OpenBao does not answer), Zorec gets no output at all.

Zorec also works as an infrastructure agent inside other agent systems such as
[Hermes Agent](https://hermes-agent.nousresearch.com/), Claude Code or Codex: they ask it
questions or hand it tasks over MCP or A2A, and every change still waits for your approval
([Use Zorec from Hermes and other agents](agents.md)).

Bring your own model: a server in your network (Ollama, llama.cpp, vLLM, LM Studio), an API key
for Claude, OpenAI, Gemini, Mistral or OpenRouter, or a subscription (ChatGPT through Codex,
Gemini) through the AI gateway from the catalog. An automatic model search tests the models your providers offer
with fixed checks and switches only to a better one; the previous model stays as a fallback.

<table>
  <tr>
    <td width="50%"><picture><source media="(prefers-color-scheme: dark)" srcset="screenshots/zorec-dark.png" /><img src="screenshots/zorec.png" alt="Zorec explains a network path and draws it" /></picture><br /><sub><b>Zorec</b> explains how two devices reach each other and draws the path.</sub></td>
    <td width="50%"><img src="screenshots/console.png" alt="Host console" /><br /><sub><b>Consoles</b> for hosts and containers, with <code>@zorec</code> built in. Proxmox VMs open their screen through noVNC.</sub></td>
  </tr>
  <tr>
    <td><img src="screenshots/install.png" alt="Install wizard with isolation preview" /><br /><sub><b>Applications</b> install in three steps: settings, host, and a review that draws the isolation; resources, devices (GPU, USB, HDMI) and network are under **Advanced**.</sub></td>
    <td><img src="screenshots/ai.png" alt="AI settings" /><br /><sub><b>AI settings:</b> models, permissions with what they add, and the automatic model search.</sub></td>
  </tr>
  <tr>
    <td><picture><source media="(prefers-color-scheme: dark)" srcset="screenshots/topology-dark.png" /><img src="screenshots/topology.png" alt="Network topology" /></picture><br /><sub><b>Topology</b> drawn with <a href="https://github.com/grethel-labs/excaliplant">excaliplant</a>: clickable, as high as the drawing, layers for cabling, networks and access.</sub></td>
    <td><img src="screenshots/cluster.png" alt="Cluster and roles" /><br /><sub><b>Cluster:</b> roles spread over nodes by capacity and labels, with Raft voters chosen for the failure you want to survive.</sub></td>
  </tr>
</table>

## Try it

```sh
git clone https://github.com/grethel-labs/opstend && cd opstend
uv sync && (cd web && npm ci && npm run build) && uv run opstend demo
# open http://127.0.0.1:8080 – an example site with Proxmox, Linux, two network sources (UniFi and an SNMP switch) and a few real-looking problems
```

## Install

On any Linux machine – amd64, arm64, armv7, ppc64le, s390x, riscv64 or 386; Debian, Ubuntu,
Fedora/RHEL, openSUSE, Alpine or Arch; systemd or OpenRC:

```sh
curl -fsSL https://github.com/grethel-labs/opstend/releases/latest/download/install.sh | sudo sh
```

The installer prints a setup link. Open it and choose **a new OpsTend** or **connect to my
existing OpsTend** (paste one connection code). Your cluster can also find freshly installed
machines (**Hosts → +**), install them over SSH, or set everything up from a file:

```sh
opstend apply -f cluster.yaml   # like a Compose file: shows the plan, then applies it
```

Releases are signed with Sigstore; OpsTend updates itself in the
maintenance window and rolls back if the new version is unhealthy. Details:
[docs/operations.md](operations.md).
