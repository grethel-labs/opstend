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

Il 5 dicembre 2026, su macchine di laboratorio: l'ultima patch di ogni versione minor da
0.2 a 0.46, e 0.47.0 (46 versioni), ciascuna installata con il proprio installer e
configurata, poi aggiornata a 0.47.1. Tutte e 46 sono ripartite sane con i loro dati.
0.47.1 è stata poi aggiornata dall'app a 0.47.3, e un laboratorio di cinque nodi da
0.47.3 a 0.47.4, il codice della 1.0, un nodo dopo l'altro.

- 0.22 e le successive si aggiornano dall'app; qui lo hanno fatto 24 di esse.
- 0.32 e 0.33 chiedono una nuova versione solo all'API di GitHub; le versioni più recenti
  ripiegano sulle pagine dei rilasci quando il limite dell'API, 60 richieste all'ora per
  indirizzo, è esaurito. In laboratorio una decina di macchine condivide un indirizzo e
  lo aveva esaurito, quindi queste due hanno preso l'installer, come dice l'app, verso
  0.47.1 e verso 0.47.3, e sono ripartite sane con i loro dati. Il 2 dicembre 2026, con
  il limite libero, si sono aggiornate dall'app.
- Da 0.2 a 0.21 non possono aggiornarsi dall'app, lo dicono lì, e sono state aggiornate
  una volta con l'installer (`install.sh --version …`).

Durante un rilascio graduale i nodi della versione vecchia e di quella nuova lavorano
insieme; un nodo che non torna sano viene riportato alla sua versione precedente.

## Quando un'operazione è deprecata

Un'operazione destinata a sparire è segnalata nelle risposte dell'API con l'intestazione
`Deprecation` ([RFC 9745](https://www.rfc-editor.org/rfc/rfc9745)), con `Sunset`
([RFC 8594](https://www.rfc-editor.org/rfc/rfc8594)) appena è fissata una data, e con
`deprecated` nella descrizione OpenAPI. Deprecati nella 1.0, e ancora utilizzabili:

| Deprecato | Da | Al suo posto | Sunset |
| --- | --- | --- | --- |
| `GET /api/network/modules` | 4 dicembre 2026 | `GET /api/network/sources` (lo stesso elenco) | nessuno |
| chiave di configurazione `integrations.unifi` | 4 dicembre 2026 | `integrations.network` con `type: unifi`; la vecchia chiave viene ancora letta e ripresa, con un avviso nel log | nessuno |
| nomi di azioni `unifi.*` (per esempio `unifi.device_restart`) | 4 dicembre 2026 | `network.*`; i vecchi nomi eseguono le nuove azioni | nessuno |
| `PUT /api/vulnerability-data` e il campo `fallback` di `PUT /api/vulnerability-data/external` | 6 dicembre 2026 | niente: OpsTend non interroga più da sé osv.dev, KEV ed EPSS, quindi non c'è nulla su cui ripiegare. Entrambi vengono accettati e non cambiano nulla; `fallback` nelle risposte è sempre `false` | nessuno |

## Una modifica fatta per la sicurezza

`DELETE /api/offsite` (smettere di copiare i backup verso la prima destinazione di
backup) richiede nel corpo `your_password`, la password dell'amministratore che la
chiama. Da quando esistono i luoghi di archiviazione, la chiamata rimuove quel luogo
intero con i suoi segreti, e ogni modifica di questo tipo richiede un'identità
confermata, come `DELETE /api/storage/locations/{id}`. Una chiamata senza il campo riceve
422, una con la password sbagliata 403. Il test di contratto non lo segnala, perché il
campo ha un valore predefinito nella descrizione dell'API.

## Le impostazioni cambiano con un'operazione

Fino al 23 dicembre 2026 le chiamate che cambiano impostazioni salvavano subito. Ora preparano
un'operazione: la risposta è `202`, nella stessa forma di prima con i valori ancora validi, più
`job` e il suo indirizzo in `Location`; la modifica vale quando una persona ha approvato
l'operazione. `200` significa che nulla attende: tutto era già così. Attivare l'interruttore di
emergenza nell'app web ha ancora effetto subito. Questo riguarda `PUT` su
`/api/policy`, `/api/zorec/settings`,
`/api/notifications`, `/api/apps/update-default`, `/api/catalog/look`,
`/api/relocation/settings`, `/api/public-entry/external`, `/api/network/modules/router`
(la risposta è un elenco, quindi solo `Location` indica l'operazione), `/api/hosts/{id}/update-mode` e
`/api/workloads/{id}/update-policy`, `/backup-policy` e `/recovery-policy`, e
`POST /api/policy/preset`. Uno script che contava sulla modifica immediata deve attendere la
sua operazione. Riguarda anche `PUT` su `/api/catalog/sources`, `/api/catalog/{id}/build-hosts`,
`/api/cluster/nodes/{id}/controller`, `/api/directory/external`, `/api/storage/rules` e
`/api/vulnerability-data/external` (qui anche `DELETE`). Le operazioni per
controller, Directory e regole di archiviazione le approva solo un amministratore che ha
effettuato l'accesso all'app web. `POST /api/settings/changes` cambia ognuna di esse per
nome, tranne la Directory e le regole di archiviazione.

## Sicurezza

Segnala una vulnerabilità in privato come descritto in
[SECURITY.md](https://github.com/grethel-labs/opstend/blob/main/SECURITY.md).

## Cosa non è stato provato

Tutto quanto sopra è stato provato su macchine virtuali in un laboratorio. Così anche le
sorgenti di rete OPNsense 26.7, OpenWrt 25.12.6, RouterOS 7.24.7 (via REST e via SNMP) e
Net-SNMP 5.9 su Debian 13, ma non su switch, firewall o access point hardware; UniFi solo
con risposte registrate ([sorgenti di rete](../network-sources.md#kinds-of-source)). I
server arm64 e veri Mac e telefoni oltre ai test nel browser non sono stati provati. Vedi
la [ROADMAP](https://github.com/grethel-labs/opstend/blob/main/ROADMAP.md).

Su Debian 12 due cose non funzionano ancora: con il suo Podman 4.3 non si installano le
applicazioni con un elenco di destinazioni consentite per le connessioni in uscita, perché il
loro proxy in uscita non parte ([#924](https://github.com/grethel-labs/opstend/issues/924)); con il suo restic 0.14 non si può aggiungere
alcun percorso di archiviazione, quindi non c'è un backup fuori dalla flotta ([#925](https://github.com/grethel-labs/opstend/issues/925)).
L'archivio dei segreti (OpenBao) si installa.
