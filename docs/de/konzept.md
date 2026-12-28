# Was OpsTend ist

[English](../concept.md) · **Deutsch** · [Français](../fr/concept.md) · [Italiano](../it/concept.md) · [Español](../es/concept.md)

**OpsTend ist ein sich selbst verwaltendes System für eine Rechnerflotte.** Server,
Mini-PCs, virtuelle Maschinen und Container – zu Hause, im Büro, auf einem Mietserver –
laufen als ein System. Es beobachtet sich selbst, repariert, aktualisiert und schützt,
was darauf läuft, und fragt dich nur, wenn ein Mensch entscheiden sollte.

Das Ziel: Viele Rechner an mehreren Standorten zu betreiben soll nicht mehr Mühe machen
als einen einzigen:

1. **Du fügst einen Rechner hinzu.** Er tritt der Flotte bei und übernimmt seinen Teil der Arbeit.
2. **Du fügst Software hinzu.** Ein Adapter – mit KI gebaut – verbindet sie mit OpsTend:
   Installation, Einstellungen, Überwachung, Updates, Backups, Steuerung und Anpassung an
   deine Umgebung.
3. **Die Flotte kümmert sich darum.** Probleme werden bemerkt und behoben, innerhalb deiner Regeln.
4. **Ein Einbruch bleibt drinnen.** Software läuft abgekapselt und erreicht das System um
   sie herum nicht.

![Die Idee: eine App, ein Cluster, der beobachtet, entscheidet und handelt, Standorte mit abgekapselten Anwendungen und ihren Adaptern](../diagrams/concept-de-light.svg)

Das Bild zeigt die Idee. Wie weit jeder Teil heute ist, steht darunter – diese Liste ist
die einzige verbindliche Quelle, und sie zählt nur, was auf echten Systemen läuft.

<!-- generated:pillars (scripts/docs_reference.py) -->

<a id="fleet"></a>

## Eine Flotte über alle Standorte

*✅ funktioniert* · Server, Mini-PCs, VMs und Container zu Hause, im Büro und auf einem VPS laufen als ein System, bedient in einer einfachen App.

**Das geht heute**

- Linux-Rechner (jede Distribution und Architektur) und Proxmox VE kommen per Netzsuche, mit einer Anmeldung, aus einer Datei (`opstend apply`) oder über die API dazu.
- Eine Maschine an einem anderen Standort führt nur aus - sie bekommt dieselben Updates, Backups und Anwendungen, kann über die anderen nichts entscheiden und hat weder die Daten des Clusters noch den Schlüssel zu seinen Geheimnissen.
- Rechner an anderen Orten verbinden sich über OpsTends eigenes WireGuard (umziehbar, mit selbstständiger Ausfallübernahme), deinen eigenen VPN-Server oder ein VPN, in dem sie schon sind.
- Mehrere Knoten teilen sich die Arbeit; der Cluster übersteht den Ausfall seines Leaders. Proxmox-Knoten lassen sich zu einem HA-Cluster verbinden.
- Rechner lassen sich entfernen; ihr Zertifikat wird danach abgewiesen. Zertifikate erneuern sich selbst.
- Eine Web-App für Handy und Desktop, auf Englisch, Deutsch, Französisch, Italienisch und Spanisch. Ihre Browser-Tests laufen in Chromium, Firefox und Safaris Browser-Engine (unter Linux, nicht auf echten Macs, iPhones oder Windows-PCs).
- Netzwerkquellen haben eine gemeinsame Schnittstelle, und mehrere zugleich werden über MAC-Adresse, LLDP und Adresse zusammengeführt. Ein Linux-Rechner, der zwischen Netzen routet, zeigt seine Netze, VLANs und DHCP-Clients, und Verkehr zwischen ihnen wird als Auftrag gesperrt oder wieder erlaubt.

**Noch nicht**

- OPNsense, OpenWrt, MikroTik und SNMP sind auf virtuellen Maschinen getestet, nicht an Hardware-Switches, -Firewalls oder Access Points; UniFi-Inventar über beide APIs lief auf einer echten Konsole; UniFi-Schreibaktionen wurden noch nicht auf Hardware verifiziert.
- Vorerst verwaltet OpsTend nur Linux. Windows- und macOS-Rechner werden nicht verwaltet; von ihnen aus bedienst du OpsTend im Browser.
- Rechte je Standort (wer welchen Standort bedienen darf).
- SNMP, OPNsense, OpenWrt und MikroTik lesen nur; Änderungen gehen über UniFi und Linux-Router.

<a id="self-maintenance"></a>

## Server und Anwendungen warten sich selbst

