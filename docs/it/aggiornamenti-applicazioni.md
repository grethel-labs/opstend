# Aggiornamenti delle applicazioni

[English](../app-updates.md) · [Deutsch](../de/anwendungs-updates.md) · [Français](../fr/mises-a-jour-applications.md) · **Italiano** · [Español](../es/actualizaciones-aplicaciones.md)

OpsTend cerca versioni più recenti delle immagini che ogni applicazione esegue ogni 6 ore
per impostazione predefinita (ogni 1-24 ore, o solo su richiesta:
`GET`/`PUT /api/catalog/look`), e quando premi **Cerca nuove versioni** nella sua pagina;
una ricerca nel catalogo (`POST /api/catalog/published/look`) controlla poi anche tutte le
applicazioni in esecuzione. Le installa in modo sicuro, e con la regola *autonomo* le esamina
prima su una copia ([aggiornamenti autonomi](#aggiornamenti-autonomi)).

## Che cosa conta come aggiornamento

| Tipo | Significato | Installato |
| --- | --- | --- |
| Ricostruita | lo stesso tag ora punta a una nuova immagine, spesso con correzioni di sicurezza nella sua base | da solo, nella finestra di manutenzione |
| Versione correttiva | `2.2.3` → `2.2.5` | da solo, nella finestra di manutenzione |
| Versione più recente | `2.2` → `2.3` | dopo la tua approvazione |
| Nuova versione principale | `2.x` → `3.x` | solo quando la scegli tu |
| Più recente di quanto l'adattatore consenta da solo | `2.2` → `2.3` quando il suo campo `update` è `patch` | solo quando la scegli tu |

Una versione più recente deve essere un tag della **stessa forma e variante**: `2.2.3`
può diventare `2.2.5` o `2.3.0`, mai `2.4` o `2.3.0-alpine`. Le versioni preliminari
vengono ignorate. Fin dove le versioni più recenti arrivano da sole (`patch`, `minor`,
`none`) lo stabilisce il campo `update` dell'adattatore. Con `patch` le versioni più
recenti vengono comunque mostrate, perché tu possa sceglierle. Imposta **Installa
aggiornamenti** dell'applicazione su *Chiedi sempre* o *Non proporre da solo*. «Da solo»
segue le tue regole di automazione: la regola per le patch di sicurezza per i primi due
tipi, la regola per gli upgrade (che chiede per impostazione predefinita) per le versioni
più recenti. L'interruttore di emergenza ferma entrambi.

Ogni offerta nomina l'immagine esatta: il tag **e il digest** a cui il tag puntava quando
OpsTend ha guardato (`ghcr.io/acme/notes:2.3@sha256:…`). L'anteprima mostra l'inizio di
quel digest, e l'approvazione copre esattamente quei byte. Se il controllo sul registry
trova il tag su un altro digest prima che tu approvi, l'anteprima non è più attuale e
l'approvazione viene rifiutata; se il tag si è spostato dopo la tua approvazione,
l'aggiornamento si ferma prima che cambi qualcosa e lo dice. Un'immagine indicata dal suo
digest (quella di ogni servizio di sistema) resta indicata così dopo l'aggiornamento;
una indicata dal solo tag mantiene il suo tag ed esegue il digest approvato.

## Che cosa contiene un'immagine appena proposta

Dopo aver salvato un'offerta, OpsTend controlla ogni immagine di un registry appena proposta
in cerca di [segreti incorporati e impostazioni dell'immagine](sicurezza.md), in secondo
piano, sull'host dell'applicazione. L'anteprima dell'aggiornamento dice che cosa ha trovato,
per esattamente quel digest: la regola, il punto nell'immagine, la gravità e l'ID
dell'immagine, mai un valore; e quali impostazioni la distribuzione sostituisce o limita.

**Da sapere:** l'host scarica un'immagine appena proposta già per questo controllo, non solo
quando approvi. Ciò che è stato scaricato solo per il controllo viene rimosso subito dopo
(approvando la si scarica di nuovo), e un'immagine usata da un container non viene mai
rimossa. Ogni digest viene controllato una volta per piattaforma, un'immagine alla volta su
un host. La ricerca segue la pianificazione del catalogo. Un controllo ancora in corso,
fallito o impossibile non trattiene né ritarda mai un'offerta: l'anteprima dice che
l'immagine non è stata controllata, e puoi approvare lo stesso. L'aggiornamento che OpsTend
propone da sé aspetta il controllo, così l'operazione che approvi dice che cosa contiene la
nuova immagine; al più tardi dopo il limite di tempo dello scanner (45 minuti) viene
proposto senza risultato. Puoi aggiornare a mano in qualsiasi momento. Una versione
costruita dai sorgenti viene controllata quando viene costruita, quindi dopo che hai
approvato il suo aggiornamento. Un aggiornamento dell'adattatore a una versione già costruita dice che cosa quella costruzione ha trovato nelle sue immagini.

## Note di rilascio e avvisi di sicurezza

In **Versioni**, nella pagina di un'applicazione, ogni versione offerta (tranne una
ricostruzione) ha le sue **note di rilascio**: le release del repository sorgente
dell'applicazione dopo la versione in esecuzione e fino a quella offerta, chiuse, le più
recenti per prime. Sopra, gli **avvisi di sicurezza** del software dell'applicazione stessa
che riguardano la versione in esecuzione.

**Da dove viene la sorgente.** Dall'etichetta o dall'annotazione
`org.opencontainers.image.source` dell'immagine in esecuzione, letta dal suo registry. Senza
di essa, da `origin` o `homepage` dell'adattatore quando indicano un repository pubblico supportato, e
solo per il software proprio dell'adattatore: l'adattatore ha un solo servizio, oppure
l'immagine ha il nome del repository (un database accanto no). Un'etichetta che indica un
repository che si limita a impacchettare il software non è la sua sorgente: quelle delle
immagini ufficiali di Docker (`docker.io/library/…`, costruite in `docker-library/…` e
repository simili), `bitnami/containers`
e `linuxserver/docker-…`. Allora si chiede all'adattatore come sopra; altrimenti la scheda
dice che l'etichetta indica un repository di pacchettizzazione.

Ogni versione offerta (tranne una ricostruzione) mostra o le sue note di rilascio o perché
non ce ne sono: nessuna sorgente, un repository di pacchettizzazione, una sorgente non supportata, un repository senza release per queste versioni, non ancora lette per questa
versione, o il motivo per cui l'ultima ricerca non è riuscita.

**Quali release appartengono a una versione.** Il tag di una release indica una versione
(`v1.2.3`, `1.2.3`, `release-1.2.3`, `app@1.2.3`); le pre-release, le bozze e i tag che non
sono versioni restano fuori. Una versione viene confrontata fin dove il tag dell'immagine la
indica: dopo il tag `1` viene `2.0.0`, fino al tag `2` arriva ogni `2.x`. Con più di otto
release in mezzo, si mostrano le sette più recenti e la prima dopo la versione in
esecuzione, e le altre vengono contate.

**Come vengono lette.** Il nodo guida usa le API di GitHub, GitLab.com e Codeberg. GitHub consente senza account
60 richieste all’ora per indirizzo. Poi OpsTend legge le dieci release più recenti dal
feed Atom. Se le release corrispondenti non hanno note, OpsTend cerca le intestazioni
di versione in `CHANGELOG.md`, `CHANGES.md` o `HISTORY.md` nella radice del branch
predefinito. Fino a 400 risposte restano per sei ore in `cache/upstream.json`. Le
risposte dell’API GitHub vengono ricontrollate con il loro ETag. Ogni richiesta ha
un limite di 15 secondi e 4 MB.

**Solo testo semplice.** Le note di rilascio sono testi scritti da altri. OpsTend le
conserva come testo semplice (l'HTML del feed diventa testo), al massimo 20.000 caratteri per
release con un link al resto, e le dà a un modello solo con la regola *autonomo*, tagliate e recintate come dati
([che cosa può fare Zorec](#che-cosa-puo-fare-zorec)). L'app non le mostra mai come
HTML: mostra una piccola parte del loro Markdown con elementi propri (titoli, elenchi,
citazioni e riquadri di GitHub con un'etichetta semplice, codice, e link solo a indirizzi
https, che mostrano dove portano), e tutto il resto come testo.

**Righe evidenziate.** Le righe vengono evidenziate da regole fisse di parole chiave, senza
modello; il riepilogo delle note chiuse dice che cosa menzionano:

| Evidenziazione | Una riga menziona (maiuscole o minuscole) |
| --- | --- |
| Modifica incompatibile | *breaking*, *backward(s) incompatible*, *incompatible*, *no longer supported*, *removed support*, *drop(ped/s) support*, *action required* |
| Migrazione | *migrate(s/d)*, *migration(s)*, *migrating*, *upgrade guide/notes/steps/instructions*, *schema change*, *manual step(s)/action/intervention*, *before upgrading* |
| Sicurezza | *security*, un identificativo CVE o GHSA, *vulnerab…*, *XSS*, *CSRF*, *SSRF*, *RCE*, *injection*, *exploit…* |

**Avvisi.** Per la versione in esecuzione, OpsTend chiede al
[servizio di dati sulle vulnerabilità](dati-di-vulnerabilita.md) gli avvisi di sicurezza
pubblicati del repository su GitHub e le voci di OSV per il repository al tag della
versione, e conta una falla una volta sola. Il servizio interroga GitHub e api.osv.dev e
conserva ogni risposta per sei ore; OpsTend non interroga nessuno dei due da sé. Ognuno dice quale versione lo corregge e se lo fa quella offerta.
Vengono associati solo a una versione **esatta**: l'etichetta
`org.opencontainers.image.version` dell'immagine quando concorda con il tag, oppure un tag
con tre numeri. Per un’immagine fissata tramite digest con un tag mobile, OpsTend può risalire alla
versione in esecuzione da `org.opencontainers.image.revision`. Verifica il digest del
manifesto e cerca un’unica versione stabile tra i 100 tag più recenti del repository GitHub
che puntano al commit. Nelle immagini multipiattaforma, la revisione deve comparire
nell’indice. La scheda indica se la versione rimane sconosciuta.

Ogni avviso diventa un **rilievo** dell'applicazione, dello stesso tipo di quelli della
scansione delle immagini, alla prossima [scansione di sicurezza](sicurezza.md): ordinato
con gli altri secondo il catalogo KEV, l'EPSS e se internet raggiunge l'applicazione. Quando
gli avvisi non si sono potuti leggere, restano i rilievi noti prima.

**Che cosa cambia per gli aggiornamenti.** Un avviso non installa mai nulla che non si
installerebbe comunque:

- Un aggiornamento offerto che ne corregge uno lo dice nel suo motivo (*Corregge gli avvisi
  di sicurezza …*). È un aggiornamento di sicurezza: se aspetta la finestra di
  manutenzione segue
  l'[impostazione per gli aggiornamenti di sicurezza](gestione.md#quando-si-installano-gli-aggiornamenti-di-sicurezza);
  per impostazione predefinita una falla notoriamente sfruttata non aspetta. Se si installa
  da solo o chiede resta come descritto sopra.
- Una versione più recente o principale che sceglie solo una persona, e che corregge un
  avviso che nessun'altra offerta corregge, viene proposta come operazione **che aspetta
  sempre la tua approvazione**, con ciò che corregge e il consiglio di leggere prima le sue
  note di rilascio. La stessa impostazione può renderla urgente; non si installa
  comunque mai da sola. *Non proporre da solo* disattiva questo.

**Senza internet.** Nient'altro ne dipende: la ricerca di nuove versioni funziona come
prima, e la scheda dice perché non ci sono note né avvisi (*Non è stato possibile
recuperare le note di rilascio: …*, *GitHub non ha nessun repository …*, *Le note di
rilascio vengono lette solo da GitHub; questa immagine proviene da …*).

## Aggiornamenti dell'adattatore

Un'applicazione conserva la definizione dell'[adattatore](../adapters.md) con cui è stata
installata: cosa può raggiungere, i suoi controlli, comandi, risorse, volumi, servizi e
file. Un aggiornamento di immagine scambia solo immagini, quindi un adattatore più recente
(una nuova impostazione, un altro host che il suo software deve raggiungere) non la
raggiungerebbe mai. Quando il catalogo ha una versione più recente dell'adattatore
dell'applicazione (uno fornito con OpsTend, o uno che una persona ha importato e
approvato), la sua pagina offre un **aggiornamento dell'adattatore** in **Versioni**: la
versione dell'adattatore che esegue e quella offerta, e cosa cambia in parole semplici:

- le immagini, per tag e digest, e i servizi nuovi o rimossi;
- le impostazioni nuove e rimosse, con il valore con cui parte ciascuna nuova;
- gli host che può raggiungere in più o non più, internet, la rete locale;
- le porte nuove o rimosse e come sono raggiungibili, i nuovi volumi e i volumi non più
  usati;
- dispositivi e capability, risorse, controlli, comandi e file di configurazione.

Approvarlo ricostruisce l'applicazione dalla nuova definizione e mantiene ciò che è tuo:
i valori delle tue impostazioni, i segreti creati da OpsTend, i volumi di dati, l'host,
l'indirizzo fisso, i suoi percorsi verso altre applicazioni, e ogni scelta che hai fatto
rispetto alla vecchia definizione (un altro host che può raggiungere, più memoria, come
è raggiungibile una porta, una porta chiusa). Un'impostazione che la nuova versione non
ha più viene scartata; una il cui tipo è cambiato (ad esempio un testo diventato una
scelta) torna al nuovo valore predefinito. L'anteprima dice entrambe le cose. Un segreto
che la nuova versione aggiunge viene creato o composto da OpsTend, come
all'installazione.

Si svolge [come ogni aggiornamento](#come-si-svolge-un-aggiornamento): un backup, prima la
nuova definizione su una copia dei dati, poi il passaggio, i controlli e, in caso di
errore, il ritorno alla vecchia definizione, alle sue immagini e ai dati di subito prima.

**Immagini compilate dal sorgente.** Un servizio che l'adattatore compila dal sorgente non
ha un digest in un registro: l'offerta nomina la sua immagine con l'ID prodotto dalla
compilazione (`name:tag@sha256:…`, la compilazione nella sandbox della nuova versione) e
dice da quale commit di quale repository viene compilata. Prima della prova sulla copia,
proprio questa immagine viene portata sull'host dell'applicazione da un host che la ha.
Se nessun host la ha più, o la versione non è mai stata compilata, il commit
dell'adattatore viene prima compilato sull'host dell'applicazione (una compilazione della
stessa sorgente già presente lì viene riutilizzata). Un'immagine da un registro nello
stesso adattatore ha ancora bisogno del suo digest, come prima.

**Che cosa può raggiungere la copia.** La copia della nuova definizione riceve la via
d'uscita descritta dalla **nuova definizione**, non dalla vecchia: un software che ha
bisogno di un host che solo la nuova versione nomina (il servizio del modello scarica le
firme di ClamAV da `database.clamav.net` quando la sua impostazione `malware_scan` è
attiva) fallirebbe su una copia senza di esso, e il test non direbbe nulla. Quella via
d'uscita non è mai più di ciò che approvi: una definizione che può raggiungere più di
quanto potesse l'applicazione prima attende sempre una persona (vedi sotto), e la copia
comunque non raggiunge mai la rete locale, l'host o altre applicazioni. Nemmeno un host
che la nuova definizione non nomina più viene raggiunto dalla copia.

**Quando si installa da solo.** Le stesse regole delle immagini, secondo cosa cambia:

| Cosa cambia | Installato |
| --- | --- |
| Solo immagini entro versioni correttive (o un nuovo digest) e controlli | da solo nella finestra di manutenzione, secondo la regola per le correzioni |
| Più via d'uscita (un host, internet, la rete locale), una porta raggiungibile dall'esterno, un dispositivo o una capability | **sempre dopo la tua approvazione**, come una nuova versione principale |
| Tutto il resto (impostazioni, risorse, porte che spariscono, file) | secondo la regola per gli upgrade, che chiede per impostazione predefinita |

*Chiedi sempre* e *Non proporre da solo* sull'applicazione valgono, e così l'interruttore
di emergenza. Un aggiornamento dell'adattatore che non ha funzionato non viene ritentato
da solo.

**Accanto alle offerte di immagini.** Un aggiornamento dell'adattatore sostituisce le
offerte di immagini che copre: per un servizio di cui cambia l'immagine viene offerto solo
l'aggiornamento dell'adattatore. Per un adattatore fornito con OpsTend nessuna immagine
viene offerta da sola mentre un aggiornamento dell'adattatore attende: le immagini di un
servizio di sistema (il servizio del modello, il gateway di IA, il servizio dei dati sulle
vulnerabilità, l'ingresso pubblico, OpenBao) vengono provate insieme nelle versioni che
l'adattatore nomina, e un'immagine successiva viene offerta una volta che l'applicazione
esegue quella versione dell'adattatore. Per un tuo adattatore, le immagini dei servizi
che l'aggiornamento dell'adattatore lascia invariati restano offerte. Un'immagine più
recente di quella del nuovo adattatore (un aggiornamento di immagine precedente era andato
oltre) viene mantenuta, e l'anteprima lo dice.

**Byte esatti.** L'anteprima nomina ogni immagine con il suo digest. Un adattatore che
indica un'immagine con il solo tag riceve il digest dal registry quando OpsTend cerca
nuove versioni; fino ad allora l'offerta dice di cercare prima. L'approvazione copre la
versione dell'adattatore e quei digest: se nel frattempo il catalogo ha un'altra versione,
o un'immagine viene offerta con un altro digest, l'anteprima non è più attuale e non
cambia nulla.

**Non offerto** quando la nuova versione non ha più un volume che contiene i dati
dell'applicazione, o ha bisogno di un valore per una nuova impostazione senza valore
predefinito; l'offerta dice perché e cosa fare. Le **impostazioni** di un'applicazione
sono quelle della versione che esegue: un'impostazione che ha solo una versione più
recente viene rifiutata con *Aggiorna prima l'applicazione alla versione … dell'adattatore*.

**Servizi di sistema.** Dopo un aggiornamento dell'adattatore (e dopo una modifica delle
impostazioni, un ripristino o uno spostamento) OpsTend rilegge la connessione del
[servizio del modello](../model-service.md) che Zorec usa, come dopo la sua
installazione, e quella del
[servizio dei dati sulle vulnerabilità](dati-di-vulnerabilita.md#https). Per il servizio
dei dati sulle vulnerabilità in semplice HTTP, l'aggiornamento dell'adattatore è il
passaggio a HTTPS sulla sua scheda: la stessa operazione, che rilegge anche la sua
connessione e vi sposta la scansione. Con la regola *autonomo* questa operazione porta
l'esame su cui si basa e installa solo la versione e le immagini esaminate; una versione
adattata da Zorec attende qui una persona.

## Come si svolge un aggiornamento

1. Si esegue il [backup](backup.md) dell'applicazione.
2. La nuova versione parte **in una sandbox isolata su una copia di quei dati** e deve
   superare i controlli dell'applicazione e restare attiva. Una migrazione del database
   che fallisce, fallisce qui. L'applicazione in esecuzione non viene toccata (vedi
   [che cosa può raggiungere la copia](#che-cosa-puo-raggiungere-la-copia)).
3. Un altro backup, dopo il quale l'applicazione resta ferma, così nel frattempo non
   viene scritto nulla.
4. La nuova versione parte e viene controllata di nuovo.
5. Se questo fallisce, OpsTend rimette quell'ultimo backup ed **esattamente le immagini
   che giravano prima**, identificate dal digest, non da ciò a cui puntano i loro tag a
   quel punto.

Le [impostazioni](../adapters.md#commands-and-settings) modificate e una tua immagine per
l'ingresso pubblico vengono provate allo stesso modo.

**Anche un'applicazione ferma** viene aggiornata, e resta ferma; l'anteprima lo dice. La
nuova versione viene comunque provata prima su una copia. Poi i container vengono creati da
essa senza essere avviati: i passi 3 e 4 quindi non si applicano. Le impostazioni trasmesse
tramite un'azione e i controlli dell'applicazione stessa seguono quando qualcuno la avvia.
OpsTend non aggiorna mai da solo un'applicazione ferma.

Chi ferma un'applicazione per un po' può dire perché
(`POST /api/workloads/{id}/actions` con `"action": "stop"` e un `reason`). L'anteprima
dell'avvio successivo indica allora chi l'ha fermata, quando, con quale lavoro e per quale
motivo, così nessuno la avvia per sbaglio durante un test. Se il motivo manca, dice anche
questo.

**Quando nessuna prova è possibile.** Un'applicazione i cui download (volumi con
`backup: false`, come i modelli di un motore di IA) non entrano una seconda volta sul suo
host non può essere provata su una copia: la copia dovrebbe scaricarli di nuovo sullo stesso
disco. Allora non cambia nulla, e l'aggiornamento dice *Non è stato possibile provarla su
una copia* e perché (per esempio *Una copia richiede 36.0 GB; l'host ha 20.0 GB liberi e ne
riserva 2.0 GB alle sue applicazioni.*). Offre **Aggiorna senza prova**. Quell'operazione lo
dice nella sua anteprima, attende una persona e non viene mai approvata dalla policy, da
Zorec o da un'altra IA, da un token API o da un link in un messaggio: può approvarla solo
una persona che ha effettuato l'accesso a OpsTend. I backup prima dell'aggiornamento
(passi 1 e 3) e il ritorno indietro in caso di errore (passo 5) restano come sono. Se al
momento dell'esecuzione i download entrano, la prova si fa comunque.

I **container Proxmox** vengono provati su una copia che non raggiunge internet, e i loro aggiornamenti aspettano una persona ([come](backup.md#applicazioni-in-container-proxmox)).

**I dati restano scrivibili per l'applicazione.** Ogni container gira in un proprio
user namespace (`--userns=auto`) e i suoi file appartengono a ID dell'host
dell'intervallo che Podman gli ha dato. Un container creato di nuovo (un aggiornamento,
il ritorno indietro, un arresto e un avvio, una ricostruzione) può ricevere un altro
intervallo, perché intervalli liberati nel frattempo spostano dove trova posto il
successivo. Perciò OpsTend crea il container, sposta i file del volume dall'intervallo
registrato a quello nuovo (ogni file mantiene il suo utente e il suo gruppo nel
container; bit set-ID, capability dei file e ACL vengono con lui) e solo dopo lo avvia.
Fino ad allora il volume è chiuso a ogni container, così un avvio nel frattempo (per
esempio dopo un riavvio) non può scrivere accanto a file spostati a metà. Se il lavoro
si ferma nel mezzo (l'host si riavvia, il suo agente si ferma), l'applicazione risulta
fallita e qualcuno deve avviarla: l'avvio completa prima lo spostamento e apre il volume
(un container che Podman ha avviato al boot viene fermato per questo). OpsTend non lo fa
ancora da solo dopo un arresto del genere.
Dopo il passo 4 un breve controllo scrive e cancella un file in ogni volume come root
del container; se fallisce, l'aggiornamento conta come fallito e torna indietro
(passo 5). Dove nulla ha registrato l'intervallo (dati che appartengono già a un
intervallo che nessuno ha annotato), OpsTend non cambia nulla e lo dice. Dati del genere
sono ciò che un OpsTend di prima di questa modifica ha lasciato: quando un'applicazione
poi fallisce i suoi controlli, OpsTend guarda i suoi volumi e, dove tutti i file
appartengono a un intervallo precedente che riconosce dalla cartella del volume, offre il
lavoro **Restituire i suoi dati a …**. La sua anteprima nomina ogni volume con il numero
di file e la loro dimensione; aspetta sempre una persona, qualunque cosa dica la
politica. Il lavoro ferma l'applicazione, sposta i file nel suo intervallo come un
aggiornamento (ognuno mantiene il suo utente nel container), la avvia e verifica che
possa scrivere. Dove i file non stanno in un unico intervallo, non viene offerto nulla;
ripristinare il backup più recente restituisce ai dati il proprietario giusto.

## Che cosa può raggiungere la copia

La copia riceve **la stessa via d'uscita dell'applicazione, e niente di più**:

| L'applicazione in esercizio | La copia |
| --- | --- |
| Niente internet | niente internet |
| Solo gli host del suo elenco consentito | gli stessi host, tramite un proxy in uscita tutto suo con lo stesso elenco e la stessa immagine |
| Internet | internet |
| Può raggiungere dispositivi nella tua rete locale | mai: niente rete locale, niente VPN |

Mai l'host stesso, mai altre applicazioni, nessuna porta aperta, nessun dispositivo. Un
software che scarica ciò che gli serve al primo avvio, come il [servizio del
modello](../model-service.md) che carica il suo modello, ha bisogno di questa via
d'uscita per avviarsi. Ciò che la copia può raggiungere, l'applicazione approvata può
raggiungerlo comunque, quindi la copia non aggiunge alcun rischio oltre a questo.
Significa però che la copia può fare lì ciò che fa l'applicazione: un software che invia
posta o messaggi tramite un host consentito può inviarli anche dalla copia, mentre il
test è in corso.

**Download che ha già.** I volumi che l'adattatore esclude dai backup (`backup: false`)
contengono ciò che il software può scaricare di nuovo, ad esempio modelli. La copia ne
riceve una copia dall'applicazione in esecuzione, sullo stesso host, così non riscarica
gigabyte. Questo richiede di nuovo la loro dimensione sull'host mentre il test è in
corso; la copia si ferma prima che resti libero meno del 10 % del disco (almeno 2 GB), e
allora il test fallisce senza che nulla sia cambiato. Un volume che l'applicazione non ha
resta vuoto, e la nuova versione scarica ciò che le serve. La copia scrive solo nella sua
copia; tutto ciò che la riguarda viene rimosso dopo: container, proxy in uscita, reti,
segreti e volumi.

**Un primo avvio che richiede tempo** viene atteso come all'installazione: per il tempo
che ciò che scarica richiede a 1 MB/s, più mezz'ora (vedi
[adattatori](../adapters.md#a-first-start-that-takes-long)). L'operazione dice a che punto
è.

Una versione che non ha funzionato non viene ritentata da sola. Compare in
**Operatività → Serve il tuo intervento** con la riga del log che dice perché, e puoi
riprovarla.

**Una prova che non ha potuto svolgersi** non dice nulla della versione. Se la
connessione all'host che conserva il backup si interrompe, OpsTend riprende i dati, per
10 minuti al massimo (vedi [backup](backup.md)). Se quell'host resta assente, non cambia
nulla, l'operazione lo dice e OpsTend riprova da solo la stessa versione, tre volte in
tutto. Dopo la terza volta aspetta te: **Operatività → Serve il tuo intervento** dice
perché, e tu avvii di nuovo l'aggiornamento sotto **Versioni** quando entrambi gli host
ci sono.

## Esempio dal lab

Un adattatore scritto da un modello, Miniflux con Postgres, aggiornato da 2.2.3 a 2.3.5:
il database è stato migrato dallo schema 99 al 135 e tutti i dati sono rimasti; test in
sandbox, backup e passaggio hanno richiesto 80 secondi. Postgres 19 per la stessa
applicazione è stato fermato nella sandbox, perché non sa leggere i dati scritti da
Postgres 17; i container in esecuzione non sono mai stati toccati.

## Aggiornamenti autonomi

Con **Installa aggiornamenti** su *autonomo*, ogni versione offerta viene prima
**esaminata su una copia dei dati**, e una versione che supera l'esame viene adottata da
sé nella finestra di manutenzione, con un rapporto. La scelta vale per applicazione;
**Impostazioni, Applicazioni** contiene il valore predefinito per le nuove
(`GET`/`PUT /api/apps/update-default`). Tre interruttori la estendono, tutti spenti
all'inizio: *anche nuove versioni principali*, *anche quando può fare di più* (lo accende
solo un amministratore, mai un'IA) e *anche correzioni con una riga segnata nelle note*. Finché un nodo esegue ancora un OpsTend più vecchio,
*autonomo* funziona come *automatico* e gli endpoint degli esami rispondono `409`.

**I sei passi.** Ogni esame è un documento a sé (`GET /api/workloads/{id}/reviews`), nella
scheda **Versioni** dell'applicazione:

| # | Passo | Senza modello | Con il modello di Zorec |
| --- | --- | --- | --- |
| 1 | Trovato | le immagini esatte, per digest | lo stesso |
| 2 | Note | righe segnate dalle regole di parole chiave; per una versione più recente una riga segnata ti aspetta | lo stesso, e le note vengono lette in un modulo: rotture, passi a mano, nuove impostazioni, cose spostate, migrazioni, ognuno con la sua riga citata; ciò che nomina ti aspetta, anche per una correzione |
| 3 | Funzione | backup, la nuova versione su una copia, i controlli dell'adattatore, sonde contro la versione in esecuzione e la copia | in più sonde scelte da Zorec e un giudizio dei log della copia |
| 4 | Sicurezza | diritti confrontati con la versione in esecuzione, scansione delle immagini, nuovi rilievi | lo stesso; decidono le regole |
| 5 | Adattatore | saltato | se il passo 3 è fallito: fino a tre nuove versioni dell'adattatore (`<version>+zorec.<n>`), i passi 3 e 4 di nuovo con ognuna |
| 6 | Piano | il verdetto secondo regole fisse | lo stesso |

**Il verdetto** segue regole fisse, mai un modello da solo. *Superato*: prova, controlli e
sonde superati, nessun diritto in più, nessun nuovo rilievo da *alto* in su (o sfruttato
noto), nessun passo a mano né nuova impostazione obbligatoria nominati. *Attende*: qualcosa
richiede una persona (diritti in più o una versione principale senza il suo interruttore,
un passo a mano, una nuova impostazione, un nuovo rilievo, un modello che ha trovato errori
nei log, nessuna prova possibile). *Fallito*: la prova, un controllo o una sonda è fallita e
nessun adattatore adattato l'ha risolto.

**Le regole di parole chiave e il modello si sommano.** Le regole valgono con o senza
modello. Un modello può aggiungere un motivo per attendere, mai toglierne uno: una riga che
le regole segnano nelle note di una versione più recente ti aspetta anche se il modello non
nomina nulla. Le regole non distinguono un passo da una correzione, quindi anche una riga
come «Fixed an upgrade failure of migration 127» attende. Anche una correzione attende per una riga
segnata. Questo costa falsi allarmi; con l'interruttore *anche correzioni con una riga
segnata nelle note* una tale riga di una correzione viene solo mostrata, e un passo manuale
può sfuggire. Lo accende solo una persona che ha effettuato l'accesso, non un'IA né un
token; lo spegne chiunque possa cambiare la regola. Il rapporto dice quale scelta valeva. Una condizione senza parola
chiave («imposta X per mantenere Y») la trova solo un modello che la nomina. Che un esame
attenda per ciò che il modello ha nominato è coperto da test automatici con note registrate;
nessuna esecuzione con un modello reale lo ha ancora mostrato.

**Le note non lette per intero attendono.** Se le note di una release sono più lunghe di quanto
OpsTend conserva, o se release intermedie sono state tralasciate, l'esame ti aspetta e indica
che cosa non è stato letto, anche per una correzione. Se non è stata trovata alcuna nota, il
rapporto lo dice e l'esame non attende. Un modello riceve al massimo 12.000 caratteri per release
e 24.000 in tutto; ciò che non ha letto viene indicato, e le regole di parole chiave lo leggono
comunque.

**Le sonde** sono di tipi fissi: `http` (un GET con stato e testo attesi), `tcp`, `command`
(uno dei controlli propri dell'adattatore, mai un comando libero), `page` (la pagina
iniziale e fino a dieci link che nomina dentro l'applicazione, ognuno sotto 500) e `same`
(stesso stato e stessa forma sulla versione in esecuzione e sulla copia). Al massimo venti;
ognuna parte dalla rete propria dell'applicazione, verso la copia e, in sola lettura, verso
l'applicazione in esecuzione. I reindirizzamenti non vengono seguiti.

Una versione nuova può passare un servizio da HTTP a HTTPS. Una sonda lo segue solo se la
porta vecchia non c'è più, il servizio ha esattamente una porta TCP nella versione nuova e
quella porta risponde in HTTPS con un certificato dell'autorità che il servizio stesso
indica (l'azione `connection` dell'adattatore). Il rapporto indica allora porta e
protocollo. In ogni altro caso la sonda fallisce e decide una persona; così anche nei
container Proxmox, dove OpsTend sonda solo in HTTP.

**L'adozione.** Un esame superato pianifica il lavoro di aggiornamento di oggi per la
prossima finestra di manutenzione. Mantiene la sua categoria (correzioni o versioni più
recenti); la policy lo approva grazie all'esame, mentre l'arresto di emergenza, i budget,
le attese e la finestra continuano a valere. Dove quella categoria si limita a segnalare,
nulla viene adottato. Al suo momento il lavoro procede come ogni aggiornamento: backup, la
nuova versione **di nuovo** su una copia, passaggio, controlli, ritorno indietro in caso di
errore. Una versione annullata non viene adottata di nuovo da sé: per essa non si crea né un nuovo esame né un nuovo lavoro di adozione, e il motivo del fallimento compare con l'offerta. Anche l'esame stesso inizia nella finestra di manutenzione, perché il backup della sua prova ferma per un momento l'applicazione. Con `autonomous`, un aggiornamento dell'adattatore le cui immagini sono costruite dal codice sorgente viene adottato come ogni altro, con esattamente le immagini eseguite dalla prova: all'adozione non si costruisce nulla. Se una di esse manca, oppure la versione, l'applicazione o le sue impostazioni sono cambiate dall'esame, non cambia nulla e l'esame attende e dice perché. Con le altre regole, una tale adozione ricostruisce le immagini mancanti e perciò attende una persona. Sull'esame puoi
**adottare ora**, **spostarlo** a più tardi o **sospenderlo** (`POST …/reviews/{review}/plan`,
operatore); un amministratore **approva** un esame che attende (`POST …/approve`).
*Aggiornamento senza prova* resta la decisione di una persona connessa a OpsTend.

**Un adattatore adattato** mantiene id e origine, usa esattamente le immagini esaminate e
non può nominarne altre. La policy lo approva (audit `adapter.approve`, attore `zorec`) per
l'aggiornamento di questa applicazione solo quando l'esame è stato superato con esso. Un
adattatore scritto nel tuo cluster riceve allora quella versione; uno integrato in OpsTend
resta com'è, l'applicazione usa la definizione adattata e la prossima versione della
sorgente torna a prevalere.

### Che cosa può fare Zorec

- **Leggere come dati:** note di rilascio, log della copia, risposte delle sonde, tagliati a
  una lunghezza fissa e recintati come testo non affidabile. Durante un esame Zorec non ha
  strumenti.
- **Rispondere in moduli:** il modulo delle note, un elenco di sonde, un giudizio dei log,
  una bozza di adattatore. Una voce conta solo dove cita una riga reale o una sua parte; una sonda solo se
  si adatta al suo tipo e all'applicazione. Una risposta che non si adatta due volte non
  conta, e il passo continua come senza modello.
- **Mai:** una shell su un host, una richiesta fuori dall'applicazione, una modifica
  all'applicazione in esecuzione, l'approvazione di un *aggiornamento senza prova*, una
  modifica della propria regola.
- **Quale modello:** come per scrivere adattatori (**Impostazioni, IA**): un modello fuori
  dalla tua rete solo con il permesso di inviare fuori i dati della flotta. Un esame con
  modello alla volta; il rapporto nomina il modello solo se l'esame ha usato
  almeno una delle sue risposte.

**Le notifiche** dicono quando un aggiornamento ti aspetta, è stato adottato o annullato
(nominando che cosa una versione può fare in più) e, se lo attivi, quando uno è
pianificato ([notifiche](../notifications.md)). I programmi di IA possono elencare e
leggere gli esami e prepararne uno (`list_update_reviews`, `get_update_review`,
`prepare_update_review`); una persona lo avvia.

## Limiti di oggi

- L'applicazione non è disponibile tra il passo 3 e la fine del passo 4.
- Decidono i controlli e le sonde. Una nuova versione che risponde ma si comporta male
  dove nessuna sonda guarda non viene notata.
- I passi che un produttore vuole fatti a mano tra una versione e l'altra non li esegue
  OpsTend: leggi le note di rilascio in **Versioni** prima delle versioni più recenti e
  principali. Con *autonomo* un esame che trova un tale passo ti aspetta.
- Le note di rilascio coprono i repository pubblici su GitHub, GitLab.com e Codeberg.
  I changelog richiedono intestazioni di versione in Markdown. Gli avvisi richiedono
  una versione in esecuzione nota con esattezza.
- Le immagini si trovano tramite i tag del loro registry; un software senza tag di
  versione riceve solo ricostruzioni.
