# OpsTend im Detail

[English](../features.md) · **Deutsch** · [Français](../fr/fonctionnalites.md) · [Italiano](../it/funzionalita.md) · [Español](../es/funciones.md)

**Arbeitet mit:** Proxmox VE · Debian · Ubuntu · Fedora · openSUSE · Alpine · Arch · Podman · libvirt · UniFi · SNMP · OPNsense · OpenWrt · MikroTik · WireGuard · Trivy · OSV · KEV · EPSS · Ollama · llama.cpp · vLLM · Claude · OpenAI · Gemini

## Was ist OpsTend?

**OpsTend ist ein sich selbst verwaltendes System für deine Rechner.** Server, Mini-PCs, VMs
und Container – zu Hause, im Büro, auf einem gemieteten Server – laufen als ein System mit
einer einfachen App. Es überwacht, was darauf läuft, repariert, aktualisiert und schützt es
und fragt dich nur, wenn ein Mensch entscheiden sollte. Jede Software kommt über einen
**Adapter**, den eine KI zwischen ihr und OpsTend baut; er bringt Überwachung, Updates,
Backups, Steuerung und Anpassung mit. Alles läuft **abgekapselt**, damit eine gekaperte
Anwendung nicht dein System übernimmt.

## Rechner hinzufügen, Dienste umziehen, Ausfälle überstehen

- **Bring dein eigenes VPN mit**, wenn du eines hast: deinen WireGuard-Server (wg-easy, OPNsense …), NetBird, Tailscale oder ein anderes.
- **Systeme → +** durchsucht dein Netz. Fingerabdruck bestätigen, einmal anmelden, fertig –
  für Linux und Proxmox VE. **Externe Rechner** bekommen einen WireGuard-Tunnel; OpsTend legt
  den VPN-Dienst auf dem passendsten Knoten an, wenn es noch keinen gibt.
- **Anwendungen umziehen**, während sie laufen. Erst werden die Daten kopiert, der Dienst hält
  nur für die letzten Änderungen an, und ein Fehler stellt ihn dorthin zurück, wo er war.
- **Proxmox HA:** einzelne Knoten in der App zu einem Cluster verbinden und für jede VM und
  jeden Container sehen, was ihm zur Ausfallübernahme noch fehlt.

<table>
  <tr>
    <td width="50%"><img src="../screenshots/add-host.png" alt="Netzsuche nach neuen Rechnern" /><br /><sub><b>Netzsuche:</b> Rechner wählen, Fingerabdruck bestätigen, einmal anmelden.</sub></td>
    <td width="50%"><img src="../screenshots/vpn.png" alt="Standort-VPN mit verbundenem externem Rechner" /><br /><sub><b>Standort-VPN:</b> externe Rechner, Handshakes und das Umziehen des VPN-Dienstes.</sub></td>
  </tr>
  <tr>
    <td><img src="../screenshots/move.png" alt="Eine Anwendung auf einen anderen Rechner umziehen" /><br /><sub><b>Umziehen</b> einer Anwendung, auf Wunsch mit fester Adresse, die mitwandert.</sub></td>
    <td><img src="../screenshots/proxmox-clusters.png" alt="Proxmox-Cluster-Übersicht" /><br /><sub><b>Proxmox-Cluster:</b> Quorum, Knoten und hochverfügbare VMs und Container.</sub></td>
  </tr>
</table>

## Anwendungen im Katalog

Jede läuft abgekapselt, mit den Geräten und dem Netzzugang, die du erlaubst – probier sie
zuerst in einer Sandbox aus.

<!-- generated:catalog (scripts/docs_reference.py) -->

