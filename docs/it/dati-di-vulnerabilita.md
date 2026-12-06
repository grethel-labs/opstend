# Dati sulle vulnerabilità

[English](../vulnerability-data.md) · [Deutsch](../de/schwachstellendaten.md) · [Français](../fr/donnees-de-vulnerabilites.md) · **Italiano** · [Español](../es/datos-de-vulnerabilidades.md)

La scansione di sicurezza deve sapere quali pacchetti e quali immagini hanno falle note.
Da dove viene questa conoscenza è un servizio di sistema a sé, **Dati sulle
vulnerabilità**, in **Applicazioni → Servizi di sistema**. Tre cose possono riempirlo:

| | Che cosa risponde | Che cosa lascia la tua rete |
| --- | --- | --- |
| **Integrato** (predefinito) | [osv.dev](https://osv.dev), il catalogo KEV della CISA e l'API EPSS, interrogati direttamente dal nodo che guida | i nomi e le versioni dei pacchetti installati, verso osv.dev; i numeri CVE trovati, verso api.first.org |
| **Gestito da OpsTend** | il [servizio di dati sulle vulnerabilità](https://github.com/grethel-labs/advisories), in esecuzione come applicazione su un tuo host | niente della scansione; il servizio scarica i suoi dati |
| **Il tuo** | un servizio del genere che gira altrove, a un indirizzo che indichi tu | niente della scansione, se il servizio è nella tua rete |

Cambiarlo spetta agli amministratori. Ogni modifica viene scritta nel log di audit.

## Integrato

Niente da configurare. Il nodo che guida deve raggiungere `api.osv.dev`, `www.cisa.gov` e
`api.first.org`. Chiede il meno possibile: una voce di osv.dev viene scaricata una volta
e conservata finché osv.dev non dice che è cambiata, il catalogo KEV viene recuperato con
una richiesta condizionale al massimo una volta all'ora, e i punteggi EPSS vengono
conservati per un giorno. Queste copie stanno in `cache/vulnerabilities.json` nella
directory dei dati del nodo; non vengono replicate e si possono eliminare in qualsiasi
momento. Quando osv.dev risponde «troppe richieste», OpsTend aspetta quanto chiede.

Le immagini delle applicazioni vengono analizzate da Trivy, che gira come container di un
digest fisso sul nodo che guida e scarica il proprio database da `ghcr.io` (o
`mirror.gcr.io`).

## Un servizio di dati sulle vulnerabilità

Il servizio tiene una propria copia del database OSV, del catalogo KEV e dei punteggi
EPSS e risponde con una richiesta per host o per immagine. OpsTend gli invia:

- per un **host**: l'elenco dei pacchetti installati con le loro versioni e il nome OSV
  della distribuzione (ad esempio `Debian:12`);
- per un'**immagine**: l'elenco del suo contenuto come documento **CycloneDX**. Trivy
  scrive questo elenco (`trivy image --format cyclonedx`) senza analizzare e senza
  scaricare un database di vulnerabilità.

Nient'altro viene inviato: nessun nome di host, nessun indirizzo, nessuna
configurazione. La chiave che OpsTend invia è conservata cifrata nell'archivio di OpsTend
stesso, qualunque cosa riempia lo slot dei segreti, e non compare in nessuna operazione,
nessun log e nessuna risposta dell'API.

Così si può analizzare una flotta senza internet, purché il servizio abbia i suoi dati.
L'immagine di Trivy stessa va allora scaricata una volta, oppure deve venire dal tuo
mirror del registry.

### Il tuo servizio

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

Per smettere di usarlo, **Torna a «Integrato»**: la scansione interroga di nuovo i
servizi pubblici e OpsTend dimentica la chiave.

### Gestito da OpsTend

**Lascia che OpsTend gestisca il servizio** prepara un'operazione:

1. l'applicazione *Advisories* viene installata sull'host che scegli (o su uno con
   abbastanza spazio), con una chiave creata da OpsTend e l'indirizzo dell'host nella sua
   impostazione `names`;
2. OpsTend legge l'indirizzo e l'autorità di certificazione dall'applicazione stessa (la
   sua azione `connection`, eseguita tramite il runtime dei container dell'host, non
   attraverso la rete). Da quel momento, per il servizio si fida solo di quell'autorità;
3. OpsTend attende che il servizio abbia caricato i suoi dati per la prima volta. Sono
   diversi gigabyte e può richiedere ore; l'operazione e la scheda dicono a che punto è.
   Fino ad allora la scansione continua a usare ciò che usava prima;
4. OpsTend pone al servizio una domanda vera, e solo se la risposta è giusta la scansione
   lo usa.

Anche **Torna a «Integrato» e rimuovi il servizio** è un'unica operazione: prima passa la
scansione, poi vengono rimossi l'applicazione e i dati che ha scaricato.

L'applicazione può raggiungere `storage.googleapis.com` (gli archivi OSV),
`www.cisa.gov` e `epss.empiricalsecurity.com`, e nient'altro. I suoi dati si possono
scaricare di nuovo, quindi non fanno parte dei backup.

#### HTTPS

L'adattatore fornito (advisories 1.0.0) serve **solo HTTPS**, sulla porta 8444; il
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

Un servizio che esegui senza OpsTend deve solo rispondere all'API dello stesso
contratto: collegalo come tuo.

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

## Quando il servizio non risponde

La scansione lo dice una volta, come rilievo e come problema: *Servizio di dati sulle
vulnerabilità non raggiungibile dal …*, con il motivo (nessuna connessione, certificato
non accettato, chiave rifiutata, …) e cosa fare. I rilievi di prima restano come sono.
Poi, a seconda di **Finché il servizio non risponde, interroga direttamente i servizi
pubblici**:

- **attivo** (predefinito): la scansione usa la ricerca integrata finché il servizio non
  risponde di nuovo. Nomi e versioni dei pacchetti vanno allora a osv.dev.
- **disattivo**: niente lascia la tua rete. La pagina mostra i rilievi dell'ultima
  scansione riuscita, e le nuove falle non vengono trovate finché il servizio non risponde
  di nuovo.

Un servizio i cui dati hanno più di sette giorni riceve un rilievo a sé. Ciò per cui il
servizio non ha dati non viene mai mostrato come pulito: ogni distribuzione in questo
caso è un rilievo *Scansione di sicurezza incompleta* sul suo host o sulla sua
applicazione, che dice quanti pacchetti sono sconosciuti. I contenuti di un'immagine che
non sono pacchetti di sistema e che nessun dato sulle vulnerabilità descrive (un tipo di
pacchetto per cui OSV non ha dati) vengono indicati una volta per immagine come rilievo
basso.

## Che cosa nessuna fonte copre

Nessuno pubblica per **Fedora** e **Arch Linux ARM** dati verificabili pacchetto per
pacchetto: OSV non ha dati del genere, e Trivy non controlla questi sistemi. OpsTend
installa i loro aggiornamenti, ma non può dire quali falle note abbiano i loro pacchetti.
Un host del genere mostra *Scansione di sicurezza incompleta* con questo motivo,
qualunque cosa riempia questo slot.

Anche **Arch Linux** non è in OSV. Con la ricerca integrata, OpsTend confronta i suoi
pacchetti con il [security tracker di Arch Linux](https://security.archlinux.org/)
(`https://security.archlinux.org/issues/all.json`, scaricato al massimo una volta
all'ora dal nodo che guida). Un servizio di dati sulle vulnerabilità non copre Arch
Linux; con uno in questo slot, un host Arch Linux mostra *Scansione di sicurezza
incompleta*.

Gli stessi rilievi dicono quali aggiornamenti in attesa di Alpine, openSUSE Tumbleweed e
Arch Linux correggono un problema di sicurezza (i loro gestori di pacchetti non lo
dicono): vedi [Aggiornamenti delle macchine Linux](gestione.md#aggiornamenti-delle-macchine-linux).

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
  quanto erano vecchi i dati del servizio.
- **Scansiona ora** (operatori e amministratori) avvia una scansione senza aspettare la
  successiva, al massimo una volta ogni dieci minuti.
- **Risolti negli ultimi 30 giorni**: rilievi che una scansione successiva non ha più
  trovato, con il giorno in cui sono stati visti per la prima volta. Un host viene
  riesaminato appena un'operazione ha installato i suoi aggiornamenti.

Zorec risponde a «Da dove vengono i dati sulle vulnerabilità?» e a «Quanto sono vecchi i
dati sulle vulnerabilità?» dagli stessi fatti, in ogni lingua dell'app e senza un modello
linguistico.

## API

`GET /api/vulnerability-data` (ogni account che ha effettuato l'accesso) mostra lo slot,
mai la chiave. Le route che lo modificano sono nel
[riferimento dell'API HTTP](../reference/api.md#vulnerability-data). `GET /api/security`
contiene `source` (ciò che ha usato l'ultima scansione) e `resolved`.
