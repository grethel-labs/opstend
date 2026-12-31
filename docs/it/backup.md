# Backup delle applicazioni

[English](../backups.md) · [Deutsch](../de/backups.md) · [Français](../fr/sauvegardes.md) · **Italiano** · [Español](../es/copias-de-seguridad.md)

OpsTend esegue il backup dei dati di ogni applicazione installata il cui adattatore marca
dati da conservare, dimostra che i backup si ripristinano e può riportare
un'applicazione a uno qualsiasi di essi.

## Che cosa succede, e quando

| | Predefinito |
| --- | --- |
| Quanto spesso | ogni notte (tra le 01:00 e le 05:00 nel fuso orario della finestra di manutenzione) |
| Dove | su un altro host in buona salute: quello che conserva già i backup precedenti, altrimenti uno nella stessa sede |
| Per quanto | i 3 backup pianificati più recenti; 1 di prima di un ripristino; quelli manuali finché non li elimini. Il backup più recente che ha superato un test di ripristino resta sempre |
| Test di ripristino | il backup più recente una volta alla settimana |

Puoi cambiarlo per ogni applicazione in **Backup** nella sua pagina. Un backup in ritardo
di più di un intervallo, ad esempio perché di notte le macchine erano spente, parte
subito. I backup pianificati e i test seguono le regole dell'automazione (categoria
*backup*, automatica per impostazione predefinita); l'interruttore di emergenza li ferma.

## Come si fa un backup

1. Ciò che è cambiato dal backup precedente viene copiato mentre l'applicazione gira.
2. L'applicazione si ferma, viene copiato solo ciò che è cambiato dal passo 1, e riparte.
3. L'host che conserva i backup li salva con [restic](https://restic.net), in un
   repository solo per quell'applicazione. Nel frattempo l'applicazione gira già di nuovo.

Così la copia è coerente, anche per i database, e la pausa è breve: 0,8 secondi per un
database Postgres di 67 MB nel lab. Il tempo cresce con quanto cambia durante la prima
copia e con il numero di file.

**Poi OpsTend controlla se l'applicazione è ripartita**, per 30 secondi al massimo: ogni
container deve risultare in esecuzione tre volte di seguito senza essere ripartito nel
frattempo. Altrimenti il backup viene conservato comunque, completo e ripristinabile, e il
job fallisce dicendo che l'applicazione è ferma. Il suo stato di salute lo mostra subito, e
per questo non viene salvata di nuovo. La copia all'esterno segue come al solito.

**Se l'altro host manca per un momento**, per esempio perché OpsTend vi si riavvia per
il proprio aggiornamento, la stessa copia viene rifatta dall'inizio. Finché
l'applicazione è in funzione, OpsTend riprova per 10 minuti. Quando è ferma per l'ultima
copia, c'è un solo limite per tutto il fermo e tutti i suoi volumi: appena un tentativo
fallisce, OpsTend avvia nuovi tentativi per 2 minuti e non oltre, e un tentativo in corso non
viene interrotto. Il fermo può durare quei 2 minuti più la copia stessa. Poi l'applicazione
riparte com'era, e l'operazione dice che la copia non è avvenuta. Lo stesso vale quando
un'applicazione si sposta su un altro host.

Quando nessun altro host può conservare un backup, questo resta sull'host dell'applicazione.
L'operazione che l'ha fatto lo dice nel risultato, e se il secondo host è solo assente o non
ce n'è. La sezione **Backup** dell'applicazione dice la stessa cosa. Un backup del genere non
sopravvive alla perdita di quella macchina.

Se una posizione di archiviazione esterna riceve la copia da sola, il lavoro dice invece che la copia segue.

Mentre OpsTend arresta il proprio OpenBao per un backup o un aggiornamento, i lavori che hanno bisogno di un segreto attendono prima di partire, e quel lavoro attende quelli già in corso (al massimo 2 ore).

