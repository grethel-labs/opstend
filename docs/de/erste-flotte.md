# Von der Installation zur laufenden Flotte

[English](../first-fleet.md) · **Deutsch** · [Français](../fr/premiere-flotte.md) · [Italiano](../it/prima-flotta.md) · [Español](../es/primera-flota.md)

Diese Anleitung führt von einer leeren Maschine zu einer Flotte, die sich selbst
versorgt: ein Controller, ein zweiter Host, die Systemdienste, Zorec und die Prüfungen
des ersten Tages. Sie folgt einer echten Installation der aktuellen Version auf einer
frischen Debian-13-Maschine mit einer zweiten Ubuntu-24.04-Maschine; die Zeiten unten
wurden dort gemessen. Dieselben Schritte zeigt die App unter **Erste Schritte** auf dem Blatt **Deine Flotte auf einem
Blatt**; die Seite **Betrieb** verweist darauf, bis sie erledigt sind.

## Was du brauchst

| Rolle | Arbeitsspeicher | Platte | Hinweise |
| --- | --- | --- | --- |
| Controller | 2 GB, mit dem Dienst für Schwachstellendaten (er reserviert 1 GB und 2 Prozessoren) | 8 GB frei unter `/var/lib` für den Dienst für Schwachstellendaten, dazu deine Anwendungen | jede Distribution unten; er betreibt die Web-App, die Automatik, OpenBao und meist den Dienst für Schwachstellendaten |
| Verwalteter Host | etwa 250 MB für OpsTend, dazu seine Anwendungen | einige hundert MB | Debian, Ubuntu, AlmaLinux, Rocky und andere RHEL-Verwandte, Fedora, openSUSE, Alpine, Arch oder Proxmox VE |
| KI auf der CPU | 1,5 GB für das Testmodell, 6,5 GB für Qwen3.5 4B | 0,4 GB oder 2,7 GB für das Modell | antwortet langsam; reicht, um Zorec auszuprobieren |
| KI auf einer GPU | 29 GB für Qwen3.6 35B-A3B, 45 GB für Qwen4 35B-A3B | 23 GB oder 36 GB für das Modell | eine GPU mit Vulkan-Treiber (AMD oder Intel werden von selbst gewählt) |

