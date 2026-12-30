# Modello delle minacce

[English](../threat-model.md) · [Deutsch](../de/bedrohungsmodell.md) · [Français](../fr/modele-de-menace.md) · **Italiano** · [Español](../es/modelo-de-amenazas.md)

Che cosa protegge OpsTend, da chi, dove sono i confini e che cosa resta scoperto. Va
insieme a [Sicurezza](sicurezza.md), che descrive ogni protezione nel dettaglio. Rivisto
per la 1.0 il 1º dicembre 2026; ogni affermazione qui sotto è coperta da un test indicato
nell'ultima sezione.

## Che cosa vale la pena proteggere

| Bene | Dove si trova |
| --- | --- |
| Root su ogni macchina | L'agente su ogni macchina (`opstend-agent`, root, socket Unix) |
| Dati delle applicazioni | Volumi sulle macchine, backup (locali e fuori dalla flotta) |
| Segreti di applicazioni e servizi (password, chiavi dei fornitori di IA) | In OpenBao: il suo volume e i suoi backup |
| Dati di accesso propri di OpsTend: account Proxmox e sorgenti di rete (UniFi, SNMP, OPNsense, OpenWrt, MikroTik), token, l'accesso a OpenBao; la chiave dei dati | Cifrati nell'archivio replicato; la chiave dei dati in `/etc/opstend/secrets` |
| Il controllo della flotta | Account e sessioni, token API, accessi di IA, i certificati del cluster |
| L'integrità di OpsTend stesso | Versioni firmate, l'installazione sotto `/opt/opstend` (root) |

## Chi potrebbe attaccare

1. **Qualcuno nella rete** che può raggiungere la porta web o la porta del cluster.
2. **Un'applicazione** di cui qualcuno si è impadronito (una falla nota nella sua
   immagine).
3. **Una persona con un account** che vuole più di quanto il suo ruolo consenta.
4. **Un programma di IA** con un accesso di IA, oppure Zorec ingannato da ciò che legge.
5. **Una macchina in un'altra sede** (un server in affitto) di cui qualcuno si è
   impadronito.
6. **Il servizio OpsTend stesso**, preso tramite una falla in OpsTend o in una delle sue
   librerie: gira come utente non privilegiato `opstend`.
7. **Una versione falsificata** o un download modificato.

## Confini e che cosa ferma ogni attaccante

