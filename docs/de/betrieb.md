# Betrieb

[English](../operations.md) · **Deutsch** · [Français](../fr/exploitation.md) · [Italiano](../it/gestione.md) · [Español](../es/operacion.md)

## Einen Cluster aktualisieren

Aktualisiere alle Knoten innerhalb kurzer Zeit. Versionen vor 0.13 können Felder nicht
lesen, die ein neuerer Knoten speichert. Ein Knoten, der zurückbleibt, prüft seine
Anwendungen dann womöglich nicht mehr, bis er aktualisiert ist. Ab 0.13 übergehen Knoten
gespeicherte Felder, die sie nicht kennen. OpsTend startet Anwendungen nur dann von selbst
anderswo, wenn ihr Host eine Version hat, die ihre alte Kopie stoppen kann.

## Wartende Aufträge jetzt, heute Nacht oder zu einer Zeit ausführen

Auf der Seite **Aufträge** hat ein Auftrag, der auf eine Freigabe oder auf das Wartungsfenster wartet, einen Knopf **Ausführen …**. **Alle ausstehenden ausführen …** startet alle solchen Aufträge in einem Block. Beide fragen, wann: **sofort**, **im nächsten Wartungsfenster** (mit der echten Uhrzeit) oder **zu einer bestimmten Zeit** in der Zeitzone des Wartungsfensters. Eine Zeit in der Vergangenheit wird abgelehnt.

- Du siehst zuerst jeden Auftrag mit Ziel und Wirkung. Die Bestätigung enthält genau diese Aufträge und ihre Fingerabdrücke: Ein Auftrag, der sich inzwischen geändert hat oder neu dazukam, wird übersprungen, und die Antwort nennt den Grund. Fehlgeschlagene, laufende und beendete Aufträge bleiben unberührt.
- Jeder Auftrag behält seine eigenen Freigaberechte: Was du nicht freigeben darfst (Änderungen nur für Administratoren oder nur für angemeldete Personen), wird mit Begründung übersprungen.
- Deine Wahl gilt: Die Regeln, die automatische Aufträge ins Fenster legen, lassen einen von dir verschobenen Auftrag, wo du ihn hingelegt hast. Das Prüfprotokoll hält fest, wer was gewählt hat (`job.start_at`).
- Verschieben ändert die Zeit, nicht, wer freigegeben hat. Ein Auftrag, den die Richtlinie freigegeben hat, bleibt ihrer, und die Seite zeigt, wer ihn verschoben hat („verlegt von“). Der Not-Aus hält so einen Auftrag auch an, nachdem du ihn verschoben hast. Soll er trotzdem laufen, öffne ihn und gib ihn selbst frei: Dann bist du der Freigebende (`job.approve`), und er läuft.
- Aufträge laufen in der üblichen Reihenfolge, nacheinander, wenn sie dasselbe Ziel berühren: Was ein Mensch freigegeben hat, kommt vor dem, was die Automatik freigegeben hat, sonst der ältere Auftrag zuerst.

API: `GET /api/jobs/waiting` (die Liste mit Fingerabdrücken), `POST /api/jobs/{id}/start` und `POST /api/jobs/start` mit `{"when": "now" | "window" | "at", "at": "2026-12-20T02:30"}`. `POST /api/jobs/{id}/approve` funktioniert wie bisher.

Ein Auftrag, den eine Person mit einem von Zorec angebotenen Knopf vorbereitet hat, sagt auf seiner Seite und in seinem Eintrag `job.preview` im Protokoll **Von Zorec vorbereitet** (`drafted_by`); angefordert hat ihn weiterhin die Person. Was gemeldet wird, wenn er scheitert: [Benachrichtigungen](../notifications.md).

## Ein Rechner wird allein neu gestartet oder aktualisiert

Ein Auftrag, der einen Rechner neu startet, seine Updates installiert oder OpsTend darauf aktualisiert, beginnt nicht, solange ein anderer Auftrag an einer Anwendung darauf arbeitet, und ein solcher Auftrag beginnt nicht, solange der Rechner neu gestartet oder aktualisiert wird. Das gilt auch für virtuelle Maschinen: Wer an einer Anwendung darin arbeitet, arbeitet auch auf der Maschine darunter. Aufträge für verschiedene Anwendungen eines Rechners laufen weiter nebeneinander. Ein wartender Auftrag sagt, auf welchen Rechner und auf welchen Auftrag er wartet. Was eine Person freigegeben hat, steht nicht hinter den Aufträgen der Automatik an. Ein Auftrag, der eine Anwendung nach dem Ausfall ihres Rechners zurückholt, wartet nur auf den Rechner, auf den sie kommt. Muss ein Neustart jetzt sein, bietet die Seite des wartenden Auftrags „Trotzdem neu starten“ an: ein eigener Auftrag, den nur eine Person freigibt, nachdem sie gesehen hat, welche Aufträge er abbricht; er tritt an die Stelle des wartenden. Für ein Update gibt es diese Wahl nicht: Beende den Auftrag, der im Weg ist.

Ein Rechner prüft außerdem selbst unmittelbar vor dem Neustart: Werden darauf gerade Pakete installiert oder aktualisiert, von OpsTend oder von jemand anderem, lehnt er ab, der Auftrag sagt warum, und dort wird dasselbe „Trotzdem neu starten“ angeboten. Ein Neustart von OpsTend oder seines Agenten bricht eine Paketinstallation nicht ab, und blieb ein Rechner halb installiert (etwa nach einem Stromausfall), bringt OpsTend die Installation vor der nächsten zu Ende und sagt das am Auftrag. Beendest du einen Auftrag, während einer seiner Rechner nicht antwortet, hält er diesen Rechner nicht mehr belegt; die anderen bleiben belegt, bis sein Befehl vorbei ist.

## Einen laufenden Auftrag beenden

Ein Auftrag, der hängt oder sehr lange dauert, lässt sich auf seiner Seite beenden (Operator; Administrator bei Aufträgen nur für Administratoren; nur eine angemeldete Person, kein Token und keine KI). Du siehst zuerst, was er hinterlässt: den laufenden Schritt, was zurückgenommen wird, was bleibt. Er endet, sobald kein Befehl von ihm mehr auf einem Rechner läuft – jeder Befehl hat sein eigenes Zeitlimit –, sodass währenddessen kein anderer Auftrag an seinem Ziel arbeitet. Arbeit, die ein anderes System selbst tut (eine Aufgabe auf Proxmox, eine Aktualisierung auf einem anderen Knoten), wird nicht angehalten. Der Auftrag endet als **von dir beendet**; ein zweiter Druck während des Zurücknehmens hält auch das an. Sofort angehalten werden der Download eines Container-Abbilds, die Kopie einer Sicherung nach außerhalb und die Schwachstellenprüfung eines Abbilds. Die Kopie entfernt dabei ihre vorübergehenden Zugangsdaten selbst und gibt eine erneuerte Anmeldung am Speicher zurück; an der Sicherung steht, dass die Kopie beendet wurde, frühere Kopien bleiben. Reagiert die Kopie gar nicht, wird sie abgewürgt: die Zugangsdaten werden entfernt, eine gerade erneuerte Anmeldung geht verloren, dann meldest du dich dort neu an.

Eine Aktualisierung von OpsTend wartet auf laufende Aufträge, die ihr Neustart abschneiden würde. Ein Auftrag, dessen Schritte nach einem Neustart weiterlaufen (die Updates eines Hosts, ein Neustart des Rechners), hält sie nicht auf; das Ausrollen oder Aktualisieren einer Anwendung schon.

Haben laufende Aufträge eine Aktualisierung von OpsTend aufgehalten, bietet die gescheiterte Aktualisierung **Trotzdem aktualisieren** an: ein eigener Auftrag, der sie beim Namen nennt und den eine Person freigibt. Er beendet zuerst genau diese Aufträge; wer nach zehn Minuten nicht beendet ist, wird vom Neustart abgeschnitten. Ein Auftrag, der mehr als eine Aktualisierung aufgehalten hat, erscheint unter **braucht dich**.

## Wenn ein Neustart ein Update abgeschnitten hat

Startet ein Knoten mitten im Update einer Anwendung neu, steht die Anwendung auf
`failed`. OpsTend startet sie von selbst wieder, nach deiner Regel für Neustarts: ohne
Zutun oder als Auftrag, der auf deine Freigabe wartet. Der Start gibt zuerst die Daten an
ihre Container und legt fehlende Container neu an; fehlt ein Volume, startet er nichts.
Nach drei erfolglosen Versuchen fragt OpsTend dich. Eine Anwendung, die du angehalten
hast, die aus einem anderen Grund gescheitert ist oder die inzwischen ein anderer Auftrag
geändert hat, bleibt, wie sie ist. Abgeschnittene Wiederherstellungen und Umzüge gehören
nicht dazu.

## Wer den Speicher einer Maschine belegt

Die Seite einer Linux-Maschine, auf der OpsTends Agent läuft, zeigt, wer ihren Speicher belegt: ein Balken mit notwendigen Diensten, Produktion, Rechnern von Personen, dem, was OpsTend nicht kennt, Test, Wegwerf, Grafikspeicher (GTT), dem, was keinem Prozess zuzuordnen ist, und dem freien Rest. Darunter steht, was der Kernel heute zuerst beenden würde, mit Wertung und Anpassung, und was er in den letzten 30 Tagen wegen Speichermangel beendet hat. Andere Wächter dort (earlyoom, systemd-oomd) werden genannt. Zorec und MCP-Clients lesen dasselbe mit `memory_guard_status`.

Die Seite zeigt außerdem vorab, was mit OpsTends Reihenfolge zuerst beendet würde, und nennt, was die Maschine schon schützt (Einstellungen von earlyoom, Units und Skripte, die die Reihenfolge setzen, Grenzen auf Slices).

Wo ein eigener Timer diese Reihenfolge schon setzt, zeigt die Seite, was eine Übernahme ändern würde: je Gast den Wert von jetzt und den, den OpsTend setzen würde (zu einem gestoppten Gast ist keiner gemessen), und was OpsTend nicht kennt und als eigener Eintrag bliebe. Es ist eine Vorschau aus diesem Augenblick; durch das Ansehen wird nichts geändert. **Übernehmen** startet einen Auftrag, den ein Mensch freigibt: Dann wendet statt deines Timers der von OpsTend die Reihenfolge an. Deine Dateien bleiben unberührt (eine Kopie liegt in `/etc/opstend/memory-guard/replaced/`), dein Timer wird nur abgeschaltet, und earlyoom läuft mit deinen Einstellungen weiter; OpsTend verwaltet es dort nicht. Jeder Wert, den OpsTend von sich aus nicht setzen würde, bleibt erhalten, wenn du ihn nicht abwählst. Zu jedem Zeitpunkt wirkt genau eine der beiden Reihenfolgen, auch nach einem Absturz oder Neustart; scheitert OpsTends Ranker, wird deine wieder eingeschaltet. Schaltest du deinen Timer von Hand wieder ein, bleibt es dabei: OpsTend schreibt dann nichts, und die Seite sagt es. **Zurückschalten** bringt deinen Aufbau zurück. Ein behaltener Wert gilt nur für genau diesen Pfad auf der Maschine, nie in einem Gast oder Container; bei einer Sitzung oder einem flüchtigen Lauf gilt er für deren Ordner (`session-*.scope`). Eine Einrichtung, deren Startzeile eine Datei nennt, die weder ausgeführt noch als Skript oder Einstellung gelesen wird (etwa ein Protokoll), lässt sich nicht übernehmen. Startet dein Dienst beim Zurückschalten nicht, gilt OpsTends Reihenfolge weiter, und der Job sagt das.

