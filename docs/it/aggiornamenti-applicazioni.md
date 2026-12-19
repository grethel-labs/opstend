# Aggiornamenti delle applicazioni

[English](../app-updates.md) · [Deutsch](../de/anwendungs-updates.md) · [Français](../fr/mises-a-jour-applications.md) · **Italiano** · [Español](../es/actualizaciones-aplicaciones.md)

OpsTend cerca due volte al giorno versioni più recenti delle immagini che ogni
applicazione esegue (o quando premi **Cerca nuove versioni** nella sua pagina) e le
installa in modo sicuro.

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
conserva come testo semplice (l'HTML del feed diventa testo), al massimo 3.000 caratteri per
release con un link al resto, e non le dà mai a un modello. L'app non le mostra mai come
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
connessione e vi sposta la scansione.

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

## Esempio dal lab

Un adattatore scritto da un modello, Miniflux con Postgres, aggiornato da 2.2.3 a 2.3.5:
il database è stato migrato dallo schema 99 al 135 e tutti i dati sono rimasti; test in
sandbox, backup e passaggio hanno richiesto 80 secondi. Postgres 19 per la stessa
applicazione è stato fermato nella sandbox, perché non sa leggere i dati scritti da
Postgres 17; i container in esecuzione non sono mai stati toccati.

## Limiti di oggi

- L'applicazione non è disponibile tra il passo 3 e la fine del passo 4.
- Decidono i controlli. Una nuova versione che risponde ma si comporta male non viene
  notata.
- I passi che un produttore vuole fatti a mano tra una versione e l'altra non li esegue
  OpsTend: leggi le note di rilascio in **Versioni** prima delle versioni più recenti e
  principali.
- Le note di rilascio coprono i repository pubblici su GitHub, GitLab.com e Codeberg.
  I changelog richiedono intestazioni di versione in Markdown. Gli avvisi richiedono
  una versione in esecuzione nota con esattezza.
- Le immagini si trovano tramite i tag del loro registry; un software senza tag di
  versione riceve solo ricostruzioni.
