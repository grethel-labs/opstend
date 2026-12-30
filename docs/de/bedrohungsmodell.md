# Bedrohungsmodell

[English](../threat-model.md) · **Deutsch** · [Français](../fr/modele-de-menace.md) · [Italiano](../it/modello-delle-minacce.md) · [Español](../es/modelo-de-amenazas.md)

Was OpsTend schützt, gegen wen, wo die Grenzen liegen und was übrig bleibt. Es gehört zu
[Sicherheit](sicherheit.md), wo jeder Schutz im Einzelnen beschrieben ist. Für 1.0 am
1. Dezember 2026 durchgesehen; jede Aussage unten ist durch einen Test abgedeckt, der im
letzten Abschnitt genannt ist.

## Was zu schützen ist

| Gut | Wo es liegt |
| --- | --- |
| Root auf jedem Rechner | Der Agent auf jedem Rechner (`opstend-agent`, root, Unix-Socket) |
| Daten der Anwendungen | Volumes auf den Rechnern, Backups (lokal und außerhalb der Flotte) |
| Geheimnisse von Anwendungen und Diensten (Passwörter, Schlüssel von KI-Anbietern) | In OpenBao: sein Volume und seine Backups |
| OpsTends eigene Zugangsdaten: Proxmox-Konten und Netzwerkquellen (UniFi, SNMP, OPNsense, OpenWrt, MikroTik), Tokens, der Weg zu OpenBao; der Datenschlüssel | Verschlüsselt im replizierten Speicher; der Datenschlüssel in `/etc/opstend/secrets` |
| Kontrolle über die Flotte | Konten und Sitzungen, API-Tokens, KI-Zugänge, die Zertifikate des Clusters |
| Unversehrtheit von OpsTend selbst | Signierte Versionen, die Installation unter `/opt/opstend` (root) |

## Wer angreifen könnte

1. **Jemand im Netz**, der den Web-Port oder den Cluster-Port erreicht.
2. **Eine Anwendung**, die übernommen wurde (eine bekannte Schwachstelle in ihrem Image).
3. **Eine Person mit Konto**, die mehr will, als ihre Rolle erlaubt.
4. **Ein KI-Programm** mit einem KI-Zugang, oder Zorec, von dem getäuscht, was er liest.
5. **Ein Rechner an einem anderen Standort** (ein gemieteter Server), der übernommen
   wurde.
6. **Der Dienst von OpsTend selbst**, übernommen über eine Schwachstelle in OpsTend oder
   einer seiner Bibliotheken: Er läuft als der Benutzer `opstend` ohne Vorrechte.
7. **Eine gefälschte Version** oder ein veränderter Download.

## Grenzen, und was jeden Angreifer aufhält

