# Gestione

[English](../operations.md) · [Deutsch](../de/betrieb.md) · [Français](../fr/exploitation.md) · **Italiano** · [Español](../es/operacion.md)

## Aggiornare un cluster

Aggiorna tutti i nodi in poco tempo. Le versioni precedenti alla 0.13 non sanno leggere i
campi che un nodo più recente salva, quindi un nodo rimasto indietro può smettere di
controllare le sue applicazioni finché non viene aggiornato. Dalla 0.13 in poi i nodi
ignorano i campi salvati che non conoscono. OpsTend avvia da solo applicazioni altrove
solo quando il loro host esegue una versione in grado di fermare la loro vecchia copia.

## Eseguire i lavori in attesa ora, stanotte o a un'ora precisa

Nella pagina **Lavori**, un lavoro che attende un'approvazione o la finestra di manutenzione ha un pulsante **Esegui …**, e **Esegui tutti i lavori in attesa …** avvia tutti questi lavori in un blocco. Entrambi chiedono quando: **subito**, **nella prossima finestra di manutenzione** (con il suo orario reale) o **a un'ora precisa** nel fuso orario della finestra di manutenzione. Un'ora passata viene rifiutata.

- Vedi prima ogni lavoro con il suo bersaglio e il suo effetto. La conferma contiene esattamente questi lavori e le loro impronte: un lavoro cambiato o aggiunto nel frattempo viene saltato, e la risposta ne dà il motivo. I lavori falliti, in corso o conclusi non vengono toccati.
- Ogni lavoro mantiene i propri diritti di approvazione: ciò che non puoi approvare (modifiche solo per amministratori o solo per persone con accesso) viene saltato con il motivo.
- La tua scelta vale: le regole che mettono i lavori automatici nella finestra lasciano un lavoro che hai spostato dove l'hai messo. Il registro di audit annota chi ha scelto cosa (`job.start_at`).
- Spostare cambia l'ora, non chi ha approvato. Un lavoro approvato dalla policy resta suo, e la pagina mostra chi l'ha spostato («spostato da»). L'interruttore di emergenza trattiene un tale lavoro anche dopo che l'hai spostato. Per eseguirlo comunque, aprilo e approvalo tu: diventi tu chi l'ha approvato (`job.approve`) e viene eseguito.
- I lavori vengono eseguiti nell'ordine consueto, uno dopo l'altro quando toccano lo stesso bersaglio: ciò che ha approvato una persona passa prima di ciò che ha approvato l'automazione, altrimenti prima il più vecchio.

API: `GET /api/jobs/waiting` (l'elenco con le impronte), `POST /api/jobs/{id}/start` e `POST /api/jobs/start` con `{"when": "now" | "window" | "at", "at": "2026-12-20T02:30"}`. `POST /api/jobs/{id}/approve` funziona come prima.

Un lavoro che una persona ha preparato con un pulsante proposto da Zorec riporta **Preparato da Zorec** nella sua pagina e nella sua voce `job.preview` del registro (`drafted_by`); chi l'ha richiesto resta la persona. Cosa viene segnalato quando fallisce: [notifiche](../notifications.md).

## Un computer viene riavviato o aggiornato da solo

Un'attività che riavvia un computer, ne installa gli aggiornamenti o vi aggiorna OpsTend non inizia finché un'altra attività lavora su un'applicazione che vi si trova, e un'attività del genere non inizia finché il computer viene riavviato o aggiornato. Vale anche per le macchine virtuali: chi lavora su un'applicazione al loro interno lavora anche sulla macchina sottostante. Le attività su applicazioni diverse di uno stesso computer continuano in parallelo. Un'attività in attesa dice quale computer e quale attività aspetta. Ciò che una persona ha approvato non si mette in coda dietro le attività dell'automazione. Un'attività che ripristina un'applicazione dopo il guasto del suo computer aspetta solo il computer di destinazione. Se un riavvio deve avvenire adesso, la pagina dell’attività in attesa offre «Riavvia comunque»: un’attività a sé che approva solo una persona, dopo aver visto quali attività interrompe; prende il posto di quella in attesa. Per un aggiornamento questa scelta non c’è: termina l’attività che blocca.

Inoltre il computer stesso controlla subito prima di riavviarsi: se vi si stanno installando o aggiornando pacchetti, da OpsTend o da chiunque altro, rifiuta, l’attività dice perché e lì viene offerto lo stesso «Riavvia comunque». Un riavvio di OpsTend o del suo agente non interrompe un’installazione di pacchetti e, se un computer è rimasto installato a metà (per esempio per un’interruzione di corrente), OpsTend completa l’installazione prima della successiva e lo dice nell’attività. Se termini un'attività mentre uno dei suoi computer non risponde, quel computer non è più riservato per essa; gli altri lo restano finché il suo comando non è finito.

## Terminare un lavoro in corso

Un lavoro bloccato o molto lungo si può terminare dalla sua pagina (operatore; amministratore per i lavori riservati agli amministratori; solo una persona connessa, né un token né un'IA). Prima vedi cosa lascia: il passo in corso, cosa viene annullato, cosa resta. Finisce quando nessun suo comando è più in corso su una macchina – ogni comando ha il proprio limite di tempo –, così nessun altro lavoro agisce nel frattempo sulla sua destinazione. Il lavoro che un altro sistema fa da sé (un'attività su Proxmox, un aggiornamento su un altro nodo) non viene fermato. Il lavoro finisce come **terminato da te**; premendo di nuovo durante l'annullamento si ferma anche quello. Si fermano subito lo scaricamento di un'immagine di contenitore, la copia di un backup all'esterno e la scansione delle vulnerabilità di un'immagine. La copia rimuove da sé i dati di accesso temporanei e restituisce un accesso rinnovato all'archivio; il backup indica che quella copia è stata terminata, quelle precedenti restano. Se la copia non reagisce affatto, viene uccisa: i dati di accesso vengono rimossi, un accesso appena rinnovato si perde e devi accedere di nuovo a quell'archivio.

Un aggiornamento di OpsTend aspetta i lavori in corso che il suo riavvio interromperebbe. Un lavoro i cui passi proseguono dopo un riavvio (gli aggiornamenti di un host, un riavvio della macchina) non lo trattiene; la distribuzione o l'aggiornamento di un'applicazione sì.

Se lavori in corso hanno trattenuto un aggiornamento di OpsTend, l'aggiornamento fallito offre **Aggiorna comunque**: un lavoro a sé, che li nomina e che una persona approva. Termina prima esattamente quei lavori; quello non terminato dopo dieci minuti viene interrotto dal riavvio. Un lavoro che ha trattenuto più di un aggiornamento compare sotto **richiede te**.

## Quando un riavvio ha interrotto un aggiornamento

Un nodo che si riavvia nel mezzo dell'aggiornamento di un'applicazione la lascia in
`failed`. OpsTend la riavvia da sé, secondo la tua regola per i riavvii: da solo, o come
un lavoro che attende la tua approvazione. L'avvio dà prima i dati ai suoi container e
ricrea quelli mancanti; se manca un volume, non avvia nulla. Dopo tre avvii non riusciti,
chiede a te. Un'applicazione che hai fermato, una fallita per un altro motivo e una che un
altro lavoro ha modificato nel frattempo restano come sono. Ripristini e spostamenti
interrotti non ne fanno parte.

## Chi occupa la memoria di una macchina

La pagina di una macchina Linux dove gira l'agente di OpsTend mostra chi occupa la sua memoria: una barra con i servizi necessari, la produzione, i computer delle persone, ciò che OpsTend non conosce, test, usa e getta, memoria grafica (GTT), ciò che nessun processo spiega e la parte libera. Sotto c'è ciò che il kernel terminerebbe per primo oggi, con punteggio e correzione, e ciò che ha terminato per mancanza di memoria negli ultimi 30 giorni. Gli altri guardiani presenti (earlyoom, systemd-oomd) sono nominati. Zorec e i client MCP leggono le stesse cose con `memory_guard_status`.

La pagina mostra anche in anticipo che cosa verrebbe terminato per primo con l'ordine di OpsTend, e nomina ciò che protegge già la macchina (impostazioni di earlyoom, unità e script che fissano l'ordine, limiti sugli slice).

Dove un vostro timer imposta già quest'ordine, la pagina mostra che cosa cambierebbe prendendolo in carico: per ogni ospite il valore attuale e quello che OpsTend imposterebbe (di un ospite fermo non c'è un valore misurato), e ciò che OpsTend non conosce, che resterebbe una voce propria. È un'anteprima di quel momento; guardarla non modifica nulla. **Prendi in carico** avvia un lavoro che approva una persona: allora è il timer di OpsTend ad applicare l'ordine al posto del tuo. I tuoi file restano intatti (una copia è conservata in `/etc/opstend/memory-guard/replaced/`), il tuo timer viene solo disattivato ed earlyoom continua con le tue impostazioni; lì OpsTend non lo gestisce. Ogni valore che OpsTend non darebbe da sé viene mantenuto, se non lo escludi. In ogni momento agisce esattamente uno dei due ordini, anche dopo un arresto anomalo o un riavvio, e se l'ordinatore di OpsTend fallisce viene riattivato il tuo. Se riattivi il tuo timer a mano, la scelta è rispettata: OpsTend non scrive nulla e la pagina lo dice. **Torna indietro** ripristina la tua configurazione. Un valore mantenuto vale solo per quel percorso completo sulla macchina, mai dentro un guest o un container; per una sessione o un'esecuzione temporanea vale per la sua cartella (`session-*.scope`). Non si può rilevare una configurazione la cui riga di avvio nomina un file che non viene né eseguito né letto come script o impostazioni (un registro, per esempio). Se il tuo servizio non parte al ritorno, l'ordine di OpsTend resta in vigore e il job lo dice.

Guardare non cambia nulla sulla macchina. Le righe di comando non vengono lette. Ciò che OpsTend non riesce a leggere è indicato come non noto ([progetto, in inglese](../design-memory-guard.md)).

### Impostare l'ordine

**Impostare l'ordine di OpsTend** nella pagina (e il lavoro che OpsTend propone una volta per macchina tra i rilievi) stabilisce che cosa il kernel termina per primo quando la memoria finisce: i servizi necessari e i servizi di base della macchina per ultimi, poi la produzione, i computer delle persone, ciò che OpsTend non conosce (resta come lo ha il kernel), il lavoro di prova, e per primo il lavoro usa e getta. Il lavoro aspetta sempre una persona, anche con l'approvazione automatica. Se rifiutato, non viene riproposto. Annulla, o **Togliere l'ordine di OpsTend**, rimette i valori di prima. Finché è impostato, OpsTend tiene aggiornato, senza un nuovo lavoro, l'elenco di ciò che ha creato esso stesso (applicazioni, sandbox); ogni modifica è nel registro.

Un servizio di base è uno portato da un pacchetto (senza elenco di nomi), per esempio cron, il journal o i servizi di Proxmox. Se occupa più del 5 % della memoria e più di 512 MiB, o usa la scheda grafica, viene lasciato com'è, così un servizio fuori controllo si trova comunque.

Una macchina in cui una unit, uno script o le impostazioni di earlyoom stabiliscono già un ordine del genere viene lasciata com'è, così come una senza systemd.

