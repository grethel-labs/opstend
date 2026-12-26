# Dall'installazione a una flotta che funziona

[English](../first-fleet.md) · [Deutsch](../de/erste-flotte.md) · [Français](../fr/premiere-flotte.md) · **Italiano** · [Español](../es/primera-flota.md)

Questa guida ti porta da una macchina vuota a una flotta che si cura da sola: un
controller, un secondo host, i servizi di sistema, Zorec e i controlli del primo giorno.
Segue una vera installazione della versione attuale su una macchina Debian 13 nuova, con
una seconda macchina Ubuntu 24.04; i tempi qui sotto sono stati misurati lì. L'app mostra
gli stessi passi sotto **Primi passi** nel foglio **La tua flotta su un foglio**; la pagina
**Operatività** rimanda lì finché non sono fatti.

## Che cosa ti serve

| Ruolo | Memoria | Disco | Note |
| --- | --- | --- | --- |
| Controller | 2 GB, con il servizio di dati sulle vulnerabilità (riserva 1 GB e 2 processori) | 8 GB liberi in `/var/lib` per il servizio di dati sulle vulnerabilità, più le tue applicazioni | qualsiasi distribuzione qui sotto; esegue l'app web, l'automazione, OpenBao e di solito il servizio di dati sulle vulnerabilità |
| Host gestito | circa 250 MB per OpsTend, più le sue applicazioni | qualche centinaio di MB | Debian, Ubuntu, AlmaLinux, Rocky e altri parenti di RHEL, Fedora, openSUSE, Alpine, Arch o Proxmox VE |
| IA sulla CPU | 1,5 GB per il modello di prova, 6,5 GB per Qwen3.5 4B | 0,4 GB o 2,7 GB per il modello | risponde lentamente; basta per provare Zorec |
| IA su una GPU | 29 GB per Qwen3.6 35B-A3B, 45 GB per Qwen4 35B-A3B | 23 GB o 36 GB per il modello | una GPU con un driver Vulkan (AMD o Intel vengono scelte da sole) |

Debian 12 ha oggi due limiti: le [applicazioni con elenco di destinazioni consentite](compatibilita.md#cosa-non-e-stato-provato) non si possono ancora installare, e non si può aggiungere alcun percorso di archiviazione, quindi non c'è un backup fuori dalla flotta.

Porte tra le tue macchine:

| Porta | Per cosa | Chi la raggiunge |
| --- | --- | --- |
| 8443/tcp | app web e API, anche per unirsi | il tuo browser, ogni nodo |
| 47471/tcp | traffico del cluster (TLS reciproco) | ogni nodo |
| 22/tcp | SSH, solo mentre si aggiunge un host | il controller |
| 51820/udp | la VPN WireGuard di OpsTend, solo con host esterni | gli host esterni |

Su Proxmox VE senza abbonamento, disattiva prima i repository enterprise e attiva il
repository `pve-no-subscription` (nell'interfaccia web di Proxmox: nodo → Updates →
Repositories). Altrimenti `apt-get update` fallisce con `401 Unauthorized` e OpsTend non
può preparare l'host per i suoi container.

## 1. Installare

Sulla macchina che diventa il controller:

```sh
curl -fsSL https://github.com/grethel-labs/opstend/releases/latest/download/install.sh | sudo sh
```

Ci sono voluti 16 secondi. L'installer verifica la versione, la installa in
`/opt/opstend`, avvia i servizi `opstend` e `opstend-agent` e mostra il link di
configurazione, il codice di configurazione e l'impronta del certificato.
`sudo opstend setup-code` mostra di nuovo il codice. Altre opzioni sono in
[gestione](gestione.md).

## 2. La procedura guidata

Apri il link di configurazione. Il browser avvisa una volta, perché OpsTend ha creato da
sé il suo certificato: confronta l'impronta SHA-256 con quella mostrata dall'installer,
poi prosegui.

![La prima pagina della procedura: un nuovo OpsTend, collegarsi a uno esistente o ripristinare](../first-fleet/setup-choice.png)

Scegli **Un nuovo OpsTend**, poi crea il primo account amministratore. La stessa pagina
decide due servizi di sistema:

- **Segreti**: per impostazione predefinita OpsTend esegue OpenBao per le password e le
  chiavi delle applicazioni. Spunta **Usa invece il mio OpenBao o Vault** solo se ne hai
  già uno ([segreti](segreti.md)).
- **Directory Linux, DNS e certificati**: **Grethel Labs Directory (FreeIPA)** è scelta
  per impostazione predefinita. Oggi parte solo dopo che è stata preparata
  un'installazione per lei ([directory gestita](../managed-directory.md)); fino ad allora
  il servizio di sistema aspetta. Scegli **Continua senza FreeIPA** se ora non ti serve.

![Creare il primo account amministratore, con le scelte per i segreti e la directory](../first-fleet/setup-account.png)

Dopo **Crea account** si apre la pagina **Operatività** e OpsTend prepara da sé i servizi
di sistema. Sulla macchina di prova:

| Dopo | Che cosa è successo |
| --- | --- |
| 1 minuto | OpenBao installato e inizializzato; OpsTend tiene la sua chiave di sblocco nel proprio archivio |
| 2 minuti | il servizio di dati sulle vulnerabilità (Advisories) installato e il suo primo caricamento fatto per Debian; rispecchia ciò che la flotta esegue |
| subito | un riavvio della nuova macchina aspetta in **Decisioni in sospeso**, perché la distribuzione aveva installato un aggiornamento; approvalo quando ti va bene |

![La pagina Operatività pochi minuti dopo la configurazione, mentre i servizi di sistema vengono preparati](../first-fleet/operations-setup.png)

L'impostazione di automazione **Configurare e riparare i servizi di sistema** decide se
OpsTend lo fa da solo (predefinito) o aspetta la tua approvazione. **Applicazioni →
Servizi di sistema** mostra che cosa occupa ogni posto.

![I servizi di sistema dopo la configurazione: segreti e dati sulle vulnerabilità sono attivi, la directory aspetta](../first-fleet/system-services.png)

## 3. Aggiungere host

**Sistemi → Aggiungi un host**. Tre modi:

- **Nella mia rete**: OpsTend cerca nelle reti private che conosce, o in quella che
  indichi. Se l'host non viene trovato, apri **L'host non è nell'elenco** e inserisci il
  suo indirizzo.
- **Host esterno**: un server altrove, per esempio un VPS in affitto. Riceve prima una
  connessione WireGuard verso la tua rete; poi, per impostazione predefinita, raggiunge
  solo OpsTend, nient'altro della tua rete.
- **Esegui un comando tu stesso**: una riga da incollare sull'host, nessuna password nel
  browser.

Conferma l'impronta (confrontala sull'host con `ssh-keygen -lf
/etc/ssh/ssh_host_ed25519_key.pub`), poi accedi una volta come `root` o come utente con
`sudo`, con una **Password** o una **Chiave privata**. Nessuna delle due viene salvata.

