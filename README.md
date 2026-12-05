<h1 align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/brand/logo-dark.svg" />
    <img src="docs/brand/logo-light.svg" alt="OpsTend" width="340" />
  </picture>
</h1>

<p align="center"><b>English</b> · <a href="README.de.md">Deutsch</a> · <a href="README.fr.md">Français</a> · <a href="README.it.md">Italiano</a> · <a href="README.es.md">Español</a></p>

<p align="center">
  <b>A fleet of computers that looks after itself – across all your sites.</b>
</p>

<p align="center">
  <a href="https://grethel-labs.github.io/opstend/demo/"><b>▶ Online demo (in your browser)</b></a> ·
  <a href="#try-it">Try it locally</a> ·
  <a href="#install">Install on any Linux</a> ·
  <a href="https://grethel-labs.github.io/opstend/">📖 Documentation</a> ·
  <a href="#the-idea">The idea</a> ·
  <a href="docs/architecture.md">How it works</a>
</p>

<p align="center">
  <a href="https://github.com/grethel-labs/opstend/actions/workflows/release.yml"><img src="https://github.com/grethel-labs/opstend/actions/workflows/release.yml/badge.svg" alt="Release" /></a>
  <a href="https://github.com/grethel-labs/opstend/actions/workflows/architectures.yml"><img src="https://github.com/grethel-labs/opstend/actions/workflows/architectures.yml/badge.svg" alt="Install tests on armv7, ppc64le, s390x, riscv64 and 386" /></a>
  <a href="https://github.com/grethel-labs/opstend/releases/latest"><img src="https://img.shields.io/github/v/release/grethel-labs/opstend?color=0b7168&label=release" alt="latest release" /></a>
  <img src="https://img.shields.io/badge/architectures-amd64%20·%20arm64%20·%20armv7%20·%20ppc64le%20·%20s390x%20·%20riscv64%20·%20386-0b7168" alt="architectures" />
  <img src="https://img.shields.io/badge/app-PWA-0b7168" alt="installable web app" />
  <a href="./LICENSE"><img src="https://img.shields.io/badge/license-Apache--2.0-0b7168" alt="Apache-2.0" /></a>
</p>

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="https://grethel-labs.github.io/opstend/screenshots/operations-dark.png" />
    <img src="https://grethel-labs.github.io/opstend/screenshots/operations.png" alt="OpsTend opens with incidents and decisions" width="100%" />
  </picture>
</p>

<p align="center">
  <kbd>Proxmox VE</kbd> <kbd>Debian · Ubuntu · Fedora · openSUSE · Alpine · Arch</kbd> <kbd>Podman</kbd>
  <kbd>libvirt</kbd> <kbd>UniFi · SNMP · OPNsense · OpenWrt · MikroTik</kbd> <kbd>WireGuard</kbd> <kbd>Trivy · OSV · KEV · EPSS</kbd>
  <kbd>Ollama · llama.cpp · vLLM</kbd> <kbd>Claude · OpenAI · Gemini</kbd>
</p>

## What is OpsTend?

**OpsTend is a self-managing system for your computers.** Servers, mini PCs, VMs and
containers – at home, in the office, on a rented server – run as one system with one simple
app. It watches what runs on them, repairs, updates and secures it, and asks you only when
a person should decide. Any software arrives through an **adapter** that AI builds between
that software and OpsTend, which is meant to bring monitoring, updates, backups, control
and adaptation with it. Everything runs **sealed in**, so that a taken-over application
does not take over your system.

## The idea

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/diagrams/concept-dark.svg" />
  <img src="docs/diagrams/concept-light.svg" alt="One app; a cluster that watches, decides by your rules and acts as checked jobs; sites with sealed applications and their adapters" width="100%" />
</picture>

How far each part is today – counting only what runs on real systems. Details and what is
still missing: [What OpsTend is](docs/concept.md).

<!-- generated:pillars (scripts/docs_reference.py) -->

