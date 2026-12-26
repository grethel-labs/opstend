# Dati sulle vulnerabilità

[English](../vulnerability-data.md) · [Deutsch](../de/schwachstellendaten.md) · [Français](../fr/donnees-de-vulnerabilites.md) · **Italiano** · [Español](../es/datos-de-vulnerabilidades.md)

La scansione di sicurezza deve sapere quali pacchetti e quali immagini hanno falle note,
e la scheda delle versioni di un'applicazione quali avvisi di sicurezza ha il suo stesso
software. Da dove viene questa conoscenza è un servizio di sistema a sé, **Dati sulle
vulnerabilità**, in **Applicazioni → Servizi di sistema**. Lo riempie il
[servizio di dati sulle vulnerabilità](https://github.com/grethel-labs/advisories), e
nient'altro:

| | Che cosa risponde | Che cosa lascia la tua rete |
| --- | --- | --- |
| **Gestito da OpsTend** (predefinito) | il servizio, in esecuzione come applicazione su un tuo host | niente della scansione; il servizio scarica i suoi dati |
| **Il tuo** | un servizio del genere che gira altrove, a un indirizzo che indichi tu | niente della scansione, se il servizio è nella tua rete |

OpsTend non ha una ricerca propria: non interroga da sé né osv.dev, né il catalogo KEV
della CISA, né EPSS, né gli avvisi di GitHub. Senza il servizio non ci sono dati sulle
vulnerabilità, e OpsTend lo dice ovunque (vedi [Senza dati](#senza-dati)).

Cambiarlo spetta agli amministratori. Ogni modifica viene scritta nel log di audit.

## Una nuova installazione

OpsTend configura il servizio da solo, come servizio di sistema: nessun passo per una
persona. L'operazione è quella descritta in [Gestito da OpsTend](#gestito-da-opstend);
l'autogestione la crea nei suoi primi minuti, nell'area **Configurare e riparare i
servizi di sistema** (Impostazioni → Automazione):

- con **Bilanciato** e **Automazione completa** viene eseguita subito;
- con **Attenzione** attende un'approvazione. La pagina Automazione e **Applicazioni →
  Servizi di sistema** la mostrano con **Rivedi e approva**.

OpsTend sceglie l'host: un host Linux con Podman e spazio per il servizio (vedi
[Risorse](#risorse)), uno in casa prima di uno esterno, mai l'host dell'ingresso
pubblico, e fra questi quello con più spazio. Se nessun host va bene, non viene
installato nulla e lo slot dice perché e di che cosa ha bisogno il servizio.

Finché il primo caricamento non è completo, lo slot dice *Dati sulle vulnerabilità non
disponibili dal …* con il motivo *Il servizio di dati sulle vulnerabilità è in fase di
configurazione*.

## Un'installazione che usava la ricerca integrata

Le versioni precedenti di OpsTend interrogavano direttamente osv.dev, il catalogo KEV
della CISA ed EPSS quando nessun servizio era configurato, e ripiegavano su di essa
finché un servizio non rispondeva. Quella ricerca è stata rimossa. Dopo l'aggiornamento:

- i rilievi trovati con essa restano come sono; nulla viene dato per risolto perché
  manca;
- lo slot, la pagina Sicurezza e Zorec dicono *Dati sulle vulnerabilità non disponibili
  dal …* (il momento dell'aggiornamento), *i rilievi mostrati provengono dalla precedente
  ricerca integrata di OpsTend* e che cosa succede poi;
- OpsTend prepara l'operazione **Passare i dati sulle vulnerabilità al servizio
  advisories**. Attende sempre un'approvazione, qualunque cosa dicano le impostazioni di
  automazione: mostra ogni passo prima di eseguirlo, verifica il servizio con una domanda
  vera prima che la scansione lo usi e torna indietro se un passo fallisce. **Ferma e
  rimuovi il servizio** la annulla in seguito.
- Se l'operazione viene rifiutata, OpsTend non la ripropone da sé; **Lascia che OpsTend
  gestisca il servizio** sullo slot la prepara di nuovo. Se fallisce, viene riproposta
  per l'approvazione, con il motivo nell'operazione fallita.

Un servizio che avevi collegato (il tuo o uno gestito da OpsTend) resta in uso; sparisce
solo l'opzione *Finché il servizio non risponde, interrogare direttamente i servizi
pubblici*.

## Gestito da OpsTend

**Lascia che OpsTend gestisca il servizio** (o l'autogestione, vedi sopra) prepara
un'operazione:

1. l'applicazione *Advisories* viene registrata sull'host scelto, con una chiave che
   OpsTend genera e sigilla subito, e l'indirizzo dell'host nella sua impostazione
   `names`;
2. viene distribuita come ogni applicazione: sigillata, con backup (senza i suoi dati,
   vedi sotto), aggiornata secondo le regole del suo adattatore;
3. OpsTend legge l'indirizzo e l'autorità di certificazione dall'applicazione stessa (la
   sua azione `connection`, eseguita tramite l'ambiente per container dell'host, non
   attraverso la rete). Da quel momento si fida solo di quell'autorità per il servizio;
4. OpsTend attende che il servizio abbia caricato i suoi dati per la prima volta;
   l'operazione e la scheda dicono a che punto è. Fino ad allora la scansione usa ciò che
   usava prima, oppure dice che non ha dati;
5. OpsTend pone al servizio una domanda vera, e solo se la risposta è giusta la
   scansione lo usa.

Anche **Ferma e rimuovi il servizio** è un'operazione: prima la scansione smette di
usarlo, poi vengono rimossi l'applicazione e i dati che ha scaricato. Da quel momento
non ci sono dati sulle vulnerabilità finché non configuri di nuovo il servizio o colleghi
il tuo; OpsTend non lo riconfigura da sé dopo che una persona lo ha rimosso.

L'applicazione può raggiungere `storage.googleapis.com` (gli archivi OSV),
`www.cisa.gov`, `epss.empiricalsecurity.com` e, in un adattatore che risponde alle
domande sui repository, per gli avvisi delle applicazioni, `api.osv.dev` e
`api.github.com`; nient'altro. I suoi dati si possono scaricare di
nuovo, perciò non fanno parte dei backup.

### Riparato e spostato come ogni applicazione

Il servizio è un'applicazione come le altre: OpsTend lo riavvia quando si guasta e lo
sposta su un altro host quando il suo host non c'è più. Un ripristino non ha bisogno di
dati sulle vulnerabilità. Se dopo uno spostamento il servizio risponde a un nuovo
indirizzo, il suo certificato non nomina ancora quell'indirizzo: OpsTend esegue allora da
sé **Connettersi al servizio di dati sulle vulnerabilità al suo nuovo indirizzo** (area
*Configurare e riparare i servizi di sistema*), che scrive il nuovo indirizzo nel suo
certificato e rilegge la sua connessione. I suoi dati vengono scaricati di nuovo sul
nuovo host; finché non è finito, lo slot dice da quando non ci sono dati.

### HTTPS

L'adattatore fornito (advisories 1.1.0) serve **solo HTTPS**, sulla porta 8444; il
semplice HTTP non viene pubblicato. Al primo avvio il servizio crea una propria autorità
di certificazione e un certificato per i nomi della sua impostazione `names`, e li
conserva entrambi nel suo volume. OpsTend invia la chiave solo tramite TLS verificato
rispetto a quell'autorità, mai rispetto a quelle pubbliche.

- **Aggiornamenti e modifiche.** Dopo un aggiornamento, una modifica delle impostazioni,
  un ripristino o uno spostamento dell'applicazione, OpsTend rilegge la sua connessione
  nella stessa operazione. Una nuova autorità (il suo volume è andato perso e il servizio
  ne ha creata una nuova) o un nuovo indirizzo vengono usati da quel momento, e una nuova
  autorità viene scritta nel log di audit.
- **Rileggi la connessione** (sulla scheda, per gli amministratori) fa lo stesso come
  operazione a sé: serve quando la scansione segnala che il certificato del servizio non
  è stato accettato, ad esempio dopo che i suoi dati sono stati ricreati fuori da OpsTend.
- **Mai più HTTP semplice.** Una volta nota un'autorità per l'applicazione, OpsTend non
  le parla più in HTTP; dice invece cosa fare.
- **Passa a HTTPS.** Un servizio installato dall'adattatore di una versione precedente
  (advisories 0.2.0, HTTP semplice sulla porta 8080) continua a funzionare come prima. La
  scheda dice che la sua chiave attraversa la rete in chiaro e offre **Passa a HTTPS**:
  un'operazione che porta l'applicazione all'adattatore com'è fornito ora (solo HTTPS,
  l'indirizzo a cui OpsTend la raggiunge nel suo certificato), provata prima su una copia
  dei suoi dati come ogni modifica delle impostazioni, poi rilegge la sua connessione e
  lascia che la scansione la usi. Se un passo fallisce, l'operazione torna indietro:
  l'applicazione gira in HTTP semplice come prima e la scansione continua a usarla. Il
  mirror resta nel volume e non viene scaricato di nuovo. Il passaggio è
  l'[aggiornamento dell'adattatore](aggiornamenti-applicazioni.md#aggiornamenti-delladattatore)
  che riceve ogni applicazione, con l'indirizzo nel suo certificato; l'aggiornamento
  dell'adattatore offerto in **Versioni** nella pagina dell'applicazione esegue la stessa
  operazione. Una volta che il servizio è raggiunto in HTTPS, un aggiornamento
  dell'adattatore è un aggiornamento semplice, dopo il quale OpsTend rilegge la
  connessione.

### La tua immagine

Il servizio di [grethel-labs/advisories](https://github.com/grethel-labs/advisories) è
la scelta predefinita, non l'unica. OpsTend esegue qualsiasi adattatore che offra lo slot
(`provides: [vulnerability-data]`) e rispetti il contratto in
[Interfaces → Slot contracts](../reference/interfaces.md#vulnerability-data): un tuo
adattatore approvato, ad esempio con la tua build del servizio o un'immagine dal tuo
mirror del registry. Quando ce n'è più di uno, la scheda chiede quale; uno a cui manca una
parte del contratto viene elencato con ciò che gli manca e non viene offerto.

### Applicazioni che usano il servizio

Un'applicazione che dice `uses: [{slot: vulnerability-data}]` nel suo adattatore riceve il
servizio senza che nessuno digiti un indirizzo o una chiave: le variabili
`OPSTEND_VULNERABILITY_DATA_URL`, `OPSTEND_VULNERABILITY_DATA_TOKEN` e, per un servizio
con un'autorità propria, `OPSTEND_VULNERABILITY_DATA_CA_FILE`. La chiave è creata solo per
quell'applicazione, conservata sigillata come ogni segreto, mai mostrata né registrata, e
disattivata quando l'applicazione viene rimossa. La rete dell'applicazione resta chiusa
tranne l'unico indirizzo e l'unica porta del servizio. OpsTend lo mantiene corretto quando
il servizio si sposta o la sua chiave cambia. Funziona per un servizio che OpsTend esegue e
il cui adattatore ha le azioni `client-key-add` e `client-key-revoke`; per un altro,
OpsTend lo dice e non cede la propria chiave. Dettagli:
[Services an application uses](../reference/interfaces.md#services-an-application-uses).

## Il tuo servizio

**Collega un tuo servizio** chiede l'indirizzo, una chiave e, se il certificato del
servizio non viene da un'autorità pubblica, l'autorità di cui fidarsi (PEM).

- L'indirizzo inizia con `https://`. Il semplice `http://` è accettato solo per un
  indirizzo nella tua rete: l'indirizzo di una macchina gestita da OpsTend, o uno privato.
- **Prova** chiede al servizio il suo stato e gli pone una domanda vera (una vecchia
  versione di `openssl`). Riferisce se il servizio risponde e quanto sono vecchi i suoi
  dati, e non salva nulla.
- **Prova e salva** fa lo stesso e salva solo un servizio che risponde.
- La chiave salvata viene inviata solo all'indirizzo per cui è stata salvata: un
  indirizzo cambiato richiede di nuovo la chiave.

Finché OpsTend gestisce il servizio, fermalo prima, poi collega il tuo. **Disconnetti**
smette di usare il tuo servizio e dimentica la chiave; da quel momento non ci sono dati
sulle vulnerabilità finché non ne colleghi di nuovo uno o lasci che OpsTend lo gestisca.

**Ciò che scegli mentre OpsTend configura il proprio servizio resta.** Il primo
caricamento richiede un po'; se nel frattempo colleghi o scolleghi il tuo servizio, la
configurazione non passa la scansione al servizio installato. Il suo lavoro lo dice.
L'applicazione resta installata e inutilizzata; rimuovila in Applicazioni se non la vuoi.
Una chiave va solo all'indirizzo per cui è stata data, anche quando un cambio viene
annullato: se allora guida un altro nodo e non ha più la tua chiave precedente, il lavoro
dice che devi inserirla di nuovo.

## Che cosa invia OpsTend

Il servizio tiene una propria copia del database OSV, del catalogo KEV e dei punteggi
EPSS e risponde con una richiesta per host o immagine. OpsTend gli invia:

- per un **host**: l'elenco dei pacchetti installati con le loro versioni e il nome OSV
  della distribuzione (ad esempio `Debian:12`);
- per un'**immagine**: l'elenco del suo contenuto come documento **CycloneDX**. Trivy
  scrive questo elenco (`trivy rootfs --format cyclonedx`) senza scansionare e senza
  scaricare un database delle vulnerabilità; gira come container con un digest fisso
  dove gira l'immagine;
- per gli **avvisi di un'applicazione** (la scheda delle versioni, vedi
  [aggiornamenti delle applicazioni](aggiornamenti-applicazioni.md#note-di-rilascio-e-avvisi-di-sicurezza)): il repository
  GitHub del suo software e il tag della versione in esecuzione, e i numeri CVE degli
  avvisi trovati, per la loro voce KEV e il loro punteggio EPSS. Il servizio chiede per
  questo ad api.osv.dev e a GitHub e conserva ogni risposta per sei ore. Un servizio che
  non sa rispondere a queste domande (advisories 1.0.0 e precedenti) continua a servire la scansione; la scheda delle versioni dice di aggiornare la sua
  applicazione.

Nient'altro viene inviato: nessun nome di host, nessun indirizzo, nessuna
configurazione. La chiave che OpsTend invia è conservata in OpenBao con i segreti degli
altri servizi, la legge solo OpsTend, e non compare in nessuna operazione, nessun log e
nessuna risposta dell'API.

## Lo scanner

Trivy elenca soltanto il contenuto di un'immagine; gira come container con digest fisso. Questo scanner è controllato come ogni software da cui OpsTend dipende, e non da Trivy stesso:

- **Approvato per digest esatto.** Le versioni che OpsTend può eseguire sono elencate con il digest dell'indice multi-architettura e di ogni manifesto di piattaforma (amd64, arm64, ppc64le, s390x). Il pin di un host deve farne parte; ogni altro digest viene rifiutato.
- **Firmato dall'upstream.** Ogni indice approvato ha la firma Sigstore di Trivy, dell'identità del workflow di rilascio di Trivy per quella precisa versione (emittente GitHub Actions). Le firme sono incluse in OpsTend: una flotta senza internet o con un mirror del registry verifica allo stesso modo, perché conta solo il digest, mai il registry. `opstend verify-scanner` controlla il pin; con `--version 0.77.0 --index sha256:…` (e `--registry` per un mirror) controlla un candidato su un nodo di laboratorio e mostra la voce da approvare.
- **Revocabile subito.** Un amministratore può revocare un digest su un host senza attendere una versione: `/etc/opstend/scanner-policy.json` con `{"revoked": {"sha256:…": "why"}}`.
- **Cosa succede.** Uno scanner non approvato, revocato o non verificato non viene eseguito: le immagini restano come erano note, con un rilievo per applicazione (non pulite) e un rilievo sullo scanner sotto **scanner/trivy**. Se fallisce solo il rinnovo della prova (nessuna strada verso la radice di fiducia di Sigstore), la scansione continua per 14 giorni, con un rilievo *La prova non ha potuto essere rinnovata*. Host, altre scansioni e tutti i controlli restano invariati.
- **Inventario senza Trivy.** L'indice firmato indica per digest l'inventario SPDX dell'immagine prodotto dalla build: i suoi pacchetti Alpine e i moduli Go del binario di Trivy. OpsTend lo sottopone al servizio dei dati di vulnerabilità, come per ogni immagine, e legge gli avvisi di sicurezza di `aquasecurity/trivy` (avvisi sulla catena di fornitura inclusi). La pagina Sicurezza mostra cosa ha coperto (componenti, tipi, età dei dati).
- **Identità osservata.** Ogni esecuzione registra il digest dell'immagine dello scanner come lo hanno le macchine; un nodo con un altro digest è un rilievo.

## Senza dati

Quando non ci sono dati sulle vulnerabilità utilizzabili (nessun servizio, un servizio
che sta ancora caricando, uno che non risponde, o uno che OpsTend non raggiunge più dopo
uno spostamento), OpsTend non lo mostra mai come «nessun rilievo»:

- **Scansione di sicurezza.** Un rilievo e un incidente: *Dati sulle vulnerabilità non
  disponibili dal …*, con il motivo (nessun servizio configurato, in configurazione, in
  attesa di approvazione, nessuna connessione, certificato non accettato, chiave
  rifiutata, …) e che cosa fare. Le vulnerabilità note prima restano aperte, e nessuna
  viene data per risolta. L'hardening degli host continua a essere controllato (SSH,
  firewall, porte aperte, aggiornamenti automatici), il che non richiede dati. Nulla
  lascia la tua rete. OpsTend chiede al servizio ogni minuto se risponde di nuovo, e
  analizza appena lo fa.
- **Avvisi delle applicazioni.** La scheda delle versioni dice *Dati sulle vulnerabilità
  non disponibili dal …: gli avvisi di sicurezza non sono noti*. Gli avvisi noti prima
  restano, con i loro rilievi.
- **Decisioni.** Ciò che è noto resta noto, quindi i passi di protezione che ne dipendono
  vanno avanti: una patch urgente per una falla nota come sfruttata, lo spegnimento di un
  servizio esposto, un aggiornamento che corregge un avviso noto. Nulla viene deciso
  perché un rilievo sembra sparito. Ogni proposta che dipende dai dati dice da quando
  mancano e perché.
- **Riparazione.** OpsTend riavvia o sposta il servizio come ogni applicazione; questo
  non richiede dati sulle vulnerabilità.

Un servizio i cui dati hanno più di sette giorni riceve un rilievo a sé. Ciò per cui il
servizio non ha dati non viene mai mostrato come pulito: ogni distribuzione in questo
caso è un rilievo *Scansione di sicurezza incompleta* sul suo host o sulla sua
applicazione, che dice quanti pacchetti sono sconosciuti. I contenuti di un'immagine che
non sono pacchetti di sistema e che nessun dato sulle vulnerabilità descrive (un tipo di
pacchetto per cui OSV non ha dati) vengono indicati una volta per immagine come rilievo
basso.

## Senza internet

Il servizio stesso deve raggiungere le sue fonti: `storage.googleapis.com`,
`www.cisa.gov` ed `epss.empiricalsecurity.com` per la sua copia, e `api.osv.dev` e
`api.github.com` per gli avvisi delle applicazioni. OpsTend e la scansione non inviano
nulla a internet in nessun caso.

- **Nessun internet.** Il servizio che OpsTend installa non può caricare i suoi dati;
  l'operazione attende a *Attendere che … abbia caricato i suoi dati sulle vulnerabilità
  per la prima volta*, e lo slot dice da quando non ci sono dati. Caricali invece da una
  copia: su una macchina con internet, `advisories bundle export` scrive i dati in un
  file con un manifesto; `advisories bundle import FILE --manifest-sha256 SHA256`
  nell'applicazione li carica (vedi la
  [guida operativa](https://github.com/grethel-labs/advisories/blob/main/docs/operations.md)
  del servizio). Ripetilo per tenere i dati aggiornati: dopo sette giorni la scansione
  dice che i dati sono vecchi. Oppure collega un tuo servizio che gira dove c'è internet.
- **Il servizio non raggiunge api.osv.dev o GitHub.** Le scansioni funzionano; la scheda
  delle versioni dice che gli avvisi delle applicazioni non sono stati recuperati, con il
  motivo del servizio, e conserva ciò che sapeva. Una risposta conservata vale finché la
  fonte non è raggiungibile.
- **L'immagine di Trivy** va scaricata una volta, o deve venire dal tuo mirror del
  registry, per elencare il contenuto delle immagini.

## Risorse

Che cosa usa il servizio, misurato con advisories 1.0 (le
[misure](https://github.com/grethel-labs/advisories/blob/main/docs/operations.md#measured)
del servizio stesso su una macchina grande, e i valori segnati *qui* su una seconda
macchina per questa pagina):

| | Ecosistemi predefiniti (16) | Solo Debian e Alpine |
| --- | --- | --- |
| Primo caricamento: download | 1,4 GB; 1,5 GB (*qui*) | 0,1 GB (*qui*) |
| Primo caricamento: durata | 4 min 42 s; 5 min 46 s (*qui*) | 19 s (*qui*) |
| Disco dopo il primo caricamento | 1,9 GB, anche *qui* | 0,2 GB (*qui*) |
| Disco al massimo, durante il primo caricamento | 3,0 GB, anche *qui* | – |
| Memoria al massimo, durante un aggiornamento dei dati | 506 MB; 508 MB (*qui*) | 374 MB (*qui*) |
| Memoria del server a riposo | 54 MB | – |
| Memoria al massimo, per rapporto | 66–554 MB (554 MB: tutti i kernel di una release di Ubuntu senza patch insieme) | – |

advisories 1.1 aggiunge Arch Linux al predefinito: circa 1 MB e 2 s in più.

L'adattatore chiede **2 processori, 1 GB di memoria e 8 GB di disco**, e OpsTend colloca
il servizio solo su un host con questo spazio. In una piccola installazione:

- un host con 2 GB di memoria può eseguire il servizio accanto ad alcune applicazioni;
  un aggiornamento dei dati usa un core per qualche minuto ogni sei ore;
- il servizio che OpsTend installa copia solo ciò che serve alla flotta: le
  distribuzioni dei suoi host, Debian e Alpine (la base della maggior parte delle
  immagini container) e i linguaggi delle applicazioni; l'anteprima dell'operazione li
  nomina. Prima di proporre il servizio, OpsTend chiede a ogni host quale distribuzione
  usa; finché uno non risponde, propone tutto il predefinito. Senza un host Ubuntu sono al massimo circa 0,6 GB da scaricare invece di 1,5 GB:
  Ubuntu da solo è due terzi del predefinito. Un host con un'altra distribuzione che
  arriva dopo viene aggiunto da solo (*Replicare anche … nel servizio di dati sulle
  vulnerabilità*). Una distribuzione che solo una versione più recente dell'adattatore
  offre (Arch Linux da advisories 1.1) viene aggiunta dopo che hai aggiornato
  l'applicazione;
- puoi cambiare l'impostazione *Ecosistemi da copiare* dell'applicazione (ad esempio
  `Debian,Alpine`). Un ecosistema che manca appare come *Scansione di sicurezza
  incompleta* sugli host e sulle immagini che ne hanno bisogno, mai come pulito;
- subito prima dell'installazione, OpsTend chiede all'host quanto disco è libero in
  `/var/lib`, dove Podman tiene i dati delle applicazioni. Con meno degli 8 GB che chiede
  l'adattatore, o se l'host non sa dirlo, non viene installato nulla e l'operazione dice
  perché. Se un disco dati montato (sotto `/srv`, `/mnt`, `/media`, `/data`, `/opt` o
  `/home`) ha spazio sufficiente, l'operazione lo nomina. Una configurazione non riuscita
  viene ritentata da sola dopo 10 e 30 minuti; dopo il terzo fallimento un incidente
  nomina il passaggio e l'ultimo errore, e il tentativo successivo attende la tua
  approvazione;
- se un Raspberry Pi o simile è l'unico host, dai al servizio un disco USB o lascia che
  lo esegua un altro host.

## Che cosa nessuna fonte copre

Nessuno pubblica per **Fedora** dati verificabili pacchetto per
pacchetto: OSV non ha dati del genere. OpsTend installa i loro aggiornamenti, ma non può
dire quali falle note abbiano i loro pacchetti. Un host del genere mostra *Scansione di
sicurezza incompleta* con questo motivo, qualunque cosa riempia questo slot.

Anche **Arch Linux** non è in OSV; la fonte è il suo
[security tracker](https://security.archlinux.org/). Un servizio di dati sulle
vulnerabilità che lo copia risponde per gli host Arch Linux come per gli altri; l'adattatore fornito
(advisories 1.1.0) lo copia. Uno più vecchio li lascia in *Scansione di sicurezza
incompleta*. OpsTend non scarica il tracker da sé.

Gli stessi rilievi dicono quali aggiornamenti in attesa di Alpine, openSUSE Tumbleweed e
Arch Linux correggono un problema di sicurezza (i loro gestori di pacchetti non lo
dicono): vedi [Aggiornamenti delle macchine Linux](gestione.md#aggiornamenti-delle-macchine-linux).

Su **Arch Linux ARM** i pacchetti che costruisce solo lui (i kernel chiamati linux-aarch64 e simili, i file di avvio delle schede, i suoi repository alarm e aur e tutto ciò che non ha un repository) compaiono in una nota della pagina Sicurezza: *Pacchetti che nessun dato sulle vulnerabilità copre*. I loro aggiornamenti non sono mai indicati come di sicurezza; il resto della macchina è classificato come su Arch Linux, perché Arch Linux ARM costruisce la stessa versione della maggior parte dei pacchetti.

## Release di una distribuzione

Le distribuzioni correggono le falle nei pacchetti di ogni release senza alzare la
versione upstream (backport): bash 4.4 su openSUSE Leap 15.6 è corretto, anche se un
avviso su Tumbleweed dice che bash è colpito fino alla versione 7.0. Un avviso su
un'altra release quindi non dice nulla dei pacchetti di un host.

- OpsTend chiede con il nome OSV della release dell'host: `Debian:12`,
  `Ubuntu:24.04:LTS`, `Alpine:v3.21`, `openSUSE:Leap 15.6`, `openSUSE:Tumbleweed`,
  `SUSE:Linux Enterprise Micro 5.5`.
- **SUSE Linux Enterprise**, **SUSE Linux Micro** e **Red Hat Enterprise Linux** non
  hanno un nome simile: i loro avvisi nominano i prodotti e i moduli di un service pack,
  o gli stream di una release. OpsTend chiede con il nome semplice (`SUSE`, `Red Hat`)
  e conta solo ciò che un avviso dice della release dell'host (per esempio ogni
  prodotto di SUSE Linux Enterprise 15 SP6, o RHEL 9 e lo stream EUS di 9.4). Un
  avviso che riguarda solo altre release è *sconosciuto*, mai una falla aperta: l'host
  mostra una sola nota di gravità bassa, *Avvisi di altre release non applicati*, con
  il loro numero. Con un servizio di dati sulle vulnerabilità, OpsTend legge questi
  avvisi dal servizio (`/v1/vulns/<id>`).

## Che cosa mostra la pagina Sicurezza

- Da dove venivano i dati dell'ultima scansione, quando è stata eseguita la scansione e
  quanto erano vecchi i dati del servizio; senza dati, da quando e perché.
- **Scansiona ora** (operatori e amministratori) avvia una scansione senza aspettare la
  successiva, al massimo una volta ogni dieci minuti.
- **Risolti negli ultimi 30 giorni**: rilievi che una scansione successiva non ha più
  trovato, con il giorno in cui sono stati visti per la prima volta. Un host viene
  riesaminato appena un'operazione ha installato i suoi aggiornamenti.
- **Copertura della versione in esecuzione**: per ogni versione di OpsTend che i nodi eseguono (versioni miste durante un rollout o dopo un rollback incluse), se gli SBOM firmati della versione sono stati trovati e verificati (*prova verificata*), differiscono da ciò che è installato su questo nodo (*la prova non corrisponde*) o mancano (*nessuna prova*: una lacuna, mai pulito), con i nodi interessati; e i servizi di sicurezza (OpenBao, il servizio dei dati di vulnerabilità) con il digest esatto dell'immagine che ciascuno esegue e se la sua immagine è stata scansionata. Gli SBOM vanno al servizio a ogni scansione; un nuovo avviso per una versione invariata viene quindi trovato alla scansione successiva; se il servizio non è raggiungibile, i rilievi precedenti restano.

Zorec risponde a «Da dove vengono i dati sulle vulnerabilità?» e a «Quanto sono vecchi i
dati sulle vulnerabilità?» dagli stessi fatti, in ogni lingua dell'app e senza un modello
linguistico.

## API

`GET /api/vulnerability-data` (ogni account che ha effettuato l'accesso) mostra lo slot,
mai la chiave: `provider` (`managed`, `external` o `none`), `unavailable` (da quando e
perché non ci sono dati, oppure null) e `pending` (l'operazione che configura il
servizio, finché è aperta). Le route che lo modificano sono nel
[riferimento dell'API HTTP](../reference/api.md#vulnerability-data). `GET /api/security`
contiene `source` (ciò che ha usato l'ultima scansione; `unreachable_since` e `problem`
finché non ci sono dati) e `resolved`. `PUT /api/vulnerability-data` e il campo
`fallback` sono [deprecati](compatibilita.md) e non cambiano nulla.
