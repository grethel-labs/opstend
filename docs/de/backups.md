# Backups von Anwendungen

[English](../backups.md) · **Deutsch** · [Français](../fr/sauvegardes.md) · [Italiano](../it/backup.md) · [Español](../es/copias-de-seguridad.md)

OpsTend sichert die Daten jeder installierten Anwendung, deren Adapter Daten zum Behalten
markiert, weist nach, dass sich die Backups wiederherstellen lassen, und kann eine
Anwendung auf jedes davon zurücksetzen.

## Was passiert, und wann

| | Standard |
| --- | --- |
| Wie oft | jede Nacht (zwischen 01:00 und 05:00 in der Zeitzone des Wartungsfensters) |
| Wo | auf einem anderen gesunden Host: dem, der schon frühere Backups hat, sonst einem am selben Standort |
| Wie lange | die neuesten 3 geplanten Backups; 1 von vor einer Wiederherstellung; manuelle, bis du sie löschst. Das neueste Backup, das einen Wiederherstellungstest bestanden hat, bleibt immer |
| Wiederherstellungstest | das neueste Backup einmal pro Woche |

Ändern kannst du das je Anwendung unter **Sicherungen** auf ihrer Seite. Ein Backup, das
mehr als ein Intervall überfällig ist, etwa weil die Rechner nachts aus waren, läuft
sofort. Geplante Backups und Tests folgen den Regeln der Automatisierung (Kategorie
*backup*, standardmäßig automatisch); der Notschalter hält sie an.

## Wie ein Backup entsteht

1. Was sich seit dem vorigen Backup geändert hat, wird kopiert, während die Anwendung läuft.
2. Die Anwendung hält an, nur was sich seit Schritt 1 geändert hat, wird kopiert, und sie
   startet wieder.
