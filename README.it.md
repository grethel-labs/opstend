<h1 align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/brand/logo-dark.svg" />
    <img src="docs/brand/logo-light.svg" alt="OpsTend" width="340" />
  </picture>
</h1>

<p align="center"><a href="README.md">English</a> · <a href="README.de.md">Deutsch</a> · <a href="README.fr.md">Français</a> · <b>Italiano</b> · <a href="README.es.md">Español</a></p>

<p align="center">
  <b>Una flotta di macchine che si prende cura di sé – in tutte le tue sedi.</b>
</p>

<p align="center">
  <a href="https://grethel-labs.github.io/opstend/demo/"><b>▶ Demo online</b></a> ·
  <a href="https://grethel-labs.github.io/opstend/it/index.html">Documentazione</a> ·
  <a href="#installare">Installare</a> ·
  <a href="#stato">Stato</a>
</p>

<p align="center">
  <a href="https://github.com/grethel-labs/opstend/actions/workflows/release.yml"><img src="https://github.com/grethel-labs/opstend/actions/workflows/release.yml/badge.svg" alt="Release" /></a>
  <a href="https://github.com/grethel-labs/opstend/actions/workflows/architectures.yml"><img src="https://github.com/grethel-labs/opstend/actions/workflows/architectures.yml/badge.svg" alt="Install tests on armv7, ppc64le, s390x, riscv64 and 386" /></a>
  <a href="https://github.com/grethel-labs/opstend/releases/latest"><img src="https://img.shields.io/github/v/release/grethel-labs/opstend?color=0b7168&label=release" alt="latest release" /></a>
  <a href="./LICENSE"><img src="https://img.shields.io/badge/license-Apache--2.0-0b7168" alt="Apache-2.0" /></a>
</p>

**OpsTend è un sistema che si gestisce da solo per una flotta di macchine Linux su più sedi:
gestisce, mantiene e protegge i tuoi server e le applicazioni che ci girano, e ti chiede
qualcosa solo quando deve decidere una persona.**

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="https://grethel-labs.github.io/opstend/screenshots/operations-dark.png" />
    <img src="https://grethel-labs.github.io/opstend/screenshots/operations.png" alt="OpsTend si apre con incidenti e decisioni" width="100%" />
  </picture>
</p>

## Cosa fa per te

- **Si ripara e si aggiorna da solo.** Le applicazioni vengono controllate ogni 30 secondi e
  riparate. Gli aggiornamenti di sicurezza delle macchine e quelli delle applicazioni girano
  nella tua finestra di manutenzione; ogni nuova versione viene prima provata su una copia dei
  dati dell'applicazione, e un fallimento riporta i dati e l'esatta versione precedente.
  OpsTend aggiorna sé stesso un controller alla volta e torna indietro se la nuova versione non
  risponde.
- **Porta qualsiasi software tramite adattatori.** Indica un repository GitHub o le istruzioni
  di installazione: il tuo modello scrive una bozza di adattatore, OpsTend la prova in una
  sandbox isolata, il modello la migliora finché le verifiche passano, e tu la approvi prima
  che giri. Senza IA, regole fisse fanno una prima bozza; un catalogo verificato è incluso.
- **Isola ogni applicazione.** Ogni applicazione gira senza privilegi nel proprio user
  namespace e nella propria rete. Un firewall dell'host la tiene lontana dalla sua macchina,
  dalla tua rete locale e dalle altre applicazioni, a meno che tu non lo permetta; l'accesso a
  Internet è spento, limitato a host con nome, o acceso.
