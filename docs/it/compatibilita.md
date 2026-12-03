# Compatibilità

OpsTend numera le sue versioni come descrive il [Semantic Versioning](https://semver.org):
**MAJOR.MINOR.PATCH** – una patch corregge, una versione minor aggiunge, una versione
major può togliere qualcosa.

## Cosa controllano i test

Le interfacce della 1.0 sono registrate in `tests/contract/1.json`: ogni operazione
dell'API HTTP sotto `/api` ([riferimento](../reference/api.md)), ogni strumento del server
MCP ([programmi di IA](../mcp.md)), ogni chiave della configurazione di un nodo
([riferimento](../reference/config.md)) e dei formati dell'adattatore e di `opstend apply`
([adattatori](../reference/adapter.md), [apply](../reference/apply.md)). I test falliscono
quando una modifica ne toglie uno, rende obbligatorio un nuovo parametro o campo, oppure
non accetta più un campo (`scripts/contract.py`, `tests/test_contract.py`).

Questo controllo non copre: l'aspetto e la disposizione delle pagine, la formulazione dei
messaggi, l'ordine dei campi in una risposta, le pre-release (il canale di aggiornamento
`preview`), la demo e l'interno (moduli Python, il protocollo tra i nodi, i file sotto
`/var/lib/opstend`).

## Aggiornamenti provati

Il 2 dicembre 2026, su macchine di laboratorio: l'ultima patch di ogni versione minor da
0.2 a 0.34 (33 versioni), ciascuna installata con il proprio installer e configurata, poi
aggiornata a 0.35.2, il codice della 1.0. Tutte e 33 sono ripartite sane con i loro dati.
0.22 e le successive si sono aggiornate dall'app; da 0.2 a 0.21 non possono aggiornarsi
dall'app, lo dicono lì, e sono state aggiornate una volta con l'installer
(`install.sh --version …`).

Durante un rilascio graduale i nodi della versione vecchia e di quella nuova lavorano
insieme; un nodo che non torna sano viene riportato alla sua versione precedente.

## Quando un'operazione è deprecata

Un'operazione destinata a sparire è segnalata nelle risposte dell'API con l'intestazione
`Deprecation` ([RFC 9745](https://www.rfc-editor.org/rfc/rfc9745)), con `Sunset`
([RFC 8594](https://www.rfc-editor.org/rfc/rfc8594)) appena è fissata una data, e con
`deprecated` nella descrizione OpenAPI. Nessuna è deprecata nella 1.0.

## Sicurezza

Segnala una vulnerabilità in privato come descritto in
[SECURITY.md](https://github.com/grethel-labs/opstend/blob/main/SECURITY.md).

## Cosa non è stato provato

Tutto quanto sopra è stato provato su macchine virtuali in un laboratorio. Le modifiche
sui dispositivi UniFi (mostrate come non possibili, con il motivo), i server arm64 e veri
Mac e telefoni oltre ai test nel browser non lo sono stati. Vedi la
[ROADMAP](https://github.com/grethel-labs/opstend/blob/main/ROADMAP.md).
