# Wiederherstellung nach einem Ausfall

OpsTend läuft auf den Rechnern, um die es sich kümmert. Es muss also verkraften, dass
welche davon verloren gehen. Hier steht, was du einmal einrichtest und was du tust,
wenn etwas weg ist. English: [Disaster recovery](../disaster-recovery.md).

## Einmal einrichten

Öffne **Einstellungen → OpsTend-Backup** und wähle **Wiederherstellungscode erzeugen**.

- Der Code wird **genau einmal** angezeigt. OpsTend behält ihn nicht. Lege ihn in deinen
  Passwortmanager oder schreibe ihn auf, und bewahre ihn **außerhalb deiner Rechner** auf.
- Ab dann sichert der führende Knoten den Stand von OpsTend selbst: spätestens zehn
  Minuten nach einer Änderung und mindestens einmal am Tag.
- Jeder Knoten behält die neuesten Kopien, auch Rechner an anderen Standorten, unter
  `/var/lib/opstend/recovery/`. Lesen können sie sie nicht.

Solange es keinen Code gibt, erinnert dich die Startseite daran.

Auf derselben Seite kannst du die neueste Kopie herunterladen und beim Code aufbewahren.
Das hilft, wenn alle Rechner gleichzeitig weg sind.

### Was eine Kopie enthält

| Enthalten | Nicht enthalten |
| --- | --- |
| Konten, zweite Faktoren, Schlüssel der API-Tokens | Die Daten deiner Anwendungen (siehe [Backups](../backups.md)) |
| Einstellungen, Regeln, Anbindungen, Benachrichtigungen | Ältere Messwerte und Bestandsdaten (sie werden neu eingelesen) |
| Anwendungen mit ihren Adaptern, Verzeichnis der Backups | Was nach der Kopie entschieden wurde |
| Gespeicherte Geheimnisse, der Schlüssel dazu, die Zertifizierungsstelle des Clusters | |

Wer eine Kopie öffnen kann, beherrscht deine Rechner. Deshalb liegt sie nur verschlüsselt
vor: zu jedem Wiederherstellungscode ein eigenes Schlüsselpaar (X25519), der Inhalt mit
AES-256-GCM. Der Cluster kennt nur den öffentlichen Teil. Er kann also Kopien schreiben,
die ohne den Code niemand öffnet, auch kein gekaperter Knoten.

Eine Kopie enthält jeden Datenschlüssel, der bei ihrer Erstellung in Gebrauch war. Nach
dem [Ersetzen des Datenschlüssels](../security.md#replacing-the-data-key) wird sofort eine
neue Kopie erstellt. Ältere Kopien öffnen sich weiter mit demselben Code und enthalten,
was damals gespeichert war.

## Ein Controller ist übrig

Mit drei Controllern arbeitet OpsTend weiter, wenn einer ausfällt. Sind zwei weg, kann
der letzte nicht allein entscheiden: Es lässt sich nichts ändern, und die App sagt das.

Kommen die anderen zurück, warte einfach. Sind sie **endgültig weg**, führe auf dem
Controller, der noch läuft, aus:

```sh
sudo systemctl stop opstend
sudo opstend recovery quorum
sudo systemctl start opstend
```

- Alles, wovon dieser Knoten weiß, bleibt erhalten, auch Aufträge, die auf ihren
  Zeitpunkt warten. Gerade laufende Aufträge werden als fehlgeschlagen markiert.
- Änderungen, die nur die verlorenen Controller angenommen hatten, sind weg.
- Der Befehl verweigert sich, solange ein anderer Controller noch antwortet.
- Er verweigert sich auch, wenn diesem Knoten der Schlüssel zu gespeicherten
  Geheimnissen fehlt. Das passiert nur einem Controller, der beim [Ersetzen des
  Datenschlüssels](../security.md#replacing-the-data-key) nicht da war. Führe den Befehl
  auf einem anderen überlebenden Controller aus oder stelle aus einer Kopie wieder her.
- Kommen die anderen später zurück, macht OpsTend sie wieder zu Controllern.

## Kein Controller ist übrig

Du brauchst eine Kopie und den Wiederherstellungscode. Nimm die neueste `.opr`-Datei aus
dem Ordner `recovery` eines Knotens, der überlebt hat, oder die heruntergeladene.

1. Installiere OpsTend wie gewohnt auf einer frischen Maschine. **Richte es nicht** im
   Browser ein.
2. Ohne Code ansehen, was die Kopie ist: `opstend recovery show opstend-state-….opr`
3. Wiederherstellen. Nenne einen der verlorenen Controller; die neue Maschine nimmt
   dessen Platz ein, damit die überlebenden Rechner sie erkennen:

   ```sh
   sudo systemctl stop opstend
   sudo opstend recovery restore opstend-state-….opr --as <Name eines verlorenen Controllers>
   sudo systemctl start opstend
   ```

   Der Befehl fragt nach dem Code. Mit `--code-file` liest er ihn aus einer Datei.
4. Melde dich mit deinem Konto an wie bisher.

Was dich erwartet:

- Überlebende Rechner verbinden sich von selbst wieder. OpsTends eigenes VPN kommt auf
  der neuen Maschine mit denselben Schlüsseln und derselben Adresse zurück. Leitet dein
  Router den VPN-Port an eine feste Adresse weiter, zeige ihn auf die neue Maschine oder
  gib ihr die alte Adresse.
- Geplante Aufträge werden **abgebrochen**: Sie können seit der Kopie gelaufen sein.
- Anwendungen der verlorenen Maschine werden als defekt angezeigt. **OpsTend startet sie
  nicht mit leeren Daten.** Stelle jede aus einem Backup auf einem überlebenden Rechner
  wieder her (Anwendung öffnen, **Backups**).
- Backups, die nach der Kopie entstanden sind, werden nicht aufgeführt. Die Kopie ist
  höchstens zehn Minuten älter als die letzte Änderung, wenn das Sichern funktioniert hat.

## Warum zurückkehrende Controller nichts übernehmen können

Aufgegebene Controller wissen nichts davon. Zwei von ihnen wären noch immer die Mehrheit
des **alten** Clusters. Deshalb beginnt jede Wiederherstellung eine neue **Geschichte**,
eine Nummer, die jede Nachricht zwischen Knoten trägt:

- Nachrichten aus einer älteren Geschichte werden abgewiesen.
- Ein Knoten, der von einer neueren hört, stimmt sofort nicht mehr ab und übernimmt sie
  mit allen Daten, sobald ihr führender Knoten ihn erreicht.
- Von zwei Wiederherstellungen gilt die spätere.

Einen Fall kann keine Software verhindern: Erreichen sich die zurückgekehrten alten
Controller gegenseitig, aber **nicht** den wiederhergestellten, arbeiten sie als alter
Cluster weiter, bis sie ihn erreichen. Was sie in dieser Zeit entscheiden, wird
verworfen. Nutze `recovery quorum` nur, wenn die anderen wirklich weg sind, oder schalte
sie aus.

## Üben

Ein Backup ist so gut wie der letzte Versuch, es zu nutzen. `opstend recovery show DATEI
--open` fragt nach dem Code und prüft, ob sich die Kopie öffnen lässt. Geändert wird
nichts.

Beide Wege wurden am 30. November 2026 auf virtuellen Maschinen im Lab erprobt: zwei von
drei Controllern ausgeschaltet, wiederhergestellt und danach wieder eingeschaltet; und
alle drei Controller verloren, auf einer neuen Maschine aus der Kopie eines Rechners an
einem anderen Standort wiederhergestellt, die Daten der Anwendungen aus ihren Backups.
