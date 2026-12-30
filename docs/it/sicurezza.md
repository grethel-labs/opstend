# Sicurezza

[English](../security.md) · [Deutsch](../de/sicherheit.md) · [Français](../fr/securite.md) · **Italiano** · [Español](../es/seguridad.md)

Chi potrebbe attaccare e che cosa resta scoperto: [modello delle minacce](modello-delle-minacce.md).

## Confini di fiducia

| Confine | Protezione |
| --- | --- |
| Browser → API | HTTPS, password scrypt, sessione HttpOnly SameSite=Strict, header CSRF, controlli dei ruoli (osservatore, operatore, amministratore), limite di frequenza dell'accesso, CSP rigorosa |
| Primo avvio | Un nodo nuovo si può configurare o collegare solo con il suo codice di configurazione (con limite di frequenza, eliminato dopo) |
| Script → API | Token API: mostrati una volta; il segreto è la metà privata di una coppia di chiavi e viene salvata solo la metà pubblica; mai più diritti di quelli che il loro creatore ha ora, non possono gestire token, aprire console né cambiare dove sono custoditi i segreti; creano codici di connessione per nuovi nodi o cambiano la politica di automazione solo dove un amministratore lo ha consentito (Impostazioni, Accesso API); revocati su ogni nodo contemporaneamente |
| API → host | Servizio non privilegiato; il lavoro da root solo tramite l'agente, che consente ogni programma solo nelle forme che OpsTend usa ([modello delle minacce](modello-delle-minacce.md#le-regole-dellagente)); nessuna stringa di shell. Il socket dell'agente appartiene solo all'utente del servizio, e l'agente controlla l'id utente di chi chiama |
| Nodo ↔ nodo | TLS 1.3 reciproco con la CA del cluster; chi riceve un voto non viene mai deciso attraverso la rete; un volume o un backup lascia una macchina solo con un ticket monouso del leader; i token di adesione sono monouso, scadono dopo 30 min e sono legati alla richiesta di certificato e a ciò che il nodo dice di sé. Un nodo che entra invia la sua richiesta solo su una connessione fissata al certificato web dell'emittente, dopo che la CA del token ha firmato per quel certificato. Il cluster firma la sua risposta (certificato, peer, chiave dei dati) per quella richiesta, così niente tra le due macchine può modificarla |
| OpsTend → Proxmox e sorgenti di rete | Account con i privilegi minimi (sola lettura dove una sorgente si limita a leggere); certificato HTTPS fissato all'aggiunta; SNMPv3 firmato e cifrato, SNMPv2c solo dove una persona lo ha scelto |
| OpsTend → Linux | Chiavi SSH, `StrictHostKeyChecking=yes` con un known_hosts fissato |
| Sorgenti di nuovi servizi → catalogo | Un adattatore trovato è un dato non fidato: letto con le regole dei tuoi adattatori, immagini fissate per digest, attestazioni di build firmate verificate e mostrate, solo host fissi interrogati con limiti di dimensione e di tempo, un token GitHub inviato solo ad `api.github.com`. Non viene installato nulla; una persona lo aggiunge come bozza, che gira in sandbox finché un amministratore non lo approva. Una release più recente di un servizio approvato o fornito lo sostituisce da sé solo se le sue immagini sono firmate dal suo repository e non può raggiungere nulla di più; altrimenti la approva un amministratore, e le applicazioni la ricevono comunque come aggiornamento provato. ([dettagli](../adapters.md#services-their-projects-publish)) |
| Aggiunta di un host | La persona conferma prima la chiave host SSH o l'impronta del certificato; la password o la chiave viene usata una volta, tenuta solo in memoria e mai replicata |
| Host esterno → la tua rete | Il firewall dell'hub VPN gli lascia raggiungere solo le due porte di OpsTend, a meno che tu non gli consenta tutta la tua rete; un VPS preso non apre la tua LAN |
| Configurazione della VPN (root) | Uno schema verificato senza hook né testo libero; applicato con elenchi di argomenti per `ip`, `wg` e `nft` |
| Spostamento di dati | Da nodo a nodo tramite il TLS reciproco del cluster; l'importazione lato root non segue mai i link simbolici e non elimina nulla da un flusso incompleto |
| Indirizzi fissi | Solo indirizzi privati; un indirizzo in uso altrove non viene preso, e vengono rimossi solo gli indirizzi aggiunti da OpsTend |
| Copia di un'applicazione (aggiornamento, impostazioni, test di ripristino) → rete | Una sandbox isolata sull'host dell'applicazione: nessuna porta aperta, nessun dispositivo, nessun indirizzo fisso, nessun percorso verso altre applicazioni. Riceve la stessa via d'uscita dell'applicazione in esercizio e niente di più (nessuna, il suo elenco consentito tramite un proxy in uscita tutto suo, o internet), mai la rete locale o l'host, qualunque cosa l'applicazione possa raggiungere lì ([che cosa può raggiungere la copia](aggiornamenti-applicazioni.md#che-cosa-puo-raggiungere-la-copia)). Le sue cache sono una copia di quelle dell'applicazione, che non torna mai indietro. Tutto ciò che la riguarda viene rimosso dopo. Le sandbox per gli adattatori scritti da un modello non raggiungono nulla |
| Build di un adattatore → immagine compilata dai sorgenti | Solo quando il progetto non pubblica un'immagine o una persona sceglie di compilare. Root scarica i sorgenti di un commit da GitHub in una cartella a sé e ne registra lo SHA-256. `podman build` gira in un proprio namespace utente senza alcuna capability tranne cinque per estrarre file, con `--pull=never`, al massimo 2 CPU, 4 GB di memoria e un'ora, nella rete di una sandbox isolata: nessun host, nessuna rete locale, nessun'altra applicazione, Internet solo tramite un proxy in uscita verso gli host che una persona ha consentito. Gli argomenti della build portano solo l'indirizzo del proxy, mai un segreto. Il log del proxy dice quali host la build ha raggiunto e quali le sono stati rifiutati. I container avviano l'immagine tramite il suo ID e non la scaricano mai; tra host viaggia solo come archivio OCI tramite il TLS reciproco dei nodi con un ticket monouso ([compilare dai sorgenti](../adapters.md#building-from-source)) |
| Applicazione → host e rete | Un firewall dell'host (`opstend isolate`) chiude ogni rete dei workload: dall'esterno dei container si entra solo dalle porte pubblicate (una connessione instradata direttamente all'indirizzo di un container viene scartata); dove ufw è attivo, viene aperto per un'applicazione solo come una persona lo ha approvato ([un host con ufw](gestione.md#un-host-con-ufw)), e l'approvazione segue l'applicazione su un altro host; verso il proprio host solo DNS; nessuna rete privata (LAN, VPN, altre applicazioni) a meno che una persona non le consenta «Può raggiungere dispositivi nella tua rete locale», e anche allora non il proprio host. Viene impostato prima che parta il primo container, ripristinato all'avvio prima che i container tornino, ricostruito ogni volta che l'agente o il nodo si avvia (anche dopo un aggiornamento a una nuova versione, le cui regole possono essere diverse) e dall'agente se è stato rimosso. I container girano inoltre nel proprio user namespace, con tutte le capability rimosse e senza poter ottenere nuovi privilegi; l'agente non avvia un container senza tutte e tre le cose (accetta gli inoltri, il proxy in uscita e le sonde di OpsTend 1.111.4 e precedenti, nella loro forma esatta, mentre una flotta si aggiorna). Sugli host con AppArmor girano con il profilo `opstend-containers` di OpsTend. Prima che i container partano, OpsTend verifica con l'etichetta che avranno che possano aprire socket di rete, mantiene la forma del profilo con cui questo kernel li consente (con o senza ABI 4.0) e non avvia nulla se AppArmor li rifiuta con ogni forma; AppArmor non viene mai disattivato. Una parte che avvia container propri (un runner CI, un verificatore con sandbox; campo dell'adattatore `nested_containers`, che solo una persona può concedere) vede in più i percorsi sotto `/proc` che Podman maschera, così i suoi container possono montare un proprio `/proc`. Sugli host con AppArmor gira con il profilo `opstend-nested`: quello di ogni container, più gli user namespace e i mount al loro interno. Questi mount non si limitano a ciò di cui è fatto un container: il profilo consente alla parte di montare, in namespace propri, qualsiasi tipo di file system che il kernel permette lì. Mantiene il suo user namespace e non riceve capability né dispositivi; l'agente rifiuta l'opzione in ogni altra forma o senza entrambe le cose. Il filtro seccomp del container e le altre regole del profilo restano in vigore. Non si conosce una via per uscire dal container in questo modo, ma una parte simile raggiunge più codice del kernel rispetto alle altre applicazioni: concedilo solo a un servizio di cui ti fidi fino a quel punto, oppure mettilo su un host a sé, per esempio una macchina virtuale. Dove AppArmor applica i profili dell'host anche in base al percorso di un programma (AppArmor 5, Ubuntu 26.04), questi varrebbero per i programmi con lo stesso percorso dentro i container, perché il profilo di `crun` si somma a quello del container. Lì Podman esegue crun tramite `/usr/local/libexec/opstend-crun` (impostato in `/etc/containers/containers.conf.d/51-opstend-runtime.conf`), che entra nei container sotto `opstend-containers` o `opstend-nested` dal profilo imposto `opstend-runtime`; questo consente tutto, così ai container resta solo il profilo di OpsTend e i programmi dell'host mantengono i loro. Vale anche per un container root che avvii a mano con uno dei due profili; tutti gli altri usano crun come prima, come ogni container finché mancano il wrapper o `opstend-runtime`, o un OpsTend precedente ha riscritto il profilo del container. Una tua impostazione del programma di `crun` resta. Un container già in esecuzione lo riceve al prossimo avvio. Per rimuoverlo, elimina prima il file `.conf`, poi il wrapper (`opstend prepare-containers` li aggiungerebbe di nuovo). |
| Internet → applicazione pubblicata | Solo l'ingresso pubblico è aperto a internet (TCP 80 e 443). Il suo container è isolato come un'applicazione, con una capability in più per tenere queste porte; raggiunge esattamente l'indirizzo e la porta di ogni servizio pubblicato e nient'altro sul suo host, nella tua rete locale o nella VPN. La sua interfaccia di amministrazione è un socket Unix nel container. Una configurazione viene controllata prima di essere caricata, e un nome che non risponde viene ritirato ([Pubblicare un'applicazione](../publishing.md)) |
| Notifica → approvazione | Disattivata per impostazione predefinita. Un link è firmato con una chiave del cluster (HMAC-SHA256), nomina un'operazione così come è stata vista in anteprima e un account, dura quattro ore e funziona una volta (ricordato su ogni nodo); aprirlo non decide nulla; il ruolo dell'account viene controllato all'uso; le modifiche che richiedono un amministratore non vengono mai approvate così; disattivare la funzione elimina la chiave. I messaggi Web Push sono cifrati per il browser (RFC 8291); i servizi push devono essere indirizzi HTTPS pubblici |
| Versioni → nodi | Firma Sigstore di SHA256SUMS legata all'identità del workflow di rilascio; checksum del wheel; ogni dipendenza installata nella versione con cui la release è stata testata (il suo `uv.lock` viaggia nel wheel); nel dubbio chiuso; ritorno automatico alla versione precedente quando la nuova non è sana |
| Build di un adattatore → pagine web | Solo pagine `http(s)` che una persona indica o a cui rimanda il README, quattro per build; ogni indirizzo a cui si risolve il nome deve essere pubblico, la connessione va all'indirizzo controllato, i reindirizzamenti vengono controllati di nuovo; limiti di dimensione e di tempo; solo testo, dato al modello come dati ([documentazione su altri siti web](../adapters.md#documentation-on-other-web-sites)) |
| Modello → azioni | L'output del modello è un dato; le azioni vengono controllate rispetto al registro e richiedono la stessa approvazione di ogni operazione |
| Altri programmi di IA → OpsTend ([MCP](../mcp.md)) | Un accesso di IA separato che funziona solo su `/mcp` e `/a2a`; al massimo il ruolo di operatore; nessuno strumento approva un'operazione o tocca un segreto, e le route di approvazione rifiutano le sessioni di IA; origini di browser estranee rifiutate; ogni chiamata registrata nell'audit |
| Altri agenti → Zorec ([MCP `ask_zorec`, A2A](../agents.md)) | Lo stesso accesso di IA decide cosa vede Zorec e se prepara operazioni; un'operazione preparata attende una persona; Zorec non riceve shell, console né app per un altro programma; il suo modello e il permesso di inviare fuori dati della flotta sono impostazioni di OpsTend, mai di chi chiama; 20 domande per accesso in 5 minuti; ogni domanda registrata nell'audit con accesso, protocollo e operazioni; un interruttore lo spegne |
| Zorec per un amministratore | Interrogato nell'app web, Zorec lavora con i diritti di chi chiede, anche di amministratore, ricontrollati prima di ogni offerta e chiamata di strumento; con un token API, via MCP o A2A resta al massimo operatore. Una modifica è sempre solo un pulsante, poi un'operazione che una persona approva; un'operazione preparata da Zorec che solo gli amministratori possono approvare non viene mai avviata dalle regole. Zorec può proporre qualsiasi impostazione, anche una che sposta diritti o controllo (automazione e regole di approvazione, accesso, Zorec stesso, segreti e controller, registro di controllo): l'anteprima dell'operazione dice allora che cosa sposta. I valori delle impostazioni di amministratore sono mostrati alla persona sul pulsante, non inviati al modello |

## Altri sistemi di agenti

Sistemi di agenti come Hermes Agent, Claude Code o Codex possono fare domande a Zorec e
affidargli compiti tramite MCP (`ask_zorec`) o A2A ([come](../agents.md)). Ciò che vale,
qualunque cosa faccia l'altro agente:

- **Decide l'accesso di IA.** Zorec riceve i diritti dell'accesso, mai più di un
  operatore. Un accesso in sola visione riceve risposte e proposte, mai un'operazione
  preparata.
- **Una persona approva.** Le modifiche di Zorec diventano operazioni richieste da
  `ai:<access>`; nessun protocollo ha un modo per approvare, e le route di approvazione
  rifiutano le sessioni di IA.
- **Meno che nell'app.** Per un altro programma Zorec non ha comandi di shell, console né
  app in cui agire, qualunque cosa le impostazioni consentano alle persone.
- **Le regole di OpsTend sul modello.** Il modello, e se i dati della flotta possano
  lasciare la rete, sono impostazioni di OpsTend. Un modello fuori dalla rete senza quel
  permesso non viene usato.
- **Limitato e registrato.** 20 domande per accesso in 5 minuti; ogni domanda è nel log
  di audit (`zorec.agent`) con l'accesso, il protocollo, le operazioni e il modello. Il
  nome proprio del programma viene registrato come lo fornisce, il che non prova nulla.
- **Disattivabile.** *Lavorare per altri agenti di IA* in Impostazioni → Zorec e IA lo
  disattiva.

Ciò che OpsTend non può controllare è cosa fa l'altro agente con i suoi altri strumenti e
con le risposte. Una risposta contiene nomi e stati della tua flotta; dai a quell'agente
solo un accesso con i diritti che gli servono, e leggi un'operazione preparata prima di
approvarla. L'Agent Card in `/.well-known/agent-card.json` è pubblica, come la pagina di
accesso: dice che Zorec c'è e in quale versione, niente sulla flotta.

## Macchine in un'altra sede

Un host aggiunto come **esterno** è il più esposto verso l'esterno. Quando lo aggiungi
scegli quanto ti fidi. **Completamente fidato** lo tratta come una macchina di casa: può
ricevere un voto e prendere in carico applicazioni, ad esempio in un cluster di server in
affitto, e chi se ne impadronisce controlla la flotta. **Gestito**, il predefinito, riceve
gli stessi aggiornamenti, backup e applicazioni di ogni altra macchina, ma si limita a
eseguire:

- Di tutto ciò che un membro del cluster può chiedere a un altro, può solo riferire su se
  stesso: che è vivo, l'inventario della propria macchina, la salute delle proprie
  applicazioni e che ha rimosso una vecchia copia di una di esse. Il leader controlla ogni
  rapporto rispetto al certificato del nodo. Ogni altra richiesta viene rifiutata e
  registrata, e così ogni nuovo endpoint finché non è elencato.
- Non può ricevere un voto, distribuire codici di connessione o comandare altre macchine.
  La pianificazione non lo rende mai votante.
- Se una macchina è esterna lo decide chi crea il suo codice di connessione, non la
  macchina che lo usa.
- La sua app web mostra solo dove accedere. I token API lì non funzionano.

In **Cluster e ruoli → Può decidere** scegli quali dei tuoi nodi completamente fidati
possono essere controller. Un nodo escluso perde il suo voto, un nodo alla volta, anche
quando in quel momento guida. Resta un membro a pieno titolo con i dati del cluster; per
togliergli anche quelli, aggiungilo di nuovo come gestito.

### Che cosa conserva una macchina gestita

Una macchina gestita non fa parte del consenso del cluster. Non conserva **nessuna copia
dei dati del cluster e nessuna chiave dei segreti salvati**. Il leader le invia ogni
pochi secondi una *vista* con solo:

- i nomi e gli indirizzi dei nodi, e quali di essi possono decidere;
- la propria macchina, le proprie applicazioni (e quelle spostate altrove di cui deve
  fermare la vecchia copia), i loro adattatori e la loro salute;
- quali certificati non sono più benvenuti, e il nome della copia più recente dello stato
  di OpsTend (conserva quella [copia](ripristino-dopo-disastro.md), che non può leggere).

Quando i segreti sono in OpenBao, la vista dice anche dove si trova e di quale certificato
fidarsi, ma nulla con cui accedere. La macchina si autentica con il proprio certificato del
cluster e OpenBao le lascia leggere solo i segreti delle sue applicazioni (e ciò che una
persona ha concesso).

Non conserva account, token API, segreti, regole di automazione, operazioni né nulla
sulle applicazioni delle altre macchine. Quando un controller le chiede di avviare o
modificare un'applicazione, il comando porta solo i segreti di cui quell'applicazione ha
bisogno, e vengono salvati su quella macchina come segreti propri dell'applicazione.

**Le macchine aggiunte prima di questo** avevano una copia completa. Appena eseguono
questa versione, la eliminano, chiave compresa, e riscrivono i loro file di database. Ciò
che c'era sul disco prima potrebbe essere ancora recuperabile. Se hai mai dubitato di una
macchina del genere, rimuovila, [sostituisci la chiave dei
dati](#sostituire-la-chiave-dei-dati) e cambia i segreti che avevi salvato.

Chi entra in una macchina gestita può leggere ciò che contengono le sue applicazioni, e
può riferire cose false su se stessa. Non può leggere né cambiare nient'altro tramite
OpsTend.

## Accesso

Le password sono salvate come hash scrypt; le sessioni sono cookie HttpOnly con
protezione CSRF, e i tentativi di accesso sono limitati. Perché un riavvio o un
aggiornamento non disconnetta nessuno, ogni nodo tiene le sue sessioni in un file proprio
(`sessions.db` nella directory dei dati, modalità 0600, mai nell'archivio replicato e mai
in un backup): solo un hash SHA-256 di ogni token di sessione, l'account, il suo stato
all'accesso e la scadenza. Il token CSRF è derivato dal token di sessione e non viene
salvato affatto. Uscire, una password o un ruolo cambiati, un secondo fattore e la
rimozione dell'account chiudono le sessioni salvate come prima; l'adesione a un altro
cluster o un ripristino le dimenticano. In **Impostazioni → Sicurezza
dell'accesso** puoi aggiungere un **secondo fattore**: un codice a tempo da un'app di
autenticazione (RFC 6238), configurato con un codice QR.

- Un codice funziona una volta, su ogni nodo del cluster.
- Dieci codici di ripristino vengono mostrati una volta, per un telefono perso; ognuno
  funziona una volta. Vengono conservati solo i loro hash, e la chiave condivisa è
  salvata cifrata.
- I tentativi sono limitati per persona, da qualunque indirizzo arrivino. Chi ha la
  password può quindi anche tenerti fuori per qualche minuto.
- Disattivarlo o ottenere nuovi codici di ripristino richiede la password e un codice. I
  token API non possono cambiare il modo in cui qualcuno accede.
- Persi entrambi: `sudo opstend second-factor-off <user name>` su una macchina della tua
  rete. Chi ha root lì controlla comunque OpsTend; le macchine in un'altra sede non
  possono farlo.
- I token API sono credenziali separate: il secondo fattore non vale per loro. Dagli una
  durata breve.

### Account

Gli amministratori aggiungono persone in **Impostazioni → Account**. Un ruolo vale per
tutta la flotta; i diritti per sede non esistono ancora.

| Ruolo | Può |
| --- | --- |
| Osservatore | vedere tutto e non cambiare nulla, tranne la propria password, il secondo fattore e la lingua |
| Operatore | inoltre modificare i sistemi e approvare operazioni |
| Amministratore | inoltre gestire account, il cluster, le impostazioni e le console |

- Aggiungere, modificare o rimuovere un account richiede la password dell'amministratore
  stesso.
- Ogni richiesta rilegge l'account: un nuovo ruolo, una nuova password o una rimozione
  chiude le sessioni di quella persona su ogni nodo, appena il nodo ha la modifica.
  Attivare un secondo fattore chiude allo stesso modo le sue altre sessioni.
- Rimuovere un account rimuove anche i token API che quella persona ha creato. Un token
  non ha mai più diritti di quelli che il suo creatore ha ora.
- C'è sempre almeno un amministratore, e nessuno rimuove il proprio account.
- Un'operazione già approvata gira comunque quando la persona che l'ha approvata viene
  rimossa.

**L'account di emergenza.** Un amministratore locale è l'account di emergenza: il primo
amministratore creato nella configurazione iniziale e, in un'installazione precedente,
l'amministratore locale più vecchio (marcato automaticamente, una volta). **Impostazioni →
Account** lo contrassegna. Accede con una password memorizzata qui, quindi funziona quando
un provider di identità non risponde, su una macchina isolata dal cluster e dopo un
ripristino. Non può essere rimosso né declassato, nemmeno da un altro amministratore. Per
sostituirlo, apri **Modifica** su un altro amministratore locale e rendi quell'account
l'account di emergenza; ce n'è sempre esattamente uno. Altri account locali restano
possibili: solo questo ha la protezione in più.

**Persa la password dell'unico amministratore?** Esegui `sudo opstend emergency-reset` in
un terminale su una macchina con diritto di voto (va bene `ssh -t`). Dopo che hai scritto
`reset`, imposta una password casuale per l'account di emergenza (`--user <name>` sceglie
un altro amministratore locale), disattiva il suo secondo fattore, termina le sue sessioni
su ogni nodo e mostra la password una sola volta. La password non viene registrata né
scritta in alcun file, e il registro di audit riporta «root on this machine» senza di
essa. Il comando richiede il servizio in esecuzione e la maggioranza del cluster: se manca
uno dei due, lo dice e non cambia nulla. Una macchina di un'altra sede lo rifiuta. Chi ha
root su una macchina con diritto di voto controlla comunque OpsTend. I token API
dell'account continuano a funzionare; revocali in **Impostazioni → Accesso API** se
facevano parte della perdita.

Le passkey non sono ancora supportate.

### Accedere con il tuo provider di identità

In **Impostazioni → Account**, OpsTend può offrire un pulsante per accedere con qualsiasi
provider **OpenID Connect**: authentik, Keycloak, Zitadel, Microsoft Entra ID, Google e
altri.

1. Presso il provider, crea un client per OpsTend e registra gli indirizzi di
   reindirizzamento che la pagina mostra, uno per controller
   (`https://<controller>:8443/api/auth/oidc/callback`). Un client confidenziale riceve
   un segreto; anche uno pubblico funziona, con il solo PKCE.
   Con il servizio di accesso della flotta, un nuovo client ammette solo i membri del suo
   **gruppo** (`<name>-users` se non ne indichi un altro; `*` significa ogni account):
   aggiungi lì chi deve accedere, nell'interfaccia di amministrazione di authentik, oppure
   indica un gruppo della Directory. Chi non ne fa parte viene rifiutato; il tuo account
   locale continua a funzionare.
2. In OpsTend inserisci l'indirizzo del provider (il suo *issuer*), l'id e il segreto del
   client, e quali **gruppi** diventano amministratori, operatori o osservatori. *Prova la
   connessione* legge le impostazioni e le chiavi del provider.

Come viene controllato:

- Flusso Authorization Code con **PKCE** (S256), `state` e `nonce`; il codice vale solo
  nel browser che ha iniziato l'accesso, e una volta sola.
- La firma dell'ID token viene verificata con le chiavi pubblicate del provider (RSA,
  ECDSA, EdDSA; mai HMAC o "none"), e così emittente, destinatario, scadenza e nonce.
- I gruppi vengono dal token o dall'endpoint userinfo (claim `groups` per impostazione
  predefinita; `realm_access.roles` per i ruoli di realm di Keycloak). **Nessuno senza un
  gruppo che riceve un ruolo viene fatto entrare**, e il ruolo segue i gruppi a ogni
  accesso.
- Il segreto del client è salvato cifrato come gli altri segreti; ci si può fidare di una
  CA privata del provider solo per questa connessione.

Cosa cambia per chi accede in questo modo:

- Non ha una password in OpsTend. Dove un'azione richiede la tua password (account,
  codice di ripristino, chiave dei dati, storage fuori dalla flotta), conta invece un accesso
  degli **ultimi dieci minuti**; altrimenti esci e accedi di nuovo.
- Il suo secondo fattore è compito del provider.
- **Gli account locali continuano a funzionare**, e l'ultimo amministratore locale non
  può essere rimosso né declassato da nessuno: quando il provider non funziona, quell'account
  è la via per rientrare.

Provato il 1º dicembre 2026 con Keycloak 26.8 nel lab, in un browser vero, con un client
confidenziale e la CA propria del provider.

## Le operazioni e cosa possono ricevere

Ogni modifica è un'operazione. `POST /api/jobs` crea operazioni libere solo per azioni i
cui parametri non richiedono altri controlli; le azioni che modificano applicazioni, il
cluster o la VPN vengono preparate dai loro endpoint. Chiunque abbia preparato
un'operazione, eseguirla controlla di nuovo ciò che conta: un'applicazione riceve solo i
segreti salvati per lei, un backup deve appartenere all'applicazione indicata
nell'anteprima, e niente viene avviato una seconda volta finché il suo host risponde.
Rimuovere nodi e modificare la VPN richiedono l'approvazione di un amministratore.

## Vulnerabilità di host e applicazioni

Ogni sei ore il leader analizza ogni host Linux gestito e l'immagine di ogni applicazione
in esecuzione; **Scansiona ora** nella pagina Sicurezza avvia una scansione nel mezzo (al
massimo una volta ogni dieci minuti), e un host viene riesaminato quando un'operazione ha
installato i suoi aggiornamenti.

Da dove viene la conoscenza delle falle è un servizio di sistema, descritto in
[Dati sulle vulnerabilità](dati-di-vulnerabilita.md):

- Il [servizio di dati sulle vulnerabilità](https://github.com/grethel-labs/advisories),
  gestito da OpsTend come servizio di sistema (una nuova installazione lo configura da
  sé) o tuo altrove. La scansione interroga solo quel servizio; OpsTend non ha una
  ricerca propria. Per le immagini Trivy gira come container di un digest fisso, così
  nessuno scanner viene installato da nessuna parte, e si limita a elencare il contenuto
  (un documento CycloneDX) del digest che gira davvero; non scarica alcun database.
  Niente della scansione lascia la tua rete; una flotta senza internet si può analizzare
  finché il servizio ha i suoi dati.

Ciò che non si può controllare non viene mai mostrato come pulito: un'immagine che non si
può analizzare, un host che non risponde, una distribuzione per cui il servizio non ha
dati (Fedora e Arch Linux ARM non ne hanno da nessuna parte; Arch Linux solo in un servizio che copia il suo security tracker) compaiono ciascuno come
*Scansione di sicurezza incompleta* con il motivo e cosa fare. Senza dati sulle
vulnerabilità (nessun servizio, caricamento in corso, nessuna risposta) un rilievo e un
problema dicono *Dati sulle vulnerabilità non disponibili dal …* e perché; ciò che era
noto resta, l'hardening degli host continua a essere controllato, e i passi di
protezione basati su rilievi noti vanno avanti. OpsTend ripara e sposta un servizio che
gestisce come ogni applicazione.

Un'immagine proposta da un aggiornamento viene controllata già quando viene proposta (segreti
incorporati e impostazioni dell'immagine), e l'anteprima dell'aggiornamento ne dice il risultato
([Aggiornamenti delle applicazioni](aggiornamenti-applicazioni.md#che-cosa-contiene-unimmagine-appena-proposta)). I rilievi sono da esaminare;
non bloccano nulla.

Oltre alle falle nei pacchetti di un'immagine, la scansione segnala gli **avvisi di
sicurezza del software dell'applicazione stessa** che riguardano la sua versione in
esecuzione: gli avvisi di GitHub sul suo repository sorgente e le voci di OSV che lo
riguardano, recuperati dal servizio di dati sulle vulnerabilità quando OpsTend cerca nuove versioni (vedi
[Aggiornamenti delle applicazioni](aggiornamenti-applicazioni.md#note-di-rilascio-e-avvisi-di-sicurezza)).
Sono rilievi dello stesso tipo, ordinati allo stesso modo; GitHub e OSV ricevono dal servizio solo il
nome del repository e la versione in esecuzione. Una versione che ne corregge uno viene
offerta con più urgenza, mai installata da sola dove altrimenti chiederebbe.

Un rilievo conserva il giorno in cui è stato visto per la prima volta. Uno che una
scansione successiva non trova più viene mostrato come risolto per 30 giorni.

Un'applicazione conta come raggiunta da internet quando ha un ingresso pubblico attivo e
aperto a indirizzi fuori dalle reti private – tramite l'ingresso di OpsTend o un tuo
reverse proxy –, oppure quando offre una porta su una macchina in un'altra sede (davanti
a un server in affitto non c'è nessuna rete). Conta anche l'ingresso pubblico stesso. Una
porta che un adattatore marca come per il pubblico, senza ingresso, è raggiungibile solo
nella rete locale e non conta. Quando un'applicazione raggiunta da internet ha una falla
dall'elenco della CISA delle vulnerabilità con sfruttamento noto, OpsTend propone di
**revocare i suoi ingressi pubblici** (il nome smette di rispondere, l'applicazione
continua a girare all'interno) e di **isolarla**: si riavvia una volta senza porte
pubblicate e mantiene i suoi dati. *Riapri* ripristina esattamente le porte che aveva.
Sono tutte operazioni normali con anteprima e ritorno indietro.

### Proxmox VE

La scansione completa controlla anche ogni sistema Proxmox che OpsTend usa, tramite la sua
API e con il token di OpsTend (in sola lettura):

| Rilievo | Gravità | Quando |
| --- | --- | --- |
| Il firewall di Proxmox è disattivato | alta | il firewall del datacenter è disattivato: nessuna regola di un nodo o di un guest viene applicata |
| Il firewall di un guest è disattivato | bassa | il firewall del datacenter è attivo, ma non quello del guest, oppure nessuna delle sue schede di rete lo usa |
| root può accedere senza secondo fattore | alta | `root@pam` non ha alcun fattore TOTP, WebAuthn, U2F o Yubico (le chiavi di recupero da sole non contano) |
| Un utente può accedere senza secondo fattore | media | ogni altro utente attivo, tranne `opstend@pve` (che accede solo con il suo token) |
| Un token API ha tutti i diritti di root | alta | un token di `root@pam` senza separazione dei privilegi |
| Un token API ha tutti i diritti del suo utente | media | ogni altro token senza separazione dei privilegi, tranne quello di OpsTend |
| Proxmox non esegue il backup di nulla | media | nessun job di backup è attivo |
| Un guest non è in alcun job di backup | bassa | ci sono job di backup attivi, ma nessuno seleziona il guest (un job disattivato non conta, anche se l’elenco di Proxmox lo conta) |
| Al ruolo di OpsTend in Proxmox mancano dei privilegi | media (configurazione) | il ruolo `OpsTend` ha meno privilegi di quelli che riceve ([gestione](gestione.md#aggiungere-host-nellapp-web)); solo per un sistema Proxmox aggiunto nell’app web con il token di OpsTend, mai per uno del file di configurazione |

I rilievi sull’intero cluster compaiono una volta, sul suo primo nodo. Proxmox risponde
agli elenchi degli utenti e dei secondi fattori solo con l’utente dell’account quando a
questo mancano `Sys.Audit` e `User.Modify` su `/access/groups`; OpsTend lo controlla prima,
e senza questi diritti il controllo è «incompleto», non «a posto». Un sistema Proxmox che
non risponde conserva i suoi rilievi. Le regole del firewall sono in **Rete → Sorgenti**
([sorgenti di rete](../network-sources.md#the-firewall-of-a-proxmox-system)).

## L'ingresso pubblico

L'ingresso è l'unico punto di una flotta pensato per essere aperto a internet; per questo
è costruito per contenere poco e raggiungere poco.

**Che cos'è.** Un container con Caddy, su un host che scegli tu: dall'immagine ufficiale
nella versione che l'adattatore di OpsTend nomina, oppure da una tua immagine, indicata
dal suo digest e controllata prima di girare ([contratto dello
slot](../reference/interfaces.md#public-entry)). Gira come ogni applicazione: il proprio
intervallo di utenti, nessun nuovo privilegio, un file system root in sola lettura, tutte
le capability rimosse tranne quelle che riceve ogni container e `NET_BIND_SERVICE`,
l'unica che un adattatore può chiedere. Contiene le chiavi private dei certificati per i
nomi pubblicati e il suo account presso l'autorità di certificazione, e niente di
OpsTend: nessun token, nessun certificato del cluster, nessun segreto di
un'applicazione.

**Che cosa può raggiungere.** Da solo nient'altro che internet (per l'autorità di
certificazione; una tua autorità in una rete privata viene aperta come un indirizzo e
una porta). Per ogni pubblicazione attiva esattamente un indirizzo e una porta: tramite
una rete tutta sua con quell'unico servizio sullo stesso host, oppure tramite una regola
firewall verso un altro host. Finché una pubblicazione è attiva, una porta marcata per il
pubblico accetta nuove connessioni solo dall'ingresso; se ne occupa una seconda regola
firewall sull'host dell'applicazione. Un ingresso su un host esterno passa per la VPN,
dove l'hub gli lascia raggiungere quell'unico indirizzo e quell'unica porta. Revocare o
rimuovere una pubblicazione toglie di nuovo queste vie;
`nft list table inet opstend_isolation` su un host le mostra.

**Che cosa significa un'intrusione lì.** Chi si impadronisce del container
dell'ingresso può leggere e modificare il traffico di ogni nome pubblicato, usare le
chiavi dei certificati finché non vengono revocati, e parlare con le porte pubblicate
delle applicazioni pubblicate – ciò che internet può fare comunque per gli ingressi
aperti, e più di quanto possa fare per gli ingressi limitati a intervalli di indirizzi.
Non può raggiungere l'host, altre applicazioni, altre porte, la rete locale o OpsTend.
Limitare un ingresso a intervalli di indirizzi non sostituisce quindi l'accesso proprio
di un'applicazione.

**Come viene modificato.** Solo tramite operazioni. La configurazione viene generata da
ciò che è salvato e non contiene mai testo di una persona tranne il nome host
verificato, gli intervalli di indirizzi e le impostazioni dell'autorità di
certificazione. Caddy la convalida prima che venga caricata; una configurazione rifiutata
non sostituisce mai quella in uso. L'interfaccia di amministrazione ascolta su un socket
Unix nel container, non su una rete. L'agente root di OpsTend accetta le regole firewall
dell'ingresso solo come elenco verificato (indirizzi, porte, nomi di interfacce), mai come
testo per il firewall.

**Una tua immagine.** I controlli dicono che l'immagine contiene un Caddy 2 che accetta la
configurazione di OpsTend e si avvia dentro l'isolamento. Non dicono cos'altro c'è
dentro. Un plugin gira nello stesso isolamento – non raggiunge più dell'host o della rete
di quanto possa l'ingresso –, ma vede ogni richiesta di ogni nome pubblicato e le chiavi
dei certificati. Usa un'immagine che hai costruito tu o di cui ti fidi. Il suo digest
fissa ciò che gira; OpsTend la analizza per vulnerabilità note come ogni immagine in
esecuzione e non offre aggiornamenti per essa. Con un tuo reverse proxy non vale nulla di
questa sezione: OpsTend lì non isola niente.

**Destinazioni che parlano HTTPS.** L'ingresso verifica il loro certificato rispetto a ciò che
una persona ha confermato ([il certificato della
destinazione](../publishing.md#the-targets-certificate)), quindi una macchina che prende
l'indirizzo della destinazione non riceve richieste. Per mostrare un certificato prima che
qualcosa venga aperto, l'agente root di OpsTend esegue un solo comando fisso,
`opstend entry-certificate`, su un host vicino alla destinazione. Accetta un indirizzo IPv4 di
una rete privata (RFC 1918, o l'intervallo condiviso 100.64.0.0/10), una porta e con che cosa
confrontare. Non si connette mai all'host stesso, al suo collegamento locale o a internet, fa
solo handshake TLS, termina dopo 45 secondi e mostra solo certificati e il risultato della
verifica.

**Pagine di amministrazione.** Un adattatore può indicare percorsi che non dovrebbero essere
aperti a internet, e la pubblicazione li blocca a meno che una persona scelga altrimenti
([percorsi chiusi](../publishing.md#closed-paths)). L'ingresso rifiuta anche le altre
grafie di un tale percorso, anche con parametri di percorso o barre rovesciate. Non può
sapere che cosa un'applicazione legga oltre a ciò in un percorso (un percorso che decodifica
due volte, caratteri Unicode simili, o un'intestazione che ne indica un altro): l'accesso
proprio dell'applicazione resta necessario.

**Che cosa non c'è.** L'ingresso chiede l'accesso solo davanti ai nomi che lo
richiedono, tramite il servizio di sistema Utenti e accesso; non filtra le
richieste (nessun web application firewall) e non limita quanto spesso un indirizzo può
chiedere. Le metriche proprie di Caddy sono disattivate: tengono contatori per ogni
grafia del nome richiesto, che un estraneo potrebbe usare per riempire la memoria.
OpsTend conta invece le richieste dal log degli accessi.

**OpsTend stesso sotto un nome pubblico.** L'app web di OpsTend si pubblica come
qualsiasi porta di un host (destinazione: il controller, porta 8443, la destinazione
parla HTTPS). La porta 8443 conta come porta di amministrazione, quindi l'accesso
davanti a essa è predefinito. Se l'accesso di OpsTend usa lo stesso servizio di identità
(*Accedere con il tuo provider di identità*, con l'indirizzo di ritorno del nome
pubblico), l'accesso all'ingresso viene ripreso: il pulsante accede senza chiedere di
nuovo. Gli account locali continuano a funzionare dietro l'ingresso e all'indirizzo
proprio del controller. OpsTend vede il nome pubblico in `Host`, anche quando la
destinazione parla HTTPS, e prende l'indirizzo della persona da `X-Forwarded-For` solo
nelle richieste dall'indirizzo di tunnel di un ingresso, così i limiti dei tentativi e
il registro nominano la persona e non l'ingresso.

## Segreti

OpenBao tiene i segreti di applicazioni e servizi; OpsTend tiene integrati solo i propri
dati di accesso. Vedi [Segreti e OpenBao](segreti.md).

Un segreto che OpsTend ha generato per un'applicazione (ad esempio la password della sua
pagina) viene mostrato solo a un amministratore che ha effettuato l'accesso all'app web,
mai con un token API, uno alla volta in **Segreti generati** nella pagina
dell'applicazione. Ogni volta viene registrata nel log di audit (`workload.secret.reveal`),
e la risposta non viene messa in cache.

I segreti stanno in file sotto `/etc/opstend/secrets` (0600, proprietario `opstend`) o in
credenziali di systemd. Non vengono mai salvati nello stato replicato, nelle operazioni,
nei log o nel contesto di Zorec. I token di adesione sono l'eccezione: il segreto monouso
viene replicato perché ogni votante possa verificare la prova; scade dopo 30 minuti e
viene eliminato all'uso.
Un token creato da un'operazione per la propria nuova macchina virtuale smette di valere anche
quando quell'operazione finisce: così una macchina che nessuno completa non può aderire più
tardi. I token creati da una persona non sono legati ad alcuna operazione, e nemmeno quelli di un
leader con una versione precedente.

### Valori eliminati

Un valore che OpsTend elimina (una chiave o un token in attesa di un'operazione, un segreto)
viene cancellato nei file del database al momento dell'eliminazione. Il registro replicato lo
contiene ancora finché non viene compattato: dopo 1000 modifiche e in ogni caso entro un
giorno. Poi i registri di scrittura anticipata vengono svuotati. I file scritti da una
versione precedente vengono riscritti una volta, quando il disco ha spazio per il doppio
della loro dimensione.

Oltre a questo restano: le copie dello stato di OpsTend fatte prima dell'eliminazione
(cifrate, sette su ogni nodo e una all'esterno), i backup o le istantanee del disco o della
macchina virtuale e ciò che il disco stesso conserva dei blocchi sovrascritti (frequente con
gli SSD). Se un valore eliminato può essere trapelato, cambialo.

## Sostituire la chiave dei dati

I segreti salvati sono cifrati con una **chiave dei dati** che possiede ogni nodo che
conserva i dati del cluster. Sostituiscila in **Impostazioni → Backup di OpsTend**
(richiede la tua password; i token API non possono), ad esempio dopo aver rimosso una
macchina di cui non ti fidi più.

1. Il leader crea la nuova chiave. Ogni nodo che conserva i dati la recupera, cifrata per
   il proprio certificato; le macchine gestite non ne ricevono mai una.
2. Quando ogni controller raggiungibile la possiede, e almeno una maggioranza, tutti i
   segreti vengono cifrati di nuovo e la chiave attuale cambia, in un solo passo. Un
   segreto salvato proprio in quel momento non viene sovrascritto; segue subito dopo.
3. Da quel momento non viene più accettato nulla di cifrato con una chiave precedente.
   Ogni nodo rimuove la vecchia chiave appena nulla nella sua copia ne ha bisogno. Un
   nodo che era assente recupera la nuova chiave quando torna.

Le tue applicazioni continuano a girare; non serve riavviare nulla. Viene subito creata
una nuova [copia dello stato di OpsTend](ripristino-dopo-disastro.md). Le copie più
vecchie si aprono ancora con il codice di ripristino e contengono la vecchia chiave.

**Che cosa non fa:** non rende di nuovo segreta una password che qualcuno potrebbe aver
già letto, ad esempio da un disco rubato. Cambia quelle password stesse.

## Limiti dell'automazione

Il lavoro che crea disservizi attende la finestra di manutenzione, a meno che un
problema con sfruttamento noto sia raggiungibile dall'esterno. Quando si installano gli
aggiornamenti di sicurezza (subito, sfruttate in modo noto subito, o tutti nella finestra,
con una soglia facoltativa per gravità o EPSS) è un'impostazione a sé
([gestione](gestione.md#quando-si-installano-gli-aggiornamenti-di-sicurezza)). Ogni obiettivo ha un
budget di tentativi e un tempo di attesa; quando sono esauriti OpsTend si ferma e chiede.
L'interruttore di emergenza mette in pausa tutte le modifiche automatiche.

Le operazioni che le regole hanno approvato e che attendono ancora vengono giudicate
secondo le regole come sono nel momento in cui partirebbero: l'interruttore di emergenza
le trattiene, una categoria non più automatica chiede a te, e una finestra di
manutenzione spostata le sposta. Ciò che hai approvato tu gira come approvato.

## Il backup e il ripristino di OpsTend stesso

Le copie dello stato di OpsTend contengono tutto ciò che serve per controllare la flotta,
quindi esistono solo cifrate. Solo il codice di ripristino le apre; il cluster conserva
la metà pubblica della sua coppia di chiavi. Creare un codice richiede la password
dell'amministratore, e i token API non possono crearne uno né scaricare una copia.
Ripristinare richiede root su un nodo.

Dopo un ripristino, i messaggi di prima vengono rifiutati, così un controller dato per
perso non può riprendersi il cluster (vedi [ripristino dopo un
disastro](ripristino-dopo-disastro.md)). Un nodo che riceve una storia più recente la
adotta solo da un controller che conosce. Sulla porta del cluster, un nodo può chiedere
voti o inviare dati solo a proprio nome.

## Segnalazioni

Segnala le vulnerabilità in modo riservato tramite i GitHub security advisories di
`grethel-labs/opstend`.

## Certificati del cluster e rimozione di macchine

I nodi parlano tra loro solo tramite TLS 1.3 con certificati della CA propria del
cluster. Ogni richiesta viene anche controllata rispetto al certificato presentato su
quella connessione:

- Un nodo riferisce solo su se stesso.
- Un nodo in un'altra sede **senza voto** (di solito la macchina più esposta) non può
  comandare le altre: niente comandi, console, aggiornamenti, dati inviati o traffico di
  consenso.
- I certificati dei nodi rimossi vengono rifiutati, anche finché sono ancora validi.

I certificati dei nodi valgono 90 giorni. Ogni nodo rinnova il proprio, con la stessa
chiave, da 30 a 40 giorni prima della scadenza, senza riavvio. La chiave della CA è
posseduta dai nodi votanti, quindi perdere o rimuovere il primo nodo non blocca i nuovi
certificati. Se un nodo non è riuscito a rinnovare in tempo, **Operatività** ti chiama in
causa 14 giorni prima della scadenza.

**Rimuovere una macchina** (Cluster e ruoli → Rimuovi) è un'operazione. L'anteprima
indica cosa è d'ostacolo (applicazioni che girano ancora su una macchina sana, il
servizio VPN, troppo pochi votanti rimasti) e cosa andrà perso. Approvarla rifiuta da quel
momento il certificato della macchina e dimentica le sue applicazioni, i suoi backup e il
suo inventario.

Ciò che aveva già, lo tiene. Una macchina **gestita** non aveva né copia dei dati del
cluster né chiave. Un **controller o membro** aveva entrambi: se è stato rubato o
violato, [sostituisci la chiave dei dati](#sostituire-la-chiave-dei-dati) **e** cambia le
password, i token e le chiavi che hai salvato in OpsTend.

### Limite noto: ogni membro può scrivere i dati del cluster

Ogni membro attuale, anche un nodo senza voto, può inoltrare scritture al leader, perché
la sua app web permette di lavorare da lì. Una macchina violata potrebbe usarlo per
modificare i dati del cluster, che comprendono le operazioni. Tratta ogni nodo come
infrastruttura fidata, e rimuovine uno subito se lo sospetti.

## Scambio di chiavi e computer quantistici

Chi registra oggi traffico cifrato potrebbe aprirlo più tardi con un computer
quantistico. Ecco che cosa usa ogni connessione di OpsTend:

| Connessione | Scambio di chiavi |
| --- | --- |
| Nodo ↔ nodo (porta del cluster, TLS 1.3 reciproco) | `X25519MLKEM768`, X25519 combinato con ML-KEM-768. Dove il Python del nodo può scegliere i gruppi TLS (dalla 3.15), la porta del cluster non accetta altro, finché ogni nodo sa usare questo gruppo; finché uno non può (un nodo di una versione precedente durante un aggiornamento, o uno con un OpenSSL più vecchio), gli altri accettano anche gruppi classici, così resta raggiungibile. Con un Python precedente, OpenSSL 3.5 mette questo gruppo al primo posto, quindi i nodi si accordano su di esso, ma un client che offre solo gruppi classici non viene rifiutato. `cluster.post_quantum: preferred` accetta anche gruppi classici, per un nodo il cui OpenSSL non conosce quello ibrido |
| Browser e altri client ↔ porta web | Prima `X25519MLKEM768`; X25519 e le curve NIST restano accettati, così i client più vecchi continuano a funzionare. I client che parlano solo TLS 1.2 ottengono un gruppo classico |
| Chiavi consegnate a un nodo (la chiave dei dati all'adesione, le chiavi dei dati e la chiave della CA tramite la porta del cluster) | ECDH P-256 e ML-KEM-768 insieme: entrambi i segreti condivisi entrano in un unico HKDF-SHA256, come in X-Wing. Un nodo di una versione precedente non offre una chiave ML-KEM e riceve solo ECDH P-256 |
| WireGuard tra l'hub VPN e i nodi di OpsTend in altre sedi | Curve25519 e una chiave precondivisa casuale per ogni coppia, conservata cifrata nel cluster, sostituita ogni giorno e dopo la rimozione di un nodo. I tunnel esistenti ne ricevono una da soli appena ogni nodo ha una versione che la mantiene. Una VPN che gestisci tu usa ciò che dice la sua configurazione |
| SSH verso gli host | La scelta di OpenSSH, con le versioni attuali `mlkem768x25519-sha256` |

Non coperto: le firme dei certificati (ECDSA, Ed25519), Web Push (P-256, fissato dal
suo standard) e la cifratura delle copie dello stato di OpsTend stesso.

Un nodo in una macchina virtuale su libvirt si raggiunge tramite una porta del suo server (da
47500 a 47599). Quella porta lascia passare solo gli indirizzi dei nodi della flotta, e chi
chiama lo decide ancora la porta di cluster soltanto dal certificato client. L’elenco degli
indirizzi nasce da ciò che la flotta sa dei suoi nodi, mai da ciò che il nodo nella macchina
dice di sé. Il server configura la macchina nuova: riceve la chiave di configurazione monouso
e il token di adesione monouso sullo standard input. Questo non gli dà alcun potere nuovo,
perché un server può comunque leggere i dischi delle sue macchine. Se un nodo è registrato
con un nome, passano anche gli ultimi indirizzi di quel nome (fino a 8); decide sempre il
certificato.

## Che cosa l'isolamento non copre

- **VM e container che crei tu stesso** in Proxmox o libvirt usano le tue reti come le
  hai configurate; OpsTend non li isola.
- Un'applicazione **ammessa nella rete locale** può raggiungere i tuoi dispositivi;
  consentilo solo dove serve. Gli altri dispositivi di quella rete la vedono come il suo
  host.
- Una **falla del kernel** che evade da un container rompe anche questo confine. Tieni
  aggiornati gli host; esegui in una VM il software di cui non ti fidi affatto.
- I dispositivi che passi a un container (GPU, USB) sono condivisi con esso.

## Copie di container

Il comando `container clone` di Podman non porta con sé la protezione: osservato con Podman
5.7, la copia di un container con un proprio spazio dei nomi utente, capability rimosse e
no-new-privileges non ha nessuna delle tre, quindi root al suo interno è root sull'host.
L'agente lo rifiuta. Su un host Linux OpsTend crea la copia di nuovo dal comando che ha
creato l'originale, con il nuovo nome, con le reti e la regola di riavvio che l'originale ha
ora; i volumi sono condivisi e montati con la mappatura degli ID dell'originale, così sul
disco non cambia alcun proprietario.
L'agente la controlla come ogni nuovo container: senza la protezione viene rifiutata,
chiunque abbia creato l'originale. Questo vale per i volumi indicati con `--volume` e con `--mount`; il cambio di proprietario
(`U`) dell'originale non passa alla copia. Un volume con una propria mappatura degli utenti
(`idmap`), o che propaga i montaggi (`shared`, `slave`), impedisce la copia, e l'operazione lo
dice.
Il `.Config.Env` del container non viene letto. I valori
passati con `--env` fanno parte del comando: passano alla copia e vengono rimossi dai
messaggi di errore.

Una copia che una versione precedente ha creato con `container clone` viene trovata e può essere
ricreata. Finché il suo originale esiste, riceve la sua assegnazione di ID. Se l'originale non c'è
più, riceve un intervallo proprio: tutte le copie sugli stessi volumi vengono ricreate insieme, i loro
file (quelli scritti come utenti dell'host e quelli dell'intervallo dell'originale) passano agli
stessi utenti del nuovo intervallo, e i bit set-user-ID dei file scritti come root vengono rimossi.
Tutti i nuovi contenitori vengono creati prima che sul disco cambi qualcosa; finché il primo non è
partito, un errore ripristina contenitori e proprietari. Il lavoro indica i comandi per salvare prima
i volumi. Una copia che accede a cartelle o alla rete dell'host, condivide i suoi dati con un
contenitore non creato da OpsTend, o ha file di cui nulla dice l'intervallo, può solo essere rimossa;
i suoi volumi restano.
Podman 4 non sa indicare l'intervallo dell'originale rispetto a quello della copia. Con Podman
4.3 fino a 4.9, OpsTend scrive entrambi: chiede a Podman quale intervallo assegnerebbe, crea la copia
con quell'intervallo e controlla prima del primo avvio che nessun altro contenitore lo abbia. La copia
è separata come ogni altra. Lo stesso vale quando si copia. Prima di Podman 4.3 si può ricreare solo
una singola copia. Podman 4 non può nemmeno cambiare in seguito se un contenitore parte con la
macchina: lì i contenitori fermi vengono ricreati con gli stessi volumi; se spostando
un'applicazione non si può impedire che il vecchio posto parta, lo spostamento viene annullato.

## SSH solo con chiavi

La verifica di rafforzamento segnala un host che accetta password tramite SSH. Il rilievo
propone un'attività che scrive `/etc/ssh/sshd_config.d/01-opstend-ssh.conf`
(`PasswordAuthentication no`, `KbdInteractiveAuthentication no`); il file viene letto prima
di quello di cloud-init, e in OpenSSH vale il primo valore. Non viene scritto nulla se
qualcuno che ha ancora un account non ha effettuato l'accesso con una chiave negli ultimi 90
giorni; `sshd -t` e le impostazioni effettive vengono controllati prima di ricaricare SSH, e
in caso di problemi torna lo stato precedente. Per un host raggiungibile da Internet OpsTend
propone l'attività da sé; rifiutarla mantiene le password. Nulla cambia senza un'attività
approvata. Per consentire di nuovo le password, elimina il file e ricarica SSH.

Le attività che correggono un problema di sicurezza hanno una regola propria, **Correggere i
problemi di sicurezza** in **Impostazioni → Automazione**, separata dalle modifiche di rete.
Un'attività avviata da un problema attende sempre la tua approvazione. Con **Solo segnalare**,
OpsTend non ne propone nemmeno di propria iniziativa. Finché non imposti questa regola, segue
quella delle modifiche di rete.

Con una directory collegata, la verifica segnala anche la regola `allow_all` di FreeIPA (ogni
account su ogni host). OpsTend non modifica le regole della directory.
