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

Am 2. Dezember 2026 auf Lab-Maschinen: die neueste Patch-Version jeder Minor-Version von
0.2 bis 0.34 (33 Versionen), jeweils mit ihrem eigenen Installer installiert und
eingerichtet, dann auf 0.35.2 aktualisiert, den Code von 1.0. Alle 33 liefen danach
gesund und mit ihren Daten. Ab 0.22 lief das Update über die App; 0.2 bis 0.21 können
sich nicht aus der App aktualisieren, sagen das dort und wurden einmal mit dem Installer
aktualisiert (`install.sh --version …`).

Während einer Verteilung arbeiten Knoten der alten und der neuen Version zusammen; ein
Knoten, der nicht gesund zurückkommt, wird auf seine alte Version zurückgesetzt.

## Wenn eine Operation abgekündigt wird

Eine Operation, die entfernt werden soll, wird in den Antworten der API mit dem Header
`Deprecation` ([RFC 9745](https://www.rfc-editor.org/rfc/rfc9745)) markiert, mit
`Sunset` ([RFC 8594](https://www.rfc-editor.org/rfc/rfc8594)), sobald ein Datum feststeht,
und mit `deprecated` in der OpenAPI-Beschreibung. In 1.0 war keine abgekündigt. Seitdem:

| Abgekündigt | Seit | Stattdessen | Sunset |
| --- | --- | --- | --- |
| `GET /api/network/modules` | 4. Dezember 2026 | `GET /api/network/sources` (dieselbe Liste) | keiner gesetzt |
| Konfigurationsschlüssel `integrations.unifi` | 4. Dezember 2026 | `integrations.network` mit `type: unifi`; der alte Schlüssel wird weiter gelesen und übernommen, mit einer Warnung im Log | keiner gesetzt |
| Aktionsnamen `unifi.*` (etwa `unifi.device_restart`) | 4. Dezember 2026 | `network.*`; die alten Namen führen die neuen Aktionen aus | keiner gesetzt |

## Sicherheit

Eine Schwachstelle meldest du vertraulich, wie in
[SECURITY.md](https://github.com/grethel-labs/opstend/blob/main/SECURITY.md) beschrieben.

## Was nicht getestet wurde

Alles oben wurde auf virtuellen Maschinen in einem Lab getestet. Netzwerkquellen außer
Linux-Routern an echten Geräten (UniFi, SNMP, OPNsense, OpenWrt und MikroTik wurden gegen
aufgezeichnete oder von Hand geschriebene Antworten und einen SNMP-Simulator getestet),
arm64-Server und echte Macs
und Telefone über die Browser-Tests hinaus wurden es nicht. Siehe die
[ROADMAP](https://github.com/grethel-labs/opstend/blob/main/ROADMAP.md).