Debian 12 hat heute zwei Grenzen: [Anwendungen mit Erlaubnisliste](kompatibilitaet.md#was-nicht-getestet-wurde) lassen sich noch nicht installieren, und es lässt sich kein Speicherort anlegen, es gibt also keine Sicherung außerhalb der Flotte.

Ports zwischen deinen Maschinen:

| Port | Wofür | Wer ihn erreicht |
| --- | --- | --- |
| 8443/tcp | Web-App und API, auch zum Verbinden | dein Browser, jeder Knoten |
| 47471/tcp | Cluster-Verkehr (gegenseitiges TLS) | jeder Knoten |
| 22/tcp | SSH, nur während ein Host hinzugefügt wird | der Controller |
| 51820/udp | WireGuard-VPN von OpsTend, nur mit externen Hosts | die externen Hosts |

Auf Proxmox VE ohne Subskription schalte zuerst die Enterprise-Paketquellen ab und die
Paketquelle `pve-no-subscription` ein (in der Proxmox-Weboberfläche: Knoten → Updates →
Repositories). Sonst scheitert `apt-get update` mit `401 Unauthorized`, und OpsTend kann
den Host nicht für seine Container vorbereiten.

## 1. Installieren

Auf der Maschine, die Controller wird:

```sh
curl -fsSL https://github.com/grethel-labs/opstend/releases/latest/download/install.sh | sudo sh
```

Das dauerte 16 Sekunden. Der Installer prüft die Version, installiert sie nach
`/opt/opstend`, startet die Dienste `opstend` und `opstend-agent` und zeigt den
Einrichtungslink, den Einrichtungscode und den Fingerabdruck des Zertifikats.
`sudo opstend setup-code` zeigt den Code erneut. Weitere Optionen stehen unter
[Betrieb](betrieb.md).

## 2. Der Einrichtungsassistent

Öffne den Einrichtungslink. Der Browser warnt einmal, weil OpsTend sein Zertifikat selbst
ausgestellt hat: Vergleiche den SHA-256-Fingerabdruck mit dem, den der Installer gezeigt
hat, und mach dann weiter.

![Die erste Seite des Einrichtungsassistenten: ein neues OpsTend, mit einem vorhandenen verbinden oder wiederherstellen](../first-fleet/setup-choice.png)

Wähle **Ein neues OpsTend** und lege das erste Administratorkonto an. Dieselbe Seite
entscheidet über zwei Systemdienste:

- **Geheimnisse**: Standardmäßig betreibt OpsTend OpenBao für die Passwörter und
  Schlüssel der Anwendungen. Kreuze **Stattdessen mein eigenes OpenBao oder Vault nutzen**
  nur an, wenn du schon eines betreibst ([Geheimnisse](geheimnisse.md)).
- **Linux-Verzeichnis, DNS und Zertifikate**: **Grethel Labs Directory (FreeIPA)** ist
  vorausgewählt. Heute startet es erst, wenn eine Installation dafür vorbereitet wurde
  ([verwaltetes Directory](../managed-directory.md)); bis dahin wartet der Systemdienst.
  Wähle **Ohne FreeIPA fortfahren**, wenn du es jetzt nicht brauchst.

![Das erste Administratorkonto anlegen, mit der Wahl für Geheimnisse und Verzeichnis](../first-fleet/setup-account.png)

Nach **Konto anlegen** öffnet sich die Seite **Betrieb**, und OpsTend richtet die
Systemdienste selbst ein. Auf der Testmaschine:

| Nach | Was geschah |
| --- | --- |
| 1 Minute | OpenBao installiert und initialisiert; OpsTend bewahrt den Schlüssel zum Entsiegeln in seinem eigenen Speicher auf |
| 2 Minuten | der Dienst für Schwachstellendaten (Advisories) installiert und sein erstes Laden für Debian fertig; er spiegelt, was die Flotte betreibt |
| sofort | ein Neustart der neuen Maschine wartet unter **Anstehende Entscheidungen**, weil die Distribution ein Update installiert hatte; gib ihn frei, wenn es dir passt |

![Die Seite Betrieb wenige Minuten nach der Einrichtung, während die Systemdienste eingerichtet werden](../first-fleet/operations-setup.png)

Die Automatik-Einstellung **Systemdienste einrichten und reparieren** entscheidet, ob
OpsTend das selbst tut (Standard) oder auf deine Freigabe wartet. **Anwendungen →
Systemdienste** zeigt, was jeden Platz ausfüllt.

![Systemdienste nach der Einrichtung: Geheimnisse und Schwachstellendaten laufen, das Verzeichnis wartet](../first-fleet/system-services.png)

## 3. Hosts hinzufügen

**Systeme → Host hinzufügen**. Drei Wege:

- **In meinem Netz**: OpsTend durchsucht die privaten Netze, die es kennt, oder das,
  das du angibst. Wird der Host nicht gefunden, öffne **Der Host steht nicht in der
  Liste** und gib seine Adresse ein.
- **Externer Host**: ein Server anderswo, etwa ein gemieteter VPS. Er bekommt zuerst eine
  WireGuard-Verbindung in dein Netz; danach erreicht er standardmäßig nur OpsTend, sonst
  nichts in deinem Netz.
- **Selbst einen Befehl ausführen**: eine Zeile zum Einfügen auf dem Host, kein Passwort
  im Browser.

Bestätige den Fingerabdruck (vergleiche ihn auf dem Host mit `ssh-keygen -lf
/etc/ssh/ssh_host_ed25519_key.pub`) und melde dich einmal als `root` oder als Benutzer
mit `sudo` an, mit **Passwort** oder **Privater Schlüssel**. Beides wird nicht
gespeichert.

![Die Identität des neuen Hosts bestätigen](../first-fleet/add-host-identity.png)

Den Ubuntu-24.04-Host hinzuzufügen dauerte 31 Sekunden: über SSH verbinden, das System
prüfen, OpsTend kopieren, installieren und dem Cluster beitreten, warten, bis der Host
sich meldet.

![Der Host wurde hinzugefügt](../first-fleet/add-host-done.png)

Was OpsTend danach selbst tut: Weil die Flotte jetzt Ubuntu betreibt, nimmt es Ubuntu in
den Dienst für Schwachstellendaten auf (einige Minuten; bis zu 1,5 GB Download), danach
folgt die erste Sicherheitsprüfung des Hosts.

| Art des Hosts | Wie er hinzukommt |
| --- | --- |
| Debian, Ubuntu | über SSH; OpsTend installiert sich und der Host wird ein Knoten |
| AlmaLinux, Rocky, RHEL, Fedora | ebenso; firewalld bekommt die Ports 8443 und 47471 |
| openSUSE, Alpine, Arch | ebenso; Arch nimmt nur vollständige Upgrades |
| Proxmox VE | einmal das root-Passwort; OpsTend behält nur ein API-Token für `opstend@pve` |
| Ein externer Server | **Externer Host**: das VPN von OpsTend, dein eigener WireGuard-Server oder ein VPN, das schon da ist |

Einzelheiten: [Betrieb](betrieb.md).

## 4. Zorec einschalten

Zorec antwortet mit Regeln, bis es ein Modell hat. **Einstellungen → Inference** gibt ihm
eines in einem Schritt:

1. Wähle den **Host**. OpsTend zeigt die Modelle, die darauf passen, jeweils
   **auf der GPU** oder **auf der CPU**, mit ungefähr der Schreibgeschwindigkeit, dem
   Kontext, den es bekommt, dem Download und dem Speicher, den es reserviert. Die Modelle,
   die nicht passen, stehen darunter, jeweils mit dem Grund.
2. Wähle das Modell und drücke **Vorbereiten**. Die Vorschau zeigt einen Auftrag: die
   Engine für das Modell installieren, auf ihren Download warten, das KI-Gateway daneben
   installieren und Zorec das Modell nach einer echten Antwort nutzen lassen.
   **Freigeben und ausführen** startet ihn.

![Ein Modell unter Einstellungen, Inference wählen](../first-fleet/inference.png)

Auf der Testmaschine, ohne GPU und mit etwa 4 GB freiem Speicher, passte nur das kleine
Testmodell: Qwen3 0.6B auf der CPU, mit 16.384 Tokens Kontext und 2387 MB reserviert. Das
reicht, um Zorec auszuprobieren, nicht zum Arbeiten. Einzelheiten und Modellgrößen:
[Zorecs Modell](../model-service.md).

Danach unter **Einstellungen → Zorec & KI**:

- **KI verwenden** schaltet das Modell ein.
- **Berechtigungen** sagen, was Zorec darf. **Änderungen vorbereiten** macht aus seinen
  Antworten Aufträge, die du freigibst; **Selbst handeln** lässt es Aufträge starten, wo
  die Automatik es erlaubt.
- **Befehle** sagen, was Zorec ohne Rückfrage auf Hosts ausführt: **Jedes Mal fragen**,
  **Nur Lesen selbstständig** oder **Alles selbstständig**, getrennt für Konsolen und für
  den Chat.
- Der **Not-Aus für Automatik** unter **Einstellungen → Automatisierung** stoppt sofort
  jede automatische Änderung, auch die von Zorec.

## 5. Der erste Tag

Das Blatt **Deine Flotte auf einem Blatt** zeigt diese Schritte, bis jeder erledigt ist; nach
dem Anmelden landest du dort, und die Seite **Betrieb** verweist darauf. **Beim Start nicht
mehr anbieten** macht **Betrieb** zur Startseite; das Blatt bleibt in der Navigation unter
Hilfe. Ein Schritt mit Störung sagt, warum.

![Die ersten Schritte auf dem Blatt](../first-fleet/first-steps.png)

| Schritt | Wo | Erledigt, wenn |
| --- | --- | --- |
| Weitere Hosts hinzufügen | **Systeme → Host hinzufügen** | die Flotte mehr als einen Host hat |
| Backup von OpsTend selbst sichern | **Einstellungen → OpsTend-Backup** | ein Wiederherstellungs-Kit existiert und eine aktuelle Kopie auf einem Knoten liegt |
| Backups außerhalb der Flotte kopieren | **Einstellungen → Speicher** | eine Kopie wirklich im Speicher außerhalb angekommen ist |
| Benachrichtigt werden, wenn OpsTend dich braucht | **Einstellungen → Benachrichtigungen** | ein Kanal funktioniert oder ein Browser Benachrichtigungen empfängt |
| Wartungsfenster prüfen | **Einstellungen → Automatisierung** | du die Automatik-Einstellungen einmal gespeichert hast |
| Wählen, wie viel OpsTend selbst erledigt | **Einstellungen → Automatisierung** | du **Vorsichtig**, **Ausgewogen** oder **Volle Automatisierung** gewählt oder die Einstellungen gespeichert hast |
| Eine Wiederherstellung testen | die Backups einer Anwendung | ein Wiederherstellungstest bestanden ist |
| Zorec ein Modell geben | **Einstellungen → Inference** | Zorec mit einem Modell antwortet |

Im Wartungsfenster starten Neustarts und Updates, außer bei bekannt ausgenutzten
Schwachstellen. Standard ist Sonntag ab 02:00 für drei Stunden, in der Zeitzone
`Europe/Berlin`: Stell deine eigene ein. Siehe [Backups](backups.md) und
[Wiederherstellung nach Ausfall](wiederherstellung.md).

## 6. Wenn etwas scheitert

Die fünf Fehler, die bei einer ersten Installation am häufigsten auftraten, und was zu
tun ist:

| Du siehst | Ursache | Was tun |
| --- | --- | --- |
| `401 Unauthorized` von `enterprise.proxmox.com` | Proxmox VE ohne Subskription nutzt die Enterprise-Paketquellen | `pve-no-subscription` einschalten (siehe [Was du brauchst](#was-du-brauchst)), dann den Auftrag wiederholen |
| „braucht dort in der Spitze, beim ersten Laden, 8 GB“ beim Dienst für Schwachstellendaten | weniger als 8 GB frei unter `/var/lib` | Platz freimachen, die Platte vergrößern oder OpsTend einen anderen Host wählen lassen; ohne Ubuntu braucht er viel weniger |
| „OpenBao ist nicht erreichbar“ oder „OpenBao ist versiegelt“ | OpenBao läuft noch nicht oder kam versiegelt wieder hoch | **Anwendungen → Systemdienste** zeigt seinen Zustand; OpsTend repariert es als Systemdienst. `sudo journalctl -u opstend` auf dem Controller sagt, warum |
| „no model yet“, wenn Zorec sich verbindet | nur ein Gateway wurde installiert (unter Andere Wege), ohne Engine oder Anbieter | unter **Einstellungen → Inference** ein Modell wählen, das installiert Engine und Gateway zusammen, oder dem Gateway einen Anbieter hinzufügen |
| Ubuntu zu spiegeln scheitert mit „Nicht stabil“ | dem Dienst für Schwachstellendaten gingen beim größeren Laden Platz oder Speicher aus | seinem Host mehr Platte unter `/var/lib` und Speicher (2 GB) geben, dann wiederholen |

Frag Zorec nach jedem gescheiterten Auftrag: Es liest den Auftrag und seine Schritte. Mit
**Befehle aus dem Chat ausführen** kann es nach deiner Bestätigung auch Protokolle ansehen.
