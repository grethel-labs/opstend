# Segreti e OpenBao

[English](../secrets.md) · [Deutsch](../de/geheimnisse.md) · [Français](../fr/secrets.md) · **Italiano** · [Español](../es/secretos.md)

**OpenBao tiene i segreti di applicazioni e servizi. OpsTend tiene integrati solo i propri
dati di accesso: ciò che gli serve per far accedere le persone, raggiungere e modificare
gli host, notificare, ripristinare i backup e aprire o ripristinare OpenBao.** C'è un solo posto per i segreti,
e riparare o ripristinare OpenBao non ha mai bisogno di OpenBao.
**Impostazioni → Segreti.**

OpenBao è gestito da OpsTend come servizio di sistema, oppure è il tuo OpenBao o
HashiCorp Vault. I segreti non compaiono mai nelle operazioni, nei log, nel contesto di
Zorec o nelle risposte dell'API.

## Che cosa sta dove

| Segreto | Dove | Perché |
| --- | --- | --- |
| Password e chiavi delle applicazioni (generate o inserite) | OpenBao, `opstend/apps/<application>/` | i segreti delle applicazioni |
| Chiavi dei fornitori di IA, del servizio di modelli che OpsTend esegue, del servizio dei dati sulle vulnerabilità | OpenBao, `opstend/services/…` | i segreti dei servizi; li legge solo OpsTend |
| L'accesso di OpsTend a OpenBao (AppRole), le chiavi di unseal in modalità automatica, la chiave TLS di OpenBao | integrato | aprire e riparare OpenBao |
| Credenziali e password del repository dello spazio fuori dalla flotta | integrato | ripristinare OpenBao dal suo backup fuori dalla flotta |
| Password dei repository di backup delle applicazioni, compreso quello di OpenBao | integrato | ripristinare un'applicazione o OpenBao dal suo backup, senza OpenBao |
| Token di Proxmox, la chiave dell'hub VPN, credenziali delle sorgenti di rete | integrato | raggiungere e modificare gli host |
| Token delle notifiche, la chiave dei link di approvazione, la chiave Web Push | integrato | dire alle persone che OpenBao è fuori uso e far loro approvare la riparazione |
| Il segreto client del fornitore di accesso, i secondi fattori | integrato | le persone possono accedere |