Ciò che OpsTend vi avvia e poi elimina (compilazioni, controlli delle immagini, copie di prova di aggiornamenti, ripristini e revisioni) riceve inoltre **un limite di memoria comune**: senza una scelta, un quarto della memoria, almeno 8 GB e su macchine piccole al massimo la metà, senza swap. Oltre, il kernel termina solo qualcosa dentro quel gruppo e la voce lo dice. Una compilazione o copia che da sola richiede più della metà del limite gira fuori, come prima. Non viene rifiutato nulla. La pagina della macchina indica il limite e lo cambia con un job (un altro valore, nessuno o di nuovo quello di OpsTend); una macchina su cui l’ordine era già attivo lo riceve così. Non limita le sandbox installate da una persona, né le VM e i container della macchina, né la memoria grafica. Serve Podman con i gruppi gestiti da systemd; altrimenti non c’è.

Sulla macchina vengono scritti `/etc/opstend/memory-guard.json`, un piccolo programma in `/usr/local/lib/opstend-memory-guard/` che un timer esegue ogni 30 secondi, e un drop-in per i servizi di OpsTend. Il timer non ha bisogno né dell'agente né di OpsTend, quindi l'ordine resta anche senza di loro. Per toglierlo a mano:

```sh
sudo systemctl disable --now opstend-memory-rank.timer
sudo /usr/bin/python3 /usr/local/lib/opstend-memory-guard/rank.py restore
sudo rm -r /usr/local/lib/opstend-memory-guard /etc/opstend/memory-guard.json \
  /etc/systemd/system/opstend-memory-rank.{service,timer} \
  /etc/systemd/system/opstend{,-agent}.service.d/50-memory-guard.conf \
  /etc/systemd/system/opstend-throwaway.slice
sudo systemctl daemon-reload
```

### La guardia anticipata

Senza di essa agisce solo il kernel, quando non resta nulla. **Aggiungere la guardia anticipata** (proposto dove l'ordine di OpsTend è impostato, e una volta come lavoro tra i rilievi) lascia che [earlyoom](https://github.com/rfjakob/earlyoom) agisca un po' prima, nello stesso ordine: prima chiede a ciò che viene per primo di chiudersi, poi lo termina. Il lavoro aspetta sempre una persona. Installa il pacchetto dove manca e scrive le sue impostazioni accanto alle tue; una macchina dove earlyoom è già configurato (anche con una unit o un drop-in propri), o dove girano systemd-oomd o nohang, viene lasciata com'è. Un lavoro fallito o rifiutato non viene riproposto da solo; il pulsante resta.

Le soglie sono calcolate una volta per la macchina, all'attivazione, dalla memoria occupata in quel momento: chiede al 5 % della memoria (almeno 2 GiB) e termina al 2 % (almeno 1 GiB), entro il limite di earlyoom del 10 % e del 5 %. La pagina e il lavoro dicono a circa quanto. Memoria grafica (GTT) che cresce dopo, o altri grandi cambiamenti di ciò che è occupato, lo fanno agire più tardi; spegnilo e riaccendilo per ricalcolare le soglie. Agisce solo quando anche lo swap è quasi pieno (meno del 90 % libero), così prima si sposta nello swap ciò che si può ancora spostare.

**Togliere la guardia anticipata** rimuove le impostazioni di OpsTend; il pacchetto resta installato e il suo servizio gira o no come prima. A mano:

```sh
sudo rm /etc/systemd/system/earlyoom.service.d/opstend.conf /etc/opstend/memory-guard-early.json
sudo systemctl daemon-reload
sudo systemctl restart earlyoom   # or, if it was off before: sudo systemctl disable --now earlyoom
```

### Che cosa è stato terminato

La pagina della macchina elenca che cosa è stato terminato per mancanza di memoria negli ultimi 30 giorni, dal kernel o dalla guardia anticipata, e dice se la macchina aveva esaurito la memoria o se una parte ha raggiunto il proprio limite. OpsTend conserva gli ultimi 20 per macchina, il registro di audit ha ogni gruppo e un messaggio per macchina ne riferisce, al massimo uno ogni sei ore per la stessa applicazione e, salvo che sia colpito di nuovo un servizio di sistema o la produzione, uno all’ora per macchina (il successivo dice quanti altri ce ne sono stati); il lavoro di prova e usa e getta finisce solo nel registro. Un'applicazione terminata nell'ultima settimana lo dice sulla propria pagina. Si conservano solo il nome del processo, la dimensione, l'ora e a che cosa apparteneva, mai una riga di comando. A che cosa apparteneva un processo terminato dalla guardia anticipata è noto solo finché l'ordine di OpsTend è impostato. La riga di registro della guardia anticipata contiene anche la riga di comando; per questo se ne prende un nome solo per un processo che OpsTend aveva visto in esecuzione con quel nome, altrimenti si dice che il processo non è noto. Il messaggio e la pagina nominano anche i tre gruppi che occupavano più memoria subito prima (guest, container, unit o sessioni di accesso), quanto è cresciuto ciascuno nell'ora precedente, contando la memoria grafica presa dal sistema (AMD). Se l'ordine di OpsTend non è attivo o allora non guardava, viene detto che non si sa. Un guest o un'applicazione ancora fermi per questo compaiono in ciò che richiede la tua attenzione con la causa e un job per riavviarli, che avvia solo una persona; un guest viene prima di ciò che gira su di esso, e gli altri avvisi al riguardo nominano la causa. Prima di avviare, il job misura di nuovo la memoria libera e non fa nulla se è troppo poca (quanto serve all'avvio più il livello della guardia anticipata come riserva); **Avvia comunque** sul job fallito prepara un solo avvio senza quel controllo. Con il ballooning o un fabbisogno sconosciuto viene detto, non indovinato. L'avviso sparisce appena l'elemento torna in esecuzione, comunque sia stato avviato, o una persona lo ha fermato. Nulla parte da solo.

## Certificati

