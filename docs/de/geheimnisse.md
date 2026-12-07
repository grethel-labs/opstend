# Geheimnisse und OpenBao

[English](../secrets.md) · **Deutsch** · [Français](../fr/secrets.md) · [Italiano](../it/segreti.md) · [Español](../es/secretos.md)

Anwendungen brauchen Passwörter und Schlüssel. Standardmäßig bewahrt OpsTend sie in
seinem eigenen Speicher auf: verschlüsselt mit dem Datenschlüssel des Clusters
(AES-256-GCM) im replizierten Zustand, nie in Aufträgen, Logs oder Antworten der API. Du
kannst sie stattdessen in **OpenBao** aufbewahren – von OpsTend betrieben, oder in deinem
eigenen OpenBao oder HashiCorp Vault. **Einstellungen → Geheimnisse.**

## Was in OpsTends eigenem Speicher bleibt

Der Weg zu OpenBao (seine Adresse, das Zertifikat, dem vertraut wird, OpsTends AppRole),
die Unseal-Schlüssel im automatischen Modus, OpsTends eigene Geheimnisse (Tokens für
Benachrichtigungen, Einstellungen der Anmeldung, das VPN) und die Geheimnisse von OpenBao
selbst. So liegt nichts, was nötig ist, um OpenBao zu erreichen oder wiederherzustellen,
nur in OpenBao.

## OpenBao, von OpsTend betrieben

**OpenBao betreiben** bereitet einen Auftrag vor: OpenBao 2.7 startet auf dem Host, den
du wählst, mit einem eigenen Zertifikat – nicht einem der Zertifizierungsstelle des
Clusters, damit sich sein Container nie als Knoten ausgeben kann –, OpsTend richtet es ein
(Raft-Speicher, ein KV-Version-2-Mount `opstend`, eine AppRole für sich selbst), gibt das
Root-Token auf und verschiebt die Geheimnisse der Anwendungen dorthin. Die Geheimnisse
liegen unter `opstend/apps/<application>/<secret>`.

## Entsiegeln

OpenBao ist nach jedem Neustart versiegelt. Du wählst, wer es öffnet:

- **OpsTend, von selbst** (Standard). Bequem. Wer einen Controller von OpsTend übernimmt,
  kann dann auch OpenBao öffnen.
- **Ein Mensch.** Sicherer. Beim Einrichten von OpenBao bekommst du die
  Unseal-Schlüssel **einmal** (zum Beispiel 2 von 3 nötig) – bewahre sie getrennt auf.
  Nach einem Neustart erscheint OpenBao unter *Braucht dich*, dein Handy erfährt davon,
  und unter **Einstellungen → Geheimnisse** fügst du die Schlüssel nacheinander ein; der
  Fortschritt und die wartenden Anwendungen werden angezeigt. OpsTend gibt jeden
  Schlüssel weiter und behält nichts davon.

Du kannst später wechseln: in den manuellen Modus (du bekommst die Schlüssel einmal,
OpsTend löscht seine Kopie) oder zurück in den automatischen (du gibst die Schlüssel ein).

Solange OpenBao versiegelt oder nicht erreichbar ist, **laufen laufende Anwendungen
weiter**. Was eine Anwendung abbauen und wieder aufbauen würde – ein Update, eine Änderung
der Einstellungen, ein Umzug, ein Abschotten – hält an, bevor es etwas ändert, und sagt
warum.

## Zugriff je Knoten

Jeder Knoten meldet sich bei OpenBao mit seinem eigenen Cluster-Zertifikat an (die
Zertifikatsmethode von OpenBao, gebunden an die ID des Knotens) und bekommt eine eigene
Policy:

- **von selbst** darf ein Knoten die Geheimnisse der Anwendungen auf seinem Rechner lesen;
  zieht eine Anwendung um, zieht der Zugriff auf ihre Geheimnisse mit. Ein Knoten, der eine
  Anwendung gleich startet – das Ziel eines Umzugs oder einer Wiederherstellung, eine
  Sandbox –, darf ihre Geheimnisse lesen, sobald der Schritt ihres Auftrags beginnt, und
  nicht mehr, wenn er vorbei ist, außer die Anwendung ist dort geblieben;