Ansehen ändert nichts auf der Maschine. Befehlszeilen werden nicht gelesen. Was OpsTend nicht lesen kann, heißt nicht bekannt ([Entwurf, englisch](../design-memory-guard.md)).

### Die Reihenfolge setzen

**OpsTends Reihenfolge setzen** auf der Seite (und der Auftrag, den OpsTend einmal je Maschine unter den Befunden anbietet) legt fest, was der Kernel bei Speichermangel zuerst beendet: notwendige Dienste und die Grunddienste der Maschine zuletzt, dann Produktion, Rechner von Personen, was OpsTend nicht kennt (bleibt, wie der Kernel es hat), Testarbeit, und Wegwerfarbeit zuerst. Der Auftrag wartet immer auf eine Person, auch bei automatischer Freigabe. Abgelehnt wird er nicht erneut angeboten. Rückgängig oder **OpsTends Reihenfolge entfernen** stellt die vorherigen Werte wieder her. Solange sie gesetzt ist, hält OpsTend die Liste dessen, was es selbst angelegt hat (Anwendungen, Sandboxes), ohne neuen Auftrag aktuell; jede Änderung steht im Protokoll.

Ein Grunddienst ist einer, den ein Paket mitgebracht hat (ohne Namensliste), zum Beispiel cron, das Journal oder die Dienste von Proxmox. Belegt er mehr als 5 % des Speichers und mehr als 512 MiB, oder nutzt er die Grafikkarte, bleibt er, wie er ist, damit ein durchgehender Dienst weiter gefunden wird.

Eine Maschine, auf der eine Unit, ein Skript oder die Einstellungen von earlyoom schon eine solche Reihenfolge setzen, bleibt unberührt, ebenso eine ohne systemd.

Was OpsTend selbst dort startet und wieder wegwirft (Bauten, Image-Prüfungen, Probekopien von Updates, Wiederherstellungen und Prüfungen), bekommt außerdem **zusammen eine Speichergrenze**: ohne eigene Wahl ein Viertel des Arbeitsspeichers, mindestens 8 GB und auf kleinen Rechnern höchstens die Hälfte, ohne Swap. Darüber beendet der Kernel nur etwas innerhalb dieser Gruppe, und der Eintrag sagt das. Ein Bau oder eine Kopie, die allein mehr als die halbe Grenze braucht, läuft wie bisher außerhalb. Nichts wird abgelehnt. Die Seite des Rechners nennt die Grenze und ändert sie mit einem Job (anderer Wert, keine oder wieder OpsTends Vorgabe); ein Rechner, auf dem die Reihenfolge schon vorher eingeschaltet war, bekommt sie so. Von Menschen angelegte Sandboxen werden davon nicht begrenzt, auch nicht VMs und Container des Rechners oder Grafikspeicher. Nötig ist Podman mit Gruppenverwaltung durch systemd; sonst gibt es keine.

Auf der Maschine werden `/etc/opstend/memory-guard.json`, ein kleines Programm in `/usr/local/lib/opstend-memory-guard/`, das ein Timer alle 30 Sekunden ausführt, und ein Drop-in für OpsTends eigene Dienste geschrieben. Der Timer braucht weder den Agenten noch OpsTend, die Reihenfolge gilt also auch ohne sie weiter. Von Hand entfernen:

```sh
sudo systemctl disable --now opstend-memory-rank.timer
sudo /usr/bin/python3 /usr/local/lib/opstend-memory-guard/rank.py restore
sudo rm -r /usr/local/lib/opstend-memory-guard /etc/opstend/memory-guard.json \
  /etc/systemd/system/opstend-memory-rank.{service,timer} \
  /etc/systemd/system/opstend{,-agent}.service.d/50-memory-guard.conf \
  /etc/systemd/system/opstend-throwaway.slice
sudo systemctl daemon-reload
```

### Der frühe Wächter

