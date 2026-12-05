# Begriffe

[English](../glossary.md)

## Maschinen und Cluster

| Begriff | Bedeutung |
| --- | --- |
| **Knoten** | Ein Rechner, auf dem OpsTend läuft und der zum Cluster gehört |
| **Host** | Ein verwaltetes System: ein Knoten, ein Proxmox-Knoten oder ein anderes Gerät |
| **VMs und Container** | Was auf einem Host läuft: virtuelle Maschinen, LXC und Container (bei Proxmox „Gäste“ genannt). Nicht dasselbe wie ein Dienst: Der ist die Software darin. |
| **Cluster** | Alle Knoten zusammen; sie teilen sich Daten und Aufgaben |
| **Controller (Voter)** | Knoten mit Stimme: Sie halten die Daten, entscheiden gemeinsam und wählen einen **Leader**. Die Mehrheit muss erreichbar sein |
| **Mitglied** | Eigener Rechner ohne Stimme im Heimnetz |
| **Extern / verwaltet** | Knoten an einem anderen Standort ohne Stimme. Er führt nur aus und meldet Daten über sich selbst ([Sicherheit](sicherheit.md)) |
| **Verbindungscode** | Einmal gültiger Code (30 Minuten), mit dem ein Knoten beitritt |

## Änderungen

| Begriff | Bedeutung |
| --- | --- |
| **Auftrag** | Jede Änderung: Vorschau → Freigabe → Ausführung → Nachprüfung → bei Fehlern Zurückrollen |
| **Freigabe** | Du oder deine Richtlinie erlaubt genau diese Vorschau. Hat sich das System seitdem geändert, wird sie abgelehnt |
| **Richtlinie** | Was OpsTend von selbst darf, mit Budgets, Wartungsfenster und Notaus |
| **Zorec** | Der Assistent. Erklärt, zeigt und bereitet Aufträge vor; funktioniert auch ohne KI |

## Dienste

| Begriff | Bedeutung |
| --- | --- |
| **Anwendung** | Eine installierte Software mit einem oder mehreren Containern |
| **Adapter** | Die Beschreibung, wie OpsTend eine Software betreibt ([Format](../reference/adapter.md)) |
| **Adapter-Update** | Eine installierte Anwendung, neu aufgebaut aus einer neueren Version ihres Adapters; Einstellungen, Geheimnisse und Daten bleiben ([Anwendungs-Updates](anwendungs-updates.md#adapter-updates)) |
| **Entwurf → getestet → freigegeben** | Zustände eigener Adapter. „Getestet“ heißt: Prüfungen in der Sandbox bestanden. Erst „freigegeben“ läuft im Betrieb |
| **Sandbox** | Abgeschottete Kopie, die sich selbst entfernt. Beim Ausprobieren eines Adapters: kein Internet, keine echten Daten. Beim Ausprobieren eines Updates oder eines Backups: eine Kopie der Daten, und Internet nur so weit, wie die Anwendung es erreichen darf |
| **Katalog** | Eingebaute und freigegebene Adapter |
| **Systemdienst** | Eine Anwendung (oder ein eingebauter Teil), die das System selbst braucht, etwa Benachrichtigungen. In der App violett |
| **Eigenständige Anwendung** | Alles andere. In der App blau |
| **Steckplatz** | Eine Fähigkeit, die das System braucht (VPN, Geheimnisse, Anmeldung …) und die eingebaut, von OpsTend betrieben oder extern sein kann |

## Schutz und Ausfälle

| Begriff | Bedeutung |
| --- | --- |
| **Wiederherstellungstest** | OpsTend stellt das neueste Backup probeweise in einer Sandbox wieder her |
| **Abschottung** | Jede Anwendung hat ein eigenes Netz und eigenen Benutzer-Namensraum; was sie erreichen darf, steht ausdrücklich da |
| **Fencing** | Kommt ein ausgefallener Host zurück, stoppt er die alte Kopie einer inzwischen anderswo laufenden Anwendung und behält ihre Daten |
