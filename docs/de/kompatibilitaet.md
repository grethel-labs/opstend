# Kompatibilität

OpsTend zählt seine Versionen wie [Semantic Versioning](https://semver.org):
**MAJOR.MINOR.PATCH** – ein Patch behebt Fehler, eine Minor-Version fügt hinzu, eine
Major-Version darf etwas entfernen.

## Was die Tests prüfen

Die Schnittstellen von 1.0 sind in `tests/contract/1.json` festgehalten: jede Operation
der HTTP-API unter `/api` ([Referenz](../reference/api.md)), jedes Werkzeug des
MCP-Servers ([KI-Programme](../mcp.md)), jeder Schlüssel der Knoten-Konfiguration
([Referenz](../reference/config.md)) und der Formate für Adapter und `opstend apply`
([Adapter](../reference/adapter.md), [apply](../reference/apply.md)). Die Tests schlagen
fehl, wenn eine Änderung davon etwas entfernt, einen neuen Parameter oder ein neues Feld
zur Pflicht macht oder ein Feld nicht mehr annimmt (`scripts/contract.py`,
`tests/test_contract.py`).

Nicht von dieser Prüfung erfasst: wie die Seiten aussehen und aufgebaut sind, der
Wortlaut von Meldungen, die Reihenfolge von Feldern in einer Antwort, Vorabversionen (der
Update-Kanal `preview`), die Demo und das Innenleben (Python-Module, das Protokoll
zwischen den Knoten, die Dateien unter `/var/lib/opstend`).

## Getestete Aktualisierungen

Am 5. Dezember 2026 auf Lab-Maschinen: die neueste Patch-Version jeder Minor-Version von
0.2 bis 0.46 und 0.47.0 (46 Versionen), jeweils mit ihrem eigenen Installer installiert
und eingerichtet, dann auf 0.47.1 aktualisiert. Alle 46 liefen danach gesund und mit
ihren Daten. 0.47.1 wurde dann über die App auf 0.47.3 aktualisiert und ein Lab aus
fünf Knoten von 0.47.3 auf 0.47.4, den Code von 1.0, ein Knoten nach dem anderen.

- Ab 0.22 läuft das Update über die App; hier taten das 24 Versionen.
- 0.32 und 0.33 fragen nur die API von GitHub nach einer neuen Version; neuere Versionen
  weichen auf die Release-Seiten aus, wenn die Grenze der API von 60 Anfragen pro Stunde
  und Adresse aufgebraucht ist. Im Lab teilen sich etwa zehn Maschinen eine Adresse und
  hatten sie aufgebraucht, daher nahmen diese beiden den Installer, wie die App sagt,
  auf 0.47.1 und auf 0.47.3, und liefen danach gesund und mit ihren Daten. Am
  2. Dezember 2026, als die Grenze frei war, aktualisierten sie sich über die App.
- 0.2 bis 0.21 können sich nicht aus der App aktualisieren, sagen das dort und wurden
  einmal mit dem Installer aktualisiert (`install.sh --version …`).

Während einer Verteilung arbeiten Knoten der alten und der neuen Version zusammen; ein
Knoten, der nicht gesund zurückkommt, wird auf seine alte Version zurückgesetzt.

## Wenn eine Operation abgekündigt wird

Eine Operation, die entfernt werden soll, wird in den Antworten der API mit dem Header
`Deprecation` ([RFC 9745](https://www.rfc-editor.org/rfc/rfc9745)) markiert, mit
`Sunset` ([RFC 8594](https://www.rfc-editor.org/rfc/rfc8594)), sobald ein Datum feststeht,
und mit `deprecated` in der OpenAPI-Beschreibung. In 1.0 abgekündigt und weiter
nutzbar:

| Abgekündigt | Seit | Stattdessen | Sunset |
| --- | --- | --- | --- |
| `GET /api/network/modules` | 4. Dezember 2026 | `GET /api/network/sources` (dieselbe Liste) | keiner gesetzt |
| Konfigurationsschlüssel `integrations.unifi` | 4. Dezember 2026 | `integrations.network` mit `type: unifi`; der alte Schlüssel wird weiter gelesen und übernommen, mit einer Warnung im Log | keiner gesetzt |
| Aktionsnamen `unifi.*` (etwa `unifi.device_restart`) | 4. Dezember 2026 | `network.*`; die alten Namen führen die neuen Aktionen aus | keiner gesetzt |
| `PUT /api/vulnerability-data` und das Feld `fallback` von `PUT /api/vulnerability-data/external` | 6. Dezember 2026 | nichts: OpsTend fragt osv.dev, KEV und EPSS nicht mehr selbst, es gibt also nichts, worauf es ausweichen könnte. Beides wird angenommen und ändert nichts; `fallback` ist in Antworten immer `false` | keiner gesetzt |

## Eine Änderung für die Sicherheit

`DELETE /api/offsite` (Backups nicht mehr zum ersten Backup-Ziel kopieren) braucht im
Body `your_password`, das eigene Passwort des Administrators, der es aufruft. Seit es
Speicherorte gibt, entfernt der Aufruf diesen ganzen Ort mit
seinen Geheimnissen, und jede solche Änderung braucht eine bestätigte Identität, wie bei
`DELETE /api/storage/locations/{id}`. Ein Aufruf ohne das Feld wird mit 422 beantwortet,
einer mit falschem Passwort mit 403. Der Vertragstest meldet das nicht, weil das Feld in
der Beschreibung der API einen Standardwert hat.

## Einstellungen ändert ein Auftrag

Bis zum 23. Dezember 2026 speicherten die Aufrufe, die Einstellungen ändern, sofort. Jetzt
bereiten sie einen Auftrag vor: Die Antwort ist `202`, in derselben Form wie bisher mit den
Werten, die noch gelten, dazu `job` und seine Adresse in `Location`; die Änderung gilt, sobald
ein Mensch den Auftrag freigegeben hat. `200` heißt, dass nichts wartet: Alles war schon so.
Den Notschalter in der Web-App einzuschalten wirkt weiterhin sofort. Das betrifft `PUT` auf
`/api/policy`, `/api/zorec/settings`,
`/api/notifications`, `/api/apps/update-default`, `/api/catalog/look`,
`/api/relocation/settings`, `/api/public-entry/external`, `/api/network/modules/router`
(die Antwort ist eine Liste, den Auftrag nennt also nur `Location`), `/api/hosts/{id}/update-mode` und
`/api/workloads/{id}/update-policy`, `/backup-policy` und `/recovery-policy` sowie
`POST /api/policy/preset`. Ein Skript, das sich auf die sofortige Änderung verließ, muss auf
seinen Auftrag warten. Es betrifft auch `PUT` auf `/api/catalog/sources`, `/api/catalog/{id}/build-hosts`,
`/api/cluster/nodes/{id}/controller`, `/api/directory/external`, `/api/storage/rules` und
`/api/vulnerability-data/external` (hier auch `DELETE`). Die Aufträge für
Controller, Directory und Speicherregeln gibt nur ein Administrator frei, der in der Web-App
angemeldet ist. `POST /api/settings/changes` ändert jede davon mit ihrem Namen, außer dem
Directory und den Speicherregeln.

## Sicherheit

Eine Schwachstelle meldest du vertraulich, wie in
[SECURITY.md](https://github.com/grethel-labs/opstend/blob/main/SECURITY.md) beschrieben.

## Was nicht getestet wurde

Alles oben wurde auf virtuellen Maschinen in einem Lab getestet. Ebenso die
Netzwerkquellen OPNsense 26.7, OpenWrt 25.12.6, RouterOS 7.24.7 (über REST und über SNMP)
und Net-SNMP 5.9 auf Debian 13, aber nicht an Hardware-Switches, Firewalls oder
Access Points; UniFi nur gegen aufgezeichnete Antworten
([Netzwerkquellen](../network-sources.md#kinds-of-source)). arm64-Server und echte Macs
und Telefone über die Browser-Tests hinaus wurden nicht getestet. Siehe die
[ROADMAP](https://github.com/grethel-labs/opstend/blob/main/ROADMAP.md).

Auf Debian 12 geht zweierlei noch nicht: Mit seinem Podman 4.3 lassen sich Anwendungen mit
einer Erlaubnisliste für ausgehende Verbindungen nicht installieren, weil ihr Ausgangs-Proxy
nicht startet ([#924](https://github.com/grethel-labs/opstend/issues/924)); mit seinem restic 0.14 lässt sich kein Speicherort anlegen,
es gibt also keine Sicherung außerhalb der Flotte ([#925](https://github.com/grethel-labs/opstend/issues/925)). Der Geheimnisspeicher
(OpenBao) lässt sich installieren.
