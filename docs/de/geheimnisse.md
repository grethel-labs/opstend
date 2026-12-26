# Geheimnisse und OpenBao

[English](../secrets.md) · **Deutsch** · [Français](../fr/secrets.md) · [Italiano](../it/segreti.md) · [Español](../es/secretos.md)

**OpenBao hält die Geheimnisse von Anwendungen und Diensten. OpsTend behält nur seine
eigenen Zugangsdaten fest eingebaut: was es braucht, um Menschen anzumelden, Hosts zu
erreichen und zu ändern, zu benachrichtigen, Sicherungen wiederherzustellen und OpenBao zu öffnen oder
wiederherzustellen.** Es gibt einen Ort für Geheimnisse, und um OpenBao zu reparieren
oder wiederherzustellen, braucht es nie OpenBao. **Einstellungen → Geheimnisse.**

OpenBao betreibt OpsTend als Systemdienst, oder es ist dein eigenes OpenBao oder
HashiCorp Vault. Geheimnisse stehen nie in Aufträgen, Logs, Zorecs Kontext oder Antworten
der API.

## Was wo liegt

| Geheimnis | Wo | Warum |
| --- | --- | --- |
| Passwörter und Schlüssel von Anwendungen (erzeugt oder eingegeben) | OpenBao, `opstend/apps/<application>/` | die Geheimnisse von Anwendungen |
| Schlüssel von KI-Anbietern, des Modell-Dienstes, den OpsTend betreibt, des Dienstes für Schwachstellendaten | OpenBao, `opstend/services/…` | die Geheimnisse von Diensten; nur OpsTend liest sie |
| OpsTends Weg zu OpenBao (AppRole), die Unseal-Schlüssel im automatischen Modus, OpenBaos eigener TLS-Schlüssel | eingebaut | OpenBao öffnen und reparieren |
| Zugangsdaten und Repository-Passwort des Speichers außerhalb der Flotte | eingebaut | OpenBao aus seiner Sicherung außerhalb der Flotte wiederherstellen |
| Passwörter der Sicherungs-Repositorys von Anwendungen, OpenBaos eingeschlossen | eingebaut | eine Anwendung oder OpenBao aus ihrer Sicherung wiederherstellen, ohne OpenBao |
| Proxmox-Tokens, der Schlüssel des VPN-Hubs, Zugangsdaten von Netzwerkquellen | eingebaut | Hosts erreichen und ändern |
| Tokens für Benachrichtigungen, der Schlüssel der Freigabe-Links, der Web-Push-Schlüssel | eingebaut | Menschen sagen, dass OpenBao ausgefallen ist, und sie die Reparatur freigeben lassen |
| Das Client-Geheimnis des Anmeldedienstes, zweite Faktoren | eingebaut | Menschen können sich anmelden |