- **Trova le vulnerabilità.** Le macchine e le immagini delle applicazioni vengono analizzate e
  i rilievi ordinati per ciò che è sfruttato attivamente (CISA KEV), quanto è probabile (EPSS) e
  se il servizio è raggiungibile dall'esterno. I dati vengono dal
  [servizio advisories](https://github.com/grethel-labs/advisories) di OpsTend, che OpsTend configura da sé e che funziona
  anche senza Internet. Un'analisi che non è potuta partire è un rilievo, mai "tutto a posto".
- **Vede tutta la rete.** UniFi, OPNsense, OpenWrt, MikroTik, switch SNMP e router Linux – più
  di uno alla volta, uniti per indirizzo MAC, LLDP e indirizzo – insieme ai bridge Proxmox,
  alle schede di rete di VM e container, alle regole del firewall e a WireGuard. OpsTend trova
  ciò che nessun sistema da solo vede e spiega perché due dispositivi si raggiungono o no.
- **Zorec, l'agente dell'infrastruttura.** Nell'app spiega, apre la pagina giusta, disegna
  diagrammi e prepara operazioni; in una console, `@zorec` risponde su ciò che è sullo
  schermo. Altri agenti – ad esempio Hermes Agent – gli affidano domande e compiti
  tramite MCP o A2A ([come](docs/agents.md), in inglese). Usa un modello locale o un
  provider cloud a tua scelta; tutto il resto funziona senza IA.
- **Decidi tu, e tutto resta registrato.** Ogni modifica è un'operazione: un'anteprima in
  parole semplici, l'approvazione da parte tua o delle tue regole, l'esecuzione, la verifica
  del risultato e il ripristino. L'automazione resta entro budget, finestre di manutenzione e
  un interruttore di emergenza. Ogni passo finisce in un registro a prova di manomissione, e le
  decisioni in attesa arrivano sul tuo telefono.

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="https://grethel-labs.github.io/opstend/screenshots/zorec-dark.png" />
    <img src="https://grethel-labs.github.io/opstend/screenshots/zorec.png" alt="Zorec spiega come due dispositivi si raggiungono e disegna il percorso" width="100%" />
  </picture>
</p>

## Come si combina tutto

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/diagrams/concept-dark.svg" />
  <img src="docs/diagrams/concept-light.svg" alt="Tu e altri agenti IA raggiungete un cluster OpsTend che osserva, decide secondo le tue regole e agisce con operazioni verificate e un registro; mantiene host Linux e Proxmox in ogni sede, con applicazioni isolate e i loro adattatori, e legge le sorgenti di rete" width="100%" />
</picture>

## Installare

Su qualsiasi macchina Linux: Debian, Ubuntu, Fedora/RHEL, openSUSE, Alpine o Arch; amd64,
arm64, armv7, ppc64le, s390x, riscv64 o 386.

```sh
curl -fsSL https://github.com/grethel-labs/opstend/releases/latest/download/install.sh | sudo sh
```

Apri il link di configurazione che l'installer mostra, poi segui la guida:
[Configurare e collegare](https://grethel-labs.github.io/opstend/guide/it/start.html) ·
[Set up and connect](https://grethel-labs.github.io/opstend/guide/en/start.html) (inglese).
Per dare prima un'occhiata: la [demo online](https://grethel-labs.github.io/opstend/demo/) o
[la demo in locale](docs/it/funzionalita.md#provalo).

## Stato

Conta come funzionante solo ciò che gira su sistemi reali. OpsTend è testato su macchine
virtuali; le sorgenti di rete non sono state provate su dispositivi hardware, e UniFi solo
contro risposte registrate. Cosa manca per ogni idea: [Che cos'è OpsTend](docs/it/concept.md).

<!-- generated:pillars (scripts/docs_reference.py) -->

| L'idea | Oggi |
| --- | --- |
| **[Un'unica flotta, su tutte le sedi](docs/it/concept.md#fleet)**<br>Server, mini PC, VM e container a casa, in ufficio e su un VPS sono gestiti come un unico sistema da un'app semplice. | ✅ funziona |
| **[Server e applicazioni si curano da soli](docs/it/concept.md#self-maintenance)**<br>OpsTend nota i problemi e li risolve da solo, entro regole, budget e un interruttore di emergenza che controlli tu. | 🟡 in parte |
| **[Qualsiasi software, tramite adattatori scritti dall'IA](docs/it/concept.md#adapters)**<br>Un adattatore collega un software a OpsTend, così che possa essere installato, monitorato, aggiornato, salvato, controllato e adattato come tutto il resto. Lo scrive l'IA. | 🟡 in parte |
| **[Ambienti isolati – un'intrusione resta dentro](docs/it/concept.md#isolation)**<br>Il software gira incapsulato, così che un'applicazione compromessa non possa raggiungere il sistema intorno. | ✅ funziona |
| **[Il controllo resta a te, con o senza IA](docs/it/concept.md#control)**<br>Ogni modifica è un'operazione che puoi leggere prima che avvenga. L'assistente Zorec aiuta, ma nulla dipende da un modello linguistico. | ✅ funziona |

<!-- /generated:pillars -->

## Per saperne di più

- [OpsTend nel dettaglio](docs/it/funzionalita.md) – aggiungere macchine, spostare
  applicazioni, il catalogo, Zorec nel dettaglio e altre schermate
- [Gestione](docs/it/gestione.md) · [Sicurezza](docs/it/sicurezza.md) ·
  [Backup](docs/it/backup.md)
- [Architettura](docs/architecture.md) · [Roadmap e verifiche](ROADMAP.md) (in inglese)
- [Contribuire](CONTRIBUTING.md)

## Licenza

[Apache-2.0](LICENSE).

> **Avviso su un progetto generato con l'IA:** questo repository è stato creato quasi interamente con l'aiuto dell'IA. Rivedi il codice prima di affidarti a esso; vale l'esclusione di garanzia della licenza Apache-2.0.
