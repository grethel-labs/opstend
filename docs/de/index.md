# OpsTend

[English](../index.md){ hreflang=en } · **Deutsch** · [Français](../fr/index.md){ hreflang=fr } · [Italiano](../it/index.md){ hreflang=it } · [Español](../es/index.md){ hreflang=es }

**Eine Rechnerflotte, die sich selbst pflegt – über alle deine Standorte.** Server, Mini-PCs,
VMs und Container laufen als ein System mit einer einfachen App, die überwacht, repariert,
aktualisiert und schützt, was darauf läuft, und nur fragt, wenn ein Mensch entscheiden sollte.
Software kommt über Adapter und läuft abgekapselt.

**[▶ Online-Demo](https://grethel-labs.github.io/opstend/demo/)** – die ganze App mit
Beispieldaten zum Durchklicken; nichts zu installieren, nichts ändert sich wirklich. Wenn du
willst, antwortet Zorec mit einem kleinen Sprachmodell in deinem Browser
([was geladen wird](../online-demo.md)).

![Startseite Betrieb](../screenshots/operations.png)

## Ich möchte …

| … | Hier entlang |
| --- | --- |
| verstehen, was OpsTend ist und wie weit es ist | [Was OpsTend ist](konzept.md) · [Zielbild](zielbild.md) |
| alles sehen, was es tut, mit Bildern und dem Anwendungskatalog | [OpsTend im Detail](funktionen.md) |
| wissen, was in **meinem Aufbau** geht (Heimserver, vServer, Cluster, Standorte) | [Aufbau-Szenarien](../reference/scenarios.md) |
| OpsTend installieren und Rechner verbinden | [Einrichten und verbinden](../guide/de/start.md) |
| **eine eigene Software als Dienst betreiben** – mit KI oder selbst geschrieben, Schritt für Schritt bebildert | [**Eigenen Dienst erstellen**](../guide/de/services.md) |
| die App im Alltag bedienen | [Täglicher Betrieb](../guide/de/daily.md) · [Netzwerk und Cluster](../guide/de/network.md) |
| KI, Konten, Benachrichtigungen, API einstellen | [Zorec, Einstellungen, API](../guide/de/settings.md) |
| OpsTend betreiben, aktualisieren und sichern | [Betrieb](betrieb.md) · [Anwendungs-Updates](anwendungs-updates.md) · [Backups](backups.md) |
| wissen, wie OpsTend schützt und was es nicht abdeckt | [Sicherheit](sicherheit.md) · [Bedrohungsmodell](bedrohungsmodell.md) |
| wissen, was die Tests an Kompatibilität prüfen | [Kompatibilität](kompatibilitaet.md) |
| nach einem Ausfall wieder anfangen | [Wiederherstellung nach Ausfall](wiederherstellung.md) |
| einen Begriff nachschlagen | [Begriffe](begriffe.md) |

!!! info "Noch auf Englisch"
    Die Seiten zu Architektur, Adaptern, KI-Programmen, Veröffentlichen,
    Benachrichtigungen und Netzwerkquellen und die Referenz gibt es bisher nur auf
    Englisch.

## Installieren

Auf jedem Linux-Server; die vollständige Liste steht unter
[Betrieb](betrieb.md).

```sh
curl -fsSL https://github.com/grethel-labs/opstend/releases/latest/download/install.sh | sudo sh
```

Öffne den Link zur Einrichtung, den der Installer ausgibt, und folge
[Einrichten und verbinden](../guide/de/start.md).

Die App spricht Deutsch, wenn dein Browser auf Deutsch steht; umstellen kannst du sie unter
**Einstellungen → Darstellung und Sprache**.
