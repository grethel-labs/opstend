# OpsTend

**English** · [Deutsch](de/index.md){ hreflang=de } · [Français](fr/index.md){ hreflang=fr } · [Italiano](it/index.md){ hreflang=it } · [Español](es/index.md){ hreflang=es }

**A fleet of computers that looks after itself – across all your sites.** Servers, mini PCs,
VMs and containers run as one system with one simple app that watches, repairs, updates and
secures what runs on them, and asks you only when a person should decide. Software arrives
through adapters, and runs sealed in.

**[▶ Online demo](https://grethel-labs.github.io/opstend/demo/)** – the whole app with
example data; nothing to install, nothing really changes. Zorec can answer with a small
language model in your browser if you want ([what it downloads](online-demo.md)).

![Operations page](screenshots/operations.png)

## I want to …

| … | Go to |
| --- | --- |
| understand what OpsTend is and how far it is | [What OpsTend is](concept.md) · [Target architecture](target-architecture.md) |
| see everything it does, with screenshots and the application catalog | [OpsTend in detail](features.md) |
| know what works in **my setup** (home server, rented servers, clusters, sites) | [Setups](reference/scenarios.md) |
| install OpsTend and connect machines | [Set up and connect](guide/en/start.md) |
| **run my own software as a service** – built with AI or written by me, illustrated step by step | [**Add your own service**](guide/en/services.md) |
| use the app day to day | [Daily operation](guide/en/daily.md) · [Network and clusters](guide/en/network.md) |
| set up AI, accounts, notifications and the API | [Zorec, settings, API](guide/en/settings.md) |
| know what keeps it safe | [Security](security.md) |
| run it: backups, updates, host failures | [Backups](backups.md) · [Updates](app-updates.md) · [When a host fails](resilience.md) |
| script it or describe it in a file | [HTTP API](reference/api.md) · [`opstend apply`](reference/apply.md) · [Adapter format](reference/adapter.md) |
| look up a word | [Glossary](glossary.md) |

## Install

Any Linux server; the full list is in [operations](operations.md).

```sh
curl -fsSL https://github.com/grethel-labs/opstend/releases/latest/download/install.sh | sudo sh
```

Open the setup link the installer prints, then follow
[Set up and connect](guide/en/start.md).