| Attaccante | Fermato da | Verificato da |
| --- | --- | --- |
| 1 Rete | HTTPS, header CSRF, limiti di frequenza, ogni route dell'API richiede un ruolo (tranne l'accesso, il codice di configurazione e la prova di adesione al cluster); porta del cluster solo con un certificato della CA del cluster | `test_access_matrix.py`, `test_restricted_nodes.py`, `test_cluster.py`, `test_join_answer.py`, `test_join_tls.py` |
| 2 Applicazione | Proprio user namespace, nessuna capability oltre a poche innocue, `no-new-privileges`, firewall verso host e LAN (`opstend isolate`); scansioni delle immagini; a un'applicazione con una falla sfruttata raggiunta da internet viene proposto l'isolamento. Una copia provata in una sandbox (aggiornamento, impostazioni, test di ripristino) raggiunge al massimo ciò che l'applicazione può raggiungere, mai la LAN | `test_isolation.py`, `test_image_scans.py`, `test_rehearsal.py`, job di CI *Public entry and sandboxes* |
| 2 Applicazione, pubblicata | Lo stesso, e inoltre: solo l'ingresso pubblico è aperto a internet; raggiunge un indirizzo e una porta per pubblicazione; una porta per il pubblico accetta solo l'ingresso finché è pubblicata; una configurazione rifiutata non viene mai caricata; per un ingresso dietro cui c'è una falla sfruttata viene proposta la revoca | `test_entry_config.py`, `test_entry_service.py`, `test_entry_api.py`, job di CI *Public entry and sandboxes* |
| 3 Persona | Ruolo verificato su ogni route rispetto all'account com'è *ora*; i cambi di ruolo o di password chiudono le sessioni più vecchie su ogni nodo; le modifiche delicate richiedono di nuovo la password (o un nuovo accesso presso il provider di identità) | `test_access_matrix.py`, `test_users.py`, `test_oidc.py` |
| 4 IA | Un accesso di IA funziona solo su `/mcp` e `/a2a`; al massimo il ruolo di operatore, qualunque cosa dichiari (unica eccezione: Zorec per un amministratore che lo interroga nell'app web, `test_zorec_admin_rights.py`); le route di approvazione rifiutano la sessione di un modello; Zorec offre le modifiche come pulsanti che preme una persona, e per un altro agente prepara operazioni che attendono una persona, con i diritti di quell'accesso, limitati per accesso | `test_access_matrix.py::test_a_model_never_acts_as_an_administrator_and_never_decides`, `test_ai_tools.py`, `test_zorec_agents.py` |
| 5 Macchina remota | Possiede solo una vista; esegue, non comanda mai; rifiutata su tutte le route del cluster che cambiano qualcosa; una copia di un volume lascia una macchina solo con un ticket monouso | `test_restricted_nodes.py` |
| 6 Utente del servizio | Root solo tramite l'agente, le cui regole consentono ogni programma solo nelle forme che OpsTend usa (sotto) | `test_agent_rules.py` (evasioni note, comandi di OpsTend stesso, 20 000 varianti casuali) |
| 7 Versione | Firma Sigstore di `SHA256SUMS` legata al workflow di rilascio; checksum del wheel; ogni dipendenza installata nella versione con cui la release è stata testata; dipendenze controllate per vulnerabilità note in ogni pull request; un SBOM CycloneDX con ogni versione | `test_selfupdate.py`, job di CI *Known vulnerabilities in dependencies* |

### Le regole dell'agente

Se qualcuno si impadronisce dell'utente del servizio, questo non deve diventare root
tramite l'agente. Ogni programma nell'elenco dell'agente ha una regola in
`src/opstend/agent_rules.py`; un programma senza regola viene rifiutato. Le regole sono
elenchi di ciò che è consentito, non di ciò che è vietato:

- i programmi sono indicati per nome, mai tramite un percorso (solo il comando di OpsTend
  stesso, che appartiene a root);
- ogni opzione deve essere elencata per il programma; i valori delle opzioni non sono mai
  percorsi o indirizzi, a meno che l'opzione non esista per questo (un repository
  restic);
- i gestori di pacchetti installano pacchetti **per nome dalle loro sorgenti
  configurate** – niente file, URL, repository aggiuntivi, hook o impostazioni che
  eseguono comandi;
- `podman run` e `create` accettano solo volumi con nome, nessun namespace dell'host,
  niente `--privileged`, capability solo da un breve elenco, nessun dispositivo che sia un
  disco o memoria, nessun file scritto o letto sull'host; le opzioni di podman stesso che
  nominano altri programmi o directory sono rifiutate ovunque; i segreti arrivano dallo
  standard input;
- `podman build` compila solo la cartella che root ha scaricato per quella build, nella
  rete della sua sandbox, in un proprio namespace utente, con limiti e capability fissi;
  gli argomenti della build indicano solo il proxy in uscita, le etichette solo sorgente,
  revisione e versione OCI, e il nome dell'immagine inizia con `localhost/opstend-built/`;
- `cat` legge sette file indicati e gli attributi delle schede di rete; `systemctl`
  accetta nomi di unit, mai percorsi, e nessun verbo che scriva unit o l'ambiente; `ip`
  non esegue nulla in altri namespace; `restic` fa solo il backup dei dati degli ospiti ed
  elenca; non può ripristinare, fare dump o usare un'altra password.