**Ogni backup aggiunge solo ciò che è cambiato.** Solo ciò che è cambiato passa in rete, e
restic salva una sola volta i dati già presenti nel repository. Sette backup notturni di
un volume da 1,3 GB che cambia poco occupano circa 1,3 GB nel repository (meno, perché
restic comprime) e 1,3 GB per il backup più recente come file normali (vedi sotto), più
ciò che è cambiato - non sette volte 1,3 GB. Accanto a ogni backup l'applicazione mostra
la dimensione dei suoi dati e quanto ne è stato salvato per la prima volta. Il primo
backup di un'applicazione su un host invia e salva tutto; così anche il primo dopo che
l'applicazione si è spostata su un altro host.

Se manca, restic viene installato dai pacchetti dell'host. Un host di conservazione dove
non è disponibile, o che esegue un OpsTend più vecchio, conserva come prima copie complete
come file normali.

**Cifrato.** Il repository è cifrato con una password che OpsTend crea con il primo backup
dell'applicazione e conserva sigillata come ogni segreto, nel proprio archivio, anche
quando [OpenBao](segreti.md) custodisce i segreti dell'applicazione. L'host che conserva i
backup la riceve solo per un'operazione alla volta e non la salva mai, quindi un backup
che non è il più recente non si può leggere dal solo disco di quell'host.

**Tenuto in ordine.** Dopo ogni backup restic controlla il repository sull'host che lo
conserva: la sua struttura e che i dati ci siano, senza rileggerli. Un repository
danneggiato accetta un nuovo backup senza dire nulla e tralascia ciò che crede di avere già;
senza il controllo quel backup sembrerebbe riuscito e gli mancherebbero dei dati. Eliminare
un backup, a mano o perché è più vecchio di ciò che si conserva, rimuove il suo snapshot e i
dati che nessun altro backup usa. Il test di ripristino legge i dati del backup stesso.

**Un repository danneggiato viene messo da parte.** Se il controllo dopo un backup trova
danneggiato il repository sull'host che lo conserva, OpsTend lo rinomina così com'è
(`.repository-damaged-<time>`), ne crea uno nuovo e vi scrive per intero il backup più recente
da `.current/`: l'applicazione non viene fermata di nuovo. La pagina dell'applicazione e una
notifica indicano la macchina e lo spazio occupato dal vecchio, e il registro di controllo lo
annota. I backup più vecchi vengono ancora letti da lì. Nessuna regola ne rimuove qualcosa;
puoi eliminarli uno per uno, o tutti insieme con **Elimina i backup danneggiati**, che dice
quali backup esistono solo lì.

Il backup invece non riesce, e nulla viene spostato, quando accanto al vecchio repository non
c'è spazio per un backup intero, o quando il repository è di nuovo danneggiato entro 30
giorni (anche se hai eliminato quello vecchio): allora probabilmente il disco di quella macchina si sta guastando. Controllalo, o
conserva i backup su un'altra macchina o in un luogo di archiviazione. Un host che esegue
ancora una versione precedente di OpsTend non controlla in questo modo; finché non è
aggiornato, OpsTend non vi rimuove da sé nulla di vecchio e lo dice.

Se hai controllato o riparato il disco, il cavo o la memoria, premi nella pagina
dell'applicazione **Ho controllato il disco: inizia un nuovo repository** e approva il lavoro:
si inizia un nuovo repository, quello danneggiato resta e l'applicazione viene salvata subito.

**Niente di vecchio viene rimosso finché un repository non supera il controllo.** Prima che
OpsTend rimuova da sé vecchi backup, sull'host che li conserva o in un luogo di
archiviazione, restic controlla il repository: la sua struttura e che i dati ci siano,
senza rileggerli. In un repository danneggiato restic rimuoverebbe backup più vecchi, forse
gli ultimi completi, e a quelli più recenti possono mancare dati anche se sono stati
segnalati come riusciti. Quindi non viene rimosso nulla, e OpsTend lo dice finché un
controllo non riesce: nella pagina dell'applicazione (host che conserva), sotto
**Impostazioni → Storage** (luoghi di archiviazione) e con una notifica, di nuovo ogni
settimana. Nel frattempo il repository occupa più spazio. Un repository solo in uso o non
raggiungibile non è detto danneggiato; non viene rimosso nulla finché non è stato possibile
controllarlo. Puoi sempre eliminare tu un backup. Il controllo richiede tempo quando l'archivio è lontano: via SFTP
con 100 ms di andata e ritorno ha impiegato circa 110 secondi, qualunque sia la dimensione,
all'incirca quanto la rimozione stessa.

