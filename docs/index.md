# OpsTend

**A fleet of computers that looks after itself – across all your sites.** Servers, mini PCs,
VMs and containers run as one system with one simple app that watches, repairs, updates and
secures what runs on them, and asks you only when a person should decide. Software arrives
through adapters, and runs sealed in.

**[▶ Online-Demo / online demo](https://grethel-labs.github.io/opstend/demo/)** – die ganze
App mit Beispieldaten zum Durchklicken; nichts zu installieren, keine KI, nichts ändert sich
wirklich. *The whole app with example data; nothing to install, no AI, nothing really changes.*

![Operations page](screenshots/operations.png)

## Ich möchte … (Deutsch)

| … | Hier entlang |
| --- | --- |
| verstehen, was OpsTend ist und wie weit es ist | [Was OpsTend ist](de/konzept.md) · [Zielbild](de/zielbild.md) |
| wissen, was in **meinem Aufbau** geht (Heimserver, vServer, Cluster, Standorte) | [Aufbau-Szenarien](reference/scenarios.md) |
| OpsTend installieren und Rechner verbinden | [Einrichten und verbinden](guide/de/start.md) |
| **eine eigene Software als Dienst betreiben** – mit KI oder selbst geschrieben, Schritt für Schritt bebildert | [**Eigenen Dienst erstellen**](guide/de/services.md) |
| die App im Alltag bedienen | [Täglicher Betrieb](guide/de/daily.md) · [Netzwerk und Cluster](guide/de/network.md) |
| KI, Konten, Benachrichtigungen, API einstellen | [Zorec, Einstellungen, API](guide/de/settings.md) |
| einen Begriff nachschlagen | [Begriffe](de/begriffe.md) |

## I want to … (English)

| … | Go to |
| --- | --- |
| understand what OpsTend is and how far it is | [What OpsTend is](concept.md) · [Target architecture](target-architecture.md) |
| know what works in **my setup** (home server, rented servers, clusters, sites) | [Setups](reference/scenarios.md) |
| install OpsTend and connect machines | [Set up and connect](guide/en/start.md) |
| **run my own software as a service** – built with AI or written by me, illustrated step by step | [**Add your own service**](guide/en/services.md) |
| use the app day to day | [Daily operation](guide/en/daily.md) · [Network and clusters](guide/en/network.md) |
| set up AI, accounts, notifications and the API | [Zorec, settings, API](guide/en/settings.md) |
| know what keeps it safe | [Security](security.md) |
| run it: backups, updates, host failures | [Backups](backups.md) · [Updates](app-updates.md) · [When a host fails](resilience.md) |
| script it or describe it in a file | [HTTP API](reference/api.md) · [`opstend apply`](reference/apply.md) · [Adapter format](reference/adapter.md) |
| look up a word | [Glossary](glossary.md) |

!!! info "Noch auf Englisch / still English only"
    Die Seiten unter *Betrieb* und *Sicherheit* gibt es bisher nur auf Englisch.

## Install

Any Linux server; the full list is in [operations](operations.md).

```sh
curl -fsSL https://github.com/grethel-labs/opstend/releases/latest/download/install.sh | sudo sh
```

Open the setup link the installer prints, then follow
[Set up and connect](guide/en/start.md) ([deutsch](guide/de/start.md)).
