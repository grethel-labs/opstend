# Anwendungen mit Zorec finden, einrichten und betreiben

**Entwurf für die Roadmap.** Zorec soll aus einem Bedarf, einem Softwarenamen oder einem
Link eine nachvollziehbare Entscheidung und bei Bedarf eine betriebsbereite Anwendung
machen. Im selben Chat kann man später die Anwendung bedienen, Einstellungen ändern
und Zugänge verwalten. Web-App, HTTP-API und MCP verwenden dieselben Aufträge und
Berechtigungen.

## So sieht das für Nutzer aus

| Anfrage an Zorec | Erwartetes Ergebnis |
| --- | --- |
| „Ich brauche etwas für Dokumente. Es soll PDFs durchsuchen, zwei Personen getrennte Zugänge geben und im VPN bleiben.“ | Zorec schlägt passende Software vor, bevorzugt Open Source und zeigt Eignung, Befunde und offene Fragen. Im Probelauf prüft OpsTend die besten Kandidaten mit Beispieldokumenten und getrennten Testkonten. |
| „Installiere das hier.“ Dazu ein Repository, eine Homepage oder ein konkreter Name. | OpsTend ermittelt das offizielle Projekt und die genaue Version. Bei einem mehrdeutigen Namen oder widersprüchlichen Quellen fragt Zorec nach. Bei einem blockierenden Befund erklärt es, warum die Installation scheitert und welche passenden Varianten übrig bleiben. |
| „Lege Lea an und gib ihr Zugriff auf Doku, Tickets und Kalender. Nimm die Gruppe Projekt Nord.“ | Die Vorschau zeigt Identität, Gruppe und die Rolle pro Anwendung. Zorec kann im Rahmen der Berechtigungen eine fehlende Gruppe anlegen und pflegen. Bei einem Teilfehler zeigt OpsTend den tatsächlichen Zugriff pro Anwendung. |
| „Stell die Doku auf Deutsch und gib ihr mehr Speicher. Ich brauche sie unterwegs.“ | Zorec zeigt unterstützte Einstellungen und fragt bei unklarer Reichweite zwischen VPN und öffentlicher Adresse nach. OpsTend erprobt die Änderung, prüft die Ressourcen und richtet den gewählten Zugang ein. |
| „Zieh die öffentliche Freigabe zurück und finde heraus, seit wann die Suche kaputt ist.“ | Zorec zeigt den betroffenen Zugang, die letzte funktionierende Prüfung und relevante Änderungen. OpsTend kann die Freigabe als Auftrag zurückziehen. |

Drei Einstiege reichen. **Finden** vergleicht Kandidaten. **Installieren** beginnt bei
einer konkreten Quelle. **Verwalten** arbeitet mit einer bereits erkannten Anwendung.
Zorec fragt gesammelt nach Angaben, die die Auswahl oder die Folgen wirklich ändern,
etwa Datenstandort, Nutzerzahl, benötigte Anmeldung oder öffentliche Erreichbarkeit.
Die Antwort führt zur Vorschau, zum passenden Formular oder zu einem laufenden Auftrag.
Dort ist erkennbar, welche Angabe von der Person kam, was Zorec vorgeschlagen hat und
welche Entscheidung noch offen ist.

## 1. Software finden und vergleichen

1. **Bedarf erfassen.** Muss-Kriterien und Wünsche festhalten. Dazu gehören Funktion,
   Plattform, Ressourcen, Datenhaltung, Exportmöglichkeiten, Anmeldung, Budget und
   gewünschter Zugang. Vor einer externen Suche leitet OpsTend allgemeine Suchbegriffe
   daraus ab und hält interne Namen, Adressen und Kundendaten zurück.
2. **Quellen zuordnen.** Zuerst den OpsTend-Katalog und freigegebene Adapter prüfen.
   Weitere Kandidaten aus offiziellen Projektseiten, Repositories und Registries
   einsammeln. Homepage, Quellcode, Herausgeber und veröffentlichte Artefakte einander
   zuordnen. Bei unklarer Herkunft oder gleichnamigen Projekten nachfragen.
