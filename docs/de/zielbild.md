# Zielbild: Kern, Dienste, Anwendungen

Dieses Konzept beschreibt, **wohin** OpsTend gebaut wird. Was heute schon läuft, steht in
der [Roadmap](https://github.com/grethel-labs/opstend/blob/main/ROADMAP.md); alles hier
gilt erst als fertig, wenn es dort so steht.

## Die Idee in drei Schichten

| Schicht | Was dazugehört | Regel |
| --- | --- | --- |
| **Kern** | Controller, Agent auf jedem Host, Aufträge, Adapter, Richtlinien, Web-App; die CA für das gegenseitige TLS der Knoten, der Bootstrap, der OpenBao öffnet und wiederherstellt, eine lokale Notfall-Anmeldung, der Reparaturweg über Podman | Läuft allein. Einen Dienst-Container zu reparieren braucht nie denselben Dienst. |
| **Systemdienste** | VPN, Geheimnisse, Zugangs-Vermittler für KI, Identität, Zertifikate und DNS, Zeit, öffentlicher Zugang, KI-Modell, Backup-Speicher | OpsTends eigene Container (oder VMs, wo ein Container nicht reicht), die OpsTend wie jede andere Anwendung installiert, sichert, aktualisiert und kapselt und selbst nutzt. Auch unabhängige Anwendungen dürfen sie nutzen. |
| **Unabhängige Anwendungen** | alles andere | Dürfen Dienste nutzen (Anmeldung, Geheimnisse, Zertifikate) und selbst welche anbieten. |

## Steckplätze statt fester Abhängigkeiten

Jede Fähigkeit, die das System braucht, ist ein **Steckplatz** mit austauschbarem Anbieter:
von OpsTend als einer seiner eigenen Container betrieben oder ein eigener, externer.
**Anwendungen → Systemdienste** zeigt je Steckplatz, was ihn gerade füllt, welche
Anwendungen ihn anbieten und ob OpsTend sie jeweils nutzt. *(gibt es)* markiert, was heute
funktioniert, *(entschieden)*, was der Eigentümer entschieden hat und noch nicht gebaut
ist, *(nicht gebaut)*, was ohne Entscheidung geplant ist; den Stand führt die
[Roadmap](https://github.com/grethel-labs/opstend/blob/main/ROADMAP.md).

**Ein Anbieter je Steckplatz, als Container betrieben** (Entscheidung des Eigentümers).
Systemdienste laufen, wo immer das möglich und sinnvoll ist, als OpsTends eigene
Container, und OpsTend nutzt sie selbst; so ist das System leichter zu verstehen. Ein
Steckplatz, für den es einen von OpsTend betriebenen Container gibt, bekommt **keinen
eingebauten Zwilling**: keine doppelte Pflege zweier ähnlicher Systeme. Externe Anbieter
bleiben wählbar. Eingebaut bleibt der **Kern**, kein Zwilling eines Dienstes:

- die CA für das gegenseitige TLS der Knoten;
- der Bootstrap, der OpenBao öffnet und wiederherstellt;
- eine lokale Notfall-Anmeldung;
- der Agent auf dem Host und sein Reparaturweg über Podman.

Einen Dienst-Container zu reparieren darf nie denselben Dienst brauchen.

| Steckplatz | Kern (bleibt eingebaut) | Von OpsTend betrieben | Eigener, externer | Heute eingebaut |
| --- | --- | --- | --- | --- |
| Fernzugriff (VPN) | keiner | der WireGuard-Hub als Systemdienst-Container *(entschieden)*; NetBird *(nicht gebaut)* | eigener WireGuard-Server oder Hosts, die schon über irgendein VPN verbunden sind *(gibt es)* | der WireGuard-Hub in den OpsTend-Knoten *(gibt es; zieht in den Container)* |
| Geheimnisse | der Bootstrap, der OpenBao öffnet und wiederherstellt | OpenBao *(gibt es)*, als einziger Speicher *(entschieden)* | eigenes OpenBao oder HashiCorp Vault *(gibt es)* | verschlüsselter Speicher im Cluster *(gibt es; entfällt bis auf den Bootstrap)* |
| Identität (Nutzer, Gruppen, Anmeldung) | eine lokale Notfall-Anmeldung | ein Identitäts-Container, mit dem sich OpsTend selbst anmeldet *(entschieden)*; FreeIPA als Verzeichnis, authentik als Anmeldedienst *(nicht gebaut)* | beliebiger OpenID-Connect-Anbieter, Gruppen auf Rollen abgebildet *(gibt es)*; ein LDAP-Verzeichnis *(nicht gebaut)* | OpsTends eigene Konten *(gibt es; nur die Notfall-Anmeldung bleibt)* |
| Zertifikate und DNS | die CA für das gegenseitige TLS der Knoten *(gibt es)* | FreeIPA *(nicht gebaut)* | vorhandene CA und vorhandenes DNS *(nicht gebaut)*; veröffentlichte Anwendungen bekommen Zertifikate von jeder ACME-Stelle, siehe *Öffentlicher Zugang* | dieselbe CA, nur für OpsTends Knoten |
| Zeit | keiner | eigener NTP-Dienst *(nicht gebaut)* | vorhandener NTP-Server *(nicht gebaut)* | Zeitdienst jedes Hosts, aus seinem Betriebssystem *(gibt es)* |
| Benachrichtigungen | keiner | ein ntfy-Server aus einem Adapter *(gibt es)* | ntfy, E-Mail (SMTP) oder ein Webhook *(gibt es)* | Web Push an die Browser, die du zulässt *(gibt es)* |
| KI-Modell | keiner | der Modell-Dienst auf eigener Hardware oder das KI-Gateway *(gibt es)* | externe KI-API *(gibt es)* | keines: Zorec arbeitet auch ohne *(gibt es)* |
| Zugänge für KI | keiner | der Zugangs-Vermittler *(nicht gebaut)* | keiner | keiner |
| Backups | keiner | keiner | eine Kopie außerhalb der Flotte auf S3 oder SFTP *(gibt es)* | jede Nacht auf einen anderen Host der Flotte *(gibt es)* |
| Schwachstellendaten | keiner | der advisories-Dienst *(gibt es)*, als einzige Quelle *(entschieden)* | advisories anderswo betrieben oder ein eigener Dienst mit demselben Vertrag *(gibt es)* | OpsTend fragt osv.dev, KEV und EPSS selbst *(gibt es; entfällt)* |
| Gemeinsamer Speicher | keiner | ein Speicher-Pool *(nicht gebaut)* | keiner | keiner |
| Öffentlicher Zugang | keiner | Caddy auf einem Eingangsknoten, Zertifikate per ACME, offen oder auf Adressbereiche beschränkt, ohne vorgeschaltete Anmeldung *(gibt es)* | eigener Reverse-Proxy; OpsTend listet die Routen dafür *(gibt es)* | keiner: nichts ist veröffentlicht |

**Entschieden, noch nicht gebaut:**

- **Geheimnisse:** nur OpenBao; eingebaut bleibt nur der Bootstrap, der es öffnet und
  wiederherstellt.
- **Schwachstellendaten:** nur der advisories-Dienst.
- **Identität:** ein Identitäts-Container, mit dem sich OpsTend selbst anmeldet, dazu ein
  lokales Notfall-Konto.
- **Fernzugriff:** der WireGuard-Hub als Systemdienst-Container.

Bis jeder dieser Schritte gebaut ist, arbeitet der heutige eingebaute Anbieter weiter, und
die Seite der Systemdienste sagt, welcher gerade genutzt wird.

1. **Keine Henne-Ei-Fallen.** Was nötig ist, um einen Dienst wiederherzustellen, liegt nie
   nur in diesem Dienst. Der Bootstrap, der OpenBao öffnet und wiederherstellt, gehört zum
   Kern; die lokale Notfall-Anmeldung funktioniert auch ohne Identitätsdienst.
2. **Fällt ein Dienst aus, bleibt die Verwaltung bedienbar.** Sie sagt, was gerade nicht
   geht.
3. **Wechsel sind Aufträge.** Von einem Anbieter zum anderen wird mit Vorschau, Prüfung
   und Weg zurück umgestellt.

Ein Adapter beschreibt, was er **anbietet** (`provides: [<slot>]`), und jeder Steckplatz
hat einen Vertrag, den alles einhalten muss, was ihn füllt
([Interfaces → Slot contracts](../reference/interfaces.md#slot-contracts)). Dienste in
eigenen Repositories (advisories, inference) bringen ihre Adapter mit und kommen als
gewöhnliche Adapter-Updates zu OpsTend. **Nicht gebaut:** Adapter, die angeben, was sie
**brauchen**; dass OpsTend für eine Anwendung, die „Anmeldung per OIDC“ braucht, beim
Anbieter einen Client anlegt, einträgt und beim Entfernen wieder abräumt; Gruppen des
Identitätsdienstes auf Rollen von Anwendungen abbilden (auf OpsTends eigene Rollen geht
es); VMs als Laufzeit für Dienste.

## KI-Zugänge nutzen, ohne sie zu sehen

Ein **Zugangs-Vermittler** ist ein eigener, gekapselter Systemdienst zwischen dem
Geheimnisspeicher und allem, was KI ist (Zorec oder andere Agenten, etwa über MCP).
Die KI bekommt nie einen Wert, sondern nur eine **Erlaubnis**, etwas tun zu lassen:

- **Web-Anfragen:** Die KI beschreibt die Anfrage, der Vermittler setzt den Zugang ein und
  schickt sie nur an festgelegte Ziele, Methoden und Pfade. Die Antwort wird von dem
  Geheimnis bereinigt.
- **Datenbanken und ähnliches:** kurzlebige Zugänge, über die der Vermittler die
  Verbindung selbst führt.
- **Nicht:** beliebige Befehle mit dem Geheimnis in einer Umgebungsvariablen. Ein Befehl,
  den die KI wählt, könnte den Wert ausgeben oder verschlüsselt verschicken.

Jede Erlaubnis nennt, wer, wohin, was und wie lange; Schreibendes kann eine Freigabe
verlangen; alles steht im Protokoll.

## Den KI-Dienst ohne KI installieren

Der Modell-Dienst ist eine unabhängige Anwendung, die den Steckplatz „KI-Modell“ füllt.
Damit das ohne KI geht, ist er ein **geprüfter, mitgelieferter Adapter**, kein von der KI
gebauter: OpsTend prüft die Hardware, schlägt aus einer festen Tabelle passende Modelle
vor und lädt sie mit Prüfsumme. Zorec arbeitet bis dahin regelbasiert. Beim Einrichten
wählt man: **keine KI, hier betreiben oder externe API**. Der Dienst bekommt keine
Geheimnisse und kann nichts im Cluster auslösen.

## Netzwerkquellen

UniFi ist **eine** Netzwerkquelle unter mehreren. Jede Quelle meldet, was sie lesen
(Geräte, Anschlüsse, LLDP-Nachbarn, Netze, Clients, Firewall-Regeln, Portweiterleitungen,
DHCP-Leases) und ändern kann (Neustart, Firmware, PoE, Portprofile, VLANs, Sperren).
Netzkarte und Prüfungen arbeiten nur mit diesen allgemeinen Begriffen, mehrere Quellen
zugleich werden zu einem Bild zusammengeführt, und die App bietet nur an, was eine Quelle
beherrscht. Jede Quelle zeigt, wie sie geprüft ist. Ändernder Netzwerk-Code kommt nie
ungeprüft aus der KI.

**Gebaut:** die gemeinsame Schnittstelle; UniFi und der Linux-Router darauf; SNMP,
OPNsense, OpenWrt und MikroTik lesend über ihre offiziellen Schnittstellen; jede davon in
der App hinzufügbar; das Zusammenführen ([Netzwerkquellen](../network-sources.md)).
**Nicht gebaut:** Änderungen über SNMP, OPNsense, OpenWrt und MikroTik (eine Änderung
braucht eine dokumentierte Schnittstelle und einen Test an einem echten Gerät); UniFi
über Ubiquitis offizielle Network API, die keine Firewall-Regeln und Portprofile bietet.

## Zusammengehörige Anwendungen

Zwei Arten von Verbindung:

- **Fest verbunden** (Anwendung und ihre Datenbank): ein **Verbund**. Er wird gemeinsam
  gesichert (zum selben Zeitpunkt), wiederhergestellt, verschoben, nach einem Ausfall neu
  gestartet und in abgestimmter Reihenfolge aktualisiert. Innerhalb eines Adapters ist das
  heute schon so.
- **Lose verbunden** (etwa ein Dienst, der nur Daten abholt): eine eigene Anwendung mit
  einem **Konnektor** (Ziel, Port, Zugang). Zieht das Ziel um, stellt OpsTend nur den
  Konnektor um und prüft die Verbindung.

Die Grenzen bleiben dabei dicht: Jede Verbindung ist ausdrücklich, eng und sichtbar, auch
über Hosts hinweg.

## Wem welcher Knoten wie viel glaubt

| Stufe | Wer | Darf und hat |
| --- | --- | --- |
| **Controller** | nur von dir ausgewählte Knoten, etwa zu Hause | entscheidet, hält Cluster-Daten und Schlüssel, zeigt die Web-App |
| **Mitglied** | eigene Rechner im Heimnetz | wie heute |
| **Verwaltet** | Standard für externe Rechner | führt aus und berichtet über sich selbst |

**Sicherheit ohne Bedienpreis:** Verwaltete Knoten bekommen **dieselbe Steuerung** wie alle
anderen: Updates, Patches, Backups, Anwendungen, Konsole. Gewählt wird die Stufe einmal
beim Hinzufügen, mit der sicheren Voreinstellung. Bedient wird immer auf einem Controller;
die Web-App eines verwalteten Knotens zeigt nur den Weg dorthin. Von unterwegs erreicht man
den Controller über das VPN.

Stand dieser Stufe:

1. **Umgesetzt:** Verwaltete Knoten können nichts mehr entscheiden und nur noch über sich
   selbst berichten ([Sicherheit](sicherheit.md)).
2. **Umgesetzt:** Sie behalten weder eine Kopie der Cluster-Daten noch den
   Datenschlüssel. Sie bekommen nur, was ihr eigener Auftrag braucht. Ein Einbruch dort
   bleibt so dort.
3. **Umgesetzt:** In der App festlegen, welche Knoten Controller sein dürfen.
4. **Umgesetzt:** Der Datenschlüssel für gespeicherte Geheimnisse lässt sich ersetzen
   ([Sicherheit](sicherheit.md#den-datenschlussel-ersetzen)).

## Reihenfolge

1. ~~Verwaltete Knoten ohne Datenkopie und Schlüssel; Controller wählbar~~ (umgesetzt).
2. ~~Schnittstelle für Netzwerkquellen: UniFi und Linux-Router darauf; SNMP, OPNsense,
   OpenWrt und MikroTik~~ (gebaut; nur lesend, außer UniFi und Linux-Routern).
3. Verbünde und Konnektoren, auch über Hosts.
4. Steckplätze im Adapter-Format (`provides` und ein Vertrag je Steckplatz: umgesetzt);
   Identität (OpsTend-Anmeldung per OIDC mit Gruppen, Notfall-Konto bleibt: umgesetzt),
   OpenBao (umgesetzt), Modell-Dienst (umgesetzt), Zugangs-Vermittler (nicht gebaut),
   „braucht“ (nicht gebaut).
5. Ein Anbieter je Steckplatz (entschieden): Geheimnisse nur in OpenBao,
   Schwachstellendaten nur vom advisories-Dienst, ein Identitäts-Container, mit dem sich
   OpsTend anmeldet, der WireGuard-Hub als Systemdienst-Container.
6. FreeIPA und authentik als von OpsTend betriebene Dienste (nicht gebaut). FreeIPA
   braucht in der Praxis eine eigene VM; dafür muss OpsTend VMs als Laufzeit für Dienste
   beherrschen.

## OpenBao

Gebaut: OpenBao, von OpsTend betrieben, oder ein eigenes OpenBao oder Vault, mit beiden
Wegen zum Entsiegeln und Berechtigungen je Node ([Geheimnisse und OpenBao](geheimnisse.md)).
Entschieden: OpenBao wird der einzige Speicher für Geheimnisse; eingebaut bleibt nur der
Bootstrap, der es öffnet und wiederherstellt.

**Entsiegeln.** OpenBao startet nach jedem Neustart versiegelt. Es gibt beide Wege:

- **Automatisch** (Voreinstellung): OpsTend entsiegelt selbst. Bequem, aber wer einen
  Controller übernimmt, kann dann auch OpenBao öffnen.
- **Manuell:** Eine Person entsiegelt. Sicherer, und trotzdem leicht zu bedienen:
  Nachricht aufs Handy, eine Seite zum Einfügen des Schlüssels (OpsTend reicht ihn nur
  weiter und speichert ihn nicht), wahlweise ein Schlüssel oder zum Beispiel 2 von 3
  Teilen mit sichtbarem Zwischenstand, dazu die Anwendungen, die warten.

**Berechtigungen je Node, in der Weboberfläche.** Von selbst bekommt ein Node nur, was
die Anwendungen darauf brauchen; das zieht beim Verschieben mit. Alles Weitere gibt eine
Person frei, je Node und Bereich zum Lesen oder zum Lesen und Ändern, bei externen Nodes
mit Warnung. Je Node ist zu sehen, was er darf und warum; Freigaben und Zugriffe werden
protokolliert. Entziehen sperrt künftige Zugriffe. Was schon gelesen wurde, kann der
Node behalten, deshalb fordert OpsTend dann dazu auf, das Geheimnis zu ändern.
