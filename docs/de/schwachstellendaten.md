# Schwachstellendaten

[English](../vulnerability-data.md) · **Deutsch** · [Français](../fr/donnees-de-vulnerabilites.md) · [Italiano](../it/dati-di-vulnerabilita.md) · [Español](../es/datos-de-vulnerabilidades.md)

Der Sicherheitsscan muss wissen, welche Pakete und Images bekannte Schwachstellen haben.
Woher dieses Wissen kommt, ist ein eigener Systemdienst, **Schwachstellendaten**, unter
**Anwendungen → Systemdienste**. Drei Dinge können ihn füllen:

| | Was antwortet | Was dein Netz verlässt |
| --- | --- | --- |
| **Eingebaut** (Standard) | [osv.dev](https://osv.dev), der KEV-Katalog der CISA und die EPSS-API, direkt vom führenden Knoten gefragt | die Namen und Versionen installierter Pakete, an osv.dev; die gefundenen CVE-Nummern, an api.first.org |
| **Von OpsTend betrieben** | der [Schwachstellendienst](https://github.com/grethel-labs/advisories), als Anwendung auf einem deiner Hosts | nichts aus dem Scan; der Dienst lädt seine Daten herunter |
| **Eigener** | so ein Dienst, der anderswo läuft, unter einer Adresse, die du angibst | nichts aus dem Scan, wenn der Dienst in deinem Netz liegt |

Ändern dürfen das Administratoren. Jede Änderung wird ins Audit-Log geschrieben.

## Eingebaut

Nichts einzurichten. Der führende Knoten muss `api.osv.dev`, `www.cisa.gov` und
`api.first.org` erreichen. Er fragt so wenig wie möglich: Ein Eintrag von osv.dev wird
einmal heruntergeladen und behalten, bis osv.dev sagt, dass er sich geändert hat, der
KEV-Katalog wird höchstens einmal pro Stunde mit einer bedingten Anfrage geholt, und
EPSS-Werte werden einen Tag lang behalten. Diese Kopien liegen in
`cache/vulnerabilities.json` im Datenverzeichnis des Knotens; sie werden nicht repliziert
und können jederzeit gelöscht werden. Antwortet osv.dev mit „zu viele Anfragen“, wartet
OpsTend so lange, wie es verlangt.

Die Images der Anwendungen scannt Trivy, das als Container mit festem Digest auf dem
führenden Knoten läuft und seine eigene Datenbank von `ghcr.io` (oder `mirror.gcr.io`)
lädt.

## Ein Schwachstellendienst

Der Dienst hält seine eigene Kopie der OSV-Datenbank, des KEV-Katalogs und der EPSS-Werte
und antwortet mit einer Anfrage je Host oder Image. OpsTend sendet ihm:

- für einen **Host**: die Liste der installierten Pakete mit ihren Versionen und den
  OSV-Namen der Distribution (zum Beispiel `Debian:12`);
- für ein **Image**: die Liste seines Inhalts als **CycloneDX**-Dokument. Trivy schreibt
  diese Liste (`trivy image --format cyclonedx`), ohne zu scannen und ohne eine
  Schwachstellendatenbank herunterzuladen.

Sonst wird nichts gesendet: keine Hostnamen, keine Adressen, keine Konfiguration. Der
Schlüssel, den OpsTend sendet, liegt verschlüsselt in OpsTends eigenem Speicher, egal was
den Platz für Geheimnisse füllt, und erscheint in keinem Auftrag, keinem Log und keiner
Antwort der API.

Eine Flotte ohne Internet lässt sich so scannen, solange der Dienst seine Daten hat.
Trivys eigenes Image muss dann einmal geladen werden oder aus deinem Registry-Spiegel
kommen.

### Eigener Dienst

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

Um ihn nicht mehr zu nutzen, **Zurück zu „Eingebaut“**: Der Scan fragt wieder die
öffentlichen Dienste, und OpsTend vergisst den Schlüssel.

### Von OpsTend betrieben

**OpsTend den Dienst betreiben lassen** bereitet einen Auftrag vor:

1. Die Anwendung *Advisories* wird auf dem Host installiert, den du wählst (oder auf
   einem mit genug Platz), mit einem Schlüssel, den OpsTend erzeugt, und der Adresse des
   Hosts in ihrer Einstellung `names`;
2. OpsTend liest die Adresse und die Zertifizierungsstelle aus der Anwendung selbst (ihre
   Aktion `connection`, ausgeführt über die Container-Laufzeit des Hosts, nicht über das
   Netz). Ab dann vertraut es für den Dienst nur dieser Stelle;
3. OpsTend wartet, bis der Dienst seine Daten zum ersten Mal geladen hat. Das sind
   mehrere Gigabyte und kann Stunden dauern; der Auftrag und die Karte sagen, wie weit er
   ist. Bis dahin nutzt der Scan weiter, was er vorher genutzt hat;
4. OpsTend stellt dem Dienst eine echte Frage, und nur wenn die Antwort stimmt, nutzt der
   Scan ihn.

**Zurück zu „Eingebaut“ und den Dienst entfernen** ist ebenfalls ein Auftrag: Zuerst
wechselt der Scan, dann werden die Anwendung und die Daten, die sie heruntergeladen hat,
entfernt.

Die Anwendung darf `storage.googleapis.com` (die OSV-Archive), `www.cisa.gov` und
`epss.empiricalsecurity.com` erreichen, sonst nichts. Ihre Daten lassen sich erneut
herunterladen, sie gehören deshalb nicht zu den Backups.

#### HTTPS

Der mitgelieferte Adapter (advisories 1.0.0) bedient **nur HTTPS**, auf Port 8444;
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

Ein Dienst, den du ohne OpsTend betreibst, muss nur die API desselben Vertrags
beantworten: Verbinde ihn als eigenen.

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

## Wenn der Dienst nicht antwortet

Der Scan sagt es einmal, als Befund und als Störung: *Schwachstellendienst seit …
nicht erreichbar*, mit dem Grund (keine Verbindung, Zertifikat nicht angenommen,
Schlüssel abgewiesen, …) und was zu tun ist. Befunde von vorher bleiben, wie sie sind.
Dann, je nach **Solange der Dienst nicht antwortet, die öffentlichen Dienste direkt
fragen**:

- **an** (Standard): Der Scan nutzt die eingebaute Abfrage, bis der Dienst wieder
  antwortet. Paketnamen und Versionen gehen dann an osv.dev.
- **aus**: Nichts verlässt dein Netz. Die Seite zeigt die Befunde des letzten Scans, der
  funktioniert hat, und neue Schwachstellen werden nicht gefunden, bis der Dienst wieder
  antwortet.

Ein Dienst, dessen Daten älter als sieben Tage sind, bekommt einen eigenen Befund. Wofür
der Dienst keine Daten hat, wird nie als sauber gezeigt: Jede solche Distribution ist ein
Befund *Sicherheitsscan unvollständig* auf ihrem Host oder ihrer Anwendung, der sagt, wie
viele Pakete unbekannt sind. Inhalte eines Images, die keine Systempakete sind und die
keine Schwachstellendaten beschreiben (eine Art Paket, für die OSV keine Daten hat),
werden einmal je Image als niedriger Befund genannt.

## Was keine Quelle abdeckt

Für **Fedora** und **Arch Linux ARM** veröffentlicht niemand Daten, die sich Paket für Paket
prüfen lassen: OSV hat keine solchen Daten, und Trivy prüft diese Systeme nicht. OpsTend
installiert ihre Updates, kann aber nicht sagen, welche bekannten Schwachstellen ihre
Pakete haben. Ein solcher Host zeigt *Sicherheitsscan unvollständig* mit diesem Grund,
egal was diesen Platz füllt.

**Arch Linux** ist auch nicht in OSV. Mit der eingebauten Abfrage vergleicht OpsTend
seine Pakete mit dem [Arch Linux Security Tracker](https://security.archlinux.org/)
(`https://security.archlinux.org/issues/all.json`, höchstens einmal pro Stunde vom
führenden Knoten geladen). Ein Schwachstellendienst deckt Arch Linux nicht ab; mit einem
auf diesem Platz zeigt ein Arch-Linux-Host *Sicherheitsscan unvollständig*.

Dieselben Befunde sagen, welche wartenden Updates von Alpine, openSUSE Tumbleweed und
Arch Linux eine Sicherheitslücke beheben (ihre Paketmanager sagen das nicht): siehe
[Updates von Linux-Rechnern](betrieb.md#updates-von-linux-rechnern).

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
  Dienstes waren.
- **Jetzt scannen** (Bediener und Administratoren) startet einen Scan, ohne auf den
  nächsten zu warten, höchstens einmal in zehn Minuten.
- **In den letzten 30 Tagen behoben**: Befunde, die ein späterer Scan nicht mehr gefunden
  hat, mit dem Tag, an dem sie zuerst gesehen wurden. Ein Host wird erneut angesehen,
  sobald ein Auftrag seine Updates installiert hat.

Zorec beantwortet „Woher kommen die Schwachstellendaten?“ und „Wie alt sind die
Schwachstellendaten?“ aus denselben Fakten, in jeder Sprache der App und ohne
Sprachmodell.

## API

`GET /api/vulnerability-data` (jedes angemeldete Konto) zeigt den Platz, nie den
Schlüssel. Die Routen, die ihn ändern, stehen in der
[Referenz der HTTP-API](../reference/api.md#vulnerability-data). `GET /api/security`
enthält `source` (was der letzte Scan genutzt hat) und `resolved`.
