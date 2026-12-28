# Che cos'è OpsTend

[English](../concept.md) · [Deutsch](../de/konzept.md) · [Français](../fr/concept.md) · **Italiano** · [Español](../es/concept.md)

**OpsTend è un sistema che gestisce da sé una flotta di macchine.** Server, mini PC,
macchine virtuali e container – a casa, in ufficio, su un server noleggiato – funzionano
come un unico sistema. Si osserva da solo, ripara, aggiorna e protegge ciò che vi gira, e
ti chiede qualcosa solo quando deve decidere una persona.

L'obiettivo: gestire molte macchine in più sedi non deve richiedere più fatica di una sola:

1. **Aggiungi una macchina.** Entra nella flotta e si prende la sua parte di lavoro.
2. **Aggiungi un software.** Un adattatore – scritto con l'IA – lo collega a OpsTend:
   installazione, impostazioni, monitoraggio, aggiornamenti, backup, controllo e
   adattamento al tuo ambiente.
3. **Ci pensa la flotta.** I problemi vengono notati e risolti, entro le tue regole.
4. **Un'intrusione resta dentro.** Il software gira isolato e non raggiunge il sistema
   intorno.

![L'idea: un'app, un cluster che osserva, decide e agisce, sedi con applicazioni isolate e i loro adattatori](../diagrams/concept-light.svg)

L'immagine mostra l'idea. A che punto è oggi ogni parte è scritto qui sotto – questo
elenco è l'unica fonte valida e conta solo ciò che gira su sistemi reali.

<!-- generated:pillars (scripts/docs_reference.py) -->

<a id="fleet"></a>

## Un'unica flotta, su tutte le sedi

*✅ funziona* · Server, mini PC, VM e container a casa, in ufficio e su un VPS sono gestiti come un unico sistema da un'app semplice.

**Cosa funziona oggi**

- Aggiungi macchine Linux (qualsiasi distribuzione e architettura) e Proxmox VE tramite ricerca in rete, un accesso, un file (`opstend apply`) o l'API.
- Una macchina in un'altra sede si limita a eseguire: riceve gli stessi aggiornamenti, backup e applicazioni, non può decidere nulla sulle altre e non custodisce né i dati del cluster né la chiave dei suoi segreti.
- Le macchine altrove si collegano tramite il servizio WireGuard di OpsTend (spostabile, con failover automatico), il tuo server VPN o qualsiasi VPN di cui fanno già parte.
- Più nodi si dividono il lavoro; il cluster sopravvive alla perdita del suo leader. I nodi Proxmox possono essere uniti in un cluster HA.
- Le macchine possono essere rimosse; da quel momento il loro certificato viene rifiutato. I certificati si rinnovano da soli.
- Un'unica app web per telefono e desktop, in inglese, tedesco, francese, italiano e spagnolo. I suoi test nel browser girano in Chromium, Firefox e nel motore di Safari (su Linux, non su veri Mac, iPhone o PC Windows).
- Le sorgenti di rete condividono un'unica interfaccia, e più sorgenti insieme vengono unite per indirizzo MAC, LLDP e indirizzo. Una macchina Linux che instrada tra reti mostra le sue reti, VLAN e client DHCP, e il traffico tra di esse viene bloccato o di nuovo consentito come operazione.

**Non ancora**

- OPNsense, OpenWrt, MikroTik e SNMP sono stati provati su macchine virtuali, non su switch, firewall o access point hardware; L’inventario UniFi tramite entrambe le API è stato provato su una console reale; le modifiche UniFi restano da verificare su hardware.
- Per ora OpsTend gestisce solo Linux. Le macchine Windows e macOS non vengono gestite; servono per usare OpsTend nel browser.
- Diritti per sede (chi può gestire quale luogo).
- SNMP, OPNsense, OpenWrt e MikroTik leggono soltanto; le modifiche passano da UniFi e dai router Linux.

<a id="self-maintenance"></a>

## Server e applicazioni si curano da soli

