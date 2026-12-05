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
  <a href="https://grethel-labs.github.io/opstend/demo/"><b>▶ Demo online (nel tuo browser)</b></a> ·
  <a href="#provalo">Provalo in locale</a> ·
  <a href="#installare">Installa su qualsiasi Linux</a> ·
  <a href="https://grethel-labs.github.io/opstend/it/index.html">📖 Documentazione</a> ·
  <a href="#lidea">L'idea</a> ·
  <a href="docs/architecture.md">Come funziona</a>
</p>

<p align="center">
  <a href="https://github.com/grethel-labs/opstend/actions/workflows/release.yml"><img src="https://github.com/grethel-labs/opstend/actions/workflows/release.yml/badge.svg" alt="Release" /></a>
  <a href="https://github.com/grethel-labs/opstend/actions/workflows/architectures.yml"><img src="https://github.com/grethel-labs/opstend/actions/workflows/architectures.yml/badge.svg" alt="Test di installazione su armv7, ppc64le, s390x, riscv64 e 386" /></a>
  <a href="https://github.com/grethel-labs/opstend/releases/latest"><img src="https://img.shields.io/github/v/release/grethel-labs/opstend?color=0b7168&label=release" alt="ultima versione" /></a>
  <img src="https://img.shields.io/badge/architectures-amd64%20·%20arm64%20·%20armv7%20·%20ppc64le%20·%20s390x%20·%20riscv64%20·%20386-0b7168" alt="architetture" />
  <img src="https://img.shields.io/badge/app-PWA-0b7168" alt="app web installabile" />
  <a href="./LICENSE"><img src="https://img.shields.io/badge/license-Apache--2.0-0b7168" alt="Apache-2.0" /></a>
</p>

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="https://grethel-labs.github.io/opstend/screenshots/operations-dark.png" />
    <img src="https://grethel-labs.github.io/opstend/screenshots/operations.png" alt="OpsTend si apre con problemi e decisioni" width="100%" />
  </picture>
</p>

<p align="center">
  <kbd>Proxmox VE</kbd> <kbd>Debian · Ubuntu · Fedora · openSUSE · Alpine · Arch</kbd> <kbd>Podman</kbd>
  <kbd>libvirt</kbd> <kbd>UniFi · SNMP · OPNsense · OpenWrt · MikroTik</kbd> <kbd>WireGuard</kbd> <kbd>Trivy · OSV · KEV · EPSS</kbd>
  <kbd>Ollama · llama.cpp · vLLM</kbd> <kbd>Claude · OpenAI · Gemini</kbd>
</p>

## Che cos'è OpsTend?

**OpsTend è un sistema che gestisce da sé le tue macchine.** Server, mini PC, VM e
container – a casa, in ufficio, su un server noleggiato – funzionano come un unico sistema
con un'app semplice. Sorveglia ciò che vi gira, lo ripara, lo aggiorna e lo protegge, e ti
chiede qualcosa solo quando deve decidere una persona. Ogni software arriva tramite un
**adattatore** che l'IA scrive tra quel software e OpsTend; porta con sé monitoraggio,
aggiornamenti, backup, controllo e adattamento. Tutto gira **isolato**, così che
un'applicazione compromessa non prenda il controllo del tuo sistema.

## L'idea

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/diagrams/concept-dark.svg" />
  <img src="docs/diagrams/concept-light.svg" alt="Un'app; un cluster che osserva, decide secondo le tue regole e agisce con operazioni verificate; sedi con applicazioni isolate e i loro adattatori" width="100%" />
</picture>

