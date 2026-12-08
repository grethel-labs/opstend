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

| Steckplatz | Eingebaut (Rückfallebene) | Von OpsTend betrieben | Eigener, externer |
| --- | --- | --- | --- |
| Fernzugriff (VPN) | WireGuard-Hub *(gibt es)* | z. B. NetBird | „schon verbunden“ *(gibt es)* |
| Geheimnisse | keiner: nur OpsTends eigene Zugangsdaten, die OpenBao öffnen und wiederherstellen | OpenBao, richtet sich selbst ein *(gibt es)* | vorhandenes OpenBao/Vault *(gibt es)* |
| Identität (Nutzer, Gruppen, OIDC/LDAP) | eigene Konten *(gibt es)* | FreeIPA als Verzeichnis, authentik als Anmeldedienst | beliebiger OIDC- oder LDAP-Anbieter |
| Zertifikate und DNS | Cluster-CA nur für OpsTend *(gibt es)* | FreeIPA | vorhandene CA, vorhandenes DNS |
| Zeit | Zeitdienst des Betriebssystems | eigener NTP-Dienst | vorhandener NTP-Server |
| Öffentlicher Zugang | keiner | Reverse-Proxy mit Anmeldung | vorhandener Proxy |
| KI-Modell | keines: Zorec arbeitet auch ohne *(gibt es)* | Modell-Dienst auf eigener Hardware | externe KI-API *(gibt es)* |

Drei Regeln halten das stabil:

1. **Keine Henne-Ei-Fallen.** Was nötig ist, um einen Dienst wiederherzustellen, liegt nie
   nur in diesem Dienst. OpenBao hält die Geheimnisse von Anwendungen und Diensten;
   OpsTend behält nur seine eigenen Zugangsdaten fest eingebaut - was es braucht, um
   Menschen anzumelden, Hosts zu erreichen und zu ändern, zu benachrichtigen, Sicherungen wiederherzustellen und OpenBao
   zu öffnen oder wiederherzustellen. Ein lokales Notfall-Konto funktioniert auch ohne
   Identitätsdienst.
2. **Fällt ein Dienst aus, bleibt die Verwaltung bedienbar.** Sie sagt, was gerade nicht
   geht.
3. **Wechsel sind Aufträge.** Von eingebaut zu betrieben oder extern wird mit Vorschau,
   Prüfung und Weg zurück umgestellt.

Technisch beschreibt jeder Adapter, was er **anbietet** und was er **braucht**, welche
Dienste der Flotte er **nutzt** (OpsTend gibt ihm deren Adresse und einen eigenen
Schlüssel), und ob er als Container oder VM läuft. Beispiel: Eine Anwendung braucht „Anmeldung per OIDC“; OpsTend
legt beim jeweiligen Anbieter den Client an, trägt ihn ein und räumt ihn beim Entfernen
wieder ab. Gruppen des Identitätsdienstes werden auf Rollen abgebildet, auch auf die von
OpsTend selbst.

Ein Dienst aus einem eigenen Repository bringt dafür ein Adapter-Manifest und wenige
einheitliche Schritte mit (prüfen, planen, anwenden, Gesundheit, sichern,
wiederherstellen, aktualisieren, entfernen). Sie werden zu gewöhnlichen Aufträgen.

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

## Systemdienste in OpsTends eigenen Containern

Entschieden am 6. Dezember 2026: Systemdienste laufen als OpsTends eigene Container, wo
immer das möglich und sinnvoll ist, und OpsTend nutzt sie selbst. Keine doppelte Pflege:
Ein Steckplatz, den ein von OpsTend betriebener Container füllt, bekommt keinen
eingebauten Zwilling. Anbieter anderswo bleiben wählbar.

- **Schwachstellendaten** sind der erste Steckplatz, der so gebaut ist: der Dienst
  advisories, den eine neue Installation selbst einrichtet, oder ein eigener anderswo.
  OpsTends direkte Abfrage (osv.dev, KEV und EPSS, vom Leader gefragt) ist entfernt,
  samt ihrer Rückfallebene. Ohne den Dienst gibt es keine Daten, und OpsTend sagt, seit
  wann und warum; bekannte Befunde und die schützenden Schritte, die darauf beruhen,
  bleiben. Den Dienst zu reparieren oder umzuziehen braucht keine Schwachstellendaten,
  Regel 1 oben gilt also. Siehe [Schwachstellendaten](schwachstellendaten.md); der Stand
  steht in der Roadmap.
- Die Selbstverwaltung richtet solche Dienste im Bereich **Systemdienste einrichten und
  reparieren** ein und repariert sie; mit *Vorsichtig* wartet sie auf eine Freigabe, und
  die Einstellungen der Automatisierung bieten sie gleich dort an. Ein Wechsel, der
  ändert, wie eine bestehende Installation arbeitet (von der entfernten Abfrage zum
  Dienst), wartet immer auf eine.
- Die anderen Steckplätze folgen einer nach dem anderen; bis ein Steckplatz umgestellt
  ist, bleibt seine Zeile in der Tabelle oben, wie sie ist.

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
den Controller über das VPN (später auch über den öffentlichen Zugang mit Anmeldung).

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
4. Steckplätze im Adapter-Format; als Erstes Identität (OpsTend-Anmeldung per OIDC mit
   Gruppen, Notfall-Konto bleibt), dann OpenBao, Zugangs-Vermittler, Modell-Dienst.
5. FreeIPA und authentik als von OpsTend betriebene Dienste.

## OpenBao

Gebaut; siehe [Geheimnisse und OpenBao](geheimnisse.md). Ein neues OpsTend richtet es
selbst als Systemdienst ein; einer aktualisierten Flotte wird der Umzug ihrer Geheimnisse
als Auftrag angeboten.

**Entsiegeln.** OpenBao startet nach jedem Neustart versiegelt. Es gibt beide Wege:

- **Automatisch** (Voreinstellung): OpsTend entsiegelt selbst. Bequem, aber wer einen
  Controller übernimmt, kann dann auch OpenBao öffnen.
- **Manuell:** Eine Person entsiegelt. Sicherer, und trotzdem leicht zu bedienen:
  Nachricht aufs Handy, eine Seite „Entsiegeln“ zum Einfügen oder Scannen des Schlüssels
  (OpsTend reicht ihn nur weiter und speichert ihn nicht), wahlweise ein Schlüssel oder
  zum Beispiel 2 von 3 Teilen mit sichtbarem Zwischenstand, dazu die Anwendungen, die
  warten.

**Berechtigungen je Node, in der Weboberfläche.** Von selbst bekommt ein Node nur, was
die Anwendungen darauf brauchen; das zieht beim Verschieben mit. Alles Weitere gibt eine
Person frei, je Node und Bereich zum Lesen oder zum Lesen und Ändern, bei externen Nodes
mit Warnung. Je Node ist zu sehen, was er darf und warum; Freigaben und Zugriffe werden
protokolliert. Entziehen sperrt künftige Zugriffe. Was schon gelesen wurde, kann der
Node behalten, deshalb fordert OpsTend dann dazu auf, das Geheimnis zu ändern.

## Noch zu entscheiden

- **FreeIPA** braucht in der Praxis eine eigene VM. Dafür muss OpsTend VMs als
  Laufzeit für Dienste beherrschen; das gehört zu Schritt 5.
