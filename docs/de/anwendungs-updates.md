# Anwendungs-Updates

[English](../app-updates.md) · **Deutsch** · [Français](../fr/mises-a-jour-applications.md) · [Italiano](../it/aggiornamenti-applicazioni.md) · [Español](../es/actualizaciones-aplicaciones.md)

OpsTend sucht nach neueren Versionen der Images, die jede Anwendung ausführt, standardmäßig
alle 6 Stunden (alle 1 bis 24 Stunden oder nur auf Anfrage: `GET`/`PUT /api/catalog/look`),
und wenn du auf ihrer Seite **Nach neuen Versionen suchen** drückst; eine Suche im Katalog
(`POST /api/catalog/published/look`) prüft danach auch alle laufenden Anwendungen.
Es installiert sie sicher, und mit der Regel *autonom* prüft es sie zuerst auf einer Kopie
([autonome Updates](#autonome-updates)).

## Was als Update zählt

| Art | Bedeutung | Installiert |
| --- | --- | --- |
| Neu gebaut | derselbe Tag zeigt jetzt auf ein neues Image, oft mit Sicherheitskorrekturen in seiner Basis | von selbst, im Wartungsfenster |
| Fehlerbehebung | `2.2.3` → `2.2.5` | von selbst, im Wartungsfenster |
| Neuere Version | `2.2` → `2.3` | nachdem du freigibst |
| Neue Hauptversion | `2.x` → `3.x` | nur, wenn du sie selbst wählst |
| Neuer, als der Adapter von selbst erlaubt | `2.2` → `2.3`, wenn sein Feld `update` auf `patch` steht | nur, wenn du sie selbst wählst |

Eine neuere Version muss ein Tag **derselben Form und Variante** sein: Aus `2.2.3` kann
`2.2.5` oder `2.3.0` werden, nie `2.4` oder `2.3.0-alpine`. Vorabversionen werden
übergangen. Wie weit neuere Versionen von selbst gehen (`patch`, `minor`, `none`), legt
das Feld `update` des Adapters fest. Mit `patch` werden neuere Versionen trotzdem
angezeigt, damit du sie wählen kannst. Stelle **Updates installieren** an der Anwendung
auf *Immer fragen* oder *Nicht von selbst anbieten*. „Von selbst“ folgt deinen Regeln der
Automatisierung: der Regel für Sicherheits-Patches bei den ersten beiden Arten, der
Regel für Upgrades (fragt standardmäßig) bei neueren Versionen. Der Notschalter hält
beides an.

Jedes Angebot nennt das genaue Image: den Tag **und den Digest**, auf den der Tag zeigte,
als OpsTend nachsah (`ghcr.io/acme/notes:2.3@sha256:…`). Die Vorschau zeigt den Anfang
dieses Digests, und die Freigabe gilt genau für diese Bytes. Findet die Prüfung bei der
Registry den Tag vor deiner Freigabe an einem anderen Digest, ist die Vorschau veraltet,
und die Freigabe wird abgelehnt; hat sich der Tag nach deiner Freigabe bewegt, hält das
Update an, bevor sich etwas ändert, und sagt das. Ein Image, das über seinen Digest
benannt ist (das jedes Systemdienstes), bleibt nach dem Update so benannt; eines, das nur
über seinen Tag benannt ist, behält seinen Tag und führt den freigegebenen Digest aus.

## Was in einem neu angebotenen Image steckt

Nachdem OpsTend ein Angebot gespeichert hat, prüft es jedes neu angebotene Image aus einer
Registry auf [eingebettete Geheimnisse und Image-Einstellungen](sicherheit.md), im
Hintergrund, auf dem Host der Anwendung. Die Vorschau des Updates sagt, was es gefunden hat,
für genau diesen Digest: die Regel, wo im Image, die Schwere und die Image-ID, nie einen
Wert; und welche Einstellungen der Betrieb außer Kraft setzt oder einschränkt.

**Gut zu wissen:** Der Host lädt ein neu angebotenes Image schon für diese Prüfung, nicht
erst bei deiner Freigabe. Was nur für die Prüfung geladen wurde, wird direkt danach entfernt
(beim Freigeben wird es erneut geladen), und ein Image, das ein Container nutzt, wird nie
entfernt. Jeder Digest wird je Plattform einmal geprüft, auf einem Host ein Image nach dem
anderen. Die Suche folgt dem Suchplan des Katalogs. Eine Prüfung, die noch läuft,
gescheitert ist oder nicht möglich war, hält ein Angebot nie zurück und verzögert es nicht:
Die Vorschau sagt, dass das Image nicht geprüft wurde, und du kannst trotzdem freigeben.
Das Update, das OpsTend selbst vorschlägt, wartet auf die Prüfung, damit der Auftrag, den du
freigibst, sagt, was im neuen Image steckt; spätestens nach der Zeitgrenze des Scanners
(45 Minuten) wird es ohne Ergebnis vorgeschlagen. Von Hand aktualisieren kannst du
jederzeit. Ein aus dem Quellcode gebautes Release wird beim Bauen geprüft, also nachdem du
sein Update freigegeben hast. Ein Adapter-Update auf eine schon gebaute Version sagt, was dieser Bau in ihren Images gefunden hat.

## Versionshinweise und Sicherheitsmeldungen

Unter **Versionen** auf der Seite einer Anwendung hat jede angebotene Version (außer einem
Neubau) ihre **Versionshinweise**: die Releases des Quell-Repositorys der Anwendung nach der
laufenden Version bis zur angebotenen, eingeklappt, die neuesten zuerst. Darüber stehen die
**Sicherheitsmeldungen** der Software der Anwendung selbst, von denen die laufende Version
betroffen ist.

**Woher die Quelle kommt.** Aus dem Label oder der Annotation
`org.opencontainers.image.source` des Images, das läuft, gelesen aus seiner Registry. Fehlt
sie, aus `origin` oder `homepage` des Adapters, wenn dort ein GitHub-Repository steht, und
nur für die eigene Software des Adapters: Der Adapter hat einen Dienst, oder das Image heißt
wie das Repository (eine Datenbank daneben nicht). Ein Label, das ein Repository nennt, das
die Software nur verpackt, ist nicht ihre Quelle: das der offiziellen Docker-Images
(`docker.io/library/…`, gebaut in `docker-library/…` und ähnlichen Repositorys), `bitnami/containers`
und `linuxserver/docker-…`. Dann wird der Adapter wie oben gefragt; sonst sagt die Karte,
dass das Label ein Paketierungs-Repository nennt.

Jede angebotene Version (außer einem Neubau) zeigt entweder ihre Versionshinweise oder
warum es keine gibt: keine Quelle, ein Paketierungs-Repository, eine nicht unterstützte Quelle, ein Repository ohne Releases für diese Versionen, für diese Version noch nicht
gelesen, oder warum das letzte Nachsehen fehlschlug.

**Welche Releases zu einer Version gehören.** Der Tag eines Releases nennt eine Version
(`v1.2.3`, `1.2.3`, `release-1.2.3`, `app@1.2.3`); Vorabversionen, Entwürfe und Tags, die
keine Versionen sind, bleiben weg. Eine Version wird so weit verglichen, wie der Image-Tag
sie nennt: nach dem Tag `1` kommt `2.0.0`, bis zum Tag `2` reicht jedes `2.x`. Bei mehr als
acht Releases dazwischen werden die neuesten sieben und das erste nach der laufenden
Version gezeigt, die übrigen gezählt.

**Wie sie gelesen werden.** Der führende Knoten liest sie über die Release-APIs von GitHub, GitLab.com und Codeberg.
GitHub erlaubt ohne Konto 60 Anfragen pro Stunde und Adresse. Danach liest OpsTend die
zehn neuesten Releases aus dem Atom-Feed. Fehlen den passenden Releases Versionshinweise,
sucht OpsTend im Hauptverzeichnis des Standard-Branches nach Versionsüberschriften in
`CHANGELOG.md`, `CHANGES.md` oder `HISTORY.md`. Bis zu 400 Antworten bleiben für sechs
Stunden in `cache/upstream.json`. GitHub-API-Antworten werden anhand ihres ETags erneut
geprüft. Jede Anfrage ist auf 15 Sekunden und 4 MB begrenzt.

**Nur reiner Text.** Versionshinweise sind Texte, die andere geschrieben haben. OpsTend
behält sie als reinen Text (das HTML des Feeds wird zu Text), höchstens 20.000 Zeichen pro
Release mit einem Link zum Rest, und gibt sie nur unter der Regel *autonom* einem Modell, gekürzt und als Daten
eingezäunt ([was Zorec darf](#was-zorec-darf)). Die App zeigt sie nie als
HTML: Einen kleinen Teil ihres Markdowns zeigt sie mit eigenen Elementen (Überschriften,
Aufzählungen, Zitate und GitHubs Hinweisblöcke mit einfacher Bezeichnung, Code und Links
nur zu https-Adressen, die zeigen, wohin sie führen), alles andere als Text.

**Markierte Zeilen.** Zeilen werden nach festen Stichwortregeln markiert, ohne Modell; die
Zusammenfassung der eingeklappten Hinweise nennt, was sie erwähnen:

| Markierung | Eine Zeile erwähnt (Groß- und Kleinschreibung egal) |
| --- | --- |
| Inkompatible Änderung | *breaking*, *backward(s) incompatible*, *incompatible*, *no longer supported*, *removed support*, *drop(ped/s) support*, *action required* |
| Migration | *migrate(s/d)*, *migration(s)*, *migrating*, *upgrade guide/notes/steps/instructions*, *schema change*, *manual step(s)/action/intervention*, *before upgrading* |
| Sicherheit | *security*, eine CVE- oder GHSA-Kennung, *vulnerab…*, *XSS*, *CSRF*, *SSRF*, *RCE*, *injection*, *exploit…* |

**Sicherheitsmeldungen.** Für die laufende Version fragt OpsTend den
[Schwachstellendienst](schwachstellendaten.md) nach den veröffentlichten
Sicherheitsmeldungen des Repositorys auf GitHub und den Einträgen von OSV für das Repository
beim Tag der Version, und zählt eine Lücke einmal. Der Dienst fragt GitHub und api.osv.dev
und behält jede Antwort sechs Stunden; OpsTend fragt keinen von beiden selbst. Jede sagt, welche Version sie behebt und
ob die angebotene es tut. Sie werden nur einer **genauen** Version zugeordnet: dem Label
`org.opencontainers.image.version` des Images, wenn es zum Tag passt, oder einem Tag mit
drei Zahlen. Bei einem per Digest fixierten Image mit veränderlichem Tag kann OpsTend die laufende
Version aus `org.opencontainers.image.revision` ermitteln. OpsTend prüft das Manifest gegen
seinen Digest und sucht unter den neuesten 100 Tags des GitHub-Repositorys nach genau einer
stabilen Version, die auf diesen Commit zeigt. Bei Images für mehrere Plattformen muss die
Revision im Image-Index stehen. Bleibt die Version unbekannt, zeigt die Karte das an.

Jede Sicherheitsmeldung wird beim nächsten [Sicherheitsscan](sicherheit.md) ein
**Befund** der Anwendung, von derselben Art wie die des Image-Scans: sortiert mit den
anderen nach dem KEV-Katalog, EPSS und danach, ob das Internet die Anwendung erreicht.
Konnten die Sicherheitsmeldungen nicht gelesen werden, bleiben die bisher bekannten Befunde.

**Was sich an Updates ändert.** Eine Sicherheitsmeldung installiert nie etwas, das sich
nicht ohnehin installieren würde:

- Ein angebotenes Update, das eine behebt, sagt das in seinem Grund (*Behebt die
  Sicherheitsmeldungen …*). Es ist ein Sicherheitsupdate: Ob es auf das Wartungsfenster
  wartet, folgt der
  [Einstellung für Sicherheitsupdates](betrieb.md#wann-sicherheitsupdates-installiert-werden);
  standardmäßig wartet eine nachweislich ausgenutzte Lücke nicht. Ob es sich von selbst
  installiert oder fragt, bleibt wie oben beschrieben.
- Eine neuere oder Hauptversion, die nur ein Mensch wählt und die eine Sicherheitsmeldung
  behebt, die kein anderes Angebot behebt, wird als Auftrag vorgeschlagen, **der immer auf
  deine Freigabe wartet**, mit dem, was er behebt, und dem Rat, zuerst ihre
  Versionshinweise zu lesen. Dieselbe Einstellung kann ihn dringend machen; er
  installiert sich trotzdem nie von selbst. *Nicht von selbst anbieten* schaltet das ab.

**Ohne Internet.** Sonst hängt nichts davon ab: Die Suche nach neuen Versionen arbeitet wie
bisher, und die Karte sagt, warum es keine Hinweise oder Sicherheitsmeldungen gibt (*Die
Versionshinweise konnten nicht abgerufen werden: …*, *GitHub kennt kein Repository …*,
*Die Quelle der Versionshinweise … wird nicht unterstützt*).

## Adapter-Updates

Eine Anwendung behält die Definition des [Adapters](../adapters.md), mit der sie
installiert wurde: was sie erreichen darf, ihre Prüfungen, Befehle, Ressourcen, Volumes,
Dienste und Dateien. Ein Image-Update tauscht nur Images aus, ein neuerer Adapter (eine
neue Einstellung, ein weiterer Host, den ihre Software erreichen muss) käme also nie bei
ihr an. Hat der Katalog eine neuere Version des Adapters der Anwendung (einen mit OpsTend
gelieferten oder einen, den eine Person importiert und freigegeben hat), bietet ihre Seite
unter **Versionen** ein **Adapter-Update** an: die Adapter-Version, mit der sie läuft, die
angebotene und in einfachen Worten, was sich ändert:

- Images, nach Tag und Digest, und neue oder entfernte Dienste;
- neue und entfernte Einstellungen, mit dem Wert, mit dem jede neue beginnt;
- Hosts, die sie zusätzlich oder nicht mehr erreichen darf, das Internet, das lokale Netz;
- neue oder entfernte Ports und wie sie erreichbar sind, neue Volumes und nicht mehr
  genutzte Volumes;
- Geräte und Capabilities, Ressourcen, Prüfungen, Befehle und Konfigurationsdateien.

Die Freigabe baut die Anwendung aus der neuen Definition neu auf und behält, was dir
gehört: die Werte deiner Einstellungen, die Geheimnisse, die OpsTend erzeugt hat, die
Daten-Volumes, den Host, die feste Adresse, ihre Wege zu anderen Anwendungen und jede
Wahl, die du gegenüber der alten Definition getroffen hast (ein weiterer Host, den sie
erreichen darf, mehr Speicher, wie ein Port erreichbar ist, ein geschlossener Port). Eine
Einstellung, die die neue Version nicht mehr hat, fällt weg; eine, deren Art sich
geändert hat (etwa Text, der zu einer Auswahl wurde), geht auf den neuen Standard zurück.
Die Vorschau sagt beides. Ein Geheimnis, das die neue Version hinzufügt, erzeugt oder
setzt OpsTend zusammen, wie bei der Installation.

Es läuft [wie jedes Update](#wie-ein-update-ablauft): ein Backup, zuerst die neue
Definition auf einer Kopie der Daten, dann das Umschalten, die Prüfungen und bei einem
Fehler die Rückkehr zur alten Definition, ihren Images und den Daten von kurz davor.

**Aus dem Quellcode gebaute Images.** Ein Dienst, den der Adapter aus dem Quellcode baut,
hat keinen Digest in einer Registry: Das Angebot nennt sein Image mit der ID, die der Build
erzeugt hat (`name:tag@sha256:…`, der Build in der Sandbox der neuen Version), und sagt,
aus welchem Commit welches Repositorys es gebaut wird. Bevor die Kopie erprobt wird, wird
genau dieses Image von einem Host, der es hat, auf den Host der Anwendung gebracht. Hat es
kein Host mehr oder wurde die Version nie gebaut, wird der Commit des Adapters zuerst auf
dem Host der Anwendung gebaut (ein Build derselben Quelle, der dort schon liegt, wird
wiederverwendet). Ein Image aus einer Registry im selben Adapter braucht weiterhin seinen
Digest, wie bisher.

**Was die Kopie erreichen darf.** Die Kopie der neuen Definition bekommt den Weg nach
außen, den **die neue Definition** beschreibt, nicht die alte: Software, die einen Host
braucht, den nur die neue Version nennt (der Modelldienst lädt ClamAV-Signaturen von
`database.clamav.net`, wenn seine Einstellung `malware_scan` an ist), würde auf einer
Kopie ohne ihn scheitern, und der Test sagte nichts aus. Dieser Weg nach außen ist nie
mehr als das, was du freigibst: Eine Definition, die mehr erreichen darf als die
Anwendung vorher, wartet immer auf eine Person (siehe unten), und die Kopie erreicht
weiterhin nie das lokale Netz, den Host oder andere Anwendungen. Einen Host, den die neue
Definition nicht mehr nennt, erreicht die Kopie auch nicht.

**Wann es sich von selbst installiert.** Dieselben Regeln wie für Images, je nachdem, was
sich ändert:

| Was sich ändert | Installiert |
| --- | --- |
| Nur Images innerhalb von Fehlerbehebungen (oder ein neuer Digest) und Prüfungen | von selbst im Wartungsfenster, nach der Regel für Korrekturen |
| Mehr Weg nach außen (ein Host, das Internet, das lokale Netz), ein von außen erreichbarer Port, ein Gerät oder eine Capability | **immer erst nach deiner Freigabe**, wie eine neue Hauptversion |
| Alles andere (Einstellungen, Ressourcen, wegfallende Ports, Dateien) | nach der Regel für Upgrades, die standardmäßig fragt |

*Immer fragen* und *Nicht von selbst anbieten* an der Anwendung gelten, ebenso der
Notschalter. Ein Adapter-Update, das nicht funktioniert hat, wird nicht von selbst erneut
versucht.

**Neben Image-Angeboten.** Ein Adapter-Update ersetzt die Image-Angebote, die es abdeckt:
Für einen Dienst, dessen Image es ändert, wird nur das Adapter-Update angeboten. Für einen
mit OpsTend gelieferten Adapter wird kein Image für sich angeboten, solange ein
Adapter-Update wartet: Die Images eines Systemdienstes (der Modelldienst, das KI-Gateway,
der Schwachstellendienst, der öffentliche Eingang, OpenBao) werden zusammen in
den Versionen erprobt, die der Adapter nennt, und ein späteres Image wird angeboten,
sobald die Anwendung mit dieser Version des Adapters läuft. Für einen eigenen Adapter
werden Images von Diensten, die das Adapter-Update unverändert lässt, weiter angeboten.
Ein Image, das neuer ist als das des neuen Adapters (ein früheres Image-Update ging
darüber hinaus), wird behalten, und die Vorschau sagt das.

**Genaue Bytes.** Die Vorschau nennt jedes Image mit seinem Digest. Ein Adapter, der ein
Image nur über seinen Tag benennt, bekommt den Digest von der Registry, wenn OpsTend nach
neuen Versionen sucht; bis dahin sagt das Angebot, dass zuerst gesucht werden muss. Die
Freigabe gilt für die Adapter-Version und diese Digests: Hat der Katalog bis dahin eine
andere Version oder wird ein Image mit einem anderen Digest angeboten, ist die Vorschau
veraltet, und nichts ändert sich.

**Nicht angeboten**, wenn die neue Version ein Volume nicht mehr hat, das Daten der
Anwendung hält, oder einen Wert für eine neue Einstellung ohne Standard braucht; das
Angebot sagt warum und was zu tun ist. **Einstellungen** einer Anwendung sind die der
Version, mit der sie läuft: Eine Einstellung, die erst eine neuere Version hat, wird mit
*Aktualisiere die Anwendung zuerst auf Adapter-Version …* abgelehnt.

**Systemdienste.** Nach einem Adapter-Update (und nach einer Änderung der Einstellungen,
einer Wiederherstellung oder einem Umzug) liest OpsTend die Verbindung des
[Modelldienstes](../model-service.md), den Zorec nutzt, neu ein, wie nach seiner
Installation, ebenso die des
[Schwachstellendienstes](schwachstellendaten.md#https). Für den Schwachstellendienst
auf einfachem HTTP ist das Adapter-Update der Wechsel zu HTTPS auf seiner Karte:
derselbe Auftrag, der auch seine Verbindung einliest und den Scan darauf umstellt.
Unter der Regel *autonom* trägt dieser Auftrag die Prüfung, auf der er beruht, und
installiert nur die geprüfte Version mit den geprüften Images; eine Version, die Zorec
angepasst hat, wartet hier auf eine Person.

## Wie ein Update abläuft

1. Die Anwendung wird [gesichert](backups.md).
2. Die neue Version startet **in einer abgekapselten Sandbox auf einer Kopie dieser
   Daten** und muss die Prüfungen der Anwendung bestehen und laufen bleiben. Eine
   Datenbank-Migration, die fehlschlägt, schlägt hier fehl. Die laufende Anwendung wird
   nicht angefasst (siehe [was die Kopie erreichen darf](#was-die-kopie-erreichen-darf)).
3. Noch ein Backup, nach dem die Anwendung angehalten bleibt, damit dazwischen nichts
   geschrieben wird.
4. Die neue Version startet und wird erneut geprüft.
5. Schlägt das fehl, setzt OpsTend dieses letzte Backup zurück und **genau die Images,
   die vorher liefen**, erkannt am Digest, nicht an dem, worauf ihre Tags bis dahin zeigen.

Geänderte [Einstellungen](../adapters.md#commands-and-settings) und ein eigenes Image für
den öffentlichen Eingang werden genauso erprobt.

**Eine gestoppte Anwendung** wird ebenfalls aktualisiert und bleibt gestoppt; die Vorschau
sagt das. Die neue Version wird trotzdem zuerst an einer Kopie erprobt. Danach werden die
Container aus ihr angelegt, aber nicht gestartet, die Schritte 3 und 4 entfallen also.
Einstellungen, die über eine Aktion weitergegeben werden, und die Prüfungen der Anwendung
selbst folgen, wenn jemand sie startet. Von sich aus aktualisiert OpsTend eine gestoppte
Anwendung nie.

Wer eine Anwendung eine Zeit lang anhält, kann sagen, warum
(`POST /api/workloads/{id}/actions` mit `"action": "stop"` und einem `reason`). Die
Vorschau ihres nächsten Starts nennt dann, wer sie wann mit welchem Auftrag gestoppt hat,
und diesen Grund, damit niemand sie versehentlich in einen laufenden Test hinein startet.
Fehlt der Grund, sagt sie auch das.

**Wenn keine Erprobung möglich ist.** Eine Anwendung, deren Downloads (Volumes mit
`backup: false`, etwa die Modelle einer KI-Engine) kein zweites Mal auf ihren Host passen,
lässt sich nicht an einer Kopie erproben: Die Kopie müsste sie noch einmal auf dieselbe
Platte herunterladen. Dann ändert sich nichts, und das Update sagt *Eine Erprobung an einer
Kopie war nicht möglich* und warum (zum Beispiel *Eine Kopie braucht 36.0 GB; der Host hat
20.0 GB frei und hält 2.0 GB davon für seine Anwendungen frei.*). Es bietet **Ohne
Erprobung aktualisieren** an. Dieser Auftrag sagt das in seiner Vorschau, wartet auf eine
Person und wird nie von der Richtlinie, von Zorec oder einer anderen KI, von einem
API-Token oder über einen Link in einer Nachricht freigegeben: Nur eine bei OpsTend
angemeldete Person kann ihn freigeben. Die Backups vor dem Update (Schritt 1 und 3) und
das Zurückgehen bei einem Fehler (Schritt 5) bleiben, wie sie sind. Passen die Downloads,
wenn er läuft, wird trotzdem erprobt.

**Wenn der Server keinen Speicher für die Kopie hat.** Die Kopie läuft neben der
Anwendung. Bevor etwas gebaut, geladen oder gesichert wird, vergleicht OpsTend den
Speicher, den die Anwendung gerade belegt, plus 256 MB mit dem, was auf ihrem Server frei
ist. Passt es nicht, wird nichts geändert, und der Auftrag nennt beide Zahlen. Gib
Speicher auf dem Server frei, oder stoppe die Anwendung, aktualisiere sie und starte sie
wieder. Über die neue Version sagt das nichts; es zählt deshalb nicht dazu, dass OpsTend
sie irgendwann aufgibt. Änderungen an Einstellungen werden nicht geprüft: Bei einer
gestoppten Anwendung lassen sie sich nicht vornehmen. Geprüft wird dort, wo Podman die
Anwendung auf dem Server selbst betreibt; gemeinsam genutzter Speicher zählt mit, wo der
OpsTend-Agent dort ihn nennen kann, das, was der Kernel für die Anwendung hält, nicht.
Lässt sich eine der Zahlen nicht lesen, läuft die Probe wie gewohnt.

**Proxmox-Container** werden an einer Kopie erprobt, die das Internet nicht erreicht, und ihre Updates warten auf einen Menschen ([so geht das](backups.md#anwendungen-in-proxmox-containern)).

**Die Daten bleiben für die Anwendung schreibbar.** Jeder Container läuft in einem
eigenen User-Namespace (`--userns=auto`), und seine Dateien gehören Host-IDs aus dem
Bereich, den Podman ihm gab. Ein neu angelegter Container (ein Update, das Zurückgehen,
Anhalten und Starten, ein Neuaufbau) kann einen anderen Bereich bekommen, weil
zwischendurch frei gewordene Bereiche verschieben, wo der nächste hinpasst. Darum legt
OpsTend den Container an, verschiebt die Dateien des Volumes vom aufgezeichneten Bereich
in den neuen (jede Datei behält ihren Benutzer und ihre Gruppe im Container,
Set-ID-Bits, Datei-Capabilities und ACLs kommen mit) und startet ihn erst dann. Bis
dahin ist das Volume für jeden Container verschlossen, damit ein Start dazwischen (etwa
nach einem Neustart) nicht neben halb verschobene Dateien schreibt. Endet der Auftrag
dazwischen (der Host startet neu, sein Agent hält an), zeigt die Anwendung
„fehlgeschlagen“, und jemand muss sie starten: Der Start macht zuerst die Verschiebung
fertig und öffnet das Volume (einen Container, den Podman beim Hochfahren gestartet hat,
hält er dafür an). Von selbst tut OpsTend das nach so einem Absturz noch nicht. Nach
Schritt 4 schreibt und löscht eine kurze Prüfung als Root des Containers eine Datei in
jedem Volume; scheitert das, gilt das Update als fehlgeschlagen und geht zurück
(Schritt 5). Wo nichts den Bereich aufgezeichnet hat (Daten, die schon einem Bereich
gehören, den niemand festgehalten hat), ändert OpsTend nichts und sagt das. Solche Daten
hat ein OpsTend vor dieser Änderung hinterlassen: Fällt eine Anwendung dann bei ihren
Prüfungen durch, schaut OpsTend in ihre Volumes und bietet, wo alle Dateien einem
früheren Bereich gehören, den es am Ordner des Volumes erkennt, den Auftrag **… seine
Daten zurückgeben** an. Seine Vorschau nennt jedes Volume mit Anzahl und Größe der
Dateien; er wartet immer auf eine Person, gleich was die Richtlinie sagt. Der Auftrag
hält die Anwendung an, verschiebt die Dateien wie ein Update in ihren Bereich (jede
behält ihren Benutzer im Container), startet sie und prüft, dass sie schreiben kann. Wo
die Dateien in keinen einzelnen Bereich passen, wird nichts angeboten; das neueste
Backup wiederherzustellen gibt den Daten den richtigen Besitzer.

## Was die Kopie erreichen darf

Die Kopie bekommt **denselben Weg nach außen wie die Anwendung, und nicht mehr**:

| Die Anwendung im Betrieb | Die Kopie |
| --- | --- |
| Kein Internet | kein Internet |
| Nur die Hosts ihrer Erlaubnisliste | dieselben Hosts, über einen eigenen ausgehenden Proxy mit derselben Erlaubnisliste und demselben Image |
| Das Internet | das Internet |
| Darf Geräte in deinem lokalen Netz erreichen | nie: kein lokales Netz, kein VPN |

Nie den Host selbst, nie andere Anwendungen, kein offener Port, kein Gerät. Software, die
bei ihrem ersten Start lädt, was sie braucht, etwa der [Modelldienst](../model-service.md)
beim Laden seines Modells, braucht diesen Weg nach außen, um überhaupt zu starten. Was die
Kopie erreichen kann, darf die freigegebene Anwendung ohnehin erreichen; die Kopie fügt
also kein Risiko darüber hinaus hinzu. Es heißt aber, dass die Kopie dort tun kann, was
die Anwendung tut: Software, die über einen erlaubten Host Mails oder Nachrichten sendet,
kann sie auch aus der Kopie senden, während der Test läuft.

**Downloads, die sie schon hat.** Volumes, die der Adapter von Backups ausnimmt
(`backup: false`), enthalten Inhalte, die die Software erneut laden kann, etwa Modelle.
Die Kopie bekommt eine Kopie davon von der laufenden Anwendung, auf demselben Host, und
lädt so keine Gigabytes erneut. Dafür braucht es ihre Größe noch einmal auf dem Host,
solange der Test läuft; die Kopie hält an, bevor weniger als 10 % der Festplatte
(mindestens 2 GB) frei blieben, und dann schlägt der Test fehl, ohne dass sich etwas
geändert hat. Ein Volume, das die Anwendung nicht hat, bleibt leer, und die neue Version
lädt, was sie braucht. Die Kopie schreibt nur in ihre eigene Kopie; alles davon wird
danach entfernt: Container, ausgehender Proxy, Netze, Geheimnisse und Volumes.

**Auf einen ersten Start, der lange dauert,** wird gewartet wie bei der Installation: so
lange, wie ihr Download bei 1 MB/s braucht, plus eine halbe Stunde (siehe
[Adapter](../adapters.md#a-first-start-that-takes-long)). Der Auftrag sagt, wie weit er
ist.

Eine Version, die nicht funktioniert hat, wird nicht von selbst erneut versucht. Sie
erscheint unter **Betrieb → Braucht dich** mit der Log-Zeile, die den Grund nennt, und du
kannst sie erneut versuchen.

**Ein Test, der nicht stattfinden konnte**, sagt nichts über die Version. Bricht die
Verbindung zu dem Host ab, der das Backup aufbewahrt, holt OpsTend die Daten noch
einmal, bis zu 10 Minuten lang (siehe [Backups](backups.md)). Bleibt der Host weg, wird
nichts geändert, der Auftrag sagt es, und OpsTend versucht dieselbe Version von selbst
wieder, insgesamt dreimal. Nach dem dritten Mal wartet es auf dich: **Betrieb → Braucht
dich** sagt, warum, und du startest das Update unter **Versionen** erneut, sobald beide
Hosts da sind.

## Beispiel aus dem Lab

Ein Adapter, von einem Modell geschrieben, Miniflux mit Postgres, aktualisiert von 2.2.3
auf 2.3.5: Die Datenbank wurde von Schema 99 auf 135 migriert, und alle Daten blieben
erhalten; Sandbox-Test, Backup und Umschalten dauerten 80 Sekunden. Postgres 19 für
dieselbe Anwendung wurde in der Sandbox gestoppt, weil es Daten nicht lesen kann, die
Postgres 17 geschrieben hat; die laufenden Container wurden nie angefasst.

## Autonome Updates

Steht **Updates installieren** auf *autonom*, wird jede angebotene Version zuerst **auf einer
Kopie der Daten geprüft**, und eine Version, die besteht, wird im Wartungsfenster von selbst
übernommen, mit einem Bericht. Die Wahl gilt je Anwendung; unter **Einstellungen,
Anwendungen** steht die Vorgabe für neue (`GET`/`PUT /api/apps/update-default`). Drei
Schalter erweitern sie, alle anfangs aus: *auch neue Hauptversionen*, *auch wenn sie
mehr darf* (diesen schaltet nur ein Administrator ein, nie eine KI) und *auch Korrekturen
mit markierter Zeile in den Hinweisen*. Solange ein Knoten
noch ein älteres OpsTend ausführt, wirkt *autonom* wie *automatisch*, und die Endpunkte der
Prüfungen antworten mit `409`.

**Die sechs Schritte.** Jede Prüfung ist ein eigenes Dokument
(`GET /api/workloads/{id}/reviews`), zu sehen im Reiter **Versionen** der Anwendung:

| # | Schritt | Ohne Modell | Mit Zorecs Modell |
| --- | --- | --- | --- |
| 1 | Gefunden | die genauen Images, per Digest | dasselbe |
| 2 | Hinweise | Zeilen nach den Stichwortregeln markiert; bei einer neueren Version wartet eine markierte Zeile auf dich | dasselbe, und die Hinweise werden in ein Formular gelesen: Brüche, Schritte von Hand, neue Einstellungen, Verschobenes, Migrationen, jeweils mit ihrer Zeile zitiert; was es nennt, wartet auf dich, auch bei einer Korrektur |
| 3 | Funktion | Sicherung, die neue Version auf einer Kopie, die Prüfungen des Adapters, Proben gegen die laufende Version und die Kopie | dazu Proben, die Zorec wählt, und ein Urteil über die Protokolle der Kopie |
| 4 | Sicherheit | Rechte mit der laufenden Version verglichen, Image-Scan, neue Befunde | dasselbe; die Regeln entscheiden |
| 5 | Adapter | übersprungen | wenn Schritt 3 scheiterte: bis zu drei neue Versionen des Adapters (`<version>+zorec.<n>`), Schritte 3 und 4 mit jeder erneut |
| 6 | Plan | das Urteil nach festen Regeln | dasselbe |

**Das Urteil** folgt festen Regeln, nie einem Modell allein. *Bestanden*: Versuch,
Prüfungen und Proben bestanden, keine weiteren Rechte, kein neuer Befund ab *hoch* (oder
bekannt ausgenutzt), kein Schritt von Hand und keine neue Pflichteinstellung genannt.
*Wartet*: Etwas braucht einen Menschen (weitere Rechte oder eine Hauptversion ohne ihren
Schalter, ein Schritt von Hand, eine neue Einstellung, ein neuer Befund, ein Modell, das
Fehler in den Protokollen fand, kein Versuch möglich). *Gescheitert*: Der Versuch, eine
Prüfung oder eine Probe scheiterte, und kein angepasster Adapter half.

**Stichwortregeln und Modell ergänzen sich.** Die Stichwortregeln laufen mit und ohne
Modell. Ein Modell kann einen Grund zum Warten hinzufügen, nie einen wegnehmen: Eine Zeile,
die die Regeln in den Hinweisen einer neueren Version markieren, wartet auf dich, auch wenn
das Modell nichts nennt. Die Regeln unterscheiden einen Schritt nicht von einer Korrektur;
eine Zeile wie „Fixed an upgrade failure of migration 127“ wartet also auch. Auch
eine Korrektur wartet wegen einer markierten Zeile. Das kostet Fehlalarme; mit dem Schalter
*auch Korrekturen mit markierter Zeile in den Hinweisen* wird eine solche Zeile einer
Korrektur nur gezeigt, und ein Schritt von Hand kann übersehen werden. Einschalten
kann ihn nur eine angemeldete Person, keine KI und kein Token; ausschalten kann ihn jeder,
der die Regel ändern darf. Der Bericht sagt, welche Wahl galt. Eine Bedingung ohne Stichwort („setze X, um Y zu behalten“) findet nur ein
Modell, das sie nennt. Dass eine Prüfung wartet, weil das Modell etwas genannt hat, belegen
automatische Tests mit aufgezeichneten Hinweisen; ein Lauf mit einem echten Modell hat es
noch nicht gezeigt.

**Nicht ganz gelesene Hinweise warten.** Sind die Hinweise eines Releases länger, als
OpsTend behält, oder wurden Releases dazwischen ausgelassen, wartet die Prüfung auf dich und
nennt, was nicht gelesen wurde, auch bei einer Korrektur. Gab es gar keine Hinweise, sagt der
Bericht das, und die Prüfung wartet nicht. Ein Modell bekommt höchstens 12.000 Zeichen je
Release und 24.000 insgesamt; was es nicht gelesen hat, wird genannt, und die Stichwortregeln
lesen es trotzdem.

**Proben** haben feste Arten: `http` (ein GET mit erwartetem Status und Text), `tcp`,
`command` (eine der eigenen Prüfungen des Adapters, nie ein freier Befehl), `page` (die
Startseite und bis zu zehn Links in der Anwendung, die sie nennt, jeweils unter 500) und
`same` (gleicher Status und gleiche Form bei laufender Version und Kopie). Höchstens zwanzig;
jede läuft aus dem eigenen Netz der Anwendung, gegen die Kopie und, nur lesend, gegen die
laufende Anwendung. Weiterleitungen werden nicht verfolgt.

Eine neue Version kann einen Dienst von HTTP auf HTTPS umstellen. Eine Probe folgt ihm nur,
wenn der alte Port weg ist, der Dienst in der neuen Version genau einen TCP-Port hat und
dieser über HTTPS mit einem Zertifikat der Stelle antwortet, die der Dienst selbst nennt
(Aktion `connection` des Adapters). Der Bericht nennt dann Port und Protokoll. In jedem
anderen Fall scheitert die Probe, und eine Person entscheidet; so auch in
Proxmox-Containern, wo OpsTend nur HTTP probiert.

**Die Übernahme.** Eine bestandene Prüfung plant den Update-Auftrag von heute für das
nächste Wartungsfenster. Er behält seine Kategorie (Korrekturen oder neuere Versionen);
die Richtlinie gibt ihn wegen der Prüfung frei, während Notaus, Budgets, Wartezeiten und
das Fenster weiter gelten. Wo diese Kategorie nur meldet, wird nichts übernommen. Zu seiner
Zeit läuft der Auftrag wie jedes Update: Sicherung, die neue Version **noch einmal** auf
einer Kopie, Umschalten, Prüfungen, Zurückgehen bei einem Fehler. Eine zurückgenommene
Version wird nicht von selbst wieder übernommen: Für sie entsteht weder eine neue Prüfung noch ein neuer Übernahme-Auftrag, und warum sie nicht lief, steht beim Angebot. Auch die Prüfung selbst beginnt im Wartungsfenster, weil das Backup für ihren Probelauf die Anwendung kurz anhält. Unter `autonomous` wird ein Adapter-Update, dessen Images aus dem Quellcode gebaut werden, wie jedes andere übernommen, und zwar mit genau den Images, die der Probelauf benutzt hat: Bei der Übernahme wird nichts gebaut. Fehlt eines davon, oder haben sich seit der Prüfung die Version, die Anwendung oder ihre Einstellungen geändert, ändert sich nichts, und die Prüfung wartet und sagt warum. Unter den anderen Regeln baut eine solche Übernahme fehlende Images neu und wartet deshalb auf eine Person. An der Prüfung kannst du **jetzt
übernehmen**, sie auf eine spätere Zeit **verschieben** oder **anhalten**
(`POST …/reviews/{review}/plan`, Operator); ein Administrator **gibt** eine wartende
Prüfung **frei** (`POST …/approve`). *Update ohne Versuch* bleibt die Entscheidung eines
Menschen, der in OpsTend angemeldet ist.

**Ein angepasster Adapter** behält seine ID und Herkunft, nutzt genau die geprüften Images
und darf keine anderen nennen. Die Richtlinie gibt ihn (Protokoll `adapter.approve`,
Akteur `zorec`) nur für das Update dieser Anwendung frei, und nur wenn die Prüfung mit ihm
bestand. Ein in deinem Cluster geschriebener Adapter bekommt dann diese Version; ein in
OpsTend eingebauter bleibt, wie er ist, die Anwendung läuft mit der angepassten Definition,
und die nächste Version der Quelle gilt wieder.

### Was Zorec darf

- **Als Daten lesen:** Versionshinweise, die Protokolle der Kopie, die Antworten der
  Proben, auf eine feste Länge gekürzt und als nicht vertrauenswürdiger Text eingezäunt.
  Während einer Prüfung hat Zorec kein Werkzeug.
- **In Formularen antworten:** das Hinweisformular, eine Liste von Proben, ein Urteil über
  Protokolle, ein Adapterentwurf. Ein Eintrag zählt nur, wo er eine echte Zeile oder einen Teil davon zitiert;
  eine Probe nur, wenn sie zu ihrer Art und zur Anwendung passt. Eine Antwort, die zweimal
  nicht passt, zählt als keine, und der Schritt geht wie ohne Modell weiter.
- **Nie:** eine Shell auf einem Host, eine Anfrage außerhalb der Anwendung, eine Änderung
  an der laufenden Anwendung, die Freigabe von *Update ohne Versuch*, eine Änderung der
  eigenen Regel.
- **Welches Modell:** wie beim Entwerfen von Adaptern (**Einstellungen, KI**): ein Modell
  außerhalb deines Netzes nur mit der Erlaubnis, Flottendaten hinauszuschicken. Eine
  Prüfung mit Modell zur Zeit; der Bericht nennt das Modell nur, wenn die Prüfung
  mindestens eine seiner Antworten verwendet hat.

**Benachrichtigungen** sagen, wenn ein Update auf dich wartet, übernommen oder
zurückgenommen wurde (mit dem, was eine Version mehr darf), und, wenn du es einschaltest,
wenn eines geplant ist ([Benachrichtigungen](../notifications.md)). KI-Programme können
Prüfungen auflisten, lesen und eine vorbereiten (`list_update_reviews`,
`get_update_review`, `prepare_update_review`); ein Mensch startet sie.

## Grenzen heute

- Die Anwendung ist zwischen Schritt 3 und dem Ende von Schritt 4 nicht verfügbar.
- Die Prüfungen und Proben entscheiden. Eine neue Version, die antwortet, sich aber dort
  falsch verhält, wo keine Probe hinsieht, fällt nicht auf.
- Schritte, die ein Hersteller zwischen Versionen von Hand verlangt, führt OpsTend nicht
  aus: Lies vor neueren Versionen und Hauptversionen die Versionshinweise unter **Versionen**.
  Unter *autonom* wartet eine Prüfung, die einen solchen Schritt findet, auf dich.
- Versionshinweise stammen aus öffentlichen Repositorys auf GitHub, GitLab.com und Codeberg.
  Changelogs brauchen Markdown-Versionsüberschriften. Sicherheitsmeldungen benötigen eine
  genau bekannte laufende Version.
- Images werden über die Tags ihrer Registry gefunden; Software ohne Versions-Tags bekommt
  nur Neubauten.
