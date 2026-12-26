# Schwachstellendaten

[English](../vulnerability-data.md) · **Deutsch** · [Français](../fr/donnees-de-vulnerabilites.md) · [Italiano](../it/dati-di-vulnerabilita.md) · [Español](../es/datos-de-vulnerabilidades.md)

Der Sicherheitsscan muss wissen, welche Pakete und Images bekannte Schwachstellen haben,
und die Versionskarte einer Anwendung, welche Sicherheitsmeldungen ihre eigene Software
hat. Woher dieses Wissen kommt, ist ein eigener Systemdienst, **Schwachstellendaten**,
unter **Anwendungen → Systemdienste**. Ihn füllt der
[Schwachstellendienst](https://github.com/grethel-labs/advisories), und sonst nichts:

| | Was antwortet | Was dein Netz verlässt |
| --- | --- | --- |
| **Von OpsTend betrieben** (Standard) | der Dienst, als Anwendung auf einem deiner Hosts | nichts aus dem Scan; der Dienst lädt seine Daten herunter |
| **Eigener** | so ein Dienst, der anderswo läuft, unter einer Adresse, die du angibst | nichts aus dem Scan, wenn der Dienst in deinem Netz liegt |

OpsTend hat keine eigene Abfrage: Es fragt weder osv.dev noch den KEV-Katalog der CISA,
EPSS oder die Sicherheitsmeldungen von GitHub selbst. Ohne den Dienst gibt es keine
Schwachstellendaten, und OpsTend sagt das überall (siehe [Ohne Daten](#ohne-daten)).

Ändern dürfen das Administratoren. Jede Änderung wird ins Audit-Log geschrieben.

## Eine neue Installation

OpsTend richtet den Dienst selbst ein, als Systemdienst: ohne einen Schritt für einen
Menschen. Der Auftrag ist der unter [Von OpsTend betrieben](#von-opstend-betrieben)
beschriebene; die Selbstverwaltung erstellt ihn in ihren ersten Minuten, im Bereich
**Systemdienste einrichten und reparieren** (Einstellungen → Automatisierung):

- mit **Ausgewogen** und **Volle Automatisierung** läuft er sofort;
- mit **Vorsichtig** wartet er auf eine Freigabe. Die Seite Automatisierung und
  **Anwendungen → Systemdienste** zeigen ihn mit **Ansehen und freigeben**.

OpsTend wählt den Host: einen Linux-Host mit Podman und Platz für den Dienst (siehe
[Ressourcen](#ressourcen)), einen zu Hause vor einem auswärts, nie den Host des
öffentlichen Zugangs, und unter diesen den mit dem meisten Platz. Passt kein Host, wird
nichts installiert, und der Platz sagt, warum und was der Dienst braucht.

Bis das erste Laden fertig ist, sagt der Platz *Schwachstellendaten nicht verfügbar seit
…* mit dem Grund *Der Schwachstellendienst wird eingerichtet*.

## Eine Installation mit der eingebauten Abfrage

Frühere Versionen von OpsTend fragten osv.dev, den KEV-Katalog der CISA und EPSS direkt,
wenn kein Dienst eingerichtet war, und wichen darauf aus, solange ein Dienst nicht
antwortete. Diese Abfrage ist entfernt. Nach dem Update:

- bleiben die Befunde, die mit ihr gefunden wurden, wie sie sind; nichts gilt als behoben,
  weil sie fehlt;
- sagen der Platz, die Seite Sicherheit und Zorec *Schwachstellendaten nicht verfügbar
  seit …* (dem Zeitpunkt des Updates), *die gezeigten Befunde stammen aus der früheren
  eingebauten Abfrage von OpsTend* und was als Nächstes geschieht;
- bereitet OpsTend den Auftrag **Schwachstellendaten auf den Dienst advisories
  umstellen** vor. Er wartet immer auf eine Freigabe, egal was die Automatisierung sagt:
  Er zeigt jeden Schritt, bevor er läuft, prüft den Dienst mit einer echten Frage, bevor
  der Scan ihn nutzt, und geht zurück, wenn ein Schritt fehlschlägt. **Dienst beenden und
  entfernen** macht ihn später rückgängig.
- Wird der Auftrag abgelehnt, bietet OpsTend ihn nicht von selbst erneut an; **OpsTend
  den Dienst betreiben lassen** auf dem Platz bereitet ihn wieder vor. Schlägt er fehl,
  wird er erneut zur Freigabe angeboten, mit dem Grund im fehlgeschlagenen Auftrag.

Ein Dienst, den du verbunden hattest (dein eigener oder einer, den OpsTend betrieb),
bleibt in Gebrauch; nur die Option *Solange der Dienst nicht antwortet, die öffentlichen
Dienste direkt fragen* entfällt.

## Von OpsTend betrieben

**OpsTend den Dienst betreiben lassen** (oder die Selbstverwaltung, siehe oben) bereitet
einen Auftrag vor:

1. Die Anwendung *Advisories* wird auf dem gewählten Host angelegt, mit einem Schlüssel,
   den OpsTend erzeugt und sofort versiegelt, und der Adresse des Hosts in ihrer
   Einstellung `names`;
2. sie wird bereitgestellt wie jede Anwendung: versiegelt, gesichert (ohne ihre Daten,
   siehe unten), aktualisiert nach den Regeln ihres Adapters;
3. OpsTend liest die Adresse und die Zertifizierungsstelle aus der Anwendung selbst (ihre
   Aktion `connection`, ausgeführt über die Container-Laufzeit des Hosts, nicht über das
   Netz). Ab dann vertraut es für den Dienst nur dieser Stelle;
4. OpsTend wartet, bis der Dienst seine Daten zum ersten Mal geladen hat; der Auftrag und
   die Karte sagen, wie weit er ist. Bis dahin nutzt der Scan, was er vorher genutzt hat,
   oder sagt, dass er keine Daten hat;
5. OpsTend stellt dem Dienst eine echte Frage, und nur wenn die Antwort stimmt, nutzt der
   Scan ihn.

**Dienst beenden und entfernen** ist ebenfalls ein Auftrag: Zuerst hört der Scan auf, ihn
zu nutzen, dann werden die Anwendung und die Daten, die sie heruntergeladen hat,
entfernt. Ab dann gibt es keine Schwachstellendaten, bis du den Dienst wieder einrichtest
oder deinen eigenen verbindest; OpsTend richtet ihn nicht von selbst wieder ein, nachdem
ein Mensch ihn entfernt hat.

Die Anwendung darf `storage.googleapis.com` (die OSV-Archive), `www.cisa.gov`,
`epss.empiricalsecurity.com` und, in einem Adapter, der die Fragen zu Repositories
beantwortet, für die Sicherheitsmeldungen der Anwendungen `api.osv.dev` und
`api.github.com` erreichen, sonst nichts. Ihre Daten lassen sich
erneut herunterladen, sie gehören deshalb nicht zu den Backups.

### Repariert und umgezogen wie jede Anwendung

Der Dienst ist eine Anwendung wie jede andere: OpsTend startet ihn neu, wenn er ausfällt,
und zieht ihn auf einen anderen Host um, wenn sein Host fehlt. Eine Wiederherstellung
braucht keine Schwachstellendaten. Antwortet der Dienst nach einem Umzug unter einer
neuen Adresse, nennt sein Zertifikat diese Adresse noch nicht: OpsTend führt dann selbst
**Mit dem Schwachstellendienst an seiner neuen Adresse verbinden** aus (Bereich
*Systemdienste einrichten und reparieren*), das die neue Adresse in sein Zertifikat
schreibt und seine Verbindung neu einliest. Seine Daten werden auf dem neuen Host erneut
heruntergeladen; bis das fertig ist, sagt der Platz, seit wann es keine Daten gibt.

### HTTPS

Der mitgelieferte Adapter (advisories 1.1.0) bedient **nur HTTPS**, auf Port 8444;
einfaches HTTP wird nicht veröffentlicht. Beim ersten Start erzeugt der Dienst eine
eigene Zertifizierungsstelle und ein Zertifikat für die Namen in seiner Einstellung
`names` und bewahrt beide in seinem Volume auf. OpsTend sendet den Schlüssel nur über
TLS, geprüft gegen diese Stelle, nie gegen die öffentlichen.

- **Updates und Änderungen.** Nach einem Update, einer Änderung der Einstellungen, einer
  Wiederherstellung oder einem Umzug der Anwendung liest OpsTend ihre Verbindung im
  selben Auftrag neu ein. Eine neue Stelle (ihr Volume ging verloren, und der Dienst hat
  eine neue erzeugt) oder eine neue Adresse gilt ab dann, und eine neue Stelle wird ins
  Audit-Log geschrieben.
- **Verbindung erneut einlesen** (auf der Karte, für Administratoren) tut dasselbe als
  eigener Auftrag: nötig, wenn der Scan meldet, dass das Zertifikat des Dienstes nicht
  angenommen wurde, etwa nachdem seine Daten außerhalb von OpsTend neu erzeugt wurden.
- **Nie zurück zu einfachem HTTP.** Ist für die Anwendung eine Stelle bekannt, spricht
  OpsTend nicht mehr über HTTP mit ihr; es sagt, was stattdessen zu tun ist.
- **Auf HTTPS umstellen.** Ein Dienst, der aus dem Adapter einer älteren Version
  installiert wurde (advisories 0.2.0, einfaches HTTP auf Port 8080), arbeitet weiter wie
  bisher. Die Karte sagt, dass sein Schlüssel lesbar durchs Netz geht, und bietet **Auf
  HTTPS umstellen** an: ein Auftrag, der die Anwendung auf den Adapter umstellt, wie er
  jetzt geliefert wird (nur HTTPS, die Adresse, unter der OpsTend sie erreicht, in ihrem
  Zertifikat), zuerst auf einer Kopie ihrer Daten erprobt wie jede Änderung der
  Einstellungen, dann ihre Verbindung einliest und den Scan sie nutzen lässt. Schlägt ein
  Schritt fehl, geht der Auftrag zurück: Die Anwendung läuft wie vorher auf einfachem
  HTTP, und der Scan nutzt sie weiter. Der Spiegel bleibt im Volume und wird nicht erneut
  heruntergeladen. Das Umstellen ist das [Adapter-Update](anwendungs-updates.md#adapter-updates),
  das jede Anwendung bekommt, mit der Adresse in ihrem Zertifikat; das Adapter-Update,
  das unter **Versionen** auf der Seite der Anwendung angeboten wird, führt denselben
  Auftrag aus. Wird der Dienst über HTTPS erreicht, ist ein Adapter-Update ein einfaches
  Update, nach dem OpsTend die Verbindung neu einliest.

### Eigenes Image

Der Dienst aus [grethel-labs/advisories](https://github.com/grethel-labs/advisories) ist
der Standard, nicht die einzige Wahl. OpsTend betreibt jeden Adapter, der den Platz
anbietet (`provides: [vulnerability-data]`) und den Vertrag unter
[Interfaces → Slot contracts](../reference/interfaces.md#vulnerability-data) erfüllt:
einen freigegebenen eigenen Adapter, zum Beispiel mit deinem Build des Dienstes oder
einem Image aus deinem Registry-Spiegel. Gibt es mehr als einen, fragt die Karte, welchen;
einer, dem ein Teil des Vertrags fehlt, wird mit dem Fehlenden aufgeführt und nicht
angeboten.

### Anwendungen, die den Dienst nutzen

Eine Anwendung, die in ihrem Adapter `uses: [{slot: vulnerability-data}]` sagt, bekommt
den Dienst, ohne dass jemand eine Adresse oder einen Schlüssel abtippt: die Variablen
`OPSTEND_VULNERABILITY_DATA_URL`, `OPSTEND_VULNERABILITY_DATA_TOKEN` und, bei einem Dienst
mit eigener Zertifizierungsstelle, `OPSTEND_VULNERABILITY_DATA_CA_FILE`. Der Schlüssel
wird nur für diese Anwendung gemacht, wie jedes Geheimnis versiegelt aufbewahrt, nie
angezeigt und nie protokolliert, und abgeschaltet, wenn die Anwendung entfernt wird. Das
Netz der Anwendung bleibt geschlossen bis auf die eine Adresse und den einen Port des
Dienstes. OpsTend hält das richtig, wenn der Dienst umzieht oder sein Schlüssel wechselt.
Das funktioniert für einen Dienst, den OpsTend betreibt und dessen Adapter die Aktionen
`client-key-add` und `client-key-revoke` hat; bei einem anderen sagt OpsTend das und gibt
den eigenen Schlüssel nicht weiter. Einzelheiten:
[Services an application uses](../reference/interfaces.md#services-an-application-uses).

## Eigener Dienst

**Eigenen Dienst verbinden** fragt nach der Adresse, einem Schlüssel und, wenn das
Zertifikat des Dienstes nicht von einer öffentlichen Stelle stammt, nach der Stelle, der
vertraut werden soll (PEM).

- Die Adresse beginnt mit `https://`. Einfaches `http://` wird nur für eine Adresse in
  deinem eigenen Netz angenommen: die Adresse eines Rechners, den OpsTend verwaltet, oder
  eine private.
- **Testen** fragt den Dienst nach seinem Zustand und stellt ihm eine echte Frage (eine
  alte Version von `openssl`). Es meldet, ob der Dienst antwortet und wie alt seine Daten
  sind, und speichert nichts.
- **Testen und speichern** tut dasselbe und speichert nur einen Dienst, der antwortet.
- Der gespeicherte Schlüssel wird nur an die Adresse gesendet, für die er gespeichert
  wurde: Eine geänderte Adresse braucht den Schlüssel erneut.

Solange OpsTend den Dienst betreibt, beende ihn zuerst, dann verbinde deinen eigenen.
**Trennen** hört auf, deinen Dienst zu nutzen, und vergisst den Schlüssel; ab dann gibt
es keine Schwachstellendaten, bis du wieder einen verbindest oder OpsTend ihn betreiben
lässt.

**Was du wählst, während OpsTend seinen eigenen Dienst einrichtet, bleibt.** Das erste
Laden dauert eine Weile; verbindest oder trennst du inzwischen deinen eigenen Dienst,
stellt die Einrichtung die Prüfung nicht auf den installierten Dienst um. Ihr Auftrag sagt
das. Die Anwendung bleibt installiert und ungenutzt; entferne sie unter „Anwendungen“,
wenn du sie nicht willst. Ein Schlüssel geht nur an die Adresse, für die er gegeben wurde,
auch wenn ein Wechsel zurückgenommen wird: Führt dann ein anderer Knoten und hat deinen
früheren Schlüssel nicht mehr, sagt der Auftrag, dass du ihn neu eingeben musst.

## Was OpsTend sendet

Der Dienst hält seine eigene Kopie der OSV-Datenbank, des KEV-Katalogs und der EPSS-Werte
und antwortet mit einer Anfrage je Host oder Image. OpsTend sendet ihm:

- für einen **Host**: die Liste der installierten Pakete mit ihren Versionen und den
  OSV-Namen der Distribution (zum Beispiel `Debian:12`);
- für ein **Image**: die Liste seines Inhalts als **CycloneDX**-Dokument. Trivy schreibt
  diese Liste (`trivy rootfs --format cyclonedx`), ohne zu scannen und ohne eine
  Schwachstellendatenbank herunterzuladen; es läuft als Container mit festem Digest dort,
  wo das Image läuft;
- für die **Sicherheitsmeldungen einer Anwendung** (die Versionskarte, siehe
  [Anwendungs-Updates](anwendungs-updates.md#versionshinweise-und-sicherheitsmeldungen)): das GitHub-Repository ihrer Software und
  das Tag der laufenden Version, und die CVE-Nummern der gefundenen Meldungen, für ihren
  KEV-Eintrag und ihren EPSS-Wert. Der Dienst fragt dafür api.osv.dev und GitHub und
  behält jede Antwort sechs Stunden. Ein Dienst, der diese Fragen nicht beantworten
  kann (advisories 1.0.0 und älter), bedient den Scan weiter; die
  Versionskarte sagt, dass seine Anwendung aktualisiert werden muss.

Sonst wird nichts gesendet: keine Hostnamen, keine Adressen, keine Konfiguration. Der
Schlüssel, den OpsTend sendet, liegt mit den Geheimnissen der anderen Dienste in OpenBao,
nur OpsTend liest ihn, und er erscheint in keinem Auftrag, keinem Log und keiner Antwort
der API.

## Der Scanner

Trivy listet nur auf, was ein Image enthält; es läuft als Container mit festem Digest. Dieser Scanner wird wie jede andere Software geprüft, von der OpsTend abhängt, und nicht von Trivy selbst:

- **Freigabe per exaktem Digest.** Die Versionen, die OpsTend ausführen darf, stehen mit dem Digest des Multi-Architektur-Index und jedes Plattform-Manifests (amd64, arm64, ppc64le, s390x) in einer Liste. Der Pin eines Hosts muss dazugehören; jeder andere Digest wird abgelehnt.
- **Von Upstream signiert.** Jeder freigegebene Index trägt Trivys Sigstore-Signatur der Identität von Trivys Release-Workflow für genau diese Version (Aussteller GitHub Actions). Die Signaturen liegen OpsTend bei: Eine Flotte ohne Internet oder mit einem Registry-Mirror prüft genauso, denn nur der Digest zählt, nie die Registry. `opstend verify-scanner` prüft den Pin; mit `--version 0.77.0 --index sha256:…` (und `--registry` für einen Mirror) prüft es einen Kandidaten auf einem Lab-Node und gibt den Eintrag zur Freigabe aus.
- **Sofort widerrufbar.** Ein Administrator kann einen Digest auf einem Host widerrufen, ohne auf ein Release zu warten: `/etc/opstend/scanner-policy.json` mit `{"revoked": {"sha256:…": "why"}}`.
- **Was passiert.** Ein Scanner, der nicht freigegeben, widerrufen oder ungeprüft ist, läuft nicht: Die Images bleiben, wie sie bekannt waren, mit einem Befund je Anwendung (nicht sauber) und einem Befund zum Scanner unter **scanner/trivy**. Scheitert nur die Erneuerung des Nachweises (kein Weg zur Sigstore-Vertrauensbasis), läuft der Scan 14 Tage weiter, mit einem Befund *Der Nachweis konnte nicht erneuert werden*. Hosts, die anderen Scans und alle Bedienelemente bleiben unverändert.
- **Inventar ohne Trivy.** Der signierte Index nennt per Digest das SPDX-Inventar des Images aus dem Build: seine Alpine-Pakete und die Go-Module der Trivy-Binärdatei. OpsTend fragt den Schwachstellendaten-Dienst danach, wie bei jedem Image, und liest die Sicherheitshinweise von `aquasecurity/trivy` (Lieferketten-Meldungen eingeschlossen). Die Seite Sicherheit zeigt, was das abdeckte (Komponenten, Arten, Alter der Daten).
- **Beobachtete Identität.** Jeder Lauf hält den Digest des Scanner-Images fest, wie ihn die ausführenden Maschinen haben; ein Node mit einem anderen ist ein Befund.

## Ohne Daten

Gibt es keine nutzbaren Schwachstellendaten (kein Dienst, ein Dienst, der noch lädt, ein
Dienst, der nicht antwortet, oder einer, den OpsTend nach einem Umzug nicht mehr
erreicht), zeigt OpsTend das nie als „keine Befunde“:

- **Sicherheitsscan.** Ein Befund und eine Störung: *Schwachstellendaten nicht verfügbar
  seit …*, mit dem Grund (kein Dienst eingerichtet, wird eingerichtet, wartet auf eine
  Freigabe, keine Verbindung, Zertifikat nicht angenommen, Schlüssel abgewiesen, …) und
  was zu tun ist. Die vorher bekannten Schwachstellen bleiben offen, keine gilt als
  behoben. Die Hosts werden weiter auf Härtung geprüft (SSH, Firewall, offene Ports,
  automatische Updates), was keine Daten braucht. Nichts verlässt dein Netz. OpsTend
  fragt den Dienst jede Minute, ob er wieder antwortet, und scannt, sobald er es tut.
- **Sicherheitsmeldungen der Anwendungen.** Die Versionskarte sagt
  *Schwachstellendaten nicht verfügbar seit …: Sicherheitsmeldungen sind nicht bekannt*.
  Vorher bekannte Meldungen bleiben, mit ihren Befunden.
- **Entscheidungen.** Was bekannt ist, bleibt bekannt, deshalb gehen die schützenden
  Schritte, die darauf beruhen, weiter: ein dringender Patch für eine bekannt
  ausgenutzte Lücke, das Abschalten eines offenen Dienstes, ein Update, das eine bekannte
  Meldung behebt. Nichts wird entschieden, weil ein Befund verschwunden scheint. Jeder
  Vorschlag, der auf den Daten beruht, sagt, seit wann sie fehlen und warum.
- **Reparatur.** OpsTend startet den Dienst neu oder zieht ihn um wie jede Anwendung; das
  braucht keine Schwachstellendaten.

Ein Dienst, dessen Daten älter als sieben Tage sind, bekommt einen eigenen Befund. Wofür
der Dienst keine Daten hat, wird nie als sauber gezeigt: Jede solche Distribution ist ein
Befund *Sicherheitsscan unvollständig* auf ihrem Host oder ihrer Anwendung, der sagt, wie
viele Pakete unbekannt sind. Inhalte eines Images, die keine Systempakete sind und die
keine Schwachstellendaten beschreiben (eine Art Paket, für die OSV keine Daten hat),
werden einmal je Image als niedriger Befund genannt.

## Ohne Internet

Der Dienst selbst muss seine Quellen erreichen: `storage.googleapis.com`,
`www.cisa.gov` und `epss.empiricalsecurity.com` für seine Kopie, und `api.osv.dev` und
`api.github.com` für die Sicherheitsmeldungen der Anwendungen. OpsTend und der Scan
senden so oder so nichts ins Internet.

- **Gar kein Internet.** Der Dienst, den OpsTend installiert, kann seine Daten nicht
  laden; der Auftrag wartet bei *Warten, bis … seine Schwachstellendaten zum ersten Mal
  geladen hat*, und der Platz sagt, seit wann es keine Daten gibt. Lade sie stattdessen
  aus einer Kopie: Auf einem Rechner mit Internet schreibt `advisories bundle export` die
  Daten mit einem Manifest in eine Datei; `advisories bundle import FILE
  --manifest-sha256 SHA256` in der Anwendung lädt sie (siehe die
  [Betriebsanleitung](https://github.com/grethel-labs/advisories/blob/main/docs/operations.md)
  des Dienstes). Wiederhole das, um die Daten aktuell zu halten: Nach sieben Tagen sagt
  der Scan, dass die Daten alt sind. Oder verbinde einen eigenen Dienst, der dort läuft,
  wo es Internet gibt.
- **Der Dienst erreicht api.osv.dev oder GitHub nicht.** Scans funktionieren; die
  Versionskarte sagt, dass die Sicherheitsmeldungen der Anwendungen nicht abgerufen
  werden konnten, mit dem Grund des Dienstes, und behält, was sie wusste. Eine behaltene
  Antwort gilt, solange die Quelle nicht erreichbar ist.
- **Trivys Image** muss einmal geladen werden oder aus deinem Registry-Spiegel kommen, um
  den Inhalt von Images aufzulisten.

## Ressourcen

Was der Dienst braucht, gemessen mit advisories 1.0 (die
[Messungen](https://github.com/grethel-labs/advisories/blob/main/docs/operations.md#measured)
des Dienstes auf einem großen Rechner, und die mit *hier* markierten Werte auf einem
zweiten Rechner für diese Seite):

| | Standard-Ökosysteme (16) | Nur Debian und Alpine |
| --- | --- | --- |
| Erstes Laden: Download | 1,4 GB; 1,5 GB (*hier*) | 0,1 GB (*hier*) |
| Erstes Laden: Dauer | 4 min 42 s; 5 min 46 s (*hier*) | 19 s (*hier*) |
| Platte nach dem ersten Laden | 1,9 GB, auch *hier* | 0,2 GB (*hier*) |
| Platte höchstens, während des ersten Ladens | 3,0 GB, auch *hier* | – |
| Arbeitsspeicher höchstens, beim Aktualisieren | 506 MB; 508 MB (*hier*) | 374 MB (*hier*) |
| Arbeitsspeicher des ruhenden Servers | 54 MB | – |
| Arbeitsspeicher höchstens, je Bericht | 66–554 MB (554 MB: jeder Kernel eines ungepatchten Ubuntu-Release auf einmal) | – |

advisories 1.1 nimmt Arch Linux in den Standard auf: etwa 1 MB und 2 s mehr.

Der Adapter verlangt **2 Prozessoren, 1 GB Arbeitsspeicher und 8 GB Platte**, und
OpsTend stellt den Dienst nur auf einen Host mit so viel Platz. Bei einer kleinen
Installation:

- Ein Host mit 2 GB Arbeitsspeicher kann den Dienst neben einigen Anwendungen betreiben;
  ein Aktualisieren nutzt alle sechs Stunden für einige Minuten einen Kern;
- der Dienst, den OpsTend einrichtet, spiegelt nur, was die Flotte braucht: die
  Distributionen ihrer Hosts, Debian und Alpine (die Grundlage der meisten
  Container-Images) und die Sprachen der Anwendungen; die Vorschau des Auftrags nennt
  sie. Bevor OpsTend den Dienst vorschlägt, fragt es jeden Host, welche Distribution er
  verwendet; solange einer nicht antwortet, schlägt es den ganzen Standard vor. Ohne Ubuntu-Host sind das höchstens etwa 0,6 GB Download statt 1,5 GB: Ubuntu
  allein ist zwei Drittel des Standards. Kommt später ein Host mit einer anderen
  Distribution dazu, wird sie von selbst ergänzt (*… im Schwachstellendaten-Dienst
  ebenfalls spiegeln*). Eine Distribution, die erst eine neuere Version des Adapters
  anbietet (Arch Linux seit advisories 1.1), wird ergänzt, sobald du die Anwendung
  aktualisiert hast;
- du kannst die Einstellung *Zu spiegelnde Ökosysteme* der Anwendung ändern (zum
  Beispiel `Debian,Alpine`). Ein Ökosystem, das fehlt, erscheint auf den Hosts und
  Images, die es brauchen, als *Sicherheitsscan unvollständig*, nie als sauber;
- direkt vor dem Installieren fragt OpsTend den Host, wie viel Platte unter `/var/lib`
  frei ist, wo Podman die Daten der Anwendungen ablegt. Mit weniger als den 8 GB, die der
  Adapter verlangt, oder wenn der Host es nicht sagen kann, wird nichts installiert, und
  der Auftrag sagt, warum. Hat eine eingehängte Datenplatte (unter `/srv`, `/mnt`,
  `/media`, `/data`, `/opt` oder `/home`) genug Platz, nennt der Auftrag sie. Ein
  fehlgeschlagenes Einrichten wird nach 10 und 30 Minuten selbst wiederholt; nach dem
  dritten Fehlschlag nennt eine Störung den Schritt und den letzten Fehler, und der
  nächste Versuch wartet auf deine Freigabe;
- ist ein Raspberry Pi oder Ähnliches der einzige Host, gib dem Dienst eine USB-Platte
  oder lass einen anderen Host ihn betreiben.

## Was keine Quelle abdeckt

Für **Fedora** veröffentlicht niemand Daten, die sich Paket für Paket
prüfen lassen: OSV hat keine solchen Daten. OpsTend installiert ihre Updates, kann aber
nicht sagen, welche bekannten Schwachstellen ihre Pakete haben. Ein solcher Host zeigt
*Sicherheitsscan unvollständig* mit diesem Grund, egal was diesen Platz füllt.

**Arch Linux** ist auch nicht in OSV; die Quelle ist sein eigener
[Security Tracker](https://security.archlinux.org/). Ein Schwachstellendienst, der ihn
spiegelt, antwortet für Arch-Linux-Hosts wie für alle anderen; der mitgelieferte Adapter
(advisories 1.1.0) spiegelt ihn. Ein älterer lässt sie *Sicherheitsscan unvollständig*. OpsTend lädt den Tracker nicht selbst.

Dieselben Befunde sagen, welche wartenden Updates von Alpine, openSUSE Tumbleweed und
Arch Linux eine Sicherheitslücke beheben (ihre Paketmanager sagen das nicht): siehe
[Updates von Linux-Rechnern](betrieb.md#updates-von-linux-rechnern).

Auf **Arch Linux ARM** erscheinen die Pakete, die nur es baut (die Kernel namens linux-aarch64 und ähnliche, die Boot-Dateien der Boards, seine eigenen Repositories alarm und aur und alles ohne Repository), als Hinweis auf der Seite Sicherheit: *Pakete, die keine Schwachstellendaten abdecken*. Ihre Updates gelten nie als Sicherheitsupdates; der Rest des Rechners wird wie bei Arch Linux eingestuft. Die übrigen Pakete werden wie bei Arch Linux mit dem Security Tracker verglichen, denn Arch Linux ARM baut von den meisten dieselbe Version.

## Releases einer Distribution

Distributionen beheben Lücken in den Paketen jedes Releases, ohne die Upstream-Version
zu erhöhen (Backports): bash 4.4 auf openSUSE Leap 15.6 ist korrigiert, obwohl eine
Meldung zu Tumbleweed sagt, dass bash bis Version 7.0 betroffen ist. Eine Meldung zu
einem anderen Release sagt deshalb nichts über die Pakete eines Hosts.

- OpsTend fragt mit dem OSV-Namen des eigenen Releases des Hosts: `Debian:12`,
  `Ubuntu:24.04:LTS`, `Alpine:v3.21`, `openSUSE:Leap 15.6`, `openSUSE:Tumbleweed`,
  `SUSE:Linux Enterprise Micro 5.5`.
- **SUSE Linux Enterprise**, **SUSE Linux Micro** und **Red Hat Enterprise Linux** haben
  keinen solchen Namen: Ihre Meldungen nennen die Produkte und Module eines Service
  Packs oder die Streams eines Releases. OpsTend fragt mit dem einfachen Namen (`SUSE`,
  `Red Hat`) und zählt nur, was eine Meldung über das Release des Hosts sagt (zum
  Beispiel jedes Produkt von SUSE Linux Enterprise 15 SP6, oder RHEL 9 und den
  EUS-Stream von 9.4). Eine Meldung nur zu anderen Releases ist *unbekannt*, nie eine
  offene Lücke: Der Host zeigt einen niedrigen Hinweis, *Sicherheitsmeldungen anderer
  Releases nicht angewandt*, mit ihrer Anzahl. Mit einem Schwachstellendienst liest
  OpsTend diese Meldungen beim Dienst (`/v1/vulns/<id>`).

## Was die Seite Sicherheit zeigt

- Woher die Daten des letzten Scans kamen, wann der Scan lief und wie alt die Daten des
  Dienstes waren; ohne Daten, seit wann und warum.
- **Jetzt scannen** (Bediener und Administratoren) startet einen Scan, ohne auf den
  nächsten zu warten, höchstens einmal in zehn Minuten.
- **In den letzten 30 Tagen behoben**: Befunde, die ein späterer Scan nicht mehr gefunden
  hat, mit dem Tag, an dem sie zuerst gesehen wurden. Ein Host wird erneut angesehen,
  sobald ein Auftrag seine Updates installiert hat.
- **Abdeckung der laufenden Version**: Für jede OpsTend-Version, die die Nodes ausführen (auch gemischte Versionen während eines Rollouts oder nach einem Rollback), ob die signierten SBOMs des Releases gefunden und geprüft wurden (*Nachweis geprüft*), von dem abweichen, was auf diesem Node installiert ist (*Nachweis passt nicht*), oder fehlen (*kein Nachweis*: eine Lücke, nie sauber), mit den Nodes darauf; dazu die Sicherheitsdienste (OpenBao, der Schwachstellendaten-Dienst) mit dem genauen Image-Digest, den jeder ausführt, und ob sein Image gescannt wurde. Die SBOMs gehen bei jedem Scan an den Dienst; ein neuer Hinweis zu einem unveränderten Release wird beim nächsten Scan gefunden; ist der Dienst nicht erreichbar, bleiben die früheren Befunde.

Zorec beantwortet „Woher kommen die Schwachstellendaten?“ und „Wie alt sind die
Schwachstellendaten?“ aus denselben Fakten, in jeder Sprache der App und ohne
Sprachmodell.

## API

`GET /api/vulnerability-data` (jedes angemeldete Konto) zeigt den Platz, nie den
Schlüssel: `provider` (`managed`, `external` oder `none`), `unavailable` (seit wann und
warum es keine Daten gibt, oder null) und `pending` (der Auftrag, der den Dienst
einrichtet, solange er offen ist). Die Routen, die ihn ändern, stehen in der
[Referenz der HTTP-API](../reference/api.md#vulnerability-data). `GET /api/security`
enthält `source` (was der letzte Scan genutzt hat; `unreachable_since` und `problem`,
solange es keine Daten gibt) und `resolved`. `PUT /api/vulnerability-data` und das Feld
`fallback` sind [veraltet](kompatibilitaet.md) und ändern nichts.