![Confermare l'identità del nuovo host](../first-fleet/add-host-identity.png)

Aggiungere l'host Ubuntu 24.04 ha richiesto 31 secondi: connessione SSH, controllo del
sistema, copia di OpsTend, installazione e ingresso nel cluster, attesa che l'host si
faccia sentire.

![L'host è stato aggiunto](../first-fleet/add-host-done.png)

Che cosa fa poi OpsTend da solo: poiché la flotta ora esegue Ubuntu, aggiunge Ubuntu al
servizio di dati sulle vulnerabilità (qualche minuto; fino a 1,5 GB da scaricare), poi
segue la prima scansione di sicurezza dell'host.

| Tipo di host | Come viene aggiunto |
| --- | --- |
| Debian, Ubuntu | via SSH; OpsTend si installa e l'host diventa un nodo |
| AlmaLinux, Rocky, RHEL, Fedora | allo stesso modo; firewalld riceve le porte 8443 e 47471 |
| openSUSE, Alpine, Arch | allo stesso modo; Arch accetta solo aggiornamenti completi |
| Proxmox VE | la password di root una volta; OpsTend tiene solo un token API per `opstend@pve` |
| Un server esterno | **Host esterno**: la VPN di OpsTend, il tuo server WireGuard o una VPN che c'è già |

Dettagli: [gestione](gestione.md).

## 4. Attivare Zorec

Zorec risponde con regole finché non ha un modello. **Impostazioni → Inference** gliene dà
uno in un solo passo:

1. Scegli l'**Host**. OpsTend elenca i modelli che ci stanno, ognuno **sulla GPU** o
   **sulla CPU**, con la velocità di scrittura approssimativa, il contesto che riceve, il
   download e la memoria che riserva. I modelli che non ci stanno sono elencati sotto,
   ognuno con il motivo.
2. Scegli il modello e premi **Prepara**. L'anteprima mostra un solo job: installare il
   motore per il modello, attendere il suo download, installare il gateway IA accanto e
   lasciare che Zorec usi il modello dopo una risposta vera. **Approva ed esegui** lo
   avvia.

![Scegliere un modello in Impostazioni, Inference](../first-fleet/inference.png)

Sulla macchina di prova, senza GPU e con circa 4 GB di memoria libera, ci stava solo il
piccolo modello di prova: Qwen3 0.6B sulla CPU, con 16.384 token di contesto e 2387 MB
riservati. Basta per provare Zorec, non per lavorare. Dettagli e dimensioni dei modelli:
[il modello di Zorec](../model-service.md).

Poi, in **Impostazioni → Zorec e IA**:

- **Usare l'IA** attiva il modello.
- Le **Autorizzazioni** dicono che cosa può fare Zorec. **Preparare modifiche** trasforma
  le sue risposte in operazioni che approvi tu; **Agire da solo** gli lascia avviare
  operazioni dove l'automazione lo consente.
- I **Comandi** dicono che cosa Zorec esegue sugli host senza chiedere: **Chiedi ogni
  volta**, **In sola lettura da solo** o **Tutto da solo**, separatamente per le console e
  per la chat.
- L'**Interruttore di emergenza dell'automazione** in **Impostazioni → Automazione** ferma
  subito ogni modifica automatica, anche quelle di Zorec.

## 5. Il primo giorno

Il foglio **La tua flotta su un foglio** mostra questi passi finché ognuno non è fatto; dopo
l'accesso arrivi lì, e la pagina **Operatività** rimanda lì. **Non proporre più all'avvio**
rende **Operatività** la tua pagina iniziale; il foglio resta nella navigazione, sotto
Aiuto. Un passo che non riesce dice perché.

![I primi passi sul foglio](../first-fleet/first-steps.png)

| Passo | Dove | Fatto quando |
| --- | --- | --- |
| Aggiungere gli altri host | **Sistemi → Aggiungi un host** | la flotta ha più di un host |
| Salvare il backup di OpsTend stesso | **Impostazioni → Backup di OpsTend** | esiste un kit di ripristino e una copia aggiornata è su un nodo |
| Copiare i backup fuori dalla flotta | **Impostazioni → Storage** | una copia è davvero arrivata nello spazio esterno |
| Ricevere un avviso quando OpsTend ha bisogno di te | **Impostazioni → Notifiche** | un canale funziona, o un browser riceve le notifiche |
| Controllare la finestra di manutenzione | **Impostazioni → Automazione** | hai salvato una volta le impostazioni di automazione |
| Scegliere quanto OpsTend fa da solo | **Impostazioni → Automazione** | hai scelto **Attenzione**, **Bilanciato** o **Automazione completa**, o salvato le impostazioni |
| Provare un ripristino | i backup di un'applicazione | un test di ripristino è riuscito |
| Dare un modello a Zorec | **Impostazioni → Inference** | Zorec risponde con un modello |

Nella finestra di manutenzione partono riavvii e aggiornamenti, tranne che per le falle
note come sfruttate. Il valore predefinito è la domenica dalle 02:00 per tre ore, nel fuso
orario `Europe/Berlin`: imposta il tuo. Vedi [backup](backup.md) e
[ripristino dopo un disastro](ripristino-dopo-disastro.md).

## 6. Quando qualcosa non riesce

I cinque errori più frequenti in una prima installazione, e che cosa fare:

| Vedi | Causa | Che cosa fare |
| --- | --- | --- |
| `401 Unauthorized` da `enterprise.proxmox.com` | Proxmox VE senza abbonamento usa i repository enterprise | attivare `pve-no-subscription` (vedi [Che cosa ti serve](#che-cosa-ti-serve)), poi ripetere l'operazione |
| «ha bisogno di 8 GB al picco» per il servizio di dati sulle vulnerabilità | meno di 8 GB liberi in `/var/lib` | liberare spazio, ingrandire il disco o lasciare che OpsTend scelga un altro host; senza Ubuntu serve molto meno |
| «OpenBao non è raggiungibile» o «OpenBao è sigillato» | OpenBao non è ancora attivo, o è ripartito sigillato | **Applicazioni → Servizi di sistema** mostra il suo stato; OpsTend lo ripara come servizio di sistema. `sudo journalctl -u opstend` sul controller dice perché |
| «no model yet» quando Zorec si collega | è stato installato solo un gateway (sotto Altri modi), senza motore né fornitore | scegliere un modello in **Impostazioni → Inference**, che installa insieme motore e gateway, o aggiungere un fornitore al gateway |
| Aggiungere Ubuntu al mirror non riesce con «Instabile» | al servizio di dati sulle vulnerabilità sono mancati spazio o memoria durante il caricamento più grande | dare al suo host più disco in `/var/lib` e memoria (2 GB), poi riprovare |

Chiedi a Zorec di ogni operazione non riuscita: legge l'operazione e i suoi passi. Con
**Eseguire comandi dalla chat** può anche guardare i log, dopo la tua conferma.
