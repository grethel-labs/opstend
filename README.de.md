<h1 align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/brand/logo-dark.svg" />
    <img src="docs/brand/logo-light.svg" alt="OpsTend" width="340" />
  </picture>
</h1>

<p align="center"><a href="README.md">English</a> · <b>Deutsch</b> · <a href="README.fr.md">Français</a> · <a href="README.it.md">Italiano</a> · <a href="README.es.md">Español</a></p>

<p align="center">
  <b>Eine Rechnerflotte, die sich selbst pflegt – über alle deine Standorte.</b>
</p>

<p align="center">
  <a href="https://grethel-labs.github.io/opstend/demo/"><b>▶ Online-Demo</b></a> ·
  <a href="https://grethel-labs.github.io/opstend/de/index.html">Dokumentation</a> ·
  <a href="#installieren">Installieren</a> ·
  <a href="#stand">Stand</a>
</p>

<p align="center">
  <a href="https://github.com/grethel-labs/opstend/actions/workflows/release.yml"><img src="https://github.com/grethel-labs/opstend/actions/workflows/release.yml/badge.svg" alt="Release" /></a>
  <a href="https://github.com/grethel-labs/opstend/actions/workflows/architectures.yml"><img src="https://github.com/grethel-labs/opstend/actions/workflows/architectures.yml/badge.svg" alt="Install tests on armv7, ppc64le, s390x, riscv64 and 386" /></a>
  <a href="https://github.com/grethel-labs/opstend/releases/latest"><img src="https://img.shields.io/github/v/release/grethel-labs/opstend?color=0b7168&label=release" alt="latest release" /></a>
  <a href="./LICENSE"><img src="https://img.shields.io/badge/license-Apache--2.0-0b7168" alt="Apache-2.0" /></a>
</p>

**OpsTend ist ein selbstverwaltendes System für eine Flotte von Linux-Rechnern über mehrere
Standorte: Es betreibt, wartet und sichert deine Server und die Anwendungen darauf und fragt
dich nur, wenn ein Mensch entscheiden soll.**

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="https://grethel-labs.github.io/opstend/screenshots/operations-dark.png" />
    <img src="https://grethel-labs.github.io/opstend/screenshots/operations.png" alt="OpsTend beginnt mit Störungen und Entscheidungen" width="100%" />
  </picture>
</p>

## Was es für dich tut

- **Repariert und aktualisiert sich selbst.** Anwendungen werden alle 30 Sekunden geprüft
  und repariert. Sicherheitsupdates der Rechner und Updates der Anwendungen laufen in deinem
  Wartungsfenster; jede neue Version wird zuerst an einer Kopie der Daten der Anwendung
  geprobt, und ein Fehlschlag bringt die Daten und die genaue alte Version zurück. OpsTend
  aktualisiert sich selbst einen Controller nach dem anderen und geht zurück, wenn die neue
  Version nicht antwortet.
- **Bringt jede Software über Adapter.** Gib ein GitHub-Repository oder eine
  Installationsanleitung an: Dein Modell entwirft einen Adapter, OpsTend probiert ihn in einer
  abgeschotteten Sandbox aus, das Modell verbessert ihn, bis seine Prüfungen bestehen, und du
  gibst ihn frei, bevor er läuft. Ohne KI macht ein festes Regelwerk einen ersten Entwurf; ein
  geprüfter Katalog ist dabei.
- **Kapselt jede Anwendung ab.** Jede Anwendung läuft ohne Rechte in ihrem eigenen
  User-Namespace und ihrem eigenen Netz. Eine Host-Firewall hält sie von ihrem Rechner, deinem
  lokalen Netz und anderen Anwendungen fern, außer du erlaubst es; Internet ist aus, auf
  benannte Hosts beschränkt oder an.