**Niente passa inosservato.** A ogni backup l'host che li conserva dice quali backup
dell'applicazione tiene senza che una registrazione lì li nomini. Inoltre ogni macchina
viene interpellata una volta al giorno e subito dopo l'avvio di OpsTend: anche una che non
conserva più nuovi backup, per esempio dopo che l'applicazione è stata spostata. Uno la
cui registrazione si trova su un'altra macchina è un residuo e viene rimosso. Tutto il
resto - per esempio dopo che lo stato di OpsTend è stato ripristinato da una copia più
vecchia - compare come *Trovato senza registrazione* ed è conservato finché non lo
elimini; non si può ripristinare, perché la sua versione non è nota. Quando una macchina
non tiene più nulla dell'applicazione, anche l'ultimo backup che teneva come file normali
(`.current/`) viene rimosso.

**Rimuovere un'applicazione.** Se ne tieni i dati, restano anche i suoi backup, i suoi
segreti e la sua registrazione, così che possa tornare. Se la rimuovi con i suoi dati, se
ne vanno anche i suoi backup sulle tue macchine: su ogni macchina che ne tiene uno, anche
dove l'applicazione è solo stata in esecuzione, insieme alle loro registrazioni e alla
loro password. Poco dopo se ne vanno anche i suoi segreti, ovunque siano conservati (anche
in OpenBao), e OpsTend dimentica l'applicazione. Una macchina assente in quel momento
viene svuotata appena torna; fino ad allora nessun nuovo backup di un'applicazione con lo
stesso nome viene conservato lì. Le copie fuori dalla flotta restano; eliminale lì se non
ti servono più. Le applicazioni rimosse con i loro dati da una versione precedente vengono
trattate allo stesso modo una volta dopo l'aggiornamento.

## Il test di ripristino

