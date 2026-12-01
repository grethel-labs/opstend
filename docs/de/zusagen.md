# Was 1.0 verspricht

OpsTend zählt seine Versionen wie [Semantic Versioning](https://semver.org):
**1.MINOR.PATCH**. Ein Patch behebt Fehler, eine Minor-Version fügt hinzu, und nur 2.0
darf etwas wegnehmen.

## Was in jeder 1.x gleich bleibt

- **Die HTTP-API** unter `/api` ([Referenz](../reference/api.md)): Jede Operation von 1.0
  behält Pfad und Methode, verlangt keinen neuen Pflicht-Parameter und kein neues
  Pflichtfeld und nimmt jedes Feld weiter an, das sie angenommen hat.
- **Der MCP-Server** ([KI-Programme](../mcp.md)): Jedes Werkzeug behält seinen Namen und
  nimmt seine Argumente weiter so an.
- **Die Konfiguration eines Knotens** `/etc/opstend/opstend.yaml`
  ([Referenz](../reference/config.md)): Eine Datei, die 1.0 gelesen hat, liest jede 1.x.
- **Die Dateiformate**: Adapter ([Format](../reference/adapter.md)) und `opstend apply`
  ([Format](../reference/apply.md)), die für 1.0 gültig sind, bleiben gültig.
- **Deine Daten**: Den Zustand des Clusters, Backups und Geheimnisse, die eine 1.x
  geschrieben hat, liest jede spätere 1.x. Ein Backup lässt sich mit derselben oder einer
  neueren Version wiederherstellen.

Das wird geprüft, nicht nur aufgeschrieben: `tests/contract/1.json` enthält jede
Operation, jedes MCP-Werkzeug und jeden Schlüssel von 1.0. Die Tests schlagen fehl, wenn
eine Änderung davon etwas wegnimmt oder zur Pflicht macht (`scripts/contract.py`).

Nicht als Schnittstelle zählt und sich in einer Minor-Version ändern darf: wie die Seiten
aussehen und aufgebaut sind, der Wortlaut von Meldungen, die Reihenfolge von Feldern in
einer Antwort, Vorabversionen (der Update-Kanal `preview`), die Demo und das Innenleben
(Python-Module, das Protokoll zwischen den Knoten, die Dateien unter `/var/lib/opstend`).

## Aktualisieren

- **Von jeder 1.x auf jede spätere 1.x, direkt und über die App**: Keine Version muss
  unterwegs installiert werden. Während einer Verteilung arbeiten Knoten der alten und
  der neuen Version zusammen; ein Knoten, der nicht gesund zurückkommt, wird auf seine
  alte Version zurückgesetzt.
- Vor jeder Minor-Version wird das Aktualisieren von jeder früheren Minor-Version auf
  Lab-Maschinen ausprobiert.
- **Von 0.x**: Versionen, die sich aus der App aktualisieren können (ab 0.26), tun das;
  ältere sagen in der App, dass sie zu alt sind, und werden einmal mit dem Installer
  aktualisiert (`install.sh --version 1.0.0`); ihre Daten bleiben erhalten.

## Wenn etwas wegfallen muss

Was 2.0 entfernen wird, wird in 1.x mindestens sechs Monate vorher markiert: in den
Release Notes, in dieser Referenz und in den Antworten der API mit dem Header
`Deprecation` ([RFC 9745](https://www.rfc-editor.org/rfc/rfc9745)) und, sobald das Datum
feststeht, `Sunset` ([RFC 8594](https://www.rfc-editor.org/rfc/rfc8594)).

## Sicherheitskorrekturen

- Die neueste 1.x bekommt jede Sicherheitskorrektur, als Patch-Version, die die App wie
  jedes andere Update anbietet.
- Nach dem Erscheinen von 2.0 bekommt die letzte 1.x noch **zwölf Monate** lang
  Sicherheitskorrekturen.
- Eine Schwachstelle meldest du vertraulich, wie in
  [SECURITY.md](https://github.com/grethel-labs/opstend/blob/main/SECURITY.md) beschrieben.

## Was 1.0 nicht behauptet

Alles in 1.0 wurde auf virtuellen Maschinen in einem Lab getestet. Wo nur echte Hardware
Gewissheit gibt, wird es noch nicht behauptet: Änderungen an UniFi-Geräten (als nicht
möglich angezeigt, mit Begründung), arm64-Server und echte Macs und Telefone über die
Browser-Tests hinaus. Siehe
[ROADMAP](https://github.com/grethel-labs/opstend/blob/main/ROADMAP.md).
