# Sicherheit

[English](../security.md) · **Deutsch** · [Français](../fr/securite.md) · [Italiano](../it/sicurezza.md) · [Español](../es/seguridad.md)

Wer angreifen könnte und was übrig bleibt: [Bedrohungsmodell](bedrohungsmodell.md).

## Vertrauensgrenzen

| Grenze | Schutz |
| --- | --- |
| Browser → API | HTTPS, scrypt-Passwörter, HttpOnly-Sitzung mit SameSite=Strict, CSRF-Header, Rollenprüfungen (Betrachter, Bediener, Administrator), Ratenbegrenzung der Anmeldung, strenge CSP |
| Erster Start | Ein frischer Knoten lässt sich nur mit seinem Einrichtungscode einrichten oder verbinden (mit Ratenbegrenzung, danach gelöscht) |
| Skripte → API | API-Tokens: einmal angezeigt; das Geheimnis ist die private Hälfte eines Schlüsselpaars, gespeichert wird nur die öffentliche Hälfte; nie mehr Rechte, als ihr Ersteller jetzt hat, können keine Tokens verwalten, keine Konsolen öffnen und nicht ändern, wo Geheimnisse liegen; Verbindungscodes für neue Knoten erstellen oder die Automatisierungsregeln ändern nur, wo ein Administrator es erlaubt hat (Einstellungen, API-Zugang); auf jedem Knoten auf einmal widerrufen |
| API → Host | Dienst ohne Vorrechte; root-Arbeit nur über den Agenten, der jedes Programm nur in den Formen erlaubt, die OpsTend nutzt ([Bedrohungsmodell](bedrohungsmodell.md#die-regeln-des-agenten)); keine Shell-Zeichenketten. Der Socket des Agenten gehört allein dem Dienstbenutzer, und der Agent prüft die Benutzer-ID des Aufrufers |
| Knoten ↔ Knoten | Gegenseitiges TLS 1.3 mit der Cluster-CA; wer eine Stimme bekommt, wird nie über das Netz entschieden; ein Volume oder Backup verlässt einen Rechner nur mit einem einmaligen Ticket des Leaders; Beitritts-Tokens gelten einmal, laufen nach 30 Minuten ab und sind an die Zertifikatsanfrage gebunden und an das, was der Knoten über sich sagt. Ein beitretender Knoten sendet seine Anfrage nur über eine Verbindung, die an das Web-Zertifikat des Ausstellers gebunden ist, nachdem die CA aus dem Token für dieses Zertifikat unterschrieben hat. Der Cluster signiert seine Antwort (Zertifikat, Peers, Datenschlüssel) für diese Anfrage, sodass nichts zwischen den beiden Rechnern sie ändern kann |
| OpsTend → Proxmox und Netzwerkquellen | Konten mit den geringsten Rechten (nur lesend, wo eine Quelle nur liest); HTTPS-Zertifikat beim Hinzufügen festgelegt; SNMPv3 signiert und verschlüsselt, SNMPv2c nur, wo eine Person es gewählt hat |
| OpsTend → Linux | SSH-Schlüssel, `StrictHostKeyChecking=yes` mit festgelegten known_hosts |
| Quellen neuer Dienste → Katalog | Ein gefundener Adapter ist nicht vertrauenswürdig: gelesen mit den Regeln für eigene Adapter, Images per Digest festgelegt, signierte Build-Nachweise geprüft und angezeigt, nur feste Hosts gefragt, mit Größen- und Zeitgrenzen, ein GitHub-Token nur an `api.github.com` geschickt. Nichts wird installiert; eine Person nimmt ihn als Entwurf auf, der in Sandboxes läuft, bis ein Administrator ihn freigibt. Ein neueres Release eines freigegebenen oder mitgelieferten Dienstes ersetzt ihn nur von selbst, wenn seine Images von seinem eigenen Repository signiert sind und er nichts weiter erreichen darf; sonst gibt ein Administrator es frei, und Anwendungen bekommen es trotzdem als erprobtes Update. ([Details](../adapters.md#services-their-projects-publish)) |
| Einen Host hinzufügen | Die Person bestätigt zuerst den SSH-Host-Schlüssel oder den Fingerabdruck des Zertifikats; Passwort oder Schlüssel werden einmal verwendet, nur im Speicher gehalten und nie repliziert |
| Externer Host → dein Netz | Die Firewall des VPN-Hubs lässt ihn nur die zwei Ports von OpsTend erreichen, außer du erlaubst ihm dein ganzes Netz; ein übernommener VPS öffnet dein LAN nicht |
| VPN-Konfiguration (root) | Ein geprüftes Schema ohne Hooks oder freien Text; angewendet mit Argumentlisten für `ip`, `wg` und `nft` |
| Daten umziehen | Von Knoten zu Knoten über das gegenseitige TLS des Clusters; der Import auf root-Seite folgt nie symbolischen Links und löscht nichts aus einem unvollständigen Datenstrom |
| Feste Adressen | Nur private Adressen; eine anderswo genutzte Adresse wird nicht beansprucht, und nur Adressen, die OpsTend hinzugefügt hat, werden entfernt |
| Kopie einer Anwendung (Update, Einstellungen, Wiederherstellungstest) → Netz | Eine abgekapselte Sandbox auf dem Host der Anwendung: kein offener Port, kein Gerät, keine feste Adresse, kein Weg zu anderen Anwendungen. Sie bekommt denselben Weg nach außen wie die Anwendung im Betrieb und nicht mehr (keinen, ihre Erlaubnisliste über einen eigenen ausgehenden Proxy, oder das Internet), nie das lokale Netz oder den Host, was immer die Anwendung dort erreichen darf ([was die Kopie erreichen darf](anwendungs-updates.md#was-die-kopie-erreichen-darf)). Ihre Caches sind eine Kopie derer der Anwendung, die nie zurückfließt. Alles von ihr wird danach entfernt. Sandboxes für Adapter, die ein Modell geschrieben hat, erreichen nichts |
| Adapter-Build → aus dem Quellcode gebautes Image | Nur wenn das Projekt kein Image veröffentlicht oder eine Person das Bauen wählt. Root holt den Quellcode eines Commits von GitHub in einen eigenen Ordner und hält seinen SHA-256 fest. `podman build` läuft in einem eigenen User-Namespace ohne alle Capabilities außer fünf zum Entpacken von Dateien, mit `--pull=never`, höchstens 2 CPUs, 4 GB Speicher und einer Stunde, im Netz einer abgekapselten Sandbox: kein Host, kein lokales Netz, keine andere Anwendung, ins Internet nur über einen Ausgangs-Proxy zu den Hosts, die eine Person erlaubt hat. Build-Argumente tragen nur die Adresse des Proxys, nie ein Geheimnis. Das Log des Proxys sagt, welche Hosts der Build erreicht hat und welche ihm verweigert wurden. Container starten das Image über seine ID und laden es nie; zwischen Hosts reist es nur als OCI-Archiv über das gegenseitige TLS der Knoten mit einem Einmal-Ticket ([aus dem Quellcode bauen](../adapters.md#building-from-source)) |
| Anwendung → Host und Netz | Eine Host-Firewall (`opstend isolate`) schließt jedes Netz von Workloads ab: von außerhalb der Container führen nur die veröffentlichten Ports hinein (eine direkt an die Adresse eines Containers geroutete Verbindung wird verworfen); wo ufw aktiv ist, wird es für eine Anwendung nur so geöffnet, wie ein Mensch es freigegeben hat ([ein Host mit ufw](betrieb.md#ein-host-mit-ufw)), und die Freigabe wandert mit der Anwendung auf einen anderen Host; zum eigenen Host nur DNS; keine privaten Netze (LAN, VPNs, andere Anwendungen), außer eine Person erlaubt ihr „Darf Geräte in deinem lokalen Netz erreichen“, und dann immer noch nicht den eigenen Host. Sie wird gesetzt, bevor der erste Container startet, beim Booten wiederhergestellt, bevor Container zurückkommen, neu aufgebaut, wann immer der Agent oder der Knoten startet (auch nach einem Update auf eine neue Version, deren Regeln anders sein können), und vom Agenten, falls sie entfernt wurde. Container laufen außerdem in ihrem eigenen User-Namespace ohne jede Capability und ohne neue Rechte erlangen zu können; einen Container ohne alle drei startet der Agent nicht (die Weiterleitungen, den Ausgangs-Proxy und die Prüfungen von OpsTend 1.111.4 und früher nimmt er in genau ihrer Form an, solange eine Flotte aktualisiert). Auf Hosts mit AppArmor laufen sie unter OpsTends Profil `opstend-containers`. Bevor Container starten, prüft OpsTend unter dem Label, das sie tragen werden, dass sie Netzwerk-Sockets öffnen dürfen, behält die Form des Profils, unter der dieser Kernel sie erlaubt (mit oder ohne ABI 4.0), und startet nichts, wenn AppArmor sie unter jeder Form verweigert; AppArmor wird nie abgeschaltet. Ein Teil, der eigene Container startet (ein CI-Runner, ein Prüfer mit Sandboxen; Adapterfeld `nested_containers`, das nur eine Person erlauben kann), sieht zusätzlich die Pfade unter `/proc`, die Podman verdeckt, damit seine Container ein eigenes `/proc` einhängen können. Auf Hosts mit AppArmor läuft er unter dem Profil `opstend-nested`: dem jedes Containers, plus User-Namespaces und Einhängungen darin. Diese sind nicht auf das beschränkt, woraus ein Container besteht: Das Profil lässt den Teil in eigenen Namensräumen jede Art von Dateisystem einhängen, die der Kernel dort erlaubt. Er behält seinen User-Namespace und bekommt keine Capability und kein Gerät; der Agent verweigert die Option in jeder anderen Form oder ohne beides. Der seccomp-Filter des Containers und die übrigen Regeln des Profils gelten weiter. Ein Weg aus dem Container hinaus ist darüber nicht bekannt, aber ein solcher Teil erreicht mehr Kernel-Code als andere Anwendungen: Erlaube ihn nur einem Dienst, dem du so weit traust, oder setze ihn auf einen eigenen Host, etwa eine virtuelle Maschine. Wo AppArmor Profile des Hosts auch nach dem Pfad eines Programms anwendet (AppArmor 5, Ubuntu 26.04), würden diese für Programme mit demselben Pfad auch in Containern gelten, weil sich das Profil von `crun` mit dem des Containers stapelt. Dort startet Podman crun über `/usr/local/libexec/opstend-crun` (eingetragen in `/etc/containers/containers.conf.d/51-opstend-runtime.conf`); diese Hülle tritt für Container unter `opstend-containers` oder `opstend-nested` aus dem erzwungenen Profil `opstend-runtime` ein. Es erlaubt alles, sodass für die Container nur das Profil von OpsTend bleibt und die Programme des Hosts ihre eigenen behalten. Das erfasst auch einen root-Container, den du von Hand unter einem der beiden Profile startest; alle anderen laufen mit crun wie bisher, ebenso jeder Container, solange die Hülle oder `opstend-runtime` fehlt oder ein älteres OpsTend das Containerprofil neu geschrieben hat. Eine eigene Einstellung von dir für das Programm von `crun` bleibt. Ein schon laufender Container bekommt es beim nächsten Start. Zum Entfernen zuerst die `.conf`-Datei löschen, dann die Hülle (`opstend prepare-containers` legt beide wieder an). |
| Internet → veröffentlichte Anwendung | Nur der öffentliche Eingang ist zum Internet offen (TCP 80 und 443). Sein Container ist abgekapselt wie eine Anwendung, mit einer zusätzlichen Capability, um diese Ports zu halten; er erreicht genau die Adresse und den Port jedes veröffentlichten Dienstes und nichts sonst auf seinem Host, in deinem lokalen Netz oder im VPN. Seine Admin-Schnittstelle ist ein Unix-Socket im Container. Eine Konfiguration wird geprüft, bevor sie geladen wird, und ein Name, der nicht antwortet, wird zurückgenommen ([Eine Anwendung veröffentlichen](../publishing.md)) |
| Benachrichtigung → Freigabe | Standardmäßig aus. Ein Link ist mit einem Schlüssel des Clusters signiert (HMAC-SHA256), nennt einen Auftrag, wie er in der Vorschau stand, und ein Konto, gilt vier Stunden und funktioniert einmal (auf jedem Knoten gemerkt); ihn zu öffnen entscheidet nichts; die Rolle des Kontos wird bei der Nutzung geprüft; Änderungen, die einen Administrator brauchen, werden so nie freigegeben; das Abschalten der Funktion löscht den Schlüssel. Web-Push-Nachrichten sind für den Browser verschlüsselt (RFC 8291); Push-Dienste müssen öffentliche HTTPS-Adressen sein |
| Versionen → Knoten | Sigstore-Signatur von SHA256SUMS, gebunden an die Identität des Release-Workflows; Prüfsumme des Wheels; jede Abhängigkeit in der Version installiert, mit der die Version getestet wurde (ihre `uv.lock` reist im Wheel mit); im Zweifel geschlossen; automatisches Zurücksetzen, wenn die neue Version nicht gesund ist |
| Adapter-Build → Webseiten | Nur `http(s)`-Seiten, die eine Person nennt oder auf die das README verlinkt, vier pro Build; jede Adresse, zu der der Name auflöst, muss öffentlich sein, die Verbindung geht an die geprüfte Adresse, Weiterleitungen werden erneut geprüft; Grenzen für Größe und Zeit; nur Text, dem Modell als Daten gegeben ([Dokumentation auf anderen Webseiten](../adapters.md#documentation-on-other-web-sites)) |
| Modell → Aktionen | Ausgaben des Modells sind Daten; Aktionen werden gegen das Verzeichnis geprüft und brauchen dieselbe Freigabe wie jeder Auftrag |
| Andere KI-Programme → OpsTend ([MCP](../mcp.md)) | Ein eigener KI-Zugang, der nur auf `/mcp` und `/a2a` wirkt; höchstens die Rolle Bediener; kein Werkzeug gibt einen Auftrag frei oder berührt ein Geheimnis, und die Routen zum Freigeben weisen KI-Sitzungen ab; fremde Browser-Ursprünge abgewiesen; jeder Aufruf protokolliert |
| Andere Agenten → Zorec ([MCP `ask_zorec`, A2A](../agents.md)) | Derselbe KI-Zugang entscheidet, was Zorec sieht und ob er Aufträge vorbereitet; ein vorbereiteter Auftrag wartet auf eine Person; Zorec bekommt keine Shell, keine Konsole und keine App für ein anderes Programm; sein Modell und die Erlaubnis, Daten der Flotte nach außen zu senden, sind Einstellungen von OpsTend, nie die des Aufrufers; 20 Fragen je Zugang in 5 Minuten; jede Frage protokolliert mit Zugang, Protokoll und Aufträgen; ein Schalter schaltet es ab |
| Zorec für eine Administratorin oder einen Administrator | In der Web-App gefragt, arbeitet Zorec mit den Rechten der fragenden Person, auch denen als Administrator, vor jedem Angebot und Werkzeugaufruf neu geprüft; mit einem API-Token, über MCP oder A2A bleibt es höchstens Bediener. Eine Änderung bleibt ein Knopf und dann ein Auftrag, den ein Mensch freigibt; ein von Zorec entworfener Auftrag, den nur Administratoren freigeben dürfen, startet nie durch die Automatik. Zorec darf jede Einstellung vorschlagen, auch eine, die Rechte oder Kontrolle verschiebt (Automatik und Freigaberegeln, Anmeldung, Zorec selbst, Geheimnisse und Controller, das Protokoll): Die Vorschau des Auftrags sagt dann, was sie verschiebt. Werte von Administrator-Einstellungen sieht die Person am Knopf, das Modell nicht |

## Andere Agentensysteme

Agentensysteme wie Hermes Agent, Claude Code oder Codex können Zorec Fragen stellen und
ihm Aufgaben über MCP (`ask_zorec`) oder A2A übergeben ([wie](../agents.md)). Was gilt, was
auch immer der andere Agent tut:

- **Der KI-Zugang entscheidet.** Zorec bekommt die Rechte des Zugangs, nie mehr als ein
  Bediener. Ein Zugang nur zum Ansehen bekommt Antworten und Vorschläge, nie einen
  vorbereiteten Auftrag.
- **Eine Person gibt frei.** Zorecs Änderungen werden Aufträge, angefordert von
  `ai:<access>`; kein Protokoll hat einen Weg zum Freigeben, und die Routen zum Freigeben
  weisen KI-Sitzungen ab.
- **Weniger als in der App.** Für ein anderes Programm hat Zorec keine Shell-Befehle,
  keine Konsole und keine App zum Handeln, was immer die Einstellungen für Menschen
  erlauben.
- **Die Modellregeln von OpsTend.** Das Modell, und ob Daten der Flotte das Netz
  verlassen dürfen, sind Einstellungen von OpsTend. Ein Modell außerhalb des Netzes ohne
  diese Erlaubnis wird nicht genutzt.
- **Begrenzt und aufgezeichnet.** 20 Fragen je Zugang in 5 Minuten; jede Frage steht im
  Audit-Log (`zorec.agent`) mit dem Zugang, dem Protokoll, den Aufträgen und dem Modell.
  Der eigene Name des Programms wird so aufgezeichnet, wie es ihn angibt; das beweist
  nichts.
- **Abschaltbar.** *Für andere KI-Agenten arbeiten* unter Einstellungen → Zorec & KI
  schaltet es ab.

Was OpsTend nicht kontrollieren kann, ist, was der andere Agent mit seinen anderen
Werkzeugen und mit den Antworten tut. Eine Antwort enthält Namen und Zustände deiner
Flotte; gib diesem Agenten nur einen Zugang mit den Rechten, die er braucht, und lies
einen vorbereiteten Auftrag, bevor du ihn freigibst. Die Agent Card unter
`/.well-known/agent-card.json` ist öffentlich, wie die Anmeldeseite: Sie sagt, dass Zorec
da ist und in welcher Version, nichts über die Flotte.

## Rechner an einem anderen Standort

Ein als **extern** hinzugefügter Host ist der, der nach außen am meisten ausgesetzt ist.
Beim Hinzufügen wählst du, wie weit du ihm vertraust. **Voll vertrauenswürdig** behandelt
ihn wie einen Rechner zu Hause: Er darf eine Stimme bekommen und Anwendungen übernehmen,
zum Beispiel in einem Cluster aus gemieteten Servern, und wer ihn übernimmt, beherrscht
die Flotte. **Verwaltet**, der Standard, bekommt dieselben Updates, Backups und
Anwendungen wie jeder andere Rechner, führt aber nur aus:

- Von allem, was ein Cluster-Mitglied von einem anderen verlangen kann, darf er nur über
  sich selbst berichten: dass er lebt, den Bestand seines eigenen Rechners, die Gesundheit
  seiner eigenen Anwendungen und dass er eine alte Kopie einer davon entfernt hat. Der
  Leader prüft jeden Bericht gegen das Zertifikat des Knotens. Jede andere Anfrage wird
  abgewiesen und aufgezeichnet, ebenso jeder neue Endpunkt, bis er aufgeführt ist.
- Er kann keine Stimme bekommen, keine Verbindungscodes ausgeben und anderen Rechnern
  nichts befehlen. Die Planung macht ihn nie zum Voter.
- Ob ein Rechner extern ist, entscheidet, wer seinen Verbindungscode erzeugt, nicht der
  Rechner, der ihn nutzt.
- Seine Web-App zeigt nur, wo man sich anmeldet. API-Tokens funktionieren dort nicht.

Unter **Cluster und Rollen → Darf entscheiden** wählst du, welche deiner voll
vertrauenswürdigen Knoten Controller sein dürfen. Ein ausgeschlossener Knoten verliert
seine Stimme, ein Knoten nach dem anderen, auch wenn er gerade führt. Er bleibt ein
volles Mitglied mit den Daten des Clusters; um ihm auch das zu nehmen, füge ihn erneut
als verwaltet hinzu.

### Was ein verwalteter Rechner bei sich hat

Ein verwalteter Rechner ist nicht Teil des Konsens des Clusters. Er hält **keine Kopie
der Daten des Clusters und keinen Schlüssel zu den gespeicherten Geheimnissen**. Der
Leader schickt ihm alle paar Sekunden eine *Sicht* mit nur:

- den Namen und Adressen der Knoten, und welche davon entscheiden dürfen;
- seinem eigenen Rechner, seinen eigenen Anwendungen (und denen, die wegzogen und deren
  alte Kopie er stoppen muss), ihren Adaptern und ihrer Gesundheit;
- welche Zertifikate nicht mehr willkommen sind, und dem Namen der neuesten Kopie des
  Stands von OpsTend (er bewahrt diese [Kopie](wiederherstellung.md) auf, die er nicht
  lesen kann).

Liegen die Geheimnisse in OpenBao, sagt die Sicht auch, wo es ist und welchem Zertifikat zu
trauen ist, aber nichts, womit man sich anmelden könnte. Der Rechner meldet sich mit seinem
eigenen Zertifikat des Clusters an, und OpenBao lässt ihn nur die Geheimnisse seiner eigenen
Anwendungen lesen (und was eine Person erlaubt hat).

Er hält keine Konten, keine API-Tokens, keine Geheimnisse, keine Regeln der
Automatisierung, keine Aufträge und nichts über die Anwendungen anderer Rechner. Bittet
ihn ein Controller, eine Anwendung zu starten oder zu ändern, trägt der Befehl genau die
Geheimnisse, die diese Anwendung braucht, und sie werden auf diesem Rechner als eigene
Geheimnisse der Anwendung gespeichert.

**Rechner, die vorher hinzugefügt wurden,** hatten eine volle Kopie. Sobald sie diese
Version ausführen, löschen sie sie, einschließlich des Schlüssels, und schreiben ihre
Datenbankdateien neu. Was vorher auf der Platte lag, lässt sich daraus womöglich noch
wiederherstellen. Hattest du je Zweifel an so einem Rechner, entferne ihn,
[ersetze den Datenschlüssel](#den-datenschlussel-ersetzen) und ändere die Geheimnisse,
die du gespeichert hattest.

Wer in einen verwalteten Rechner einbricht, kann lesen, was seine eigenen Anwendungen
halten, und Falsches über ihn selbst melden. Über OpsTend kann er nichts anderes lesen
oder ändern.

## Anmelden

Passwörter werden als scrypt-Hashes gespeichert; Sitzungen sind HttpOnly-Cookies mit
CSRF-Schutz, und Anmeldeversuche sind begrenzt. Damit ein Neustart oder ein
Update niemanden abmeldet, hält jeder Knoten seine Sitzungen in einer eigenen Datei
(`sessions.db` im Datenverzeichnis, Modus 0600, nie im replizierten Speicher und nie in
einem Backup): nur einen SHA-256-Hash jedes Sitzungstokens, das Konto, seinen Stand bei
der Anmeldung und das Ablaufdatum. Das CSRF-Token wird aus dem Sitzungstoken abgeleitet
und gar nicht gespeichert. Abmelden, ein geändertes Passwort oder eine geänderte Rolle,
ein zweiter Faktor und das Entfernen des Kontos beenden gespeicherte Sitzungen wie
bisher; der Beitritt zu einem anderen Cluster oder eine Wiederherstellung verwirft sie. Unter **Einstellungen →
Anmeldesicherheit** kannst du einen **zweiten Faktor** hinzufügen: einen zeitbasierten
Code aus einer Authenticator-App (RFC 6238), eingerichtet mit einem QR-Code.

- Ein Code funktioniert einmal, auf jedem Knoten des Clusters.
- Zehn Wiederherstellungscodes werden einmal angezeigt, für ein verlorenes Handy; jeder
  funktioniert einmal. Nur ihre Hashes werden behalten, und der gemeinsame Schlüssel wird
  verschlüsselt gespeichert.
- Versuche sind je Person begrenzt, egal von welcher Adresse sie kommen. Wer das Passwort
  hat, kann dich deshalb auch für ein paar Minuten aussperren.
- Abschalten oder neue Wiederherstellungscodes brauchen das Passwort und einen Code.
  API-Tokens können nicht ändern, wie sich jemand anmeldet.
- Beides verloren: `sudo opstend second-factor-off <user name>` auf einem Rechner in
  deinem eigenen Netz. Wer dort root hat, beherrscht OpsTend sowieso; Rechner an einem
  anderen Standort können das nicht.
- API-Tokens sind eigene Zugangsdaten: Ein zweiter Faktor gilt für sie nicht. Gib ihnen
  kurze Laufzeiten.

### Konten

Administratoren fügen Personen unter **Einstellungen → Konten** hinzu. Eine Rolle gilt
für die ganze Flotte; Rechte je Standort gibt es noch nicht.

| Rolle | Darf |
| --- | --- |
| Betrachter | alles sehen und nichts ändern, außer dem eigenen Passwort, zweiten Faktor und der Sprache |
| Bediener | außerdem Systeme ändern und Aufträge freigeben |
| Administrator | außerdem Konten, den Cluster, Einstellungen und Konsolen verwalten |

- Ein Konto hinzuzufügen, zu ändern oder zu entfernen braucht das eigene Passwort des
  Administrators.
- Jede Anfrage liest das Konto neu: Eine neue Rolle, ein neues Passwort oder das
  Entfernen beendet die Sitzungen dieser Person auf jedem Knoten, sobald der Knoten die
  Änderung hat. Das Einschalten eines zweiten Faktors beendet ihre anderen Sitzungen
  genauso.
- Das Entfernen eines Kontos entfernt auch die API-Tokens, die diese Person erstellt hat.
  Ein Token hat nie mehr Rechte, als sein Ersteller jetzt hat.
- Es gibt immer mindestens einen Administrator, und niemand entfernt sein eigenes Konto.
- Ein Auftrag, der schon freigegeben war, läuft weiter, wenn die Person, die ihn
  freigegeben hat, entfernt wird.

**Das Notfallkonto.** Ein lokaler Administrator ist das Notfallkonto: der erste
Administrator aus der Einrichtung, in einer früheren Installation der älteste lokale
Administrator (einmal automatisch markiert). **Einstellungen → Konten** kennzeichnet es.
Es meldet sich mit einem hier gespeicherten Passwort an und funktioniert deshalb, wenn ein
Identitätsanbieter ausfällt, auf einem vom Cluster abgeschnittenen Rechner und nach einer
Wiederherstellung. Es lässt sich nicht entfernen oder herabstufen, auch nicht von einem
anderen Administrator. Um es abzulösen, öffne **Ändern** bei einem anderen lokalen
Administrator und mach dieses Konto zum Notfallkonto; es gibt immer genau eines. Weitere
lokale Konten bleiben möglich: Nur dieses eine hat den zusätzlichen Schutz.

**Passwort des einzigen Administrators verloren?** Führe `sudo opstend emergency-reset` in
einem Terminal auf einem Rechner mit Stimme aus (`ssh -t` genügt). Nachdem du `reset`
getippt hast, setzt der Befehl ein zufälliges Passwort für das Notfallkonto (`--user <name>`
wählt einen anderen lokalen Administrator), schaltet dessen zweiten Faktor aus, beendet
seine Sitzungen auf allen Knoten und zeigt das Passwort einmal an. Das Passwort wird nicht
protokolliert und in keine Datei geschrieben; das Audit-Log vermerkt „root on this
machine“, ohne das Passwort. Der Befehl braucht den laufenden Dienst und die Mehrheit des
Clusters: Fehlt eines davon, sagt er es und ändert nichts. Ein Rechner an einem anderen
Standort lehnt ihn ab. Wer auf einem Rechner mit Stimme root hat, beherrscht OpsTend
sowieso. API-Tokens des Kontos gelten weiter; widerrufe sie unter **Einstellungen →
API-Zugang**, falls sie zum Verlust gehören.

Passkeys werden noch nicht unterstützt.

### Anmelden mit deinem Identitätsanbieter

Unter **Einstellungen → Konten** kann OpsTend eine Schaltfläche anbieten, um sich mit
jedem **OpenID-Connect**-Anbieter anzumelden: authentik, Keycloak, Zitadel, Microsoft
Entra ID, Google und andere.

1. Lege beim Anbieter einen Client für OpsTend an und trage die Weiterleitungsadressen
   ein, die die Seite zeigt, eine je Controller
   (`https://<controller>:8443/api/auth/oidc/callback`). Ein vertraulicher Client bekommt
   ein Geheimnis; ein öffentlicher geht auch, allein mit PKCE.
   Beim eigenen Anmeldedienst der Flotte lässt ein neuer Client nur die Mitglieder seiner
   **Gruppe** herein (`<name>-users`, wenn du keine andere nennst; `*` heißt jedes Konto):
   Trage dort alle ein, die sich anmelden sollen, in der Verwaltungsoberfläche von
   authentik, oder nenne eine Gruppe des Directory. Wer darin fehlt, wird abgewiesen; dein
   lokales Konto geht weiterhin.
2. Gib in OpsTend die Adresse des Anbieters ein (seinen *Issuer*), die Client-ID und das
   Geheimnis, und welche **Gruppen** Administratoren, Bediener oder Betrachter werden.
   *Verbindung testen* liest die Einstellungen und Schlüssel des Anbieters.

Wie geprüft wird:

- Authorization Code Flow mit **PKCE** (S256), `state` und `nonce`; der Code zählt nur
  in dem Browser, der die Anmeldung begonnen hat, und nur einmal.
- Die Signatur des ID-Tokens wird mit den veröffentlichten Schlüsseln des Anbieters
  geprüft (RSA, ECDSA, EdDSA; nie HMAC oder "none"), ebenso Aussteller, Zielgruppe,
  Ablauf und Nonce.
- Die Gruppen kommen aus dem Token oder vom Userinfo-Endpunkt (standardmäßig der Claim
  `groups`; `realm_access.roles` für Realm-Rollen von Keycloak). **Niemand ohne eine
  Gruppe, die eine Rolle bekommt, wird hereingelassen**, und die Rolle folgt bei jeder
  Anmeldung den Gruppen.
- Das Client-Geheimnis wird verschlüsselt gespeichert wie andere Geheimnisse; einer
  privaten CA des Anbieters kann allein für diese Verbindung vertraut werden.

Was sich für Personen ändert, die sich so anmelden:

- Sie haben kein Passwort in OpsTend. Wo eine Aktion dein Passwort braucht (Konten,
  Wiederherstellungscode, Datenschlüssel, Speicher außerhalb der Flotte), zählt stattdessen eine
  Anmeldung in den **letzten zehn Minuten**; sonst melde dich ab und wieder an.
- Ihr zweiter Faktor ist Sache des Anbieters.
- **Lokale Konten funktionieren weiter**, und den letzten lokalen Administrator kann
  niemand entfernen oder herabstufen: Ist der Anbieter ausgefallen, ist dieses Konto der
  Weg zurück.

Am 1. Dezember 2026 gegen Keycloak 26.8 im Lab erprobt, in einem echten Browser, mit
einem vertraulichen Client und der eigenen CA des Anbieters.

## Aufträge und was sie bekommen dürfen

Jede Änderung ist ein Auftrag. `POST /api/jobs` legt freie Aufträge nur für Aktionen an,
deren Parameter keine weitere Prüfung brauchen; Aktionen, die Anwendungen, den Cluster
oder das VPN ändern, werden von ihren eigenen Endpunkten vorbereitet. Was immer einen
Auftrag vorbereitet hat, beim Ausführen wird erneut geprüft, was zählt: Eine Anwendung
bekommt nur Geheimnisse, die für sie gespeichert sind, ein Backup muss zu der Anwendung
gehören, die in der Vorschau genannt ist, und nichts wird ein zweites Mal gestartet,
solange sein Host antwortet. Knoten zu entfernen und das VPN zu ändern braucht die
Freigabe eines Administrators.

## Schwachstellen in Hosts und Anwendungen

Alle sechs Stunden scannt der Leader jeden verwalteten Linux-Host und das Image jeder
laufenden Anwendung; **Jetzt scannen** auf der Seite Sicherheit startet einen Scan
dazwischen (höchstens einmal in zehn Minuten), und ein Host wird erneut angesehen, wenn
ein Auftrag seine Updates installiert hat.

Woher das Wissen über Schwachstellen kommt, ist ein Systemdienst, beschrieben unter
[Schwachstellendaten](schwachstellendaten.md):

- Der [Schwachstellendienst](https://github.com/grethel-labs/advisories), von OpsTend als
  Systemdienst betrieben (eine neue Installation richtet ihn selbst ein) oder dein
  eigener anderswo. Der Scan fragt nur diesen Dienst; OpsTend hat keine eigene Abfrage.
  Für Images läuft Trivy als Container mit festem Digest, so wird nirgends ein Scanner
  installiert, und listet nur den Inhalt (ein CycloneDX-Dokument) des Digests auf, der
  tatsächlich läuft; es lädt keine Datenbank herunter. Nichts aus dem Scan verlässt dein
  Netz; eine Flotte ohne Internet lässt sich scannen, solange der Dienst seine Daten hat.

Was sich nicht prüfen lässt, wird nie als sauber gezeigt: Ein Image, das sich nicht
scannen lässt, ein Host, der nicht antwortet, eine Distribution, für die der Dienst keine
Daten hat (für Fedora und Arch Linux ARM gibt es nirgends welche; für Arch Linux nur in einem Dienst, der seinen eigenen Security Tracker spiegelt), erscheinen jeweils als
*Sicherheitsscan unvollständig* mit dem Grund und dem, was zu tun ist. Ohne
Schwachstellendaten (kein Dienst, lädt noch, antwortet nicht) sagen ein Befund und eine
Störung *Schwachstellendaten nicht verfügbar seit …* und warum; was bekannt war, bleibt,
die Hosts werden weiter auf Härtung geprüft, und schützende Schritte, die auf bekannten
Befunden beruhen, gehen weiter. Einen Dienst, den OpsTend betreibt, repariert und
verschiebt es wie jede Anwendung.

Ein Image, das ein Update anbietet, wird schon beim Anbieten auf eingebettete Geheimnisse
und Image-Einstellungen geprüft, und die Vorschau des Updates sagt das Ergebnis
([Anwendungs-Updates](anwendungs-updates.md#was-in-einem-neu-angebotenen-image-steckt)). Funde dienen der
Prüfung durch dich; nichts wird dadurch gesperrt.

Neben den Lücken in den Paketen eines Images meldet der Scan die **Sicherheitsmeldungen der
Software der Anwendung selbst**, von denen ihre laufende Version betroffen ist: die
Sicherheitsmeldungen von GitHub zu ihrem Quell-Repository und die Einträge von OSV dazu,
die der Schwachstellendienst holt, wenn OpsTend nach neuen Versionen sucht (siehe
[Anwendungs-Updates](anwendungs-updates.md#versionshinweise-und-sicherheitsmeldungen)). Sie
sind Befunde derselben Art und werden gleich sortiert; GitHub und OSV erfahren vom Dienst dafür den
Namen des Repositorys und die laufende Version, sonst nichts. Eine Version, die eine behebt,
wird dringender angeboten, nie von selbst installiert, wo sie sonst fragen würde.

Ein Befund behält den Tag, an dem er zuerst gesehen wurde. Einer, den ein späterer Scan
nicht mehr findet, wird 30 Tage lang als behoben gezeigt.

Eine Anwendung gilt als aus dem Internet erreicht, wenn sie einen öffentlichen Eingang
hat, der live und für Adressen außerhalb privater Netze offen ist – über den Eingang von
OpsTend oder einen eigenen Reverse-Proxy –, oder wenn sie einen Port auf einem Rechner an
einem anderen Standort anbietet (vor einem gemieteten Server liegt kein Netz). Der
öffentliche Eingang selbst zählt auch. Ein Port, den ein Adapter als öffentlich markiert,
ohne Eingang, ist nur im lokalen Netz erreichbar und zählt nicht. Hat eine Anwendung, die
das Internet erreicht, eine Schwachstelle aus der Liste der CISA mit bekannt ausgenutzten
Schwachstellen, bietet OpsTend an, **ihre öffentlichen Eingänge zurückzuziehen** (der Name
antwortet nicht mehr, die Anwendung läuft drinnen weiter) und sie **abzuschotten**: Sie
startet einmal neu, ohne veröffentlichten Port, und behält ihre Daten. *Wieder öffnen*
stellt genau die Ports wieder her, die sie hatte. Das alles sind gewöhnliche Aufträge mit
Vorschau und Zurücksetzen.

### Proxmox VE

Der volle Scan prüft auch jedes Proxmox-System, das OpsTend nutzt, über seine API mit dem
Token von OpsTend (nur lesend):

| Befund | Schwere | Wann |
| --- | --- | --- |
| Die Proxmox-Firewall ist aus | hoch | die Firewall des Rechenzentrums ist aus: keine Regel eines Knotens oder Gasts wird angewendet |
| Die Firewall eines Gasts ist aus | niedrig | die Firewall des Rechenzentrums ist an, die des Gasts nicht, oder keine seiner Netzwerkkarten nutzt sie |
| root kann sich ohne zweiten Faktor anmelden | hoch | `root@pam` hat keinen TOTP-, WebAuthn-, U2F- oder Yubico-Faktor (Wiederherstellungsschlüssel allein zählen nicht) |
| Ein Benutzer kann sich ohne zweiten Faktor anmelden | mittel | jeder andere aktive Benutzer außer `opstend@pve` (der sich nur mit seinem Token anmeldet) |
| Ein API-Token hat alle Rechte von root | hoch | ein Token von `root@pam` ohne Rechtetrennung |
| Ein API-Token hat alle Rechte seines Benutzers | mittel | jedes andere Token ohne Rechtetrennung außer dem von OpsTend |
| Proxmox sichert nichts | mittel | kein Sicherungsauftrag ist eingeschaltet |
| Ein Gast ist in keinem Sicherungsauftrag | niedrig | Sicherungsaufträge sind eingeschaltet, aber keiner wählt den Gast aus (ein ausgeschalteter Auftrag zählt nicht, auch wenn die eigene Liste von Proxmox ihn mitzählt) |
| Der Rolle von OpsTend in Proxmox fehlen Rechte | mittel (Konfiguration) | die Rolle `OpsTend` hat weniger Rechte, als sie bekommt ([Betrieb](betrieb.md#hosts-in-der-web-app-hinzufugen)); nur für ein Proxmox-System, das in der Web-App mit dem eigenen Token von OpsTend hinzugefügt wurde, nie für eines aus der Konfigurationsdatei |

Befunde zum ganzen Cluster stehen einmal, an seinem ersten Knoten. Proxmox beantwortet die
Listen der Benutzer und zweiten Faktoren nur mit dem eigenen Benutzer, wenn dem Konto
`Sys.Audit` oder `User.Modify` auf `/access/groups` fehlt; OpsTend prüft das zuerst, und
ohne diese Rechte ist die Prüfung „unvollständig“, nicht „in Ordnung“. Ein Proxmox-System,
das nicht antwortet, behält seine Befunde. Die Regeln der Firewall stehen unter
**Netzwerk → Quellen**
([Netzquellen](../network-sources.md#the-firewall-of-a-proxmox-system)).

## Der öffentliche Eingang

Der Eingang ist die eine Stelle einer Flotte, die zum Internet offen sein soll; deshalb
ist er so gebaut, dass er wenig hält und wenig erreicht.

**Was er ist.** Ein Container mit Caddy, auf einem Host, den du wählst: aus dem
offiziellen Image in der Version, die der Adapter von OpsTend nennt, oder aus einem
eigenen Image, das über seinen Digest benannt und vor dem Start geprüft wird
([Slot-Vertrag](../reference/interfaces.md#public-entry)). Er läuft wie jede Anwendung:
eigener Benutzerbereich, keine neuen Vorrechte, ein nur lesbares Root-Dateisystem, alle
Capabilities entfernt außer denen, die jeder Container bekommt, und `NET_BIND_SERVICE`,
der einzigen, die ein Adapter verlangen kann. Er hält die privaten Schlüssel der
Zertifikate für die veröffentlichten Namen und sein Konto bei der Zertifizierungsstelle,
und nichts von OpsTend: kein Token, kein Cluster-Zertifikat, kein Geheimnis einer
Anwendung.

**Was er erreichen kann.** Von sich aus nichts außer dem Internet (für die
Zertifizierungsstelle; eine eigene Stelle in einem privaten Netz wird als eine Adresse
und ein Port geöffnet). Für jede Veröffentlichung, die live ist, genau eine Adresse und
einen Port: über ein eigenes Netz mit dem einen Dienst auf demselben Host oder über eine
Firewall-Regel zu einem anderen Host. Solange eine Veröffentlichung live ist, nimmt ein
als öffentlich markierter Port neue Verbindungen nur vom Eingang an; dafür sorgt eine
zweite Firewall-Regel auf dem Host der Anwendung. Ein Eingang auf einem externen Host
kommt durch das VPN, wo der Hub ihn genau diese eine Adresse und diesen einen Port
erreichen lässt. Eine Veröffentlichung zurückzuziehen oder zu entfernen nimmt diese Wege
wieder weg; `nft list table inet opstend_isolation` auf einem Host zeigt sie.

**Was ein Einbruch dort bedeutet.** Wer den Container des Eingangs übernimmt, kann den
Verkehr jedes veröffentlichten Namens lesen und ändern, die Schlüssel der Zertifikate
nutzen, bis sie widerrufen sind, und mit den veröffentlichten Ports der veröffentlichten
Anwendungen sprechen – was das Internet bei offenen Eingängen sowieso kann, und mehr, als
es bei Eingängen kann, die auf Adressbereiche begrenzt sind. Den Host, andere
Anwendungen, andere Ports, das lokale Netz oder OpsTend erreicht er nicht. Einen Eingang
auf Adressbereiche zu begrenzen, ersetzt deshalb nicht die eigene Anmeldung einer
Anwendung.

**Wie er geändert wird.** Nur durch Aufträge. Die Konfiguration wird aus dem Gespeicherten
erzeugt und enthält nie Text von einer Person außer dem geprüften Hostnamen,
Adressbereichen und den Einstellungen der Zertifizierungsstelle. Caddy prüft sie, bevor
sie geladen wird; eine abgelehnte Konfiguration ersetzt nie die laufende. Die
Admin-Schnittstelle lauscht auf einem Unix-Socket im Container, nicht in einem Netz. Der
root-Agent von OpsTend nimmt die Firewall-Regeln des Eingangs nur als geprüfte Liste an
(Adressen, Ports, Namen von Schnittstellen), nie als Text für die Firewall.

**Ein eigenes Image.** Die Prüfungen sagen, dass das Image ein Caddy 2 enthält, das die
Konfiguration von OpsTend annimmt und innerhalb der Abkapselung startet. Sie sagen nicht,
was sonst darin ist. Ein Plugin läuft innerhalb derselben Abkapselung – es erreicht nicht
mehr vom Host oder vom Netz als der Eingang –, sieht aber jede Anfrage jedes
veröffentlichten Namens und die Schlüssel der Zertifikate. Nimm ein Image, das du gebaut
hast oder dem du vertraust. Sein Digest legt fest, was läuft; OpsTend scannt es wie jedes
laufende Image auf bekannte Schwachstellen und bietet keine Updates dafür an. Mit einem
eigenen Reverse-Proxy gilt nichts aus diesem Abschnitt: OpsTend kapselt dort nichts ab.

**Ziele, die HTTPS sprechen.** Der Eingang prüft ihr Zertifikat gegen das, was ein Mensch
bestätigt hat ([das Zertifikat des Ziels](../publishing.md#the-targets-certificate)). Eine
Maschine, die die Adresse des Ziels übernimmt, bekommt also keine Anfragen. Damit das
Zertifikat zu sehen ist, bevor etwas geöffnet wird, führt der Root-Agent von OpsTend auf einem
Host in der Nähe des Ziels einen festen Befehl aus: `opstend entry-certificate`. Er nimmt eine
IPv4-Adresse in einem privaten Netz (RFC 1918 oder der geteilte Bereich 100.64.0.0/10), einen
Port und das, woran geprüft wird. Er verbindet sich nie mit dem Host selbst, dessen direkter
Verbindung (Link-Local) oder dem Internet, macht nur TLS-Handschläge, endet nach 45 Sekunden
und gibt nur Zertifikate und das Ergebnis der Prüfung aus.

**Verwaltungsseiten.** Ein Adapter kann Pfade nennen, die nicht zum Internet offen sein
sollen; das Veröffentlichen sperrt sie, außer jemand wählt es anders
([gesperrte Pfade](../publishing.md#closed-paths)). Der Eingang weist auch andere
Schreibweisen eines solchen Pfads ab, auch mit Pfad-Parametern oder umgekehrten
Schrägstrichen. Was eine Anwendung darüber hinaus in einen Pfad hineinliest (einen Pfad,
den sie zweimal dekodiert, ähnlich aussehende Unicode-Zeichen oder einen Header, der einen
anderen nennt), kann er nicht wissen: Die eigene Anmeldung der Anwendung bleibt nötig.

**Was es nicht gibt.** Der Eingang verlangt eine Anmeldung nur vor Namen, die sie
fordern, über den Systemdienst Benutzer und Anmeldung; er filtert keine
Anfragen (keine Web Application Firewall) und begrenzt nicht, wie oft eine Adresse fragen
darf. Die eigenen Metriken von Caddy sind aus: Sie führen Zähler je Schreibweise des
angefragten Namens, mit denen ein Fremder den Speicher füllen könnte. OpsTend zählt
Anfragen stattdessen aus dem Zugriffslog.

**OpsTend selbst unter einem öffentlichen Namen.** Die Web-App von OpsTend lässt sich
wie jeder Port eines Hosts veröffentlichen (Ziel: der Controller, Port 8443, das Ziel
spricht HTTPS). Port 8443 gilt als Verwaltungsport, die Anmeldung davor ist deshalb
voreingestellt. Ist die Anmeldung von OpsTend auf denselben Anmeldedienst eingestellt
(*Anmelden mit deinem Identitätsanbieter*, mit der Rücksprungadresse des öffentlichen
Namens), trägt die Anmeldung am Eingang weiter: Die Schaltfläche meldet an, ohne noch
einmal zu fragen. Lokale Konten funktionieren hinter dem Eingang und unter der eigenen
Adresse des Controllers weiter. OpsTend sieht in `Host` den öffentlichen Namen, auch wenn
das Ziel HTTPS spricht, und übernimmt die Adresse der Person aus `X-Forwarded-For` nur bei
Anfragen von der Tunneladresse eines Eingangs, damit Sperren nach Fehlversuchen und das
Protokoll die Person nennen und nicht den Eingang.

## Geheimnisse

OpenBao hält die Geheimnisse von Anwendungen und Diensten; OpsTend behält nur seine
eigenen Zugangsdaten fest eingebaut. Siehe [Geheimnisse und OpenBao](geheimnisse.md).

Ein Geheimnis, das OpsTend für eine Anwendung erzeugt hat (zum Beispiel das Passwort
ihrer eigenen Seite), wird nur einem Administrator gezeigt, der in der Web-App angemeldet
ist, nie mit einem API-Token, eines nach dem anderen unter **Erzeugte Geheimnisse** auf
der Seite der Anwendung. Jedes Mal wird im Audit-Log aufgezeichnet
(`workload.secret.reveal`), und die Antwort wird nicht zwischengespeichert.

Geheimnisse liegen in Dateien unter `/etc/opstend/secrets` (0600, Besitzer `opstend`)
oder in systemd-Credentials. Sie werden nie im replizierten Zustand, in Aufträgen, Logs
oder Zorecs Kontext gespeichert. Beitritts-Tokens sind die Ausnahme: Das einmalige
Geheimnis wird repliziert, damit jeder Voter den Nachweis prüfen kann; es läuft nach
30 Minuten ab und wird bei der Nutzung gelöscht.
Ein Token, das ein Auftrag für seine eigene neue virtuelle Maschine erstellt, gilt auch nicht
mehr, sobald dieser Auftrag endet; so kann eine Maschine, die niemand fertigstellt, nicht später
beitreten. Tokens, die ein Mensch erstellt, hängen an keinem Auftrag, ebenso wenig die eines
Leaders mit einer früheren Version.

### Gelöschte Werte

Ein Wert, den OpsTend löscht (ein Schlüssel oder Token, der auf einen Auftrag gewartet hat, ein
Geheimnis), wird in seinen Datenbankdateien beim Löschen überschrieben. Das replizierte
Protokoll trägt ihn noch, bis es verdichtet wird: nach 1000 Änderungen und in jedem Fall
innerhalb eines Tages. Danach werden die Vorschreibprotokolle geleert. Dateien aus einer
älteren Fassung werden einmal neu geschrieben, sobald die Festplatte Platz für die doppelte
Größe hat.

Darüber hinaus bleibt: Kopien des Stands von OpsTend, die vor dem Löschen entstanden
(verschlüsselt, sieben auf jedem Knoten und eine außerhalb), Backups oder Schnappschüsse der
Festplatte oder virtuellen Maschine und was die Festplatte selbst von überschriebenen Blöcken
behält (bei SSDs üblich). Wenn ein gelöschter Wert abgeflossen sein kann, ändere ihn.

## Den Datenschlüssel ersetzen

Gespeicherte Geheimnisse sind mit einem **Datenschlüssel** verschlüsselt, den jeder
Knoten hält, der die Daten des Clusters aufbewahrt. Ersetze ihn unter **Einstellungen →
OpsTend-Backup** (das braucht dein Passwort; API-Tokens können das nicht), zum Beispiel
nachdem du einen Rechner entfernt hast, dem du nicht mehr vertraust.

1. Der Leader erzeugt den neuen Schlüssel. Jeder Knoten, der die Daten aufbewahrt, holt
   ihn, verschlüsselt für sein eigenes Zertifikat; verwaltete Rechner bekommen nie einen.
2. Sobald jeder erreichbare Controller ihn hat, und mindestens eine Mehrheit, werden alle
   Geheimnisse neu verschlüsselt, und der aktuelle Schlüssel wechselt, in einem Schritt.
   Ein Geheimnis, das genau in diesem Moment gespeichert wird, wird nicht überschrieben;
   es folgt gleich danach.
3. Ab dann wird nichts mehr angenommen, was mit einem früheren Schlüssel verschlüsselt
   ist. Jeder Knoten entfernt den alten Schlüssel, sobald nichts in seiner Kopie ihn mehr
   braucht. Ein Knoten, der weg war, holt den neuen Schlüssel, wenn er zurückkommt.

Deine Anwendungen laufen weiter; nichts muss neu gestartet werden. Eine neue [Kopie des
Stands von OpsTend](wiederherstellung.md) wird sofort erstellt. Ältere Kopien öffnen sich
weiter mit dem Wiederherstellungscode und enthalten den alten Schlüssel.

**Was das nicht tut:** Es macht ein Passwort, das jemand schon gelesen haben könnte, zum
Beispiel von einer gestohlenen Festplatte, nicht wieder geheim. Ändere diese Passwörter
selbst.

## Grenzen der Automatisierung

Störende Arbeit wartet auf das Wartungsfenster, außer ein bekannt ausgenutztes Problem
ist von außen erreichbar. Wann Sicherheitsupdates installiert werden (sofort, nachweislich
ausgenutzte sofort oder alle im Fenster, mit einer Schwelle nach Schweregrad oder EPSS,
wenn du willst), ist eine eigene Einstellung
([Betrieb](betrieb.md#wann-sicherheitsupdates-installiert-werden)). Jedes Ziel hat ein Budget für Wiederholungen und eine
Abkühlzeit; sind sie aufgebraucht, hält OpsTend an und fragt. Der Notschalter pausiert
alle automatischen Änderungen.

Aufträge, die die Regeln freigegeben haben und die noch warten, werden nach den Regeln
beurteilt, wie sie beim Start gelten würden: Der Notschalter hält sie an, eine Kategorie,
die nicht mehr automatisch ist, fragt dich, und ein verschobenes Wartungsfenster
verschiebt sie. Was du selbst freigegeben hast, läuft wie freigegeben.

## OpsTends eigenes Backup und die Wiederherstellung

Kopien des Stands von OpsTend enthalten alles, was nötig ist, um die Flotte zu
beherrschen; deshalb gibt es sie nur verschlüsselt. Nur der Wiederherstellungscode öffnet
sie; der Cluster bewahrt die öffentliche Hälfte seines Schlüsselpaars auf. Einen Code zu
erzeugen braucht das Passwort des Administrators, und API-Tokens können keinen erzeugen
und keine Kopie herunterladen. Wiederherstellen braucht root auf einem Knoten.

Nach einer Wiederherstellung werden Nachrichten von davor abgewiesen; ein aufgegebener
Controller kann den Cluster also nicht zurücknehmen (siehe
[Wiederherstellung nach einem Ausfall](wiederherstellung.md)). Ein Knoten, der eine
neuere Geschichte erhält, übernimmt sie nur von einem Controller, den er kennt. Auf dem
Cluster-Port darf ein Knoten nur unter seinem eigenen Namen um Stimmen bitten oder Daten
senden.

## Melden

Bitte melde Schwachstellen vertraulich über die GitHub Security Advisories von
`grethel-labs/opstend`.

## Zertifikate im Cluster und Rechner entfernen

Knoten sprechen miteinander nur über TLS 1.3 mit Zertifikaten der eigenen CA des
Clusters. Jede Anfrage wird außerdem gegen das Zertifikat geprüft, das auf dieser
Verbindung vorgelegt wurde:

- Ein Knoten berichtet nur über sich selbst.
- Ein Knoten an einem anderen Standort **ohne Stimme** (meist der am meisten ausgesetzte
  Rechner) kann anderen nichts befehlen: keine Befehle, Konsolen, Updates,
  hineingeschobenen Daten oder Konsens-Verkehr.
- Zertifikate entfernter Knoten werden abgewiesen, auch solange sie noch gültig sind.

Zertifikate von Knoten gelten 90 Tage. Jeder Knoten erneuert sein eigenes, mit demselben
Schlüssel, 30 bis 40 Tage vor dem Ende, ohne Neustart. Den Schlüssel der CA halten die
stimmberechtigten Knoten; der Verlust oder das Entfernen des ersten Knotens hält neue
Zertifikate also nicht auf. Konnte ein Knoten nicht rechtzeitig erneuern, fragt
**Betrieb** 14 Tage vor dem Ende nach dir.

**Einen Rechner entfernen** (Cluster und Rollen → Entfernen) ist ein Auftrag. Die
Vorschau nennt, was im Weg steht (Anwendungen, die noch auf einem gesunden Rechner
laufen, der VPN-Dienst, zu wenige verbleibende Voter), und was verloren geht. Die
Freigabe weist ab dann das Zertifikat des Rechners ab und vergisst seine Anwendungen,
Backups und Bestandsdaten.

Was er schon hatte, behält er. Ein **verwalteter** Rechner hatte keine Kopie der Daten des
Clusters und keinen Schlüssel. Ein **Controller oder Mitglied** hatte beides: Wurde er
gestohlen oder wurde eingebrochen, [ersetze den Datenschlüssel](#den-datenschlussel-ersetzen)
**und** ändere die Passwörter, Tokens und Schlüssel, die du in OpsTend gespeichert hast.

### Bekannte Grenze: Jedes Mitglied darf Daten des Clusters schreiben

Jedes aktuelle Mitglied, auch ein Knoten ohne Stimme, darf Schreibvorgänge an den Leader
weiterleiten, weil man über seine Web-App arbeiten kann. Ein Rechner, in den eingebrochen
wurde, könnte das nutzen, um Daten des Clusters zu ändern, und dazu gehören Aufträge.
Behandle jeden Knoten als vertrauenswürdige Infrastruktur, und entferne einen sofort, wenn
du ihm misstraust.

## Schlüsselaustausch und Quantencomputer

Wer heute verschlüsselten Verkehr aufzeichnet, könnte ihn später mit einem
Quantencomputer öffnen. Das verwendet jede Verbindung von OpsTend:

| Verbindung | Schlüsselaustausch |
| --- | --- |
| Knoten ↔ Knoten (Cluster-Port, gegenseitiges TLS 1.3) | `X25519MLKEM768`, X25519 kombiniert mit ML-KEM-768. Wo das Python des Knotens TLS-Gruppen wählen kann (ab 3.15), nimmt der Cluster-Port nichts anderes an, solange jeder Knoten diese Gruppe kann; solange einer sie nicht kann (ein Knoten einer früheren Version während eines Updates oder einer mit älterem OpenSSL), nehmen die anderen auch klassische Gruppen an, damit er erreichbar bleibt. Mit einem älteren Python stellt OpenSSL 3.5 diese Gruppe an die erste Stelle, sodass sich die Knoten darauf einigen; ein Client, der nur klassische Gruppen anbietet, wird aber nicht abgewiesen. `cluster.post_quantum: preferred` nimmt auch klassische Gruppen an, für einen Knoten, dessen OpenSSL die hybride Gruppe nicht kennt |
| Browser und andere Clients ↔ Web-Port | `X25519MLKEM768` zuerst; X25519 und die NIST-Kurven werden weiter angenommen, damit ältere Clients funktionieren. Clients, die nur TLS 1.2 sprechen, bekommen eine klassische Gruppe |
| Schlüssel, die ein Knoten bekommt (der Datenschlüssel beim Beitritt, Datenschlüssel und der CA-Schlüssel über den Cluster-Port) | ECDH P-256 und ML-KEM-768 zusammen: Beide gemeinsamen Geheimnisse gehen in ein HKDF-SHA256, wie bei X-Wing. Ein Knoten einer früheren Version bietet keinen ML-KEM-Schlüssel an und bekommt ECDH P-256 allein |
| WireGuard zwischen dem VPN-Hub und OpsTends Knoten an anderen Standorten | Curve25519 und ein zufälliger Preshared Key für jedes Paar, verschlüsselt im Cluster abgelegt, jeden Tag ersetzt und nachdem ein Knoten entfernt wurde. Bestehende Tunnel bekommen ihn von selbst, sobald jeder Knoten eine Version hat, die ihn behält. Ein VPN, das du selbst betreibst, verwendet, was in seiner Konfiguration steht |
| SSH zu Hosts | Die Wahl von OpenSSH, bei aktuellen Versionen `mlkem768x25519-sha256` |

Nicht abgedeckt: die Signaturen von Zertifikaten (ECDSA, Ed25519), Web Push (P-256,
von seinem Standard festgelegt) und die Verschlüsselung von OpsTends eigenen
Zustandskopien.

Ein Knoten in einer virtuellen Maschine auf libvirt wird über einen Port seines Servers
erreicht (47500 bis 47599). Dieser Port lässt nur die Adressen der Knoten der Flotte durch,
und wer anruft, entscheidet der Cluster-Port weiterhin allein am Client-Zertifikat. Die
Adressliste stammt aus dem, was die Flotte über ihre Knoten weiß, nie aus dem, was der Knoten
in der Maschine über sich selbst sagt. Der Server richtet die neue Maschine ein: Er bekommt
den einmaligen Einrichtungsschlüssel und das einmalige Beitrittstoken über die
Standardeingabe. Neue Macht gibt ihm das nicht, denn die Platten seiner Maschinen kann ein
Server ohnehin lesen. Ist ein Knoten mit einem Namen eingetragen, kommen auch die letzten
Adressen dieses Namens durch (bis zu 8); es entscheidet weiterhin das Zertifikat.

## Was die Abkapselung nicht abdeckt

- **VMs und Container, die du selbst** in Proxmox oder libvirt anlegst, nutzen deine
  Netze so, wie du sie eingerichtet hast; OpsTend kapselt sie nicht ab.
- Eine Anwendung, die **ins lokale Netz darf**, kann deine Geräte erreichen; erlaube das
  nur, wo es nötig ist. Andere Geräte in diesem Netz sehen sie als ihren Host.
- Eine **Schwachstelle im Kernel**, die aus einem Container ausbricht, bricht auch diese
  Grenze. Halte Hosts gepatcht; führe Software, der du gar nicht vertraust, in einer VM
  aus.
- Geräte, die du in einen Container durchreichst (GPU, USB), werden mit ihm geteilt.

## Kopien von Containern

Podmans eigenes `container clone` nimmt den Schutz nicht mit: Mit Podman 5.7 beobachtet, hat
die Kopie eines Containers mit eigenem Benutzer-Namensraum, abgelegten Capabilities und
no-new-privileges keines der drei, root darin ist also root auf dem Host. Der Agent lehnt es
ab. Auf einem Linux-Host legt OpsTend die Kopie neu aus dem Befehl an, mit dem das Original
entstand, unter dem neuen Namen und mit den Netzen und der Neustart-Regel, die das Original
jetzt hat; Volumes werden geteilt und mit der ID-Zuordnung des Originals eingehängt, sodass
auf der Platte kein Besitzer wechselt.
Der Agent prüft sie wie jeden neuen Container: Ohne den Schutz wird sie abgelehnt, egal wer
das Original angelegt hat. Das gilt für Volumes, die mit `--volume` und mit `--mount` angegeben wurden; der Besitzerwechsel
(`U`) des Originals bleibt weg. Ein Volume mit eigener Benutzerzuordnung (`idmap`) oder eines,
das Einhängungen weitergibt (`shared`, `slave`), verhindert die Kopie, und der Auftrag sagt das.
`.Config.Env` des Containers wird nicht gelesen. Mit `--env`
übergebene Werte sind Teil des Befehls: Sie gehen an die Kopie weiter und werden aus
Fehlermeldungen entfernt.

Eine Kopie, die eine frühere Version mit `container clone` angelegt hat, wird gefunden und kann neu
angelegt werden. Solange ihr Original steht, bekommt sie dessen ID-Zuordnung. Gibt es das Original
nicht mehr, bekommt sie einen eigenen Bereich: Alle Kopien an denselben Volumes werden zusammen neu
angelegt, ihre Dateien (die als Benutzer des Hosts geschriebenen und die des Bereichs des Originals)
gehen an dieselben Benutzer des neuen Bereichs, und set-user-ID-Bits von als root geschriebenen
Dateien fallen weg. Alle neuen Container entstehen, bevor sich auf der Platte etwas ändert; solange
keiner von ihnen gestartet ist, stellt ein Fehler Container und Besitzer wieder her. Der Auftrag
nennt die Befehle, mit denen du die Volumes vorher sicherst. Eine Kopie, die Ordner oder das Netz des
Hosts erreicht, ihre Daten mit einem Container teilt, den OpsTend nicht angelegt hat, oder Dateien
hat, deren Bereich nichts verrät, kann nur entfernt werden; ihre Volumes bleiben.
Podman 4 kann den Bereich des Originals nicht relativ zum eigenen der Kopie angeben. Mit Podman 4.3
bis 4.9 schreibt OpsTend beide aus: Es fragt Podman, welchen Bereich es vergeben würde, legt die Kopie
mit diesem Bereich an und prüft vor ihrem ersten Start, dass kein anderer Container ihn hat. Die
Kopie ist so getrennt wie jede andere. Dasselbe gilt beim Kopieren. Vor Podman 4.3 lässt sich nur
eine einzelne Kopie neu anlegen. Podman 4 kann auch nicht nachträglich ändern, ob ein Container mit
dem Rechner startet: Dort werden die gestoppten Container mit denselben Volumes neu angelegt; wird eine
Anwendung umgezogen und lässt sich am alten Ort der Start nicht verhindern, geht der Umzug zurück.

## SSH nur mit Schlüsseln

Die Härtungsprüfung meldet einen Host, der Passwörter über SSH annimmt. Der Befund bietet
einen Auftrag an, der `/etc/ssh/sshd_config.d/01-opstend-ssh.conf` schreibt
(`PasswordAuthentication no`, `KbdInteractiveAuthentication no`); die Datei sortiert vor der
von cloud-init, und in OpenSSH gewinnt der erste Wert. Geschrieben wird nur, wenn sich in den
letzten 90 Tagen jemand, der noch ein Konto hat, mit einem Schlüssel angemeldet hat;
`sshd -t` und die wirksamen Einstellungen werden vor dem Neuladen geprüft, und bei einem
Fehler kommt der alte Stand zurück. Für einen Host, den das Internet erreicht, bietet
OpsTend den Auftrag von selbst an; ihn abzulehnen behält die Passwörter. Ohne genehmigten
Auftrag ändert sich nichts. Um Passwörter wieder zu erlauben, lösche die Datei und lade SSH
neu.

Aufträge, die einen Sicherheitsbefund beheben, haben eine eigene Regel, **Sicherheitsbefunde
beheben** unter **Einstellungen → Automatisierung**, getrennt von Netzwerkänderungen. Ein
Auftrag, den du aus einem Befund startest, wartet immer auf deine Freigabe. Mit **Nur melden**
bietet OpsTend auch keinen von selbst an. Bis du diese Regel setzt, folgt sie der für
Netzwerkänderungen.

Ist ein Verzeichnis verbunden, meldet die Prüfung auch die FreeIPA-Regel `allow_all` (jedes
Konto auf jedem Host). OpsTend ändert die Regeln des Verzeichnisses nicht.