*🟡 in parte* · OpsTend nota i problemi e li risolve da solo, entro regole, budget e un interruttore di emergenza che controlli tu.

**Cosa funziona oggi**

- Ogni nodo verifica le sue applicazioni ogni 30 secondi; dopo tre errori OpsTend le riavvia, oppure le distribuisce di nuovo quando mancano delle parti. I riavvii che non aiutano diventano più rari – dopo tre, il successivo attende 1, 3, 6, poi sempre 12 ore – e vieni a sapere perché.
- Un nodo che non sente nessun controller per 90 secondi si occupa solo della propria macchina, entro le regole di automazione, tiene un diario di ciò che fa e lo consegna al registro del cluster quando torna. Provato con tre processi OpsTend e su macchine del laboratorio, anche quando un nodo si riavvia mentre è isolato.
- I nodi guasti cedono i loro ruoli a quelli sani; il servizio VPN si sposta da solo.
- Scansioni di sicurezza degli host Linux, ordinate per ciò che viene sfruttato attivamente; gli aggiornamenti di sicurezza girano come operazioni nella finestra di manutenzione. Gli aggiornamenti vengono cercati e installati su Debian, Ubuntu, AlmaLinux, Fedora, openSUSE, Alpine e Arch, provati con aggiornamenti reali su macchine di laboratorio.
- OpsTend si aggiorna dall'app, un controller alla volta e il leader per ultimo, con verifica della firma e ritorno indietro quando la nuova versione non risponde. Provato su macchine di laboratorio con due versioni pubblicate.
- Il backup più recente di ogni applicazione viene copiato su uno storage fuori dalla flotta (S3 o SFTP), cifrato, inviando solo ciò che è cambiato, e può essere recuperato. Provato con S3 e SFTP su macchine di laboratorio.
- Le copie fuori dalla flotta vengono rilette e confrontate con quanto registrato all'invio (dopo ogni copia, ogni settimana o su richiesta); la copia verificata più recente di ogni applicazione e dello stato di OpsTend viene mantenuta quando si sfoltiscono le copie vecchie, e una copia che non supera il controllo viene segnalata. I ripristini indicano la copia con il nome completo dell'istantanea. Le esercitazioni di ripristino vengono registrate con il punto e il tempo di ripristino raggiunti. Provato dal vivo con S3 (Garage) su una macchina di laboratorio, compreso un oggetto danneggiato.
- OpsTend salva il proprio stato, cifrato per un codice di ripristino che hai solo tu, su ogni nodo e, con uno storage fuori dalla flotta configurato, fuori dalla flotta. Con un solo controller rimasto continua; senza nessuno viene ripristinato su una nuova macchina. Le applicazioni i cui dati sono spariti non vengono mai avviate vuote. Entrambe le vie provate su macchine di laboratorio, anche dopo la perdita di un'intera sede.
- Le applicazioni vengono salvate ogni notte su un altro host, con una pausa di pochi secondi al massimo per dati piccoli; OpsTend ripristina il backup più recente in una sandbox isolata per dimostrare che funziona, e può riportare un'applicazione a qualsiasi backup.
- Anche sulle tue macchine ogni backup salva solo ciò che è cambiato, cifrato con restic sull'host che lo conserva, e solo ciò che è cambiato passa in rete.
- Le applicazioni si aggiornano da sole - immagini ricostruite e versioni correttive nella finestra di manutenzione, versioni più recenti dopo aver chiesto. Ogni versione deve prima funzionare su una copia dei dati; se fallisce sul serio, tornano i dati e l'esatta versione precedente. Provato dal vivo, inclusa una migrazione del database.
- Ogni versione offerta di un'applicazione mostra le sue note di rilascio dalla versione in esecuzione, dal repository pubblico GitHub, GitLab.com o Codeberg indicato dalla sua immagine o dal suo adattatore, con il changelog Markdown come alternativa; le righe su modifiche incompatibili, migrazioni e sicurezza sono evidenziate. Gli avvisi di sicurezza dell'applicazione stessa (GitHub e OSV) che riguardano la versione in esecuzione diventano rilievi ordinati come quelli della scansione, e rendono più urgente un aggiornamento che li corregge - una versione più recente aspetta comunque te.
- Quando un host è sparito da 10 minuti, le sue applicazioni possono partire su un altro host dai loro backup, dopo aver chiesto o da sole. Un host che torna ferma la sua vecchia copia e conserva i suoi dati. Provato spegnendo una macchina.
- Se nessun altro host è adatto, l’incidente elenca gli host disponibili e spiega che cosa manca a ciascuno. Un’interruzione di rete tra due nodi Linux ha confermato che l’incidente appare e si chiude al ritorno dell’host.
- Gli aggiornamenti di sicurezza vengono distinti su ogni distribuzione supportata - apt e dnf li contrassegnano, openSUSE Leap tramite le sue patch di sicurezza; su Alpine, openSUSE Tumbleweed e Arch OpsTend confronta ogni aggiornamento con i suoi dati sulle vulnerabilità. Quando quei dati non sono raggiungibili, l'host lo dice e nulla viene installato come aggiornamento di sicurezza. Arch, che supporta solo aggiornamenti completi, si aggiorna completamente quando un aggiornamento di sicurezza è in attesa.
- Prima di un aggiornamento dell'host OpsTend prende una via di ritorno - uno snapshot Proxmox quando l'host è una VM o un container di un Proxmox VE che gestisce, uno snapshot snapper su openSUSE - e vi ritorna quando il gestore dei pacchetti fallisce, l'host non risponde dopo l'aggiornamento o fallisce un servizio che prima funzionava. Su un guest Proxmox che fa girare un nodo OpsTend, il nodo presta prima il suo voto e le applicazioni si fermano, così tornare indietro non perde né decisioni del cluster né dati delle applicazioni; è testato con veri processi del cluster e su macchine del lab, anche quando l'aggiornamento fallisce e quando il nodo guida il cluster.
- Ubuntu 24.04 con ZFSBootMenu può avviare una copia della radice precedente all’aggiornamento dopo l’attivazione. I dati di OpsTend e delle applicazioni restano su dataset separati. Provato in una VM di laboratorio dopo un aggiornamento non riuscito.
- Se le regole di automazione lo consentono, una vulnerabilità nota come sfruttata può attivare il ritiro dell'accesso pubblico a un'applicazione. Verificato su una macchina di laboratorio con un rilievo di prova e Caddy.
- Per un’immagine fissata per digest con un tag mobile, OpsTend può associare gli avvisi se la revisione OCI verificata identifica una sola versione su GitHub.