| Angreifer | Aufgehalten durch | Getestet von |
| --- | --- | --- |
| 1 Netz | HTTPS, CSRF-Header, Ratenbegrenzung, jede API-Route verlangt eine Rolle (außer Anmelden, dem Einrichtungscode und dem Beitrittsnachweis des Clusters); Cluster-Port nur mit einem Zertifikat der Cluster-CA | `test_access_matrix.py`, `test_restricted_nodes.py`, `test_cluster.py`, `test_join_answer.py`, `test_join_tls.py` |
| 2 Anwendung | Eigener User-Namespace, keine Capabilities außer einigen harmlosen, `no-new-privileges`, Firewall zu Host und LAN (`opstend isolate`); Image-Scans; eine Anwendung mit ausgenutzter Schwachstelle, die das Internet erreicht, wird zum Abschotten angeboten. Eine in einer Sandbox erprobte Kopie (Update, Einstellungen, Wiederherstellungstest) erreicht höchstens, was die Anwendung erreichen darf, nie das LAN | `test_isolation.py`, `test_image_scans.py`, `test_rehearsal.py`, CI-Job *Public entry and sandboxes* |
| 2 Anwendung, veröffentlicht | Dasselbe, und: Nur der öffentliche Eingang ist zum Internet offen; er erreicht eine Adresse und einen Port je Veröffentlichung; ein Port für die Öffentlichkeit nimmt nur den Eingang an, solange veröffentlicht ist; eine abgelehnte Konfiguration wird nie geladen; ein Eingang, hinter dem eine ausgenutzte Schwachstelle liegt, wird zum Zurückziehen angeboten | `test_entry_config.py`, `test_entry_service.py`, `test_entry_api.py`, CI-Job *Public entry and sandboxes* |
| 3 Person | Rolle bei jeder Route gegen das Konto geprüft, wie es *jetzt* ist; Änderungen von Rolle oder Passwort beenden ältere Sitzungen auf jedem Knoten; heikle Änderungen brauchen erneut das Passwort (oder eine frische Anmeldung beim Identitätsanbieter) | `test_access_matrix.py`, `test_users.py`, `test_oidc.py` |
| 4 KI | Ein KI-Zugang wirkt nur auf `/mcp` und `/a2a`; höchstens die Rolle Bediener, was er auch behauptet (einzige Ausnahme: Zorec für eine Administratorperson, die in der Web-App fragt, `test_zorec_admin_rights.py`); die Routen zum Freigeben weisen die Sitzung eines Modells ab; Zorec bietet Änderungen als Schaltflächen an, die eine Person drückt, und bereitet für einen anderen Agenten Aufträge vor, die auf eine Person warten, mit den Rechten dieses Zugangs, je Zugang begrenzt | `test_access_matrix.py::test_a_model_never_acts_as_an_administrator_and_never_decides`, `test_ai_tools.py`, `test_zorec_agents.py` |
| 5 Entfernter Rechner | Hält nur eine Sicht; führt aus, befiehlt nie; auf allen Cluster-Routen abgewiesen, die etwas ändern; eine Kopie eines Volumes verlässt einen Rechner nur mit einem einmaligen Ticket | `test_restricted_nodes.py` |
| 6 Dienstbenutzer | Root nur über den Agenten, dessen Regeln jedes Programm nur in den Formen erlauben, die OpsTend nutzt (unten) | `test_agent_rules.py` (bekannte Ausbrüche, OpsTends eigene Befehle, 20 000 zufällige Abwandlungen) |
| 7 Version | Sigstore-Signatur von `SHA256SUMS`, an den Release-Workflow gebunden; Prüfsumme des Wheels; jede Abhängigkeit in der Version installiert, mit der die Version getestet wurde; Abhängigkeiten in jedem Pull Request auf bekannte Schwachstellen geprüft; eine CycloneDX-SBOM mit jeder Version | `test_selfupdate.py`, CI-Job *Known vulnerabilities in dependencies* |

### Die Regeln des Agenten

Wird der Dienstbenutzer übernommen, darf er über den Agenten nicht root werden. Jedes
Programm auf der Liste des Agenten hat eine Regel in `src/opstend/agent_rules.py`; ein
Programm ohne Regel wird abgewiesen. Die Regeln sind Erlaubnislisten, keine Sperrlisten:

- Programme werden mit Namen genannt, nie über einen Pfad angegeben (nur OpsTends eigener
  Befehl, der root gehört);
- jede Option muss für das Programm aufgeführt sein; Werte von Optionen sind nie Pfade
  oder Adressen, außer die Option ist dafür da (ein restic-Repository);
- Paketmanager installieren Pakete **mit Namen aus ihren eingerichteten Quellen** – keine
  Dateien, URLs, zusätzlichen Repositorys, Hooks oder Einstellungen, die Befehle
  ausführen;
- `podman run` und `create` nehmen nur benannte Volumes an, keine Namespaces des Hosts,
  kein `--privileged`, Capabilities nur aus einer kurzen Liste, keine Geräte, die Platten
  oder Speicher sind, keine Dateien, die auf dem Host geschrieben oder gelesen werden;
  Podmans eigene Optionen, die andere Programme oder Verzeichnisse nennen, werden überall
  abgewiesen; Geheimnisse kommen über die Standardeingabe;
- `podman build` baut nur den Ordner, den root für diesen Build geholt hat, im Netz
  seiner Sandbox, in einem eigenen User-Namespace, mit festen Grenzen und Capabilities;
  Build-Argumente nennen nur den Ausgangs-Proxy, Labels nur Quelle, Revision und Version
  nach OCI, und der Name des Images beginnt mit `localhost/opstend-built/`;
- `cat` liest sieben genannte Dateien und die Attribute von Netzwerkkarten; `systemctl`
  nimmt Namen von Units, nie Pfade, und keine Verben, die Units oder die Umgebung
  schreiben; `ip` führt nichts in anderen Namespaces aus; `restic` sichert nur die Daten
  von Gästen und listet auf; es kann nicht wiederherstellen, ausgeben oder ein anderes
  Passwort nutzen.