*🟡 teilweise* · OpsTend bemerkt Probleme und behebt sie selbst, innerhalb von Regeln, Budgets und einem Notaus, die du festlegst.

**Das geht heute**

- Jeder Knoten prüft seine Anwendungen alle 30 Sekunden; nach drei Fehlschlägen startet OpsTend sie neu oder rollt sie neu aus, wenn Teile fehlen. Neustarts, die nicht helfen, werden seltener – nach dreien wartet der nächste 1, 3, 6, dann immer 12 Stunden – und du erfährst, warum.
- Ein Knoten, der 90 Sekunden lang keinen Controller hört, kümmert sich nur noch um seine eigene Maschine, im Rahmen der Automatik-Regeln, führt ein Journal über das, was er tut, und übergibt es dem Protokoll des Clusters, sobald er zurück ist. Mit drei OpsTend-Prozessen und auf Lab-Maschinen erprobt, auch wenn ein Knoten neu startet, während er abgeschnitten ist.
- Ausgefallene Knoten geben ihre Rollen an gesunde ab; der VPN-Dienst zieht selbst um.
- Sicherheitsscans der Linux-Hosts, sortiert danach, was gerade ausgenutzt wird; Sicherheitsupdates laufen als Aufträge im Wartungsfenster. Updates werden unter Debian, Ubuntu, AlmaLinux, Fedora, openSUSE, Alpine und Arch gefunden und installiert, mit echten Updates auf Lab-Maschinen erprobt.
- OpsTend aktualisiert sich selbst aus der App, einen Controller nach dem anderen und den führenden zuletzt, mit Signaturprüfung und Zurückgehen, wenn die neue Version nicht antwortet. Auf Lab-Maschinen mit zwei veröffentlichten Releases erprobt.
- Das neueste Backup jeder Anwendung wird verschlüsselt in einen Speicher außer Haus kopiert (S3 oder SFTP), übertragen wird nur Geändertes, und es lässt sich zurückholen. Mit S3 und SFTP auf Lab-Maschinen erprobt.
- Kopien außerhalb der Flotte werden zurückgelesen und mit dem verglichen, was beim Senden festgehalten wurde (nach jeder Kopie, jede Woche oder auf Wunsch); die neueste geprüfte Kopie jeder Anwendung und von OpsTends eigenem Stand bleibt beim Ausdünnen alter Kopien erhalten, und eine Kopie, die die Prüfung nicht besteht, wird gemeldet. Wiederherstellungen nennen ihre Kopie mit dem vollen Namen des Snapshots. Wiederherstellungsübungen werden mit erreichtem Wiederherstellungspunkt und -zeit festgehalten. Live getestet mit S3 (Garage) auf einer Labormaschine, auch mit einem beschädigten Objekt.
- OpsTend sichert seinen eigenen Stand auf jeden Knoten und, wenn ein Speicher außerhalb der Flotte eingerichtet ist, außerhalb der Flotte, verschlüsselt für einen Wiederherstellungscode, den nur du hast. Mit einem verbliebenen Controller arbeitet es weiter; ohne einen wird es auf einer neuen Maschine wiederhergestellt. Anwendungen, deren Daten weg sind, startet es nie leer. Beide Wege auf Lab-Maschinen erprobt, auch nach dem Verlust eines ganzen Standorts.
- Anwendungen werden jede Nacht auf einen anderen Host gesichert, bei kleinen Datenmengen mit höchstens wenigen Sekunden Unterbrechung. Das neueste Backup stellt OpsTend zum Beweis in einer abgeschotteten Sandbox wieder her; jede Anwendung lässt sich auf jedes Backup zurücksetzen.
- Auch auf deinen eigenen Rechnern speichert jedes Backup nur, was sich geändert hat, verschlüsselt mit restic auf dem Host, der es aufbewahrt, und nur Geändertes geht über das Netz.
- Anwendungen aktualisieren sich selbst - neu gebaute Images und Fehlerkorrekturen im Wartungsfenster, neuere Versionen nach Rückfrage. Jede Version muss zuerst an einer Datenkopie laufen; scheitert sie im Betrieb, kommen Daten und exakt die alte Version zurück. Auf echten Systemen erprobt, einschließlich einer Datenbankmigration.
- Jede angebotene Version einer Anwendung zeigt ihre Versionshinweise seit der laufenden Version, aus dem öffentlichen Repository bei GitHub, GitLab.com oder Codeberg, das ihr Image oder ihr Adapter nennt, ersatzweise aus einer Markdown-Changelog-Datei; Zeilen zu inkompatiblen Änderungen, Migrationen und Sicherheit sind markiert. Sicherheitsmeldungen der Anwendung selbst (GitHub und OSV), von denen die laufende Version betroffen ist, werden Befunde, sortiert wie die des Scans, und machen ein Update dringender, das sie behebt - eine neuere Version wartet trotzdem auf dich.
- Ist ein Host 10 Minuten weg, starten seine Anwendungen aus ihren Backups auf einem anderen Host, nach Rückfrage oder von selbst. Kommt der Host zurück, stoppt er seine alte Kopie und behält ihre Daten. Durch Ausschalten eines Rechners erprobt.
- Eignet sich kein anderer Host, nennt die Störung die verfügbaren Hosts und erklärt, was jedem fehlt. Ein Netzausfall zwischen zwei Linux-Knoten im Labor hat bestätigt, dass die Störung erscheint und bei Rückkehr des Hosts endet.
- Sicherheitsupdates werden auf jeder unterstützten Distribution unterschieden - apt und dnf kennzeichnen sie, openSUSE Leap über seine Sicherheitspatches; unter Alpine, openSUSE Tumbleweed und Arch vergleicht OpsTend jedes Update mit seinen Schwachstellendaten. Sind diese Daten nicht erreichbar, sagt der Host das, und nichts wird als Sicherheitsupdate installiert. Arch, das nur vollständige Upgrades unterstützt, aktualisiert vollständig, wenn ein Sicherheitsupdate wartet.
- Vor einem Host-Update nimmt OpsTend einen Weg zurück - einen Proxmox-Snapshot, wenn der Host eine VM oder ein Container eines verwalteten Proxmox VE ist, einen snapper-Snapshot unter openSUSE - und kehrt dorthin zurück, wenn der Paketmanager scheitert, der Host nach dem Update nicht antwortet oder ein Dienst ausfällt, der vorher lief. Auf einem Proxmox-Gast mit einem OpsTend-Knoten verleiht der Knoten zuerst seine Stimme und die Anwendungen halten an, damit das Zurückgehen keine Entscheidung des Clusters und keine Anwendungsdaten verliert; das ist mit echten Cluster-Prozessen und auf Lab-Rechnern getestet, auch wenn das Update fehlschlägt und wenn der Knoten den Cluster führt.
- Ubuntu 24.04 mit einem freigegebenen ZFSBootMenu-Setup kann eine Kopie des Systemstands vor dem Update starten. OpsTend- und Anwendungsdaten bleiben auf separaten Datensätzen. Nach einem fehlgeschlagenen Paketupdate in einer Lab-VM getestet.
- Wenn die Automatik-Regeln es erlauben, kann eine als ausgenutzt bekannte Schwachstelle den öffentlichen Zugang einer Anwendung zurücknehmen. Mit einem Testbefund und echtem Caddy auf einer Lab-Maschine geprüft.
- Bei einem per Digest fixierten Image mit beweglichem Tag kann OpsTend Sicherheitsmeldungen zuordnen, wenn die verifizierte OCI-Revision eine eindeutige Release-Version auf GitHub ergibt.