3. **Open Source zuerst prüfen.** Proprietäre und kommerzielle Optionen erscheinen
   nachrangig, wenn sie einen fehlenden Bedarf erfüllen oder ausdrücklich gewünscht
   sind. Selbst gehostete proprietäre Software und externe Dienste sind eigene
   Bereitstellungsarten. Bei externen Diensten die Datenübermittlung, Freigaben,
   laufenden Kosten und Exportmöglichkeiten sichtbar machen. Unklare Lizenzangaben
   bleiben offen. Käufe, Abos und das Akzeptieren neuer Bedingungen brauchen eine
   eigene Entscheidung.
4. **Vergleichen.** Wenige geeignete Kandidaten nach Muss-Kriterien und Wünschen
   sortieren. Die App zeigt pro Kandidat den wichtigsten Vorteil, den größten
   Nachteil, die Quellen, den Stand der Prüfung und den nächsten Schritt.
   Muss-Kriterien und Richtlinienverstöße wirken vor der Rangfolge. Bei
   Gleichstand oder unvollständiger Evidenz empfiehlt Zorec eine gezielte Prüfung.

| Prüffeld | Was OpsTend belegt |
| --- | --- |
| Funktion und Eignung | Erfüllte Anforderungen, konkrete Einschränkungen, Datenimport und -export, Integrationen und voraussichtlicher Betriebsaufwand. |
| Herkunft und Vertrauenswürdigkeit | Offizielles Repository und Registry, nachvollziehbarer Herausgeber, Release-Historie, Signatur oder Herkunftsnachweis, soweit vorhanden. Foren und Sterne können zur Suche beitragen. Die Zulassung stützt sich auf überprüfbare Quellen. |
| Wartungsstand und Modernität | Unterstützte Versionen, Aktualität der Laufzeitumgebung, Umgang mit Sicherheitsmeldungen, Wartungsrhythmus, dokumentierte Schnittstellen und Release-Prozess. Ein reifes Projekt mit wenigen Releases wird anhand seiner Supportlage beurteilt. |
| Sicherheit | Befunde für die genaue Version bzw. das exakte Artefakt, betroffene Komponenten, Ausnutzbarkeit laut vorliegenden Advisories, notwendige Berechtigungen, Angriffsfläche und Abdeckung der Prüfung. |
| Lizenz und Betrieb | Erkennbare Lizenz für Code und Artefakt, Nutzungs- und Weitergabebedingungen, Kosten, Mindestressourcen, Backup- und Upgrade-Pfad sowie Lock-in-Risiken. |
| Eignung für OpsTend | Freigegebener Adapter, Teststand, unterstützte CPU-Architektur, Einsatz auf geeigneten Hosts, mögliche Isolation, benötigte Systemdienste und bekannte Abweichungen. |

Suchergebnisse liefern zunächst Hinweise. Eine Freigabe für Produktion bezieht sich auf
Adapterversion, Quell-Commit und Artefakt-Digest. Der Bericht hält pro Befund Quelle,
Zeitpunkt, geprüften Gegenstand und gegebenenfalls Fix-Version fest. Er unterscheidet
eine durchgeführte Prüfung ohne Befund von einem fehlgeschlagenen oder unvollständigen
Scan. Sicherheits- und Lizenzregeln verwenden prüfbare Befunde. Wenn sich Artefakt,
Adapter, Befunde oder relevante Richtlinien ändern, bewertet OpsTend die Entscheidung
erneut. Suchergebnisse, Repositories, Dokumentation und Modellausgaben gelten als
unvertrauenswürdige Eingaben. Quellenabrufe nutzen die vorhandenen begrenzten
Abrufpfade für öffentliche Quellen.

**Ablehnung und Alternativen.** Unzulässige Host-Zugriffe, manipulierte Artefakte und
harte Richtlinienverstöße blockieren die Installation. Fehlende Evidenz für eine
Pflichtprüfung hält die Freigabe an. Zorec nennt den konkreten Befund und kann eine
gepatchte Version, einen besser isolierten Betrieb oder ein anderes Projekt vorschlagen.
Eine Richtlinie kann begründete Ausnahmen für ausdrücklich ausnahmefähige Befunde
erlauben. Die Ausnahme gilt für die konkrete Version, hat einen Ablauf und ist im Audit
sichtbar.

