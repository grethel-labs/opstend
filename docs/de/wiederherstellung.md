# Wiederherstellung nach einem Ausfall

[English](../disaster-recovery.md) · **Deutsch** · [Français](../fr/reprise-apres-sinistre.md) · [Italiano](../it/ripristino-dopo-disastro.md) · [Español](../es/recuperacion-ante-desastres.md)

OpsTend läuft auf den Rechnern, um die es sich kümmert. Es muss also verkraften, dass
welche davon verloren gehen. Hier steht, was du einmal einrichtest und was du tust,
wenn etwas weg ist.

## Einmal einrichten

Öffne **Einstellungen → OpsTend-Backup** und wähle **Wiederherstellungscode erzeugen**.

- Der Code wird **genau einmal** angezeigt. OpsTend behält ihn nicht. Lege ihn in deinen
  Passwortmanager oder schreibe ihn auf, und bewahre ihn **außerhalb der Flotte** auf.
- Ab dann sichert der führende Knoten den Stand von OpsTend selbst: spätestens zehn
  Minuten nach einer Änderung und mindestens einmal am Tag.
- Jeder Knoten behält die neuesten Kopien, auch Rechner an anderen Standorten, unter
  `/var/lib/opstend/recovery/`. Lesen können sie sie nicht.

Solange es keinen Code gibt, erinnert dich die Startseite daran.