Der eingebaute Teil ist mit dem Datenschlüssel des Clusters (AES-256-GCM) im replizierten
Zustand verschlüsselt ([Datenschlüssel ersetzen](sicherheit.md#den-datenschlussel-ersetzen)).
Die Seite zeigt ihn unter **OpsTends eigene Zugangsdaten**, mit Anzahlen, nie mit Werten.

## Was jede Anwendung hält

`GET /api/workloads/{id}/config` listet alles, was eine Anwendung bekommt: ihre
Einstellungen, ihre Secrets (eingegeben, erzeugt, zusammengesetzt), die an Zugangsdaten
eines Abos gebundenen Einstellungen und die Dienste, die sie nutzt, jeweils mit Herkunft,
Ziel (Variable, Datei, Aktion) und den letzten Änderungen. Der Wert eines Secrets ist nie
Teil der Antwort; `set` sagt, ob einer vorhanden ist. `openbao.state` ist `ready`,
`sealed`, `down` oder `none`, solange die Flotte ihre Secrets eingebaut hält. Betrachter
dürfen es lesen.

`GET /api/secrets/applications` (Administratoren) gibt eine Zeile pro Anwendung:
Anzahlen, den Pfad in OpenBao und ihren Zustand: `needs_you` (ein nötiger Wert fehlt
oder eine neuere Adapter-Version braucht einen), `waits` (OpenBao ist versiegelt oder
nicht erreichbar und sie hält Secrets) oder `complete`; die, die einen Menschen
brauchen, zuerst.

`GET /api/workloads/{id}/config/export` (Operatoren) gibt die einfachen Einstellungen als
Datei; jedes Secret und jeder Wert eines Abos wird nur in `left_out` genannt. An
`POST /api/workloads/{id}/settings` zurückgegeben ändert sie nur, was abweicht.

**Aus einer Sandbox übernommen.** Wird eine Sandbox in Betrieb genommen, legt OpsTend
ihre Secrets unter der Anwendung ab (`apps/<application>/`), damit deren Maschine sie
lesen darf. Das geschieht kurz nach der gelungenen Übernahme; Werte und IDs bleiben, und
nichts startet neu. Scheitert die Übernahme, bleiben sie, wo sie sind. Der alte Ort wird
einige Minuten später gelöscht; OpsTend merkt ihn sich und holt einen Wert herüber, wenn
OpenBao aus einer Sicherung von davor wiederhergestellt wird. Solange ein Knoten noch
nicht aktualisiert ist, wird nichts umgelegt.

## Ein neues OpsTend

Gleich nachdem das erste Konto angelegt ist, richtet OpsTend OpenBao selbst ein - du
musst nichts tun. Der Einrichtungsbildschirm sagt das; wer schon ein OpenBao oder Vault
hat, kreuzt **Stattdessen mein eigenes OpenBao oder Vault nutzen** an, und es wird nichts
installiert.

Der Auftrag dafür ist mit dieser Wahl des ersten Kontos freigegeben, läuft also auch,
wenn die Richtlinie bei Bereitstellungen einen Menschen entscheiden lässt, und steht bei
den Aufträgen:

1. OpenBao startet auf einem passenden Host, ausgewählt wie jeder Systemdienst: mit
   Platz dafür, sein Knoten gesund und volles Mitglied, zu Hause vor einem anderen
   Standort, der Rechner eines Controllers vor anderen. Jeder Linux-Host der Flotte kann
   es betreiben; Podman wird mit der ersten Anwendung eingerichtet.
2. OpenBao bekommt ein eigenes Zertifikat - nicht eines der Zertifizierungsstelle des
   Clusters, damit sich sein Container nie als Knoten ausgeben kann. OpsTend vertraut
   genau diesem Zertifikat, deshalb funktioniert OpenBao weiter, wenn es an eine andere
   Adresse umzieht.
3. OpsTend richtet es ein (Raft-Speicher, ein KV-Version-2-Mount `opstend`, eine AppRole
   für sich selbst), gibt das Root-Token auf und behält den Unseal-Schlüssel in seinen
   Zugangsdaten.

OpenBao ist eine Anwendung wie jede andere: gekapselt, jede Nacht auf einen anderen Host
gesichert und, mit Speicher außerhalb der Flotte, auch dorthin. Ist sein Host weg,
startet OpsTend es selbst aus seiner Sicherung auf einem anderen Host.

Bis es bereit ist, sagt das Installieren einer Anwendung, die ein Geheimnis braucht, dass
OpenBao gerade eingerichtet wird. Kann kein Host es betreiben, sagen **Systemdienste** und
**Einstellungen → Geheimnisse**, warum. Schlägt das Einrichten fehl, versucht OpsTend es
nach 10 und dann nach 30 Minuten selbst erneut. Nach dem dritten Fehlschlag hört es auf:
Eine Störung unter **Betrieb** nennt den fehlgeschlagenen Schritt und den letzten Fehler,
und ein Auftrag wartet auf dich; gibst du ihn frei, wird es erneut versucht. Ein Proxmox VE
ohne Abonnement wird erkannt: OpsTend schlägt als Auftrag mit Vorschau vor, auf das
No-Subscription-Repository von Proxmox umzustellen, nie stillschweigend.

## Eine aktualisierte Flotte

Eine Flotte, die von einer Version aktualisiert wurde, die die Geheimnisse von
Anwendungen im eingebauten Speicher hielt, arbeitet genau wie vorher weiter. Nach dem
Update bietet OpsTend einen Auftrag an, als Entscheidung für dich: OpenBao betreiben und
die Geheimnisse hineinverschieben. Seine Vorschau nennt den Host und wie viele
Geheimnisse umziehen.

- Jeder Wert wird in OpenBao geschrieben und **zurückgelesen**, bevor sich in OpsTends
  Speicher etwas ändert; erst dann ziehen alle Geheimnisse zusammen um.
- Schlägt ein Schritt fehl, löscht OpsTend, was es geschrieben hat, und der Speicher
  bleibt, wie er war: nichts geht verloren, und die Flotte arbeitet weiter.
- Die Prüfung des Auftrags bestätigt, dass jedes Geheimnis in OpenBao liegt; schlägt ein
  späterer Schritt fehl, wird der Umzug zurückgenommen.
- Während OpsTend Knoten für Knoten aktualisiert wird, zieht nichts um: Das Angebot
  wartet, bis jeder Knoten, der die Daten des Clusters hält, die neue Version hat, denn
  eine ältere würde die Geheimnisse in OpenBao nicht lesen. Bis dahin bleiben die
  Geheimnisse, wo jeder Knoten sie liest, und Einstellungen, Geheimnisse nennt die
  Knoten, die noch zu aktualisieren sind.

Lehnst du ab, bleibt das Angebot unter **Einstellungen → Geheimnisse** (**OpenBao
betreiben** oder **Eigenes OpenBao oder Vault nutzen**). Eine Flotte, die OpenBao schon
nutzte, bekommt einen kleineren Auftrag für das, was noch eingebaut lag (Schlüssel von
KI-Anbietern und des Dienstes für Schwachstellendaten).

## Wenn OpenBao ausfällt

- **Verwaltung und Reparatur funktionieren weiter**: Anmeldung, Hosts, Netzwerk,
  Benachrichtigungen und Aufträge nutzen nur OpsTends eigene Zugangsdaten.
- **Laufende Anwendungen laufen weiter.**
- Wer eine Anwendung, die ein Geheimnis braucht, starten, umziehen, aktualisieren oder
  ändern will, **wartet** bis zu 15 Minuten auf OpenBao und sagt im Auftrag, warum;
  danach hört er auf, ohne etwas zu ändern.
- OpsTend meldet eine Störung und repariert OpenBao: Es startet den Container neu; ist
  der Host weg, startet es OpenBao aus seiner neuesten Sicherung auf einem anderen Host
  und erreicht es unter der neuen Adresse. Bei deinem eigenen OpenBao oder Vault bittet
  die Störung dich, nachzusehen.
- **Eine Anwendung stoppen und wieder starten** braucht kein OpenBao, solange ihre
  Container auf ihrem Host sind: Ihre Geheimnisse liegen schon dort. Ein Stopp hält auch
  über einen Neustart der Maschine.
- Hat ein Mensch OpenBao in OpsTend gestoppt, bleibt es gestoppt: Die Störung sagt das,
  und ein Mensch startet es wieder.

## Entsiegeln

OpenBao ist nach jedem Neustart versiegelt. Du wählst, wer es öffnet:

- **OpsTend, von selbst** (Voreinstellung). Bequem. Wer einen Controller von OpsTend
  übernimmt, kann dann auch OpenBao öffnen.
- **Ein Mensch.** Sicherer. Du bekommst die Unseal-Schlüssel **einmal** (zum Beispiel 2
  von 3 nötig) – bewahre sie getrennt auf. Nach einem Neustart erscheint OpenBao unter
  *Braucht dich*, dein Handy erfährt davon, und unter **Einstellungen → Geheimnisse**
  fügst du die Schlüssel nacheinander ein, mit sichtbarem Fortschritt und den
  Anwendungen, die warten. OpsTend reicht jeden Schlüssel weiter und behält nichts davon.

Du kannst später wechseln: in den manuellen Modus (du bekommst die Schlüssel einmal,
OpsTend löscht seine Kopie) oder zurück in den automatischen (du gibst die Schlüssel).

## Zugriff je Knoten

Jeder Knoten meldet sich mit seinem eigenen Cluster-Zertifikat bei OpenBao an (die
Zertifikat-Methode von OpenBao, an die ID des Knotens gebunden) und bekommt eine eigene
Richtlinie:

- **von selbst** darf ein Knoten die Geheimnisse der Anwendungen auf seinem Rechner
  lesen; zieht eine Anwendung um, zieht der Zugriff auf ihre Geheimnisse mit. Ein Knoten,
  der gleich eine Anwendung startet – das Ziel eines Umzugs oder einer Wiederherstellung,
  eine Sandbox –, darf ihre Geheimnisse ab dem Beginn des Schritts seines Auftrags lesen
  und nicht mehr, sobald der Schritt vorbei ist, es sei denn, die Anwendung ist dort
  geblieben;
- **mehr** gibt ein Mensch unter **Einstellungen → Geheimnisse → Zugriff je Knoten**
  frei: einen Bereich (`apps/<application>/` oder einen eigenen unter `opstend/`), zum
  Lesen oder zum Lesen und Ändern, mit einem Grund. Knoten an einem anderen Standort
  sind markiert; wer einen übernimmt, kann lesen, was ihm freigegeben wurde;
- eine Freigabe zu entziehen wirkt sofort. Was der Knoten vorher gelesen hat, kann noch
  auf ihm liegen – ändere diese Geheimnisse, wenn das wichtig ist;
- die Geheimnisse von Diensten (`services/`) liest nur OpsTend. Die Seite lehnt eine Freigabe dieses Bereichs (und von `subscriptions/`) mit einem Satz zum Grund ab; eine früher gespeicherte steht dort als *nicht mehr gegeben*, verlässt beim nächsten Abgleich die Richtlinie des Knotens und bleibt, bis ein Mensch sie entzieht.
- Zugangsdaten von Abos (`subscriptions/`) und die Anmeldung von OpsTends Konto in
  Vaultwarden (`services/password-manager`) bekommt kein Knoten, auch nicht durch die
  Freigabe eines größeren Bereichs: nur OpsTend liest sie.

Wird eine Anwendung auf einem Knoten aufgebaut, **liest dieser Knoten ihre Geheimnisse
selbst**; der führende Knoten prüft nur, dass sie da sind (an ihren Metadaten), und sieht
die Werte nie. Ein Knoten, der OpenBao gar nicht erreicht – an einem anderen Standort,
hinter der Firewall des VPN –, bekommt den Wert wie bisher vom führenden Knoten
weitergereicht; ein Knoten, den OpenBao *ablehnt*, nie. OpenBao schreibt jeden Zugriff
in sein Audit-Log (`/openbao/data/audit.log` in seinem Volume, Werte gehasht).

Für dein eigenes OpenBao braucht OpsTends AppRole zusätzlich:

```hcl
path "sys/auth"                       { capabilities = ["read"] }
path "auth/cert/certs/opstend-node-*" { capabilities = ["create", "read", "update", "delete"] }
path "auth/cert/certs"                { capabilities = ["list"] }
path "sys/policies/acl/opstend-node-*" { capabilities = ["create", "read", "update", "delete"] }
path "sys/policies/acl"               { capabilities = ["list"] }
```

und die Zertifikat-Anmeldung unter `cert/` eingeschaltet. Ohne sie sagen es die
Einstellungen, und der führende Knoten reicht die Geheimnisse weiter.

## Anwendungen außerhalb von OpsTend

Ein Dienst, der anderswo läuft - etwa der Workstation-Dienst auf einem Proxmox-Host -,
kann seine Geheimnisse mit einer eigenen AppRole aus dem OpenBao von OpsTend lesen.
**Einstellungen → Geheimnisse → Zugang für Anwendungen außerhalb von OpsTend**:

- **Zugang anlegen**: ein Name (`workstation`) und was er lesen darf, jeweils unterhalb
  von `apps/<name>/`. OpsTend prüft jeden Pfad im Code und schreibt Policy und AppRole
  `opstend-app-<name>`: lesen und auflisten unterhalb dieser Präfixe, sonst nichts, nie
  schreiben. Tokens gelten 15 Minuten, höchstens eine Stunde; die Secret-ID 365 Tage,
  wenn du nichts anderes wählst (0: unbegrenzt), mit so vielen Anmeldungen, wie du
  erlaubst, und auf Wunsch nur aus bestimmten Netzen.
- **Role-ID und Secret-ID werden einmal angezeigt.** OpsTend behält keine davon; das
  Audit-Log nennt nur den Zugang und was getan wurde. **Neue Secret-ID** gibt eine
  weitere aus und beendet die früheren (oder lässt sie für eine Übergabe gelten); die
  Seite warnt 30 Tage, bevor eine abläuft. **Entfernen** beendet den Zugang sofort;
  seine Werte bleiben.
- **Werte**: ein Eintrag unterhalb von `apps/<name>/` mit einem Feld, zum Beispiel
  `ws-main/anna` mit dem Feld `password`. OpsTend erzeugt einen starken Wert (32
  Buchstaben und Ziffern, einmal angezeigt), oder du gibst einen ein. Werte stehen nach
  Pfad und Feld in der Liste, nie mit Wert; **Aufdecken** zeigt einen in der Web-App
  und wird festgehalten.
- Der Name einer Anwendung, die OpsTend betreibt, ist nicht möglich, und umgekehrt:
  beide würden `apps/<name>/` teilen.

Ein OpenBao, das vor dieser Funktion eingerichtet wurde, braucht **einmal mehr Rechte
für OpsTend**: Die Seite sagt es. OpenBao 2.5.3 und neuer erzeugt ein Root-Token ohne
Anmeldung (generate-root) nur dort, wo es ausdrücklich erlaubt ist. Darum bringt Version
1.1.0 des Adapters von OpenBao einen **lokalen Socket** im Datenvolume von OpenBao mit: Er
gehört dem eigenen Benutzer von OpenBao (Modus 0600), nur root auf dem Host von OpenBao
erreicht ihn, und nur dort ist generate-root erlaubt. Der Netzwerk-Listener lehnt es
weiter ab.

1. **Aktualisiere OpenBao** auf dieser Seite auf diese Adapterversion (Versionen, ein
   gewöhnliches Adapter-Update mit Backup und Probelauf auf einer Kopie). OpenBao startet
   dabei einmal neu und ist danach versiegelt: Im automatischen Modus entsiegelt OpsTend
   es; im manuellen Modus entsiegelst du es unter Einstellungen → Geheimnisse. Eine neue
   Installation hat den Socket von Anfang an.
2. **Gib OpsTend die Rechte**: Der Host-Agent von OpsTend auf dem Host von OpenBao
   (`opstend openbao-rights`, root) erzeugt über den Socket mit den
   Entsiegelungsschlüsseln ein einmaliges Root-Token (im automatischen Modus mit denen,
   die OpsTend aufbewahrt; im manuellen Modus gibst du sie ein), schreibt die eigene
   Policy von OpsTend, wie sie in diese Version eingebaut ist - nichts anderes, und die
   Anfrage kann keinen anderen Text nennen -, liest sie zurück und widerruft das Token
   sofort, auch wenn ein Schritt fehlschlägt. Das Token verlässt den Agenten nie; von den
   Schlüsseln und dem Token wird nichts aufbewahrt.

Für dein eigenes OpenBao oder Vault ergänze in der Policy von OpsTend:

```hcl
path "sys/policies/acl/opstend-app-*"  { capabilities = ["create", "read", "update", "delete"] }
path "auth/approle/role/opstend-app-*" { capabilities = ["create", "read", "update", "delete", "list"] }
path "auth/approle/role"               { capabilities = ["list"] }
```

## Dein eigenes OpenBao oder Vault

Gewählt auf dem Einrichtungsbildschirm oder unter **Einstellungen → Geheimnisse**, bevor
OpenBao in Gebrauch ist: die Adresse, das CA-Zertifikat, wenn es kein öffentliches ist,
und eine AppRole für OpsTend. Es wird nichts installiert. Es braucht einen
KV-Version-2-Mount `opstend` und diese Richtlinie:

```hcl
path "opstend/data/*"     { capabilities = ["create", "read", "update", "delete"] }
path "opstend/metadata/*" { capabilities = ["read", "list", "delete"] }
path "sys/seal-status"    { capabilities = ["read"] }
```

OpsTend probiert es aus, bevor es gespeichert wird; Geheimnisse, die noch eingebaut
liegen, ziehen in einem Auftrag um, den du freigibst. Entsiegeln, Sichern und
Wiederherstellen deines eigenen OpenBao ist deine Sache. Solange es nicht eingetragen
ist, sagt das Installieren einer Anwendung, die ein Geheimnis braucht, wo du es
einträgst.

## Wie Anwendungen ihre Geheimnisse bekommen

OpsTend gibt einer Anwendung ihre Geheimnisse als Podman-Secrets, als Umgebungsvariablen
oder als Dateien. Ändert sich ein Geheimnis, entfernt OpsTend das alte Podman-Secret und
legt es neu an - der laufende Container nimmt dabei keinen Schaden. Podman liest ein Secret
als Umgebungsvariable beim Neustart eines Containers neu ein, eine eingebundene Datei aber
nicht; ein bloßer Neustart ließe also den alten Wert in der Datei. Das passiert hier nicht:
OpsTend ersetzt den Container immer, und der neue startet in beiden Fällen mit dem neuen
Wert.

## Arbeitsspeicher und kleine Installationen

Gemessen mit dem Image und der Konfiguration, die OpsTend nutzt (OpenBao 2.7,
Raft-Speicher, TLS, Audit-Log), als Arbeitsspeicher des Containers (cgroup):

| Zustand | Arbeitsspeicher |
| --- | --- |
| gestartet, versiegelt | etwa 16 MB |
| eingerichtet und entsiegelt | etwa 25 MB |
| 300 Geheimnisse geschrieben und gelesen, ruhend | etwa 30–33 MB |
| höchster gesehener Wert | unter 50 MB |

Seine Daten brauchten unter 3 MB auf der Festplatte. OpsTend reserviert 128 MB dafür und
begrenzt es darauf, sodass ein Host mit 1 GB Arbeitsspeicher OpsTend und OpenBao
betreibt; siehe die [Voraussetzungen](betrieb.md#voraussetzungen).

## Standards

Die [HTTP-API von OpenBao/Vault](https://openbao.org/api-docs/): KV Version 2,
AppRole-Anmeldung, Zertifikat-Anmeldung für Knoten, Shamir-Entsiegeln, über TLS mit
angeheftetem Zertifikat des Servers.