Trovato da questa revisione il 1º dicembre 2026 e corretto: prima le regole
controllavano solo il nome del programma e qualche parola, e lasciavano passare tutti
questi undici casi – un programma da `/tmp`, `/proc/self/root/etc/shadow`,
`ip netns exec`, un hook di apt, `systemctl link`, un container con `/` montato o
`--privileged=true`, `podman --runtime`, un volume montato con bind e `restic dump`.
Ognuno ora viene rifiutato dall'agente in esecuzione.

## Che cosa resta (accettato, e come ridurlo)

- **Console.** Un amministratore può aprire una console root su una macchina tramite
  l'app web. L'agente non sa distinguere una console aperta da un amministratore da una
  che chiede l'utente del servizio; su una macchina con le console, un servizio preso
  *è* quindi root lì. Dove conta, disattivale in `/etc/opstend/opstend.yaml` (il file di
  root): `agent: {consoles: false}`. Allora il confine sono le regole qui sopra.
- **Ciò che OpsTend stesso può fare.** Un servizio preso può ancora fare ciò che fa
  OpsTend: fermare, avviare e rimuovere applicazioni, eseguire qualsiasi immagine
  (isolata come sopra), installare aggiornamenti dalle sorgenti configurate, modificare il
  proprio firewall e la propria VPN tramite i propri comandi verificati. Tutto ciò è
  visibile nel log dell'agente di ogni macchina.
- **Il leader.** Chi controlla il controller che guida controlla le decisioni della
  flotta. I controller dovrebbero essere le macchine di cui ti fidi di più; le macchine
  gestite in altre sedi non guidano mai.
- **Gli account Proxmox e gli account delle sorgenti di rete** sono potenti quanto i
  ruoli che dai loro; OpsTend crea un ruolo con solo ciò che gli serve quando aggiunge un
  host Proxmox ([Gestione](gestione.md)), e [sorgenti di rete](../network-sources.md)
  elenca il minimo che serve a ogni tipo di sorgente. Le risposte delle sorgenti di rete
  sono dati: OpsTend non segue redirect, non riprende testo dei loro errori nelle proprie
  risposte, e una sorgente non può cambiare nulla che non abbia dichiarato.
- **Software compilato dai sorgenti.** I suoi passi di build eseguono ciò che il
  progetto ha scritto, isolati come sopra. La build raggiunge solo gli host che una
  persona ha consentito, ma ciò che scarica da lì e ciò che contiene il repository finisce
  nell'immagine. Compila solo software del cui repository ti fidi; l'immagine viene
  analizzata come ogni altra.
- **Una falla del kernel** che evade da un container rompe l'isolamento delle
  applicazioni. Tieni aggiornate le macchine (lo fa OpsTend) ed esegui in una VM il
  software di cui non ti fidi affatto.
- **L'ingresso pubblico.** È aperto a internet di proposito. Chi se ne impadronisce legge
  e modifica il traffico dei nomi pubblicati e possiede le chiavi dei loro certificati
  ([Sicurezza](sicurezza.md#lingresso-pubblico)). Non sostituisce l'accesso proprio di
  un'applicazione, e non rallenta chi fa richieste molto spesso.
- **Phishing di una persona.** Aiutano un secondo fattore o l'accesso tramite il tuo
  provider di identità; un'IA non può approvare nulla.

## Come questo resta vero

- Le nuove route dell'API devono dichiarare un ruolo o essere aggiunte di proposito
  all'elenco pubblico: altrimenti
  `test_every_route_declares_who_may_call_it_or_is_public` fallisce.
- Un nuovo programma nell'elenco dell'agente ha bisogno di una regola:
  `test_every_program_on_the_allowlist_has_a_rule`.
- I nuovi comandi di OpsTend che l'agente rifiuterebbe emergono nei test che li eseguono
  e nel lab, dove il journal dell'agente indica ogni richiesta rifiutata.
- Le dipendenze vengono verificate in ogni pull request (`pip-audit` sulle dipendenze di
  runtime bloccate e con hash; `npm audit` per l'app web).
