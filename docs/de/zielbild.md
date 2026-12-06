# Zielbild: Kern, Dienste, Anwendungen

Dieses Konzept beschreibt, **wohin** OpsTend gebaut wird. Was heute schon läuft, steht in
der [Roadmap](https://github.com/grethel-labs/opstend/blob/main/ROADMAP.md); alles hier
gilt erst als fertig, wenn es dort so steht.

## Die Idee in drei Schichten

| Schicht | Was dazugehört | Regel |
| --- | --- | --- |
| **Kern** | Controller, Agent auf jedem Host, Aufträge, Adapter, Richtlinien, Web-App | Läuft allein. Kein Dienst darunter ist nötig, um die Flotte zu verwalten oder zu reparieren. |
| **Systemdienste** | VPN, Geheimnisse, Zugangs-Vermittler für KI, Identität, Zertifikate und DNS, Zeit, öffentlicher Zugang, KI-Modell, Backup-Speicher | Sind selbst Anwendungen (Container oder VMs), die OpsTend wie jede andere installiert, sichert, aktualisiert und kapselt. Auch unabhängige Anwendungen dürfen sie nutzen. |
| **Unabhängige Anwendungen** | alles andere | Dürfen Dienste nutzen (Anmeldung, Geheimnisse, Zertifikate) und selbst welche anbieten. |

## Steckplätze statt fester Abhängigkeiten

Jede Fähigkeit, die das System braucht, ist ein **Steckplatz** mit austauschbarem Anbieter:
eingebaut, von OpsTend als Anwendung betrieben oder ein eigener, externer.
**Anwendungen → Systemdienste** zeigt je Steckplatz, was ihn gerade füllt, welche
Anwendungen ihn anbieten und ob OpsTend sie jeweils nutzt. *(gibt es)* markiert, was heute
funktioniert, *(nicht gebaut)*, was nicht; den Stand führt die
[Roadmap](https://github.com/grethel-labs/opstend/blob/main/ROADMAP.md).

| Steckplatz | Eingebaut (Rückfallebene) | Von OpsTend betrieben | Eigener, externer |
| --- | --- | --- | --- |
| Fernzugriff (VPN) | WireGuard-Hub in den OpsTend-Knoten *(gibt es)* | NetBird *(nicht gebaut)* | eigener WireGuard-Server oder Hosts, die schon über irgendein VPN verbunden sind *(gibt es)* |
| Geheimnisse | verschlüsselter Speicher im Cluster *(gibt es)* | OpenBao *(gibt es)* | eigenes OpenBao oder HashiCorp Vault *(gibt es)* |
| Identität (Nutzer, Gruppen, Anmeldung) | OpsTends eigene Konten *(gibt es)* | FreeIPA als Verzeichnis, authentik als Anmeldedienst *(nicht gebaut)*; ein OpenID-Connect-Anbieter, den du als Anwendung betreibst, wird wie ein externer genutzt *(gibt es)* | beliebiger OpenID-Connect-Anbieter, Gruppen auf Rollen abgebildet *(gibt es)*; ein LDAP-Verzeichnis *(nicht gebaut)* |
| Zertifikate und DNS | Cluster-CA nur für OpsTend *(gibt es)* | FreeIPA *(nicht gebaut)* | vorhandene CA und vorhandenes DNS *(nicht gebaut)*; veröffentlichte Anwendungen bekommen Zertifikate von jeder ACME-Stelle, siehe *Öffentlicher Zugang* |
| Zeit | Zeitdienst jedes Hosts *(gibt es)* | eigener NTP-Dienst *(nicht gebaut)* | vorhandener NTP-Server *(nicht gebaut)* |
| Benachrichtigungen | Web Push an die Browser, die du zulässt *(gibt es)* | ein ntfy-Server aus einem Adapter *(gibt es)* | ntfy, E-Mail (SMTP) oder ein Webhook *(gibt es)* |
| KI-Modell | keines: Zorec arbeitet auch ohne *(gibt es)* | der Modell-Dienst auf eigener Hardware oder das KI-Gateway *(gibt es)* | externe KI-API *(gibt es)* |
| Zugänge für KI | keiner | der Zugangs-Vermittler *(nicht gebaut)* | keiner |
| Backups | jede Nacht auf einen anderen Host der Flotte *(gibt es)* | keiner | eine Kopie außerhalb der Flotte auf S3 oder SFTP *(gibt es)* |
| Schwachstellendaten | OpsTend fragt osv.dev, KEV und EPSS selbst *(gibt es)* | der advisories-Dienst *(gibt es)* | advisories anderswo betrieben oder ein eigener Dienst mit demselben Vertrag *(gibt es)* |
| Gemeinsamer Speicher | keiner | ein Speicher-Pool *(nicht gebaut)* | keiner |
| Öffentlicher Zugang | keiner: nichts ist veröffentlicht *(gibt es)* | Caddy auf einem Eingangsknoten, Zertifikate per ACME, offen oder auf Adressbereiche beschränkt, ohne vorgeschaltete Anmeldung *(gibt es)* | eigener Reverse-Proxy; OpsTend listet die Routen dafür *(gibt es)* |

**Warum die eingebauten Anbieter bleiben.** Jeder Steckplatz behält seinen eingebauten
Anbieter, auch wenn eine Anwendung ihn füllt: OpsTend muss die Flotte verwalten und
reparieren können, während eine Dienst-Anwendung ausgefallen ist, und die
Wiederherstellung eines Dienstes darf nie von diesem Dienst abhängen. Deshalb läuft der
WireGuard-Hub in den OpsTend-Knoten, der verschlüsselte Speicher im Cluster behält
OpsTends eigene Geheimnisse und seinen Zugang zu OpenBao, OpsTends eigene Konten
funktionieren neben jedem Anmeldedienst weiter, und die Cluster-CA gilt nur für OpsTend.

1. **Keine Henne-Ei-Fallen.** Was nötig ist, um einen Dienst wiederherzustellen, liegt nie
   nur in diesem Dienst. Die Zugangsdaten zu OpenBao bleiben im eingebauten Speicher, ein
   lokales Notfall-Konto funktioniert auch ohne Identitätsdienst.
2. **Fällt ein Dienst aus, bleibt die Verwaltung bedienbar.** Sie sagt, was gerade nicht
   geht.
3. **Wechsel sind Aufträge.** Von eingebaut zu betrieben oder extern wird mit Vorschau,
   Prüfung und Weg zurück umgestellt.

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
5. FreeIPA und authentik als von OpsTend betriebene Dienste (nicht gebaut). FreeIPA
   braucht in der Praxis eine eigene VM; dafür muss OpsTend VMs als Laufzeit für Dienste
   beherrschen.

## OpenBao

Gebaut: OpenBao, von OpsTend betrieben, oder ein eigenes OpenBao oder Vault, mit beiden
Wegen zum Entsiegeln und Berechtigungen je Node ([Geheimnisse und OpenBao](geheimnisse.md)).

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