| The idea | Today |
| --- | --- |
| **[One fleet, across sites](docs/concept.md#fleet)**<br>Servers, mini PCs, VMs and containers at home, in the office and on a VPS are operated as one system from one simple app. | ✅ works |
| **[Servers and applications maintain themselves](docs/concept.md#self-maintenance)**<br>OpsTend notices problems and fixes them on its own, within rules, budgets and a kill switch you control. | 🟡 partly |
| **[Any software, through adapters built with AI](docs/concept.md#adapters)**<br>An adapter connects a piece of software to OpsTend, so that it can be installed, watched, updated, backed up, controlled and adapted like everything else. AI writes it. | 🟡 partly |
| **[Sealed environments – a break-in stays inside](docs/concept.md#isolation)**<br>Software runs encapsulated, so that a taken-over application cannot reach the system around it. | ✅ works |
| **[You stay in control, with or without AI](docs/concept.md#control)**<br>Every change is a job you can read before it happens. The assistant Zorec helps, but nothing depends on a language model. | ✅ works |

<!-- /generated:pillars -->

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
    <td width="50%"><img src="https://grethel-labs.github.io/opstend/screenshots/add-host.png" alt="Network search for new hosts" /><br /><sub><b>Network search:</b> pick a host, confirm its fingerprint, log in once.</sub></td>
    <td width="50%"><img src="https://grethel-labs.github.io/opstend/screenshots/vpn.png" alt="Site VPN with connected external host" /><br /><sub><b>Site VPN:</b> external hosts, handshakes, and moving the VPN service.</sub></td>
  </tr>
  <tr>
    <td><img src="https://grethel-labs.github.io/opstend/screenshots/move.png" alt="Moving an application to another host" /><br /><sub><b>Move</b> an application, optionally with a fixed address that moves along.</sub></td>
    <td><img src="https://grethel-labs.github.io/opstend/screenshots/proxmox-clusters.png" alt="Proxmox cluster overview" /><br /><sub><b>Proxmox clusters:</b> quorum, nodes and highly available VMs and containers.</sub></td>
  </tr>
</table>

## Applications in the catalog

Each runs sealed in, with the devices and network access you allow – try it in a sandbox first.

<!-- generated:catalog (scripts/docs_reference.py) -->

| Application | What it does |
| --- | --- |
| [Advisories](https://github.com/grethel-labs/advisories) | Answers which known vulnerabilities affect a list of packages, from a local mirror of OSV, CISA KEV and FIRST EPSS data. |
| [AI gateway](https://github.com/grethel-labs/inference) | One OpenAI-compatible API for local models (llama.cpp on the CPU), your own subscriptions (ChatGPT through Codex, Gemini, Ollama) and cloud APIs with a key, with a management page. |
| [AI gateway (GPU)](https://github.com/grethel-labs/inference) | One OpenAI-compatible API for local models (llama.cpp on a GPU through Vulkan), your own subscriptions (ChatGPT through Codex, Gemini, Ollama) and cloud APIs with a key, with a management page. |
| [AI gateway (no local models)](https://github.com/grethel-labs/inference) | One OpenAI-compatible API for your own subscriptions (ChatGPT through Codex, Gemini, Ollama) and cloud APIs with a key, with a management page. |
| [Gitea](https://gitea.com) | Git hosting with issues, pull requests and packages. |
| [Home Assistant](https://www.home-assistant.io) | Home automation for lights, sensors and devices. |
| [Inference](https://github.com/grethel-labs/inference) | Language models on your own hardware behind an OpenAI-compatible API (llama.cpp). Runs on the CPU. |
| [Inference (GPU)](https://github.com/grethel-labs/inference) | Language models on your own hardware behind an OpenAI-compatible API (llama.cpp). Runs on a GPU through Vulkan. |
| [Jellyfin](https://jellyfin.org) | Media server for films, series, music and photos. |
| [Mosquitto MQTT](https://mosquitto.org) | MQTT broker for sensors and home automation. |
| [OpenBao](https://openbao.org) | Secrets store (the open fork of Vault) for the secrets of your applications. |
| [Paperless-ngx](https://docs.paperless-ngx.com) | Scans, recognizes and archives documents. |
| [Public entry (Caddy)](https://caddyserver.com) | The one door from outside. Serves your applications under their host names over HTTPS and gets their certificates. |
| [Uptime Kuma](https://github.com/louislam/uptime-kuma) | Monitors websites and services and notifies you when they fail. |
| [Vaultwarden](https://github.com/dani-garcia/vaultwarden) | Password manager compatible with Bitwarden apps. |
| [Whoami test service](https://github.com/traefik/whoami) | Tiny web service that shows request details. Useful to test networks and publishing. |

<!-- /generated:catalog -->

## Why OpsTend?

- **Decisions first, not dashboards.** The start page shows what needs you: incidents, pending approvals and what OpsTend is fixing right now. Every change is a job with a plain-language preview, approval (or your policy), execution, readback and rollback.
- **Proxmox and beyond.** Start, stop, snapshot, back up, clone and migrate VMs, LXC and containers with the same buttons on Proxmox VE, libvirt and Podman – on any Linux distribution and architecture.
- **A network view that connects the dots.** Ports, VLANs, PoE and Wi-Fi from your network sources (UniFi, SNMP, OPNsense, OpenWrt, MikroTik, Linux routers; several at once) joined with Proxmox bridges, the network cards of VMs and containers, firewall rules and WireGuard. OpsTend finds what no single system sees – *a VM tagged VLAN 40 on a port that does not carry it* – and explains paths: *why can't my phone reach the media server?*
- **Applications in sealed boxes.** Each app gets its own network. A host firewall keeps it away from its host and your local network unless you allow it. Internet is off, limited to named hosts, or on – your choice; two apps talk only over a link you create. Containers run in their own user namespace: root inside is an unprivileged user on the host.
- **Applications that update themselves safely.** New versions are first tried on a copy of the data; if one fails for real, data and the exact old version come back ([how](docs/app-updates.md)).
- **A failed host is not the end.** Its applications can start on another host from their backups, after asking or by itself ([how, and its limits](docs/resilience.md)).
- **Backups that are proven.** Every night each application is backed up to another host, stopping it only briefly; OpsTend restores the newest backup in a sealed sandbox to prove it works and can put an application back to any of them ([details and limits](docs/backups.md)).
- **Any software.** Give a GitHub repository or installation instructions: your model writes the adapter, OpsTend tries it in a sealed sandbox, and the model improves it from the results until the checks pass. You approve it before it runs ([how it works and its safety rules](docs/adapters.md)). Without AI, fixed rules make a first draft.
- **Sandboxes before production.** Try an app in a time-limited copy with checks, then take it into operation with one click.
- **Security on its own.** Packages and images scanned with Trivy or OSV, ranked by CISA KEV, EPSS and whether a service is reachable from outside; hardening checks for every host.
- **Self-managing and highly available.** Applications are checked every 30 seconds and repaired, security updates run in the maintenance window, OpsTend updates itself in coordinated waves without losing quorum, and roles move off failed nodes – within budgets, cooldowns and a kill switch. Several nodes share the work; a Raft-replicated state survives the loss of the leader. (Network sources other than Linux routers, and rollouts to UniFi devices, are tested against recorded or hand-written answers only.)
- **Works without AI.** Inventory, scans, updates and self-healing need no model. AI adds answers, guidance and help in consoles – with permissions that show exactly what each one adds.

## Meet Zorec

<img src="web/public/brand/zorec.svg" alt="" width="72" align="right" />

Zorec knows the live state of your systems and works *in* the app: it opens the right page,
points at the element it talks about, fills in forms for you to check, draws diagrams in a side
panel and prepares jobs that run after your approval – with their progress right in the chat.
<p align="center">
  <img src="docs/zorec/mood-quiet.svg" width="72" alt="calm" /> <img src="docs/zorec/gesture-thinking.svg" width="72" alt="thinking" />
  <img src="docs/zorec/gesture-awaiting-approval.svg" width="72" alt="waiting for you" /> <img src="docs/zorec/gesture-recovered.svg" width="72" alt="recovered" />
  <img src="docs/zorec/mood-critical.svg" width="64" alt="critical" /> <img src="docs/zorec/mood-sleepy.svg" width="64" alt="dozing" /><br />
  <sub>Zorec's face shows what he is doing and how your systems are –
  <a href="docs/zorec.md">all 18 gestures and 10 moods</a>.</sub>
</p>

In a host or container console, type `@zorec` and a question: it reads the screen, explains,
and proposes commands that run in your shell only when you press Enter.

Zorec also works as an infrastructure agent inside other agent systems such as
[Hermes Agent](https://hermes-agent.nousresearch.com/), Claude Code or Codex: they ask it
questions or hand it tasks over MCP or A2A, and every change still waits for your approval
([Use Zorec from Hermes and other agents](docs/agents.md)).

Bring your own model: a server in your network (Ollama, llama.cpp, vLLM, LM Studio), an API key
for Claude, OpenAI, Gemini, Mistral or OpenRouter, or a subscription through the official Codex
or Gemini command line tools. An automatic model search tests the models your providers offer
with fixed checks and switches only to a better one; the previous model stays as a fallback.

<table>
  <tr>
    <td width="50%"><picture><source media="(prefers-color-scheme: dark)" srcset="https://grethel-labs.github.io/opstend/screenshots/zorec-dark.png" /><img src="https://grethel-labs.github.io/opstend/screenshots/zorec.png" alt="Zorec explains a network path and draws it" /></picture><br /><sub><b>Zorec</b> explains how two devices reach each other and draws the path.</sub></td>
    <td width="50%"><img src="https://grethel-labs.github.io/opstend/screenshots/console.png" alt="Host console" /><br /><sub><b>Consoles</b> for hosts and containers, with <code>@zorec</code> built in. Proxmox VMs open their screen through noVNC.</sub></td>
  </tr>
  <tr>
    <td><img src="https://grethel-labs.github.io/opstend/screenshots/install.png" alt="Install wizard with isolation preview" /><br /><sub><b>Applications</b> install in five steps: settings, resources and devices (GPU, USB, HDMI), network, host, and a review that draws the isolation.</sub></td>
    <td><img src="https://grethel-labs.github.io/opstend/screenshots/ai.png" alt="AI settings" /><br /><sub><b>AI settings:</b> models, permissions with what they add, and the automatic model search.</sub></td>
  </tr>
  <tr>
    <td><picture><source media="(prefers-color-scheme: dark)" srcset="https://grethel-labs.github.io/opstend/screenshots/topology-dark.png" /><img src="https://grethel-labs.github.io/opstend/screenshots/topology.png" alt="Network topology" /></picture><br /><sub><b>Topology</b> drawn with <a href="https://github.com/grethel-labs/excaliplant">excaliplant</a>: clickable, fixed aspect ratio, layers for cabling, networks and access.</sub></td>
    <td><img src="https://grethel-labs.github.io/opstend/screenshots/cluster.png" alt="Cluster and roles" /><br /><sub><b>Cluster:</b> roles spread over nodes by capacity and labels, with Raft voters chosen for the failure you want to survive.</sub></td>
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
[docs/operations.md](docs/operations.md).

## How it is built

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/diagrams/architecture-dark.svg" />
  <img src="docs/diagrams/architecture-light.svg" alt="OpsTend architecture: web app and automation run unprivileged; a small root agent runs allowlisted commands; state is replicated with Raft over mutual TLS" width="760" />
</picture>

- **Unprivileged service, tiny root agent.** The web app, API and automation run as `opstend`; a root agent on a local socket runs only allowlisted commands.
- **One replicated state.** Raft over mutual TLS; secrets encrypted with a cluster key that joining nodes receive sealed to their own key.
- **Every change is a job.** Preview with a fingerprint, approval or policy, leader-fenced execution, readback, rollback and a hash-chained audit trail.

Read [docs/architecture.md](docs/architecture.md) and [docs/security.md](docs/security.md).
What is verified and what comes next: [ROADMAP.md](ROADMAP.md).

## Develop

```sh
uv sync && (cd web && npm ci && npm run build)
uv run pytest && (cd web && npm run test:e2e)
```

Conventions, security rules and maintenance steps are written as skills for people and coding
agents: [`.claude/skills`](.claude/skills). Pull request titles follow Conventional Commits;
merging to `main` releases, signs and publishes automatically.

## License

[Apache-2.0](LICENSE).

> **AI-generated project notice:** this repository was created almost entirely with AI assistance. Review the code before relying on it; the Apache-2.0 warranty disclaimer applies.