| Anwendung | Was sie tut |
| --- | --- |
| [Advisories](https://github.com/grethel-labs/advisories) | Beantwortet, welche bekannten Schwachstellen eine Liste von Paketen betreffen, aus einer lokalen Kopie der Daten von OSV, CISA KEV und FIRST EPSS. |
| [AI gateway](https://github.com/grethel-labs/inference) | Eine OpenAI-kompatible API für lokale Modelle (llama.cpp auf der CPU), deine eigenen Abos (ChatGPT über Codex, Gemini, Ollama) und Cloud-APIs mit Schlüssel, mit Verwaltungsseite. |
| [AI gateway (engines elsewhere)](https://github.com/grethel-labs/inference) | Eine OpenAI-kompatible API für deine eigenen Abos (ChatGPT über Codex, Gemini, Ollama) und Cloud-APIs mit Schlüssel, mit Verwaltungsseite. |
| [AI gateway (GPU)](https://github.com/grethel-labs/inference) | Eine OpenAI-kompatible API für lokale Modelle (llama.cpp auf einer GPU über Vulkan), deine eigenen Abos (ChatGPT über Codex, Gemini, Ollama) und Cloud-APIs mit Schlüssel, mit Verwaltungsseite. |
| [Gitea](https://gitea.com) | Git-Hosting mit Issues, Pull Requests und Paketen. |
| [Home Assistant](https://www.home-assistant.io) | Hausautomation für Licht, Sensoren und Geräte. |
| [Inference](https://github.com/grethel-labs/inference) | Sprachmodelle auf eigener Hardware hinter einer OpenAI-kompatiblen API (llama.cpp). Läuft auf der CPU. |
| [Inference (GPU)](https://github.com/grethel-labs/inference) | Sprachmodelle auf eigener Hardware hinter einer OpenAI-kompatiblen API (llama.cpp). Läuft auf einer GPU über Vulkan. |
| [Inference engine (CPU)](https://github.com/grethel-labs/inference) | Ein lokales Sprachmodell als eigener Dienst (llama.cpp auf der CPU). Das KI-Gateway kann es von jedem Host der Flotte nutzen. |
| [Inference engine (GPU)](https://github.com/grethel-labs/inference) | Ein lokales Sprachmodell als eigener Dienst (llama.cpp auf einer GPU mit Vulkan). Das KI-Gateway kann es von jedem Host der Flotte nutzen. |
| [Internxt WebDAV](https://github.com/internxt/cli) | Das eigene WebDAV-Server-Programm von Internxt. Es meldet sich an deinem Internxt-Konto an und bietet den Speicher innerhalb der Flotte als WebDAV-Ort an, als Alternative zum direkten Weg unter Einstellungen, Speicher. |
| [Jellyfin](https://jellyfin.org) | Medienserver für Filme, Serien, Musik und Fotos. |
| [Mosquitto MQTT](https://mosquitto.org) | MQTT-Broker für Sensoren und Hausautomation. |
| [OpenBao](https://openbao.org) | Geheimnisspeicher (der offene Fork von Vault), der die Geheimnisse deiner Anwendungen und Dienste hält. OpsTend betreibt ihn als Systemdienst. |
| [Paperless-ngx](https://docs.paperless-ngx.com) | Scannt, erkennt und archiviert Dokumente. |
| [Public entry (Caddy)](https://caddyserver.com) | Die eine Tür von außen. Bedient deine Anwendungen unter ihren Hostnamen über HTTPS und holt ihre Zertifikate. |
| [quality-guard](https://github.com/grethel-labs/quality-guard) | Prüft jedes Repository nach einem gemeinsamen Hausstandard: Linter, Typprüfer, Tests und Strukturregeln für jede Sprache, abgeschottet nach jedem Push ausgeführt, mit den Ergebnissen als Commit-Status und Pull-Request-Prüfungen auf GitHub, GitLab oder Forgejo. |
| [repo-guard](https://github.com/grethel-labs/repo-guard) | Hält die Abhängigkeiten von Repositories auf GitHub, GitLab oder Forgejo aktuell und sicher: Pull Requests mit Updates, eigene Tests in einer Sandbox, prüfende Agenten, automatisches Mergen nach Regeln. |
| [Uptime Kuma](https://github.com/louislam/uptime-kuma) | Überwacht Websites und Dienste und meldet, wenn sie ausfallen. |
| [Vaultwarden](https://github.com/dani-garcia/vaultwarden) | Passwortmanager, kompatibel mit Bitwarden-Apps, mit Anmeldung über das Directory-Konto (OpenID Connect). |
| [Whoami test service](https://github.com/traefik/whoami) | Kleiner Webdienst, der Anfragedetails zeigt. Praktisch zum Testen von Netzen und Freigaben. |

<!-- /generated:catalog -->

Neue Dienste, die Projekte für OpsTend veröffentlichen – von Haus aus die von grethel-labs
auf GitHub –, erscheinen getrennt davon, mit geprüften Signaturen und per Digest
festgelegten Images; du nimmst einen als Entwurf auf und probierst ihn zuerst in einer
Sandbox aus. Einmal freigegeben, folgt ein Dienst seinen neuen signierten Releases von
selbst, außer ein Release darf mehr erreichen: dann entscheidet ein Administrator
([wie](../adapters.md#services-their-projects-publish), englisch).

## Warum OpsTend?

- **Erst Entscheidungen, keine Dashboards.** Die Startseite zeigt, was dich braucht: Störungen, wartende Freigaben und was OpsTend gerade repariert. Jede Änderung ist ein Auftrag mit verständlicher Vorschau, Freigabe (oder deiner Richtlinie), Ausführung, Rücklesen und Zurückrollen.
- **Proxmox und mehr.** VMs, LXC und Container starten, stoppen, sichern, mit Snapshot versehen, klonen und umziehen – mit denselben Knöpfen auf Proxmox VE, libvirt und Podman, auf jeder Linux-Distribution und Architektur.
- **Eine Netzansicht, die Zusammenhänge zeigt.** Ports, VLANs, PoE und WLAN aus deinen Netzwerkquellen (UniFi, SNMP, OPNsense, OpenWrt, MikroTik, Linux-Router; mehrere zugleich) zusammen mit Proxmox-Bridges, den Netzwerkkarten von VMs und Containern, Firewall-Regeln und WireGuard. OpsTend findet, was kein einzelnes System sieht – *eine VM mit VLAN 40 an einem Port, der es nicht führt* – und erklärt Wege: *Warum erreicht mein Handy den Medienserver nicht?*
- **Anwendungen in abgeschlossenen Kisten.** Jede App bekommt ihr eigenes Netz. Eine Host-Firewall hält sie von ihrem Rechner und deinem lokalen Netz fern, solange du es nicht erlaubst. Internet ist aus, auf genannte Adressen beschränkt oder an – du wählst; zwei Apps sprechen nur über eine Verbindung, die du anlegst. Container laufen in einem eigenen User-Namespace: root darin ist auf dem Rechner ein unprivilegierter Benutzer.
- **Anwendungen, die sich sicher selbst aktualisieren.** Neue Versionen werden zuerst an einer Kopie der Daten erprobt; scheitert eine im Ernstfall, kommen Daten und die genaue alte Version zurück ([wie](anwendungs-updates.md)).
- **Ein ausgefallener Rechner ist nicht das Ende.** Seine Anwendungen können auf einem anderen Rechner aus ihren Backups starten, nach Rückfrage oder von selbst ([wie, und wo die Grenzen sind](../resilience.md)).
- **Backups, die bewiesen sind.** Jede Nacht wird jede Anwendung auf einen anderen Rechner gesichert und hält dafür nur kurz an; OpsTend stellt das neueste Backup in einer abgeschotteten Sandbox wieder her, um zu zeigen, dass es funktioniert, und kann eine Anwendung auf jedes davon zurücksetzen ([Einzelheiten und Grenzen](backups.md)).
- **Jede Software.** Gib ein GitHub-Repository oder eine Installationsanleitung an: Dein Modell schreibt den Adapter, OpsTend probiert ihn in einer abgeschotteten Sandbox aus, und das Modell verbessert ihn anhand der Ergebnisse, bis die Prüfungen bestehen. Du gibst ihn frei, bevor er in Betrieb geht ([wie es funktioniert und seine Sicherheitsregeln](../adapters.md)). Ohne KI macht ein festes Regelwerk einen ersten Entwurf.
- **Sandboxen vor dem Betrieb.** Eine App erst in einer befristeten Kopie mit Prüfungen ausprobieren, dann mit einem Klick in Betrieb nehmen.
- **Sicherheit von selbst.** Pakete und Images mit Trivy oder OSV gescannt, gewichtet nach CISA KEV, EPSS und danach, ob ein Dienst von außen erreichbar ist; Härtungsprüfungen für jeden Rechner.
- **Selbstverwaltend und hochverfügbar.** Anwendungen werden alle 30 Sekunden geprüft und repariert, Sicherheitsupdates laufen im Wartungsfenster, OpsTend aktualisiert sich selbst in abgestimmten Wellen, ohne das Quorum zu verlieren, und Rollen ziehen von ausgefallenen Knoten weg – innerhalb von Budgets, Pausen und einem Notschalter. Mehrere Knoten teilen sich die Arbeit; ein per Raft replizierter Zustand übersteht den Verlust des Leaders. (Netzwerkquellen außer Linux-Routern und Verteilungen auf UniFi-Geräte sind nur gegen aufgezeichnete oder von Hand geschriebene Antworten getestet.)
- **Geht ohne KI.** Inventar, Scans, Updates und Selbstheilung brauchen kein Modell. KI bringt Antworten, Anleitung und Hilfe in Konsolen – mit Berechtigungen, die genau zeigen, was jede hinzufügt.

## Zorec

Zorec kennt den aktuellen Zustand deiner Systeme und arbeitet *in* der App: Er öffnet die
richtige Seite, zeigt auf das Element, über das er spricht, füllt Formulare zum Prüfen aus,
zeichnet Diagramme in einer Seitenleiste und bereitet Aufträge vor, die nach deiner Freigabe
laufen – mit ihrem Fortschritt direkt im Chat.
<p align="center">
  <img src="../zorec/mood-quiet.svg" width="72" alt="ruhig" /> <img src="../zorec/gesture-thinking.svg" width="72" alt="denkt nach" />
  <img src="../zorec/gesture-awaiting-approval.svg" width="72" alt="wartet auf dich" /> <img src="../zorec/gesture-recovered.svg" width="72" alt="erholt" />
  <img src="../zorec/mood-critical.svg" width="64" alt="kritisch" /> <img src="../zorec/mood-sleepy.svg" width="64" alt="döst" /><br />
  <sub>Zorecs Gesicht zeigt, was er gerade tut und wie es deinen Systemen geht –
  <a href="zorec.md">alle 18 Gesten und 10 Stimmungen</a>.</sub>
</p>

Tippe in einer Konsole eines Rechners oder Containers `@zorec` und eine Frage: Er liest den
Bildschirm, erklärt und schlägt Befehle vor, die erst in deiner Shell laufen, wenn du Enter
drückst.

Zorec arbeitet auch als Infrastruktur-Agent in anderen Agentensystemen wie
[Hermes Agent](https://hermes-agent.nousresearch.com/), Claude Code oder Codex: Sie stellen ihm
Fragen oder übergeben ihm Aufgaben über MCP oder A2A, und jede Änderung wartet weiter auf deine
Freigabe ([Zorec aus Hermes und anderen Agenten nutzen](../agents.md), englisch).

Bring dein eigenes Modell mit: einen Server in deinem Netz (Ollama, llama.cpp, vLLM, LM Studio),
einen API-Schlüssel für Claude, OpenAI, Gemini, Mistral oder OpenRouter oder ein Abo (ChatGPT über
Codex, Gemini) über das AI gateway aus dem Katalog. Eine automatische Modellsuche prüft
die Modelle deiner Anbieter mit festen Tests und wechselt nur zu einem besseren; das bisherige
bleibt als Rückfall.

<table>
  <tr>
    <td width="50%"><picture><source media="(prefers-color-scheme: dark)" srcset="../screenshots/zorec-dark.png" /><img src="../screenshots/zorec.png" alt="Zorec erklärt einen Netzweg und zeichnet ihn" /></picture><br /><sub><b>Zorec</b> erklärt, wie zwei Geräte einander erreichen, und zeichnet den Weg.</sub></td>
    <td width="50%"><img src="../screenshots/console.png" alt="Konsole eines Rechners" /><br /><sub><b>Konsolen</b> für Rechner und Container, mit eingebautem <code>@zorec</code>. Proxmox-VMs öffnen ihren Bildschirm über noVNC.</sub></td>
  </tr>
  <tr>
    <td><img src="../screenshots/install.png" alt="Installationsassistent mit Vorschau der Abkapselung" /><br /><sub><b>Anwendungen</b> installieren sich in drei Schritten: Einstellungen, Rechner und eine Prüfung, die die Abkapselung zeichnet; Ressourcen, Geräte (GPU, USB, HDMI) und Netzwerk stehen unter **Erweitert**.</sub></td>
    <td><img src="../screenshots/ai.png" alt="KI-Einstellungen" /><br /><sub><b>KI-Einstellungen:</b> Modelle, Berechtigungen mit dem, was sie hinzufügen, und die automatische Modellsuche.</sub></td>
  </tr>
  <tr>
    <td><picture><source media="(prefers-color-scheme: dark)" srcset="../screenshots/topology-dark.png" /><img src="../screenshots/topology.png" alt="Netztopologie" /></picture><br /><sub><b>Topologie</b>, gezeichnet mit <a href="https://github.com/grethel-labs/excaliplant">excaliplant</a>: anklickbar, festes Seitenverhältnis, Ebenen für Verkabelung, Netze und Zugriff.</sub></td>
    <td><img src="../screenshots/cluster.png" alt="Cluster und Rollen" /><br /><sub><b>Cluster:</b> Rollen nach Kapazität und Labels auf Knoten verteilt, Raft-Voter passend zu dem Ausfall gewählt, den du überstehen willst.</sub></td>
  </tr>
</table>

Die Bildschirmfotos zeigen die englische Oberfläche; die App spricht Deutsch, wenn dein
Browser auf Deutsch steht, und lässt sich unter **Einstellungen → Darstellung und Sprache**
umstellen.

## Ausprobieren

```sh
git clone https://github.com/grethel-labs/opstend && cd opstend
uv sync && (cd web && npm ci && npm run build) && uv run opstend demo
# http://127.0.0.1:8080 öffnen – ein Beispielstandort mit Proxmox, Linux, zwei Netzwerkquellen (UniFi und ein SNMP-Switch) und ein paar echt wirkenden Problemen
```

## Installieren

Auf jedem Linux-Rechner – amd64, arm64, armv7, ppc64le, s390x, riscv64 oder 386; Debian,
Ubuntu, Fedora/RHEL, openSUSE, Alpine oder Arch; systemd oder OpenRC:

```sh
curl -fsSL https://github.com/grethel-labs/opstend/releases/latest/download/install.sh | sudo sh
```

Der Installer gibt einen Link zur Einrichtung aus. Öffne ihn und wähle **Ein neues OpsTend**
oder **Mit meinem bestehenden OpsTend verbinden** (einen Verbindungscode einfügen). Dein
Cluster findet frisch installierte Rechner auch selbst (**Systeme → +**), installiert sie über
SSH oder richtet alles aus einer Datei ein:

```sh
opstend apply -f cluster.yaml   # wie eine Compose-Datei: zeigt den Plan, dann wendet es ihn an
```

Releases sind mit Sigstore signiert; OpsTend aktualisiert sich im Wartungsfenster selbst und
geht zurück, wenn die neue Version nicht gesund ist. Schritt für Schritt:
[Einrichten und verbinden](https://grethel-labs.github.io/opstend/guide/de/start.html).

## Wie es gebaut ist

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="../diagrams/architecture-dark.svg" />
  <img src="../diagrams/architecture-light.svg" alt="Aufbau von OpsTend: Web-App und Automatisierung laufen ohne Rechte; ein kleiner Root-Agent führt erlaubte Befehle aus; der Zustand wird per Raft über gegenseitiges TLS repliziert" width="760" />
</picture>

- **Unprivilegierter Dienst, winziger Root-Agent.** Web-App, API und Automatisierung laufen als `opstend`; ein Root-Agent an einem lokalen Socket führt nur Befehle aus einer Erlaubnisliste aus.
- **Ein replizierter Zustand.** Raft über gegenseitiges TLS; Geheimnisse verschlüsselt mit einem Cluster-Schlüssel, den neue Knoten versiegelt für ihren eigenen Schlüssel bekommen.
- **Jede Änderung ist ein Auftrag.** Vorschau mit Fingerabdruck, Freigabe oder Richtlinie, vom Leader abgesicherte Ausführung, Rücklesen, Zurückrollen und ein per Hash verketteter Prüfpfad.

Mehr in [docs/architecture.md](../architecture.md) (englisch) und unter
[Sicherheit](sicherheit.md). Was geprüft ist: [ROADMAP.md](https://github.com/grethel-labs/opstend/blob/main/ROADMAP.md).

## Entwickeln

```sh
uv sync && (cd web && npm ci && npm run build)
uv run pytest && (cd web && npm run test:e2e)
```

Konventionen, Sicherheitsregeln und Wartungsschritte stehen als Skills für Menschen und
Coding-Agenten in [`.claude/skills`](https://github.com/grethel-labs/opstend/blob/main/.claude/skills). Titel von Pull Requests folgen
Conventional Commits; ein Merge nach `main` veröffentlicht, signiert und verteilt automatisch.