**Non ancora**

- Gli host senza Proxmox gestito, Snapper o la configurazione ZFSBootMenu supportata non hanno una via di ritorno. Se l’agente ZFSBootMenu resta irraggiungibile, serve la console. Resta da provare su hardware fisico.
- I luoghi di archiviazione (più destinazioni di backup di tipo S3, SFTP, WebDAV, rclone, Internxt e server REST di restic, ciascuna con la sua via di recupero) hanno funzionato il 13 dicembre 2026 su macchine di laboratorio con SFTP, WebDAV, un remote rclone e un server REST di restic, compreso il recupero su una nuova macchina. Internxt non è ancora stato provato con un account reale e richiede un piano Internxt che consenta rclone.
- Su Arch Linux ARM i pacchetti che costruisce solo lui (kernel, pacchetti delle schede e dei suoi repository) non hanno dati sulle vulnerabilità: sono indicati come non coperti e i loro aggiornamenti di sicurezza non vengono distinti.
- Gli avvisi richiedono una versione esatta dall’immagine o dalla sua revisione GitHub verificata.
- Pubblicare un'applicazione tramite un nodo d'ingresso gira su una flotta reale con certificati di Let's Encrypt e DNS pubblico; un router che inoltra le porte 80 e 443 a un ingresso in casa non è stato provato.
- Pubblicare una macchina virtuale, un host o un indirizzo privato e inoltrare porte TCP e UDP dall'ingresso è provato solo con sostituti, non ancora su host reali.
- I controlli di Proxmox VE stesso (firewall, secondi fattori, token API, backup e ruolo di OpsTend) e il suo firewall come sorgente di rete in sola lettura sono stati eseguiti su un Proxmox VE 9.2.2 di laboratorio (14 dicembre 2026) e sono provati con risposte registrate lì. Il firewall del laboratorio non aveva ancora regole, e l’aggiornamento del ruolo di OpsTend non è ancora stato eseguito dopo un’approvazione.