I nodi rinnovano da soli i propri certificati (vedi [sicurezza](sicurezza.md#certificati-del-cluster-e-rimozione-di-macchine)).
**Le versioni fino alla 0.11 non lo facevano mai:** un cluster configurato con esse smette
di funzionare 90 giorni dopo. Aggiorna ogni nodo prima di allora. `sudo openssl x509
-enddate -noout -in /var/lib/opstend/cluster/node.crt` mostra la data. Per rinnovare
prima, imposta `cluster.renew_within_days: 90` su un nodo, attendi due minuti, poi
rimuovi la riga e riavvia.

## Il backup di OpsTend stesso

Configuralo subito dopo l'installazione: **Impostazioni → Backup di OpsTend**. Senza di
esso, perdere la maggior parte dei controller significa configurare tutto da capo. Se
tutte le tue macchine sono in un unico luogo, configura anche uno [storage fuori dalla
flotta](backup.md#fuori-dalla-flotta): la copia più recente di OpsTend va allora lì
insieme ai backup delle tue applicazioni. Vedi
[ripristino dopo un disastro](ripristino-dopo-disastro.md).

## Requisiti

Misurato su un'installazione con una sola macchina e 1 GB di memoria:

- **OpsTend** stesso (app web, automazione e agente root) usava circa 250 MB: il servizio
  circa 180 MB, l'agente circa 75 MB. Un controller di una flotta più grande ne usa di più
  (circa 350 MB misurati su uno con diverse macchine e applicazioni).
- **OpenBao**, il servizio di segreti che OpsTend esegue, usava circa 25 MB una volta
  aperto e meno di 50 MB al massimo con centinaia di segreti; OpsTend gli riserva 128 MB
  ([dettagli](segreti.md#memoria-e-installazioni-piccole)).
- **Una macchina con 1 GB** esegue quindi OpsTend e OpenBao. Prevedi in più la memoria
  delle tue applicazioni; OpsTend mette un'applicazione solo su un host che ha spazio per
  lei.
- Disco: OpsTend ha bisogno di qualche centinaio di MB; i dati di OpenBao restano a pochi
  MB.

## Installare

```sh
curl -fsSL https://github.com/grethel-labs/opstend/releases/latest/download/install.sh | sudo sh
```

L'installer rileva architettura, distribuzione e sistema di init, verifica la versione
(checksum; firma Sigstore se `cosign` è installato), installa in
`/opt/opstend/releases/<version>` con un proprio Python (su x86 a 32 bit, per cui non ne
viene pubblicato nessuno, con il Python 3.12 o più recente della distribuzione), crea
l'utente `opstend` e avvia `opstend` e `opstend-agent`. Eseguirlo di nuovo aggiorna e
conserva la versione precedente per tornare indietro. Opzioni: `--version X`,
`--join <code>`, `--apply <file>`, `--name`, `--address`, `--demo`, `--wheel <file>`
(senza internet), `--no-service`.

Gli strumenti che gli servono e che non trova (come `curl`, oppure `checkupdates` e
`fakeroot` su Arch Linux) arrivano dal gestore di pacchetti della distribuzione. Arch
Linux supporta solo aggiornamenti completi, quindi lì aggiorna l'intero sistema
(`pacman -Syu`). Dove gira firewalld (di default su openSUSE, Fedora e loro parenti),
l'installer apre in modo permanente la porta 8443 (app web) e la porta 47471 (cluster);
senza di esse di una macchina collegata non si saprebbe mai nulla.

Alla fine mostra un **link di configurazione** con il codice di configurazione monouso e
l'impronta del certificato web del nodo.

## Primo avvio

Apri il link di configurazione. Scegli che cosa deve essere questa macchina:

- **Un nuovo OpsTend** – crea l'account amministratore. Questa macchina avvia il
  cluster. OpsTend esegue poi da solo il suo servizio di segreti, OpenBao, su un host
  adatto - non devi fare nulla; oppure spunta **Usa invece il mio OpenBao o Vault**
  ([segreti](segreti.md)).
- **Collega al mio OpsTend esistente** – incolla un codice di connessione dal tuo
  OpsTend (**Cluster e ruoli → Collega un nodo**, valido una volta per 30 minuti). La
  macchina si riavvia come membro; accedi con il tuo account esistente.

Il codice di configurazione protegge una macchina nuova: senza di esso nessun altro nella
rete può appropriarsene o collegarla altrove. `sudo opstend setup-code` lo mostra di
nuovo. Smette di esistere una volta configurata la macchina.

### Altri modi per collegare una macchina

| Da | Come |
| --- | --- |
| Il tuo OpsTend, macchina già installata | **Host → +** la trova («in attesa di essere collegata»); conferma l'impronta del suo certificato e inserisci il suo codice di configurazione |
| Il tuo OpsTend, niente installato | **Host → +** la installa via SSH, vedi sotto |
| Il terminale della nuova macchina | il comando di installazione da **Collega un nodo** (`install.sh --join …`) |
| Un file | `install.sh --apply setup.yaml`, oppure `opstend apply` – vedi [reference/apply.md](../reference/apply.md) |
| Uno script | `POST /api/onboarding/connect` con un token API – vedi [reference/api.md](../reference/api.md) |

## Aggiungere host nell'app web

**Host → +** è la via normale. Due scelte:

- **Nella mia rete:** OpsTend cerca nelle reti private che conosce. Scegli un risultato,
  conferma l'impronta mostrata (confrontala con la console dell'host) e inserisci una
  volta delle credenziali.
  - *Linux:* OpsTend si installa via SSH e aggiunge il nodo al cluster.
  - *Proxmox VE:* inserisci una volta la password di root. OpsTend crea il ruolo
    `OpsTend`, l'utente `opstend@pve` e un token API, e conserva solo il token (cifrato).
    Il ruolo ha tutti i privilegi di Proxmox VE 9.2 (gli stessi del ruolo integrato
    `Administrator`), come deciso, così OpsTend può gestire Proxmox nel suo insieme. Un
    ruolo creato da una versione precedente ne ha meno: la scansione di sicurezza dice
    quali mancano e, su un server Proxmox VE su cui gira OpsTend, l’autogestione propone
    un’operazione che dà al ruolo tutti i privilegi con lo stesso comando root fisso
    (un’operazione per sistema Proxmox). Il comando crea un nuovo token per OpsTend e
    mantiene quello precedente; OpsTend salva il nuovo, verifica il ruolo con esso e solo
    dopo rimuove il precedente (`opstend proxmox-token --prune`). Questa operazione attende sempre una
    persona, qualunque cosa dicano le impostazioni di automazione, e la sua anteprima
    nomina i privilegi che aggiunge.
  - *Proxmox VE sotto un nodo OpsTend* (OpsTend installato sul server Proxmox stesso) non
    richiede password: OpsTend vi riconosce Proxmox VE e propone di usarlo come sistema
    Proxmox, come lavoro di servizio di sistema (**Impostazioni → Automazione → Installare
    e riparare i servizi di sistema**). Il comando root fisso `opstend proxmox-token` crea
    lo stesso ruolo, lo stesso utente e lo stesso token; il certificato fissato viene da
    `/etc/pve`. I suoi pacchetti contano una volta sola, dove OpsTend li installa.
- **Host esterno** (un VPS, un server in un'altra sede): OpsTend cerca prima il suo
  servizio VPN. Se non c'è, ne crea uno sul nodo meglio posizionato (cablato, collegamento
  veloce, capacità libera; i motivi vengono mostrati) e poi vi collega il nuovo host.

Zorec può aprire la pagina dalla chat e compilare gli indirizzi e i nomi utente SSH
noti. Il nome breve dell’host è il nome predefinito del nodo OpsTend. Per verificarlo o
modificarlo prima dell’installazione, scegli **Suggerisci un nome per il nodo**.
In **Cluster e ruoli**, Zorec può aprire la finestra per modificare o rimuovere un nodo.
Controlla e conferma l’anteprima nell’app. Script e programmi di IA possono usare
[autorizzazioni per operazione e host](../mcp.md#manage-hosts).

Password e chiavi private servono solo per quel compito. Non vengono mai salvate. Puoi
anche copiare un comando di una riga ed eseguirlo tu stesso sull'host.

### La VPN delle sedi

Semplice **WireGuard** nel kernel. Un nodo *hub* la fornisce, con un indirizzo virtuale
nella tua LAN e la sua chiave nella cassaforte. Se il tuo router non ha un port forwarding
e l'host esterno ha un indirizzo pubblico, è il tuo lato a chiamare verso l'esterno, così
sul router non cambia nulla.

| Opzione | Perché no (per questo compito) |
| --- | --- |
| Tailscale | richiede il servizio di coordinamento di Tailscale e un account |
| Headscale / NetBird | self-hosted, ma richiedono un server di coordinamento (NetBird anche un provider di identità e dei relay) che deve essere raggiungibile dall'esterno e ad alta disponibilità |
| Nebula | richiede un lighthouse raggiungibile pubblicamente e una propria autorità di certificazione |
| **WireGuard** | una piccola interfaccia del kernel per host, nessun servizio in più; OpsTend gestisce già chiavi, indirizzi e failover per cui gli altri aggiungono un server |

WireGuard da solo non fa NAT hole punching: un lato ha bisogno di un indirizzo
raggiungibile o di un port forwarding. Se entrambi i lati sono dietro NAT, usa un VPS come
hub o una delle opzioni sopra.

**Che cosa può raggiungere un host esterno:** per impostazione predefinita **solo
OpsTend** (l'app web, porta 8443, e la porta del cluster 47471 dei tuoi nodi). Nient'altro
nella tua rete, nemmeno altri servizi sul nodo VPN. Consenti **Tutta la mia rete** per host
solo a host di cui ti fidi come dei tuoi, ad esempio una seconda sede. Puoi cambiarlo in
**Rete → VPN** (un'operazione con anteprima).

SSH, OpenBao e il servizio dei dati sulle vulnerabilità sui tuoi nodi restano quindi chiusi
per un host del genere, di proposito. Un host *gestito* non ne ha mai bisogno: SSH va dalla
tua rete all'host, mai al contrario; i dati sulle vulnerabilità li consulta il nodo che
guida; e un segreto che l'host non può leggere da solo in OpenBao glielo passa il nodo che
guida, per quel solo passo.

Sull'host, OpsTend passa le impostazioni di WireGuard a `wg` tramite un file di breve durata
che solo root può leggere, in `/etc/wireguard`. È la cartella che il profilo AppArmor di
Ubuntu per `wg` consente, quindi il profilo resta applicato. Se WireGuard rifiuta le
impostazioni, il passo mostra che cosa ha risposto `wg` (le chiavi non vengono mai ripetute).

### La tua VPN al suo posto

Per un host esterno, scegli come raggiunge la tua rete:

| Scelta | Tu fornisci | OpsTend fa |
| --- | --- | --- |
| La VPN di OpsTend (predefinita) | niente | crea o riusa il suo hub WireGuard, limita l'host a OpsTend |
| Il mio server WireGuard (wg-easy, un container o una VM WireGuard, OPNsense, Fritz!Box …) | la configurazione client che il tuo server ha creato per questo host | la applica con lo stesso comando root verificato; rifiuta `PostUp`/`PreDown`/`Table`/`SaveConfig`; restringe `0.0.0.0/0` alla tua LAN |
| Già collegato (NetBird, Tailscale, OpenVPN, ZeroTier …) | l'indirizzo dell'host in quella VPN | niente sulla VPN |

Scegli **quanto ti fidi**: *gestito* (il predefinito) si limita a eseguire;
*completamente fidato* può ricevere un voto e prendere in carico applicazioni. Un cluster
fatto solo di server in affitto ha bisogno di membri fidati per sopravvivere alla perdita
di uno di essi ([configurazioni](../reference/scenarios.md)).

Prima che l'host entri, OpsTend controlla **entrambe le direzioni**: il nuovo host
raggiunge la porta del cluster (47471) e la porta web (8443, necessaria per entrare) di
ogni nodo, e la tua rete raggiunge la porta SSH dell'host. La porta del cluster verso il
nuovo host non può ancora essere controllata, perché lì non ascolta nulla prima che entri.
Se un controllo fallisce, OpsTend dice quale indirizzo manca – per una VPN mesh di solito
una rotta di rete o un peer di routing per la tua LAN, per il tuo server WireGuard una
rotta verso la sua rete dei client. Chi può raggiungere cosa è poi compito della tua VPN;
le regole firewall di OpsTend valgono solo per la sua VPN.

Se OpsTend vede un server VPN tra le tue VM e i tuoi container (wg-easy, NetBird,
Tailscale, Headscale …), lo segnala. La stessa scelta esiste in `opstend apply`
(`vpn.type`).

L'hub può essere **spostato** in **Rete → VPN** (i tunnel restano attivi). Se il suo nodo
si guasta, il cluster lo sposta da solo. I nodi esterni non votano mai nel cluster.

## Dove gira un'applicazione

OpsTend sceglie l'host con più margine, a meno che tu ne indichi uno. Un host accetta
un'applicazione quando ha la memoria, la CPU, l'architettura di processore giusta e i
dispositivi richiesti, e quando le porte pubblicate dall'applicazione sono libere. Prima
di proporre un host, OpsTend gli chiede che cosa è già in ascolto: un programma come
`sshd` su tutti gli indirizzi dell'host (`0.0.0.0`) blocca quella porta su ognuno, anche
sull'indirizzo fisso di un'applicazione; un programma su un solo indirizzo blocca solo
quello.

- La CPU di un'applicazione è un tetto, non una quota propria. Una macchina piccola
  accetta un'applicazione che chiede tante CPU quante ne ha la macchina, finché c'è
  memoria libera.
- Se nessun host va bene, il messaggio dice di che cosa ha bisogno l'applicazione e che
  cosa manca a ciascun host, per esempio *solo 475 MB di memoria liberi, 1024 MB
  necessari*. Un host non ancora misurato lo dice, invece di essere dichiarato pieno.
- Se una porta è occupata, il messaggio indica la porta e il programma che la tiene, e che
  cosa puoi fare: scegliere un altro host, dare all'applicazione un indirizzo fisso (le
  sue porte sono allora solo sue) oppure far usare al programma un'altra porta o un solo
  indirizzo, per esempio `ListenAddress` in `sshd_config`. Non si taglia nulla: un'applicazione
  non parte mai su una porta occupata.
- Una porta che ogni host gestito usa per sé (22 per SSH, 8443 e 47471 per OpsTend) viene
  pubblicata invece su una porta libera da 20000 in poi, dove Podman pubblica
  sull'indirizzo dell'host; un'applicazione con un indirizzo fisso mantiene la propria. Un
  nuovo Gitea riceve quell'indirizzo e quella porta, così il suo indirizzo di clonazione è
  corretto (le sue impostazioni *Indirizzo per clonare via SSH* e *Porta per clonare via
  SSH*). Uno spostamento o un ripristino su un altro host le aggiorna finché contengono
  ancora ciò che OpsTend ha scritto, e il lavoro lo dice prima; i cloni esistenti hanno
  bisogno del nuovo indirizzo. Un Gitea installato prima mantiene ciò che dice la sua
  configurazione.
- Gitea del catalogo risponde a SSH con il proprio server (`START_SSH_SERVER`): lo `sshd`
  dell'immagine richiede un diritto (`SYS_CHROOT`) che le applicazioni non ricevono.
  Gitea avvia quel server solo dopo la prima configurazione nel browser. Fino ad allora
  OpsTend non richiede una risposta via SSH e la pagina dell'applicazione dice di terminare
  la configurazione; poi controlla SSH e segnala se non risponde.

### Un host con ufw

ufw rifiuta ciò che viene inoltrato e ciò che arriva da una rete di container: le porte pubblicate non sono raggiungibili da altri computer e i container non possono risolvere nomi né raggiungere nulla all'esterno. firewalld non ne ha bisogno: Podman gli comunica le sue reti.

Dove ufw è attivo, il job che installa un'applicazione (o ne applica le regole di rete) indica che cosa apre per essa: la risoluzione dei nomi, le sue porte pubblicate e, se ha accesso a internet, la sua uscita. Si apre solo se una persona approva il job; una regola di approvazione non apre nulla. Per un'applicazione installata prima, la sua pagina dice che cosa non funziona e offre un job che copre tutte le applicazioni in questa situazione sull'host.

Ciò che è approvato sono l'applicazione e le sue porte, non un indirizzo: le regole seguono le sue reti quando vengono ricreate e spariscono con esse. Portano il commento `opstend-app <application>`. Una tua regola, che consente o rifiuta la stessa cosa, resta com'è, e vengono rimosse solo le regole con quel commento.

L'approvazione segue l'applicazione. Quando viene spostata o ripristinata su un altro host con ufw, il job dice che cosa viene aperto lì; un ripristino dopo il guasto di un host apre lì le stesse cose, mai di più, e lo dice. Sull'host lasciato le regole spariscono quando vi viene rimossa la vecchia copia.

## Le immagini quando un’applicazione viene rimontata

Cambiare la rete o i collegamenti di un’applicazione, isolarla e riaprirla sostituisce i suoi container. OpsTend scarica prima le immagini mancanti, mentre i vecchi container sono ancora in funzione, con Podman e nelle macchine virtuali come nei container Proxmox. Se una non si può avere, il lavoro dice perché e non cambia nulla. Un’immagine già presente sul server con il suo digest non viene richiesta di nuovo, quindi un cambio del genere funziona anche quando il registro non è raggiungibile. L’isolamento di un’applicazione non aspetta mai prima un registro.

## Il limite di memoria di un'applicazione

Nella pagina dell'applicazione, sotto Impostazioni, c'è il limite di memoria di ogni servizio. Una modifica è un lavoro che dice il valore vecchio e quello nuovo, viene prima provata su una copia e riavvia l'applicazione.

- Un limite più alto è accettato solo finché il server ha memoria libera per le applicazioni. Se la copia non sta accanto all'applicazione in funzione, la modifica si può fare senza la prova; la approva una persona, e il backup fatto subito prima è la via di ritorno.
- Un limite più basso viene applicato solo se l'applicazione supera la prova sulla copia. Con poca memoria un'applicazione spesso non va in crash, si blocca soltanto; se la copia non la supera, quindi, non cambia nulla, anche in un container Proxmox, dove la copia non ha internet. Dove non si può fare una copia, nessun servizio riceve meno di quello che usa adesso, o meno del valore proposto se il suo uso non si può leggere. Se poi l'applicazione resta senza memoria, la sua diagnosi nomina la scelta. Se la copia di un container Proxmox fallisce solo perché non ha internet, sposta l'applicazione in Podman, modificala lì e riportala indietro.
- Un aggiornamento della descrizione dell'applicazione e un ripristino conservano il limite scelto. «Ripristina il valore proposto» torna al valore che l'applicazione suggerisce.
- Lo sceglie solo una persona, non un programma di IA. Zorec può compilare il campo; il pulsante lo premi tu.
- Le applicazioni con una macchina virtuale propria non si possono ancora modificare.

## La porta di un'applicazione

Nella pagina dell'applicazione, sotto Impostazioni, a ogni porta pubblicata si può dare un altro numero sul server, oppure riportarla a quella proposta dall'applicazione. All'interno l'applicazione mantiene la sua porta.

- Una modifica della sola porta è un lavoro che nomina la porta vecchia e quella nuova. Non si prova alcuna copia e i dati non vengono toccati: l'applicazione si ferma per un momento e, se la nuova porta non risponde, torna quella vecchia.
- I segnalibri e le app su telefoni o televisori che usano la vecchia porta hanno bisogno di quella nuova. Se l'applicazione è pubblicata, lo stesso lavoro aggiorna l'ingresso pubblico; i collegamenti nelle pagine di OpsTend e il monitoraggio si adeguano da soli.
- Le applicazioni che usano questa vengono ricollegate da passi dello stesso lavoro. Se uno fallisce, la nuova porta resta, il lavoro nomina l'applicazione e OpsTend lo propone di nuovo.
- Una porta che qualcos'altro occupa sull'host viene rifiutata prima che il lavoro sia creato. La porta la sceglie solo una persona, non un programma di IA.
- Non ancora modificabili: l'ingresso pubblico, il servizio di accesso, la gestione dei segreti, i dati sulle vulnerabilità, i motori IA e le applicazioni in un contenitore Proxmox o con una macchina virtuale propria. Un'applicazione con una porta scelta può passare lì solo dopo aver ripristinato la porta.

## Rimuovere un'applicazione e ritrovare i suoi dati

Rimuovendo un'applicazione i suoi dati restano se non li elimini: le cartelle dei dati, i backup,
le password e, se ha una macchina virtuale propria, quella macchina, spenta e che non si avvia
con il suo server. Il lavoro di rimozione dice che cosa va via e che cosa resta.

In **Applicazioni**, **Dati conservati** mostra che cosa c'è ancora, con il computer, la macchina
e da quando. **Installa di nuovo**, o installare un'applicazione con lo stesso nome, riprende quei
dati com'erano: la stessa versione, le stesse impostazioni e password, sullo stesso computer.
Cambiale dopo. Solo l'indirizzo fisso può essere nuovo. Per iniziare senza i dati scegli un altro
nome. **Elimina dati** li cancella per sempre; se vanno via anche i backup viene chiesto a parte. Se restano,
l'applicazione rimane nell'elenco con loro: installane una con lo stesso nome e ripristina un
backup nella sua pagina. Riceve le password create da OpsTend; quella digitata la digiti di nuovo
e il ripristino avvisa se è diversa. Nessuna regola di conservazione elimina questi backup, solo tu.

Una macchina virtuale creata da OpsTend a cui nessuna applicazione punta più viene nominata
quando installi con il suo nome. Viene ripresa solo se l'ha creata questa flotta e al massimo un
gruppo di vecchie password può appartenerle, e solo quando lo chiede una persona.

## Dati sovrascritti da un ripristino senza salvataggio

**Ripristina senza prima salvare** (nella pagina dell'applicazione, sotto **Backup**) non fa un backup di ciò che c'è ora. OpsTend ne conserva comunque una copia per 7 giorni sul server su cui è in esecuzione l'applicazione. Il job dice prima dell'approvazione se c'è spazio per la copia; se l'ha promessa e non può farla quando viene eseguito, non cambia nulla. La pagina elenca le copie, con **Rimetti** ed **Elimina ora**. Non entrano in nessun backup, copia di prova o spostamento: dopo uno spostamento la copia resta sul vecchio server fino alla fine della settimana. Per le applicazioni in contenitori Proxmox o in macchine virtuali proprie non si conserva alcuna copia.

Un ripristino che ha sovrascritto più volumi (per esempio database e file) conserva una copia di ciascuno; nella pagina sono una sola voce e tornano solo insieme, altrimenti l'applicazione avrebbe uno stato mai esistito. **Rimetti** crea un job da approvare come gli altri. Ferma l'applicazione, conserva per 7 giorni ciò che contiene ora se c'è spazio (il job lo dice), rimette la copia e riavvia l'applicazione se era in esecuzione. Se non si avvia, il job lo dice e nomina le copie. A mano, rimettere tutte le copie di quel ripristino prima di avviare l'applicazione. Lo stesso a mano: fermare l'applicazione in OpsTend, poi sul suo server, con l'identificativo dell'applicazione come `APP` e il nome dei dati (lo mostra la pagina) come `NAME`:

```sh
sudo podman volume ls --filter label=opstend.aside=APP     # the kept copies
sudo podman ps --all --format '{{.Names}} {{.Mounts}}'      # which volume belongs where
sudo opstend volume-aside-back opstend-aside-ID opstend-APP-NAME --replace
```

Ciò che il volume contiene ora viene sostituito; la copia resta. I file passano nell'intervallo di utenti del contenitore dell'applicazione, anche se è cambiato dopo la copia. Poi avviare l'applicazione in OpsTend.

## Spostare applicazioni

Nella pagina di un'applicazione scegli **Sposta su un altro host**. OpsTend prepara il
nuovo host e copia i dati mentre l'applicazione gira, la ferma solo per le ultime
modifiche, la avvia sul nuovo host ed esegue i suoi controlli. Se un passo fallisce,
torna a girare sul vecchio host. I vecchi volumi restano lì come copia di sicurezza.

- Dai a un'applicazione della LAN un **indirizzo fisso** perché mantenga lo stesso
  indirizzo da uno spostamento all'altro.
- L'interruzione è il tempo che l'applicazione impiega a fermarsi e ad avviarsi.
  Un'applicazione che ignora il segnale di arresto viene terminata dopo 30 s; di solito
  continua a rispondere fino ad allora.
- Non è una migrazione a caldo della memoria: le connessioni aperte cadono. Per VM senza
  alcuna interruzione usa la migrazione di Proxmox.
- Su entrambi gli host deve girare OpsTend, e le applicazioni con percorsi diretti verso
  altre applicazioni non possono essere spostate.

Una macchina virtuale su un host con libvirt ha bisogno anche di `qemu-img` e di uno
strumento che crea il disco cloud-init (`genisoimage` o `xorriso`). Se ne manca uno,
l'offerta e l'anteprima indicano il pacchetto da installare prima.

Una macchina virtuale su libvirt sta dietro la rete `default` di libvirt, che traduce gli
indirizzi: la raggiunge solo il suo server. Il server inoltra quindi alla macchina ogni porta
TCP dell’applicazione destinata alla rete locale o al pubblico, sia che l’applicazione vi sia
stata spostata sia installata direttamente. Ascolta sullo stesso indirizzo e sulla stessa porta
usati per un contenitore su quel server. Apre quella porta in firewalld o ufw e la richiude
quando l’applicazione se ne va; una regola che c’era già resta. Le proprie regole nftables non
vengono modificate: OpsTend indica le porte da accettare. L’indirizzo della macchina è
riservato nella rete di libvirt, e la rete si avvia da sola. Le porte UDP, e un’applicazione con
un indirizzo proprio, non sono raggiungibili da altri computer in una macchina libvirt;
l’anteprima lo dice.

La macchina è anche un nodo della tua flotta, e dietro quella rete potrebbe raggiungerla solo
il suo server. Per questo il server inoltra una porta da 47500 a 47599 alla porta di cluster
della macchina, e gli altri nodi la raggiungono lì, chiunque di loro guidi. Passano solo gli
indirizzi dei tuoi nodi: l’inoltro chiude ogni altra connessione, e un firewalld o ufw attivo
viene aperto solo per quegli indirizzi. Un nodo che entra o esce viene aggiunto alla lista o
tolto. Anche la prima configurazione di una macchina nuova parte dal suo server, quindi
nessuna porta SSH viene aperta sulla rete. Il server ha bisogno di una versione di OpsTend
che lo sappia fare. Il leader riprova ogni cinque minuti una via che funziona; dopo tre
tentativi falliti chiede al server di prepararla di nuovo. Finché non riesce a passare, la
pagina del nodo lo dice.

Un’applicazione spostata in una macchina virtuale di Proxmox VE mantiene le sue porte su quel
server allo stesso modo. La macchina riceve il suo indirizzo via DHCP: riservalo nel tuo router,
altrimenti l’applicazione non sarà più raggiungibile quando l’indirizzo cambia.

**L'installazione in una macchina virtuale Proxmox VE** richiede alcuni minuti; la pagina del
processo dice che cosa si sta aspettando e, dopo tre minuti senza risposta, i motivi frequenti. La
macchina riceve l'indirizzo tramite DHCP, a meno che non ne indichi uno fisso con il prefisso; il
gateway è quello del server, a meno che non ne nomini un altro. Un indirizzo già in uso o non
adatto alla rete viene rifiutato prima di creare qualsiasi cosa. Se una prima installazione di
questo tipo fallisce e non ne resta nulla, installa di nuovo con lo stesso nome.
OpsTend non crea mai una seconda macchina con lo stesso nome. Se l'installazione non riuscita ne ha lasciata una incompleta, reinstallando si propone di eliminarla prima: l'attività ne indica il numero e attende sempre una persona.

**Seguire un nuovo indirizzo.** Una macchina virtuale creata da OpsTend con libvirt riceve il
suo indirizzo via DHCP. Quando cambia, la flotta la segue: il server della macchina deve aver
visto il nuovo indirizzo sulla sua scheda di rete, e il nodo deve rispondere lì con il
proprio certificato e non più a quello vecchio. Nella stessa rete avviene da sé, nell’area
«Seguire il nuovo indirizzo di una macchina» di Impostazioni → Automazione: se la imposti su chiedere, il lavoro ti aspetta.
Un’altra rete, più di un candidato, cambi ripetuti o un indirizzo che hai scritto nella
configurazione del nodo aspettano sempre una persona, e un indirizzo che la flotta conosce
come altro non viene mai adottato. Il lavoro punta la flotta e le porte inoltrate al nuovo
indirizzo e lo scrive nel file di configurazione del nodo. Una flotta di un solo nodo segue
il proprio indirizzo solo se quello vecchio non è più su nessuna interfaccia e ce n’è
esattamente un altro nella stessa rete. Le macchine su Proxmox VE non vengono seguite:
riserva il loro indirizzo nel router.
Un’applicazione in esecuzione nella macchina viene reinstallata dallo stesso lavoro se è ancora in ascolto solo sul vecchio indirizzo; una ferma va distribuita di nuovo prima che si avvii.
In una flotta di un solo nodo, il vecchio indirizzo deve essere sparito e il nuovo presente per tre minuti, sulla scheda da cui esce la rotta predefinita; gli indirizzi propri delle sue applicazioni non contano mai. Un indirizzo che scrivi nella sua configurazione diventa un lavoro che approvi tu.

**L’indirizzo di un nodo è cambiato** (per esempio con un nuovo router). Un nodo che non trova il
suo indirizzo su nessuna delle sue interfacce lo dice agli altri. Viene seguito quando una
connessione al nuovo indirizzo risponde con il suo certificato, quello vecchio non più, e resta così
per tre minuti: nella stessa rete da solo (**Seguire il nuovo indirizzo di una macchina**), altrimenti
approvi tu il lavoro. Più nodi sono un solo lavoro. Se se ne sono spostati tanti che nessuno guida,
un nodo che non ne raggiunge nessuno li cerca sulla porta del cluster della propria rete privata (al
massimo /22; si disattiva con `cluster.search_moved_nodes: false`). Ciò che la ricerca non trova,
dillo su una macchina come root: `opstend node-address <node> <address>`. Un indirizzo scritto come
nome resta com’è e gli indirizzi IPv6 non vengono seguiti. Controlla tu il firewall di Proxmox VE, le
regole del router e il certificato web: hanno le loro pagine e i loro lavori.

Le applicazioni in ascolto sull’indirizzo della macchina vengono poi reinstallate, ciascuna con un
proprio lavoro, così una che fallisce non ferma le altre. Una fallita viene ritentata tre volte; poi
distribuiscila di nuovo dalla sua pagina. Vale anche per una flotta di un solo nodo. I servizi usati
dalle applicazioni, l’ingresso pubblico e i nomi del Directory seguono il nuovo indirizzo. Un
indirizzo che hai scritto tu (in un’impostazione di un’applicazione o come destinazione di una
pubblicazione) resta come l’hai scritto.
Le applicazioni nominate dal lavoro partono con la sua approvazione. Una già fallita, o installata dopo l’approvazione, riceve un lavoro che aspetta te.

**Uno spostamento interrotto prima che la sua nuova macchina virtuale fosse pronta** lascia
l’applicazione in funzione nel vecchio posto. Il nuovo leader cerca sul server la macchina che
questo lavoro ha creato per questa applicazione e propone «Ripulisci» per essa; lì non è mai stato
salvato nulla. Ripulire viene prima dello spostamento successivo. Se il server non risponde, o non
è certo quale macchina sia, OpsTend indica dove guardare e non elimina nulla.

Per ora è rifiutato: lo spostamento in una macchina virtuale di un’applicazione pubblicata, di
una porta UDP in uso, o di un’applicazione che altre raggiungono direttamente o come servizio
(o che ne raggiunge altre direttamente); in una macchina libvirt anche con un indirizzo proprio,
o dove le proprie regole nftables tengono chiusa la porta; in una macchina Proxmox VE anche con
accesso diretto a internet e una porta sul suo host.

**Rimuovi ed elimina i dati** porta via anche la macchina virtuale creata per l’applicazione,
anche se non si avvia o non risponde più, purché il suo server confermi che è quella che OpsTend
ha creato per questa applicazione, e la vecchia copia lasciata da uno spostamento. Tutto ciò che
potrebbe impedirlo viene controllato prima della prima eliminazione; un’operazione interrotta a
metà si può riavviare.

## Alta disponibilità con Proxmox

**Sistemi → Cluster Proxmox** mostra quorum, voti e VM e container protetti. Seleziona
due o più nodi autonomi aggiunti e uniscili in un cluster: OpsTend controlla versioni,
nomi, orologi e che i nodi che entrano siano vuoti, crea il cluster, vi aggiunge i nodi e
mantiene una connessione con tutti i membri come riserva. La pagina di ogni VM o container
ha una scheda **Alta disponibilità** che dice cosa manca prima di poterla attivare:

- **3 voti** (tre nodi, oppure due più un QDevice – configura il QDevice con
  `pvecm qdevice`),
- i suoi dischi su uno **storage condiviso** o su **ZFS con replica**.

## Chi mantiene l'accesso quando il firewall di Proxmox è attivo

Nella pagina dei cluster Proxmox, l'attivazione del firewall mostra prima **Chi mantiene
l'accesso**: le reti che raggiungeranno ancora SSH e l'interfaccia web degli host, ognuna con
il motivo. Ogni altra rete è chiusa. Prima dell'anteprima puoi aggiungerne: quelle note alle
[sorgenti di rete](../network-sources.md), oppure un indirizzo o una rete che digiti. OpsTend non conosce le reti che
un router assegna agli accessi VPN: digitale. Un indirizzo pubblico ottiene l'accesso solo se
lo digiti.

L'elenco (l'insieme `opstend-management` del datacenter) resta modificabile nella stessa
pagina mentre il firewall è attivo, sempre con un job e un'anteprima. La rete da cui lavori e
quelle che servono a OpsTend non si possono togliere. Nell'API sono `management` e
`management_remove` ([riferimento](../reference/api.md)).

Nello stesso passo scegli **chi conferma che il firewall resta attivo**. **Tu** (impostato
così quando lo attivi nell'app web, 10 minuti, da 3 a 30): dopo circa due minuti di controlli
OpsTend ti aspetta; apri SSH e l'interfaccia web degli host dalla tua postazione e premi
**Riesco a entrare**. **OpsTend**: conferma dopo i propri controlli, che mostrano che
raggiunge ancora gli host, non che li raggiungi tu. Senza conferma in tempo l'host disattiva
di nuovo il firewall da solo. Può confermare solo una persona che ha effettuato l'accesso
all'app web, mai un token o un'IA. Durante l'attesa aspettano anche le altre operazioni dello
stesso sistema Proxmox. L'esito resta in **Sistemi → Cluster Proxmox**, anche per una pagina
aperta più tardi: **Il firewall resta attivo**, **La modifica del firewall è stata annullata**
(con il motivo dell'operazione) o, se l'operazione è finita senza annotarlo, che OpsTend non può
dirlo. Ogni account lo vede finché non preme **Ho visto**, e al massimo fino alla successiva
attivazione o modifica dello stesso livello. Una modifica che OpsTend ha annullato del tutto
finisce come **Annullato** e dice che non resta nulla da fare; se qualcosa non è certo,
l'operazione finisce come **Non riuscito** e chiede di controllare. Nell'API: `confirm`
(`person` o `opstend`) e `deadline` in secondi.

Le regole e gli elenchi che un’operazione di questo tipo non è riuscita a ritirare perché
Proxmox non rispondeva non vanno cancellati a mano. L’operazione annota ciò che sta per scrivere
prima di scriverlo. Non appena Proxmox risponde di nuovo e il firewall del datacenter è spento,
OpsTend propone in **Operatività**: **Togliere ciò che l’attivazione del firewall ha lasciato**.
L’anteprima nomina ogni voce che viene tolta e ogni voce che resta, con il motivo (modificato da
allora, usato da una regola che resta, c’era già prima). Solo una persona può approvarla, non
accende mai un firewall e una proposta rifiutata non torna. Serve `pve-firewall` 4.2-7 o successivo (presente in tutti i Proxmox VE 8 e 9).
Non inclusi: il livello di log dei
nodi, le regole di un guest e le operazioni di versioni precedenti.

## Sostituire il modello di IA locale

I modelli che un motore può caricare sono una tabella dell'installazione in esecuzione,
tenuta nell'archivio replicato e non in una release. **Impostazioni, Inference, Modelli**
la mostra: l'origine (suggerito dalla release o aggiunto), la dimensione, quale modello il
motore esegue con quale profilo e cosa è scaricato. Dopo un aggiornamento di OpsTend i
modelli della nuova release si aggiungono come suggerimenti. Non si rimuove nulla.

**Aggiungi da Hugging Face**: inserisci un repository; **Consulta** mostra commit,
licenza, ogni file GGUF con dimensione, SHA-256 e quantizzazione, le teste MTP e la memoria
che ogni profilo richiederebbe sull'host. Per un finetune scegli il modello di base in
**Stessa architettura di**: se ne riprendono opzioni e template di chat verificato, mai
quello del file. **Prepara** crea un job: il motore fissa i file sull'Hub, li scarica in
quarantena e li verifica mentre il modello in esecuzione continua a rispondere. Solo allora
il modello entra nella tabella.

**Sostituisci il modello** è un job a passi fissi, approvato da una persona, in cui
nessuna IA decide:

1. **Preparare**: scaricare e verificare; il vecchio modello continua a rispondere.
2. **Commutare**: il vecchio modello viene scaricato dalla memoria, poi viene caricato il
   nuovo. L'IA si ferma per uno o due minuti circa. Due modelli non sono mai in memoria
   insieme.
3. **Batteria standard** a soglie fisse: il modello è offerto, una domanda in tedesco ha
   la sua risposta nota, una chiamata di strumento è ben formata, la risposta JSON è valida,
   un fatto nel mezzo di un prompt di circa 32.000 token viene trovato; la velocità di
   scrittura raggiunge almeno l'80 % di quella del vecchio modello (almeno 20 token/s senza
   valore memorizzato), il primo token arriva entro 3 s e l'host mantiene più di 12 GiB di
   memoria libera.
4. **Tenere o tornare indietro**: se tutto è superato, Zorec usa il nuovo modello e i file
   del vecchio vengono eliminati. Se un controllo fallisce, il vecchio modello viene
   ricaricato con il profilo precedente; Zorec resta su di esso, i nuovi file restano per
   l'esame.

**Passa a fast/long** cambia solo il profilo: **fast** (testa MTP, 262.144 token di
contesto, predefinito) o **long** (senza MTP, fino al massimo del modello, 1.048.576 token
per Qwen4). Nulla viene eliminato, e nulla viene scaricato salvo che al motore manchi un
file del modello (allora il job lo recupera prima).

L'impostazione `model` di un motore vale solo per la prima installazione. Dopo,
**Modifica impostazioni** rifiuta un altro valore: il modello cambia solo con questo job.

Zorec può proporre lo stesso job. Se mancano dati, pone al massimo tre domande in un solo
messaggio: a cosa serve il modello, se conta più la velocità o il contesto, e preferenze
su dimensione o quantizzazione. Una persona approva sempre il job (un amministratore), mai
Zorec stesso.

## La configurazione come file

`opstend apply -f cluster.yaml` descrive nodi, host, Proxmox, cluster HA e applicazioni,
mostra cosa cambierebbe e lo applica. Eseguirlo di nuovo non cambia nulla. I segreti
arrivano da variabili d'ambiente o da file, mai dallo YAML stesso. Vedi
[reference/apply.md](../reference/apply.md).

## Accesso API

Crea token in **Impostazioni → Accesso API** e inviali come
`Authorization: Bearer <token>`. Vedi [reference/api.md](../reference/api.md).

## Chiavi API IA personali

Le persone del gruppo `ai` del Directory (o di un gruppo di amministratori) creano chiavi
proprie per i modelli di IA locali della flotta nella pagina **Le mie chiavi API**; una
chiave smette di funzionare pochi minuti dopo che il suo titolare ha lasciato il gruppo.
Un amministratore pubblica la porta del gateway per queste chiavi come `ai.example.org`,
senza pagina di accesso. Vedi [People's own AI API keys](../ai-keys.md).

## Collegare sistemi tramite file

Per la maggior parte delle configurazioni basta l'app web. Per la gestione della
configurazione puoi invece modificare `/etc/opstend/opstend.yaml` (vedi
`packaging/opstend.example.yaml`) e mettere ogni segreto in un proprio file sotto
`/etc/opstend/secrets/` con modalità 0600:

- **Proxmox:** crea un utente `opstend@pve` e un token API; concedi `PVEAuditor` per la
  sola lettura, aggiungi `PVEVMAdmin` per le azioni di accensione, snapshot e clonazione,
  `PVEDatastoreUser` per i backup.
  Con `PVEAuditor` (`Sys.Audit` e `VM.Audit`) OpsTend legge anche il firewall di Proxmox
  (in sola lettura) e controlla Proxmox stesso: firewall, secondi fattori, token API e
  job di backup ([sicurezza](sicurezza.md#proxmox-ve)).
- **Sorgenti di rete** (UniFi, SNMP, OPNsense, OpenWrt, MikroTik): sotto
  `integrations.network`; ciò che ciascuna richiede sul dispositivo è in
  [sorgenti di rete](../network-sources.md#what-each-kind-needs-on-the-device).
- **Linux:** per questa macchina imposta `local: true`; per le altre crea un utente
  `opstend` con una chiave SSH e fissa la sua chiave host in `/etc/opstend/known_hosts`.

Riavvia con `systemctl restart opstend`.

## Dimensione del cluster

I nodi assumono i loro ruoli da soli. Tre o più nodi continuano a funzionare quando uno
si guasta. I nomi devono essere unici; una macchina il cui nome è già preso viene
rifiutata invece di sostituire l'altra (usa un altro nome nella schermata del primo avvio
o `--name`).

## Aggiornamenti

Le patch di sicurezza per gli host si installano nella finestra di manutenzione, o subito,
come dice l'impostazione per gli aggiornamenti di sicurezza (vedi sotto). Tutto il resto
(OpsTend, Proxmox, firmware) passa per un rollout coordinato che avvii in **Aggiornamenti**.

### L’aggiornamento di OpsTend

OpsTend propone il proprio aggiornamento: un rollout su tutti i nodi alla versione più recente
pubblicata da almeno un giorno (**Impostazioni**, **Automazione**, da 0 a 14 giorni). Lo
approva una persona; sotto **Aggiornare OpsTend** puoi lasciarlo eseguire da solo nella
finestra di manutenzione. Una versione più recente sostituisce una proposta che aspetta
ancora; un rollout approvato o in corso non viene mai sostituito né raddoppiato. Una versione
che rifiuti, o il cui rollout fallisce, non viene più proposta, solo una più recente.
**Operatività** dice di quanto la flotta è rimasta indietro.

### Tornare a una versione precedente

`sudo sh install.sh --version <earlier>` chiede prima all’OpsTend in esecuzione quali
impostazioni salvate quella versione non conserverebbe, come i percorsi bloccati di un nome
pubblicato, e le nomina. Torna indietro solo con `--lose-newer-settings`, anche quando non può
verificarlo (OpsTend non è in esecuzione sulla macchina). Un aggiornamento che torna indietro
da solo non viene mai fermato; ciò che non è stato conservato è detto in **Operatività** e nel
suo lavoro.

### Aggiornamenti delle macchine Linux

OpsTend scarica gli elenchi dei pacchetti di ogni macchina ogni sei ore (dopo un
errore, ogni ora), anche sulle macchine che raggiunge solo via SSH, poi guarda quali
aggiornamenti attendono. Quando non può dirlo, perché
gli elenchi non arrivano da un giorno, il gestore di pacchetti fallisce o manca un
programma necessario, **Sistemi** e **Aggiornamenti** lo dicono invece di mostrare
«nessun aggiornamento».

Su Arch, OpsTend tiene la sua copia degli elenchi dei pacchetti in
`/var/cache/opstend/checkupdates`, che un riavvio non svuota, e non esegue mai
`pacman -Sy`, che lascerebbe un sistema aggiornato a metà. Finché la prima copia non c'è,
la pagina della macchina dice che gli elenchi vengono scaricati. In un container non
privilegiato la sandbox di download di pacman non funziona: la pagina della macchina
chiede di aggiungere la riga `DisableSandbox` a `/etc/pacman.conf`. Un `fakeroot`
mancante viene segnalato allo stesso modo.

| Distribuzione | Aggiornamenti trovati e installati | Aggiornamenti di sicurezza distinti | Installa da sola (predefinito) |
| --- | --- | --- | --- |
| Debian, Ubuntu | sì | sì, marcati da apt | aggiornamenti di sicurezza |
| AlmaLinux e altre derivate di RHEL, Fedora | sì | sì, marcati da dnf | aggiornamenti di sicurezza |
| openSUSE Leap, SUSE Linux Enterprise | sì | sì, tramite le patch di sicurezza (`zypper patch --category security`) | aggiornamenti di sicurezza |
| openSUSE Tumbleweed | sì | sì, dai dati sulle vulnerabilità di OpsTend | aggiornamenti di sicurezza; tutti gli aggiornamenti finché quei dati mancano |
| Alpine | sì | sì, dai dati sulle vulnerabilità di OpsTend | aggiornamenti di sicurezza; tutti gli aggiornamenti finché quei dati mancano |
| Arch (richiede `pacman-contrib` e `fakeroot`; li porta l'installer) | sì | sì, dal security tracker di Arch Linux | niente; avvia gli aggiornamenti in **Aggiornamenti** |
| Arch Linux ARM | sì | sì per i pacchetti che costruisce anche Arch Linux (dal security tracker di Arch Linux); no per i suoi pacchetti propri | niente; avvia gli aggiornamenti in **Aggiornamenti** |

**Debian, Ubuntu e Proxmox VE** installano con `apt-get full-upgrade`, come richiede
Proxmox VE. Un semplice `apt-get upgrade` trattiene ogni aggiornamento che richiede un
nuovo pacchetto (un nuovo kernel, una nuova dipendenza di `pve-manager`) e lascia la
macchina aggiornata a metà; questi aggiornamenti vengono elencati e installati anch'essi,
e i nuovi pacchetti che portano appaiono come *nuovo*. Un aggiornamento del genere può
anche rimuovere pacchetti: **Aggiornamenti** li nomina, l'anteprima del lavoro li elenca, e
solo una persona collegata a OpsTend può approvarlo, mai le regole dell'automazione. Se apt
rimuovesse un pacchetto non approvato, l'aggiornamento si ferma prima di cambiare
qualcosa; senza rimozioni approvate, ad apt stesso è vietato rimuovere qualcosa.

Ogni macchina si può impostare diversamente nella sua pagina (**Sistemi → la macchina →
Aggiornamenti**): *automatico* (il predefinito sopra), *aggiornamenti di sicurezza*,
*tutti gli aggiornamenti* o *solo quando li avvio io*. Ciò che una macchina installa da
sola gira nella finestra di manutenzione e segue le regole dell'automazione
(interruttore di emergenza, budget).

**Dove il gestore di pacchetti non marca gli aggiornamenti di sicurezza** (Alpine,
openSUSE Tumbleweed, Arch), OpsTend confronta ogni aggiornamento in attesa con i rilievi
della sua scansione di sicurezza: un aggiornamento corregge un problema di sicurezza
quando una falla nota della versione installata è corretta nella versione che
l'aggiornamento porta. Gli avvisi di Alpine nominano il pacchetto sorgente (`openssl`
per `libssl3`), quindi contano anche i pacchetti costruiti da esso. Nella modalità
*aggiornamenti di sicurezza* OpsTend installa esattamente quei pacchetti
(`apk upgrade <packages>`, `zypper update <packages>`). **Arch** conosce solo
aggiornamenti completi: quando un aggiornamento in attesa corregge un problema di
sicurezza, OpsTend aggiorna tutto (`pacman -Syu`), altrimenti attende; l'operazione lo
dice prima di partire.

Quando questo confronto non è possibile – i pacchetti non sono mai stati confrontati,
l'ultima scansione della macchina non si è conclusa, il suo risultato ha più di un giorno
o i dati sulle vulnerabilità non erano raggiungibili –, la pagina della macchina dice
perché, e nulla viene installato come aggiornamento di sicurezza. Su *automatico*, Alpine
e openSUSE Tumbleweed installano allora tutti gli aggiornamenti, come prima che OpsTend
sapesse distinguere gli aggiornamenti di sicurezza; scelto di proposito, *aggiornamenti
di sicurezza* non installa nulla finché i dati non tornano.

Su openSUSE e Alpine, *automatico* significava tutti gli aggiornamenti fino a OpsTend
1.0.0; ora significa **aggiornamenti di sicurezza** dove OpsTend sa distinguerli. Le
macchine la cui modalità è stata scelta nella loro pagina la mantengono. Per continuare a
installare tutto, scegli *tutti gli aggiornamenti* nella pagina della macchina. Arch
resta su *solo quando li avvio io* con *automatico*, perché lì un aggiornamento di
sicurezza porta comunque con sé tutti gli altri.

Quali **falle note** hanno i pacchetti installati lo dice la scansione di sicurezza
(vedi [dati sulle vulnerabilità](dati-di-vulnerabilita.md)): per Debian, Ubuntu, Alpine,
AlmaLinux, Rocky Linux, Red Hat Enterprise Linux, SUSE, openSUSE e, tramite il suo
tracker, Arch Linux. Per **Fedora** nessuno pubblica dati
verificabili pacchetto per pacchetto; queste macchine ricevono i loro aggiornamenti, e la
pagina Sicurezza le mostra come non verificate.

Su **Arch Linux ARM** i pacchetti che costruisce solo lui (i kernel chiamati linux-aarch64 e simili, i file di avvio delle schede, i suoi repository alarm e aur e tutto ciò che non ha un repository) compaiono in una nota della pagina Sicurezza: *Pacchetti che nessun dato sulle vulnerabilità copre*. I loro aggiornamenti non sono mai indicati come di sicurezza; il resto della macchina è classificato come su Arch Linux, perché Arch Linux ARM costruisce la stessa versione della maggior parte dei pacchetti.

### La via di ritorno di un aggiornamento

Prima di installare gli aggiornamenti di una macchina, OpsTend prepara una via di ritorno
dove ne esiste una, e l'anteprima dell'operazione la mostra:

| La macchina | Via di ritorno | Tornare indietro |
| --- | --- | --- |
| una VM o un container su un Proxmox VE gestito da OpsTend (riconosciuto dalle sue schede di rete) | uno snapshot Proxmox del guest, `opstend-update-<job>` | riporta il guest allo snapshot e lo avvia |
| openSUSE o SUSE Linux Enterprise con una root btrfs gestita da snapper (il loro predefinito) | uno snapshot snapper prima e dopo, descritto «OpsTend update» | `snapper rollback` e un riavvio |
| Ubuntu 24.04 con configurazione ZFSBootMenu attivata | una copia della radice precedente all’aggiornamento | selezione della copia e riavvio |
| altri host | nessuna | nessuno: l'anteprima dice «Nessuna via di ritorno su questo host: …» prima che qualcuno approvi |

Dove uno storage di Proxmox tiene ogni disco in un file (directory, NFS o CIFS), OpsTend crea i
dischi delle sue macchine virtuali nel formato `qcow2`, che permette gli snapshot. Le macchine
che vi ha creato in precedenza hanno dischi `raw` e nessuna via di ritorno; non vengono
convertite.

All'aggiornamento segue un controllo: se l'aggiornamento chiede un riavvio, la macchina
si riavvia (a meno che ciò lasci troppo pochi controller, o l'aggiornamento sia stato
eseguito subito fuori dalla finestra di manutenzione e
l'[impostazione](#quando-si-installano-gli-aggiornamenti-di-sicurezza) non sia *Installa
subito*; allora il riavvio viene proposto più tardi); il suo agente deve rispondere e il suo nodo OpsTend, se c'è, essere
di nuovo sano entro 15 minuti; e nessun servizio deve essere fallito che prima non
falliva (sulle macchine con systemd), e ogni container Podman che non è di OpsTend, si
avvia con la macchina (`--restart=always`) e prima era in esecuzione deve esserlo di
nuovo. Se il gestore di pacchetti o il controllo
fallisce, OpsTend torna indietro. Quando l'aggiornamento si è dimostrato valido, gli
snapshot degli aggiornamenti precedenti vengono rimossi; il più recente resta come via
di ritorno finché il prossimo aggiornamento non si è dimostrato valido.

Quando un nodo OpsTend gira su un guest Proxmox, tornare al suo snapshot riporterebbe
indietro anche la sua copia di ciò che il cluster ha deciso. Perciò, prima dello
snapshot:

- **Il suo voto viene prestato.** Il nodo smette di votare; un altro nodo che può votare
  prende il suo posto dove ce n'è uno, altrimenti gli altri controller decidono da soli
  finché non torna. Se guida il cluster, un altro controller prende la guida e porta
  avanti l'operazione. Lo snapshot viene preso solo quando il nodo ha la decisione di non
  votare più. Dopo essere tornato indietro si rimette in pari dagli altri come ogni nodo
  senza voto, e riceve di nuovo il suo voto appena è sano. Un cluster con un solo
  controller passa il suo voto e la guida a un altro nodo che può votare; senza, la
  macchina non ha una via di ritorno, e l'anteprima dice perché.
- **Le sue applicazioni si fermano.** OpsTend ferma le applicazioni sulla macchina e
  rimuove i loro container (i loro dati restano), così tornare indietro non perde nulla
  di ciò che hanno scritto. Ripartono dopo il controllo, o dopo essere tornati indietro.
  L'anteprima le nomina con il tempo di fermo atteso: quanto all'ultimo aggiornamento
  della macchina, oppure circa dieci minuti, di più se la macchina deve riavviarsi. Se
  vi girano applicazioni diverse da quando l'aggiornamento è stato preparato, non viene
  cambiato nulla.

Lo snapshot che resta dice nella sua descrizione di escludere il nodo come controller in
OpsTend prima di tornarci a mano. snapper lascia stare `/var`, e quindi i dati di
OpsTend; lì non si presta né si ferma nulla. Se non si può creare uno snapshot, nulla viene cambiato, l'operazione dice
perché, e per una settimana i successivi aggiornamenti della macchina girano senza via
di ritorno, come dice la loro anteprima.

Se una macchina non torna dopo il ritorno al suo snapshot snapper, scegli quello
snapshot nel suo menu di avvio. All'interno di un rollout, una macchina il cui
aggiornamento si è dimostrato valido lo mantiene quando una macchina successiva
fallisce; l'operazione dice che ciò che vi è stato installato resta.

#### ZFSBootMenu su Ubuntu 24.04

Prepara la macchina con la [guida ZFSBootMenu per Ubuntu](https://docs.zfsbootmenu.org/en/v3.1.x/guides/ubuntu/uefi.html).
Il sistema attivo deve risiedere in un dataset chiamato `POOL/ROOT/NAME` con
`mountpoint=/` e `canmount=noauto`. ZFSBootMenu deve avviare per impostazione
predefinita il `bootfs` del pool. Tieni `/boot`, il sistema operativo e
`/var/lib/dpkg` in quel dataset. Metti `/etc/opstend`, `/opt/opstend`, la
directory dati configurata di OpsTend, `/var/lib/containers` e
`/var/lib/opstend-backups` in dataset persistenti montati nello stesso pool fuori
da `POOL/ROOT`. Conserva anche gli altri dati delle applicazioni e i percorsi
personalizzati in dataset persistenti. Verifica dalla console che la macchina possa
avviare un ambiente alternativo prima di attivare il ripristino in OpsTend.

Attivalo come root con `zfs set org.opstend:rollback=zfsbootmenu POOL`.
Il prossimo inventario controlla la configurazione. L’anteprima mostra se verrà
creata una copia. In caso di errore, l’agente raggiungibile seleziona l’ambiente
salvato e OpsTend ne verifica l’avvio. Se l’agente resta irraggiungibile o il
riavvio viene rifiutato, seleziona in ZFSBootMenu l’ambiente indicato
dall’operazione. L’operazione conserva l’ambiente precedente fino al prossimo
aggiornamento riuscito. Gli ambienti in uso e gli snapshot con dataset dipendenti
vengono conservati. Il ripristino è stato verificato su una VM Ubuntu di
laboratorio. Restano da provare l’hardware fisico e il recupero senza intervento
di una macchina che non si avvia.

### Quando si installano gli aggiornamenti di sicurezza

In **Impostazioni → Automazione → Aggiornamenti di sicurezza** scegli quando si installano
gli aggiornamenti di sicurezza: quelli delle macchine Linux, e gli aggiornamenti di
applicazioni che correggono un avviso di sicurezza
([aggiornamenti delle applicazioni](aggiornamenti-applicazioni.md#note-di-rilascio-e-avvisi-di-sicurezza)).

| Impostazione | Eseguito subito | Attende la finestra di manutenzione |
| --- | --- | --- |
| *Installa subito* | ogni aggiornamento di sicurezza | nulla |
| *Sfruttate in modo noto subito, il resto nella finestra* (predefinito) | le correzioni di falle nell'elenco delle vulnerabilità sfruttate in modo noto (KEV), e quelle dalla soglia in su | il resto |
| *Tutti nella finestra* | nulla | ogni aggiornamento di sicurezza, anche le correzioni di falle sfruttate in modo noto |

La **soglia** fa parte del predefinito ed è disattivata finché non la imposti: vengono
eseguiti subito anche gli aggiornamenti che correggono una falla di gravità almeno
*critica* (o *alta*), o la cui probabilità EPSS di essere sfruttata presto raggiunge almeno
il valore scelto (per esempio 10 %). Su una macchina contano solo le falle per cui è
pubblicata una correzione. Una regola salvata prima che l'impostazione esistesse mantiene
il predefinito.

*Tutti nella finestra* lascia aperta fino alla finestra una falla che gli attaccanti usano
già, con una finestra settimanale fino a sette giorni; l'app lo dice dove la scegli, e
l'operazione lo dice nel suo motivo. La protezione non ne dipende: un'applicazione
raggiunta da internet che ha una falla sfruttata in modo noto perde comunque subito il suo
accesso pubblico, o viene isolata subito.

L'impostazione cambia solo **quando** un aggiornamento viene eseguito, mai **se**. Il
livello di automazione dell'area vale comunque (con *Proponi* approva una persona;
l'operazione e il messaggio dicono che è urgente e perché), e così i budget, i tempi di
attesa e l'interruttore di emergenza. Una versione principale più recente di
un'applicazione non si installa mai da sola. Ogni operazione nomina la regola nel suo
motivo, per esempio *In esecuzione ora: corregge CVE-… (sfruttata in modo noto)*, *In
esecuzione ora: corregge una vulnerabilità critica, CVE-… (la tua impostazione)* o *Attende
la finestra di dom 03:00 (la tua impostazione: tutti nella finestra)*. Un'operazione che
attende già segue un'impostazione cambiata al giro successivo dell'autogestione.

### Riavviare una macchina

Quando un aggiornamento installato ha effetto solo dopo un riavvio (apt su Ubuntu e
Proxmox VE, dnf, zypper lo dicono; su Debian, un kernel installato dall'avvio), OpsTend propone di riavviare la macchina; per impostazione predefinita una
persona lo approva. Un riavvio si può anche avviare dalla pagina della macchina. È
concluso quando la macchina segnala un nuovo avvio e il suo nodo OpsTend si è fatto
sentire di nuovo da allora. OpsTend rifiuta, già nell'anteprima, un riavvio che
lascerebbe troppo pochi controller per decidere. Un controller può riavviare se stesso:
un altro porta avanti l'operazione e attende, senza riavviarlo due volte.

Mentre attende, l'operazione dice fino a quando. Se a quel punto la macchina non è tornata
(15 minuti dopo il riavvio, anche se nel frattempo un altro controller ha preso in carico
l'operazione), l'operazione dice che cosa ha visto: la macchina non risponde, è ancora
sullo stesso avvio, oppure il suo nodo OpsTend non si è fatto risentire, e dove guardare.

Un server Proxmox su cui gira OpsTend è una sola macchina, che tu lo scelga con il suo
nome o come nodo Proxmox: l'OpsTend che vi gira lo riavvia e rifiuta finché si installano
pacchetti. Se quell'OpsTend non risponde, o non ce n'è uno, è Proxmox a riavviare il
server, e l'anteprima dice che le installazioni in corso non si possono controllare.

I controller possono girare come macchine virtuali o container sul server che riavvii. Se
così viene meno la maggioranza, l'anteprima li nomina e dice che OpsTend non può cambiare
nulla finché non sono tornati, e il riavvio attende sempre una persona, anche dove i
riavvii sono approvati automaticamente.

Spegnere, riavviare, sospendere, tornare a uno snapshot o spostare un container (cosa che
lo ferma) viene rifiutato come un riavvio quando dentro gira un controller e ne
resterebbero troppo pochi per decidere.

Senza una via di ritorno, installare un aggiornamento non riavvia mai la macchina; il
riavvio è un'operazione a sé e attende la finestra di manutenzione. Con una via di
ritorno, il controllo dopo l'aggiornamento riavvia la macchina quando l'aggiornamento gira
nella finestra o l'ha avviato una persona. Un aggiornamento eseguito subito fuori dalla
finestra (vedi
[quando si installano gli aggiornamenti di sicurezza](#quando-si-installano-gli-aggiornamenti-di-sicurezza))
riavvia subito solo con *Installa subito*, e solo se restano abbastanza controller per
decidere: nel suo controllo o, dopo un aggiornamento senza via di ritorno, con un riavvio a
sé. Altrimenti il riavvio attende la finestra, e il motivo lo dice. L'anteprima di un
aggiornamento di sicurezza dice cosa vale.

Su Ubuntu e Debian OpsTend dice a `needrestart` di non riavviarlo nel mezzo di un aggiornamento
(`/etc/needrestart/conf.d/opstend.conf`); le librerie di sistema aggiornate raggiungono
OpsTend al suo prossimo riavvio.

Ubuntu 26.04 confina `who` con un profilo AppArmor che non gli permette di leggere il
database degli utenti. Il messaggio di accesso di Ubuntu e `needrestart` eseguono `who`,
quindi ogni accesso SSH e ogni installazione di pacchetti lasciavano rifiuti nel registro
del kernel. L'agente di OpsTend aggiunge l'unica regola di lettura che manca
(`include <abstractions/nameservice-strict>`) in `/etc/apparmor.d/local/who`, il posto che
AppArmor prevede per le aggiunte, e ricarica il profilo. Il profilo resta in vigore; un
profilo che lo permette già non viene toccato.

Provato il 30 novembre 2026 su macchine virtuali del lab con Debian 13, Ubuntu 24.04,
AlmaLinux 10.3, Fedora 43, openSUSE Tumbleweed, Alpine 3.22 e Arch: i numeri
corrispondevano a ogni gestore di pacchetti, e tutti gli aggiornamenti in attesa sono
stati installati tramite l'app.

### Aggiornare OpsTend

Il nodo che guida chiede a GitHub ogni sei ore se c'è una versione più recente, oppure
quando scegli **Verifica ora**. Dove molte macchine condividono un unico indirizzo
internet e il limite dell'API di GitHub per esso è esaurito, legge invece le pagine delle
release; i download vengono verificati allo stesso modo in entrambi i casi. Per
disattivarlo imposta `updates.check: false`; `updates.channel: preview` offre anche le
versioni preliminari (vedi [configurazione](../reference/config.md)).

**Versioni principali.** Un'installazione si aggiorna solo all'interno della propria
versione principale: un'installazione 1.x prende versioni 1.x, per quante ne esistano di
successive. Una nuova versione principale viene segnalata una volta nella pagina degli
aggiornamenti, con un collegamento alle note, e non è mai proposta come aggiornamento. Per
prenderla comunque, nominatela: `sudo opstend self-update --version 2.0.0`. Il comando per un
nuovo nodo installa la versione in esecuzione sulla flotta; `install.sh` di una versione 1.x
senza `--version` installa la 1.x più recente.

Un rollout aggiorna un controller alla volta: prima i nodi senza voto, il nodo che guida
per ultimo. Su ogni nodo OpsTend

1. verifica la firma Sigstore della versione rispetto al workflow di rilascio di OpsTend,
   e il pacchetto rispetto alla checksum firmata;
2. lo installa accanto alla versione in esecuzione, annuncia il riavvio cinque minuti
   prima (vedi sotto), passa alla nuova e riavvia. L'app web si ricollega da sola e
   nessuno viene disconnesso: le sessioni sopravvivono al riavvio;
3. attende che la nuova versione risponda, altrimenti torna indietro;
4. riavvia l'agente dell'host e riferisce com'è andata.

Il rollout attende che ogni nodo segnali la nuova versione. Se uno non può essere
aggiornato, si ferma e mostra il motivo; quel nodo resta sulla vecchia versione. Quando il
nodo che guida si riavvia, il nuovo leader porta avanti il rollout. Su un nodo stesso,
`sudo opstend self-update` fa lo stesso, e `journalctl -u opstend-self-update` mostra
cosa ha fatto un aggiornamento avviato dall'app.

**I cinque minuti prima di un riavvio.** L'app web mostra a chi è connesso a quel nodo
"OpsTend si aggiorna a … tra 4 min 59 s", e Zorec lo sa. Nel frattempo il nodo che guida
non avvia nessuna operazione che un riavvio interromperebbe; queste lo dicono e partono
dopo. Le operazioni ancora in corso allo scadere del tempo possono prima finire, fino a
30 minuti, e l'app web dice fino a quando; l'operazione del rollout le nomina. Se a quel
punto una è ancora in corso, OpsTend non si riavvia: il nodo resta alla sua versione, il
rollout si ferma lì e dice quali operazioni erano d'intralcio, e le operazioni in attesa
partono. Avvia di nuovo l'aggiornamento quando sono finite. Un'operazione che riprende da
sola dopo un riavvio (come l'aggiornamento di una macchina) non trattiene nulla.
L'anteprima di un aggiornamento nomina le operazioni già d'intralcio. Solo per i test,
`updates.announce_seconds` in `/etc/opstend/opstend.yaml` accorcia l'annuncio (almeno
10 secondi); altrove lascia 300.

**Un nodo che non guida** aspetta allo stesso modo, e altrettanto a lungo, le copie a
cui partecipa: un backup che salva, o dati che un altro nodo ne prende per provare un
aggiornamento. L'operazione del rollout nomina anche queste, quando il nodo che guida ha
questa versione di OpsTend o una successiva.

**I container ausiliari di OpsTend cambiano nella finestra di manutenzione.** Gli
inoltri delle porte che OpsTend esegue accanto alle applicazioni vengono controllati
ogni minuto. Quando il suo agente parte dopo un aggiornamento, una macchina con Podman
5.3 o più recente dà questo intervallo sul posto agli inoltri creati da versioni
precedenti. Un Podman più vecchio non può: OpsTend allora ricrea quegli inoltri, come
operazione nella prossima finestra di manutenzione (area di automazione *Manutenere i
container ausiliari di OpsTend*; di norma lì parte da sola). Ogni porta resta assente
per un attimo. Cambiamenti simili non avvengono mai in silenzio all'avvio di un agente.

**Le versioni fino alla 0.21 non potevano aggiornarsi dall'app.** Aggiorna ogni nodo una
volta eseguendo di nuovo l'installer (vedi [Installare](#installare)).

### Un servizio che non riesce ad avviarsi

systemd e OpenRC riavviano il servizio cinque secondi dopo un avvio fallito e non si
arrendono mai. Dopo dieci fallimenti di seguito (circa 90 secondi, il tempo per cui un
aggiornamento attende una risposta), il servizio aspetta prima di terminare: 10, 20, 40,
80, 160, poi 300 secondi. Il registro dice perché e quando arriva il prossimo tentativo;
nel frattempo systemd lo dà per attivo. Un riavvio tuo o di un aggiornamento lo avvia
subito, e una nuova versione riparte da zero. Gli errori di importazione e un processo
terminato da un segnale vengono ancora ritentati ogni cinque secondi.

## Se un'applicazione è raggiunta dall'esterno del suo computer

Un computer interroga le proprie porte senza passare dal proprio firewall, quindi questo
non dice nulla. Un altro computer gestito collegato alla stessa rete apre perciò una
connessione verso ogni porta pubblicata di un'applicazione in esecuzione: una porta che ha
risposto viene interrogata di nuovo dopo circa cinque minuti, una senza risposta a ogni
giro di controllo (30 secondi). Chiede un solo computer; un secondo si aggiunge quando il
primo non riceve risposta. Dopo tre giri senza risposta l'applicazione mostra un
avviso che nomina l'indirizzo e il computer che ha chiesto; se nessuna porta pubblicata di
un computer risponde, è un solo messaggio per il computer. Per questo nulla viene
riavviato o modificato: controlla il firewall di quel computer e la rete intermedia.

A un'applicazione in un container o in una macchina virtuale propri si chiede dove sono
offerte le sue porte: al server che le inoltra, altrimenti all'indirizzo proprio della
macchina, dove può chiedere anche il server su cui gira. Questo raggiunge la macchina senza
passare dalla tua rete, e la diagnosi lo dice quando nessun altro ha chiesto. Dove un
inoltratore passa la porta (davanti a un container o a una macchina propri, e per le
applicazioni senza uscita completa), a rispondere è l'inoltratore: la diagnosi dice che da
fuori non si è potuto vedere che cosa c'è dietro.

Che cosa **non** viene controllato, e la diagnosi di un'applicazione lo dice:

- una flotta con un solo computer, o un computer con cui nessun altro condivide una rete;
- le porte che solo certi indirizzi o reti possono aprire, quando il computer che chiede
  non ne fa parte;
- le porte UDP;
- una macchina virtuale con un indirizzo proprio davanti alla quale può esserci un
  firewall della virtualizzazione, e le sandbox;
- la via d'ingresso da Internet: il computer che chiede è nella stessa rete.

## Se qualcosa esce dalle applicazioni

Ogni computer controlla anche se ciò che le sue applicazioni inviano può uscirne: il suo
kernel inoltra i pacchetti (`ip_forward` e l'inoltro dei bridge delle applicazioni), c'è
una rotta predefinita, e i suoi proxy in uscita raggiungono ancora qualcosa. Per saperlo non
viene inviato nulla all'esterno. Viene segnalato solo ciò che resta così per dieci minuti,
quindi il riavvio di un router o una breve interruzione non segnalano nulla, con un solo
messaggio per il computer. I proxy contano solo per le applicazioni con una lista di
destinazioni consentite, e solo con errori verso più destinazioni senza alcun successo nel
mezzo. I computer senza un proprio nodo OpsTend non vengono controllati.

## Risoluzione dei problemi

| Sintomo | Dove guardare |
| --- | --- |
| Un’applicazione non si avvia: l’intervallo di ID utente è troppo piccolo | l’installazione di un’applicazione su quella macchina propone di ampliare la riga `containers` di `/etc/subuid` e `/etc/subgid`; l’anteprima indica il vecchio e il nuovo intervallo. L’intervallo mantiene il primo ID, resta fuori da ogni altra riga dei due file e dagli ID degli account, e i contenitori in esecuzione mantengono i loro. Dove non è possibile senza rischi (più righe, nessuno spazio, file illeggibile) non viene proposto nulla: ampliarlo a mano |
| App web non raggiungibile | `systemctl status opstend`, `journalctl -u opstend` |
| Le azioni falliscono con "not allowed through the agent" | il comando non è nell'elenco consentito – per scelta |
| Il nodo resta «Sospetto» | il nodo raggiunge la porta del cluster del leader (47471/tcp, TLS reciproco)? |
| Nessun leader, oppure «troppi controller non sono raggiungibili» | una maggioranza dei controller deve essere attiva; se sono spariti per sempre, vedi [ripristino dopo un disastro](ripristino-dopo-disastro.md) |
