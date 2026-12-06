# Betrieb

[English](../operations.md) · **Deutsch** · [Français](../fr/exploitation.md) · [Italiano](../it/gestione.md) · [Español](../es/operacion.md)

## Einen Cluster aktualisieren

Aktualisiere alle Knoten innerhalb kurzer Zeit. Versionen vor 0.13 können Felder nicht
lesen, die ein neuerer Knoten speichert. Ein Knoten, der zurückbleibt, prüft seine
Anwendungen dann womöglich nicht mehr, bis er aktualisiert ist. Ab 0.13 übergehen Knoten
gespeicherte Felder, die sie nicht kennen. OpsTend startet Anwendungen nur dann von selbst
anderswo, wenn ihr Host eine Version hat, die ihre alte Kopie stoppen kann.

## Zertifikate

Knoten erneuern ihre Zertifikate selbst (siehe [Sicherheit](sicherheit.md#zertifikate-im-cluster-und-rechner-entfernen)).
**Versionen bis 0.11 taten das nie:** Ein damit eingerichteter Cluster hört 90 Tage später
auf zu arbeiten. Aktualisiere vorher jeden Knoten. `sudo openssl x509 -enddate -noout -in
/var/lib/opstend/cluster/node.crt` zeigt das Datum. Um früher zu erneuern, setze auf einem
Knoten `cluster.renew_within_days: 90`, warte zwei Minuten, entferne die Zeile wieder und
starte neu.

## OpsTends eigenes Backup

Richte es gleich nach der Installation ein: **Einstellungen → OpsTend-Backup**. Ohne es
heißt der Verlust der meisten Controller, alles neu einzurichten. Stehen alle deine
Rechner an einem Ort, richte auch [Speicher außerhalb der Flotte](backups.md#auerhalb-der-flotte)
ein: OpsTends neueste Kopie geht dann mit den Backups deiner Anwendungen dorthin. Siehe
[Wiederherstellung nach einem Ausfall](wiederherstellung.md).

## Voraussetzungen

Gemessen auf einer Installation mit einem Rechner und 1 GB Arbeitsspeicher:

- **OpsTend** selbst (Web-App, Automatik und der Root-Agent) brauchte etwa 250 MB: der
  Dienst etwa 180 MB, der Agent etwa 75 MB. Ein Controller einer größeren Flotte braucht
  mehr (gemessen wurden etwa 350 MB auf einem mit mehreren Rechnern und Anwendungen).
- **OpenBao**, der Geheimnisdienst, den OpsTend betreibt, brauchte geöffnet etwa 25 MB
  und mit Hunderten Geheimnissen in der Spitze unter 50 MB; OpsTend reserviert 128 MB
  dafür ([Einzelheiten](geheimnisse.md#arbeitsspeicher-und-kleine-installationen)).
- **Ein Rechner mit 1 GB** betreibt also OpsTend und OpenBao. Plane den Speicher deiner
  Anwendungen obendrauf; OpsTend stellt eine Anwendung nur auf einen Host, der Platz für
  sie hat.
- Festplatte: OpsTend braucht einige hundert MB; die Daten von OpenBao bleiben bei
  wenigen MB.

## Installieren

```sh
curl -fsSL https://github.com/grethel-labs/opstend/releases/latest/download/install.sh | sudo sh
```

Der Installer erkennt Architektur, Distribution und Init-System, prüft die Version
(Prüfsumme; Sigstore-Signatur, wenn `cosign` installiert ist), installiert nach
`/opt/opstend/releases/<version>` mit eigenem Python (auf 32-Bit-x86, wofür keines
veröffentlicht wird, mit dem Python 3.12 oder neuer der Distribution), legt den Benutzer
`opstend` an und startet `opstend` und `opstend-agent`. Ein erneuter Aufruf aktualisiert
und behält die vorige Version zum Zurückgehen. Optionen: `--version X`, `--join <code>`,
`--apply <file>`, `--name`, `--address`, `--demo`, `--wheel <file>` (ohne Internet),
`--no-service`.

Am Ende gibt er einen **Link zur Einrichtung** mit dem einmaligen Einrichtungscode aus,
dazu den Fingerabdruck des Web-Zertifikats des Knotens.

## Erster Start

Öffne den Link zur Einrichtung. Wähle, was dieser Rechner sein soll:

- **Ein neues OpsTend** – lege das Administratorkonto an. Dieser Rechner beginnt den
  Cluster. OpsTend betreibt danach seinen Geheimnisdienst OpenBao von selbst auf einem
  passenden Host - du musst nichts tun; oder kreuze **Stattdessen mein eigenes OpenBao
  oder Vault nutzen** an ([Geheimnisse](geheimnisse.md)).
- **Mit meinem bestehenden OpsTend verbinden** – füge einen Verbindungscode aus deinem
  OpsTend ein (**Cluster und Rollen → Knoten verbinden**, einmal und 30 Minuten gültig).
  Der Rechner startet als Mitglied neu; melde dich mit deinem bestehenden Konto an.

Der Einrichtungscode schützt einen frischen Rechner: Ohne ihn kann niemand sonst im Netz
ihn übernehmen oder anderswo verbinden. `sudo opstend setup-code` zeigt ihn erneut an.
Sobald der Rechner eingerichtet ist, gibt es ihn nicht mehr.

### Andere Wege, einen Rechner zu verbinden

| Von | Wie |
| --- | --- |
| Deinem OpsTend, Rechner schon installiert | **Hosts → +** findet ihn („wartet auf Verbindung“); bestätige den Fingerabdruck seines Zertifikats und gib seinen Einrichtungscode ein |
| Deinem OpsTend, nichts installiert | **Hosts → +** installiert über SSH, siehe unten |
| Dem Terminal des neuen Rechners | der Installationsbefehl aus **Knoten verbinden** (`install.sh --join …`) |
| Einer Datei | `install.sh --apply setup.yaml` oder `opstend apply` – siehe [reference/apply.md](../reference/apply.md) |
| Einem Skript | `POST /api/onboarding/connect` mit einem API-Token – siehe [reference/api.md](../reference/api.md) |

## Hosts in der Web-App hinzufügen

**Hosts → +** ist der normale Weg. Zwei Möglichkeiten:

- **In meinem Netz:** OpsTend durchsucht die privaten Netze, die es kennt. Wähle einen
  Treffer, bestätige den angezeigten Fingerabdruck (vergleiche ihn mit der Konsole des
  Hosts) und gib einmal eine Anmeldung ein.
  - *Linux:* OpsTend installiert sich über SSH und nimmt den Knoten in den Cluster auf.
  - *Proxmox VE:* Gib einmal das root-Passwort ein. OpsTend legt die Rolle `OpsTend`, den
    Benutzer `opstend@pve` und ein API-Token an und behält nur das Token (verschlüsselt).
- **Externer Host** (ein VPS, ein Server an einem anderen Standort): OpsTend sucht zuerst
  seinen VPN-Dienst. Gibt es keinen, legt es einen auf dem bestgelegenen Knoten an
  (verkabelt, schnelle Leitung, freie Kapazität; die Gründe werden angezeigt) und verbindet
  dann den neuen Host damit.

Passwörter und private Schlüssel werden nur für diese eine Aufgabe verwendet. Sie werden
nie gespeichert. Du kannst auch einen einzeiligen Befehl kopieren und selbst auf dem Host
ausführen.

### Das Standort-VPN

Einfaches **WireGuard** im Kernel. Ein *Hub*-Knoten stellt es bereit, mit einer virtuellen
Adresse in deinem LAN und seinem Schlüssel im Tresor. Hat dein Router keine
Portweiterleitung und der externe Host eine öffentliche Adresse, wählt sich deine Seite
nach außen ein; am Router ändert sich nichts.

| Möglichkeit | Warum nicht (für diese Aufgabe) |
| --- | --- |
| Tailscale | braucht den Koordinationsdienst von Tailscale und ein Konto |
| Headscale / NetBird | selbst betrieben, brauchen aber einen Koordinationsserver (NetBird auch einen Identitätsanbieter und Relays), der von außen erreichbar und hochverfügbar sein muss |
| Nebula | braucht einen öffentlich erreichbaren Lighthouse und eine eigene Zertifizierungsstelle |
| **WireGuard** | eine kleine Kernel-Schnittstelle je Host, kein zusätzlicher Dienst; Schlüssel, Adressen und Ausfallsicherung, für die die anderen einen Server hinzufügen, verwaltet OpsTend schon |

WireGuard allein kann kein NAT-Hole-Punching: Eine Seite braucht eine erreichbare Adresse
oder eine Portweiterleitung. Stehen beide Seiten hinter NAT, nimm einen VPS als Hub oder
eine der Möglichkeiten oben.

**Was ein externer Host erreichen darf:** standardmäßig **nur OpsTend** (die Web-App,
Port 8443, und den Cluster-Port 47471 deiner Knoten). Sonst nichts in deinem Netz, nicht
einmal andere Dienste auf dem VPN-Knoten. Erlaube **Mein ganzes Netz** je Host nur für
Hosts, denen du wie deinen eigenen vertraust, etwa einem zweiten Standort. Ändern kannst
du das unter **Netzwerk → VPN** (ein Auftrag mit Vorschau).

### Stattdessen ein eigenes VPN

Wähle für einen externen Host, wie er dein Netz erreicht:

| Wahl | Du lieferst | OpsTend tut |
| --- | --- | --- |
| OpsTends VPN (Standard) | nichts | legt seinen WireGuard-Hub an oder nutzt ihn weiter, beschränkt den Host auf OpsTend |
| Mein eigener WireGuard-Server (wg-easy, ein WireGuard-Container oder eine VM, OPNsense, Fritz!Box …) | die Client-Konfiguration, die dein Server für diesen Host erzeugt hat | wendet sie mit demselben geprüften root-Befehl an; lehnt `PostUp`/`PreDown`/`Table`/`SaveConfig` ab; verengt `0.0.0.0/0` auf dein LAN |
| Schon verbunden (NetBird, Tailscale, OpenVPN, ZeroTier …) | die Adresse des Hosts in diesem VPN | nichts am VPN |

Wähle, **wie weit du ihm vertraust**: *verwaltet* (der Standard) führt nur aus; *voll
vertrauenswürdig* darf eine Stimme bekommen und Anwendungen übernehmen. Ein Cluster nur aus
gemieteten Servern braucht vertrauenswürdige Mitglieder, um den Verlust eines davon zu
überstehen ([Aufbau-Szenarien](../reference/scenarios.md)).

Bevor der Host beitritt, prüft OpsTend **beide Richtungen**: Der neue Host erreicht den
Cluster-Port (47471) und den Web-Port (8443, zum Beitreten nötig) jedes Knotens, und dein
Netz erreicht den SSH-Port des Hosts. Den Cluster-Port in Richtung des neuen Hosts kann es
noch nicht prüfen, weil dort vor dem Beitritt nichts lauscht. Schlägt eine Prüfung fehl,
sagt OpsTend, welche Adresse fehlt – bei einem Mesh-VPN meist eine Netzroute oder ein
Routing-Peer für dein LAN, bei deinem eigenen WireGuard-Server eine Route in sein
Client-Netz. Wer was erreichen darf, ist dann Sache deines VPN; die Firewall-Regeln von
OpsTend gelten nur für sein eigenes VPN.

Sieht OpsTend unter deinen VMs und Containern einen VPN-Server (wg-easy, NetBird,
Tailscale, Headscale …), weist es darauf hin. Dieselbe Wahl gibt es in `opstend apply`
(`vpn.type`).

Der Hub lässt sich unter **Netzwerk → VPN** **umziehen** (die Tunnel bleiben bestehen).
Fällt sein Knoten aus, zieht der Cluster ihn von selbst um. Externe Knoten stimmen im
Cluster nie mit ab.

## Anwendungen umziehen

Wähle auf der Seite einer Anwendung **Auf anderen Host umziehen**. OpsTend bereitet den
neuen Host vor und kopiert die Daten, während die Anwendung läuft, hält sie nur für die
letzten Änderungen an, startet sie auf dem neuen Host und führt ihre Prüfungen aus.
Schlägt ein Schritt fehl, läuft sie wieder auf dem alten Host. Die alten Volumes bleiben
dort als Sicherheitskopie.

- Gib einer LAN-Anwendung eine **feste Adresse**, damit sie bei jedem Umzug dieselbe
  Adresse behält.
- Die Unterbrechung ist die Zeit, die die Anwendung zum Stoppen und Starten braucht. Eine
  Anwendung, die das Stoppsignal übergeht, wird nach 30 s beendet; bis dahin antwortet sie
  meist weiter.
- Das ist keine Live-Migration des Speichers: Offene Verbindungen brechen ab. Für VMs
  ganz ohne Unterbrechung nimm die Migration von Proxmox.
- Auf beiden Hosts muss OpsTend laufen, und Anwendungen mit direkten Wegen zu anderen
  Anwendungen lassen sich nicht umziehen.

## Hochverfügbarkeit mit Proxmox

**Systeme → Proxmox-Cluster** zeigt Quorum, Stimmen und geschützte VMs und Container.
Wähle zwei oder mehr hinzugefügte einzelne Knoten und füge sie zu einem Cluster zusammen:
OpsTend prüft Versionen, Namen, Uhren und dass beitretende Knoten leer sind, legt den
Cluster an, nimmt die Knoten auf und hält eine Verbindung mit allen Mitgliedern als
Ausweichwege. Die Seite jeder VM und jedes Containers hat eine Karte
**Hochverfügbarkeit**, die sagt, was noch fehlt, bevor du sie einschalten kannst:

- **3 Stimmen** (drei Knoten, oder zwei plus ein QDevice – richte das QDevice mit
  `pvecm qdevice` ein),
- ihre Festplatten auf **gemeinsamem Speicher** oder auf **ZFS mit Replikation**.

## Konfiguration als Datei

`opstend apply -f cluster.yaml` beschreibt Knoten, Hosts, Proxmox, HA-Cluster und
Anwendungen, zeigt, was sich ändern würde, und wendet es an. Ein zweiter Lauf ändert
nichts. Geheimnisse kommen aus Umgebungsvariablen oder Dateien, nie aus dem YAML selbst.
Siehe [reference/apply.md](../reference/apply.md).

## API-Zugang

Lege Tokens unter **Einstellungen → API-Zugang** an und sende sie als
`Authorization: Bearer <token>`. Siehe [reference/api.md](../reference/api.md).

## Systeme per Datei anbinden

Für die meisten Aufbauten reicht die Web-App. Für Konfigurationsmanagement kannst du
stattdessen `/etc/opstend/opstend.yaml` bearbeiten (siehe `packaging/opstend.example.yaml`)
und jedes Geheimnis in eine eigene Datei unter `/etc/opstend/secrets/` mit Modus 0600
legen:

- **Proxmox:** Lege einen Benutzer `opstend@pve` und ein API-Token an; gib `PVEAuditor`
  für nur Lesen, dazu `PVEVMAdmin` für Ein- und Ausschalten, Snapshots und Klone,
  `PVEDatastoreUser` für Backups.
- **Netzwerkquellen** (UniFi, SNMP, OPNsense, OpenWrt, MikroTik): unter
  `integrations.network`; was jede auf dem Gerät braucht, steht unter
  [Netzwerkquellen](../network-sources.md#what-each-kind-needs-on-the-device).
- **Linux:** Setze für diesen Rechner `local: true`; lege für andere einen Benutzer
  `opstend` mit SSH-Schlüssel an und hinterlege seinen Host-Schlüssel in
  `/etc/opstend/known_hosts`.

Starte neu mit `systemctl restart opstend`.

## Größe des Clusters

Knoten übernehmen ihre Rollen selbst. Drei oder mehr Knoten arbeiten weiter, wenn einer
ausfällt. Namen müssen eindeutig sein; ein Rechner, dessen Name vergeben ist, wird
abgewiesen, statt den anderen zu ersetzen (nimm einen anderen Namen im Bildschirm des
ersten Starts oder `--name`).

## Updates

Sicherheits-Patches für Hosts werden im Wartungsfenster installiert. Alles andere
(OpsTend, Proxmox, Firmware) läuft als ein abgestimmter Rollout, den du unter **Updates**
startest.

### Updates von Linux-Rechnern

Jeder Knoten holt alle sechs Stunden die Paketlisten seines Rechners (nach einem Fehler
jede Stunde) und sieht dann nach, welche Updates warten. Kann er es nicht sagen, weil die
Listen seit einem Tag nicht angekommen sind, der Paketmanager fehlschlägt oder ein nötiges
Programm fehlt, sagen **Systeme** und **Updates** das, statt „keine Updates“ zu zeigen.

| Distribution | Updates gefunden und installiert | Sicherheitsupdates unterschieden | Installiert von selbst (Standard) |
| --- | --- | --- | --- |
| Debian, Ubuntu | ja | ja | Sicherheitsupdates |
| AlmaLinux und andere RHEL-Verwandte, Fedora | ja | ja | Sicherheitsupdates |
| openSUSE | ja | nein | alle Updates |
| Alpine | ja | nein | alle Updates |
| Arch (braucht `pacman-contrib` und `fakeroot`; der Installer bringt sie mit) | ja | nein | nichts; starte Updates unter **Updates** |

Jeder Rechner lässt sich auf seiner Seite anders einstellen (**Systeme → der Rechner →
Updates**): *automatisch* (der Standard oben), *Sicherheitsupdates*, *alle Updates* oder
*nur wenn ich sie starte*. Distributionen, die Sicherheitsupdates nicht kennzeichnen,
bieten kein *Sicherheitsupdates* an: Dort ist alles zu installieren der Weg, bekannte
Lücken zu schließen, und nichts zu tun die Alternative. Was ein Rechner von selbst
installiert, läuft im Wartungsfenster und folgt den Regeln der Automatisierung
(Notschalter, Budgets).

Welche **bekannten Schwachstellen** die installierten Pakete haben, ist eine eigene
Frage, die der Sicherheits-Scan beantwortet (siehe
[Schwachstellendaten](schwachstellendaten.md)): für Debian, Ubuntu, Alpine, AlmaLinux,
Rocky Linux, Red Hat Enterprise Linux, SUSE und openSUSE. Für **Fedora** und **Arch
Linux** veröffentlicht niemand Daten, die sich Paket für Paket prüfen lassen; diese
Rechner bekommen ihre Updates, und die Seite Sicherheit zeigt sie als nicht geprüft.

### Einen Rechner neu starten

Wirkt ein installiertes Update erst nach einem Neustart (apt, dnf, zypper sagen das),
schlägt OpsTend vor, den Rechner neu zu starten; standardmäßig gibt eine Person das frei.
Ein Neustart lässt sich auch auf der Seite des Rechners starten. Er ist fertig, wenn der
Rechner einen neuen Start meldet und sein OpsTend-Knoten sich seitdem wieder gemeldet hat.
OpsTend lehnt schon in der Vorschau einen Neustart ab, nach dem zu wenige Controller zum
Entscheiden übrig wären. Ein Controller darf sich selbst neu starten: Ein anderer führt
den Auftrag weiter und wartet, ohne ihn zweimal neu zu starten.

Ein Paket-Update wird nicht zurückgenommen. Schlägt ein späterer Schritt desselben
Rollouts fehl, sagt der Auftrag, dass das Installierte bleibt. Unter Ubuntu und Debian
sagt OpsTend `needrestart`, es nicht mitten in einem Update neu zu starten
(`/etc/needrestart/conf.d/opstend.conf`); aktualisierte Systembibliotheken erreichen
OpsTend bei seinem nächsten Neustart.

Am 30. November 2026 auf virtuellen Maschinen im Lab mit Debian 13, Ubuntu 24.04,
AlmaLinux 10.3, Fedora 43, openSUSE Tumbleweed, Alpine 3.22 und Arch erprobt: Die Zahlen
stimmten mit jedem Paketmanager überein, und alle wartenden Updates wurden über die App
installiert.

### OpsTend aktualisieren

Der führende Knoten fragt GitHub alle sechs Stunden, ob es eine neuere Version gibt, oder
wenn du **Jetzt prüfen** wählst. Teilen sich viele Rechner eine Internetadresse und ist
das API-Limit von GitHub dafür aufgebraucht, liest er stattdessen die Release-Seiten;
Downloads werden in beiden Fällen gleich geprüft. Zum Abschalten setze
`updates.check: false`; `updates.channel: preview` bietet auch Vorabversionen an (siehe
[Konfiguration](../reference/config.md)).

Ein Rollout aktualisiert einen Controller nach dem anderen: Knoten ohne Stimme zuerst,
den führenden Knoten zuletzt. Auf jedem Knoten

1. prüft OpsTend die Sigstore-Signatur der Version gegen den Release-Workflow von OpsTend
   und das Paket gegen die signierte Prüfsumme;
2. installiert es neben der laufenden Version, schaltet um und startet neu;
3. wartet, bis die neue Version antwortet, sonst schaltet es zurück;
4. startet den Host-Agenten neu und meldet, wie es gelaufen ist.

Der Rollout wartet, bis jeder Knoten die neue Version meldet. Lässt sich einer nicht
aktualisieren, hält er an und zeigt den Grund; dieser Knoten läuft mit der alten Version.
Startet der führende Knoten neu, führt der neue Leader den Rollout weiter. Auf einem
Knoten selbst tut `sudo opstend self-update` dasselbe, und
`journalctl -u opstend-self-update` zeigt, was ein Update aus der App getan hat.

**Versionen bis 0.21 konnten sich nicht aus der App aktualisieren.** Aktualisiere jeden
Knoten einmal, indem du den Installer erneut ausführst (siehe [Installieren](#installieren)).

## Fehlersuche

| Anzeichen | Sieh nach |
| --- | --- |
| Web-App nicht erreichbar | `systemctl status opstend`, `journalctl -u opstend` |
| Aktionen schlagen mit "not allowed through the agent" fehl | der Befehl steht nicht auf der Erlaubnisliste – so gewollt |
| Knoten bleibt „verdächtig“ | erreicht der Knoten den Cluster-Port des Leaders (47471/tcp, gegenseitiges TLS)? |
| Kein Leader, oder „zu viele Controller sind nicht erreichbar“ | eine Mehrheit der Controller muss laufen; sind sie endgültig weg, siehe [Wiederherstellung nach einem Ausfall](wiederherstellung.md) |
