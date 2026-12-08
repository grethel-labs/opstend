# Segreti e OpenBao

[English](../secrets.md) · [Deutsch](../de/geheimnisse.md) · [Français](../fr/secrets.md) · **Italiano** · [Español](../es/secretos.md)

Le applicazioni hanno bisogno di password e chiavi. Per impostazione predefinita OpsTend
le tiene nel proprio archivio: cifrate con la chiave dei dati del cluster (AES-256-GCM)
nello stato replicato, mai nelle operazioni, nei log o nelle risposte dell'API. Puoi
invece tenerle in **OpenBao** – gestito da OpsTend, oppure il tuo OpenBao o HashiCorp
Vault. **Impostazioni → Segreti.**

## Cosa resta nell'archivio di OpsTend

La via verso OpenBao (il suo indirizzo, il certificato di cui fidarsi, l'AppRole di
OpsTend), le chiavi di unseal in modalità automatica, i segreti di OpsTend stesso (token
delle notifiche, impostazioni di accesso, la VPN) e i segreti di OpenBao stesso. Così
niente di ciò che serve per raggiungere o ripristinare OpenBao si trova solo al suo
interno.

## OpenBao gestito da OpsTend

**Esegui OpenBao** prepara un'operazione: OpenBao 2.7 si avvia sull'host che scegli, con
un proprio certificato – non uno dell'autorità del cluster, così il suo container non può
mai spacciarsi per un nodo –, OpsTend lo configura (storage Raft, un mount KV versione 2
`opstend`, un'AppRole per sé), rinuncia al token di root e vi sposta i segreti delle
applicazioni. I segreti stanno in `opstend/apps/<application>/<secret>`.

## Unseal

OpenBao è sigillato dopo ogni riavvio. Scegli tu chi lo apre:

- **OpsTend, da solo** (predefinito). Comodo. Chi si impadronisce di un controller di
  OpsTend può allora aprire anche OpenBao.
- **Una persona.** Più sicuro. Quando OpenBao viene configurato, ricevi le chiavi di
  unseal **una sola volta** (ad esempio 2 su 3 necessarie) – conservale separate. Dopo un
  riavvio OpenBao compare in *Serve il tuo intervento*, il tuo telefono lo viene a sapere,
  e in **Impostazioni → Segreti** incolli le chiavi, una dopo l'altra, con l'avanzamento
  e le applicazioni in attesa mostrati. OpsTend inoltra ogni chiave e non ne conserva
  nulla.

Puoi cambiare in seguito: alla modalità manuale (ricevi le chiavi una volta, OpsTend
elimina la sua copia) o di nuovo a quella automatica (fornisci tu le chiavi).

Finché OpenBao è sigillato o non raggiungibile, **le applicazioni in esecuzione
continuano a girare**. Ciò che smonterebbe un'applicazione per ricostruirla – un
aggiornamento, una modifica delle impostazioni, uno spostamento, un isolamento – si ferma
prima di cambiare qualcosa e dice perché.

## Accesso per nodo

Ogni nodo accede a OpenBao con il proprio certificato del cluster (il metodo a
certificato di OpenBao, legato all'id del nodo) e riceve una propria policy:

- **da solo**, un nodo può leggere i segreti delle applicazioni sulla sua macchina;
  quando un'applicazione si sposta, l'accesso ai suoi segreti si sposta con lei. Un nodo
  che sta per avviare un'applicazione – la destinazione di uno spostamento o di un
  ripristino, una sandbox – può leggerne i segreti da quando inizia il passo della sua
  operazione, e non più quando il passo è finito, a meno che l'applicazione non sia rimasta
  lì;
- **di più** lo concede una persona in **Impostazioni → Segreti → Accesso per nodo**:
  un'area (`apps/<application>/` o una tua sotto `opstend/`), in lettura o in lettura e
  modifica, con un motivo. I nodi in un'altra sede sono segnalati; chi se ne impadronisce
  può leggere ciò che gli è stato concesso;
- revocare un permesso vale subito. Ciò che il nodo ha letto prima potrebbe essere
  ancora su di esso – cambia quei segreti se è importante.

Quando un'applicazione viene costruita su un nodo, **quel nodo legge da sé i suoi
segreti**; il nodo che guida controlla solo che ci siano (dai loro metadati) e non vede
mai i valori. Un nodo che non raggiunge affatto OpenBao – in un'altra sede, dietro il
firewall della VPN – riceve il valore inoltrato dal nodo che guida, come prima; un nodo
che OpenBao *rifiuta* non lo riceve mai. OpenBao annota ogni uso nel suo log di audit
(`/openbao/data/audit.log` nel suo volume, valori sottoposti a hash).

Per il tuo OpenBao, l'AppRole di OpsTend richiede inoltre:

```hcl
path "sys/auth"                       { capabilities = ["read"] }
path "auth/cert/certs/opstend-node-*" { capabilities = ["create", "read", "update", "delete"] }
path "auth/cert/certs"                { capabilities = ["list"] }
path "sys/policies/acl/opstend-node-*" { capabilities = ["create", "read", "update", "delete"] }
path "sys/policies/acl"               { capabilities = ["list"] }
```

e il metodo di autenticazione a certificato attivato su `cert/`. Senza, le Impostazioni
lo dicono, e il nodo che guida inoltra i segreti.

## Il tuo OpenBao o Vault

**Usa il tuo OpenBao o Vault**: l'indirizzo, il certificato della CA se non è pubblico, e
un'AppRole per OpsTend. Serve un mount KV versione 2 `opstend` e questa policy:

```hcl
path "opstend/data/*"     { capabilities = ["create", "read", "update", "delete"] }
path "opstend/metadata/*" { capabilities = ["read", "list", "delete"] }
path "sys/seal-status"    { capabilities = ["read"] }
```

OpsTend lo prova prima di salvarlo, poi **Spostali in OpenBao**. Fare l'unseal del tuo
OpenBao è compito tuo.

## Come le applicazioni ricevono i loro segreti

OpsTend dà a un'applicazione i suoi segreti come segreti Podman, come variabili d'ambiente
o come file. Quando un segreto cambia, OpsTend rimuove il vecchio segreto Podman e lo crea
di nuovo; il container in esecuzione non ne risente. Podman rilegge un segreto dato come
variabile d'ambiente al riavvio di un container, ma non un file montato; un semplice
riavvio lascerebbe il vecchio valore nel file. Qui non succede: OpsTend sostituisce sempre
il container, e il nuovo parte con il valore nuovo in entrambi i modi.

## Tornare indietro

**Riportali nell'archivio di OpsTend** è un'operazione, come lo spostamento in OpenBao;
ciascuno si può annullare. Dopo, **Smetti di usare OpenBao** dimentica la via d'accesso.
Un OpenBao gestito da OpsTend resta come applicazione finché non lo rimuovi.

## Standard

L'[API HTTP di OpenBao/Vault](https://openbao.org/api-docs/): KV versione 2, accesso con
AppRole, unseal Shamir, su TLS con il certificato del server fissato.