## 2. Kompatibilität in einem abgeschotteten Probelauf prüfen

- **Vor dem Start.** Adapter-Schema, Artefaktherkunft, Plattform, Ressourcen,
  benötigte Dienste und Isolation prüfen. Vorhandene freigegebene Adapter haben
  Vorrang. Ein neuer Adapterentwurf läuft durch den bestehenden Builder und braucht
  vor dem Produktiveinsatz die vorgesehene Admin-Freigabe.
- **Testumgebung.** Die App läuft ohne öffentliche Route, Zugriff aufs Hostnetz oder
  produktive Geheimnisse. Abhängigkeiten und Anmeldung lassen sich mit isolierten
  Testinstanzen und synthetischen Konten erproben. Quell-Builds verwenden den
  vorhandenen getrennten Build-Pfad mit genehmigter Egress-Liste.
- **Prüfprofile.** Klein anfangen mit Start, Erreichbarkeit und Stabilität. Danach
  Aufgaben testen, die den Bedarf belegen, etwa ein Dokument importieren und
  wiederfinden, Zugriff erlauben und verweigern, Daten nach Neustart wiedersehen,
  Backup wiederherstellen und von der unterstützten Vorversion aktualisieren.
  Ressourcenbedarf und Architektur erfassen. Mehrteilige Anwendungen gemeinsam
  mit ihrer Datenbank testen.
- **Ergebnis.** „Bestanden“ bezieht sich auf benannte Prüfungen, Zielarchitektur und
  getestete Version. Ungeprüfte Funktionen stehen sichtbar daneben. Testdaten,
  Ausgaben und Zeitlimits bleiben begrenzt. OpsTend räumt Testressourcen auch nach
  Abbruch oder Knotenwechsel auf.

Für häufige Anwendungen können wiederverwendbare Prüfprofile mit dem Adapter wachsen.
Später kann Zorec mehrere Kandidaten mit demselben Prüfprofil vergleichen oder eine
neue Version auf einer abgeschotteten Kopie erproben. Echte Anwendungsdaten setzt ein
Test nur über einen ausdrücklich freigegebenen Kopierpfad ein.

## 3. Einrichten und mit OpsTend verbinden

Die Vorschau nennt Version, Zielhost, Datenhaltung, abhängige Dienste, geplante
Zugänge und den Weg zurück. Der Auftrag setzt die App zunächst privat auf. Er verbindet
anschließend freigegebene Dienste, liest Konfiguration und Zugriff zurück und prüft
Gesundheit, Backup und Erreichbarkeit entsprechend dem gewählten Profil. Erst danach
wird eine gewünschte Veröffentlichung umgesetzt. Schritte mit bereits eingetretenen
Nebenwirkungen werden beim Wiederholen erkannt. Ein abgebrochener Schritt widerruft
neu vergebene Zugänge oder zeigt die noch offene Bereinigung als Befund.

| Anschluss | Vorgesehenes Verhalten |
| --- | --- |
| Identität und Anmeldung | Der Identitätsanbieter erhält bei Bedarf einen eigenen OIDC-Client für die Anwendung. OpsTend hinterlegt Rücksprungadressen, Gruppen-Zuordnungen und Geheimnisreferenzen. Die App weist ab, wer keine passende Rolle hat. Ein Proxy mit vorgeschalteter Anmeldung kann als eigener, später zu prüfender Zugang dienen. Feingranulare Anwendungsrollen brauchen eine unterstützte Schnittstelle der Anwendung. |
| Datenbank, Speicher und Backup | Verwaltete Abhängigkeiten erhalten eigene Zugänge und Volumes. Aufbewahrung, Backup-Ziele und Wiederherstellung werden geprüft. Gemeinsam betriebene Komponenten bleiben beim Wiederherstellen zusammen. |
| Andere Anwendungen und Systemdienste | Deklarierte Abhängigkeiten verbinden, etwa SMTP, KI-Modell oder einen eng begrenzten Anwendungszugang. Wenn sich die Gegenstelle ändert, aktualisiert OpsTend den Anschluss und prüft ihn. Änderungen an gemeinsam genutzten Diensten zeigen die betroffenen Nutzer und Anwendungen in der Vorschau. |
| VPN und privater Zugang | Interne oder VPN-Erreichbarkeit nur für gewünschte Clients und Dienste. Die Vorschau zeigt Route, Ziele und die tatsächlich unterstützte Durchsetzung. Regeln in einem fremden VPN brauchen einen unterstützten Provider oder bleiben als Entscheidung zur manuellen Einrichtung sichtbar. |
| Öffentliche Adresse | Separate ausdrückliche Freigabe für Hostname, Route und Ziel. HTTPS, Zertifikat, externe Erreichbarkeit und je nach Anwendung Anmeldung, Netzbegrenzung und erlaubte Endpunkte prüfen. Admin-, Datenbank- und Wartungsschnittstellen bleiben privat. Eine öffentliche Adresse kann separat zurückgezogen werden. |
| Geheimnisse | Pro App und Anschluss eigene Werte in OpenBao oder dem ausgewählten Provider. Zorec erhält Referenzen und Status. Das geschützte Formular oder der zuständige Dienst verarbeitet die Werte. Rotation, Widerruf und Aufräumen gehören zum Auftrag. |