**Noch nicht**

- Hosts ohne verwaltetes Proxmox, Snapper oder das unterstützte ZFSBootMenu-Layout haben keinen Weg zurück. Bleibt der Agent auf einem ZFSBootMenu-Host unerreichbar, ist die Konsole nötig. Der Test auf physischer Hardware steht aus.
- Speicherorte (mehrere Backup-Ziele der Arten S3, SFTP, WebDAV, rclone, Internxt und restic-REST-Server, jedes mit Weg zur Wiederherstellung) liefen am 13. Dezember 2026 auf Lab-Maschinen mit SFTP, WebDAV, einem rclone-Remote und einem restic-REST-Server, samt Wiederherstellung auf einer neuen Maschine. Internxt ist noch nicht mit einem echten Konto ausprobiert und braucht einen Internxt-Tarif, der rclone erlaubt.
- Für Arch Linux ARM gibt es zu Paketen, die nur dort gebaut werden (Kernel, Board- und eigene Repository-Pakete), keine Schwachstellendaten: Sie werden als nicht abgedeckt aufgeführt, ihre Sicherheitsupdates werden nicht unterschieden.
- Sicherheitsmeldungen brauchen eine genaue Version aus dem Image oder seiner verifizierten GitHub-Revision.
- Eine Anwendung über einen Eingangsknoten veröffentlichen läuft auf einer echten Flotte mit Zertifikaten von Let's Encrypt und öffentlichem DNS; ein Router, der die Ports 80 und 443 an einen Eingang zu Hause weiterleitet, ist nicht erprobt.
- Eine virtuelle Maschine, einen Host oder eine private Adresse veröffentlichen und TCP- und UDP-Ports vom Eingang weiterleiten ist nur mit Stellvertretern erprobt, noch nicht auf echten Hosts.
- Die Prüfungen von Proxmox VE selbst (Firewall, zweite Faktoren, API-Token, Sicherungen und die Rolle von OpsTend) und seine Firewall als nur lesende Netzquelle liefen auf einem Labor-Proxmox VE 9.2.2 (14. Dezember 2026) und sind gegen dort aufgezeichnete Antworten getestet. Die Firewall im Labor hatte noch keine Regeln, und die Aktualisierung der Rolle von OpsTend ist noch nicht freigegeben gelaufen.