La parte integrata è cifrata con la chiave dei dati del cluster (AES-256-GCM) nello stato
replicato ([sostituire la chiave dei dati](sicurezza.md#sostituire-la-chiave-dei-dati)).
La pagina la mostra in **Dati di accesso propri di OpsTend**, con dei conteggi, mai con i
valori.

## Che cosa tiene ogni applicazione

`GET /api/workloads/{id}/config` elenca tutto ciò che un'applicazione riceve: le sue
impostazioni, i suoi segreti (inseriti, generati, composti), le impostazioni legate alle
credenziali di un abbonamento e i servizi che usa, con la provenienza di ogni valore, la
sua destinazione (variabile, file, azione) e le ultime modifiche. Il valore di un segreto
non fa mai parte della risposta; `set` dice se ce n'è uno. `openbao.state` è `ready`,
`sealed`, `down`, oppure `none` finché la flotta tiene i segreti al proprio interno. Chi
osserva può leggerla.

`GET /api/secrets/applications` (amministratori) dà una riga per applicazione: i
conteggi, il percorso in OpenBao e il suo stato: `needs_you` (manca un valore
obbligatorio, o una versione più recente dell'adattatore ne richiede uno), `waits`
(OpenBao è sigillato o non raggiungibile e lei tiene segreti) oppure `complete`; prima
quelle che hanno bisogno di una persona.

`GET /api/workloads/{id}/config/export` (operatori) dà le impostazioni semplici come
file; ogni segreto e ogni valore di un abbonamento è solo nominato in `left_out`.
Restituito a `POST /api/workloads/{id}/settings` cambia solo ciò che differisce.

**Presi da una sandbox.** Quando una sandbox entra in funzione, OpsTend mette i suoi
segreti sotto l'applicazione (`apps/<application>/`), così la sua macchina può leggerli.
Avviene poco dopo una presa in carico riuscita; valori e identificativi restano e nulla si
riavvia. Se la presa in carico fallisce, restano dove sono. Il vecchio posto viene
cancellato qualche minuto dopo; OpsTend lo ricorda e riporta un valore se OpenBao viene
ripristinato da un backup precedente. Finché un nodo non è aggiornato, non si sposta
nulla.

## Un nuovo OpsTend

Subito dopo la creazione del primo account, OpsTend configura OpenBao da solo - non devi
fare nulla. La schermata di configurazione lo dice; chi ha già un OpenBao o un Vault
spunta **Usa invece il mio OpenBao o Vault**, e non viene installato nulla.

L'operazione che se ne occupa è approvata da questa scelta del primo account: viene
quindi eseguita anche quando la politica lascia decidere a una persona sui rilasci, e
compare tra le operazioni:

1. OpenBao si avvia su un host adatto, scelto come ogni servizio di sistema: con spazio
   per lui, il suo nodo sano e membro a pieno titolo, a casa prima di un'altra sede, la
   macchina di un controller prima delle altre. Qualsiasi host Linux della flotta può
   eseguirlo; Podman viene configurato con la prima applicazione.
2. OpenBao riceve un certificato suo - non uno dell'autorità del cluster, così il suo
   container non può mai spacciarsi per un nodo. OpsTend si fida esattamente di quel
   certificato, perciò OpenBao continua a funzionare quando cambia indirizzo.
3. OpsTend lo configura (archiviazione Raft, un mount KV versione 2 `opstend`, un
   AppRole per sé), rinuncia al token root e tiene la chiave di unseal nei suoi dati di
   accesso.

OpenBao è un'applicazione come le altre: isolata, salvata ogni notte su un altro host e,
con uno spazio fuori dalla flotta, anche lì. Quando il suo host non c'è più, OpsTend lo
avvia da solo su un altro host dal suo backup.

Finché non è pronto, installare un'applicazione che ha bisogno di un segreto dice che
OpenBao è in fase di configurazione. Se nessun host può eseguirlo, **Servizi di sistema**
e **Impostazioni → Segreti** dicono perché. Se la configurazione non riesce, OpsTend
riprova da solo dopo 10 e poi dopo 30 minuti. Dopo il terzo fallimento si ferma: un
incidente in **Gestione** nomina il passaggio non riuscito e l'ultimo errore, e
un'operazione attende la tua approvazione; approvarla riprova. Un Proxmox VE senza
abbonamento viene riconosciuto: OpsTend propone, come operazione con anteprima, di passare
al repository senza abbonamento di Proxmox, mai in silenzio.

## Una flotta aggiornata

Una flotta aggiornata da una versione che teneva i segreti delle applicazioni
nell'archivio integrato continua a funzionare esattamente come prima. Dopo
l'aggiornamento OpsTend propone un'operazione, come decisione per te: eseguire OpenBao e
spostarci i segreti. La sua anteprima nomina l'host e quanti segreti vengono spostati.

- Ogni valore viene scritto in OpenBao e **riletto** prima che cambi qualcosa
  nell'archivio di OpsTend; solo allora tutti i segreti passano insieme.
- Se un passo non riesce, OpsTend cancella ciò che ha scritto e l'archivio resta com'era:
  non si perde nulla e la flotta continua a funzionare.
- Il controllo dell'operazione conferma che ogni segreto è in OpenBao; se un passo
  successivo non riesce, lo spostamento viene annullato.
- Mentre OpsTend viene aggiornato nodo per nodo, non si sposta nulla: l'offerta attende
  che ogni nodo che tiene i dati del cluster abbia la nuova versione, perché una più
  vecchia non leggerebbe i segreti in OpenBao. Fino ad allora i segreti restano dove ogni
  nodo li legge, e Impostazioni, Segreti nomina i nodi ancora da aggiornare.

Se rifiuti, l'offerta resta in **Impostazioni → Segreti** (**Esegui OpenBao**, oppure
**Usa il tuo OpenBao o Vault**). Una flotta che usava già OpenBao riceve un'operazione
più piccola per ciò che era ancora integrato (chiavi dei fornitori di IA e del servizio
dei dati sulle vulnerabilità).

## Quando OpenBao è fuori uso

- **Gestione e riparazione continuano a funzionare**: accesso, host, rete, notifiche e
  operazioni usano solo i dati di accesso propri di OpsTend.
- **Le applicazioni in esecuzione continuano a funzionare.**
- Avviare, spostare, aggiornare o modificare un'applicazione che ha bisogno di un segreto
  **attende** OpenBao fino a 15 minuti e dice perché nella sua operazione; poi si ferma
  senza cambiare nulla.
- OpsTend segnala un incidente e ripara OpenBao: riavvia il container; quando l'host non
  c'è più, avvia OpenBao su un altro host dal suo backup più recente e lo raggiunge al
  nuovo indirizzo. Per il tuo OpenBao o Vault, l'incidente ti chiede di controllare.
- **Fermare un'applicazione e riavviarla** non ha bisogno di OpenBao finché i suoi
  container sono sul suo host: i suoi segreti sono già lì. Un arresto resta anche dopo un
  riavvio della macchina.
- Se una persona ha fermato OpenBao in OpsTend, resta fermo: l'incidente lo dice, e una
  persona lo riavvia.

## Unseal

OpenBao è sigillato dopo ogni riavvio. Scegli tu chi lo apre:

- **OpsTend, da solo** (predefinito). Comodo. Chi si impadronisce di un controller di
  OpsTend può allora aprire anche OpenBao.
- **Una persona.** Più sicuro. Ricevi le chiavi di unseal **una sola volta** (per esempio
  2 su 3 necessarie) – conservale separate. Dopo un riavvio OpenBao compare sotto *Serve
  il tuo intervento*, il tuo telefono ne viene informato, e in **Impostazioni → Segreti**
  incolli le chiavi una dopo l'altra, con l'avanzamento mostrato e le applicazioni che
  attendono. OpsTend passa ogni chiave e non ne tiene nulla.

Puoi cambiare in seguito: alla modalità manuale (ricevi le chiavi una volta, OpsTend
cancella la sua copia) o di nuovo a quella automatica (dai tu le chiavi).

## Accesso per nodo

Ogni nodo accede a OpenBao con il proprio certificato del cluster (il metodo a
certificato di OpenBao, legato all'id del nodo) e riceve una politica propria:

- **da solo**, un nodo può leggere i segreti delle applicazioni sulla sua macchina;
  quando un'applicazione si sposta, l'accesso ai suoi segreti la segue. Un nodo che sta
  per avviare un'applicazione – la destinazione di uno spostamento o di un ripristino, una
  sandbox – può leggere i segreti di quell'applicazione dall'inizio del passo della sua
  operazione, e non più alla fine del passo, a meno che l'applicazione non sia rimasta lì;
- **di più** lo concede una persona in **Impostazioni → Segreti → Accesso per nodo**:
  un'area (`apps/<application>/` o una tua sotto `opstend/`), in lettura o in lettura e
  modifica, con un motivo. I nodi in un'altra sede sono segnalati; chi se ne impadronisce
  può leggere ciò che gli è stato concesso;
- togliere una concessione vale subito. Ciò che il nodo ha letto prima può essere ancora
  su di esso – cambia quei segreti se conta;
- i segreti dei servizi (`services/`) li legge solo OpsTend. La pagina rifiuta un permesso per quest'area (e per `subscriptions/`) spiegando perché; uno salvato prima compare come *non più concesso*, esce dalla policy del nodo alla prossima sincronizzazione e resta finché una persona lo revoca.
- le credenziali degli abbonamenti (`subscriptions/`) e l'accesso dell'account di OpsTend a
  Vaultwarden (`services/password-manager`) non vanno a nessun nodo, nemmeno con il
  permesso di un'area più ampia: le legge solo OpsTend.

Quando un'applicazione viene costruita su un nodo, **quel nodo legge da sé i suoi
segreti**; il nodo che guida controlla solo che ci siano (dai loro metadati) e non vede
mai i valori. Un nodo che non raggiunge affatto OpenBao – in un'altra sede, dietro il
firewall della VPN – riceve il valore dal nodo che guida come prima; un nodo che OpenBao
*rifiuta*, mai. OpenBao annota ogni uso nel suo log di audit (`/openbao/data/audit.log`
nel suo volume, valori in hash).

Per il tuo OpenBao, l'AppRole di OpsTend ha bisogno in più di:

```hcl
path "sys/auth"                       { capabilities = ["read"] }
path "auth/cert/certs/opstend-node-*" { capabilities = ["create", "read", "update", "delete"] }
path "auth/cert/certs"                { capabilities = ["list"] }
path "sys/policies/acl/opstend-node-*" { capabilities = ["create", "read", "update", "delete"] }
path "sys/policies/acl"               { capabilities = ["list"] }
```

e del metodo di autenticazione a certificato attivato in `cert/`. Senza di essi le
impostazioni lo dicono, e il nodo che guida passa i segreti.

## Applicazioni esterne a OpsTend

Un servizio che gira altrove - per esempio il servizio workstation su un host Proxmox -
può leggere i suoi segreti dall'OpenBao di OpsTend con un proprio AppRole.
**Impostazioni → Segreti → Accesso per applicazioni esterne a OpsTend**:

- **Crea accesso**: un nome (`workstation`) e cosa può leggere, sempre sotto
  `apps/<name>/`. OpsTend controlla ogni percorso nel codice e scrive policy e AppRole
  `opstend-app-<name>`: leggere ed elencare sotto quei prefissi, nient'altro, mai
  scrivere. I token durano 15 minuti, al massimo un'ora; il secret ID 365 giorni se non
  scegli altro (0: senza scadenza), con quanti accessi consenti e, se vuoi, solo da
  certe reti.
- **Role ID e secret ID vengono mostrati una volta sola.** OpsTend non ne conserva
  nessuno; il registro di audit nomina solo l'accesso e l'azione. **Nuovo secret ID** ne
  crea un altro e termina i precedenti (o li mantiene per un passaggio); la pagina avvisa
  30 giorni prima di una scadenza. **Rimuovi** termina subito l'accesso; i suoi valori
  restano.
- **Valori**: una voce sotto `apps/<name>/` con un campo, per esempio `ws-main/anna`
  con il campo `password`. OpsTend crea un valore robusto (32 lettere e cifre, mostrato
  una volta) oppure lo inserisci tu. I valori sono elencati per percorso e campo, mai per
  valore; **Rivela** ne mostra uno nell'app web e viene registrato.
- Il nome di un'applicazione gestita da OpsTend non è ammesso, e viceversa: entrambe
  condividerebbero `apps/<name>/`.

Un OpenBao configurato prima di questa funzione ha bisogno **una volta di più diritti
per OpsTend**: la pagina lo dice. OpenBao 2.5.3 e successivi creano un token root senza
accesso (generate-root) solo dove è permesso esplicitamente; per questo la versione 1.1.0
dell'adattatore di OpenBao aggiunge un **socket locale** nel volume dei dati di OpenBao:
appartiene all'utente proprio di OpenBao (modo 0600), solo root sull'host di OpenBao lo
raggiunge, e solo lì generate-root è permesso. Il listener di rete continua a rifiutarlo.

1. **Aggiorna OpenBao** a quella versione dell'adattatore nella sua pagina (Versioni, un
   normale aggiornamento dell'adattatore con backup e prova su una copia). OpenBao si
   riavvia una volta e dopo è sigillato: in modalità automatica OpsTend lo dissigilla; in
   modalità manuale lo dissigilli tu in Impostazioni → Segreti. Una nuova installazione
   ha il socket fin dall'inizio.
2. **Dai i diritti a OpsTend**: l'agente host di OpsTend sull'host di OpenBao
   (`opstend openbao-rights`, root) crea tramite il socket un token root monouso con le
   chiavi di sblocco (quelle che OpsTend conserva in modalità automatica; in modalità
   manuale le inserisci tu), scrive la policy di OpsTend così come è compilata in questa
   versione - nient'altro, e la richiesta non può indicare un altro testo -, la rilegge e
   revoca subito il token, anche se un passo non riesce. Il token non lascia mai
   l'agente; nulla delle chiavi o del token viene conservato.

Per il tuo OpenBao o Vault, aggiungi alla policy di OpsTend:

```hcl
path "sys/policies/acl/opstend-app-*"  { capabilities = ["create", "read", "update", "delete"] }
path "auth/approle/role/opstend-app-*" { capabilities = ["create", "read", "update", "delete", "list"] }
path "auth/approle/role"               { capabilities = ["list"] }
```

## Il tuo OpenBao o Vault

Scelto nella schermata di configurazione, oppure in **Impostazioni → Segreti** prima che
OpenBao sia in uso: l'indirizzo, il certificato della CA se non è pubblico, e un AppRole
per OpsTend. Non viene installato nulla. Serve un mount KV versione 2 `opstend` e questa
politica:

```hcl
path "opstend/data/*"     { capabilities = ["create", "read", "update", "delete"] }
path "opstend/metadata/*" { capabilities = ["read", "list", "delete"] }
path "sys/seal-status"    { capabilities = ["read"] }
```

OpsTend lo prova prima di salvarlo; i segreti ancora integrati vi vengono spostati in
un'operazione che approvi tu. Unseal, backup e ripristino del tuo OpenBao sono compito
tuo. Finché non è inserito, installare un'applicazione che ha bisogno di un segreto dice
dove inserirlo.

## Come le applicazioni ricevono i loro segreti

OpsTend dà a un'applicazione i suoi segreti come segreti Podman, come variabili d'ambiente
o come file. Quando un segreto cambia, OpsTend rimuove il vecchio segreto Podman e lo crea
di nuovo; il container in esecuzione non ne risente. Podman rilegge un segreto dato come
variabile d'ambiente al riavvio di un container, ma non un file montato; un semplice
riavvio lascerebbe il vecchio valore nel file. Qui non succede: OpsTend sostituisce sempre
il container, e il nuovo parte con il valore nuovo in entrambi i modi.

## Memoria e installazioni piccole

Misurato con l'immagine e la configurazione che usa OpsTend (OpenBao 2.7, archiviazione
Raft, TLS, log di audit), come memoria del container (cgroup):

| Stato | Memoria |
| --- | --- |
| avviato, sigillato | circa 16 MB |
| configurato e aperto | circa 25 MB |
| 300 segreti scritti e letti, a riposo | circa 30–33 MB |
| valore più alto visto | meno di 50 MB |

I suoi dati occupavano meno di 3 MB su disco. OpsTend gli riserva 128 MB e lo limita a
quelli, così un host con 1 GB di memoria esegue OpsTend e OpenBao; vedi i
[requisiti](gestione.md#requisiti).

## Standard

L'[API HTTP di OpenBao/Vault](https://openbao.org/api-docs/): KV versione 2, accesso
AppRole, accesso a certificato per i nodi, unseal Shamir, su TLS con il certificato del
server fissato.