Der **Identitätsdienst** ist eine Voraussetzung für zentrale Benutzerverwaltung.
OIDC-Anmeldung an OpsTend liefert bereits eine Grundlage. Das automatische Anlegen
von App-Clients, das Prüfen anwendungsspezifischer Rollen und ein verwalteter
Identitätsanbieter sind eigene Ausbauschritte. Der lokale Notfallzugang muss beim
Ausfall des Anbieters weiter funktionieren.

## 4. Laufender Betrieb, Bedienung und Benutzerrechte

- **Betreiben.** Zustand, Backups, Updates und Befunde erklären. Unterstützte Aufträge
  für Start, Stopp, Neustart, Update, Umzug, Reindexierung und Wiederherstellung
  vorbereiten. Eine irreversible Löschung zeigt Datenumfang und Aufbewahrung und
  braucht eine eigene Entscheidung.
- **Konfigurieren.** Erlaubte Einstellungen mit Typ, aktuellem und gewünschtem Wert
  und ihrer Wirkung anzeigen. Bei einem riskanten Umbau eine Kopie proben und bei
  Fehlern auf den letzten geprüften Zustand zurückgehen, soweit die Anwendung das
  zulässt. Erkennen, wenn jemand direkt in der Anwendung oder per Datei geändert
  hat. Zorec zeigt die Abweichung und bietet an, sie zu übernehmen oder zu korrigieren.
- **Bedienen.** Für Fachaufgaben deklarierte Aktionen ergänzen, etwa einen Ordner
  freigeben, ein Projekt anlegen, eine Einladung senden oder einen Import starten.
  Jede Aktion hat Eingabeschema, Zieltyp und Berechtigung. Der Adapter nutzt eine
  überprüfte Schnittstelle und liest das Ergebnis zurück. Bei fehlender Funktion
  führt Zorec zum passenden Formular. Ein Modell darf keine produktive
  Schnittstelle durch frei erzeugte Befehle erweitern.
- **Gruppen und Rollen verwalten.** Eine Person anhand stabiler Identität auflösen.
  Bei einer fehlenden Gruppe Zweck, Mitglieder und gewünschte Rollen zeigen. Die
  Gruppe und ihre Zuordnung zu jeder Anwendung festhalten und Zugriffe bei Eintritt,
  Rollenwechsel und Austritt prüfen. OpsTend pflegt nur ausdrücklich übernommene
  Gruppen und Mitgliedschaften. Funktionskonten, fremde Gruppen, der letzte
  Administrator und Notfallkonten bekommen eigene Schutzregeln. Widerruf prüft
  soweit unterstützt auch bereits aktive Sitzungen.
- **Änderungen an mehreren Anwendungen.** Voraussetzungen und Reihenfolge zeigen.
  Für jede Anwendung Ergebnis und gegebenenfalls den Rückweg festhalten. Fehlt bei
  einem Provider eine sichere Rücknahme, nennt die Vorschau das. Teilfehler zeigen
  konkret, wo ein Zugang noch besteht oder wo ein erneuter Versuch sinnvoll ist.

