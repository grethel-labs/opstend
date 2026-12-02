# Cosa promette la 1.0

OpsTend numera le sue versioni come fa il [versionamento semantico](https://semver.org):
**1.MINORE.PATCH**. Una patch corregge; una versione minore aggiunge; solo la 2.0 può
togliere qualcosa.

## Cosa resta com'è in ogni 1.x

- **L'API HTTP** sotto `/api` ([riferimento](../reference/api.md)): ogni operazione della
  1.0 mantiene percorso e metodo, non richiede nuovi parametri o campi obbligatori e accetta
  ancora ogni campo che accettava.
- **Il server MCP** ([programmi di IA](../mcp.md)): ogni strumento mantiene il suo nome e
  accetta i suoi argomenti allo stesso modo.
- **La configurazione di un nodo** `/etc/opstend/opstend.yaml`
  ([riferimento](../reference/config.md)): un file che la 1.0 leggeva, ogni 1.x lo legge.
- **I formati dei file**: gli adattatori ([formato](../reference/adapter.md)) e
  `opstend apply` ([formato](../reference/apply.md)) validi per la 1.0 restano validi.
- **I tuoi dati**: lo stato del cluster, i backup e i segreti scritti da una 1.x vengono
  letti da ogni 1.x successiva. Un backup può essere ripristinato dalla stessa versione o
  da una più recente.

È verificato, non solo scritto: `tests/contract/1.json` contiene ogni operazione, ogni
strumento MCP e ogni chiave della 1.0, e i test falliscono quando una modifica ne toglie
uno o lo rende obbligatorio (`scripts/contract.py`).

Non conta come interfaccia e può cambiare in una versione minore: l'aspetto e la
disposizione delle pagine, la formulazione dei messaggi, l'ordine dei campi in una
risposta, le versioni preliminari (il canale di aggiornamento `preview`), la demo e
l'interno (moduli Python, il protocollo tra i nodi, la disposizione dei file sotto
`/var/lib/opstend`).

## Aggiornamenti

- **Da ogni 1.x a ogni 1.x successiva, direttamente e dall'app**: nessuna versione
  intermedia da installare. Durante una distribuzione, nodi della vecchia e della nuova
  versione lavorano insieme; un nodo che non torna sano viene riportato alla sua vecchia
  versione.
- Prima di ogni versione minore, l'aggiornamento da ogni versione minore precedente viene
  provato su macchine di laboratorio.
- **Dalla 0.x**: le versioni che sanno aggiornarsi dall'app (dalla 0.22) lo fanno; quelle
  più vecchie dicono nell'app di essere troppo vecchie e vengono aggiornate una volta con
  l'installer (`install.sh --version 1.0.0`); i loro dati restano.

## Quando qualcosa deve sparire

Ciò che la 2.0 toglierà viene segnalato nella 1.x almeno sei mesi prima: nelle note di
rilascio, in questo riferimento e nelle risposte dell'API con l'intestazione
`Deprecation` ([RFC 9745](https://www.rfc-editor.org/rfc/rfc9745)) e, una volta fissata la
data, `Sunset` ([RFC 8594](https://www.rfc-editor.org/rfc/rfc8594)).

## Correzioni di sicurezza

- La 1.x più recente riceve ogni correzione di sicurezza, come versione patch che l'app
  propone come qualsiasi altro aggiornamento.
- Dopo l'uscita della 2.0, l'ultima 1.x riceve ancora correzioni di sicurezza per
  **dodici mesi**.
- Segnala una vulnerabilità in privato come descritto in
  [SECURITY.md](https://github.com/grethel-labs/opstend/blob/main/SECURITY.md).

## Cosa la 1.0 non afferma

Tutto nella 1.0 è stato provato su macchine virtuali in un laboratorio. Dove solo
hardware reale può dare certezza, non è ancora affermato: le modifiche sui dispositivi
UniFi (mostrate come non possibili, con il motivo), i server arm64 e i veri Mac e telefoni
oltre i test nel browser. Vedi la
[ROADMAP](https://github.com/grethel-labs/opstend/blob/main/ROADMAP.md).