<a id="adapters"></a>

## Qualsiasi software, tramite adattatori scritti dall'IA

*🟡 in parte* · Un adattatore collega un software a OpsTend, così che possa essere installato, monitorato, aggiornato, salvato, controllato e adattato come tutto il resto. Lo scrive l'IA.

**Cosa funziona oggi**

- Un modello scrive l'adattatore a partire da un repository GitHub o da istruzioni incollate, lo esegue in una sandbox isolata e lo migliora in base ai risultati finché le sue verifiche non riescono. Una persona lo approva prima che venga messo in esercizio. Provato con un modello Qwen locale su host reali, ad esempio Miniflux con il suo database.
- Un catalogo selezionato; ogni adattatore descrive impostazioni, risorse, dispositivi, accesso alla rete e verifiche di salute. Le verifiche guidano monitoraggio e riparazione.
- Un adattatore può definire i requisiti dell’host per l’intera applicazione e per i singoli servizi. OpsTend spiega perché un host non è adatto. Il posizionamento e la distribuzione sono stati provati su due nodi Linux.
- Senza IA, una prima bozza dai file dei container di un repository, fatta con regole fisse.
- Un’applicazione del catalogo può essere provata senza dati o credenziali di produzione e senza accesso alla rete esterna. Il lavoro mostra i digest delle immagini, l’architettura di destinazione e le verifiche dell’adattatore. Verificato con Whoami e Paperless-ngx con Redis su un host Debian di laboratorio.
- Gli adattatori contengono ciò che serve per far girare il software in seguito - quali dati salvare, fin dove possono arrivare gli aggiornamenti e quali comandi di manutenzione offre. Le impostazioni si possono cambiare dopo, provandole prima su una copia dei dati.
- La build legge pagine di documentazione su altri siti web indicate dalla persona o collegate dal README - solo indirizzi pubblici, come testo, per il modello come informazione, mai come istruzioni.
- Quando un progetto non pubblica un'immagine, OpsTend la compila dal Containerfile del repository a un commit esatto, isolata, raggiungendo solo gli host che una persona ha consentito tramite un proxy in uscita. L'immagine viene analizzata, gira tramite il suo ID e viaggia tra gli host sulla connessione propria di OpsTend; i tag di release più recenti vengono offerti come aggiornamenti, compilati e provati prima su una copia. Build, avvio nella sandbox e trasferimento dell'immagine provati su due nodi Linux in laboratorio.
- Se nessun host nativo dispone delle risorse necessarie, un host con QEMU può compilare per Linux amd64 o arm64. Un’immagine compilata su amd64 per arm64 è stata importata tramite ID ed eseguita in una VM ARM64 isolata del laboratorio.

**Non ancora**

- Le immagini compilate dai sorgenti provengono da GitHub, GitLab.com, Codeberg e da forge che indicate (Forgejo, Gitea, GitLab), anche da repository privati con un token in sola lettura che legge solo l'host che compila. Gli aggiornamenti di tale fonte non sono ancora cercati.

<a id="isolation"></a>

## Ambienti isolati – un'intrusione resta dentro

*✅ funziona* · Il software gira incapsulato, così che un'applicazione compromessa non possa raggiungere il sistema intorno.

**Cosa funziona oggi**