- **Findet Schwachstellen.** Rechner und Images der Anwendungen werden gescannt und die Befunde
  danach geordnet, was aktiv ausgenutzt wird (CISA KEV), wie wahrscheinlich es ist (EPSS) und ob
  der Dienst von außen erreichbar ist. Die Daten kommen von OpsTends
  eigenem [Advisories-Dienst](https://github.com/grethel-labs/advisories), den OpsTend selbst einrichtet und der auch ohne
  Internet arbeitet. Ein Scan, der nicht laufen konnte, ist ein Befund, nie „alles in Ordnung“.
- **Sieht das ganze Netz.** UniFi, OPNsense, OpenWrt, MikroTik, SNMP-Switches und Linux-Router –
  mehrere zugleich, verbunden über MAC-Adresse, LLDP und Adresse – zusammen mit Proxmox-Bridges,
  den Netzwerkkarten von VMs und Containern, Firewall-Regeln und WireGuard. OpsTend findet, was
  kein einzelnes System sieht, und erklärt, warum zwei Geräte einander erreichen oder nicht.
- **Zorec, der Infrastruktur-Agent.** In der App erklärt er, öffnet die richtige Seite,
  zeichnet Diagramme und bereitet Aufträge vor; in einer Konsole antwortet `@zorec` auf das,
  was auf dem Bildschirm steht. Andere Agenten – etwa Hermes Agent – geben
  ihm Fragen und Aufgaben über MCP oder A2A ([wie](docs/agents.md), englisch). Er nutzt ein
  lokales Modell oder einen Cloud-Anbieter deiner Wahl; alles andere funktioniert ohne KI.
- **Du entscheidest, und alles ist festgehalten.** Jede Änderung ist ein Auftrag: eine Vorschau
  in einfachen Worten, Freigabe durch dich oder deine Regeln, Ausführung, Prüfung des
  Ergebnisses und Zurückrollen. Die Automatik bleibt innerhalb von Budgets, Wartungsfenstern und
  einem Notaus. Jeder Schritt landet in einem fälschungssicher verketteten Protokoll, und
  wartende Entscheidungen erreichen dein Telefon.

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="https://grethel-labs.github.io/opstend/screenshots/zorec-dark.png" />
    <img src="https://grethel-labs.github.io/opstend/screenshots/zorec.png" alt="Zorec erklärt, wie zwei Geräte einander erreichen, und zeichnet den Weg" width="100%" />
  </picture>
</p>

## Wie alles zusammenhängt

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/diagrams/concept-de-dark.svg" />
  <img src="docs/diagrams/concept-de-light.svg" alt="Du und andere KI-Agenten erreichen einen OpsTend-Cluster, der beobachtet, nach deinen Regeln entscheidet und als geprüfte Aufträge mit Protokoll handelt; er pflegt Linux- und Proxmox-Hosts an jedem Standort, mit abgekapselten Anwendungen und ihren Adaptern, und liest die Netzwerkquellen" width="100%" />
</picture>

## Installieren

Auf jedem Linux-Rechner: Debian, Ubuntu, Fedora/RHEL, openSUSE, Alpine oder Arch; amd64, arm64,
armv7, ppc64le, s390x, riscv64 oder 386.

```sh
curl -fsSL https://github.com/grethel-labs/opstend/releases/latest/download/install.sh | sudo sh
```

Öffne den Einrichtungslink, den der Installer ausgibt, und folge der Anleitung:
[Einrichten und verbinden](https://grethel-labs.github.io/opstend/guide/de/start.html) ·
[Set up and connect](https://grethel-labs.github.io/opstend/guide/en/start.html).
Zum Anschauen vorab: die [Online-Demo](https://grethel-labs.github.io/opstend/demo/) oder
[die Demo lokal starten](docs/de/funktionen.md#ausprobieren).

## Stand

Als funktionierend zählt nur, was auf echten Systemen läuft. OpsTend wird auf virtuellen
Maschinen getestet; Netzwerkquellen wurden nicht an Hardware-Geräten ausprobiert, UniFi nur
gegen aufgezeichnete Antworten. Was je Idee noch fehlt: [Was OpsTend ist](docs/de/konzept.md).

<!-- generated:pillars (scripts/docs_reference.py) -->

| Die Idee | Heute |
| --- | --- |
| **[Eine Flotte über alle Standorte](docs/de/konzept.md#fleet)**<br>Server, Mini-PCs, VMs und Container zu Hause, im Büro und auf einem VPS laufen als ein System, bedient in einer einfachen App. | ✅ funktioniert |
| **[Server und Anwendungen warten sich selbst](docs/de/konzept.md#self-maintenance)**<br>OpsTend bemerkt Probleme und behebt sie selbst, innerhalb von Regeln, Budgets und einem Notaus, die du festlegst. | 🟡 teilweise |
| **[Jede Software über Adapter, mit KI gebaut](docs/de/konzept.md#adapters)**<br>Ein Adapter verbindet eine Software mit OpsTend, sodass sie sich wie alles andere installieren, überwachen, aktualisieren, sichern, steuern und anpassen lässt. Die KI schreibt ihn. | 🟡 teilweise |
| **[Abgekapselte Umgebungen – ein Einbruch bleibt drinnen](docs/de/konzept.md#isolation)**<br>Software läuft gekapselt, sodass eine gekaperte Anwendung das System um sie herum nicht erreicht. | ✅ funktioniert |
| **[Du behältst die Kontrolle, mit oder ohne KI](docs/de/konzept.md#control)**<br>Jede Änderung ist ein Auftrag, den du vorher lesen kannst. Der Assistent Zorec hilft, aber nichts hängt an einem Sprachmodell. | ✅ funktioniert |

<!-- /generated:pillars -->

## Mehr erfahren

- [OpsTend im Detail](docs/de/funktionen.md) – Rechner hinzufügen, Anwendungen umziehen, der
  Katalog, Zorec im Einzelnen und weitere Bilder
- [Betrieb](docs/de/betrieb.md) · [Sicherheit](docs/de/sicherheit.md) ·
  [Backups](docs/de/backups.md)
- [Architektur](docs/architecture.md) · [Roadmap und Prüfungen](ROADMAP.md) (englisch)
- [Mitwirken](CONTRIBUTING.md)

## Lizenz

[Apache-2.0](LICENSE).

> **Hinweis zu KI-generiertem Projekt:** Dieses Repository ist fast vollständig mit KI-Unterstützung entstanden. Prüfe den Code, bevor du dich darauf verlässt; der Gewährleistungsausschluss der Apache-2.0 gilt.
