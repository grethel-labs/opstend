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
| Segreti salvati, la chiave che li apre, l'autorità di certificazione del cluster | |

Chi apre una copia controlla la flotta. Per questo viene salvata solo cifrata: una nuova
coppia di chiavi per ogni codice di ripristino (X25519), AES-256-GCM per il contenuto.
Il cluster possiede solo la metà pubblica, quindi può scrivere copie che nessuno può
aprire senza il codice, nemmeno un nodo violato.

Una copia contiene ogni chiave dei dati in uso quando è stata creata. Dopo aver
[sostituito la chiave dei dati](sicurezza.md#sostituire-la-chiave-dei-dati) viene subito
creata una nuova copia. Le copie più vecchie si aprono ancora con lo stesso codice di
ripristino e contengono ciò che era salvato allora.

## Resta un controller

Con tre controller OpsTend continua a funzionare quando se ne perde uno. Quando due non ci
sono più, l'ultimo non può decidere da solo: non si può modificare nulla, e l'app lo dice.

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

Ti servono una copia e il codice di ripristino. Prendi il file `.opr` più recente dalla
cartella `recovery` di un qualsiasi nodo sopravvissuto, usa quello che hai scaricato,
oppure recuperalo dallo storage fuori dalla flotta con [restic](https://restic.net)
(`apt install restic`, o il pacchetto della tua distribuzione) – la password del
repository è quella che OpsTend ha mostrato durante la configurazione:

```sh
# S3: also AWS_ACCESS_KEY_ID and AWS_SECRET_ACCESS_KEY; SFTP: -r sftp:user@host:/path
export RESTIC_REPOSITORY=s3:https://s3.example.com/bucket/prefix RESTIC_PASSWORD=…
restic restore latest --tag opstend-state --target /root/opstend-copy
find /root/opstend-copy -name 'opstend-state-*.opr'
```

1. Installa OpsTend su una macchina nuova come al solito. **Non configurarlo** nel
   browser.
2. Guarda che cos'è la copia, senza codice: `opstend recovery show opstend-state-….opr`
3. Ripristinala. Indica uno dei controller persi; la nuova macchina prende il suo posto,
   così le macchine sopravvissute la riconoscono:

   ```sh
   sudo systemctl stop opstend
   sudo opstend recovery restore opstend-state-….opr --as <name of a lost controller>
   sudo systemctl start opstend
   ```

   Chiede il codice di ripristino. `--code-file` lo legge invece da un file.
4. Accedi con il tuo account come prima.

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
  copia più recente da fuori della flotta (**Impostazioni → Fuori sede**) se nessuna
  macchina ne ha conservata una, poi ripristinala. Provato il 2 dicembre 2026: un'intera
  sede persa, OpsTend e un'applicazione ripristinati su una macchina nuova dalle copie
  esterne.
- I backup fatti dopo la copia non sono elencati. La copia è al più dieci minuti più
  vecchia dell'ultima modifica, se il salvataggio ha funzionato.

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