- Ogni applicazione gira in container con il proprio user namespace, senza privilegi, con limiti di risorse e una propria rete.
- Un firewall dell'host chiude quella rete - verso il suo host solo DNS; nessun accesso alla tua rete locale, alle VPN o ad altre applicazioni se non lo consenti, e mai al proprio host.
- L'accesso in uscita può essere limitato a host con nome; dispositivi come GPU o USB richiedono la tua approvazione.
- Le macchine in altre sedi raggiungono solo OpsTend tramite la sua VPN, a meno che tu non consenta di più. I segreti sono cifrati e la loro chiave può essere sostituita; l'app web gira senza root.

**Non ancora**

- Le VM e i container che crei tu in Proxmox o libvirt usano le tue reti come le hai configurate.
- Una falla del kernel che esce da un container supera anche questo confine; esegui in una VM il software di cui non ti fidi affatto.

<a id="control"></a>

## Il controllo resta a te, con o senza IA

*✅ funziona* · Ogni modifica è un'operazione che puoi leggere prima che avvenga. L'assistente Zorec aiuta, ma nulla dipende da un modello linguistico.

**Cosa funziona oggi**

- Anteprima, approvazione (tua o della tua regola), esecuzione, verifica e annullamento per ogni modifica, con un registro a prova di manomissione.
- Regole di automazione con budget, pause, finestre di manutenzione e un interruttore di emergenza.
- Zorec spiega, mostra, compila e prepara operazioni, con modelli locali o provider cloud, e con le autorizzazioni che scegli tu. I modelli che possono chiamare strumenti consultano da sé i fatti, tramite gli stessi strumenti che ricevono gli altri programmi di IA. Zorec aiuta gli amministratori ad aggiungere, modificare e rimuovere gli host.
- Altri programmi di IA si collegano tramite il Model Context Protocol, versione attuale e precedenti, per consultare, chiedere a Zorec e preparare operazioni; non possono approvarne una né vedere un segreto. Con l’automazione completa, la politica del server può autorizzare modifiche agli host via HTTP o MCP con un’autorizzazione per l’operazione e l’host specifici.
- Le aziende Paperclip possono assegnare lavoro a Zorec tramite un connettore sull'adattatore process di Paperclip (provato con Paperclip 2026.1207.0). Le risposte di Zorec, le operazioni preparate e il loro esito tornano nel ticket; l'approvazione resta in OpsTend.
- L'accesso può richiedere un secondo fattore da un'app di autenticazione, con codici di ripristino.
- Il tuo telefono viene avvisato di problemi e decisioni in sospeso - nel browser (Web Push), tramite ntfy, per e-mail o con un webhook; una modifica in attesa può essere approvata direttamente dal messaggio, una volta, tramite un link firmato.
- Ognuno ha il proprio account (osservatore, operatore o amministratore); le modifiche a un account valgono subito su ogni nodo.
- Un amministratore decide, per ogni applicazione e modello, se un gateway può usare un fornitore di riserva quando il modello locale è indisponibile. L’interruttore dell’intera flotta è stato provato su un gateway in funzione.
- Un gateway può usare un motore di IA su un altro host tramite TLS, con una chiave dedicata e porte ad accesso limitato. Un modello locale ha risposto con questa configurazione su due nodi Linux.
- Le nuove flotte selezionano Grethel Labs Directory per identità Linux, DNS e certificati privati. Un’installazione preparata può essere attivata come servizio di sistema OpsTend. Puoi scegliere il tuo server FreeIPA o continuare senza.

**Non ancora**

- Diritti per sede - un ruolo vale per l'intera flotta. Le passkey.

<!-- /generated:pillars -->

## Che cosa OpsTend non è

- Non un pannello che mostra solo grafici: agisce, e ogni azione viene verificata.
- Non una piattaforma cloud o Kubernetes generica: pensato per homelab, piccoli uffici e
  piccole flotte, su normali macchine Linux e Proxmox.
- Non dipendente da un produttore o da un servizio di IA: la flotta funziona anche senza
  modello linguistico; l'IA rende tutto più facile.