Darauf können wiederverwendbare Betriebsprofile aufbauen. Ein Profil
„Internes Teamwerkzeug“ kombiniert private Erreichbarkeit, Anmeldung, Standardrollen,
Backup und Benachrichtigung. Ein Onboarding-Profil kann einheitliche Zugänge zu
mehreren Anwendungen anlegen. Ein Migrationsprofil erstellt einen testbaren Export,
richtet die Zielanwendung parallel ein und zeigt vor dem Umschalten, welche Daten und
Rollen übertragen wurden. Später kann Zorec Alternativen vorschlagen, wenn ein Projekt
seinen Support verliert, und eine geprobte Migration vorbereiten.

## 5. Berechtigungen, HTTP-API und MCP

| Modus | Wirkung |
| --- | --- |
| Lesen | Erlaubte Anwendungen, Konfiguration ohne Geheimnisse und den Status lesen. Kandidaten innerhalb der erlaubten Suchquellen vergleichen. |
| Vorschlagen | Vorschau für Installation, Tests und Änderungen erstellen. Eine berechtigte Person entscheidet in der App. |
| Vollautomatisierung | Der Server kann einen Auftrag innerhalb einer ausdrücklichen Berechtigung und Richtlinie freigeben. Standort bzw. Ziel, Aktion, zulässige Reichweite, Ablauf, Budgets, Wartungsfenster und Notschalter gelten auch bei HTTP-API und MCP. |

Der wirksame Zugriff ergibt sich aus der Rolle des Anfragenden, dem Geltungsbereich
des Tokens und der aktuellen Serverrichtlinie. Menschen und Tokens sollen zum Beispiel
„interne, freigegebene Anwendungen in Standort Labor installieren“ oder „Mitglieder
der Gruppe Projekt Nord verwalten“ erhalten können. Eine Berechtigung zum Installieren
erteilt weder Rechte für öffentliche Freigaben noch für die Verwaltung privilegierter
Konten oder fremder Gruppen. Für neue öffentliche Routen, Administrationsrechte,
unwiderrufliche Löschung und die erste Produktionsfreigabe eines neuen Adapters gelten
die jeweils vorgesehenen ausdrücklichen Freigaben. Der Server prüft Berechtigung,
Richtlinie und Vorschaufakten unmittelbar vor der Ausführung erneut. Ein widerrufener
Zugang berechtigt keinen wartenden Auftrag mehr zur automatischen Ausführung.