<a id="adapters"></a>

## Jede Software über Adapter, mit KI gebaut

*🟡 teilweise* · Ein Adapter verbindet eine Software mit OpsTend, sodass sie sich wie alles andere installieren, überwachen, aktualisieren, sichern, steuern und anpassen lässt. Die KI schreibt ihn.

**Das geht heute**

- Ein Modell schreibt den Adapter aus einem GitHub-Repository oder eingefügten Anleitungen, startet ihn in einer abgeschotteten Sandbox und verbessert ihn anhand der Ergebnisse, bis seine Prüfungen bestehen. Vor dem Betrieb gibt ein Mensch ihn frei. Mit einem lokalen Qwen-Modell auf echten Hosts getestet, zum Beispiel Miniflux mit seiner Datenbank.
- Ein gepflegter Katalog; jeder Adapter beschreibt Einstellungen, Ressourcen, Geräte, Netzzugriff und Prüfungen. Die Prüfungen steuern Überwachung und Reparatur.
- Ein Adapter kann Anforderungen an den Host für die ganze Anwendung und für einzelne Dienste festlegen. OpsTend erklärt, warum sich ein Host nicht eignet. Platzierung und Installation wurden auf zwei Linux-Knoten getestet.
- Ohne KI ein erster Entwurf aus den Container-Dateien eines Repositorys, nach festen Regeln erstellt.
- Eine Kataloganwendung lässt sich ohne produktive Daten, Zugangsdaten oder Netzzugriff proben. Der Auftrag zeigt die Image-Digests, Zielarchitektur und Adapterprüfungen. Mit Whoami und Paperless-ngx mit Redis auf einem Debian-Laborhost geprüft.
- Adapter bringen mit, was die Software später braucht - welche Daten gesichert werden, wie weit Updates gehen dürfen und welche Wartungsbefehle sie anbietet. Einstellungen lassen sich nachträglich ändern und werden vorher an einer Datenkopie erprobt.
- Der Bau liest Dokumentationsseiten auf anderen Webseiten, die der Mensch nennt oder auf die das README verweist - nur öffentliche Adressen, als Text, für das Modell als Information, nie als Anweisung.
- Veröffentlicht ein Projekt kein Image, baut OpsTend es aus dem Containerfile des Repositorys bei einem genauen Commit, abgeschottet und nur mit Zugang zu Hosts, die ein Mensch über einen Ausgangs-Proxy erlaubt hat. Das Image wird geprüft, läuft über seine ID und reist über OpsTends eigene Verbindung zwischen Hosts; neuere Release-Tags werden als Updates angeboten, gebaut und vorher an einer Kopie erprobt. Build, Sandbox-Start und Image-Übertragung wurden auf zwei Linux-Knoten im Labor getestet.
- Wenn kein nativer Build-Host genug Platz hat, kann ein Host mit QEMU für Linux auf amd64 oder arm64 bauen. Ein Build von amd64 für arm64 wurde per Image-ID importiert und in einer abgeschotteten ARM64-Lab-VM ausgeführt.

**Noch nicht**

- Aus Quellcode gebaute Images kommen von GitHub, GitLab.com, Codeberg und von Forges, die du einträgst (Forgejo, Gitea, GitLab), auch aus privaten Repositorys mit einem schreibgeschützten Token, das nur der bauende Host liest. Updates einer solchen Quelle werden noch nicht gesucht.

<a id="isolation"></a>

## Abgekapselte Umgebungen – ein Einbruch bleibt drinnen

*✅ funktioniert* · Software läuft gekapselt, sodass eine gekaperte Anwendung das System um sie herum nicht erreicht.

**Das geht heute**

