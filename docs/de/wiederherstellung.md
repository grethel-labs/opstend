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
| Gespeicherte Geheimnisse, der Schlüssel dazu, die Zertifizierungsstelle des Clusters | |

Wer eine Kopie öffnet, beherrscht die Flotte. Deshalb liegt sie nur verschlüsselt vor:
zu jedem Wiederherstellungscode ein neues Schlüsselpaar (X25519), der Inhalt mit
AES-256-GCM. Der Cluster kennt nur den öffentlichen Teil. Er kann also Kopien schreiben,
die ohne den Code niemand öffnet, nicht einmal ein Knoten, in den jemand eingebrochen ist.

Eine Kopie enthält jeden Datenschlüssel, der bei ihrer Erstellung in Gebrauch war. Nach
dem [Ersetzen des Datenschlüssels](sicherheit.md#den-datenschlussel-ersetzen) wird sofort
eine neue Kopie erstellt. Ältere Kopien öffnen sich weiter mit demselben
Wiederherstellungscode und enthalten, was damals gespeichert war.

## Ein Controller ist übrig

Mit drei Controllern arbeitet OpsTend weiter, wenn einer verloren geht. Sind zwei weg,
kann der letzte nicht allein entscheiden: Es lässt sich nichts ändern, und die App sagt
das.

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

Du brauchst eine Kopie und den Wiederherstellungscode. Nimm die neueste `.opr`-Datei aus
dem Ordner `recovery` eines Knotens, der überlebt hat, nimm die heruntergeladene, oder
hole sie mit [restic](https://restic.net) aus dem Speicher außerhalb der Flotte
(`apt install restic` oder das Paket deiner Distribution) – das Passwort des Repositorys
ist das, das OpsTend beim Einrichten angezeigt hat:

```sh
# S3: also AWS_ACCESS_KEY_ID and AWS_SECRET_ACCESS_KEY; SFTP: -r sftp:user@host:/path
export RESTIC_REPOSITORY=s3:https://s3.example.com/bucket/prefix RESTIC_PASSWORD=…
restic restore latest --tag opstend-state --target /root/opstend-copy
find /root/opstend-copy -name 'opstend-state-*.opr'
```

1. Installiere OpsTend wie gewohnt auf einer frischen Maschine. **Richte es nicht** im
   Browser ein.
2. Ohne Code ansehen, was die Kopie ist: `opstend recovery show opstend-state-….opr`
3. Wiederherstellen. Nenne einen der verlorenen Controller; die neue Maschine nimmt
   dessen Platz ein, damit die überlebenden Rechner sie erkennen:

   ```sh
   sudo systemctl stop opstend
   sudo opstend recovery restore opstend-state-….opr --as <name of a lost controller>
   sudo systemctl start opstend
   ```

   Der Befehl fragt nach dem Wiederherstellungscode. `--code-file` liest ihn stattdessen
   aus einer Datei.
4. Melde dich mit deinem Konto an wie bisher.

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
  (**Einstellungen → Außer Haus**), wenn kein Rechner eine behalten hat, und stelle sie
  dann wieder her. Erprobt am 2. Dezember 2026: ein ganzer Standort verloren, OpsTend und
  eine Anwendung auf einer frischen Maschine aus den Kopien außerhalb wiederhergestellt.
- Backups, die nach der Kopie entstanden sind, werden nicht aufgeführt. Die Kopie ist
  höchstens zehn Minuten älter als die letzte Änderung, wenn das Sichern funktioniert hat.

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