Chat, API und MCP teilen sich denselben Auftragspfad, nach dem Vorbild der eng begrenzten
[Host-Automatisierung](../mcp.md#manage-hosts). Die geplante Schnittstelle unterstützt
strukturierte Anfragen mit eindeutigen IDs, eine dauerhaft abrufbare Vorschau,
Entscheidungsbedarf, laufenden Status und Ergebnis. Ein Aufruf kann auf eine Rückfrage
antworten und an derselben Stelle fortfahren. Wiederholte Anfragen mit demselben
Schlüssel erzeugen keine zweiten Installationen, Einladungen oder Zugänge. Direkt
beschriebene API-Aktionen bleiben auch ohne Sprachmodell nutzbar. Der Audit-Eintrag
verbindet ursprünglichen Akteur, Berechtigung, Richtlinie und die betroffenen Dienste.

Für die Umsetzung reicht ein gemeinsamer, typisierter Ablauf. Zorec übersetzt den
Wunsch in eine Anfrage. Die Suche liefert belegte Kandidaten und der Auftragsplan
bindet einen gewählten Kandidaten an Version, Adapter und Ziel. Analyseergebnisse
und Auftragsfortschritt bleiben auch nach einem Knotenwechsel abrufbar. Die
Ausführung bleibt beim bestehenden Auftrags- und Richtliniensystem. Ein Adapter
deklariert erlaubte Einstellungen, Fähigkeiten und Abhängigkeiten. Die geprüften
Integrationen führen sie mit den dafür eingerichteten Zugangsdaten aus.

## 6. Umsetzung in Etappen

| Etappe | Lieferumfang | Abnahme auf realen Systemen |
| --- | --- | --- |
| 1. Zorec für vorhandene Anwendungen | Klarer Weg vom Chat zu Katalog, Anwendung und Auftrag. Bestehende Aktionen und Einstellungen verlinken oder vorausfüllen. Strukturierte Rückfragen und aktueller Status. | Name und Repository aus dem Chat öffnen die richtige Vorschau. Eine bestehende mehrteilige Anwendung lässt sich konfigurieren, neu starten und aus einem Backup wiederherstellen. |
| 2. Suche, Vergleich und Ablehnung | Auflösung von Kategorien, Namen und Links. Open-Source-Priorität, Quellen, Lizenzstatus, Sicherheitsbericht und getrennte Zulassungsentscheidung. Vorhandene Scan-Infrastruktur wiederverwenden. | Einen Bedarf mit nachvollziehbarer Rangfolge vergleichen. Eine korrekte Quelle installieren können. Einen mehrdeutigen Namen klären und ein Artefakt mit falscher Herkunft oder unvollständiger Pflichtprüfung abweisen. |
| 3. Kompatibilitätsprüfung und private Installation | Vergleichbare Probeläufe, Adapterauswahl oder Adapterentwurf, Ressourcenprüfung und Zusammensetzen von App, Datenbank und Backup. | Dieselbe versionierte App im Lab testen und privat installieren. Einen Fehlstart rückgängig machen, nach Ausfall sauber fortsetzen und mit derselben Anfrage keine zweite Instanz erzeugen. |
| 4. Identität und Zugang | Einen unterstützten Identitätsanbieter und eine Anwendung mit OIDC und Rollen abdecken. Danach Gruppen, sichere App-Verbindungen, VPN und ausdrücklich freigegebene öffentliche Routen ergänzen. | Anlegen, Rechte für mehrere Apps, Widerruf und Negativtests mit echten Konten durchführen. Den VPN-Zugang vom Client und eine öffentliche Route von außerhalb prüfen. Eine fehlgeschlagene DNS- oder OIDC-Änderung sauber auffangen. |
| 5. Bedienung und Vollautomatisierung | Typisierte Fachaktionen, HTTP-API und MCP, fein begrenzte Berechtigungen und Richtlinienfreigabe, Betriebs- und Migrationsprofile. | Dieselbe Änderung im Chat, über HTTP und über MCP nachvollziehen. Ohne Berechtigung scheitert sie. Mit Vollautomatisierung führt sie der Server innerhalb der Richtlinie aus. Widerruf, Notschalter, abgelaufene Vorschau und Teilfehler prüfen. |

Der erste durchgehende Schnitt kann mit einer mehrteiligen Kataloganwendung auf
Linux mit Podman beginnen.
Daran lassen sich Konfiguration, Backup und private Installation mit überschaubarem
Aufwand verifizieren. Eine zweite, OIDC-fähige Anwendung macht später sichtbar, ob das
Gruppenmodell tatsächlich über mehrere Dienste trägt. Auswahl und Lauffähigkeit wachsen
mit echten Tests auf Lab-VMs. Erkenntnisse aus der Demo dienen als Vorbereitung. Eine
Funktion erhält ihren Status in der Roadmap erst nach dem Live-Nachweis.

## Vorhandene Bausteine

- [Adapter, abgeschottete Tests und Quell-Builds](../adapters.md) für Deployment,
  Einstellungen und unterstützte Wartungsaktionen.
- [Systemdienste und deren Zielarchitektur](../target-architecture.md) für Identität,
  öffentliche Zugänge, VPN und die sichere Vermittlung von Zugangsdaten.
- [Anschlüsse von Anwendungen an bereits vorhandene Dienste](../reference/interfaces.md#services-an-application-uses)
  als Grundlage für deklarierte Abhängigkeiten.
- [Geheimnisse in OpenBao](../secrets.md), [Update-Proben](../app-updates.md) und
  [Host-Automatisierung über Zorec](../mcp.md#manage-hosts) als vorhandene Muster.
- [Roadmap](https://github.com/grethel-labs/opstend/blob/main/ROADMAP.md#zorec-for-application-management) für Abfolge,
  Abhängigkeiten und die geplanten zusätzlichen Sicherheitsprüfungen.