Un backup conta solo dopo essere stato ripristinato. Il test avvia l'applicazione dal
backup in una **sandbox isolata**: nessuna porta aperta, nessun dispositivo, nessuna rete
locale, niente dell'host o delle altre applicazioni. Raggiunge ciò che l'applicazione
raggiunge in esercizio e niente di più, come la copia su cui si prova un
[aggiornamento](aggiornamenti-applicazioni.md#che-cosa-puo-raggiungere-la-copia):
un'applicazione senza internet non ne ha nel test, una con un elenco consentito riceve lo
stesso elenco tramite un proxy in uscita tutto suo. Il test di un'applicazione che può
inviare posta tramite un host consentito potrebbe quindi inviare posta anche lui. Riceve
una copia dei download dell'applicazione (volumi con `backup: false`) e attende un primo
avvio che richiede tempo. I controlli dell'applicazione devono passare e i suoi container
devono restare attivi. Un test fallito mostra cosa diceva il log dell'applicazione e
resta in **Operatività → Serve il tuo intervento** finché un test più recente non passa o
finché non elimini quel backup.

I volumi che l'adattatore esclude dai backup (download come modelli o file multimediali) non si possono leggere mentre l'applicazione è in funzione. In una copia isolata partono vuoti; se allora la copia fallisce, nemmeno questo è un verdetto.

I download vengono misurati prima di essere copiati. Se una copia lasciasse all'host meno
spazio libero di quello che riserva alle sue applicazioni (2 GB, o un decimo del file
system se è di più), o se la copia si interrompe, i download **non vengono predisposti**:
il test ripristina i dati del backup e verifica che siano tornati completi, ma non avvia
l'applicazione, che scaricherebbe di nuovo tutto sullo stesso host. Il backup mostra
allora **Dati ripristinati, non avviata**, e l'operazione dice quali volumi sono tornati,
quanto sono grandi, quali download sono stati lasciati fuori e perché (per esempio *Una
copia richiede 36.0 GB; l’host ha 20.0 GB liberi e ne riserva 2.0 GB alle sue
applicazioni.*). Non è un errore: il backup non ha nulla che non va, ma la sua
applicazione non è stata provata. La sandbox non riceve mai il volume dell'applicazione
stessa, nemmeno in lettura: l'applicazione in funzione continua a servire e nulla di essa
viene modificato. Per avere di nuovo il test completo, dai all'host spazio per una seconda
copia dei download. Neanche un [aggiornamento](aggiornamenti-applicazioni.md#come-si-svolge-un-aggiornamento)
può essere provato senza i suoi download; una persona può approvarlo senza la prova. Finché
un test successivo non avvia di nuovo l'applicazione, il backup compare anche in
**Operatività → Analisi**: non è un'anomalia, niente di urgente.

Il test pianificato prende il backup più recente dell'applicazione così come gira ora,
mai uno che un aggiornamento ha fatto per sé. Non gira mai insieme a un'altra operazione
sulla stessa applicazione: un test che cade durante un aggiornamento o uno spostamento lo
attende, e un aggiornamento o uno spostamento attende un test in corso. Quando il test in
attesa trova il suo backup eliminato, o l'applicazione su immagini diverse da quelle del
backup, viene **saltato** e l'operazione dice perché (*Saltato: l'applicazione è stata
aggiornata dopo questo backup; verrà testato il suo prossimo backup.*). Un test saltato
non è un errore; viene testato il backup successivo.

## Ripristinare

**Ripristina** esegue prima il backup dei dati di oggi, poi rimette i dati *e la
versione* dell'applicazione com'erano nel backup. Se questo fallisce, OpsTend torna ai
dati e alla versione di oggi. La collocazione (host, indirizzo, regole di rete,
dispositivi) resta com'è ora.

Il ripristino riporta dati e software, mai più accesso di oggi: chi può raggiungere
l’applicazione (porte, nomi host, regole di rete e ciò che è stato chiuso), cosa lascia
passare il firewall e le chiavi dei servizi usati restano quelli di oggi. Una porta che solo
la versione precedente ha riceve al massimo ciò che le darebbe una nuova installazione.
Un’applicazione che hai fermato viene avviata solo per la verifica e poi di nuovo fermata.

Se tutti i dati di un'applicazione sono spariti dal suo host (un disco sostituito, una
macchina ricostruita), non c'è niente da salvare prima, e il ripristino procede senza.
OpsTend non ricrea mai volumi di dati mancanti: una riparazione o una nuova distribuzione
si ferma e ti chiede di ripristinare, perché un'applicazione con dati vuoti sembrerebbe
sana e verrebbe salvata sopra i backup buoni.

**Ripristinare l'OpenBao di OpsTend stesso.** I dati di accesso salvati dopo il backup
andrebbero persi mentre OpsTend continua a puntare a essi. Accanto all'elenco dei backup
scegli che cosa ne è, e la domanda che approvi nomina le voci:

- **riscrivi le voci nuove e modificate** (predefinito): restano come sono ora.
- **riscrivi solo le voci nuove**: ciò che il backup contiene riceve il valore del backup.
  Sceglilo quando un valore è stato sovrascritto per errore.
- **come al momento del backup**: non viene riscritto nulla.

OpsTend legge queste voci prima del ripristino, le tiene solo in memoria e scrive ciò che
differisce appena OpenBao è di nuovo aperto; fino ad allora non ne viene preso alcun
segreto. Le voci eliminate dopo il backup ritornano. Vengono confrontate solo le voci
gestite da OpsTend. I programmi esterni a OpsTend il cui accesso è stato creato o
rinnovato dopo il backup non possono più accedere; la domanda li nomina, dagliene uno
nuovo. Se OpenBao viene sbloccato a mano, qualcuno deve farlo entro mezz'ora. Se non è
stato possibile riscrivere nulla, la pagina dell'applicazione nomina le voci: ripristina
il backup fatto prima di questo ripristino per riaverle. Mentre è in corso, OpsTend non
salva nulla in OpenBao e lo dice a chi ci prova; ciò che un altro programma vi salva in
quel momento può andare perso.