Können alle Rechner auf einmal verloren gehen – alle in einem Haus –, bewahre auch
anderswo eine Kopie auf. Ist [Speicher außerhalb der Flotte](backups.md#auerhalb-der-flotte)
eingerichtet, geht die neueste Kopie von selbst mit den Backups deiner Anwendungen mit
(die Seite zeigt, wann zuletzt). Ohne ihn lade auf dieser Seite ab und zu die neueste
Kopie herunter und bewahre sie beim Code auf.

### Was eine Kopie enthält

| Enthalten | Nicht enthalten |
| --- | --- |
| Konten, zweite Faktoren, Schlüssel der API-Tokens | Die Daten deiner Anwendungen (siehe [Backups](backups.md)) |
| Einstellungen, Regeln, Anbindungen, Benachrichtigungen | Messwerte und Bestandsdaten, die älter als die Kopie sind (sie werden neu eingelesen) |
| Anwendungen mit ihren Adaptern, Verzeichnis der Backups | Was nach der Kopie entschieden wurde |
| Das Änderungsprotokoll jedes Controllers, mit seiner Prüfkette | Einträge, die nach der Kopie entstanden |
| OpsTends eigene Zugangsdaten (darunter der Weg zu OpenBao und zum Speicher außerhalb der Flotte), der Schlüssel dazu, die Zertifizierungsstelle des Clusters | Die Geheimnisse von Anwendungen und Diensten: OpenBao hält sie, gesichert wie eine Anwendung |

Wer eine Kopie öffnet, beherrscht die Flotte. Deshalb liegt sie nur verschlüsselt vor:
zu jedem Wiederherstellungscode ein neues Schlüsselpaar (X25519), der Inhalt mit
AES-256-GCM. Der Cluster kennt nur den öffentlichen Teil. Er kann also Kopien schreiben,
die ohne den Code niemand öffnet, nicht einmal ein Knoten, in den jemand eingebrochen ist.

Eine Kopie enthält jeden Datenschlüssel, der bei ihrer Erstellung in Gebrauch war. Nach
dem [Ersetzen des Datenschlüssels](sicherheit.md#den-datenschlussel-ersetzen) wird sofort
eine neue Kopie erstellt. Ältere Kopien öffnen sich weiter mit demselben
Wiederherstellungscode und enthalten, was damals gespeichert war.

### Das Änderungsprotokoll

Jeder Controller schreibt sein eigenes Protokoll. Der Leader nimmt alle in die Kopie auf. Ein
Protokoll, das er nicht bekommt (der Controller antwortet nicht oder hat eine ältere Fassung),
wird in der Web-App unter dem eigenen Backup von OpsTend genannt, und die Kopie entsteht ohne
es. Von einem Protokoll über 50 MB (vor dem Packen) bleibt der neueste Teil, und die Web-App
sagt das.

Eine Wiederherstellung gibt dem wiederhergestellten Controller sein Protokoll zurück: Der
nächste Eintrag, `cluster.restore`, schließt an die Kette der Kopie an und nennt, wo sie
endete. Das Protokoll der frischen Installation wird in `audit-before-restore-<time>.db`
umbenannt, nicht gelöscht. Die Protokolle der anderen Controller liegen im Ordner
`audit-restored` des Datenverzeichnisses, lesbar nur für root und den Dienst. Eine Kette, die
nicht zusammenpasst, wird so wiederhergestellt, wie sie ist, und gemeldet; sie hält die
Wiederherstellung nicht auf.

OpsTend entfernt keinen Eintrag, außer du wählst einen Speicherort für abgeschlossene Jahre
(unten). Es sagt auf der Startseite Bescheid, wenn ein Protokoll 500 MB überschreitet oder
daneben wenig Platz auf der Festplatte ist.

### Abgeschlossene Jahre in einem Speicherort

Unter **Einstellungen → OpsTend-Backup → Änderungsprotokoll** wählst du einen deiner
[Speicherorte](backups.md) oder keinen (Vorgabe). Die Wahl ist ein Auftrag, den ein Mensch
freigibt. Ab dann schlägt OpsTend den Auftrag **Alte Protokolleinträge auslagern** vor, sobald
ein Controller Einträge eines vergangenen Jahres hat; die Automatik-Einstellung für Backups
sagt, ob er auf dich wartet.

Jeder Controller erledigt alles für sein eigenes Protokoll: Er schreibt eine Datei für das
Jahr, kopiert sie an den Speicherort, liest sie von dort zurück, prüft ihre Kette und entfernt
erst dann diese Einträge, in einem Schritt mit einem Eintrag `audit.archived` in seinem
eigenen Protokoll. Kein Knoten kann einen anderen etwas entfernen lassen. Schlägt etwas fehl,
bleibt alles, und der nächste Lauf ist sicher. Einträge des laufenden Jahres werden nie
verschoben. Ein Controller mit älterem OpsTend, der nicht erreichbar ist oder keine
Zugangsdaten für den Speicher bekommt, behält sein Protokoll: Der Auftrag sagt, welcher und
warum, und der Protokolleintrag des Schritts lautet `partial`. Konnte kein Controller etwas
auslagern, schlägt der Auftrag fehl.
Protokolle, die nach einer Wiederherstellung in `audit-restored` liegen, werden nicht
ausgelagert.

Die Protokollseite und der Verlauf eines Auftrags sagen, bis zu welchem Jahr Einträge
ausgelagert wurden und wohin. Die Wahl abzuschalten oder zu ändern holt nichts zurück und
löscht nichts. Entfernst du den Speicherort, sagt die Startseite, dass dort noch Dateien
liegen. Eine Kopie von vor dem Auslagern wiederherzustellen bringt die Einträge zurück; der
nächste Lauf findet dieselbe Datei im Speicher, liest sie und entfernt nur die Einträge
wieder. Fassungen von OpsTend, die älter sind als die, welche das Protokoll in die Kopie
aufgenommen hat, können die Kette eines gekürzten Protokolls nicht prüfen.

### Eine Datei ohne OpsTend lesen

Der Speicherort ist ein gewöhnliches [restic](https://restic.net)-Repository. Mit seiner
Adresse und seinem Passwort (gezeigt, als du den Speicherort angelegt hast):

```sh
restic -r <repository> snapshots --tag opstend-audit
restic -r <repository> restore <snapshot> --target audit
```

Eine Datei heißt `opstend-audit-<node>-<year>-<end>.jsonl.gz`: gzip, ein JSON-Objekt je Zeile.
Die erste Zeile sagt, welcher Knoten und welches Jahr es ist, worauf der erste Eintrag folgt
(`follows`) und den Hash des letzten (`ends`). `follows` eines Jahres ist `ends` des Vorjahres;
der älteste Eintrag, der noch auf dem Controller ist, folgt auf `ends` der neuesten Datei. So
prüfst du eine Datei:

```python
import gzip, hashlib, json, sys

lines = [json.loads(line) for line in gzip.open(sys.argv[1], "rt")]
head, entries = lines[0], lines[1:]
prev = head["follows"]
for e in entries:
    fields = ("at", "actor", "action", "target", "job_id", "outcome", "detail")
    body = json.dumps({k: e[k] for k in fields}, sort_keys=True, separators=(",", ":"))
    assert e["prev"] == prev and e["hash"] == hashlib.sha256(f"{prev}\n{body}".encode()).hexdigest()
    prev = e["hash"]
assert len(entries) == head["entries"] and prev == head["ends"]
print("the chain holds:", len(entries), "entries")
```

## Ein Controller ist übrig

Mit drei Controllern arbeitet OpsTend weiter, wenn einer verloren geht. Sind zwei weg,
kann der letzte nicht allein entscheiden: Es lässt sich nichts ändern, und die App sagt
das.

Mit zwei Knoten sind beide Controller, aber der später hinzugekommene hat eine **halbe
Stimme**. Geht er verloren, arbeitet der ältere allein weiter. Geht der ältere verloren,
übernimmt der neuere nicht von selbst: Er wartet, bis der ältere zurück ist oder bis du
mit dem Befehl unten bestätigst, dass er allein weitermachen darf. **Cluster und Rollen**
zeigt für jeden Knoten, was passiert, wenn er ausfällt.

Kommen die anderen zurück, warte auf sie; es ist nichts zu tun. Sind sie **endgültig
weg**, führe auf dem Controller, der noch läuft, aus:

```sh
sudo systemctl stop opstend
sudo opstend recovery quorum
sudo systemctl start opstend
```

- Alles, wovon dieser Knoten gehört hat, bleibt erhalten, auch Aufträge, die auf ihren
  Zeitpunkt warten. Gerade laufende Aufträge werden als fehlgeschlagen markiert.
- Änderungen, die nur die verlorenen Controller angenommen hatten, sind weg.
- Der Befehl verweigert sich, solange ein anderer Controller noch antwortet.
- Er verweigert sich auch, wenn diesem Knoten der Schlüssel zu manchen gespeicherten
  Geheimnissen fehlt. Das kann nur einem Controller passieren, der weg war, während der
  [Datenschlüssel ersetzt wurde](sicherheit.md#den-datenschlussel-ersetzen). Führe den
  Befehl auf einem anderen überlebenden Controller aus oder stelle aus einer Kopie wieder
  her.
- Ist er wieder in der Verantwortung, macht OpsTend die anderen wieder zu Voters, wenn
  sie zurückkommen.

Sind auch die Rechner weg, die die Backups der Anwendungen aufbewahrt haben, bringen
Kopien [außerhalb der Flotte](backups.md#auerhalb-der-flotte) die Daten zurück.

## Kein Controller ist übrig

Du brauchst eine Kopie und den Wiederherstellungscode. Installiere OpsTend wie gewohnt
auf einer frischen Maschine und **richte es nicht** als neues OpsTend ein. Dann nimm
einen dieser Wege.

### Aus dem Speicher außerhalb der Flotte, in der App

Ist [Speicher außerhalb der Flotte](backups.md#auerhalb-der-flotte) eingerichtet, liegt
die neueste Kopie dort. Du brauchst, was du unter **Einstellungen → Speicher** für einen
der Orte eingegeben hast: S3 (Serveradresse, Bucket, Ordner, Zugangs- und geheimer
Schlüssel), SFTP (Server, Port, Benutzer, Ordner, Host-Schlüssel und privater Schlüssel),
WebDAV (Adresse, Art des Servers, Benutzer, Ordner, Passwort), Internxt (E-Mail-Adresse
des Kontos, Passwort, Ordner), rclone (das eingefügte Remote) oder einen REST-Server
(Adresse, Ordner, Benutzer und Passwort, das Zertifikat des Servers, wenn es keine
bekannte Stelle ausgestellt hat). Dazu das Passwort des Repositorys, das OpsTend damals
gezeigt hat, und den Wiederherstellungscode. Internxt ist hier gebaut und mit Unit-Tests
geprüft, aber noch nicht mit einem echten Konto ausprobiert.

1. Öffne den Link, den das Installationsprogramm ausgegeben hat. Wähle auf dem ersten
   Bildschirm **Mein OpsTend wiederherstellen**.
2. Gib den Speicher und das Passwort ein, dann **Nach Kopien suchen**. OpsTend zeigt die
   Kopien dort mit Zeit und Größe; die neueste ist ausgewählt.
3. Gib den Wiederherstellungscode ein. Soll die Maschine den Platz eines bestimmten
   verlorenen Controllers einnehmen, öffne **Den Platz eines anderen verlorenen
   Controllers einnehmen** und gib seinen Namen ein; leer heißt der erste Controller in
   der Kopie. Wähle **Wiederherstellen**.
4. Die Maschine startet mit dem wiederhergestellten Zustand neu. Melde dich mit deinem
   Konto an wie bisher.

Der Einrichtungscode schützt diesen Bildschirm wie jeden anderen ersten Schritt. Die
Angaben zum Speicher, sein Passwort und der Wiederherstellungscode dienen nur dieser einen
Wiederherstellung: OpsTend behält sie nicht, protokolliert sie nicht und zeigt sie nicht
an. Die Kopie wird geprüft wie eine Datei für `opstend recovery restore`: Ihre Größe ist
begrenzt, und sie muss sich mit dem Wiederherstellungscode öffnen lassen. Bis dahin
ändert sich auf der Maschine nichts.

### Aus dem Speicher außerhalb der Flotte, auf der Befehlszeile

Ohne Browser zeigt `opstend recovery fetch` die Kopien dort und speichert eine (die
neueste oder die mit `--copy` genannte). Es nutzt das restic, das OpsTend installiert,
und für Arten auf rclone-Basis das festgelegte rclone, das OpsTend installiert. Das
Passwort des Repositorys kommt aus `--password-file` oder `RESTIC_PASSWORD`, die
S3-Schlüssel aus `AWS_ACCESS_KEY_ID` und `AWS_SECRET_ACCESS_KEY`, das Passwort eines
WebDAV- oder REST-Servers aus `--login-file` oder `OPSTEND_STORAGE_LOGIN`, das Passwort
von Internxt aus `OPSTEND_STORAGE_LOGIN` und sein Zwei-Faktor-Code (nur wenn verlangt)
aus `OPSTEND_STORAGE_CODE`; was fehlt, fragt es ab.

```sh
# S3
sudo opstend recovery fetch --s3 https://s3.example.com/bucket/folder --list
sudo opstend recovery fetch --s3 https://s3.example.com/bucket/folder
# SFTP
sudo opstend recovery fetch --sftp backup@storage.example.com:/srv/opstend \
  --host-key "ssh-ed25519 AAAA…" --ssh-key-file /root/storage-key
# WebDAV (--vendor nextcloud, owncloud … if it is one of those)
sudo opstend recovery fetch --webdav https://cloud.example.com/remote.php/dav/files/me \
  --user me --path opstend
# rclone: a file with the remote, as `rclone config show` prints it
sudo opstend recovery fetch --rclone-config /root/remote.conf --path opstend
# Internxt
sudo opstend recovery fetch --internxt me@example.com --path opstend
# restic REST server (--cacert for a certificate that is not from a known authority)
sudo opstend recovery fetch --rest https://nas.example.com:8000 --user me --path opstend
```

Es speichert `opstend-state-….opr` im aktuellen Ordner (`--to` nennt einen anderen, der
angelegt wird, wenn es ihn nicht gibt) und überschreibt nie eine Datei; liegt dieselbe
Kopie schon dort, sagt es das. Dann stelle sie wie unten wieder her.

### Aus einer Datei

Nimm die neueste `.opr`-Datei aus dem Ordner `recovery` eines Knotens, der überlebt hat,
die heruntergeladene oder die, die `opstend recovery fetch` gespeichert hat.

1. Ohne Code ansehen, was die Kopie ist: `opstend recovery show opstend-state-….opr`
2. Wiederherstellen. Nenne einen der verlorenen Controller; die neue Maschine nimmt
   dessen Platz ein, damit die überlebenden Rechner sie erkennen:

   ```sh
   sudo systemctl stop opstend
   sudo opstend recovery restore opstend-state-….opr --as <name of a lost controller>
   sudo systemctl start opstend
   ```

   Der Befehl fragt nach dem Wiederherstellungscode. `--code-file` liest ihn stattdessen
   aus einer Datei.
3. Melde dich mit deinem Konto an wie bisher.

### Zwei Maschinen sind nie derselbe Controller

Zwei Maschinen mit dem Namen eines Controllers würden beide dessen Stimme beanspruchen.
Bevor etwas geschrieben wird, sieht die Wiederherstellung nach, ob schon eine andere
Maschine der genannte Controller ist. Sie nutzt dafür die Zertifikate des Clusters aus
der Kopie, es zählen also nur Maschinen dieses Clusters.

**Solange der Cluster funktioniert, wird nichts wiederhergestellt.** Zuerst fragt die
Wiederherstellung die anderen Knoten der Kopie, zuerst ihre Controller. Folgt einer von
ihnen einem Leader, dem eine Mehrheit folgt, bricht sie ab: *„Der Cluster funktioniert
noch: a führt ihn mit 2 von 3 Controllern. Stelle nicht aus einer Kopie wieder her: Das
machte rückgängig, was der Cluster seit der Kopie entschieden hat. Um b zu ersetzen, öffne
Cluster und Rollen, wähle daneben Entfernen und gib es frei, dann füge die neue Maschine
mit Knoten verbinden hinzu."* Eine Kopie begänne eine neue Geschichte und verwürfe, was
seitdem entschieden wurde. Ersetze den Controller stattdessen im laufenden Cluster: Öffne
**Cluster und Rollen**, wähle **Entfernen** neben dem verlorenen Controller, dann
**Vorschau erstellen** und **Freigeben und ausführen**. Füge die neue Maschine mit
**Knoten verbinden** hinzu; OpsTend gibt ihr die Stimme von selbst. Das hat Vorrang, auch
wenn der alte Controller noch läuft.

Funktioniert der Cluster nicht, sucht die Wiederherstellung den Controller selbst:

1. **Seine letzte Adresse.** Antwortet der Controller dort noch mit seinem eigenen
   Zertifikat, bricht sie ab: *„b antwortet noch unter 192.0.2.12 als dieser Controller.
   Stelle ihn erst wieder her, wenn diese Maschine endgültig aus ist: Beende OpsTend dort
   oder schalte sie aus, dann versuche es erneut."* Jede Adresse bekommt drei Sekunden;
   eine, die nicht antwortet oder unter der etwas anderes antwortet, darf ersetzt werden.
2. **Die anderen Knoten der Kopie.** Zuerst ihre Controller, dann bis zu 32 andere
   Knoten, die sie kennt, die zuletzt gesehenen zuerst. Eine Kopie direkt nach einer
   Wiederherstellung oder `recovery quorum` nennt diesen Controller als einzigen, während
   die anderen den Cluster inzwischen wieder betreiben können. Jeder Knoten, der
   innerhalb von fünf Sekunden antwortet, sagt, was er weiß:
   - Er hat in den letzten 90 Sekunden von diesem Controller gehört: Eine andere Maschine
     läuft noch als er. Schalte sie aus, warte zwei Minuten und versuche es erneut.
   - Eine Maschine wurde **nach der Kopie** als er wiederhergestellt oder ist als er
     beigetreten: Diese Maschine ist jetzt der Controller. Ist sie endgültig weg, stelle
     aus einer neueren Kopie wieder her; der Knoten, der geantwortet hat, hat sie in
     `/var/lib/opstend/recovery/`. Dafür hält der Cluster jede Wiederherstellung und jeden
     Beitritt in seinem Zustand fest.

Wurde alles geprüft, sagt sie, bei wem: *„Geprüft bei a, c: Keine andere Maschine ist b."*
Konnte niemand gefragt werden - die alte Adresse und die anderen Knoten schweigen, wie
nach einem echten Ausfall -, geht die Wiederherstellung weiter und sagt, dass sie nicht
prüfen konnte. Dann liegt es an dir, dass die alte Maschine aus bleibt.

Eine Option, über eine Ablehnung hinweg wiederherzustellen, gibt es nicht. Jede beruht auf
etwas, das eine Maschine des Clusters gesagt hat, und für jede gibt es einen Ausweg ohne
sie: den Controller im funktionierenden Cluster ersetzen, die andere Maschine
ausschalten oder eine neuere Kopie nehmen. Darüber hinweg entstünden
nur zwei Maschinen mit einer Identität. Dieselbe Prüfung läuft auf der ersten Seite
einer frischen Installation (**Mein OpsTend wiederherstellen**); dort erscheint eine
Ablehnung in deiner Sprache.

Was dich erwartet:

- Überlebende Rechner verbinden sich von selbst wieder. OpsTends eigenes VPN kommt auf
  der neuen Maschine mit denselben Schlüsseln und derselben Adresse zurück. Leitet dein
  Router den VPN-Port an eine feste Adresse weiter, zeige ihn auf die neue Maschine oder
  gib der neuen Maschine die alte Adresse.
- Geplante Aufträge werden **abgebrochen**: Sie können seit der Kopie gelaufen sein.
- Anwendungen, die auf der verlorenen Maschine waren, werden als defekt angezeigt.
  **OpsTend startet sie nicht mit leeren Daten.** Stelle jede aus einem Backup auf einem
  überlebenden Rechner wieder her (Anwendung öffnen, **Sicherungen**). Die auf der
  Maschine, die die neue ersetzt hat, sagen, dass ihre Daten nicht mehr auf ihrem Host
  liegen: Hole ihre neueste Kopie von außerhalb der Flotte zurück
  (**Einstellungen → Speicher**), wenn kein Rechner eine behalten hat, und stelle sie
  dann wieder her. Erprobt am 2. Dezember 2026: ein ganzer Standort verloren, OpsTend und
  eine Anwendung auf einer frischen Maschine aus den Kopien außerhalb wiederhergestellt.
- Backups, die nach der Kopie entstanden sind, werden nicht aufgeführt. Die Kopie ist
  höchstens zehn Minuten älter als die letzte Änderung, wenn das Sichern funktioniert hat.

## Was eine Wiederherstellung nicht zurückbringt

Eine Kopie ist ein Bild eines Augenblicks. Eine Wiederherstellung daraus bringt diesen
Augenblick zurück, nicht die Flotte, wie sie beim Verlust des Standorts war. Am 13. Dezember
2026 live erprobt (ein ganzer Standort zerstört, Wiederherstellung auf frischen Maschinen
allein aus dem Speicher außerhalb):

| Absichtlich verloren | Warum, und was zu tun ist |
| --- | --- |
| Alles, was nach der neuesten Kopie entschieden wurde: höchstens zehn Minuten Änderungen auf den Maschinen und so viel, wie seit der neuesten Kopie vergangen ist, die den Speicher außerhalb erreicht hat | OpsTend schickt jede neue Kopie seines Zustands von selbst nach außen, ohne auf das nächste Backup einer Anwendung zu warten. Sieh dir das Alter unter **Einstellungen → Außer Haus** an. |
| **Widerrufe nach der Kopie**: Ein API-Token, Konto, zweiter Faktor oder eine Maschine, die seitdem widerrufen oder entfernt wurde, funktioniert oder steht wieder in der Liste. Seitdem erstellte Tokens und Konten sind weg | Nach einer Wiederherstellung sagt OpsTend das zwei Wochen lang auf der Startseite. Sieh dir Konten, API-Tokens und Cluster und Rollen an und entferne erneut, was weg bleiben soll. Ersetze den [Datenschlüssel](sicherheit.md#den-datenschlussel-ersetzen), wenn eine Maschine entfernt wurde, weil man ihr nicht trauen konnte. |
| Die Daten von Anwendungen, die nach ihrem letzten Backup entstanden sind (darunter die Geheimnisse von OpenBao) | Backups laufen täglich. Ein öffentlicher Zugang wird erneut gesichert, sobald ein neuer Name live ging, damit seine Zertifikate nicht verloren gehen. |
| Deine DNS-Einträge und die Weiterleitung am Router für den öffentlichen Zugang | Sie liegen nicht in OpsTend. Richte die Namen auf den Ersatz-Zugangsrechner (oder gib ihm die alte Adresse). Bis der Name dort antwortet, liefert OpsTend ihn nicht wieder aus und sagt, welcher Eintrag fehlt. |
| Aufträge, die geplant waren oder liefen | Sie werden abgebrochen oder als fehlgeschlagen markiert: Sie können seitdem gelaufen sein. |

Anwendungen werden nie mit leeren Daten gestartet. OpenBao, eine Anwendung, die Daten
hielt, und ein öffentlicher Zugang, dessen Backup fehlt, bleiben gestoppt und sagen
warum; stelle jede aus der Kopie außerhalb wieder her (**Einstellungen → Außer Haus**,
dann **Wiederherstellen**).

## Warum zurückkehrende Controller nichts übernehmen können

Aufgegebene Controller wissen nichts davon. Zwei von ihnen wären zusammen noch immer die
Mehrheit des *alten* Clusters. Deshalb beginnt jede Wiederherstellung eine neue
**Geschichte**, eine Nummer, die jede Nachricht zwischen Knoten trägt:

- Nachrichten aus einer älteren Geschichte werden abgewiesen;
- ein Knoten, der von einer neueren hört, stimmt sofort nicht mehr ab und übernimmt diese
  Geschichte mit allen Daten, sobald ihr Leader ihn erreicht;
- von zwei Wiederherstellungen gilt die spätere.

Einen Fall kann keine Software verhindern: Erreichen sich die zurückgekehrten alten
Controller gegenseitig, aber **nicht** den wiederhergestellten, arbeiten sie als alter
Cluster, bis sie ihn erreichen. Was sie in dieser Zeit entscheiden, wird verworfen.
Nutze `recovery quorum` nur, wenn die anderen wirklich weg sind, oder schalte sie aus.

## Üben

Ein Backup ist nur so gut wie das letzte Mal, als es funktioniert hat.
`opstend recovery show FILE --open` fragt nach dem Code und prüft, ob sich die Kopie
öffnen lässt. Es ändert nichts.

Beide Wege wurden am 30. November 2026 auf virtuellen Maschinen im Lab erprobt: zwei von
drei Controllern ausgeschaltet und wiederhergestellt, danach wieder eingeschaltet; und
alle drei Controller verloren, auf einer neuen Maschine aus der Kopie eines Rechners an
einem anderen Standort wiederhergestellt, die Daten der Anwendungen aus Backups
zurückgeholt.