Bei dieser Durchsicht am 1. Dezember 2026 gefunden und behoben: Die Regeln prüften vorher
nur den Namen des Programms und einige Wörter und ließen alle elf dieser Fälle durch – ein
Programm aus `/tmp`, `/proc/self/root/etc/shadow`, `ip netns exec`, einen apt-Hook,
`systemctl link`, einen Container mit eingehängtem `/` oder `--privileged=true`,
`podman --runtime`, ein per Bind-Mount eingehängtes Volume und `restic dump`. Jeder wird
jetzt vom laufenden Agenten abgewiesen.

## Was übrig bleibt (hingenommen, und wie man es verringert)

- **Konsolen.** Ein Administrator kann über die Web-App eine root-Konsole auf einem
  Rechner öffnen. Der Agent kann eine Konsole, die ein Administrator geöffnet hat, nicht
  von einer unterscheiden, die der Dienstbenutzer anfordert; auf einem Rechner mit
  Konsolen *ist* ein übernommener Dienst dort also root. Wo das wichtig ist, schalte sie
  in `/etc/opstend/opstend.yaml` (der Datei von root) ab: `agent: {consoles: false}`.
  Dann sind die Regeln oben die Grenze.
- **Was OpsTend selbst darf.** Ein übernommener Dienst kann weiterhin tun, was OpsTend
  tut: Anwendungen stoppen, starten und entfernen, jedes Image ausführen (abgekapselt wie
  oben), Updates aus den eingerichteten Quellen installieren, seine eigene Firewall und
  sein VPN über seine eigenen geprüften Befehle ändern. Das ist im Log des Agenten jedes
  Rechners zu sehen.
- **Der Leader.** Wer den führenden Controller beherrscht, beherrscht die Entscheidungen
  der Flotte. Controller sollten die Rechner sein, denen du am meisten vertraust;
  verwaltete Rechner an anderen Standorten führen nie.
- **Proxmox-Konten und die Konten von Netzwerkquellen** sind so mächtig wie die Rollen,
  die du ihnen gibst; OpsTend legt eine Rolle mit nur dem Nötigen an, wenn es einen
  Proxmox-Host hinzufügt ([Betrieb](betrieb.md)), und
  [Netzwerkquellen](../network-sources.md) nennt das Wenigste, das jede Art von Quelle
  braucht. Antworten von Netzwerkquellen sind Daten: OpsTend folgt keinen
  Weiterleitungen, übernimmt keinen Text ihrer Fehler in seine eigenen Antworten, und eine
  Quelle kann nichts ändern, was sie nicht angegeben hat.
- **Aus dem Quellcode gebaute Software.** Ihre Build-Schritte führen aus, was das
  Projekt geschrieben hat, abgekapselt wie oben. Der Build erreicht nur die Hosts, die
  eine Person erlaubt hat, aber was er von dort lädt und was das Repository enthält,
  landet im Image. Baue nur Software, deren Repository du vertraust; das Image wird
  geprüft wie jedes andere.
- **Eine Schwachstelle im Kernel**, die aus einem Container ausbricht, bricht die
  Abkapselung der Anwendungen. Halte die Rechner aktuell (OpsTend tut das) und führe
  Software, der du gar nicht vertraust, in einer VM aus.
- **Der öffentliche Eingang.** Er ist absichtlich zum Internet offen. Wer ihn übernimmt,
  liest und ändert den Verkehr der veröffentlichten Namen und hält die Schlüssel ihrer
  Zertifikate ([Sicherheit](sicherheit.md#der-offentliche-eingang)). Er ersetzt nicht die
  eigene Anmeldung einer Anwendung, und er bremst niemanden, der sehr oft fragt.
- **Phishing einer Person.** Ein zweiter Faktor oder die Anmeldung über deinen
  Identitätsanbieter hilft; eine KI kann nichts freigeben.

## Wie das wahr bleibt

- Neue API-Routen müssen eine Rolle angeben oder bewusst in die öffentliche Liste
  aufgenommen werden: Sonst schlägt
  `test_every_route_declares_who_may_call_it_or_is_public` fehl.
- Ein neues Programm auf der Liste des Agenten braucht eine Regel:
  `test_every_program_on_the_allowlist_has_a_rule`.
- Neue Befehle von OpsTend, die der Agent abweisen würde, zeigen sich in den Tests, die
  sie ausführen, und im Lab, wo das Journal des Agenten jede abgewiesene Anfrage nennt.
- Abhängigkeiten werden in jedem Pull Request geprüft (`pip-audit` gegen die gesperrten,
  gehashten Laufzeit-Abhängigkeiten; `npm audit` für die Web-App).
