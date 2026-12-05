# OpsTend

[English](../index.md){ hreflang=en } · [Deutsch](../de/index.md){ hreflang=de } · [Français](../fr/index.md){ hreflang=fr } · **Italiano** · [Español](../es/index.md){ hreflang=es }

**Una flotta di macchine che si prende cura di sé – in tutte le tue sedi.** Server, mini PC,
VM e container funzionano come un unico sistema con un'app semplice che sorveglia, ripara,
aggiorna e protegge ciò che vi gira, e chiede qualcosa solo quando deve decidere una
persona. Il software arriva tramite adattatori e gira isolato.

**[▶ Demo online](https://grethel-labs.github.io/opstend/demo/)** – tutta l'app con dati di
esempio; niente da installare, nulla cambia davvero. Se vuoi, Zorec risponde con un piccolo
modello linguistico nel tuo browser ([cosa viene scaricato](../online-demo.md)).

![Pagina Operatività](../screenshots/operations.png)

## Voglio …

| … | Di qua |
| --- | --- |
| capire che cos'è OpsTend e a che punto è | [Che cos'è OpsTend](concept.md) |
| vedere tutto ciò che fa, con schermate e il catalogo delle applicazioni | [OpsTend nel dettaglio](funzionalita.md) |
| installare OpsTend e collegare macchine | [Configurare e collegare](../guide/it/start.md) |
| **far girare il mio software come servizio** – scritto con l'IA o da me, illustrato passo per passo | [**Aggiungere il tuo servizio**](../guide/it/services.md) |
| usare l'app ogni giorno | [Uso quotidiano](../guide/it/daily.md) · [Rete e cluster](../guide/it/network.md) |
| configurare IA, account, notifiche e API | [Zorec, impostazioni, API](../guide/it/settings.md) |
| gestire, aggiornare e salvare OpsTend | [Gestione](gestione.md) · [Aggiornamenti delle applicazioni](aggiornamenti-applicazioni.md) · [Backup](backup.md) |
| sapere come protegge OpsTend e cosa non copre | [Sicurezza](sicurezza.md) · [Modello delle minacce](modello-delle-minacce.md) |
| sapere cosa controllano i test e quali aggiornamenti sono stati provati | [Compatibilità](compatibilita.md) |
| ripartire dopo un guasto | [Ripristino dopo un disastro](ripristino-dopo-disastro.md) |

!!! info "Ancora in inglese"
    Le pagine su architettura, adattatori, programmi di IA, pubblicazione, notifiche e
    sorgenti di rete, e il riferimento, per ora esistono solo in inglese.

## Installare

Su qualsiasi server Linux; l'elenco completo è in [gestione](gestione.md).

```sh
curl -fsSL https://github.com/grethel-labs/opstend/releases/latest/download/install.sh | sudo sh
```

Apri il link di configurazione mostrato dall'installer, poi segui
[Configurare e collegare](../guide/it/start.md).

L'app parla italiano se il tuo browser è impostato in italiano; puoi cambiarla in
**Impostazioni → Aspetto e lingua**.