Ohne ihn handelt nur der Kernel, wenn nichts mehr da ist. **Den frühen Wächter hinzufügen** (angeboten, wo OpsTends Reihenfolge gesetzt ist, und einmal als Auftrag unter den Befunden) lässt [earlyoom](https://github.com/rfjakob/earlyoom) ein Stück früher handeln, in derselben Reihenfolge: Erst bittet es das, was zuerst dran ist, sich zu beenden, später beendet es das. Der Auftrag wartet immer auf eine Person. Er installiert das Paket, wo es fehlt, und schreibt eigene Einstellungen neben deine; eine Maschine, auf der earlyoom schon eingerichtet ist (auch durch eine eigene Unit oder ein Drop-in) oder auf der systemd-oomd oder nohang läuft, bleibt unberührt. Ein gescheiterter oder abgelehnter Auftrag wird nicht von selbst erneut angeboten; der Knopf bleibt.

Die Schwellen werden beim Einschalten einmal für die Maschine berechnet, aus dem dann belegten Speicher: Es bittet bei 5 % des Speichers (mindestens 2 GiB) und beendet bei 2 % (mindestens 1 GiB), innerhalb der Grenze von earlyoom von 10 % und 5 %. Seite und Auftrag nennen, bei ungefähr wie viel. Grafikspeicher (GTT), der später wächst, oder andere große Änderungen der Belegung lassen es später handeln; aus- und wieder einschalten berechnet die Schwellen neu. Es handelt erst, wenn auch der Swap fast voll ist (weniger als 90 % frei), damit zuerst ausgelagert wird, was sich noch auslagern lässt.

**Den frühen Wächter entfernen** nimmt OpsTends Einstellungen weg; das Paket bleibt installiert, und sein Dienst läuft oder läuft nicht wie zuvor. Von Hand:

```sh
sudo rm /etc/systemd/system/earlyoom.service.d/opstend.conf /etc/opstend/memory-guard-early.json
sudo systemctl daemon-reload
sudo systemctl restart earlyoom   # or, if it was off before: sudo systemctl disable --now earlyoom
```

### Was beendet wurde

Die Seite der Maschine listet, was in den letzten 30 Tagen wegen Speichermangel beendet wurde, vom Kernel oder vom frühen Wächter, und sagt, ob die Maschine keinen Speicher mehr hatte oder ein Teil an seine eigene Grenze stieß. OpsTend behält die letzten 20 je Maschine, das Audit-Protokoll hat jeden Schub, und eine Meldung je Maschine berichtet davon, für dieselbe Anwendung höchstens eine in sechs Stunden und, solange kein Systemdienst oder Produktives neu betroffen ist, eine je Stunde und Maschine (die nächste nennt, wie viele es seither waren); Test- und Wegwerfarbeit steht nur im Protokoll. Eine Anwendung, die in der vergangenen Woche beendet wurde, sagt es auf ihrer eigenen Seite. Behalten werden nur Name eines Prozesses, Größe, Zeit und Zugehörigkeit, nie eine Befehlszeile. Wozu ein Prozess gehörte, ist bei einem Ende durch den frühen Wächter nur bekannt, solange OpsTends Reihenfolge gesetzt ist. Die Protokollzeile des frühen Wächters enthält auch die Befehlszeile; ein Name wird daraus deshalb nur für einen Prozess übernommen, den OpsTend unter diesem Namen laufen sah, sonst heißt es, der Prozess sei nicht bekannt. Meldung und Seite nennen auch die drei Gruppen, die unmittelbar davor am meisten Speicher hielten (Gast, Container, Unit oder Anmeldesitzungen), mit ihrem Zuwachs in der Stunde davor und mitgezähltem Grafikspeicher aus dem Arbeitsspeicher (AMD). Ist OpsTends Reihenfolge nicht eingeschaltet oder hat sie damals nicht hingesehen, steht da, dass es nicht bekannt ist. Ein Gast oder eine Anwendung, die deshalb noch steht, erscheint unter **Braucht dich** mit der Ursache und einem Job **… wieder starten**, den nur eine Person startet; ein Gast kommt vor dem, was auf ihm läuft, und andere Meldungen dazu (das Verzeichnis antwortet nicht) nennen die Ursache. Vor dem Start misst der Job den freien Speicher neu und tut nichts, wenn zu wenig frei ist (was der Start braucht, plus die Stufe des frühen Wächters als Reserve); **Trotzdem starten** am gescheiterten Job bereitet genau einen Start ohne diese Prüfung vor. Bei Ballooning oder unbekanntem Bedarf steht das da, statt zu raten. Der Eintrag verschwindet, sobald das Ding wieder läuft, egal wie es gestartet wurde, oder eine Person es gestoppt hat. Nichts wird von selbst gestartet.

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

Werkzeuge, die er braucht und nicht findet (etwa `curl`, oder `checkupdates` und
`fakeroot` unter Arch Linux), holt er über den Paketmanager der Distribution. Arch Linux
unterstützt nur vollständige Upgrades, deshalb aktualisiert er dort das ganze System
(`pacman -Syu`). Wo firewalld läuft (standardmäßig unter openSUSE, Fedora und deren
Verwandten), öffnet der Installer Port 8443 (Web-App) und Port 47471 (Cluster) dauerhaft;
ohne sie würde man von einem verbundenen Rechner nie etwas hören.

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
    Die Rolle hat alle Rechte von Proxmox VE 9.2 (dieselben wie die eingebaute Rolle
    `Administrator`), wie entschieden, damit OpsTend Proxmox als Ganzes verwalten kann.
    Eine Rolle aus einer früheren Version hat weniger: Der Sicherheitsscan nennt, was
    fehlt, und auf einem Proxmox-VE-Server, auf dem OpsTend läuft, bietet die
    Selbstverwaltung einen Auftrag an, der der Rolle über denselben festen root-Befehl
    alle Rechte gibt, ein Auftrag je Proxmox-System. Der Befehl legt OpsTend ein neues
    Token an und behält das frühere; OpsTend speichert das neue, prüft damit die Rolle und
    entfernt erst dann das frühere (`opstend proxmox-token --prune`). Dieser Auftrag wartet
    immer auf einen Menschen, egal was die Automatisierung sagt, und seine Vorschau nennt
    die Rechte, die er hinzufügt.
  - *Proxmox VE unter einem OpsTend-Knoten* (OpsTend auf dem Proxmox-Server selbst
    installiert) braucht kein Passwort: OpsTend erkennt dort Proxmox VE und schlägt vor, es
    als Proxmox-System zu nutzen, als Auftrag für Systemdienste (**Einstellungen →
    Automatisierung → Systemdienste einrichten und reparieren**). Der feste root-Befehl
    `opstend proxmox-token` legt dieselbe Rolle, denselben Benutzer und dasselbe Token an;
    das gepinnte Zertifikat kommt aus `/etc/pve`. Seine Pakete zählen einmal, dort, wo
    OpsTend sie installiert.
- **Externer Host** (ein VPS, ein Server an einem anderen Standort): OpsTend sucht zuerst
  seinen VPN-Dienst. Gibt es keinen, legt es einen auf dem bestgelegenen Knoten an
  (verkabelt, schnelle Leitung, freie Kapazität; die Gründe werden angezeigt) und verbindet
  dann den neuen Host damit.

Zorec kann im Chat die Seite öffnen und bekannte Adressen und SSH-Benutzernamen
eintragen. Der OpsTend-Name ist frei wählbar. Lässt du ihn leer, wird der kurze
Hostname verwendet. Über **Knotennamen vorschlagen** kannst du ihn vor der Installation
ablesen und ändern. Unter **Cluster und Rollen** kann Zorec den Dialog zum Bearbeiten
oder Entfernen eines Knotens öffnen. Du prüfst die Vorschau und bestätigst sie in der App.
Für Skripte und KI-Programme gibt es [Berechtigungen pro Host und Aktion](../mcp.md#manage-hosts).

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

SSH, OpenBao und der Dienst für Schwachstellendaten auf deinen Knoten bleiben für so einen
Host also mit Absicht zu. Ein *verwalteter* Host braucht sie nie: SSH geht von deinem Netz
zum Host, nie zurück; Schwachstellendaten fragt der führende Knoten ab; und ein Geheimnis,
das der Host nicht selbst aus OpenBao lesen kann, reicht der führende Knoten für diesen
einen Schritt weiter.

Auf dem Host gibt OpsTend `wg` die WireGuard-Einstellungen über eine kurzlebige Datei, die
nur root lesen kann, in `/etc/wireguard`. Diesen Ordner erlaubt Ubuntus AppArmor-Profil
für `wg`, das Profil bleibt also durchgesetzt. Lehnt WireGuard die Einstellungen ab, zeigt
der Schritt, was `wg` gemeldet hat (Schlüssel werden nie wiederholt).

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

## Wo eine Anwendung läuft

OpsTend wählt den Host mit dem meisten Platz, wenn du keinen nennst. Ein Host nimmt eine
Anwendung auf, wenn er Arbeitsspeicher, CPU, die passende Prozessorarchitektur und die
gewünschten Geräte hat und die Ports, die die Anwendung veröffentlicht, frei sind. Bevor
OpsTend einen Host anbietet, fragt es ihn, was dort schon lauscht: Ein Programm wie
`sshd` auf allen Adressen des Hosts (`0.0.0.0`) sperrt diesen Port auf jeder Adresse, auch
auf der festen Adresse einer Anwendung; ein Programm auf einer Adresse sperrt nur diese.

- Die CPU einer Anwendung ist eine Obergrenze, kein eigener Anteil. Eine kleine Maschine
  nimmt eine Anwendung auf, die so viele CPUs verlangt, wie die Maschine hat, solange
  Arbeitsspeicher frei ist.
- Passt kein Host, sagt die Meldung, was die Anwendung braucht und was jedem Host fehlt,
  zum Beispiel *nur 475 MB Arbeitsspeicher frei, 1024 MB nötig*. Ein Host, der noch nicht
  gemessen wurde, sagt das, statt voll genannt zu werden.
- Ist ein Port belegt, nennt die Meldung den Port und das Programm, das ihn hält, und was
  du tun kannst: einen anderen Host wählen, der Anwendung eine feste Adresse geben (ihre
  Ports gehören dann ihr allein) oder das Programm einen anderen Port oder nur eine
  Adresse benutzen lassen, zum Beispiel `ListenAddress` in `sshd_config`. Nichts wird
  gekappt: Eine Anwendung wird nie auf einem belegten Port gestartet.
- Einen Port, den jeder verwaltete Host selbst benutzt (22 für SSH, 8443 und 47471 für
  OpsTend), veröffentlicht OpsTend stattdessen auf einem freien Port ab 20000, wo Podman auf
  der Adresse des Hosts veröffentlicht; eine Anwendung mit fester Adresse behält ihren. Ein
  neues Gitea erfährt diese Adresse und diesen Port, damit seine Klon-Adresse stimmt (seine
  Einstellungen *Adresse für das Klonen über SSH* und *Port für das Klonen über SSH*). Ein
  Umzug oder eine Wiederherstellung auf einem anderen Host aktualisiert sie, solange dort
  noch steht, was OpsTend eingetragen hat, und der Auftrag sagt es vorher; vorhandene Klone
  brauchen die neue Adresse. Ein früher installiertes Gitea behält, was seine eigene
  Konfiguration sagt.
- Gitea aus dem Katalog beantwortet SSH mit seinem eigenen Server (`START_SSH_SERVER`): Der
  `sshd` des Images braucht ein Recht (`SYS_CHROOT`), das Anwendungen nicht bekommen.
  Gitea startet diesen Server erst nach seiner Ersteinrichtung im Browser. Bis dahin
  verlangt OpsTend keine Antwort über SSH, und die Seite der Anwendung sagt, dass die
  Einrichtung abzuschließen ist; danach prüft es SSH und sagt es, wenn SSH nicht antwortet.

### Ein Host mit ufw

ufw lehnt ab, was weitergeleitet wird und was aus einem Containernetz ankommt: Veröffentlichte Ports sind von anderen Rechnern nicht erreichbar, und Container können keine Namen auflösen und nichts außerhalb erreichen. firewalld braucht das nicht: Podman nennt ihm seine Netze.

Wo ufw aktiv ist, nennt der Auftrag, der eine Anwendung installiert (oder ihre Netzregeln anwendet), was er für sie öffnet: die Namensauflösung, ihre freigegebenen Ports und, wenn sie Internetzugang hat, den Weg nach außen. Geöffnet wird nur, wenn ein Mensch den Auftrag freigibt; eine Freigaberegel öffnet nichts. Bei einer früher installierten Anwendung sagt ihre Seite, was nicht geht, und bietet einen Auftrag an, der alle solchen Anwendungen des Hosts umfasst.

Freigegeben sind die Anwendung und ihre Ports, keine Adresse: Die Regeln folgen ihren Netzen, wenn diese neu angelegt werden, und verschwinden mit ihnen. Sie tragen den Kommentar `opstend-app <application>`. Eine eigene Regel von dir, die dasselbe erlaubt oder verbietet, bleibt, wie sie ist, und entfernt werden nur Regeln mit diesem Kommentar.

Die Freigabe wandert mit der Anwendung. Wird sie auf einen anderen Host mit ufw verschoben oder dort wiederhergestellt, sagt der Auftrag, was dort geöffnet wird; eine Wiederherstellung nach dem Ausfall eines Hosts öffnet dort dasselbe, nie mehr, und sagt es. Auf dem verlassenen Host verschwinden die Regeln, wenn die alte Kopie dort entfernt wird.

## Images, wenn eine Anwendung neu eingerichtet wird

Änderst du Netz oder Verbindungen einer Anwendung, schottest du sie ab oder öffnest sie wieder, werden ihre Container ersetzt. OpsTend lädt zuerst die fehlenden Images, während die alten Container noch laufen, bei Podman und in virtuellen Maschinen wie in Proxmox-Containern. Ist eines nicht zu bekommen, nennt der Auftrag den Grund, und nichts ändert sich. Ein Image, das unter seinem Digest schon auf dem Server liegt, wird nicht noch einmal angefragt; eine solche Änderung geht also auch, während die Registry nicht erreichbar ist. Das Abschotten wartet nie zuerst auf eine Registry.

## Die Speichergrenze einer Anwendung

Auf der Seite der Anwendung steht unter Einstellungen die Speichergrenze jedes Dienstes. Eine Änderung ist ein Auftrag, der alten und neuen Wert nennt, sie zuerst auf einer Kopie probiert und die Anwendung neu startet.

- Höher geht es nur, soweit der Server noch Speicher für Anwendungen frei hat. Passt die Kopie nicht neben die laufende Anwendung, geht die Änderung ohne Probe; ein Mensch gibt sie frei, und die unmittelbar davor gemachte Sicherung ist der Rückweg.
- Eine niedrigere Grenze gilt nur, wenn die Anwendung auf der Kopie besteht. Zu wenig Speicher bringt eine Anwendung oft nicht zum Absturz, sie kommt nur nicht mehr voran; besteht die Kopie nicht, ändert sich deshalb nichts, auch in einem Proxmox-Container, wo die Kopie kein Internet hat. Wo keine Kopie möglich ist, bekommt kein Dienst weniger, als er gerade braucht, oder weniger als vorgeschlagen, wo sich das nicht lesen lässt. Geht der Anwendung danach der Speicher aus, nennt ihre Diagnose die Wahl. Scheitert die Kopie eines Proxmox-Containers nur daran, dass sie kein Internet hat, verschiebe die Anwendung nach Podman, ändere sie dort und verschiebe sie zurück.
- Ein Update der Anwendungsbeschreibung und eine Wiederherstellung behalten die gewählte Grenze. „Auf Vorgabe zurücksetzen“ geht zum vorgeschlagenen Wert der Anwendung zurück.
- Das wählt nur ein Mensch, kein KI-Programm. Zorec kann das Feld ausfüllen; den Knopf drückst du.
- Anwendungen mit eigener virtueller Maschine lassen sich noch nicht ändern.

## Der Port einer Anwendung

Auf der Seite der Anwendung lässt sich unter „Einstellungen“ jedem veröffentlichten Port eine andere Nummer auf dem Server geben, oder er wird auf den Vorschlag der Anwendung zurückgesetzt. Innen behält die Anwendung ihren eigenen Port.

- Ändert sich nur der Port, nennt der Auftrag alten und neuen Port. Es wird keine Kopie probiert und die Daten werden nicht angerührt: Die Anwendung wird kurz angehalten, und antwortet der neue Port nicht, kommt der alte zurück.
- Lesezeichen und Apps auf Telefonen oder Fernsehern, die den alten Port nutzen, brauchen den neuen. Ist die Anwendung veröffentlicht, bringt derselbe Auftrag den öffentlichen Eingang auf den neuen Stand; die Links auf den Seiten von OpsTend und die Überwachung folgen von selbst.
- Anwendungen, die diese nutzen, werden durch Schritte desselben Auftrags neu verbunden. Scheitert einer, bleibt der neue Port, der Auftrag nennt die Anwendung, und OpsTend schlägt es wieder vor.
- Ein Port, den etwas anderes auf dem Host belegt, wird abgelehnt, bevor der Auftrag entsteht. Den Port wählt nur ein Mensch, kein KI-Programm.
- Noch nicht änderbar: der öffentliche Eingang, der Anmeldedienst, die Geheimnisverwaltung, die Schwachstellendaten, KI-Engines und Anwendungen in einem Proxmox-Container oder mit eigener virtueller Maschine. Eine Anwendung mit gewähltem Port kann erst dorthin umziehen, wenn der Port zurückgesetzt ist.

## Eine Anwendung entfernen und wieder an ihre Daten kommen

Beim Entfernen bleiben die Daten einer Anwendung erhalten, wenn du sie nicht löschst: ihre
Datenordner, ihre Sicherungen, ihre Passwörter und bei einer Anwendung in einer eigenen
virtuellen Maschine diese Maschine, ausgeschaltet und ohne Start mit ihrem Server. Der Auftrag
zum Entfernen nennt, was geht und was bleibt.

Unter **Anwendungen** zeigt **Behaltene Daten**, was noch da ist, mit Rechner, Maschine und seit
wann. **Wieder installieren**, oder eine Anwendung unter demselben Namen installieren, nimmt die
Daten so auf, wie sie waren: dieselbe Version, Einstellungen und Passwörter auf demselben
Rechner. Ändern kannst du sie danach. Nur die feste Adresse darf neu sein. Ohne die Daten
beginnst du unter einem anderen Namen. **Daten löschen** entfernt sie endgültig; ob auch die
Sicherungen gehen, wird getrennt gefragt. Bleiben sie, steht die Anwendung weiter
mit ihnen in der Liste: Installiere wieder eine mit demselben Namen und spiele auf ihrer Seite
eine Sicherung zurück. Die von OpsTend erzeugten Passwörter bekommt sie wieder; ein selbst
getipptes tippst du erneut, und das Zurückspielen warnt, wenn es abweicht. Keine
Aufbewahrungsregel räumt diese Sicherungen weg, nur du.

Eine von OpsTend angelegte virtuelle Maschine, auf die keine Anwendung mehr zeigt, wird genannt,
wenn du unter ihrem Namen installierst. Wieder aufgenommen wird sie nur, wenn diese Flotte sie
angelegt hat und höchstens ein Satz alter Passwörter zu ihr gehören kann, und nur, wenn ein
Mensch das verlangt.

## Daten, die eine Wiederherstellung ohne Sichern überschrieben hat

**Ohne vorheriges Sichern wiederherstellen** (auf der Seite der Anwendung unter **Sicherungen**) sichert das Vorhandene nicht. OpsTend behält trotzdem 7 Tage lang eine Kopie davon auf dem Server, auf dem die Anwendung läuft. Der Auftrag sagt vor der Freigabe, ob dafür Platz ist; hat er die Kopie zugesagt und kann sie beim Lauf nicht anlegen, ändert er nichts. Die Seite führt die Kopien auf, mit **Zurücklegen** und **Jetzt löschen**. Sie sind in keiner Sicherung, Probekopie und keinem Umzug: Nach einem Umzug bleibt eine Kopie bis zum Ablauf der Woche auf dem alten Server. Für Anwendungen in Proxmox-Containern oder eigenen virtuellen Maschinen wird keine Kopie behalten.

Hat eine Wiederherstellung mehrere Volumes überschrieben (etwa Datenbank und Dateien), gibt es je eine Kopie; sie sind ein Eintrag auf der Seite und gehen nur zusammen zurück, sonst hätte die Anwendung einen Stand, den es nie gab. **Zurücklegen** legt einen Auftrag an, den du wie jeden anderen freigibst. Er hält die Anwendung an, behält das jetzt Vorhandene 7 Tage lang, wenn Platz ist (der Auftrag sagt, ob), legt die Kopie zurück und startet die Anwendung wieder, wenn sie lief. Startet sie nicht, sagt der Auftrag das und nennt die Kopien. Von Hand alle Kopien dieser Wiederherstellung zurücklegen, bevor du die Anwendung startest. Dasselbe von Hand: die Anwendung in OpsTend stoppen, dann auf ihrem Server, mit der Kennung der Anwendung als `APP` und dem Namen der Daten (er steht auf der Seite) als `NAME`:

```sh
sudo podman volume ls --filter label=opstend.aside=APP     # the kept copies
sudo podman ps --all --format '{{.Names}} {{.Mounts}}'      # which volume belongs where
sudo opstend volume-aside-back opstend-aside-ID opstend-APP-NAME --replace
```

Was jetzt im Volume liegt, wird ersetzt; die Kopie bleibt. Die Dateien wandern in den Benutzerbereich des Containers der Anwendung, auch wenn der sich seit der Kopie geändert hat. Danach die Anwendung in OpsTend starten.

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

Eine virtuelle Maschine auf einem Host mit libvirt braucht außerdem `qemu-img` und ein
Werkzeug, das die cloud-init-Platte erstellt (`genisoimage` oder `xorriso`). Fehlt eines,
nennen Angebot und Vorschau das Paket, das zuerst zu installieren ist.

Eine virtuelle Maschine auf libvirt liegt hinter dem Netz `default` von libvirt, das
Adressen übersetzt: Nur ihr Server erreicht sie. Der Server reicht deshalb jeden TCP-Port
der Anwendung, der für das lokale Netz oder die Öffentlichkeit gedacht ist, an die Maschine
weiter, ob die Anwendung dorthin umgezogen oder darin installiert wurde. Er lauscht auf
derselben Adresse und demselben Port wie für einen Container auf diesem Server. Diesen Port
öffnet er in firewalld oder ufw und schließt ihn wieder, wenn die Anwendung geht; eine Regel,
die schon da war, bleibt. Eigene Regeln in nftables werden nicht geändert: OpsTend nennt die
Ports, die sie annehmen müssen. Die Adresse der Maschine wird im Netz von libvirt
reserviert, und das Netz startet von selbst. UDP-Ports und eine Anwendung mit eigener Adresse
erreichen andere Rechner in einer libvirt-Maschine nicht; die Vorschau sagt es.

Die Maschine ist auch ein Knoten deiner Flotte, und hinter diesem Netz würde ihn nur ihr
Server erreichen. Deshalb leitet der Server einen Port von 47500 bis 47599 an den
Cluster-Port der Maschine weiter, und die anderen Knoten erreichen sie dort, egal welcher von
ihnen führt. Durch kommen nur die Adressen deiner Knoten: Jede andere Verbindung schließt der
Weiterleiter, und ein aktives firewalld oder ufw wird nur für diese Adressen geöffnet. Ein
Knoten, der beitritt oder geht, kommt auf die Liste oder wird gestrichen. Auch die erste
Einrichtung einer neuen Maschine läuft von ihrem Server aus, im Netz wird also kein SSH-Port
geöffnet. Der Server braucht eine Version von OpsTend, die das kann. Einen Weg, der
funktioniert, probiert die Leitung alle fünf Minuten erneut; nach drei Fehlversuchen bittet
sie den Server, ihn neu einzurichten. Solange sie nicht durchkommt, steht das auf der Seite
des Knotens.

Eine Anwendung, die in eine virtuelle Maschine von Proxmox VE umzieht, behält ihre Ports auf
diesem Server auf dieselbe Weise. Die Maschine bekommt ihre Adresse per DHCP: Vergib sie in
deinem Router fest, sonst ist die Anwendung nach einem Wechsel der Adresse nicht mehr
erreichbar.

**Die Installation in eine virtuelle Maschine auf Proxmox VE** dauert einige Minuten; die Seite
des Auftrags sagt, worauf gewartet wird, und nach drei Minuten ohne Antwort die häufigen Gründe.
Die Maschine bekommt ihre Adresse per DHCP, außer du gibst eine feste mit Präfix an; das Gateway
ist das des Servers, außer du nennst ein anderes. Eine Adresse, die schon benutzt wird oder nicht
ins Netz passt, wird abgelehnt, bevor etwas angelegt wird. Scheitert eine solche erste
Installation und bleibt nichts davon zurück, installiere einfach erneut unter demselben Namen.
OpsTend legt nie eine zweite Maschine gleichen Namens an. Hat die gescheiterte Installation eine unfertige zurückgelassen, bietet die neue Installation an, sie zuerst zu löschen: Der Auftrag nennt ihre Nummer und wartet immer auf einen Menschen.

**Einer neuen Adresse folgen.** Eine virtuelle Maschine, die OpsTend mit libvirt angelegt
hat, bekommt ihre Adresse per DHCP. Ändert sie sich, folgt die Flotte: Der Server der
Maschine muss die neue Adresse an ihrer Netzwerkkarte gesehen haben, und der Knoten muss dort
mit seinem eigenen Zertifikat antworten und unter der alten nicht mehr. Im selben Netz läuft
das von selbst, im Bereich „Neuer Adresse eines Rechners folgen“ unter Einstellungen → Automatik: Stellst du ihn auf
Fragen, wartet der Auftrag auf dich. Ein anderes Netz, mehr als ein Kandidat, wiederholte
Wechsel oder eine Adresse, die du in die Konfiguration des Knotens geschrieben hast, warten
immer auf einen Menschen, und eine Adresse, die die Flotte als etwas anderes kennt, wird nie
übernommen. Der Auftrag stellt Flotte und weitergeleitete Ports auf die neue Adresse um und
schreibt sie in die Konfigurationsdatei des Knotens. Eine Flotte aus einem Knoten folgt ihrer
eigenen Adresse nur, wenn die alte auf keiner Schnittstelle mehr liegt und genau eine andere
im selben Netz da ist. Maschinen auf Proxmox VE wird nicht gefolgt: Vergib ihre Adresse in
deinem Router fest.
Eine laufende Anwendung in der Maschine richtet derselbe Auftrag neu ein, wenn sie noch nur unter der alten Adresse lauscht; eine gestoppte musst du neu bereitstellen, bevor sie startet.
Bei einer Flotte aus einem Knoten muss die alte Adresse drei Minuten lang verschwunden und die neue da sein, auf der Karte, über die die Standardroute hinausgeht; eigene Adressen seiner Anwendungen zählen nie. Eine Adresse, die du in seine Konfiguration schreibst, wird ein Auftrag, den du freigibst.

**Die Adresse eines Knotens hat sich geändert** (zum Beispiel durch einen neuen Router). Findet ein
Knoten seine Adresse auf keiner Schnittstelle mehr, sagt er es den anderen. Gefolgt wird, wenn eine
Verbindung zur neuen Adresse mit seinem eigenen Zertifikat antwortet, die alte nicht mehr, und das
drei Minuten lang so bleibt: im selben Netz von selbst (**Neuer Adresse eines Rechners folgen**),
sonst gibst du den Auftrag frei. Mehrere Knoten sind ein Auftrag. Sind so viele umgezogen, dass
keiner mehr führt, sucht ein Knoten, der keinen anderen erreicht, sie auf dem Cluster-Port seines
eigenen privaten Netzes (höchstens /22; abschalten mit `cluster.search_moved_nodes: false`). Was die
Suche nicht findet, sagst du auf einem Rechner als root: `opstend node-address <node> <address>`.
Eine als Name geschriebene Adresse bleibt, IPv6-Adressen wird nicht gefolgt. Firewall von Proxmox VE,
Regeln deines Routers und das Webzertifikat prüfst du selbst: Dafür gibt es eigene Seiten und
Aufträge.

Anwendungen, die auf der Adresse des Rechners lauschen, werden danach neu aufgesetzt, jede durch
einen eigenen Auftrag, damit eine gescheiterte keine andere aufhält. Eine gescheiterte wird dreimal
versucht; danach stellst du sie auf ihrer Seite neu bereit. Das gilt auch für eine Flotte aus einem
Knoten. Dienste, die deine Anwendungen nutzen, der öffentliche Eingang und die Namen im Directory
folgen der neuen Adresse. Eine Adresse, die du selbst eingetippt hast (in einer Einstellung einer
Anwendung oder als Ziel einer Veröffentlichung), bleibt, wie du sie geschrieben hast.
Die Anwendungen, die der Auftrag genannt hat, laufen mit seiner Freigabe. Eine, die schon gescheitert war oder erst nach der Freigabe dazukam, bekommt einen Auftrag, der auf dich wartet.

**Ein Umzug, der abbrach, bevor seine neue virtuelle Maschine fertig war,** lässt die Anwendung an
ihrem alten Ort laufen. Der neue Leader sucht auf dem Server die Maschine, die dieser Auftrag für
diese Anwendung angelegt hat, und bietet dafür „Aufräumen“ an; gespeichert wurde dort nie etwas.
Aufräumen kommt vor dem nächsten Umzug. Antwortet der Server nicht oder ist nicht sicher, welche
Maschine es ist, nennt OpsTend die Stelle zum Nachsehen und löscht nichts.

Noch abgelehnt: ein Umzug in eine virtuelle Maschine bei einer veröffentlichten Anwendung,
einem benutzten UDP-Port oder einer Anwendung, die andere Anwendungen direkt oder als Dienst
erreichen (oder die selbst andere direkt erreicht); in eine libvirt-Maschine außerdem mit
eigener Adresse oder wo eigene Regeln in nftables den Port geschlossen halten; in eine
Maschine von Proxmox VE außerdem bei direktem Internetzugang und einem Port auf dem Host.

**Entfernen und Daten löschen** nimmt eine für die Anwendung angelegte virtuelle Maschine mit,
auch wenn die Maschine nicht mehr startet oder antwortet, sofern ihr Server bestätigt, dass es
die ist, die OpsTend für diese Anwendung angelegt hat, und die alte Kopie, die ein Umzug
zurückgelassen hat. Alles, was im Weg stehen könnte, wird vor dem ersten Löschen geprüft; ein
Auftrag, der mittendrin abgebrochen ist, lässt sich erneut starten.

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

## Wer Zugriff behält, wenn die Proxmox-Firewall an ist

**Systeme → Proxmox-Cluster → Firewall → Sicher einschalten** zeigt zuerst **Wer behält
Zugriff**: die Netze, die danach noch SSH und die Weboberfläche der Proxmox-Hosts erreichen,
jedes mit dem Grund (jemand hat sich in den letzten 30 Tagen von dort bei OpsTend oder über
SSH angemeldet, ist gerade verbunden, oder die Hosts sind darin). Jedes andere Netz ist
gesperrt. Vor der Vorschau kannst du Netze hinzufügen:

- was deine [Netzwerkquellen](../network-sources.md) kennen und noch nicht in der Liste steht,
  mit seinem Namen; ein isoliertes Netz ist als solches gekennzeichnet;
- jede Adresse und jedes Netz, das du eintippst. Netze, die ein Router an VPN-Zugänge vergibt
  (Fernzugriff vom Telefon, WireGuard-Server), kennt OpsTend nicht von selbst: Willst du von
  dort an die Hosts, tippe das Netz ein;
- eine öffentliche Adresse, nur durch Eintippen. Woher Personen kamen, wird gezeigt, bekommt
  aber nicht von selbst Zugriff.

Die Liste ist die Menge `opstend-management` (IP-Set) des Rechenzentrums. Sie bleibt auf
derselben Seite, solange die Firewall an ist: Füge dort Netze hinzu oder nimm sie heraus,
immer als Auftrag mit Vorschau. Hinein kommt dann nur, was du hinzufügst; ein Netz ohne
Zugriff, aus dem jemand kam, wird mit dem Grund vorgeschlagen. Das Netz, aus dem du gerade
arbeitest, und eines, aus dem OpsTend die Hosts erreicht, kannst du nicht herausnehmen. Ein
Knoten hat keine eigene Liste und nimmt die des Rechenzentrums. Der Schritt zeigt auch, was
die Hosts außer OpsTend anbieten und von wo es erreichbar bleibt.

Im selben Schritt wählst du, **wer bestätigt, dass die Firewall an bleibt**. In beiden Fällen
schaltet OpsTend sie ein, prüft etwa zwei Minuten lang, ob noch alles erreicht wird, und der
Host schaltet sie von selbst wieder aus, wenn niemand rechtzeitig bestätigt:

- **Du** (eingestellt, wenn du sie in der Web-App einschaltest; 10 Minuten, möglich sind 3
  bis 30): OpsTend wartet dann auf dich. Seite und Auftrag zeigen, bis wann. Öffne SSH und
  die Weboberfläche der Hosts von deinem Platz aus und drücke **Ich komme hinein**. OpsTend
  prüft noch einmal mit neuen Verbindungen und lässt die Firewall dann an. Erreicht es einen
  Host selbst nicht mehr, nimmt es sie trotz deiner Bestätigung zurück. Den Knopf kann nur
  ein in der Web-App angemeldeter Mensch drücken, kein API-Token, nicht Zorec und keine
  andere KI. Wie es ausging, bleibt unter **Systeme → Proxmox-Cluster** stehen, auch für eine
  erst später geöffnete Seite: **Die Firewall bleibt an**, **Die Firewall wurde zurückgenommen**
  (mit dem Grund aus dem Auftrag) oder, wenn der Auftrag ohne diese Angabe endete, dass OpsTend
  es nicht sagen kann. Jedes Konto sieht es, bis es dort **Gesehen** drückt, und höchstens bis
  zum nächsten Einschalten oder einer Änderung derselben Ebene.
- **OpsTend** (5 Minuten, wenn du nichts änderst): Es bestätigt nach den eigenen Prüfungen.
  Sie zeigen, dass OpsTend die Hosts noch erreicht, nicht dass du es tust.

Solange OpsTend auf dich wartet, warten auch andere Aufträge für dasselbe Proxmox-System.
Startet OpsTend dabei neu, wartet es danach weiter. Selbst bestätigen kannst du, sobald alle
Knoten eine OpsTend-Version haben, die das kennt; bis dahin nennt die Seite die fehlenden
Knoten.

Eine Änderung, die OpsTend vollständig zurückgenommen hat, endet als **Zurückgerollt** und
sagt, dass nichts mehr zu tun ist: OpsTend hat die Ebene noch einmal gelesen und sie enthält,
was sie vorher enthielt, der Timer des Hosts ist erledigt und die Knoten protokollieren wie
vorher. Ist etwas davon nicht sicher, endet der Auftrag als **Fehlgeschlagen** und bittet dich
nachzusehen.

Regeln und Listen, die ein solcher Auftrag nicht zurücknehmen konnte, weil Proxmox nicht
antwortete, musst du nicht von Hand löschen. Der Auftrag notiert, was er schreibt, bevor er es
schreibt. Sobald Proxmox wieder antwortet und die Firewall des Rechenzentrums aus ist, schlägt
OpsTend unter **Aufträge** vor: **Wegnehmen, was vom Einschalten der Firewall liegen blieb**.
Die Vorschau nennt jeden Eintrag, der wegkommt, und jeden, der bleibt, mit dem Grund (seitdem
geändert, von einer bleibenden Regel benutzt, war vorher da). Freigeben kann nur ein Mensch,
eine Firewall wird dabei nie eingeschaltet, und ein abgelehnter Vorschlag kommt nicht wieder.
Nötig ist `pve-firewall` 4.2-7 oder neuer (jedes Proxmox VE 8 und 9 hat das).
Nicht dabei: die Protokollstufe der Knoten, Regeln eines Gastes und Aufträge aus früheren
Versionen.

Über die API sind das `management` und `management_remove` einer Firewall-Änderung
sowie `confirm` (`person` oder `opstend`) mit `deadline` in Sekunden
([Referenz](../reference/api.md)).

## Lokales KI-Modell ersetzen

Welche Modelle eine Engine laden kann, steht in der Modelltabelle der laufenden
Installation (im replizierten Speicher, nicht im Release). **Einstellungen, Inference,
Modelle** zeigt sie: Herkunft (vom Release vorgeschlagen oder hinzugefügt), Größe, welches
Modell die Engine mit welchem Profil betreibt, und was heruntergeladen ist. Nach einem
OpsTend-Update kommen die Modelle des neuen Release als Vorschläge dazu. Entfernt wird
dabei nichts.

**Von Hugging Face hinzufügen**: Repository eingeben, **Nachsehen** zeigt Commit, Lizenz,
jede GGUF-Datei mit Größe, SHA-256 und Quantisierung, die MTP-Köpfe und den Speicher, den
jedes Profil auf dem Host bräuchte. Bei einem Finetune wählst du unter **Gleiche
Architektur wie** das Grundmodell. Dessen Optionen und geprüfte Chat-Vorlage werden
übernommen, die Vorlage in der Datei nie. **Vorbereiten** legt einen Auftrag an: Die
Engine legt die Dateien auf den Hub-Stand fest, lädt sie in die Quarantäne und prüft sie,
während das laufende Modell weiter antwortet. Erst danach steht das Modell in der Tabelle.

**Modell ersetzen** ist ein Auftrag mit festen Schritten, den ein Mensch freigibt und in
dem keine KI entscheidet:

1. **Vorbereiten**: Herunterladen und prüfen. Das alte Modell antwortet weiter.
2. **Umschalten**: Das alte Modell wird entladen, dann wird das neue geladen. Die KI
   pausiert etwa ein bis zwei Minuten. Zwei Modelle liegen nie gleichzeitig im
   Speicher.
3. **Standardprüfung** mit festen Schwellen: Das Modell wird angeboten, eine deutsche
   Frage hat eine bekannte Antwort, ein Tool-Aufruf ist korrekt, die JSON-Antwort ist
   gültig, und in einem Prompt von etwa 32.000 Token wird eine Tatsache aus der Mitte
   gefunden. Die Schreibgeschwindigkeit erreicht mindestens 80 % des alten Modells
   (ohne gemerkten Wert mindestens 20 Token/s), das erste Token kommt unter 3 s, und der
   Host behält mehr als 12 GiB freien Speicher.
4. **Behalten oder zurück**: Ist alles bestanden, nutzt Zorec das neue Modell, und die
   Dateien des alten werden gelöscht. Scheitert eine Prüfung, wird das alte Modell mit
   seinem vorigen Profil wieder geladen. Zorec bleibt dabei, die neuen Dateien bleiben
   zur Ansicht liegen.

**Auf fast/long umschalten** wechselt nur das Profil: **fast** (MTP-Kopf, 262.144 Token
Kontext, Standard) oder **long** (ohne MTP, bis zum Maximum des Modells, bei Qwen4
1.048.576 Token). Dabei wird nichts gelöscht, und heruntergeladen wird nur, wenn der Engine
eine Datei des Modells fehlt (dann holt der Job sie zuerst).

Die Einstellung `model` einer Engine gilt nur für die Erstinstallation. Danach lehnt
**Einstellungen ändern** einen anderen Wert ab: Das Modell wechselt nur über diesen
Auftrag.

Zorec kann denselben Auftrag vorschlagen. Fehlen Angaben, stellt er in einer Nachricht
höchstens drei Rückfragen: wofür das Modell gedacht ist, ob Tempo oder Kontext wichtiger
ist, und ob es Wünsche zu Größe oder Quantisierung gibt. Den Auftrag gibt immer ein
Mensch frei (ein Administrator), nie Zorec selbst.

## Konfiguration als Datei

`opstend apply -f cluster.yaml` beschreibt Knoten, Hosts, Proxmox, HA-Cluster und
Anwendungen, zeigt, was sich ändern würde, und wendet es an. Ein zweiter Lauf ändert
nichts. Geheimnisse kommen aus Umgebungsvariablen oder Dateien, nie aus dem YAML selbst.
Siehe [reference/apply.md](../reference/apply.md).

## API-Zugang

Lege Tokens unter **Einstellungen → API-Zugang** an und sende sie als
`Authorization: Bearer <token>`. Siehe [reference/api.md](../reference/api.md).

## KI-API-Keys für Personen

Personen in der Directory-Gruppe `ai` (oder einer Gruppe der Administratoren) erstellen
auf der Seite **Meine API-Keys** eigene Keys für die lokalen KI-Modelle der Flotte; ein
Key funktioniert wenige Minuten, nachdem seine Besitzerin oder sein Besitzer die Gruppe
verlassen hat, nicht mehr. Ein Administrator veröffentlicht den Port des Gateways für
diese Keys als `ai.example.org`, ohne Anmeldeseite. Siehe
[People's own AI API keys](../ai-keys.md).

- **Wer:** Mitglieder der Gruppe, auch über verschachtelte Gruppen, die sich über den
  Identitätsanbieter mit ihrem Directory-Konto anmelden. Lokale OpsTend-Konten bekommen
  keine Keys; die Seite sagt das.
- **Die Gruppe** legt OpsTend beim Einrichten seines Directory-Kontos an, auf älteren
  Installationen einmal per Systemauftrag „Gruppe ai im Directory anlegen“.
- **Die Rolle** ordnest du unter Einstellungen → Konten → Mit deinem Identitätsanbieter
  anmelden bei „Gruppen, die nur KI-Keys erstellen“ zu. Wer nur diese Rolle hat, sieht
  nur Meine API-Keys und Konto; API, Live-Stream, MCP und Konsolen verweigern alles
  andere, Tokens dieser Personen öffnen nichts.
- **Die Seite** zeigt einen neuen Key genau einmal (OpsTend speichert ihn nie), dazu
  erstellt, zuletzt benutzt, Anfragen heute und Widerrufen. Administratoren sehen und
  widerrufen die Keys aller Personen.
- **Widerruf:** Der Leader prüft alle Key-Besitzer mindestens alle vier Minuten im
  Directory. Wer nicht mehr berechtigt, gesperrt oder gelöscht ist, verliert sofort alle
  Keys, mit einer Zeile im Audit-Log. Änderungen über das Directory-Panel und das
  Entfernen eines OpsTend-Kontos lösen die Prüfung sofort aus. Kann das Directory länger
  als 15 Minuten nicht gefragt werden, meldet eine Störung das; die Keys bleiben so lange
  gültig.
- **Von außen** ist nur der Port des Gateways für Personen-Keys erreichbar. Er nimmt nur
  diese Keys an, bedient nur lokale Modelle (keine Abo- oder Cloud-Modelle) und begrenzt
  Anfragen pro Minute und Tokens pro Tag je Key. Die anderen Ports des Gateways lassen
  sich nicht ohne Anmeldung für alle veröffentlichen.

## Systeme per Datei anbinden

Für die meisten Aufbauten reicht die Web-App. Für Konfigurationsmanagement kannst du
stattdessen `/etc/opstend/opstend.yaml` bearbeiten (siehe `packaging/opstend.example.yaml`)
und jedes Geheimnis in eine eigene Datei unter `/etc/opstend/secrets/` mit Modus 0600
legen:

- **Proxmox:** Lege einen Benutzer `opstend@pve` und ein API-Token an; gib `PVEAuditor`
  für nur Lesen, dazu `PVEVMAdmin` für Ein- und Ausschalten, Snapshots und Klone,
  `PVEDatastoreUser` für Backups.
  Mit `PVEAuditor` (`Sys.Audit` und `VM.Audit`) liest OpsTend auch die Proxmox-Firewall,
  nur lesend, und prüft Proxmox selbst: Firewall, zweite Faktoren, API-Token und
  Sicherungsaufträge ([Sicherheit](sicherheit.md#proxmox-ve)).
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

Sicherheits-Patches für Hosts werden im Wartungsfenster installiert, oder sofort, wie es
die Einstellung für Sicherheitsupdates sagt (siehe unten). Alles andere (OpsTend, Proxmox,
Firmware) läuft als ein abgestimmter Rollout, den du unter **Updates** startest.

### Das eigene Update von OpsTend

OpsTend schlägt sein eigenes Update vor: einen Rollout über alle Knoten auf die neueste
Version, die seit einem Tag veröffentlicht ist (**Einstellungen**, **Automatisierung**, 0 bis 14
Tage). Eine Person gibt ihn frei; unter **OpsTend selbst aktualisieren** kannst du ihn im
Wartungsfenster von selbst laufen lassen. Eine neuere Version ersetzt einen Vorschlag, der
noch wartet; ein freigegebener oder laufender Rollout wird nie ersetzt oder verdoppelt.
Lehnst du eine Version ab oder scheitert ihr Rollout, kommt sie nicht wieder, erst eine
neuere. **Betrieb** sagt, wie weit die Flotte zurückliegt.

### Zurück auf eine ältere Version

`sudo sh install.sh --version <earlier>` fragt zuerst das laufende OpsTend, welche
gespeicherten Einstellungen diese Version nicht behalten würde, etwa gesperrte Pfade eines
veröffentlichten Namens, und nennt sie. Zurück geht es nur mit `--lose-newer-settings`, auch
wenn es nicht prüfen kann (OpsTend läuft auf dem Rechner nicht). Ein Update, das von selbst
zurückgeht, wird nie aufgehalten; was dabei nicht behalten wurde, steht auf **Betrieb** und
im Auftrag.

### Updates von Linux-Rechnern

OpsTend holt alle sechs Stunden die Paketlisten jedes Rechners (nach einem Fehler jede
Stunde), auch auf Rechnern, die es nur über SSH erreicht, und sieht dann nach, welche
Updates warten. Kann er es nicht sagen, weil die
Listen seit einem Tag nicht angekommen sind, der Paketmanager fehlschlägt oder ein nötiges
Programm fehlt, sagen **Systeme** und **Updates** das, statt „keine Updates“ zu zeigen.

Auf Arch hält OpsTend seine Kopie der Paketlisten in `/var/cache/opstend/checkupdates`,
wo ein Neustart sie nicht leert, und führt nie `pacman -Sy` aus, das ein halb
aktualisiertes System hinterlassen würde. Bis die erste Kopie da ist, sagt die Seite des
Rechners, dass die Listen geholt werden. In einem unprivilegierten Container funktioniert
die Download-Sandbox von pacman nicht: Die Seite des Rechners bittet, die Zeile
`DisableSandbox` in `/etc/pacman.conf` einzutragen. Ein fehlendes `fakeroot` wird
genauso gesagt.

| Distribution | Updates gefunden und installiert | Sicherheitsupdates unterschieden | Installiert von selbst (Standard) |
| --- | --- | --- | --- |
| Debian, Ubuntu | ja | ja, von apt gekennzeichnet | Sicherheitsupdates |
| AlmaLinux und andere RHEL-Verwandte, Fedora | ja | ja, von dnf gekennzeichnet | Sicherheitsupdates |
| openSUSE Leap, SUSE Linux Enterprise | ja | ja, über Sicherheitspatches (`zypper patch --category security`) | Sicherheitsupdates |
| openSUSE Tumbleweed | ja | ja, aus den Schwachstellendaten von OpsTend | Sicherheitsupdates; alle Updates, solange diese Daten fehlen |
| Alpine | ja | ja, aus den Schwachstellendaten von OpsTend | Sicherheitsupdates; alle Updates, solange diese Daten fehlen |
| Arch (braucht `pacman-contrib` und `fakeroot`; der Installer bringt sie mit) | ja | ja, aus dem Arch Linux Security Tracker | nichts; starte Updates unter **Updates** |
| Arch Linux ARM | ja | ja für Pakete, die auch Arch Linux baut (aus dem Arch-Linux-Security-Tracker); nicht für seine eigenen Pakete | nichts; starte Updates unter **Updates** |

**Debian, Ubuntu und Proxmox VE** installieren mit `apt-get full-upgrade`, wie Proxmox VE
es verlangt. Ein einfaches `apt-get upgrade` hält jedes Update zurück, das ein neues Paket
braucht (einen neuen Kernel, eine neue Abhängigkeit von `pve-manager`), und lässt den
Rechner halb aktualisiert zurück; diese Updates werden ebenfalls aufgeführt und
installiert, neue Pakete, die sie mitbringen, erscheinen als *neu*. Ein solches Update
kann auch Pakete entfernen: **Updates** nennt sie, die Vorschau des Auftrags führt sie auf,
und nur eine bei OpsTend angemeldete Person kann ihn freigeben, nie die Regeln der
Automatisierung. Würde apt ein Paket entfernen, das nicht freigegeben wurde, hält das
Update an, bevor es etwas ändert; ohne freigegebene Entfernungen darf apt selbst nichts
entfernen.

Jeder Rechner lässt sich auf seiner Seite anders einstellen (**Systeme → der Rechner →
Updates**): *automatisch* (der Standard oben), *Sicherheitsupdates*, *alle Updates* oder
*nur wenn ich sie starte*. Was ein Rechner von selbst installiert, läuft im
Wartungsfenster und folgt den Regeln der Automatisierung (Notschalter, Budgets).

**Wo der Paketmanager Sicherheitsupdates nicht kennzeichnet** (Alpine, openSUSE
Tumbleweed, Arch), vergleicht OpsTend jedes wartende Update mit den Befunden seines
Sicherheits-Scans: Ein Update behebt eine Sicherheitslücke, wenn eine bekannte
Schwachstelle der installierten Version in der Version behoben ist, die das Update
bringt. Die Meldungen von Alpine nennen das Quellpaket (`openssl` für `libssl3`), also
zählen auch die daraus gebauten Pakete. Im Modus *Sicherheitsupdates* installiert
OpsTend genau diese Pakete (`apk upgrade <packages>`, `zypper update <packages>`).
**Arch** kennt nur vollständige Upgrades: Behebt ein wartendes Update eine
Sicherheitslücke, aktualisiert OpsTend alles (`pacman -Syu`), sonst wartet es; der
Auftrag sagt das, bevor er läuft.

Wenn dieser Vergleich nicht möglich ist – die Pakete wurden nie verglichen, der letzte
Scan des Rechners wurde nicht fertig, sein Ergebnis ist älter als ein Tag oder die
Schwachstellendaten waren nicht erreichbar –, sagt die Seite des Rechners warum, und
nichts wird als Sicherheitsupdate installiert. Auf *automatisch* installieren Alpine und
openSUSE Tumbleweed dann alle Updates, wie bevor OpsTend Sicherheitsupdates unterscheiden
konnte; bewusst gewählt, installiert *Sicherheitsupdates* nichts, bis die Daten wieder
da sind.

Unter openSUSE und Alpine hieß *automatisch* bis OpsTend 1.0.0 alle Updates; jetzt heißt
es **Sicherheitsupdates**, wo OpsTend sie unterscheiden kann. Rechner, deren Modus auf
ihrer Seite gewählt wurde, behalten ihn. Wer weiter alles installieren will, wählt *alle
Updates* auf der Seite des Rechners. Arch bleibt auf *automatisch* bei *nur wenn ich sie
starte*, weil ein Sicherheitsupdate dort weiterhin jedes andere Update mitbringt.

Welche **bekannten Schwachstellen** die installierten Pakete haben, beantwortet der
Sicherheits-Scan (siehe [Schwachstellendaten](schwachstellendaten.md)): für Debian,
Ubuntu, Alpine, AlmaLinux, Rocky Linux, Red Hat Enterprise Linux, SUSE, openSUSE und,
über seinen eigenen Tracker, Arch Linux. Für **Fedora**
veröffentlicht niemand Daten, die sich Paket für Paket prüfen lassen; diese Rechner
bekommen ihre Updates, und die Seite Sicherheit zeigt sie als nicht geprüft.

Auf **Arch Linux ARM** erscheinen die Pakete, die nur es baut (die Kernel namens linux-aarch64 und ähnliche, die Boot-Dateien der Boards, seine eigenen Repositories alarm und aur und alles ohne Repository), als Hinweis auf der Seite Sicherheit: *Pakete, die keine Schwachstellendaten abdecken*. Ihre Updates gelten nie als Sicherheitsupdates; der Rest des Rechners wird wie bei Arch Linux eingestuft. Die übrigen Pakete werden wie bei Arch Linux mit dem Security Tracker verglichen, denn Arch Linux ARM baut von den meisten dieselbe Version.

### Der Weg zurück eines Updates

Bevor OpsTend die Updates eines Rechners installiert, legt es einen Weg zurück an, wo es
einen gibt, und die Vorschau des Auftrags zeigt ihn:

| Der Rechner | Weg zurück | Zurückgehen |
| --- | --- | --- |
| eine VM oder ein Container auf einem Proxmox VE, das OpsTend verwaltet (erkannt an seinen Netzwerkkarten) | ein Proxmox-Snapshot des Gasts, `opstend-update-<job>` | setzt den Gast auf den Snapshot zurück und startet ihn |
| openSUSE oder SUSE Linux Enterprise mit einem von snapper verwalteten btrfs-Root (ihr Standard) | ein snapper-Snapshot vorher und nachher, beschrieben als „OpsTend update“ | `snapper rollback` und ein Neustart |
| Ubuntu 24.04 mit freigegebenem ZFSBootMenu-Layout | eine Kopie des Systemstands vor dem Update | Kopie für den nächsten Start auswählen und neu starten |
| andere Hosts | keiner | keins: Die Vorschau sagt „Kein Weg zurück auf diesem Host: …“, bevor jemand freigibt |

Wo ein Speicher von Proxmox jede Festplatte als Datei ablegt (Verzeichnis, NFS oder CIFS), legt
OpsTend die Festplatten seiner virtuellen Maschinen im Format `qcow2` an, das Snapshots erlaubt.
Maschinen, die es dort früher angelegt hat, haben `raw`-Festplatten und keinen Weg zurück; sie
werden nicht umgewandelt.

Auf das Update folgt eine Prüfung: Verlangt das Update einen Neustart, startet der
Rechner neu (außer dann blieben zu wenige Controller übrig, oder das Update lief sofort
außerhalb des Wartungsfensters und die [Einstellung](#wann-sicherheitsupdates-installiert-werden)
ist nicht *Sofort installieren*; dann wird der Neustart später vorgeschlagen); sein Agent muss antworten und sein OpsTend-Knoten, falls vorhanden,
innerhalb von 15 Minuten wieder gesund sein; und kein Dienst darf fehlgeschlagen sein,
der vorher nicht fehlschlug (auf Rechnern mit systemd), und jeder Podman-Container, der
nicht von OpsTend ist, mit dem Rechner startet (`--restart=always`) und vorher lief, muss
wieder laufen. Schlägt der Paketmanager oder die
Prüfung fehl, geht OpsTend zurück. Hat sich das Update bewährt, werden die Snapshots
früherer Updates entfernt; der neueste bleibt als Weg zurück, bis sich das nächste
Update bewährt hat.

Läuft ein OpsTend-Knoten auf einem Proxmox-Gast, würde das Zurückgehen zu seinem Snapshot
auch seine Kopie dessen zurückdrehen, was der Cluster entschieden hat. Deshalb vor dem
Snapshot:

- **Seine Stimme wird verliehen.** Der Knoten stimmt nicht mehr ab; ein anderer Knoten,
  der abstimmen darf, nimmt seinen Platz ein, wo es einen gibt, sonst entscheiden die
  anderen Controller allein, bis er zurück ist. Führt er den Cluster, übernimmt ein
  anderer Controller die Führung und führt den Auftrag weiter. Der Snapshot wird erst
  angelegt, wenn der Knoten die Entscheidung hält, dass er nicht mehr abstimmt. Nach dem
  Zurückgehen holt er von den anderen auf wie jeder Knoten ohne Stimme und bekommt seine
  Stimme zurück, sobald er gesund ist. Ein Cluster mit einem einzigen Controller gibt
  dessen Stimme und die Führung an einen anderen Knoten, der abstimmen darf; ohne einen
  solchen hat der Rechner keinen Weg zurück, und die Vorschau sagt warum.
- **Seine Anwendungen halten an.** OpsTend hält die Anwendungen auf dem Rechner an und
  entfernt ihre Container (ihre Daten bleiben), damit das Zurückgehen nichts verliert,
  was sie geschrieben haben. Sie starten nach der Prüfung wieder oder nach dem
  Zurückgehen. Die Vorschau nennt sie und die erwartete Haltezeit: so lange wie beim
  letzten Update des Rechners oder etwa zehn Minuten, länger, wenn der Rechner neu
  starten muss. Laufen dort andere Anwendungen als beim Vorbereiten des Updates, wird
  nichts verändert.

Der Snapshot, der bleibt, sagt in seiner Beschreibung, den Knoten in OpsTend als
Controller auszuschließen, bevor man von Hand zu ihm zurückgeht. snapper lässt `/var`
und damit die Daten von OpsTend in Ruhe; dort wird nichts verliehen oder angehalten.
Kann kein Snapshot angelegt werden, wird nichts verändert, der Auftrag sagt
warum, und eine Woche lang laufen die nächsten Updates des Rechners ohne Weg zurück, wie
ihre Vorschau sagt.

Kommt ein Rechner nach dem Zurückgehen auf seinen snapper-Snapshot nicht wieder, wähle
diesen Snapshot in seinem Bootmenü. Innerhalb eines Rollouts behält ein Rechner, dessen
Update sich bewährt hat, es, wenn ein späterer Rechner fehlschlägt; der Auftrag sagt,
dass das dort Installierte bleibt.

#### ZFSBootMenu auf Ubuntu 24.04

Richte den Rechner nach der [Ubuntu-Anleitung für ZFSBootMenu](https://docs.zfsbootmenu.org/en/v3.1.x/guides/ubuntu/uefi.html) ein.
Das laufende System muss auf einem Datensatz namens `POOL/ROOT/NAME` mit
`mountpoint=/` und `canmount=noauto` liegen. ZFSBootMenu muss standardmäßig
das `bootfs` des Pools starten. Belasse `/boot`, das Betriebssystem und
`/var/lib/dpkg` in diesem Datensatz. Lege `/etc/opstend`, `/opt/opstend`, das
konfigurierte OpsTend-Datenverzeichnis, `/var/lib/containers` und
`/var/lib/opstend-backups` auf eingehängte, persistente Datensätze desselben Pools
außerhalb von `POOL/ROOT`. Speichere auch andere Anwendungsdaten und eigene
Speicherpfade auf persistenten Datensätzen. Prüfe an der Konsole, ob der Rechner
eine andere Startumgebung starten kann, bevor du den Rollback aktivierst.

Aktiviere das Layout als root mit `zfs set org.opstend:rollback=zfsbootmenu POOL`.
Die nächste Inventarabfrage prüft das Layout. In der Auftragsvorschau siehst du,
ob eine Kopie erstellt wird. Bei einem Fehler wählt der erreichbare Agent die
gesicherte Umgebung aus und OpsTend prüft den Start. Bleibt der Agent unerreichbar
oder wird der Neustart abgelehnt, wähle die im Auftrag genannte Umgebung in
ZFSBootMenu. Der Auftrag behält die frühere Umgebung bis zum nächsten erfolgreichen
Update. Aktive Umgebungen und Snapshots mit abhängigen Datensätzen bleiben erhalten.
Der Rollback lief auf einer Ubuntu-Lab-VM. Der Test auf physischer Hardware und
die unbeaufsichtigte Wiederherstellung eines nicht startenden Hosts stehen aus.

### Wann Sicherheitsupdates installiert werden

Unter **Einstellungen → Automatisierung → Sicherheitsupdates** wählst du, wann
Sicherheitsupdates installiert werden: die von Linux-Rechnern und Updates von
Anwendungen, die eine Sicherheitsmeldung beheben
([Anwendungs-Updates](anwendungs-updates.md#versionshinweise-und-sicherheitsmeldungen)).

| Einstellung | Läuft sofort | Wartet auf das Wartungsfenster |
| --- | --- | --- |
| *Sofort installieren* | jedes Sicherheitsupdate | nichts |
| *Nachweislich ausgenutzte sofort, der Rest im Fenster* (Standard) | Korrekturen von Schwachstellen auf der Liste nachweislich ausgenutzter Schwachstellen (KEV) und die ab der Schwelle | der Rest |
| *Alle im Fenster* | nichts | jedes Sicherheitsupdate, auch Korrekturen nachweislich ausgenutzter Schwachstellen |

Die **Schwelle** gehört zum Standard und ist aus, bis du sie setzt: Sofort laufen dann
auch Updates, die eine Schwachstelle von mindestens *kritischem* (oder *hohem*)
Schweregrad beheben oder deren EPSS-Wahrscheinlichkeit, bald ausgenutzt zu werden,
mindestens den gewählten Wert erreicht (zum Beispiel 10 %). Auf einem Rechner zählen nur
Schwachstellen, für die eine Korrektur veröffentlicht ist. Eine Richtlinie, die gespeichert
wurde, bevor es die Einstellung gab, behält den Standard.

*Alle im Fenster* lässt eine Schwachstelle, die Angreifer schon nutzen, bis zum Fenster
offen, bei einem wöchentlichen Fenster bis zu sieben Tage; die App sagt das dort, wo du es
wählst, und der Auftrag in seinem Grund. Schutz berührt es nicht: Eine Anwendung, die das
Internet erreicht und eine nachweislich ausgenutzte Schwachstelle hat, verliert ihren
öffentlichen Zugang trotzdem sofort oder wird sofort abgeschottet.

Die Einstellung ändert nur, **wann** ein Update läuft, nie **ob**. Die Stufe der
Automatisierung für den Bereich gilt weiter (bei *Vorschlagen* gibt eine Person frei;
Auftrag und Nachricht sagen, dass es dringend ist und warum), ebenso Budgets,
Abkühlzeiten und der Notschalter. Eine neuere Hauptversion einer Anwendung installiert sich
nie von selbst. Jeder Auftrag nennt die Regel in seinem Grund, zum Beispiel *Läuft jetzt:
behebt CVE-… (wird nachweislich ausgenutzt)*, *Läuft jetzt: behebt eine kritische
Schwachstelle, CVE-… (deine Einstellung)* oder *Wartet auf das Fenster am So. 03:00 (deine
Einstellung: alle im Fenster)*. Ein Auftrag, der schon wartet, folgt einer geänderten
Einstellung bei der nächsten Runde der Selbstverwaltung.

### Einen Rechner neu starten

Wirkt ein installiertes Update erst nach einem Neustart (apt auf Ubuntu und Proxmox VE,
dnf, zypper sagen das; auf Debian ein Kernel, der seit dem Start installiert wurde),
schlägt OpsTend vor, den Rechner neu zu starten; standardmäßig gibt eine Person das frei.
Ein Neustart lässt sich auch auf der Seite des Rechners starten. Er ist fertig, wenn der
Rechner einen neuen Start meldet und sein OpsTend-Knoten sich seitdem wieder gemeldet hat.
OpsTend lehnt schon in der Vorschau einen Neustart ab, nach dem zu wenige Controller zum
Entscheiden übrig wären. Ein Controller darf sich selbst neu starten: Ein anderer führt
den Auftrag weiter und wartet, ohne ihn zweimal neu zu starten.

Während er wartet, sagt der Auftrag, bis wann. Ist der Rechner dann nicht zurück (15 Minuten
nach dem Neustart, auch wenn inzwischen ein anderer Controller den Auftrag übernommen hat),
sagt der Auftrag, was er gesehen hat: Der Rechner antwortet nicht, er läuft noch mit
demselben Start, oder sein OpsTend-Knoten hat sich nicht wieder gemeldet, und wo du
nachsehen kannst.

Ein Proxmox-Server, auf dem OpsTend läuft, ist ein Rechner, ob du ihn unter seinem eigenen
Namen oder als Proxmox-Knoten wählst: Das OpsTend dort startet ihn neu und lehnt ab,
solange Pakete installiert werden. Antwortet dieses OpsTend nicht oder gibt es keines,
startet Proxmox den Server neu, und die Vorschau sagt, dass laufende Installationen nicht
geprüft werden können.

Controller können als virtuelle Maschinen oder Container auf dem Server laufen, den du neu
startest. Fällt damit die Mehrheit, nennt die Vorschau sie und sagt, dass OpsTend nichts
ändern kann, bis sie wieder da sind, und der Neustart wartet immer auf eine Person, auch
wo Neustarts automatisch freigegeben werden.

Ausschalten, Neustarten, Anhalten, Zurückrollen auf einen Snapshot oder das Verschieben
eines Containers (das ihn anhält) wird wie ein Neustart abgelehnt, wenn darin ein
Controller läuft und zu wenige zum Entscheiden übrig wären.

Ohne Weg zurück startet ein Update den Rechner nie selbst neu; der Neustart ist ein
eigener Auftrag und wartet auf das Wartungsfenster. Mit einem Weg zurück startet die
Prüfung nach dem Update den Rechner neu, wenn das Update im Fenster läuft oder eine Person
es gestartet hat. Ein Update, das sofort außerhalb des Fensters läuft (siehe
[wann Sicherheitsupdates installiert werden](#wann-sicherheitsupdates-installiert-werden)),
startet den Rechner nur bei *Sofort installieren* gleich neu, und nur, wenn genug
Controller zum Entscheiden bleiben: in seiner Prüfung oder, nach einem Update ohne Weg
zurück, als eigener Neustart. Sonst wartet der Neustart auf das Fenster, und der Grund
sagt das. Die Vorschau eines Sicherheitsupdates sagt, was davon gilt.

Unter Ubuntu und Debian sagt OpsTend `needrestart`, es nicht mitten in einem Update neu zu starten
(`/etc/needrestart/conf.d/opstend.conf`); aktualisierte Systembibliotheken erreichen
OpsTend bei seinem nächsten Neustart.

Ubuntu 26.04 sperrt `who` mit einem AppArmor-Profil ein, das ihm das Lesen der
Benutzerdatenbank verbietet. Ubuntus Anmeldemeldung und `needrestart` rufen `who` auf,
also hinterließ jede SSH-Anmeldung und jede Paketinstallation Verweigerungen im
Kernel-Log. Der Agent von OpsTend ergänzt die eine fehlende Leseregel
(`include <abstractions/nameservice-strict>`) in `/etc/apparmor.d/local/who`, dem Ort, den
AppArmor für Ergänzungen vorsieht, und lädt das Profil neu. Das Profil bleibt in Kraft;
ein Profil, das es schon erlaubt, bleibt unberührt.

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

**Hauptversionen.** Eine Installation aktualisiert sich nur innerhalb ihrer eigenen
Hauptversion: Eine 1.x-Installation nimmt 1.x-Ausgaben, egal wie viele spätere es gibt. Eine
neue Hauptversion wird einmal auf der Seite „Updates“ gemeldet, mit Link zu ihren Notizen,
und nie als Update vorgeschlagen. Wer sie trotzdem will, nennt sie: `sudo opstend
self-update --version 2.0.0`. Der Befehl für einen neuen Knoten installiert die Version, die
auf der Flotte läuft; `install.sh` aus einer 1.x-Ausgabe installiert ohne `--version` das
neueste 1.x.

Ein Rollout aktualisiert einen Controller nach dem anderen: Knoten ohne Stimme zuerst,
den führenden Knoten zuletzt. Auf jedem Knoten

1. prüft OpsTend die Sigstore-Signatur der Version gegen den Release-Workflow von OpsTend
   und das Paket gegen die signierte Prüfsumme;
2. installiert es neben der laufenden Version, kündigt den Neustart fünf Minuten vorher
   an (siehe unten), schaltet um und startet neu. Die Web-App verbindet sich von selbst
   wieder, und niemand wird abgemeldet: Sitzungen überstehen den Neustart;
3. wartet, bis die neue Version antwortet, sonst schaltet es zurück;
4. startet den Host-Agenten neu und meldet, wie es gelaufen ist.

Der Rollout wartet, bis jeder Knoten die neue Version meldet. Lässt sich einer nicht
aktualisieren, hält er an und zeigt den Grund; dieser Knoten läuft mit der alten Version.
Startet der führende Knoten neu, führt der neue Leader den Rollout weiter. Auf einem
Knoten selbst tut `sudo opstend self-update` dasselbe, und
`journalctl -u opstend-self-update` zeigt, was ein Update aus der App getan hat.

**Die fünf Minuten vor einem Neustart.** Die Web-App zeigt allen, die an diesem Knoten
angemeldet sind, „OpsTend wird in 4 Min. 59 Sek. auf … aktualisiert“, und Zorec weiß
davon. Währenddessen startet der führende Knoten keinen Auftrag, den ein Neustart
unterbrechen würde; solche sagen das und starten danach. Aufträge, die bei Ablauf der
Zeit noch laufen, dürfen zuerst fertig werden, bis zu 30 Minuten lang, und die Web-App
sagt, bis wann; der Auftrag des Rollouts nennt sie. Läuft dann noch einer, startet
OpsTend nicht neu: Der Knoten bleibt auf seiner Version, der Rollout hält dort an und
sagt, welche Aufträge im Weg waren, und die wartenden Aufträge starten. Starte das Update
noch einmal, wenn sie fertig sind. Ein Auftrag, der nach einem Neustart von selbst
weitermacht (wie das Update einer Maschine), hält nichts auf. Die Vorschau eines Updates
nennt die Aufträge, die schon im Weg sind. Nur für Tests verkürzt
`updates.announce_seconds` in `/etc/opstend/opstend.yaml` die Ankündigung (mindestens 10
Sekunden); überall sonst bleibt es bei 300.

**Ein Knoten, der nicht führt,** wartet genauso und genauso lange auf Kopien, an denen
er beteiligt ist: ein Backup, das er speichert, oder Daten, die ein anderer Knoten für
den Test eines Updates bei ihm holt. Der Auftrag des Rollouts nennt auch sie, sobald der
führende Knoten diese oder eine spätere Version von OpsTend hat.

**Die Hilfscontainer von OpsTend ändern sich im Wartungsfenster.** Die
Port-Weiterleitungen, die OpsTend neben Anwendungen betreibt, werden jede Minute auf
ihren Zustand geprüft. Startet nach einem Update ihr Agent, gibt eine Maschine mit
Podman 5.3 oder neuer Weiterleitungen früherer Versionen dieses Intervall direkt. Ältere
Podman-Versionen können das nicht: OpsTend legt diese Weiterleitungen dann neu an, als
Auftrag im nächsten Wartungsfenster (Automatisierungsbereich *Hilfscontainer von OpsTend
pflegen*; standardmäßig läuft er dort von selbst). Jeder Port ist dabei kurz weg. Solche
Änderungen geschehen nie unbemerkt beim Start eines Agenten.

**Versionen bis 0.21 konnten sich nicht aus der App aktualisieren.** Aktualisiere jeden
Knoten einmal, indem du den Installer erneut ausführst (siehe [Installieren](#installieren)).

### Ein Dienst, der nicht starten kann

systemd und OpenRC starten den Dienst fünf Sekunden nach einem gescheiterten Start neu und
geben nie auf. Nach zehn Fehlstarts in Folge (etwa 90 Sekunden, so lange wartet ein Update
auf eine Antwort) wartet der Dienst, bevor er endet: 10, 20, 40, 80, 160, dann 300
Sekunden. Das Protokoll sagt, warum und wann der nächste Versuch kommt; systemd nennt den
Dienst währenddessen aktiv. Startest du ihn neu oder tut es ein Update, startet er sofort,
und eine neue Version zählt von vorn. Fehler beim Import und ein durch ein Signal beendeter
Prozess werden weiter alle fünf Sekunden neu versucht.

## Ob eine Anwendung von außerhalb ihres Rechners erreicht wird

Ein Rechner fragt seine eigenen Ports an seiner eigenen Firewall vorbei, das sagt also
nichts. Deshalb öffnet ein anderer verwalteter Rechner mit einem Anschluss im selben Netz
eine Verbindung zu jedem veröffentlichten Port einer laufenden Anwendung: einer, der
geantwortet hat, wird nach etwa fünf Minuten erneut gefragt, einer ohne Antwort bei jeder
Prüfrunde (30 Sekunden). Ein Rechner fragt; ein zweiter kommt dazu, sobald der erste keine
Antwort bekommt. Nach drei Runden ohne Antwort zeigt die Anwendung eine Warnung, die
die Adresse und den fragenden Rechner nennt; antwortet kein veröffentlichter Port eines
Rechners, ist das eine Meldung für den Rechner. Dafür wird nichts neu gestartet oder
geändert: prüfe die Firewall dieses Rechners und das Netz dazwischen.

Eine Anwendung in einem eigenen Container oder einer eigenen virtuellen Maschine wird dort
gefragt, wo ihre Ports angeboten werden: am Server, der sie durchreicht, sonst an der
eigenen Adresse der Maschine, wo auch der Server fragen darf, auf dem sie läuft. Er erreicht
die Maschine ohne dein Netz dazwischen, und die Diagnose sagt das, wenn sonst niemand
gefragt hat. Wo ein Weiterleiter den Port durchreicht (vor einem eigenen Container oder
einer eigenen Maschine und bei Anwendungen ohne vollen Ausgang), antwortet der
Weiterleiter: Die Diagnose sagt, dass von außen nicht zu sehen war, was dahinter ist.

**Nicht** geprüft wird, und die Diagnose einer Anwendung sagt das:

- eine Flotte mit einem Rechner oder ein Rechner, mit dem kein anderer ein Netz teilt;
- Ports, die nur bestimmte Adressen oder Netze öffnen dürfen, wenn der fragende Rechner
  nicht dazugehört;
- UDP-Ports;
- eine virtuelle Maschine mit eigener Adresse, vor der eine Firewall der Virtualisierung
  stehen kann, und Sandboxen;
- der Weg aus dem Internet herein: der fragende Rechner ist im selben Netz.

## Ob aus den Anwendungen etwas hinauskommt

Jeder Rechner sieht auch nach, ob das, was seine Anwendungen senden, ihn verlassen kann:
leitet sein Kern Pakete weiter (`ip_forward` und die Weiterleitung der Brücken der
Anwendungen), gibt es eine Standardroute, und erreichen seine ausgehenden Proxys noch
etwas. Dafür wird nichts nach außen gesendet. Gemeldet wird nur, was zehn Minuten so
bleibt, ein Neustart des Routers oder ein kurzer Ausfall meldet also nichts, und zwar als
eine Meldung für den Rechner. Die Proxys zählen nur für Anwendungen mit Erlaubnisliste und
nur bei Fehlschlägen zu mehreren Zielen ohne einen Erfolg dazwischen. Rechner ohne eigenen
OpsTend-Knoten werden nicht angesehen.

## Fehlersuche

| Anzeichen | Sieh nach |
| --- | --- |
| Eine Anwendung startet nicht: Der Bereich der Benutzer-IDs ist zu klein | die Installation einer Anwendung auf diesem Rechner bietet an, die Zeile `containers` in `/etc/subuid` und `/etc/subgid` zu vergrößern; die Vorschau nennt den alten und den neuen Bereich. Der Bereich behält seine erste ID, bleibt außerhalb aller anderen Zeilen beider Dateien und der IDs von Konten, und laufende Container behalten ihre IDs. Wo das nicht gefahrlos möglich ist (mehrere Zeilen, kein Platz, eine unlesbare Datei), wird nichts angeboten: dann von Hand vergrößern |
| Web-App nicht erreichbar | `systemctl status opstend`, `journalctl -u opstend` |
| Aktionen schlagen mit "not allowed through the agent" fehl | der Befehl steht nicht auf der Erlaubnisliste – so gewollt |
| Knoten bleibt „verdächtig“ | erreicht der Knoten den Cluster-Port des Leaders (47471/tcp, gegenseitiges TLS)? |
| Kein Leader, oder „zu viele Controller sind nicht erreichbar“ | eine Mehrheit der Controller muss laufen; sind sie endgültig weg, siehe [Wiederherstellung nach einem Ausfall](wiederherstellung.md) |