A che punto è oggi ogni parte – contando solo ciò che gira su sistemi reali. Dettagli e
cosa manca ancora: [Che cos'è OpsTend](docs/it/concept.md).

<!-- generated:pillars (scripts/docs_reference.py) -->

| L'idea | Oggi |
| --- | --- |
| **[Un'unica flotta, su tutte le sedi](docs/it/concept.md#fleet)**<br>Server, mini PC, VM e container a casa, in ufficio e su un VPS sono gestiti come un unico sistema da un'app semplice. | ✅ funziona |
| **[Server e applicazioni si curano da soli](docs/it/concept.md#self-maintenance)**<br>OpsTend nota i problemi e li risolve da solo, entro regole, budget e un interruttore di emergenza che controlli tu. | 🟡 in parte |
| **[Qualsiasi software, tramite adattatori scritti dall'IA](docs/it/concept.md#adapters)**<br>Un adattatore collega un software a OpsTend, così che possa essere installato, monitorato, aggiornato, salvato, controllato e adattato come tutto il resto. Lo scrive l'IA. | 🟡 in parte |
| **[Ambienti isolati – un'intrusione resta dentro](docs/it/concept.md#isolation)**<br>Il software gira incapsulato, così che un'applicazione compromessa non possa raggiungere il sistema intorno. | ✅ funziona |
| **[Il controllo resta a te, con o senza IA](docs/it/concept.md#control)**<br>Ogni modifica è un'operazione che puoi leggere prima che avvenga. L'assistente Zorec aiuta, ma nulla dipende da un modello linguistico. | ✅ funziona |

<!-- /generated:pillars -->

## Aggiungere macchine, spostare servizi, sopravvivere ai guasti

- **Porta la tua VPN** se ne hai una: il tuo server WireGuard (wg-easy, OPNsense …), NetBird, Tailscale o un'altra.
- **Sistemi → +** cerca nella tua rete. Conferma un'impronta, accedi una volta, fatto – per
  Linux e Proxmox VE. Gli **host esterni** ricevono un tunnel WireGuard; OpsTend crea il
  servizio VPN sul nodo meglio posizionato se non ce n'è ancora uno.
- **Sposta le applicazioni** su un altro host mentre girano. Prima vengono copiati i dati,
  il servizio si ferma solo per le ultime modifiche, e un errore lo riporta dov'era.
- **Proxmox HA:** unisci nodi singoli in un cluster nell'app e vedi, per ogni VM e
  container, cosa gli manca ancora per il failover.

<table>
  <tr>
    <td width="50%"><img src="https://grethel-labs.github.io/opstend/screenshots/add-host.png" alt="Ricerca in rete di nuovi host" /><br /><sub><b>Ricerca in rete:</b> scegli un host, conferma la sua impronta, accedi una volta.</sub></td>
    <td width="50%"><img src="https://grethel-labs.github.io/opstend/screenshots/vpn.png" alt="VPN di sede con un host esterno collegato" /><br /><sub><b>VPN di sede:</b> host esterni, handshake e spostamento del servizio VPN.</sub></td>
  </tr>
  <tr>
    <td><img src="https://grethel-labs.github.io/opstend/screenshots/move.png" alt="Spostare un'applicazione su un altro host" /><br /><sub><b>Sposta</b> un'applicazione, se vuoi con un indirizzo fisso che la segue.</sub></td>
    <td><img src="https://grethel-labs.github.io/opstend/screenshots/proxmox-clusters.png" alt="Panoramica dei cluster Proxmox" /><br /><sub><b>Cluster Proxmox:</b> quorum, nodi e VM e container ad alta disponibilità.</sub></td>
  </tr>
</table>

## Applicazioni nel catalogo

Ognuna gira isolata, con i dispositivi e l'accesso alla rete che consenti tu – provala
prima in una sandbox.

<!-- generated:catalog (scripts/docs_reference.py) -->

| Applicazione | Cosa fa |
| --- | --- |
| [Advisories](https://github.com/grethel-labs/advisories) | Indica quali vulnerabilità note riguardano un elenco di pacchetti, da una copia locale dei dati di OSV, CISA KEV e FIRST EPSS. |
| [AI gateway](https://github.com/grethel-labs/inference) | Un’API compatibile con OpenAI per modelli locali (llama.cpp sulla CPU), i tuoi abbonamenti (ChatGPT tramite Codex, Gemini, Ollama) e API cloud con una chiave, con una pagina di gestione. |
| [AI gateway (GPU)](https://github.com/grethel-labs/inference) | Un’API compatibile con OpenAI per modelli locali (llama.cpp su una GPU tramite Vulkan), i tuoi abbonamenti (ChatGPT tramite Codex, Gemini, Ollama) e API cloud con una chiave, con una pagina di gestione. |
| [AI gateway (no local models)](https://github.com/grethel-labs/inference) | Un’API compatibile con OpenAI per i tuoi abbonamenti (ChatGPT tramite Codex, Gemini, Ollama) e API cloud con una chiave, con una pagina di gestione. |
| [Gitea](https://gitea.com) | Hosting Git con issue, pull request e pacchetti. |
| [Home Assistant](https://www.home-assistant.io) | Domotica per luci, sensori e dispositivi. |
| [Inference](https://github.com/grethel-labs/inference) | Modelli linguistici sul tuo hardware dietro un'API compatibile con OpenAI (llama.cpp). Gira sulla CPU. |
| [Inference (GPU)](https://github.com/grethel-labs/inference) | Modelli linguistici sul tuo hardware dietro un'API compatibile con OpenAI (llama.cpp). Gira su una GPU tramite Vulkan. |
| [Jellyfin](https://jellyfin.org) | Server multimediale per film, serie, musica e foto. |
| [Mosquitto MQTT](https://mosquitto.org) | Broker MQTT per sensori e domotica. |
| [OpenBao](https://openbao.org) | Archivio di segreti (il fork libero di Vault) per i segreti delle tue applicazioni. |
| [Paperless-ngx](https://docs.paperless-ngx.com) | Scansiona, riconosce e archivia documenti. |
| [Public entry (Caddy)](https://caddyserver.com) | L'unica porta dall'esterno. Serve le tue applicazioni con i loro nomi host via HTTPS e ne ottiene i certificati. |
| [Uptime Kuma](https://github.com/louislam/uptime-kuma) | Monitora siti web e servizi e ti avvisa quando si guastano. |
| [Vaultwarden](https://github.com/dani-garcia/vaultwarden) | Gestore di password compatibile con le app Bitwarden. |
| [Whoami test service](https://github.com/traefik/whoami) | Piccolo servizio web che mostra i dettagli delle richieste. Utile per provare reti e pubblicazione. |

<!-- /generated:catalog -->

## Perché OpsTend?

- **Prima le decisioni, non le dashboard.** La pagina iniziale mostra ciò che ha bisogno di te: problemi, approvazioni in sospeso e ciò che OpsTend sta riparando in questo momento. Ogni modifica è un'operazione con un'anteprima in linguaggio semplice, approvazione (o la tua regola), esecuzione, rilettura e annullamento.
- **Proxmox e oltre.** Avvia, ferma, crea snapshot, salva, clona e migra VM, LXC e container con gli stessi pulsanti su Proxmox VE, libvirt e Podman – su qualsiasi distribuzione Linux e architettura.
- **Una vista di rete che collega i punti.** Porte, VLAN, PoE e Wi-Fi dalle tue sorgenti di rete (UniFi, SNMP, OPNsense, OpenWrt, MikroTik, router Linux; più insieme) uniti ai bridge Proxmox, alle schede di rete di VM e container, alle regole del firewall e a WireGuard. OpsTend trova ciò che nessun sistema vede da solo – *una VM con tag VLAN 40 su una porta che non la trasporta* – e spiega i percorsi: *perché il mio telefono non raggiunge il media server?*
- **Applicazioni in scatole chiuse.** Ogni app ha la propria rete. Un firewall dell'host la tiene lontana dal suo host e dalla tua rete locale, a meno che tu non lo consenta. Internet è spento, limitato a host con nome o acceso – scegli tu; due app parlano solo tramite un collegamento che crei tu. I container girano nel proprio user namespace: root all'interno è un utente non privilegiato sull'host.
- **Applicazioni che si aggiornano in sicurezza.** Le nuove versioni vengono prima provate su una copia dei dati; se una fallisce sul serio, tornano i dati e l'esatta versione precedente ([come](docs/app-updates.md)).
- **Un host guasto non è la fine.** Le sue applicazioni possono partire su un altro host dai loro backup, dopo aver chiesto o da sole ([come, e i suoi limiti](docs/resilience.md)).
- **Backup dimostrati.** Ogni notte ogni applicazione viene salvata su un altro host, fermandola solo brevemente; OpsTend ripristina il backup più recente in una sandbox isolata per dimostrare che funziona e può riportare un'applicazione a uno qualsiasi di essi ([dettagli e limiti](docs/backups.md)).
- **Qualsiasi software.** Indica un repository GitHub o istruzioni di installazione: il tuo modello scrive l'adattatore, OpsTend lo prova in una sandbox isolata, e il modello lo migliora in base ai risultati finché le verifiche non riescono. Lo approvi prima che entri in esercizio ([come funziona e le sue regole di sicurezza](docs/adapters.md)). Senza IA, regole fisse producono una prima bozza.
- **Sandbox prima dell'esercizio.** Prova un'app in una copia a tempo con verifiche, poi mettila in esercizio con un clic.
- **Sicurezza da sola.** Pacchetti e immagini analizzati con Trivy o OSV, ordinati per CISA KEV, EPSS e raggiungibilità dall'esterno; verifiche di hardening per ogni host.
- **Autogestito e ad alta disponibilità.** Le applicazioni vengono verificate ogni 30 secondi e riparate, gli aggiornamenti di sicurezza girano nella finestra di manutenzione, OpsTend si aggiorna da solo in ondate coordinate senza perdere il quorum, e i ruoli lasciano i nodi guasti – entro budget, attese e un interruttore di emergenza. Più nodi si dividono il lavoro; uno stato replicato con Raft sopravvive alla perdita del leader. (Le sorgenti di rete diverse dai router Linux e le distribuzioni sui dispositivi UniFi sono provate solo con risposte registrate o scritte a mano.)
- **Funziona senza IA.** Inventario, scansioni, aggiornamenti e auto-riparazione non hanno bisogno di un modello. L'IA aggiunge risposte, guida e aiuto nelle console – con autorizzazioni che mostrano esattamente cosa aggiunge ciascuna.

## Zorec

<img src="web/public/brand/zorec.svg" alt="" width="72" align="right" />

Zorec conosce lo stato attuale dei tuoi sistemi e lavora *nell'*app: apre la pagina giusta,
indica l'elemento di cui parla, compila moduli che controlli tu, disegna diagrammi in un
pannello laterale e prepara operazioni che partono dopo la tua approvazione – con il loro
avanzamento direttamente nella chat.
<p align="center">
  <img src="docs/zorec/mood-quiet.svg" width="72" alt="calmo" /> <img src="docs/zorec/gesture-thinking.svg" width="72" alt="pensa" />
  <img src="docs/zorec/gesture-awaiting-approval.svg" width="72" alt="ti aspetta" /> <img src="docs/zorec/gesture-recovered.svg" width="72" alt="ripreso" />
  <img src="docs/zorec/mood-critical.svg" width="64" alt="critico" /> <img src="docs/zorec/mood-sleepy.svg" width="64" alt="assopito" /><br />
  <sub>Il volto di Zorec mostra cosa sta facendo e come stanno i tuoi sistemi –
  <a href="docs/zorec.md">tutti i 18 gesti e i 10 umori</a> (in inglese).</sub>
</p>

In una console di host o container scrivi `@zorec` e una domanda: legge lo schermo, spiega
e propone comandi che girano nella tua shell solo quando premi Invio.

Zorec lavora anche come agente di infrastruttura dentro altri sistemi di agenti come
[Hermes Agent](https://hermes-agent.nousresearch.com/), Claude Code o Codex: gli fanno domande o
gli affidano compiti tramite MCP o A2A, e ogni modifica attende comunque la tua approvazione
([Usare Zorec da Hermes e altri agenti](docs/agents.md), in inglese).

Porta il tuo modello: un server nella tua rete (Ollama, llama.cpp, vLLM, LM Studio), una
chiave API per Claude, OpenAI, Gemini, Mistral o OpenRouter, o un abbonamento tramite gli
strumenti a riga di comando ufficiali di Codex o Gemini. Una ricerca automatica del modello
prova i modelli dei tuoi provider con verifiche fisse e passa solo a uno migliore; il
precedente resta come riserva.

<table>
  <tr>
    <td width="50%"><picture><source media="(prefers-color-scheme: dark)" srcset="https://grethel-labs.github.io/opstend/screenshots/zorec-dark.png" /><img src="https://grethel-labs.github.io/opstend/screenshots/zorec.png" alt="Zorec spiega un percorso di rete e lo disegna" /></picture><br /><sub><b>Zorec</b> spiega come due dispositivi si raggiungono e disegna il percorso.</sub></td>
    <td width="50%"><img src="https://grethel-labs.github.io/opstend/screenshots/console.png" alt="Console dell'host" /><br /><sub><b>Console</b> per host e container, con <code>@zorec</code> integrato. Le VM Proxmox aprono il loro schermo tramite noVNC.</sub></td>
  </tr>
  <tr>
    <td><img src="https://grethel-labs.github.io/opstend/screenshots/install.png" alt="Procedura di installazione con anteprima dell'isolamento" /><br /><sub><b>Le applicazioni</b> si installano in cinque passaggi: impostazioni, risorse e dispositivi (GPU, USB, HDMI), rete, host e una verifica che disegna l'isolamento.</sub></td>
    <td><img src="https://grethel-labs.github.io/opstend/screenshots/ai.png" alt="Impostazioni IA" /><br /><sub><b>Impostazioni IA:</b> modelli, autorizzazioni con ciò che aggiungono, e la ricerca automatica del modello.</sub></td>
  </tr>
  <tr>
    <td><picture><source media="(prefers-color-scheme: dark)" srcset="https://grethel-labs.github.io/opstend/screenshots/topology-dark.png" /><img src="https://grethel-labs.github.io/opstend/screenshots/topology.png" alt="Topologia di rete" /></picture><br /><sub><b>Topologia</b> disegnata con <a href="https://github.com/grethel-labs/excaliplant">excaliplant</a>: cliccabile, proporzioni fisse, livelli per cablaggio, reti e accesso.</sub></td>
    <td><img src="https://grethel-labs.github.io/opstend/screenshots/cluster.png" alt="Cluster e ruoli" /><br /><sub><b>Cluster:</b> ruoli distribuiti sui nodi per capacità ed etichette, votanti Raft scelti per il guasto che vuoi superare.</sub></td>
  </tr>
</table>

Le schermate mostrano l'interfaccia in inglese; l'app parla italiano se il tuo browser è
impostato in italiano, e si cambia in **Impostazioni → Aspetto e lingua**.

## Provalo

```sh
git clone https://github.com/grethel-labs/opstend && cd opstend
uv sync && (cd web && npm ci && npm run build) && uv run opstend demo
# apri http://127.0.0.1:8080 – una sede di esempio con Proxmox, Linux, due sorgenti di rete (UniFi e uno switch SNMP) e qualche problema realistico
```

## Installare

Su qualsiasi macchina Linux – amd64, arm64, armv7, ppc64le, s390x, riscv64 o 386; Debian,
Ubuntu, Fedora/RHEL, openSUSE, Alpine o Arch; systemd o OpenRC:

```sh
curl -fsSL https://github.com/grethel-labs/opstend/releases/latest/download/install.sh | sudo sh
```

L'installer mostra un link di configurazione. Aprilo e scegli **Un nuovo OpsTend** o
**Collega al mio OpsTend esistente** (incolla un codice di connessione). Il tuo cluster
trova anche da solo le macchine appena installate (**Sistemi → +**), le installa via SSH, o
configura tutto da un file:

```sh
opstend apply -f cluster.yaml   # come un file Compose: mostra il piano, poi lo applica
```

Le versioni sono firmate con Sigstore; OpsTend si aggiorna nella finestra di manutenzione e
torna indietro se la nuova versione non è sana. Passo dopo passo:
[Configurare e collegare](https://grethel-labs.github.io/opstend/guide/it/start.html).

## Come è costruito

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/diagrams/architecture-dark.svg" />
  <img src="docs/diagrams/architecture-light.svg" alt="Architettura di OpsTend: app web e automazione girano senza privilegi; un piccolo agente root esegue comandi consentiti; lo stato è replicato con Raft su TLS reciproco" width="760" />
</picture>

- **Servizio senza privilegi, agente root minuscolo.** App web, API e automazione girano come `opstend`; un agente root su un socket locale esegue solo comandi di un elenco consentito.
- **Un unico stato replicato.** Raft su TLS reciproco; segreti cifrati con una chiave di cluster che i nuovi nodi ricevono sigillata per la propria chiave.
- **Ogni modifica è un'operazione.** Anteprima con impronta, approvazione o regola, esecuzione protetta dal leader, rilettura, annullamento e un registro di controllo concatenato con hash.

Leggi [docs/architecture.md](docs/architecture.md) e [docs/security.md](docs/security.md)
(in inglese). Cosa è verificato e cosa viene dopo: [ROADMAP.md](ROADMAP.md).

## Sviluppare

```sh
uv sync && (cd web && npm ci && npm run build)
uv run pytest && (cd web && npm run test:e2e)
```

Convenzioni, regole di sicurezza e passaggi di manutenzione sono scritti come skill per
persone e agenti di codice: [`.claude/skills`](.claude/skills). I titoli delle pull request
seguono Conventional Commits; un merge su `main` pubblica, firma e distribuisce
automaticamente.

## Licenza

[Apache-2.0](LICENSE).

> **Avviso su un progetto generato con l'IA:** questo repository è stato creato quasi interamente con l'aiuto dell'IA. Rivedi il codice prima di affidarti a esso; vale l'esclusione di garanzia della licenza Apache-2.0.
