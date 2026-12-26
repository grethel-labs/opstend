# Ripristino dopo un disastro

[English](../disaster-recovery.md) · [Deutsch](../de/wiederherstellung.md) · [Français](../fr/reprise-apres-sinistre.md) · **Italiano** · [Español](../es/recuperacion-ante-desastres.md)

OpsTend gira sulle macchine di cui si occupa, quindi deve sopravvivere alla perdita di
alcune di esse. Questa pagina dice cosa configurare una volta e cosa fare quando qualcosa
non c'è più.

## Configurarlo una volta

Apri **Impostazioni → Backup di OpsTend** e scegli **Crea codice di ripristino**.

- Il codice viene mostrato **una sola volta**. OpsTend non lo conserva. Mettilo nel tuo
  gestore di password o scrivilo, e conservalo **fuori dalla flotta**.
- Da quel momento il nodo che guida salva da solo lo stato di OpsTend: al più dieci
  minuti dopo una modifica, e almeno una volta al giorno.
- Ogni nodo conserva le copie più recenti, anche le macchine in altre sedi, in
  `/var/lib/opstend/recovery/`. Non possono leggerle.

Finché non c'è un codice, la pagina iniziale te lo ricorda.

Quando tutte le macchine possono andare perse insieme – tutte in una stessa casa –,
conserva una copia anche altrove. Con uno [storage fuori dalla
flotta](backup.md#fuori-dalla-flotta) configurato, la copia più recente va lì da sola
insieme ai backup delle tue applicazioni (la pagina mostra quando è partita l'ultima
volta). Senza, scarica ogni tanto la copia più recente da quella pagina e conservala
con il codice.

### Che cosa contiene una copia

| Contenuto | Non contenuto |
| --- | --- |
| Account, secondi fattori, chiavi dei token API | I dati delle tue applicazioni (vedi [backup](backup.md)) |
| Impostazioni, regole, integrazioni, notifiche | Misure e inventario più vecchi della copia (vengono riletti) |
| Applicazioni e i loro adattatori, registro dei backup | Ciò che è stato deciso dopo la copia |
| Il registro di controllo di ogni controller, con la sua catena di verifica | Le voci fatte dopo la copia |
| I dati di accesso propri di OpsTend (tra cui l'accesso a OpenBao e allo spazio fuori dalla flotta), la chiave che li apre, l'autorità di certificazione del cluster | I segreti di applicazioni e servizi: li tiene OpenBao, salvato come un'applicazione |

Chi apre una copia controlla la flotta. Per questo viene salvata solo cifrata: una nuova
coppia di chiavi per ogni codice di ripristino (X25519), AES-256-GCM per il contenuto.
Il cluster possiede solo la metà pubblica, quindi può scrivere copie che nessuno può
aprire senza il codice, nemmeno un nodo violato.

Una copia contiene ogni chiave dei dati in uso quando è stata creata. Dopo aver
[sostituito la chiave dei dati](sicurezza.md#sostituire-la-chiave-dei-dati) viene subito
creata una nuova copia. Le copie più vecchie si aprono ancora con lo stesso codice di
ripristino e contengono ciò che era salvato allora.

### Il registro di controllo

Ogni controller scrive il proprio registro. Il nodo principale li prende tutti nella copia. Un
registro che non riesce ad avere (il controller non risponde o ha una versione precedente)
viene indicato nell'app web, sotto il backup proprio di OpsTend, e la copia viene fatta senza.
Di un registro oltre 50 MB (prima della compressione) si tiene la parte più recente, e l'app
web lo dice.

Un ripristino restituisce al controller ripristinato il suo registro: la voce successiva,
`cluster.restore`, continua la catena della copia e dice dove finiva. Il registro
dell'installazione nuova viene rinominato `audit-before-restore-<time>.db`, non cancellato. I
registri degli altri controller stanno nella cartella `audit-restored` della directory dei
dati, leggibile solo da root e dal servizio. Una catena che non torna viene ripristinata così
com'è e segnalata; non ferma il ripristino.

OpsTend non toglie alcuna voce, a meno che tu scelga un percorso di archiviazione per gli anni
conclusi (sotto). Lo segnala nella pagina iniziale quando un registro supera 500 MB o quando
accanto il disco ha poco spazio.

### Anni conclusi, in un percorso di archiviazione

In **Impostazioni → Backup di OpsTend → Registro di controllo** scegli uno dei tuoi
[percorsi di archiviazione](backup.md) o nessuno (predefinito). La scelta è un'attività che una
persona approva. Da allora, quando un controller ha voci di un anno concluso, OpsTend propone
l'attività **Sposta le vecchie voci del registro**; l'impostazione di automazione dei backup
dice se ti aspetta.

Ogni controller fa tutto per il proprio registro: scrive un file per l'anno, lo copia nel
percorso, lo rilegge da lì, ne controlla la catena e solo allora toglie quelle voci, in un solo
passo insieme a una voce `audit.archived` nel proprio registro. Nessun nodo può far togliere
qualcosa a un altro. Se qualcosa fallisce, tutto resta e l'esecuzione successiva è sicura. Le
voci dell'anno in corso non vengono mai spostate. Un controller con un OpsTend più vecchio, non
raggiungibile o che non riceve le credenziali dell'archiviazione tiene il suo registro, e
l'attività dice quale e perché, e la voce del passo nel registro dice `partial`. Se nessun controller ha potuto spostare nulla, l'attività fallisce. I registri finiti in `audit-restored` dopo un ripristino non vengono
spostati.

La pagina del registro e la cronologia di un'attività dicono fino a quale anno le voci sono
state spostate e dove. Disattivare o cambiare la scelta non riporta nulla e non cancella nulla.
Se rimuovi il percorso, la pagina iniziale dice che lì ci sono ancora file. Ripristinare una
copia fatta prima che un anno fosse spostato riporta quelle voci; l'esecuzione successiva trova
lo stesso file nell'archiviazione, lo legge e toglie di nuovo solo le voci. Le versioni di
OpsTend precedenti a quella che ha messo il registro nella copia non possono controllare la
catena di un registro accorciato.

### Leggere un file senza OpsTend

Il percorso è un normale repository [restic](https://restic.net). Con il suo indirizzo e la sua
password (mostrata quando hai aggiunto il percorso):

```sh
restic -r <repository> snapshots --tag opstend-audit
restic -r <repository> restore <snapshot> --target audit
```

Un file si chiama `opstend-audit-<node>-<year>-<end>.jsonl.gz`: gzip, un oggetto JSON per riga.
La prima riga dice di quale nodo e anno si tratta, a che cosa segue la prima voce (`follows`) e
l'hash dell'ultima (`ends`). `follows` di un anno è `ends` dell'anno prima; la voce più vecchia
rimasta sul controller segue a `ends` del file più recente. Per controllare un file:

```python
import gzip, hashlib, json, sys

lines = [json.loads(line) for line in gzip.open(sys.argv[1], "rt")]
head, entries = lines[0], lines[1:]
prev = head["follows"]
for e in entries:
    fields = ("at", "actor", "action", "target", "job_id", "outcome", "detail")
    body = json.dumps({k: e[k] for k in fields}, sort_keys=True, separators=(",", ":"))
    assert e["prev"] == prev and e["hash"] == hashlib.sha256(f"{prev}\n{body}".encode()).hexdigest()
    prev = e["hash"]
assert len(entries) == head["entries"] and prev == head["ends"]
print("the chain holds:", len(entries), "entries")
```

## Resta un controller

Con tre controller OpsTend continua a funzionare quando se ne perde uno. Quando due non ci
sono più, l'ultimo non può decidere da solo: non si può modificare nulla, e l'app lo dice.

Con due nodi entrambi sono controller, ma quello entrato per ultimo ha **mezzo voto**. Se
si perde, il più vecchio continua da solo. Se si perde il più vecchio, il nuovo non prende
il comando da sé: aspetta che il vecchio torni, o che tu confermi con il comando qui sotto
che può continuare da solo. **Cluster e ruoli** mostra per ogni nodo che cosa succede se
si guasta.

Se gli altri tornano, aspettali; non c'è niente da fare. Se sono **persi per sempre**,
esegui questo sul controller che gira ancora:

```sh
sudo systemctl stop opstend
sudo opstend recovery quorum
sudo systemctl start opstend
```

- Conserva tutto ciò di cui questo nodo era a conoscenza, comprese le operazioni che
  attendono il loro momento. Le operazioni in corso vengono segnate come fallite.
- Le modifiche che solo i controller persi avevano accettato vanno perse.
- Rifiuta finché un altro controller risponde ancora.
- Rifiuta anche quando questo nodo non possiede la chiave di alcuni segreti salvati. Può
  succedere solo a un controller che era assente mentre la [chiave dei dati veniva
  sostituita](sicurezza.md#sostituire-la-chiave-dei-dati). Eseguilo su un altro controller
  sopravvissuto, oppure ripristina da una copia.
- Una volta di nuovo al comando, OpsTend rende di nuovo votanti gli altri, se tornano.

Se sono sparite anche le macchine che conservavano i backup delle applicazioni, le copie
[fuori dalla flotta](backup.md#fuori-dalla-flotta) riportano indietro i dati.

## Non resta nessun controller

Servono una copia e il codice di ripristino. Installa OpsTend su una macchina nuova come
al solito e **non configurarlo** come un nuovo OpsTend. Poi scegli una di queste strade.

### Dall'archivio fuori dalla flotta, nell'app

Con un [archivio fuori dalla flotta](backup.md#fuori-dalla-flotta) configurato, la copia
più recente è lì. Serve ciò che hai inserito in **Impostazioni → Storage** per una delle
posizioni: S3 (indirizzo del server, bucket, cartella, chiave di accesso e chiave
segreta), SFTP (server, porta, utente, cartella, chiave dell'host e chiave privata),
WebDAV (indirizzo, tipo di server, utente, cartella, password), Internxt (indirizzo
e-mail dell'account, password, cartella), rclone (il remote che hai incollato) o un server
REST (indirizzo, cartella, utente e password, il certificato del server se non proviene da
un'autorità nota). Serve anche la password del repository che OpsTend ha mostrato allora e
il codice di ripristino. Internxt è costruito e provato con test unitari, ma non è ancora
stato provato con un account reale.

1. Apri il link stampato dall'installatore. Nella prima schermata scegli **Ripristina il
   mio OpsTend**.
2. Inserisci l'archivio e la password del repository, poi **Cerca copie**. OpsTend elenca
   le copie presenti con data e dimensione; è scelta la più recente.
3. Inserisci il codice di ripristino. Per prendere il posto di un certo controller perso,
   apri **Prendere il posto di un altro controller perso** e inserisci il suo nome; vuoto
   significa il primo controller della copia. Scegli **Ripristina**.
4. La macchina si riavvia con lo stato ripristinato. Accedi con il tuo account come prima.

Il codice di configurazione protegge questa schermata come ogni altro primo passo. I dati
dell'archivio, la sua password e il codice di ripristino servono solo per questo
ripristino: OpsTend non li conserva, non li registra e non li mostra. La copia viene
controllata come un file dato a `opstend recovery restore`: la sua dimensione è limitata
e deve aprirsi con il codice di ripristino. Fino ad allora sulla macchina non cambia
nulla.

### Dall'archivio fuori dalla flotta, dalla riga di comando

Senza browser, `opstend recovery fetch` elenca le copie presenti e ne salva una (la più
recente, o quella indicata con `--copy`). Usa il restic che OpsTend installa, e per i
tipi basati su rclone il rclone fissato che OpsTend installa. La password del repository
viene da `--password-file` o `RESTIC_PASSWORD`, le chiavi S3 da `AWS_ACCESS_KEY_ID` e
`AWS_SECRET_ACCESS_KEY`, la password di un server WebDAV o REST da `--login-file` o
`OPSTEND_STORAGE_LOGIN`, la password di Internxt da `OPSTEND_STORAGE_LOGIN` e il suo codice
a due fattori (solo se richiesto) da `OPSTEND_STORAGE_CODE`; ciò che manca, lo chiede.

```sh
# S3
sudo opstend recovery fetch --s3 https://s3.example.com/bucket/folder --list
sudo opstend recovery fetch --s3 https://s3.example.com/bucket/folder
# SFTP
sudo opstend recovery fetch --sftp backup@storage.example.com:/srv/opstend \
  --host-key "ssh-ed25519 AAAA…" --ssh-key-file /root/storage-key
# WebDAV (--vendor nextcloud, owncloud … if it is one of those)
sudo opstend recovery fetch --webdav https://cloud.example.com/remote.php/dav/files/me \
  --user me --path opstend
# rclone: a file with the remote, as `rclone config show` prints it
sudo opstend recovery fetch --rclone-config /root/remote.conf --path opstend
# Internxt
sudo opstend recovery fetch --internxt me@example.com --path opstend
# restic REST server (--cacert for a certificate that is not from a known authority)
sudo opstend recovery fetch --rest https://nas.example.com:8000 --user me --path opstend
```

Salva `opstend-state-….opr` nella cartella corrente (`--to` ne indica un'altra, creata
se non c'è) e non sovrascrive mai un file; se la stessa copia c'è già, lo dice. Poi
ripristinalo come sotto.

### Da un file

Prendi il file `.opr` più recente dalla cartella `recovery` di un nodo sopravvissuto,
quello che hai scaricato, o quello che `opstend recovery fetch` ha salvato.

1. Vedere cos'è la copia, senza codice: `opstend recovery show opstend-state-….opr`
2. Ripristinala. Indica uno dei controller persi; la nuova macchina prende il suo posto,
   così le macchine sopravvissute la riconoscono:

   ```sh
   sudo systemctl stop opstend
   sudo opstend recovery restore opstend-state-….opr --as <name of a lost controller>
   sudo systemctl start opstend
   ```

   Chiede il codice di ripristino. `--code-file` lo legge invece da un file.
3. Accedi con il tuo account come prima.

### Due macchine non sono mai lo stesso controller

Due macchine con il nome di uno stesso controller rivendicherebbero entrambe il suo voto.
Prima di scrivere qualsiasi cosa, il ripristino controlla se un'altra macchina è già il
controller che hai indicato. Per farlo usa i certificati del cluster contenuti nella
copia: contano solo le macchine di questo cluster.

**Finché il cluster funziona, non si ripristina nulla.** Per prima cosa il ripristino
interpella gli altri nodi della copia, prima i suoi controller. Se uno di essi segue un
leader seguito da una maggioranza, si ferma: *«Il cluster funziona ancora: a lo guida con
2 controller su 3. Non ripristinare da una copia: annullerebbe ciò che il cluster ha
deciso da quando la copia è stata creata. Per sostituire b, apri Cluster e ruoli, scegli
Rimuovi accanto ad esso e approva, poi aggiungi la nuova macchina con Collega un nodo.»*
Una copia avvierebbe una nuova storia e butterebbe via ciò che è stato deciso nel
frattempo. Sostituisci invece il controller nel cluster in funzione: apri **Cluster e
ruoli**, scegli **Rimuovi** accanto al controller perso, poi **Crea anteprima** e
**Approva ed esegui**. Aggiungi la nuova macchina con **Collega un nodo**; OpsTend le dà
il voto da solo. Questo viene prima di tutto, anche quando il vecchio controller funziona
ancora.

Quando il cluster non funziona, il ripristino cerca il controller da sé:

1. **Il suo ultimo indirizzo.** Se il controller risponde ancora lì con il proprio
   certificato, il ripristino si ferma: *«b risponde ancora a 192.0.2.12 come questo
   controller. Ripristinalo solo quando quella macchina è spenta per sempre: ferma
   OpsTend lì o spegnila, poi riprova.»* Ogni indirizzo ha tre secondi; un indirizzo che
   non risponde, o a cui risponde qualcos'altro, può essere sostituito.
2. **Gli altri nodi della copia.** Prima i suoi controller, poi fino a 32 altri nodi
   che conosce, prima quelli visti per ultimi. Una copia creata subito dopo un
   ripristino o `recovery quorum` indica solo questo controller, mentre gli altri
   potrebbero già far funzionare di nuovo il cluster. Ognuno dei nodi che rispondono
   entro cinque secondi dice ciò che sa:
   - ha avuto notizie di quel controller negli ultimi 90 secondi: un'altra macchina
     funziona ancora come lui. Spegni quella macchina, attendi due minuti e riprova.
   - una macchina è stata ripristinata come lui, o è entrata nel cluster come lui, **dopo
     che la copia è stata creata**: ora il controller è quella macchina. Se non c'è più,
     ripristina da una copia più recente; il nodo che ha risposto le conserva in
     `/var/lib/opstend/recovery/`. Per questo il cluster registra nel suo stato ogni
     ripristino e ogni ingresso.

Quando ha potuto controllare tutto, dice con chi: *«Verificato con a, c: nessun'altra
macchina è b.»* Quando non ha potuto chiedere a nessuno - il vecchio indirizzo e gli altri
nodi tacciono, come dopo un vero disastro -, il ripristino prosegue e dice che non ha
potuto controllare. Allora sta a te fare in modo che la vecchia macchina resti spenta.

Non esiste un'opzione per ripristinare nonostante un rifiuto. Ogni rifiuto si basa su ciò
che una macchina del cluster ha detto, e ognuno ha una via d'uscita che non ne ha
bisogno: sostituire il controller nel cluster che funziona, spegnere l'altra macchina,
oppure usare una copia più recente. Andare oltre
creerebbe soltanto due macchine con un'unica identità. Lo stesso controllo avviene
nella prima schermata di una nuova installazione (**Ripristina il mio OpsTend**); lì un
rifiuto compare nella tua lingua.

Cosa aspettarsi:

- Le macchine sopravvissute si ricollegano da sole. La VPN di OpsTend torna sulla nuova
  macchina con le stesse chiavi e lo stesso indirizzo. Se il tuo router inoltra la porta
  della VPN a un indirizzo fisso, puntala sulla nuova macchina, oppure dai alla nuova
  macchina il vecchio indirizzo.
- Le operazioni pianificate vengono **annullate**: potrebbero essere state eseguite dopo
  la copia.
- Le applicazioni che erano sulla macchina persa vengono mostrate come guaste. **OpsTend
  non le avvia con dati vuoti.** Ripristina ciascuna da un backup su una macchina
  sopravvissuta (apri l'applicazione, **Backup**). Quelle sulla macchina che la nuova ha
  sostituito dicono che i loro dati non sono più sul loro host: riporta indietro la loro
  copia più recente da fuori della flotta (**Impostazioni → Storage**) se nessuna
  macchina ne ha conservata una, poi ripristinala. Provato il 2 dicembre 2026: un'intera
  sede persa, OpsTend e un'applicazione ripristinati su una macchina nuova dalle copie
  esterne.
- I backup fatti dopo la copia non sono elencati. La copia è al più dieci minuti più
  vecchia dell'ultima modifica, se il salvataggio ha funzionato.

## Che cosa un ripristino non può riportare

Una copia è un'immagine di un momento. Ripristinare da essa riporta quel momento, non la
flotta com'era quando il sito è andato perso. Provato dal vivo il 13 dicembre 2026 (un
intero sito distrutto, ripristino su macchine nuove solo dall'archivio esterno):

| Perso per scelta | Perché, e che cosa fare |
| --- | --- |
| Tutto ciò che è stato deciso dopo la copia più recente: al massimo dieci minuti di modifiche sulle macchine, e tanto quanto il tempo dalla copia più recente arrivata all'archivio esterno | OpsTend invia da sé ogni nuova copia del proprio stato all'esterno, senza aspettare il prossimo backup di un'applicazione. Guarda l'età mostrata in **Impostazioni → Fuori sede**. |
| **Revoche dopo la copia**: un token API, un account, un secondo fattore o una macchina revocati o rimossi da allora funzionano o compaiono di nuovo. I token e gli account creati da allora non ci sono più | Dopo un ripristino, OpsTend lo dice sulla pagina iniziale per due settimane. Controlla Account, Token API e Cluster e ruoli e rimuovi di nuovo ciò che deve restare fuori. Sostituisci la [chiave dei dati](sicurezza.md#sostituire-la-chiave-dei-dati) se una macchina è stata rimossa perché non ci si poteva fidare. |
| I dati delle applicazioni create dopo il loro ultimo backup (tra cui i segreti di OpenBao) | I backup girano ogni giorno. Un ingresso pubblico viene salvato di nuovo appena un nome nuovo è andato online, perché i suoi certificati non vadano persi. |
| I tuoi record DNS e l'inoltro delle porte sul router per l'ingresso pubblico | Non sono in OpsTend. Punta i nomi alla macchina d'ingresso sostitutiva (o dalle il vecchio indirizzo). Finché il nome non risponde lì, OpsTend rifiuta di servirlo di nuovo e dice quale record manca. |
| I lavori pianificati o in corso | Vengono annullati o segnati come falliti: potrebbero essere stati eseguiti da allora. |

Le applicazioni non vengono mai avviate con dati vuoti. OpenBao, un'applicazione che
conteneva dati e un ingresso pubblico il cui backup manca restano ferme e dicono perché;
ripristina ciascuna dalla copia esterna (**Impostazioni → Fuori sede**, poi
**Ripristina**).

## Perché i controller che tornano non possono prendere il comando

I controller dati per persi non lo sanno. Due di loro insieme sarebbero ancora una
maggioranza del *vecchio* cluster. Per questo ogni ripristino inizia una nuova
**storia**, un numero che ogni messaggio tra i nodi porta con sé:

- i messaggi di una storia più vecchia vengono rifiutati;
- un nodo che viene a sapere di una storia più recente smette subito di votare e adotta
  quella storia, con tutti i suoi dati, appena il suo leader lo raggiunge;
- di due ripristini, conta il più recente.

Un caso che nessun software può impedire: se i vecchi controller tornati si raggiungono
tra loro ma **non** quello ripristinato, lavorano come il vecchio cluster finché non lo
raggiungono. Ciò che decidono in quel tempo viene scartato. Usa `recovery quorum` solo
quando gli altri sono davvero persi, oppure spegnili.

## Esercitarsi

Un backup vale quanto l'ultima volta che ha funzionato.
`opstend recovery show FILE --open` chiede il codice e verifica che la copia si apra. Non
cambia nulla.

Entrambe le vie sono state provate su macchine virtuali del lab il 30 novembre 2026: due
controller su tre spenti e recuperati, poi riaccesi; e tutti e tre i controller persi,
ripristinati su una nuova macchina da una copia conservata da una macchina in un'altra
sede, con i dati delle applicazioni riportati dai backup.