Questi sono i backup delle tue applicazioni. Lo stato di OpsTend stesso ha [copie
proprie](ripristino-dopo-disastro.md); con uno storage fuori dalla flotta configurato, la
sua copia più recente – cifrata per il codice di ripristino – va anch'essa lì, con
l'etichetta `opstend-state`.

## Fuori dalla flotta

Anche il Directory che OpsTend esegue nella propria VM va nelle posizioni di storage: il
backup notturno dei dati e la copia settimanale del suo stato completo (con le chiavi
dell'autorità di certificazione; per farla si ferma per poco). Per tornare: prima **Cosa c'è
→ Recupera**, poi esegui il Directory nella propria VM da quella copia, con lo stesso nome e
lo stesso indirizzo. OpsTend non fa il backup di un Directory che non gestisce.
Il [Directory nella propria VM](../managed-directory.md#the-whole-state) (in inglese).

I backup sulle tue macchine non servono quando vanno tutte perse, bruciano o vengono
rubate. In **Impostazioni → Storage** tieni un elenco di **posizioni di storage**, e il
backup più recente di ogni applicazione viene copiato in ciascuna delle posizioni che
scegli come **destinazioni di backup**, con [restic](https://restic.net):

- **Cifrato prima di partire.** La prima posizione riceve una password del repository
  creata da OpsTend e mostrata una volta; conservala con il tuo [codice di
  ripristino](ripristino-dopo-disastro.md). Tutte le posizioni condividono questa
  password, quindi ne basta una accanto al codice di ripristino. Con essa restic legge le
  copie anche senza OpsTend. OpsTend la tiene con i propri dati di accesso, per poter
  ripristinare da lì anche OpenBao. Una posizione che contiene già un repository chiede
  invece la password di quel repository.
- **Viene inviato solo ciò che è nuovo**, e i dati identici vengono salvati una volta
  sola.
- **Sei tipi di posizione:**
  - **S3**: AWS e servizi compatibili come Garage; indica una regione solo se il tuo
    fornitore la chiede.
  - **SFTP**: inserisci la chiave host del server (`/etc/ssh/ssh_host_ed25519_key.pub`
    sul server); OpsTend si collega solo a un server con esattamente quella chiave.
  - **WebDAV**: un server come Nextcloud o ownCloud; usa una password per app se il
    server ne offre una. Senza https il modulo avverte che la password viaggia in chiaro.
  - **rclone**: incolla un remote come lo stampa `rclone config show`, per ogni cloud che
    rclone raggiunge. Le opzioni che avviano programmi o leggono file della macchina, e i
    tipi che portano al disco della macchina (`local`, `alias`, `union` e simili), sono
    rifiutati; il messaggio nomina la chiave o il tipo.
  - **Internxt**: l'indirizzo e-mail dell'account, la sua password e una cartella. Se
    l'account usa l'accesso a due fattori, OpsTend chiede un codice una volta. Serve un
    piano Internxt che consenta rclone. **Internxt è costruito e provato con test
    unitari, ma non è ancora stato provato con un account reale.** Internxt rilascia un
    nuovo token a ogni chiamata; OpsTend esegue quindi una sola operazione alla volta su
    una tale posizione e tiene il token più recente. Se va perso, si ricollega da solo, o
    chiede il codice a due fattori in **Accedi di nuovo** mentre le altre destinazioni
    proseguono.
    Un'altra via è il server WebDAV di Internxt, un'applicazione del catalogo («Internxt
    WebDAV»): aggiungila, poi inseriscila come posizione **WebDAV** con la porta e
    l'indirizzo che dà la sua azione «Mostra i dati di connessione», e il nome utente e la
    password dalla sua pagina sotto «Segreti generati» (pulsante «Mostra»; la
    visualizzazione è registrata nel registro di audit). Tutte le copie passano allora
    dalla macchina che la esegue, e l'immagine mette la password Internxt su una riga di
    comando nel proprio container. La via diretta qui sopra resta quella consigliata.
  - **Server REST**: un server REST di restic (`rest-server`) raggiunto in https, con
    utente e password, e il certificato del server se non proviene da un'autorità nota. Il
    più sicuro è `--append-only` sul server: allora nessuno che si impadronisce di una
    macchina può eliminare le copie più vecchie.
- **Provata prima di essere tenuta.** Aggiungendo o modificando una posizione, la si prova
  da ognuna delle tue macchine che possono copiare, e la si tiene se almeno una la
  raggiunge. L'elenco mostra per posizione se è stata raggiunta, quante macchine la
  raggiungono, quando è stata provata l'ultima volta e, dove lo storage può dirlo, lo
  spazio libero. **Prova ora** ripete la prova; ogni posizione viene provata anche una
  volta al giorno. Un backup viene conservato su una macchina che raggiunge tutte le
  destinazioni dell'applicazione, dove ce n'è una.
- **Destinazioni di backup, ciascuna con la propria conservazione.** Le destinazioni di
  backup sono un elenco ordinato; ognuna tiene il proprio numero di copie giornaliere,
  settimanali e mensili (7, 4, 6 per impostazione predefinita), indipendentemente da ciò
  che resta sulle tue macchine; le due più recenti restano sempre. Una destinazione
  ferma non trattiene le altre e viene ritentata dopo sei ore. Una posizione che rifiuta
  l'eliminazione (**Questo storage rifiuta l'eliminazione**, per un server in sola
  aggiunta o una chiave che non può eliminare) non viene mai sfoltita da OpsTend; è il
  server a decidere per quanto restano le copie. Una posizione che è una destinazione di
  backup si può rimuovere solo dopo averla tolta dalle regole.
- **Per applicazione:** nella pagina dell'applicazione, sotto **Backup**, **Copie fuori
  dalla flotta** è *verso tutte le destinazioni di backup*, *nessuna* o *solo verso lo
  storage scelto*.
- **Quali macchine:** solo le tue copiano i backup fuori. Una [macchina
  gestita](sicurezza.md#che-cosa-conserva-una-macchina-gestita) non riceve mai le
  credenziali dello storage, quindi i backup vengono conservati sulle tue macchine
  finché è configurato uno storage esterno.
- **Avvisi:** la pagina lo dice quando le copie verso una destinazione non funzionano da
  un giorno, e quando è libero meno di un decimo di una posizione.
- **Prima di questa pagina:** una flotta con una destinazione S3 o SFTP la tiene da sola
  come prima posizione e prima destinazione di backup; nulla viene ricopiato.
  `/api/offsite` risponde come prima per quella destinazione.

Ogni copia è un'operazione come le altre, gira da sola secondo la regola *backup*, e una
copia fallita viene mostrata in **Operatività**. Anche lo stato di OpsTend va a ogni
destinazione di backup.

**Riportare indietro i dati:** **Impostazioni → Storage → Cosa c'è**: scegli la posizione,
poi **Consulta** elenca ogni copia, anche quelle che OpsTend non elenca più. **Recupera**
ne mette una su una delle tue macchine; poi **Ripristina** nella pagina
dell'applicazione. Se un'applicazione non c'è più, installala di nuovo prima. Una copia
riportata è un backup a sé (*Riportato dall'esterno*), accanto al backup da cui è stata
fatta se questo è ancora conservato, che resta com'è. Su una macchina nuova senza OpsTend,
il [ripristino dopo un disastro](ripristino-dopo-disastro.md) legge ogni tipo di
posizione.

**Configurazione più sicura:** dai a OpsTend una chiave che può scrivere ma non
eliminare, e attiva l'object lock per il bucket (oppure fai girare il server REST in sola
aggiunta). Allora nemmeno chi si impadronisce di una delle tue macchine può distruggere le
copie più vecchie. Lo sfoltimento allora fallisce (e lo dice nel log), a meno che tu non
segni la posizione come rifiutante l'eliminazione; lascia invece che sia lo storage a far
scadere gli oggetti vecchi.

### Una copia danneggiata

OpsTend controlla il repository di una posizione di archiviazione dopo ogni copia che vi
invia, anche uno da cui non può eliminare: la struttura e la presenza dei dati, senza
rileggerli. Quando questo controllo, o la rilettura di una copia, trova un danno, ogni
copia lì dice che cosa significa per lei, nella pagina dell'applicazione e in
**Impostazioni → Archiviazione**:

- *Interessata dal danno in quella posizione*: contiene dati persi o sbagliati. Un backup
  interessato già all'invio è segnalato come fallito.
- *Non toccata dal danno trovato (non riletta)*: nulla del danno trovato ne fa parte. Solo
  il suo controllo dice se tutti i suoi dati si rileggono.
- *Riletta e intera, anche se l'archiviazione lì è danneggiata*: ogni suo file è stato
  ripristinato e controllato. La rilettura di una copia in un repository danneggiato la legge
  per intero; nel frattempo richiede sulla macchina spazio libero pari alla sua dimensione.
- *Estensione del danno sconosciuta*: il danno non permette a restic di dire quali copie
  colpisce.

Una notifica nomina le applicazioni, e le pagine di ripristino non contano una copia
interessata né una di estensione sconosciuta. Le altre posizioni non sono interessate.

1. **La via semplice:** in **Impostazioni → Archiviazione** premi **Inizia una nuova
   cartella** su quella posizione e approva il lavoro. OpsTend crea nella cartella
   danneggiata una cartella che prende il nome dal giorno, la mette al suo posto tra le
   destinazioni dei backup, vi copia subito il proprio stato e invia di nuovo il backup più
   recente di ogni applicazione. Il lavoro indica all'incirca quanto è; finché non rimuovi
   la vecchia posizione, entrambe occupano spazio presso il fornitore. La vecchia posizione
   non riceve più copie né promemoria; quello che c'è si può ancora recuperare.
   Rimuovendola è indicato quali copie esistono solo lì. La nuova cartella si trova
   dentro quella vecchia: non cancellare mai presso il fornitore tutta la vecchia cartella,
   altrimenti si perdono anche le nuove copie. Il lavoro e la rimozione indicano la nuova
   cartella. Per
   Internxt, o se il fornitore non permette un'altra cartella, aggiungi tu una nuova
   posizione e rendila la destinazione dei backup.
2. **Solo se ti serve una copia più vecchia che non esiste altrove,** ripara il repository
   danneggiato con restic e la password del repository. Il primo comando nomina i file
   danneggiati (usa l'ID completo che mostra):

   ```sh
   restic -r <repository> check --read-data
   restic -r <repository> repair packs <pack-id>
   restic -r <repository> repair snapshots --forget
   ```

   A una copia riparata **manca** ciò che era danneggiato. Per le copie inviate da questa
   versione di OpsTend la rilettura se ne accorge e lo dice; per quelle più vecchie non può:
   dopo il ripristino controlla che l'applicazione abbia tutti i dati. Quando
   il repository supera di nuovo il controllo, le vecchie copie vengono di nuovo rimosse
   come sempre, anche quelle più vecchie ancora complete. Copiale prima altrove se ti
   servono.

## Dove si trovano i file

Sull'host che li conserva, sotto `/var/lib/opstend-backups/<application>/`, leggibile solo
da root:

- `.repository/` - il repository restic con tutti i backup dell'applicazione.
- `.current/` - il backup più recente come file normali, una cartella per volume di dati.
  Il backup successivo invia solo ciò che è cambiato da allora, e il più recente viene
  ripristinato e testato da qui senza estrarlo.
- `<backup>/` - un backup più vecchio, estratto dal repository mentre viene ripristinato,
  testato o copiato fuori dalla flotta, e rimosso dopo. Anche i backup fatti da OpsTend 1.0
  e le copie riportate dall'esterno sono cartelle così, ognuna una copia completa; vengono
  ripristinate così come sono e spariscono quando vengono eliminate o sono più vecchie di
  ciò che si conserva.

I file portano gli ID utente dell'interno del container, quindi un backup si può
ripristinare su qualsiasi host. L'host dell'applicazione conserva, sotto `.sent/`, l'elenco
dei file (nomi, dimensioni, orari; nessun contenuto) che ha inviato per ultimo, per sapere
cosa è cambiato al backup successivo.

## Applicazioni in container Proxmox

I dati di un container Proxmox si possono leggere solo mentre è fermo. Una simile
applicazione **resta quindi ferma per tutta la copia** di un backup o di un cambio di
ambiente di esecuzione; l'anteprima dice per quanto tempo circa. Il suo primo backup
automatico aspetta la notte. Se la copia si interrompe, l'applicazione viene riavviata.

Un aggiornamento viene prima provato su una copia, e il test di ripristino funziona, in una **sandbox isolata**: i container di prova non hanno scheda di rete. LXC dà a ciascuno una rete vuota propria e un cavo verso uno spazio dei nomi di rete creato per quella prova, che contiene un bridge e nient'altro: nessuna interfaccia del server, nessuna rotta, nessun inoltro. Si raggiungono quindi tra loro e nient'altro, anche se il firewall di Proxmox è spento. Questo viene controllato prima e dopo ogni avvio; dove non si può dimostrare, non parte nulla. Un container di prova riceve un proprio intervallo di ID, numero e indirizzo, i limiti di memoria, CPU e processi dell'applicazione, e non compare mai in elenchi o backup. Su un server gira una sola prova alla volta, e nessuna se lascerebbe il server a corto di memoria o disco.

Una tale copia **non raggiunge internet**, qualunque cosa l'applicazione possa fare:

- Un'applicazione senza uscita viene provata come le altre: se la copia fallisce, l'aggiornamento si ferma e il test di ripristino conta. L'offerta propone poi di aggiornare **senza prova**: non si crea nessuna copia, ed è detto chiaramente.
- Un'applicazione che ha bisogno di internet può fallire solo per questo. Un tale fallimento non è un verdetto: la modifica prosegue e il lavoro dice che la prova è avvenuta senza accesso a internet. Per essa non viene proposto da solo alcun test di ripristino.
- Se non si può creare nessuna copia (poco spazio, un server con un OpsTend più vecchio), il lavoro dice perché.

Per questo una modifica a un'applicazione in un container Proxmox aspetta ancora una persona, che la approva sapendo che prosegue senza prova dove non è possibile. Il backup fatto subito prima resta la via per tornare indietro.

## Limiti di oggi

- Il backup più recente è conservato anche come file normali (`.current/`): chi ha root
  sull'host che lo conserva può leggerlo, e occupa la sua dimensione una seconda volta
  accanto al repository. I backup più vecchi lì sono cifrati; le copie fuori dalla flotta
  sono cifrate.
- Ripristinare o testare un backup più vecchio lo estrae prima sull'host che lo conserva,
  il che richiede per quel tempo la sua dimensione in spazio libero. OpsTend non controlla
  lo spazio libero prima di iniziare; un backup o un ripristino che lo esaurisce fallisce,
  e un backup fallito viene rimosso.
- Con un solo host i backup restano su quell'host e non sopravvivono alla sua perdita, a
  meno che non vengano copiati fuori.
- Sono coperti solo i volumi di dati che l'adattatore marca. Le macchine virtuali e i
  container che gestisci in Proxmox hanno lì il loro job di backup.
- Quando un host si guasta, le applicazioni possono [partire
  altrove](../resilience.md) da questi backup.