- **mehr** gewährt eine Person unter **Einstellungen → Geheimnisse → Zugriff je Knoten**:
  einen Bereich (`apps/<application>/` oder einen eigenen unter `opstend/`), zum Lesen oder
  zum Lesen und Ändern, mit einem Grund. Knoten an einem anderen Standort sind markiert;
  wer einen übernimmt, kann lesen, was ihm gewährt wurde;
- das Entziehen einer Freigabe gilt sofort. Was der Knoten vorher gelesen hat, kann noch
  auf ihm liegen – ändere diese Geheimnisse, wenn das wichtig ist.

Wird eine Anwendung auf einem Knoten aufgebaut, **liest dieser Knoten ihre Geheimnisse
selbst**; der führende Knoten prüft nur, dass sie da sind (anhand ihrer Metadaten), und
sieht die Werte nie. Ein Knoten, der OpenBao gar nicht erreicht – an einem anderen
Standort, hinter der Firewall des VPN –, bekommt den Wert wie bisher vom führenden Knoten
weitergereicht; ein Knoten, den OpenBao *abweist*, nie. OpenBao schreibt jede Nutzung in
sein Audit-Log (`/openbao/data/audit.log` in seinem Volume, Werte gehasht).

Für dein eigenes OpenBao braucht die AppRole von OpsTend zusätzlich:

```hcl
path "sys/auth"                       { capabilities = ["read"] }
path "auth/cert/certs/opstend-node-*" { capabilities = ["create", "read", "update", "delete"] }
path "auth/cert/certs"                { capabilities = ["list"] }
path "sys/policies/acl/opstend-node-*" { capabilities = ["create", "read", "update", "delete"] }
path "sys/policies/acl"               { capabilities = ["list"] }
```

und die Zertifikats-Anmeldemethode, aktiviert unter `cert/`. Ohne sie sagen die
Einstellungen das, und der führende Knoten reicht die Geheimnisse weiter.

## Eigenes OpenBao oder Vault

**Eigenes OpenBao oder Vault nutzen**: die Adresse, das CA-Zertifikat, wenn es kein
öffentliches ist, und eine AppRole für OpsTend. Es braucht einen KV-Version-2-Mount
`opstend` und diese Policy:

```hcl
path "opstend/data/*"     { capabilities = ["create", "read", "update", "delete"] }
path "opstend/metadata/*" { capabilities = ["read", "list", "delete"] }
path "sys/seal-status"    { capabilities = ["read"] }
```

OpsTend probiert es aus, bevor es speichert, dann **In OpenBao verschieben**. Dein eigenes
OpenBao zu entsiegeln ist deine Sache.

## Wie Anwendungen ihre Geheimnisse bekommen

OpsTend gibt einer Anwendung ihre Geheimnisse als Podman-Secrets, als Umgebungsvariablen
oder als Dateien. Ändert sich ein Geheimnis, entfernt OpsTend das alte Podman-Secret und
legt es neu an - der laufende Container nimmt dabei keinen Schaden. Podman liest ein Secret
als Umgebungsvariable beim Neustart eines Containers neu ein, eine eingebundene Datei aber
nicht; ein bloßer Neustart ließe also den alten Wert in der Datei. Das passiert hier nicht:
OpsTend ersetzt den Container immer, und der neue startet in beiden Fällen mit dem neuen
Wert.

## Zurückverschieben

**Zurück in OpsTends Speicher verschieben** ist ein Auftrag, wie das Verschieben nach
OpenBao; beides lässt sich zurücknehmen. Danach vergisst **OpenBao nicht mehr verwenden**
den Weg dorthin. Ein von OpsTend betriebenes OpenBao bleibt als Anwendung bestehen, bis du
es entfernst.

## Standards

Die [HTTP-API von OpenBao/Vault](https://openbao.org/api-docs/): KV Version 2, Anmeldung
per AppRole, Shamir-Unseal, über TLS mit festgelegtem Zertifikat des Servers.