3. Der Host, der die Backups aufbewahrt, speichert sie mit [restic](https://restic.net) in
   einem Repository nur für diese Anwendung. Die Anwendung läuft dann schon wieder.

So ist die Kopie stimmig, auch bei Datenbanken, und der Halt ist kurz: 0,8 Sekunden für
eine Postgres-Datenbank mit 67 MB im Lab. Die Zeit wächst damit, wie viel sich während der
ersten Kopie ändert, und mit der Zahl der Dateien.

**Danach sieht OpsTend nach, ob die Anwendung wieder gestartet ist**, bis zu 30 Sekunden
lang: Jeder Container muss dreimal nacheinander laufend gesehen werden, ohne dazwischen neu
gestartet zu sein. Gelingt das nicht, bleibt das Backup trotzdem erhalten, vollständig und
wiederherstellbar, und der Auftrag scheitert und sagt, dass die Anwendung aus ist. Ihr
Gesundheitsstand zeigt das sofort, und sie wird deswegen nicht erneut gesichert. Die Kopie
nach außen folgt wie gewohnt.

**Ist der andere Host kurz nicht da**, zum Beispiel weil OpsTend dort für sein eigenes
Update neu startet, wird dieselbe Kopie von vorn wiederholt. Solange die Anwendung
läuft, versucht OpsTend es 10 Minuten lang. Ist sie für die letzte Kopie angehalten, gilt
eine Grenze für den ganzen Halt und alle Volumes: Sobald ein Versuch scheitert, beginnt
OpsTend 2 Minuten lang neue Versuche und nicht länger; ein laufender Versuch wird nicht
abgebrochen. Der Halt kann also diese 2 Minuten und das Kopieren selbst dauern. Dann
startet die Anwendung wieder wie zuvor, und der Auftrag sagt, dass die Kopie nicht zustande
kam. Dasselbe gilt, wenn eine Anwendung auf einen anderen Host umzieht.

Kann kein anderer Host ein Backup aufbewahren, bleibt es auf dem eigenen Host der
Anwendung. Der Auftrag, der es gemacht hat, sagt das in seinem Ergebnis, und ob der zweite
Host nur weg ist oder es keinen gibt. Der Abschnitt **Backups** der Anwendung sagt dasselbe.
Ein solches Backup übersteht den Verlust dieses Rechners nicht.

Übernimmt ein Speicherort außerhalb die Kopie von selbst, sagt der Auftrag stattdessen, dass die Kopie folgt.

Während OpsTend sein eigenes OpenBao für ein Backup oder ein Update anhält, warten Aufträge, die ein Geheimnis brauchen, mit dem Start; und dieser Auftrag wartet auf die, die schon laufen (höchstens 2 Stunden).

**Jedes Backup fügt nur Geändertes hinzu.** Nur Geändertes geht über das Netz, und restic
speichert Daten, die schon im Repository sind, nur einmal. Sieben nächtliche Backups eines
Volumes von 1,3 GB, in dem sich wenig ändert, brauchen etwa 1,3 GB im Repository (weniger,
da restic komprimiert) und 1,3 GB für das neueste Backup als einfache Dateien (siehe
unten), dazu das Geänderte - nicht siebenmal 1,3 GB. Neben jedem Backup zeigt die
Anwendung die Größe seiner Daten und wie viel davon zum ersten Mal gespeichert wurde. Das
erste Backup einer Anwendung auf einem Host überträgt und speichert alles, ebenso das
erste, nachdem die Anwendung auf einen anderen Host umgezogen ist.

Fehlt restic, wird es aus den Paketen des Hosts installiert. Ein aufbewahrender Host, auf
dem es nicht zu haben ist oder auf dem ein älteres OpsTend läuft, bewahrt wie bisher volle
Kopien als einfache Dateien auf.

**Verschlüsselt.** Das Repository ist mit einem Passwort verschlüsselt, das OpsTend mit
dem ersten Backup der Anwendung erzeugt und wie jedes Geheimnis versiegelt aufbewahrt, in
seinem eigenen Speicher, auch wenn [OpenBao](geheimnisse.md) die Geheimnisse der Anwendung
hält. Der aufbewahrende Host bekommt es nur für jeweils einen Vorgang und speichert es
nie; ein Backup, das nicht das neueste ist, lässt sich deshalb nicht allein von der
Festplatte dieses Hosts lesen.

**Gesund gehalten.** Nach jedem Backup prüft restic das Repository auf dem aufbewahrenden
Host: seinen Aufbau und dass die Daten vorhanden sind, ohne sie zurückzulesen. Ein
beschädigtes Repository nimmt ein neues Backup ohne Meldung an und lässt weg, was es schon
zu haben glaubt; ohne die Prüfung sähe dieses Backup gesichert aus und hätte Lücken. Wird
ein Backup gelöscht, von Hand oder weil es älter ist als das, was behalten wird,
verschwinden sein Snapshot und die Daten, die kein anderes Backup braucht. Der
Wiederherstellungstest liest die Daten des Backups selbst.

**Ein beschädigtes Repository wird beiseitegelegt.** Findet die Prüfung nach einem Backup
das Repository auf dem aufbewahrenden Host beschädigt, benennt OpsTend es unverändert um
(`.repository-damaged-<time>`), legt ein neues an und schreibt das neueste Backup vollständig
aus `.current/` hinein: Die Anwendung wird nicht noch einmal angehalten. Die Seite der
Anwendung und eine Benachrichtigung nennen den Rechner und den Platz, den das alte belegt,
und das Prüfprotokoll hält es fest. Ältere Backups werden weiterhin daraus gelesen. Keine
Regel entfernt davon etwas; du kannst sie einzeln löschen oder alles auf einmal mit
**Beschädigte Sicherungen löschen**, wobei genannt wird, welche Sicherungen nur dort liegen.

Stattdessen schlägt das Backup fehl und nichts wird verschoben, wenn neben dem alten
Repository nicht genug Platz für ein vollständiges Backup ist oder wenn das Repository
innerhalb von 30 Tagen erneut beschädigt ist (auch wenn du das
alte gelöscht hast): Dann fällt vermutlich die Platte dieses
Rechners aus. Prüfe sie oder bewahre die Backups auf einem anderen Rechner oder an einem
Speicherort auf. Ein aufbewahrender Host mit einer älteren Version von OpsTend prüft nicht
auf diese Weise; bis er aktualisiert ist, entfernt OpsTend dort nichts Altes von selbst und
sagt das.

Wenn du die Platte, ihr Kabel oder den Arbeitsspeicher geprüft oder repariert hast, drücke
auf der Seite der Anwendung **Ich habe die Platte geprüft: neues Repository beginnen** und
gib den Auftrag frei: Ein neues Repository wird begonnen, das beschädigte bleibt, und die
Anwendung wird sofort gesichert.

**Nichts Altes wird entfernt, solange ein Repository die Prüfung nicht besteht.** Bevor
OpsTend von selbst alte Backups entfernt, auf dem aufbewahrenden Host oder an einem
Speicherort, prüft restic das Repository: seinen Aufbau und dass die Daten vorhanden sind,
ohne sie zurückzulesen. In einem beschädigten Repository würde restic ältere Backups
entfernen, vielleicht die letzten vollständigen, und neueren können Daten fehlen, obwohl sie
als gesichert gemeldet wurden. Also wird nichts entfernt, und OpsTend sagt das, bis eine
Prüfung besteht: auf der Seite der Anwendung (aufbewahrender Host), unter
**Einstellungen → Speicher** (Speicherorte) und als Benachrichtigung, jede Woche erneut.
Das Repository belegt in der Zwischenzeit mehr Platz. Ein Repository, das nur gerade
benutzt wird oder nicht erreichbar ist, heißt nicht beschädigt; es wird nichts entfernt,
bis es geprüft werden konnte. Selbst löschen kannst du ein Backup weiterhin. Die Prüfung kostet Zeit, wo der Speicher weit weg ist: über SFTP
mit 100 ms Umlaufzeit dauerte sie rund 110 Sekunden, unabhängig von der Größe, etwa so lange
wie das Entfernen selbst.

**Nichts bleibt unbemerkt.** Mit jedem Backup sagt der aufbewahrende Host, welche Backups
der Anwendung er hält, die dort kein Eintrag nennt. Außerdem wird jeder Rechner einmal am
Tag gefragt und gleich nach dem Start von OpsTend: auch einer, der keine neuen Backups
mehr aufbewahrt, etwa nachdem die Anwendung umgezogen ist. Eines, dessen Eintrag auf einem
anderen Rechner liegt, ist ein Überbleibsel und wird entfernt. Alles andere - etwa nachdem
der Stand von OpsTend aus einer älteren Kopie wiederhergestellt wurde - erscheint als
*Ohne Eintrag gefunden* und bleibt, bis du es löschst; wiederherstellen lässt es sich
nicht, da seine Version nicht bekannt ist. Hält ein Rechner nichts mehr von der Anwendung,
wird auch das neueste Backup als einfache Dateien (`.current/`) dort entfernt.

**Eine Anwendung entfernen.** Behältst du ihre Daten, bleiben auch ihre Backups, ihre
Geheimnisse und ihr Eintrag, damit sie sich zurückholen lässt. Entfernst du sie mit ihren
Daten, gehen auch ihre Backups auf deinen Rechnern: auf jedem Rechner, der eines hält,
auch dort, wo die Anwendung nur lief, samt ihren Einträgen und ihrem Passwort. Kurz danach
gehen auch ihre eigenen Geheimnisse, wo immer sie liegen (auch in OpenBao), und OpsTend
vergisst die Anwendung. Ein Rechner, der gerade weg ist, wird geleert, sobald er zurück
ist; bis dahin kommt kein neues Backup einer Anwendung gleichen Namens dorthin. Kopien
außerhalb der Flotte bleiben; lösche sie dort, wenn du sie nicht mehr brauchst.
Anwendungen, die eine frühere Version mit ihren Daten entfernt hat, werden nach dem Update
einmal genauso behandelt.

## Der Wiederherstellungstest

Ein Backup zählt erst, wenn es wiederhergestellt wurde. Der Test startet die Anwendung aus
dem Backup in einer **abgekapselten Sandbox**: kein offener Port, kein Gerät, kein lokales
Netz, nichts vom Host oder von anderen Anwendungen. Sie erreicht, was die Anwendung im
Betrieb erreicht, und nicht mehr, wie die Kopie, an der ein
[Update](anwendungs-updates.md#was-die-kopie-erreichen-darf) erprobt wird: Eine Anwendung
ohne Internet hat im Test keines, eine mit Erlaubnisliste bekommt dieselbe Erlaubnisliste
über einen eigenen ausgehenden Proxy. Der Test einer Anwendung, die über einen erlaubten
Host Mails senden darf, könnte also auch Mails senden. Er bekommt eine Kopie der Downloads
der Anwendung (Volumes mit `backup: false`) und wartet auf einen ersten Start, der lange
dauert. Die Prüfungen der Anwendung müssen bestehen, und ihre Container müssen laufen
bleiben. Ein fehlgeschlagener Test zeigt, was das Log der Anwendung sagte, und bleibt unter
**Betrieb → Braucht dich**, bis ein neuerer Test besteht oder du dieses Backup löschst.

Die Downloads werden gemessen, bevor sie kopiert werden. Ließe eine Kopie dem Host weniger
freien Platz, als er für seine Anwendungen freihält (2 GB, oder ein Zehntel des
Dateisystems, wenn das mehr ist), oder bricht die Kopie ab, werden die Downloads **nicht
bereitgestellt**: Der Test stellt die Daten des Backups wieder her und prüft, dass sie
vollständig zurückkamen, startet die Anwendung aber nicht, denn sie würde nur alles noch
einmal auf denselben Host herunterladen. Das Backup zeigt dann **Daten wiederhergestellt,
nicht gestartet**, und der Auftrag sagt, welche Volumes zurückkamen, wie groß sie sind,
welche Downloads ausgelassen wurden und warum (zum Beispiel *Eine Kopie braucht 36.0 GB;
der Host hat 20.0 GB frei und hält 2.0 GB davon für seine Anwendungen frei.*). Das ist kein
Fehler: Mit dem Backup ist nichts falsch, aber seine Anwendung wurde nicht erprobt. Die
Sandbox bekommt nie das Volume der Anwendung selbst, auch nicht zum Lesen: Die Anwendung im
Betrieb läuft weiter, und nichts an ihr wird verändert. Für den ganzen Test braucht der
Host Platz für eine zweite Kopie der Downloads. Ein
[Update](anwendungs-updates.md#wie-ein-update-ablauft) lässt sich ohne seine Downloads
ebenfalls nicht erproben; eine Person kann es ohne die Erprobung freigeben. Bis ein späterer
Test die Anwendung wieder startet, steht das Backup auch unter **Betrieb → Hinweise**: keine
Störung, nichts Dringendes.

Der geplante Test nimmt das neueste Backup der Anwendung, wie sie jetzt läuft, nie eines,
das ein Update für sich selbst gemacht hat. Er läuft nie gleichzeitig mit einem anderen
Auftrag an derselben Anwendung: Ein Test, der in ein Update oder einen Umzug fällt, wartet
darauf, und ein Update oder ein Umzug wartet auf einen laufenden Test. Findet der wartende
Test sein Backup gelöscht oder die Anwendung auf anderen Images als im Backup, wird er
**übersprungen**, und der Auftrag sagt warum (*Übersprungen: Die Anwendung wurde nach
dieser Sicherung aktualisiert; ihre nächste Sicherung wird getestet.*). Ein übersprungener
Test ist kein Fehler; das nächste Backup wird getestet.

## Wiederherstellen

**Wiederherstellen** sichert zuerst die heutigen Daten und setzt dann die Daten *und die
Version* der Anwendung so zurück, wie sie im Backup waren. Schlägt das fehl, kehrt OpsTend
zu den heutigen Daten und der heutigen Version zurück. Der Ort (Host, Adresse,
Netzwerkregeln, Geräte) bleibt, wie er jetzt ist.

Das Zurückspielen bringt Daten und Software zurück, nie mehr Zugriff als heute: Wer die
Anwendung erreichen darf (Ports, Hostnamen, Netzregeln und was abgeschottet wurde), was die
Firewall durchlässt und die Schlüssel der genutzten Dienste bleiben wie heute. Ein Port, den
nur die ältere Version hat, bekommt höchstens, was eine Neuinstallation ihm gäbe. Eine
Anwendung, die du angehalten hast, läuft nur zur Prüfung und wird wieder angehalten.

Sind alle Daten einer Anwendung von ihrem Host verschwunden (eine getauschte Festplatte,
ein neu aufgesetzter Rechner), gibt es nichts, was vorher zu sichern wäre, und die
Wiederherstellung läuft ohne das. OpsTend legt fehlende Daten-Volumes nie neu an: Eine
Reparatur oder ein erneutes Ausrollen hält an und bittet dich, wiederherzustellen, denn
eine Anwendung mit leeren Daten sähe gesund aus und würde über die guten Backups gesichert.

Das sind Backups deiner Anwendungen. OpsTends eigener Stand hat [eigene
Kopien](wiederherstellung.md); ist Speicher außerhalb der Flotte eingerichtet, geht seine
neueste Kopie – für den Wiederherstellungscode verschlüsselt – ebenfalls dorthin, markiert
mit `opstend-state`.

**OpsTends eigenes OpenBao zurücksetzen.** Zugangsdaten, die nach der Sicherung
gespeichert wurden, gingen verloren, während OpsTend weiter auf sie zeigt. Neben der Liste
der Sicherungen wählst du, was aus ihnen wird, und die Frage, die du freigibst, nennt die
Einträge:

- **neue und geänderte Einträge nachtragen** (Vorgabe): Sie bleiben, wie sie jetzt sind.
- **nur neue Einträge nachtragen**: Was die Sicherung enthält, bekommt den Wert der
  Sicherung. Das wählst du, wenn ein Wert versehentlich überschrieben wurde.
- **wie zum Zeitpunkt der Sicherung**: Nichts wird nachgetragen.

OpsTend liest diese Einträge vor dem Zurücksetzen, hält sie nur im Arbeitsspeicher und
schreibt, was abweicht, sobald OpenBao wieder offen ist; bis dahin wird kein Geheimnis
daraus genommen. Seit der Sicherung gelöschte Einträge kommen wieder. Verglichen werden
nur die Einträge, die OpsTend verwaltet. Programme außerhalb von OpsTend, deren Zugang
seit der Sicherung angelegt oder erneuert wurde, können sich nicht mehr anmelden; die
Frage nennt sie, gib ihnen einen neuen. Wird OpenBao von Hand entsiegelt, muss das
innerhalb von 30 Minuten geschehen. Konnte nichts nachgetragen werden, nennt die Seite der
Anwendung die Einträge: Setz auf die vor diesem Zurücksetzen angelegte Sicherung zurück,
um sie zu bekommen. Solange das läuft, speichert OpsTend nichts in OpenBao und sagt das
jedem, der es versucht; was ein anderes Programm dann dort speichert, kann verloren gehen.

## Außerhalb der Flotte

Auch das Directory, das OpsTend in einer eigenen VM betreibt, geht an die Speicherorte:
das nächtliche Datenbackup und die wöchentliche Kopie seines vollen Standes (mit den
Schlüsseln der Zertifizierungsstelle; dafür steht es kurz still). Zurück: erst **Was dort
liegt → Zurückholen**, dann **Das Directory in einer eigenen VM betreiben** mit der Wahl
**Ausgangspunkt** unter demselben Namen und derselben Adresse. Ein Directory, das OpsTend
nicht betreibt, sichert OpsTend nicht.
Das [Directory in seiner eigenen VM](../managed-directory.md#the-whole-state) (auf Englisch).

Backups auf deinen eigenen Rechnern helfen nicht, wenn alle verloren gehen, abbrennen oder
gestohlen werden. Unter **Einstellungen → Speicher** führst du eine Liste von
**Speicherorten**, und das neueste Backup jeder Anwendung wird in jeden der Orte kopiert,
die du als **Backup-Ziele** wählst, mit [restic](https://restic.net):

- **Verschlüsselt, bevor es geht.** Der erste Speicherort bekommt ein Passwort für das
  Repository, das OpsTend erzeugt und einmal anzeigt; bewahre es bei deinem
  [Wiederherstellungscode](wiederherstellung.md) auf. Alle Speicherorte teilen dieses
  Passwort, ein Passwort neben dem Wiederherstellungscode genügt also. Damit liest restic
  die Kopien auch ohne OpsTend. OpsTend behält es bei seinen eigenen Zugangsdaten, damit
  es auch OpenBao von dort wiederherstellen kann. Ein Ort, an dem schon ein Repository
  liegt, fragt stattdessen nach dem Passwort dieses Repositorys.
- **Nur Neues wird gesendet**, und gleiche Daten werden einmal gespeichert.
- **Sechs Arten von Speicherorten:**
  - **S3**: AWS und kompatible Dienste wie Garage; gib eine Region nur an, wenn dein
    Anbieter eine verlangt.
  - **SFTP**: du gibst den Host-Schlüssel des Servers ein
    (`/etc/ssh/ssh_host_ed25519_key.pub` auf dem Server); OpsTend verbindet sich nur mit
    einem Server, der genau diesen Schlüssel hat.
  - **WebDAV**: ein Server wie Nextcloud oder ownCloud; nimm ein App-Passwort, wenn der
    Server eines anbietet. Ohne https warnt das Formular, dass das Passwort lesbar
    unterwegs ist.
  - **rclone**: füge ein Remote so ein, wie `rclone config show` es ausgibt, für jeden
    Cloud-Speicher, den rclone erreicht. Optionen, die Programme starten oder Dateien der
    Maschine lesen, und Typen, die an die eigene Platte der Maschine führen (`local`,
    `alias`, `union` und ähnliche), werden abgelehnt; die Meldung nennt den Schlüssel
    oder Typ.
  - **Internxt**: E-Mail-Adresse des Kontos, Passwort und ein Ordner. Nutzt das Konto
    Zwei-Faktor-Anmeldung, fragt OpsTend einmal nach einem Code. Es braucht einen
    Internxt-Tarif, der rclone erlaubt. **Internxt ist gebaut und mit Unit-Tests geprüft,
    aber noch nicht mit einem echten Konto ausprobiert.** Internxt gibt bei jedem Aufruf
    einen neuen Token aus; OpsTend führt deshalb auf so einem Ort immer nur eine Aktion
    zugleich aus und behält den neuesten Token. Geht er verloren, meldet es sich von
    selbst neu an oder fragt unter **Neu anmelden** nach dem Zwei-Faktor-Code, während die
    anderen Ziele weiterlaufen.
    Ein anderer Weg ist der eigene WebDAV-Server von Internxt, eine Anwendung im Katalog
    („Internxt WebDAV“): hinzufügen, dann als **WebDAV**-Ort eintragen, mit Port und
    Adresse aus seiner Aktion „Verbindungsdaten anzeigen“ und Benutzername und Passwort von
    seiner Seite unter „Erzeugte Geheimnisse“ (Schaltfläche „Anzeigen“; das Anzeigen wird im
    Audit-Log festgehalten). Alle Kopien laufen dann über den Rechner, auf dem er läuft, und
    das Image legt das Internxt-Passwort in seinem eigenen Container auf eine Kommandozeile.
    Der direkte Weg oben bleibt der empfohlene.
  - **REST-Server**: ein restic-REST-Server (`rest-server`) über https, mit Benutzer und
    Passwort und dem Zertifikat des Servers, wenn es nicht von einer bekannten Stelle
    stammt. Am sichersten mit `--append-only` auf dem Server: Dann kann niemand, der einen
    Rechner übernimmt, ältere Kopien löschen.
- **Getestet, bevor er gespeichert wird.** Beim Hinzufügen oder Ändern wird der Ort von
  jedem deiner Rechner aus getestet, die kopieren dürfen, und gespeichert, wenn ihn
  mindestens einer erreicht. Die Liste zeigt je Ort, ob er erreicht wurde, wie viele
  Rechner ihn erreichen, wann er zuletzt probiert wurde und, wo der Speicher es sagen
  kann, wie viel Platz frei ist. **Jetzt testen** wiederholt den Test; jeder Ort wird
  außerdem einmal am Tag getestet. Ein Backup wird auf einem Rechner aufbewahrt, der alle
  Ziele der Anwendung erreicht, wo es einen gibt.
- **Backup-Ziele, jedes mit eigener Aufbewahrung.** Die Backup-Ziele sind eine geordnete
  Liste; jedes behält seine eigene Zahl täglicher, wöchentlicher und monatlicher Kopien
  (standardmäßig 7, 4, 6), unabhängig davon, was auf deinen Rechnern bleibt; die zwei
  neuesten bleiben immer. Ein Ziel, das ausfällt, hält die anderen nicht auf und wird
  nach sechs Stunden wiederholt. Ein Ort, der das Löschen verweigert (**Dieser Speicher
  verweigert das Löschen**, für einen Append-only-Server oder einen Schlüssel, der nicht
  löschen darf), wird von OpsTend nie ausgedünnt; der Server bestimmt, wie lange Kopien
  bleiben. Ein Ort, der Backup-Ziel ist, lässt sich erst entfernen, wenn du ihn aus den
  Regeln nimmst.
- **Je Anwendung:** Auf der Seite der Anwendung steht unter **Backups** bei **Kopien
  außerhalb der Flotte**: *zu allen Backup-Zielen*, *keine* oder *nur zu gewähltem
  Speicher*.
- **Welche Rechner:** Nur deine eigenen kopieren Backups nach außen. Ein [verwalteter
  Rechner](sicherheit.md#was-ein-verwalteter-rechner-bei-sich-hat) bekommt nie die
  Zugangsdaten des Speichers; Backups werden deshalb auf deinen eigenen Rechnern
  aufbewahrt, solange Speicher außerhalb eingerichtet ist.
- **Warnungen:** Die Seite sagt es, wenn Kopien zu einem Ziel einen Tag lang nicht
  geklappt haben und wenn weniger als ein Zehntel eines Ortes frei ist.
- **Vor dieser Seite:** Eine Flotte mit einem S3- oder SFTP-Ziel behält es von selbst als
  ersten Speicherort und erstes Backup-Ziel; nichts wird neu kopiert. `/api/offsite`
  antwortet für dieses Ziel wie bisher.

Jede Kopie ist ein Auftrag wie jeder andere, läuft von selbst unter der Regel *backup*,
und eine fehlgeschlagene wird unter **Betrieb** angezeigt. OpsTends eigener Zustand geht
ebenfalls in jedes Backup-Ziel.

**Daten zurückholen:** **Einstellungen → Speicher → Was dort liegt**: wähle den Ort,
dann listet **Nachsehen** jede Kopie auf, auch die, die OpsTend nicht mehr aufführt.
**Zurückholen** legt eine auf einen deiner Rechner; dann **Wiederherstellen** auf der
Seite der Anwendung. Ist eine Anwendung weg, installiere sie zuerst wieder. Eine
zurückgeholte Kopie ist ein eigenes Backup (*Von außer Haus zurückgeholt*), neben dem
Backup, aus dem sie entstand, falls es noch aufbewahrt wird; dieses bleibt, wie es ist.
Auf einer frischen Maschine ohne OpsTend liest die [Wiederherstellung](wiederherstellung.md)
jede Art von Speicherort.

**Sicherster Aufbau:** Gib OpsTend einen Schlüssel, der schreiben, aber nicht löschen
darf, und schalte Object Lock für den Bucket ein (oder lass den REST-Server im
Append-only-Modus laufen). Dann kann selbst jemand, der einen deiner Rechner übernimmt,
ältere Kopien nicht zerstören. Das Ausdünnen schlägt dann fehl (und sagt das im Log),
sofern du den Ort nicht als löschverweigernd markierst; lass stattdessen den Speicher
alte Objekte ablaufen.

### Eine beschädigte Kopie

OpsTend prüft das Repository eines Speicherorts nach jeder Kopie, die es dorthin schickt,
auch eines, aus dem es nichts löschen darf: den Aufbau und dass die Daten vorhanden sind,
ohne sie zurückzulesen. Findet diese Prüfung oder das Zurücklesen einer Kopie einen
Schaden, sagt jede Kopie dort, was das für sie heißt, auf der Seite der Anwendung und unter
**Einstellungen → Speicher**:

- *Vom Schaden dort betroffen*: Sie enthält Daten, die verloren oder falsch sind. Ein
  Backup, das schon beim Senden betroffen ist, gilt als fehlgeschlagen.
- *Vom gefundenen Schaden nicht berührt (nicht zurückgelesen)*: Nichts vom gefundenen
  Schaden gehört zu ihr. Ob sich alle ihre Daten zurücklesen lassen, zeigt erst ihre
  Prüfung.
- *Zurückgelesen und ganz, obwohl der Speicher dort beschädigt ist*: Jede ihrer Dateien
  wurde wiederhergestellt und geprüft. Das Zurücklesen einer Kopie aus einem beschädigten
  Repository liest sie ganz; so lange braucht es ihre Größe als freien Platz auf der Maschine.
- *Umfang des Schadens unbekannt*: Der Schaden lässt restic nicht erkennen, welche Kopien
  er trifft.

Eine Benachrichtigung nennt die Anwendungen, und die Seiten zur Wiederherstellung zählen
eine betroffene Kopie oder eine mit unbekanntem Umfang nicht mit. Andere Speicherorte sind
nicht betroffen.

1. **Der einfache Weg:** Drücke unter **Einstellungen → Speicher** bei diesem Speicherort
   **Neuen Ordner beginnen** und gib den Auftrag frei. OpsTend legt im beschädigten Ordner
   einen neuen an, der nach dem Tag benannt ist, setzt ihn bei den Backup-Zielen an dessen
   Stelle, kopiert seinen eigenen Zustand sofort dorthin und schickt das neueste Backup
   jeder Anwendung erneut. Der Auftrag sagt, wie viel das ungefähr ist; bis du den alten
   Speicherort entfernst, belegen beide beim Anbieter Platz. Der alte Speicherort bekommt
   keine neue Kopie und keine Erinnerung mehr; was dort liegt, lässt sich weiter
   zurückholen. Beim Entfernen steht, welche Kopien es nur dort gibt. Der neue Ordner
   liegt im alten: Lösche beim Anbieter nie den ganzen alten Ordner, sonst sind auch die
   neuen Kopien weg. Auftrag und Entfernen nennen den neuen Ordner. Bei Internxt,
   oder wenn der Anbieter keinen weiteren Ordner zulässt, füge selbst einen neuen
   Speicherort hinzu und mache ihn zum Backup-Ziel.
2. **Nur wenn du eine ältere Kopie brauchst, die es sonst nirgends gibt,** repariere das
   beschädigte Repository mit restic und dem Repository-Passwort. Der erste Befehl nennt
   die beschädigten Dateien (nimm die vollständige ID, die er ausgibt):

   ```sh
   restic -r <repository> check --read-data
   restic -r <repository> repair packs <pack-id>
   restic -r <repository> repair snapshots --forget
   ```

   Einer reparierten Kopie **fehlt**, was beschädigt war. Bei Kopien, die diese Version von
   OpsTend geschickt hat, bemerkt das Zurücklesen das und sagt es; bei älteren kann es das
   nicht, prüfe dort nach dem Wiederherstellen, ob die Anwendung alle Daten hat. Sobald das
   Repository die Prüfung wieder besteht, werden alte Kopien wieder wie gewohnt entfernt,
   auch ältere, die noch vollständig sind. Kopiere diese vorher woanders hin, falls du sie
   brauchst.

## Wo die Dateien liegen

Auf dem Host, der sie aufbewahrt, unter `/var/lib/opstend-backups/<application>/`, nur
für root lesbar:

- `.repository/` - das restic-Repository mit allen Backups der Anwendung.
- `.current/` - das neueste Backup als einfache Dateien, ein Ordner je Daten-Volume. Das
  nächste Backup überträgt nur, was sich seitdem geändert hat, und das neueste Backup wird
  von hier ohne Auspacken wiederhergestellt und getestet.
- `<backup>/` - ein älteres Backup, aus dem Repository ausgepackt, solange es
  wiederhergestellt, getestet oder nach außen kopiert wird, und danach entfernt. Backups
  von OpsTend 1.0 und von außen zurückgeholte Kopien sind ebenfalls solche Ordner, jeder
  eine volle Kopie; sie werden so wiederhergestellt, wie sie sind, und verschwinden, wenn
  sie gelöscht werden oder älter sind als das, was behalten wird.

Dateien tragen die Benutzer-IDs aus dem Container, sodass sich ein Backup auf jedem Host
wiederherstellen lässt. Der Host der Anwendung bewahrt unter `.sent/` die Liste der
Dateien (Namen, Größen, Zeiten; kein Inhalt) auf, die er zuletzt gesendet hat, um beim
nächsten Backup zu wissen, was sich geändert hat.

## Anwendungen in Proxmox-Containern

Die Daten eines Proxmox-Containers lassen sich nur lesen, während er angehalten ist. Eine
solche Anwendung **steht deshalb für die ganze Kopie** eines Backups oder eines Wechsels der
Laufzeit; die Vorschau nennt, wie lange ungefähr. Ihr erstes automatisches Backup wartet bis
zur Nacht. Bricht die Kopie ab, wird die Anwendung wieder gestartet.

Ein Update wird zuerst an einer Kopie erprobt, und der Wiederherstellungstest funktioniert, in einer **abgeschotteten Sandbox**: Die Probe-Container haben keine Netzwerkkarte. LXC gibt jedem ein eigenes leeres Netz und ein Kabel in einen Netz-Namensraum, der nur für diese Probe angelegt wird. Darin liegt eine Bridge und sonst nichts: keine Schnittstelle des Servers, keine Route, keine Weiterleitung. Sie erreichen also einander und sonst nichts, auch wenn die Proxmox-Firewall aus ist. Das wird vor und nach jedem Start geprüft; wo es sich nicht zeigen lässt, startet nichts. Ein Probe-Container bekommt einen eigenen ID-Bereich, eine eigene Nummer und Adresse, die Speicher-, CPU- und Prozessgrenzen der Anwendung und erscheint nie in Listen oder Backups. Je Server läuft nur eine Probe, und keine, wenn sie dem Server Speicher oder Platz knapp machen würde.

Volumes, die der Adapter aus Backups ausnimmt (Downloads wie Modelle oder Medien), lassen sich nicht lesen, während die Anwendung läuft. In einer abgeschotteten Kopie starten sie leer; scheitert die Kopie dann, ist auch das kein Urteil.

Eine solche Kopie **erreicht das Internet nicht**, was auch immer die Anwendung darf:

- Eine Anwendung ohne Weg nach außen wird wie jede andere erprobt: Scheitert die Kopie, stoppt das das Update, und der Wiederherstellungstest zählt. Das Angebot hat dann **Ohne Probe aktualisieren**: Dabei wird gar keine Kopie angelegt, und das steht auch dabei.
- Eine Anwendung, die das Internet braucht, kann allein daran scheitern. Ein solches Scheitern ist kein Urteil: Die Änderung geht weiter, und der Auftrag sagt, dass ohne Weg ins Internet geprobt wurde. Von selbst wird für sie kein Wiederherstellungstest vorgeschlagen.
- Lässt sich keine Kopie anlegen (zu wenig Platz, ein Server mit älterem OpsTend), sagt der Auftrag, warum.

Deshalb wartet eine Änderung an einer Anwendung in einem Proxmox-Container weiterhin auf einen Menschen, der sie im Wissen freigibt, dass sie ohne Probe weitergeht, wo keine möglich ist. Das unmittelbar davor erstellte Backup bleibt der Weg zurück.

## Grenzen heute

- Das neueste Backup liegt auch als einfache Dateien vor (`.current/`): Wer root auf dem
  aufbewahrenden Host hat, kann es lesen, und es braucht seine Größe ein zweites Mal neben
  dem Repository. Ältere Backups sind dort verschlüsselt; Kopien außerhalb der Flotte sind
  verschlüsselt.
- Ein älteres Backup wiederherzustellen oder zu testen packt es zuerst auf dem
  aufbewahrenden Host aus; dafür braucht es so lange seine Größe an freiem Platz. OpsTend
  prüft den freien Platz vor dem Start nicht; ein Backup oder eine Wiederherstellung, der
  der Platz ausgeht, schlägt fehl, und ein fehlgeschlagenes Backup wird entfernt.
- Mit einem einzigen Host bleiben Backups auf diesem Host und überstehen seinen Verlust
  nicht, wenn sie nicht nach außen kopiert werden.
- Abgedeckt sind nur Daten-Volumes, die der Adapter markiert. Virtuelle Maschinen und
  Container, die du in Proxmox verwaltest, haben dort ihren eigenen Backup-Auftrag.
- Fällt ein Host aus, können Anwendungen aus diesen Backups
  [anderswo starten](../resilience.md).
