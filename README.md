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
  <a href="https://grethel-labs.github.io/opstend/demo/"><b>▶ Online demo</b></a> ·
  <a href="https://grethel-labs.github.io/opstend/">Documentation</a> ·
  <a href="#install">Install</a> ·
  <a href="#status">Status</a>
</p>

<p align="center">
  <a href="https://github.com/grethel-labs/opstend/actions/workflows/release.yml"><img src="https://github.com/grethel-labs/opstend/actions/workflows/release.yml/badge.svg" alt="Release" /></a>
  <a href="https://github.com/grethel-labs/opstend/actions/workflows/architectures.yml"><img src="https://github.com/grethel-labs/opstend/actions/workflows/architectures.yml/badge.svg" alt="Install tests on armv7, ppc64le, s390x, riscv64 and 386" /></a>
  <a href="https://github.com/grethel-labs/opstend/releases/latest"><img src="https://img.shields.io/github/v/release/grethel-labs/opstend?color=0b7168&label=release" alt="latest release" /></a>
  <a href="./LICENSE"><img src="https://img.shields.io/badge/license-Apache--2.0-0b7168" alt="Apache-2.0" /></a>
</p>

**OpsTend is a self-managing system for a fleet of Linux machines across sites: it operates,
maintains and secures your servers and the applications on them, and asks you only when a
person should decide.**

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="https://grethel-labs.github.io/opstend/screenshots/operations-dark.png" />
    <img src="https://grethel-labs.github.io/opstend/screenshots/operations.png" alt="OpsTend opens with incidents and decisions" width="100%" />
  </picture>
</p>

## What it does for you

- **Repairs and updates itself.** Applications are checked every 30 seconds and repaired.
  Security updates of hosts and application updates run in your maintenance window; each
  new version is first rehearsed on a copy of the application's data, and a failure brings
  back the data and the exact old version. OpsTend updates itself one controller at a time
  and goes back when the new version does not answer.
- **Runs any software through adapters.** Give a GitHub repository or installation
  instructions: your model drafts an adapter, OpsTend tries it in a sealed sandbox, the
  model improves it until its checks pass, and you approve it before it runs. Without AI,
  fixed rules make a first draft; a curated catalog is included.
- **Seals every application in.** Each application runs unprivileged in its own user
  namespace and its own network. A host firewall keeps it away from its host, your local
  network and other applications unless you allow it; internet access is off, limited to
  named hosts, or on.
- **Finds vulnerabilities.** Hosts and application images are scanned and the findings
  ranked by what is actively exploited (CISA KEV), how likely it is (EPSS) and whether the
  service is reachable from outside. The data comes from OpsTend's own
  [advisories service](https://github.com/grethel-labs/advisories), which OpsTend sets up
  by itself and which also works without internet. A scan that could not run is a finding, never "all clear".
- **Sees the whole network.** UniFi, OPNsense, OpenWrt, MikroTik, SNMP switches and Linux
  routers – several at once, joined by MAC address, LLDP and address – together with
  Proxmox bridges, the network cards of VMs and containers, firewall rules and WireGuard.
  OpsTend finds what no single system sees and explains why two devices do or do not reach
  each other.
- **Zorec, the infrastructure agent.** In the app it explains, opens the right page, draws
  diagrams and prepares jobs; in a console, `@zorec` answers about what is on the screen.
  Other agents – for example Hermes Agent – hand it questions and tasks over MCP or
  A2A ([how](docs/agents.md)). It uses a local model or a cloud provider of your choice;
  everything else works without AI.
- **You decide, and everything is on record.** Every change is a job: a preview in plain
  words, approval by you or by your rules, execution, a check of the result and rollback.
  Automation stays within budgets, maintenance windows and a kill switch. Every step goes
  into a tamper-evident audit log, and waiting decisions reach your phone.

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="https://grethel-labs.github.io/opstend/screenshots/zorec-dark.png" />
    <img src="https://grethel-labs.github.io/opstend/screenshots/zorec.png" alt="Zorec explains how two devices reach each other and draws the path" width="100%" />
  </picture>
</p>

## How it fits together

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/diagrams/concept-dark.svg" />
  <img src="docs/diagrams/concept-light.svg" alt="You and other AI agents reach one OpsTend cluster that watches, decides by your rules and acts as checked jobs with an audit log; it maintains Linux and Proxmox hosts at every site, with sealed applications and their adapters, and reads the network sources" width="100%" />
</picture>

## Install

On any Linux machine: Debian, Ubuntu, Fedora/RHEL, openSUSE, Alpine or Arch; amd64, arm64,
armv7, ppc64le, s390x, riscv64 or 386.

```sh
curl -fsSL https://github.com/grethel-labs/opstend/releases/latest/download/install.sh | sudo sh
```

Open the setup link the installer prints, then follow the guide:
[Set up and connect](https://grethel-labs.github.io/opstend/guide/en/start.html) ·
[Einrichten und verbinden](https://grethel-labs.github.io/opstend/guide/de/start.html).
To look first, open the [online demo](https://grethel-labs.github.io/opstend/demo/) or
[run the demo locally](docs/features.md#try-it).

## Status

Only what runs on real systems counts as working. OpsTend is tested on virtual machines;
network sources were not tried on hardware devices, and UniFi only against recorded
answers. What is missing for each idea: [What OpsTend is](docs/concept.md).

<!-- generated:pillars (scripts/docs_reference.py) -->

| The idea | Today |
| --- | --- |
| **[One fleet, across sites](docs/concept.md#fleet)**<br>Servers, mini PCs, VMs and containers at home, in the office and on a VPS are operated as one system from one simple app. | ✅ works |
| **[Servers and applications maintain themselves](docs/concept.md#self-maintenance)**<br>OpsTend notices problems and fixes them on its own, within rules, budgets and a kill switch you control. | 🟡 partly |
| **[Any software, through adapters built with AI](docs/concept.md#adapters)**<br>An adapter connects a piece of software to OpsTend, so that it can be installed, watched, updated, backed up, controlled and adapted like everything else. AI writes it. | 🟡 partly |
| **[Sealed environments – a break-in stays inside](docs/concept.md#isolation)**<br>Software runs encapsulated, so that a taken-over application cannot reach the system around it. | ✅ works |
| **[You stay in control, with or without AI](docs/concept.md#control)**<br>Every change is a job you can read before it happens. The assistant Zorec helps, but nothing depends on a language model. | ✅ works |

<!-- /generated:pillars -->

## Learn more

- [Everything OpsTend does](docs/features.md) – adding hosts, moving applications, the
  catalog, Zorec in detail, and more screenshots
- [Architecture](docs/architecture.md) · [Security](docs/security.md) ·
  [Roadmap and verification](ROADMAP.md)
- [Contributing](CONTRIBUTING.md)

## License

[Apache-2.0](LICENSE).

> **AI-generated project notice:** this repository was created almost entirely with AI assistance. Review the code before relying on it; the Apache-2.0 warranty disclaimer applies.