- Jede Anwendung läuft in Containern mit eigenem Benutzer-Namensraum, ohne Privilegien, mit Ressourcengrenzen und eigenem Netz.
- Eine Firewall auf dem Host schließt dieses Netz - zum eigenen Host nur DNS; ohne deine Erlaubnis kein Zugriff auf dein lokales Netz, VPNs oder andere Anwendungen, und nie auf den eigenen Host.
- Ausgehender Zugriff lässt sich auf benannte Ziele beschränken; Geräte wie GPU oder USB brauchen deine Freigabe.
- Rechner an anderen Standorten erreichen über OpsTends VPN nur OpsTend, solange du nicht mehr erlaubst. Geheimnisse sind verschlüsselt, und ihr Schlüssel lässt sich ersetzen; die Web-App läuft ohne root.

**Noch nicht**

- VMs und Container, die du selbst in Proxmox oder libvirt anlegst, nutzen deine Netze so, wie du sie eingerichtet hast.
- Eine Kernel-Lücke, die aus einem Container ausbricht, überwindet auch diese Grenze; Software, der du gar nicht traust, gehört in eine VM.

<a id="control"></a>

## Du behältst die Kontrolle, mit oder ohne KI

*✅ funktioniert* · Jede Änderung ist ein Auftrag, den du vorher lesen kannst. Der Assistent Zorec hilft, aber nichts hängt an einem Sprachmodell.

**Das geht heute**

- Vorschau, Freigabe (durch dich oder deine Richtlinie), Ausführung, Nachprüfung und Zurückrollen für jede Änderung, mit fälschungssicherem Protokoll.
- Automatisierungsregeln mit Budgets, Pausen, Wartungsfenstern und Notaus.
- Zorec erklärt, zeigt, füllt aus und bereitet Aufträge vor, mit lokalen Modellen oder Cloud-Anbietern und mit Rechten, die du wählst. Modelle mit Toolcalling schlagen Fakten selbst nach, mit denselben Werkzeugen wie andere KI-Programme. Zorec führt Administratoren durch das Hinzufügen, Bearbeiten und Entfernen von Hosts.
- Die Anmeldung kann einen zweiten Faktor aus einer Authenticator-App verlangen, mit Wiederherstellungscodes.
- Dein Handy erfährt von Störungen und offenen Entscheidungen - im Browser (Web Push), über ntfy, per E-Mail oder Webhook; eine wartende Änderung lässt sich direkt aus der Nachricht freigeben, einmal, über einen signierten Link.
- Jede Person hat ein eigenes Konto (Betrachter, Bediener oder Administrator); Änderungen an einem Konto gelten sofort auf jedem Knoten.
- Andere KI-Programme verbinden sich über das Model Context Protocol, in der aktuellen und den früheren Versionen. Sie können lesen, Zorec fragen und Aufträge vorbereiten; freigeben oder Geheimnisse sehen können sie nicht. Bei Vollautomatisierung kann die Serverrichtlinie Host-Änderungen über HTTP oder MCP ausführen lassen, wenn der Zugang für genau diese Aktion und diesen Host berechtigt ist.
- Paperclip-Firmen können Zorec Aufgaben über einen Connector am Process-Adapter von Paperclip zuweisen (getestet mit Paperclip 2026.1207.0). Zorecs Antworten, die vorbereiteten Aufträge und ihr Ergebnis kommen ins Ticket zurück; freigegeben wird weiterhin in OpsTend.
- Ein Administrator legt je Anwendung und Modell fest, ob ein Gateway beim Ausfall des lokalen Modells einen Ersatzanbieter nutzen darf. Der flottenweite Schalter wurde an einem laufenden Gateway getestet.
- Ein Gateway kann eine KI-Engine auf einem anderen Host über TLS mit eigenem Schlüssel und eingeschränkten Engine-Ports nutzen. Ein lokales Modell antwortete mit diesem Aufbau auf zwei Linux-Knoten.
- Neue Flotten wählen bei der Einrichtung Grethel Labs Directory für private Linux-Identitäten, DNS und Zertifikate. Eine vorbereitete Installation lässt sich als OpsTend-Systemdienst aktivieren. Du kannst einen eigenen FreeIPA-Server wählen oder ohne FreeIPA fortfahren.

**Noch nicht**

- Rechte je Standort - eine Rolle gilt für die ganze Flotte. Passkeys.

<!-- /generated:pillars -->

## Was OpsTend nicht ist

- Keine Anzeigetafel, die nur Diagramme zeigt: Es handelt, und jede Aktion wird nachgeprüft.
- Keine allgemeine Cloud- oder Kubernetes-Plattform: gemacht für Homelabs, kleine Büros und
  kleine Flotten, auf gewöhnlichen Linux-Rechnern und Proxmox.
- Nicht abhängig von einem Hersteller oder KI-Dienst: Die Flotte läuft auch ohne
  Sprachmodell; KI macht es leichter.
