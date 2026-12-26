# Secrets et OpenBao

[English](../secrets.md) · [Deutsch](../de/geheimnisse.md) · **Français** · [Italiano](../it/segreti.md) · [Español](../es/secretos.md)

**OpenBao garde les secrets des applications et des services. OpsTend ne garde intégrées
que ses propres données d'accès : ce dont il a besoin pour connecter les personnes,
joindre et modifier les hôtes, notifier, restaurer les sauvegardes, et ouvrir ou restaurer OpenBao.** Il y a un seul
endroit pour les secrets, et réparer ou restaurer OpenBao n'a jamais besoin d'OpenBao.
**Paramètres → Secrets.**

OpenBao est géré par OpsTend comme service système, ou c'est votre propre OpenBao ou
HashiCorp Vault. Les secrets n'apparaissent jamais dans les tâches, les journaux, le
contexte de Zorec ou les réponses de l'API.

## Ce qui se trouve où

| Secret | Où | Pourquoi |
| --- | --- | --- |
| Mots de passe et clés des applications (générés ou saisis) | OpenBao, `opstend/apps/<application>/` | les secrets des applications |
| Clés des fournisseurs d'IA, du service de modèle qu'OpsTend fait tourner, du service de données de vulnérabilités | OpenBao, `opstend/services/…` | les secrets des services ; seul OpsTend les lit |
| L'accès d'OpsTend à OpenBao (AppRole), les clés de descellement en mode automatique, la clé TLS d'OpenBao | intégré | ouvrir et réparer OpenBao |
| Identifiants et mot de passe du dépôt du stockage hors de la flotte | intégré | restaurer OpenBao depuis sa sauvegarde hors de la flotte |
| Mots de passe des dépôts de sauvegarde des applications, celui d'OpenBao compris | intégré | restaurer une application ou OpenBao depuis sa sauvegarde, sans OpenBao |
| Jetons Proxmox, la clé du hub VPN, identifiants des sources réseau | intégré | joindre et modifier les hôtes |
| Jetons de notification, la clé des liens d'approbation, la clé Web Push | intégré | dire aux personnes qu'OpenBao est en panne et leur laisser approuver la réparation |
| Le secret client du fournisseur de connexion, les seconds facteurs | intégré | les personnes peuvent se connecter |

La partie intégrée est chiffrée avec la clé de données du cluster (AES-256-GCM) dans
l'état répliqué ([remplacer la clé de données](securite.md#remplacer-la-cle-de-donnees)).
La page la montre sous **Données d'accès propres à OpsTend**, avec des nombres, jamais
des valeurs.

## Ce que chaque application détient

`GET /api/workloads/{id}/config` liste tout ce qu'une application reçoit : ses
réglages, ses secrets (saisis, générés, composés), les réglages liés aux identifiants
d'un abonnement et les services qu'elle utilise, avec la provenance de chaque valeur,
sa destination (variable, fichier, action) et les dernières modifications. La valeur
d'un secret ne fait jamais partie de la réponse ; `set` indique s'il y en a une.
`openbao.state` vaut `ready`, `sealed`, `down`, ou `none` tant que la flotte garde ses
secrets en interne. Les lecteurs peuvent la consulter.

`GET /api/secrets/applications` (administrateurs) donne une ligne par application :
les nombres, le chemin dans OpenBao et son état : `needs_you` (une valeur requise
manque, ou une version plus récente de l'adaptateur en demande une), `waits` (OpenBao
est scellé ou injoignable et elle détient des secrets) ou `complete` ; celles qui ont
besoin d'une personne d'abord.

`GET /api/workloads/{id}/config/export` (opérateurs) donne les réglages simples sous
forme de fichier ; chaque secret et chaque valeur d'un abonnement est seulement nommé
dans `left_out`. Renvoyé à `POST /api/workloads/{id}/settings`, il ne change que ce qui
diffère.

**Repris d'un bac à sable.** Quand un bac à sable est mis en service, OpsTend range ses
secrets sous l'application (`apps/<application>/`), pour que sa machine puisse les lire.
Cela a lieu peu après la reprise réussie ; les valeurs et les identifiants restent et rien
ne redémarre. Une reprise qui échoue les laisse où ils sont. L'ancien emplacement est
supprimé quelques minutes plus tard ; OpsTend le retient et ramène une valeur si OpenBao
est restauré depuis une sauvegarde antérieure. Tant qu'un nœud n'est pas à jour, rien
n'est déplacé.

## Un nouvel OpsTend

Juste après la création du premier compte, OpsTend configure OpenBao de lui-même - vous
n'avez rien à faire. L'écran de configuration le dit ; qui a déjà un OpenBao ou un Vault
coche **Utiliser plutôt mon propre OpenBao ou Vault**, et rien n'est installé.

La tâche qui s'en charge est approuvée par ce choix du premier compte : elle s'exécute
donc aussi quand la politique laisse une personne décider des déploiements, et figure
parmi les tâches :

1. OpenBao démarre sur un hôte adapté, choisi comme tout service système : avec de la
   place pour lui, son nœud en bonne santé et membre à part entière, chez vous avant un
   autre site, la machine d'un contrôleur avant les autres. Tout hôte Linux de la flotte
   peut le faire tourner ; Podman est installé avec la première application.
2. OpenBao reçoit un certificat à lui - pas un de l'autorité du cluster, pour que son
   conteneur ne puisse jamais se faire passer pour un nœud. OpsTend fait confiance à
   exactement ce certificat, donc OpenBao continue de fonctionner quand il change
   d'adresse.
3. OpsTend le configure (stockage Raft, un montage KV version 2 `opstend`, un AppRole
   pour lui-même), abandonne le jeton root et garde la clé de descellement dans ses
   données d'accès.

OpenBao est une application comme une autre : isolée, sauvegardée chaque nuit sur un
autre hôte et, avec un stockage hors de la flotte, là aussi. Quand son hôte a disparu,
OpsTend le démarre de lui-même sur un autre hôte depuis sa sauvegarde.

Tant qu'il n'est pas prêt, installer une application qui a besoin d'un secret indique
qu'OpenBao est en cours de configuration. Si aucun hôte ne peut le faire tourner,
**Services système** et **Paramètres → Secrets** disent pourquoi. Quand la configuration
échoue, OpsTend réessaie de lui-même après 10 puis 30 minutes. Après le troisième échec,
il s'arrête : un incident sous **Exploitation** nomme l'étape qui a échoué et la dernière
erreur, et une tâche attend votre approbation ; l'approuver réessaie. Un Proxmox VE sans
abonnement est reconnu : OpsTend propose, comme tâche avec aperçu, de passer au dépôt sans
abonnement de Proxmox, jamais en silence.

## Une flotte mise à jour

Une flotte mise à jour depuis une version qui gardait les secrets des applications dans
le stockage intégré continue de fonctionner exactement comme avant. Après la mise à jour,
OpsTend propose une tâche, comme décision pour vous : faire tourner OpenBao et y déplacer
les secrets. Son aperçu nomme l'hôte et le nombre de secrets déplacés.

- Chaque valeur est écrite dans OpenBao et **relue** avant que quoi que ce soit change
  dans le stockage d'OpsTend ; ensuite seulement, tous les secrets basculent ensemble.
- Si une étape échoue, OpsTend supprime ce qu'il a écrit et le stockage reste tel
  quel : rien n'est perdu, et la flotte continue de fonctionner.
- La vérification de la tâche confirme que chaque secret est dans OpenBao ; si une étape
  suivante échoue, le déplacement est annulé.
- Pendant qu'OpsTend est mis à jour nœud par nœud, rien ne bouge : l'offre attend que
  chaque nœud qui garde les données du cluster ait la nouvelle version, car une plus
  ancienne ne lirait pas les secrets dans OpenBao. D'ici là, les secrets restent là où
  chaque nœud les lit, et Paramètres, Secrets nomme les nœuds encore à mettre à jour.

Refusée, l'offre reste sur **Paramètres → Secrets** (**Faire tourner OpenBao**, ou
**Utiliser votre propre OpenBao ou Vault**). Une flotte qui utilisait déjà OpenBao reçoit
une tâche plus petite pour ce qui était encore intégré (clés des fournisseurs d'IA et du
service de données de vulnérabilités).

## Quand OpenBao est en panne

- **La gestion et la réparation continuent de fonctionner** : connexion, hôtes, réseau,
  notifications et tâches n'utilisent que les données d'accès propres à OpsTend.
- **Les applications en cours continuent de tourner.**
- Démarrer, déplacer, mettre à jour ou modifier une application qui a besoin d'un secret
  **attend** OpenBao jusqu'à 15 minutes, et dit pourquoi dans sa tâche ; ensuite elle
  s'arrête sans rien changer.
- OpsTend signale un incident et répare OpenBao : il redémarre le conteneur ; quand
  l'hôte a disparu, il démarre OpenBao sur un autre hôte depuis sa sauvegarde la plus
  récente et le joint à la nouvelle adresse. Pour votre propre OpenBao ou Vault,
  l'incident vous demande d'aller voir.
- **Arrêter une application et la redémarrer** n'a pas besoin d'OpenBao tant que ses
  conteneurs sont sur son hôte : ses secrets y sont déjà. Un arrêt tient aussi à travers
  un redémarrage de la machine.
- Si une personne a arrêté OpenBao dans OpsTend, il reste arrêté : l'incident le dit, et
  une personne le redémarre.

## Desceller

OpenBao est scellé après chaque redémarrage. Vous choisissez qui l'ouvre :

- **OpsTend, de lui-même** (par défaut). Pratique. Quiconque prend le contrôle d'un
  contrôleur d'OpsTend peut alors ouvrir OpenBao aussi.
- **Une personne.** Plus sûr. Vous recevez les clés de descellement **une seule fois**
  (par exemple 2 sur 3 nécessaires) – gardez-les séparément. Après un redémarrage,
  OpenBao apparaît sous *Nécessite votre intervention*, votre téléphone en est informé,
  et sur **Paramètres → Secrets** vous collez les clés l'une après l'autre, avec la
  progression affichée et les applications qui attendent. OpsTend transmet chaque clé et
  n'en garde rien.

Vous pouvez changer plus tard : vers le mode manuel (vous recevez les clés une fois,
OpsTend supprime sa copie) ou revenir au mode automatique (vous donnez les clés).

## Accès par nœud

Chaque nœud se connecte à OpenBao avec son propre certificat de cluster (la méthode par
certificat d'OpenBao, liée à l'identifiant du nœud) et reçoit une politique à lui :

- **de lui-même**, un nœud peut lire les secrets des applications sur sa machine ; quand
  une application se déplace, l'accès à ses secrets la suit. Un nœud qui s'apprête à
  démarrer une application – la cible d'un déplacement ou d'une reprise, un bac à sable –
  peut lire les secrets de cette application dès le début de l'étape de sa tâche, et plus
  une fois l'étape terminée, sauf si l'application y est restée ;
- **davantage**, une personne l'accorde sous **Paramètres → Secrets → Accès par nœud** :
  une zone (`apps/<application>/` ou l'une des vôtres sous `opstend/`), en lecture ou en
  lecture et modification, avec une raison. Les nœuds d'un autre site sont signalés ;
  quiconque en prend un peut lire ce qui lui a été accordé ;
- retirer un accord compte tout de suite. Ce que le nœud a lu avant peut encore s'y
  trouver – changez ces secrets si cela compte ;
- les secrets des services (`services/`) ne sont lus que par OpsTend. La page refuse un accord sur cette zone (et sur `subscriptions/`) avec une phrase qui dit pourquoi ; un accord enregistré avant apparaît comme *plus accordé*, quitte la politique du nœud à la prochaine synchronisation et reste jusqu'à ce qu'une personne le retire.
- les identifiants d'abonnements (`subscriptions/`) et la connexion du compte d'OpsTend à
  Vaultwarden (`services/password-manager`) ne sont donnés à aucun nœud, même par
  l'autorisation d'une zone plus large : seul OpsTend les lit.

Quand une application est construite sur un nœud, **ce nœud lit ses secrets lui-même** ;
le nœud qui mène vérifie seulement qu'ils sont là (d'après leurs métadonnées) et ne voit
jamais les valeurs. Un nœud qui ne peut pas joindre OpenBao du tout – sur un autre site,
derrière le pare-feu du VPN – reçoit la valeur transmise par le nœud qui mène, comme
avant ; un nœud qu'OpenBao *refuse*, jamais. OpenBao note chaque usage dans son journal
d'audit (`/openbao/data/audit.log` dans son volume, valeurs hachées).

Pour votre propre OpenBao, l'AppRole d'OpsTend a besoin en plus de :

```hcl
path "sys/auth"                       { capabilities = ["read"] }
path "auth/cert/certs/opstend-node-*" { capabilities = ["create", "read", "update", "delete"] }
path "auth/cert/certs"                { capabilities = ["list"] }
path "sys/policies/acl/opstend-node-*" { capabilities = ["create", "read", "update", "delete"] }
path "sys/policies/acl"               { capabilities = ["list"] }
```

et de la méthode d'authentification par certificat activée sous `cert/`. Sans elles, les
paramètres le disent, et le nœud qui mène transmet les secrets.

## Applications hors d'OpsTend

Un service qui tourne ailleurs - le service workstation sur un hôte Proxmox, par
exemple - peut lire ses secrets dans l'OpenBao d'OpsTend avec son propre AppRole.
**Paramètres → Secrets → Accès pour les applications hors d'OpsTend** :

- **Créer l'accès** : un nom (`workstation`) et ce qu'il peut lire, toujours sous
  `apps/<name>/`. OpsTend vérifie chaque chemin dans le code et écrit la politique et
  l'AppRole `opstend-app-<name>` : lire et lister sous ces préfixes, rien d'autre, jamais
  écrire. Les jetons durent 15 minutes, une heure au plus ; le secret ID 365 jours sauf
  autre choix (0 : sans expiration), avec autant de connexions que vous le permettez et,
  si vous le souhaitez, seulement depuis certains réseaux.
- **Le role ID et le secret ID ne sont affichés qu'une fois.** OpsTend ne garde ni l'un
  ni l'autre ; le journal d'audit ne nomme que l'accès et l'action. **Nouveau secret ID**
  en crée un autre et met fin aux précédents (ou les garde pour une transition) ; la page
  avertit 30 jours avant une expiration. **Supprimer** met fin à l'accès aussitôt ; ses
  valeurs restent.
- **Valeurs** : une entrée sous `apps/<name>/` avec un champ, par exemple
  `ws-main/anna` avec le champ `password`. OpsTend crée une valeur forte (32 lettres et
  chiffres, affichée une fois) ou vous la saisissez. Les valeurs sont listées par chemin
  et champ, jamais par valeur ; **Révéler** en montre une dans l'application web et est
  consigné.
- Le nom d'une application qu'OpsTend exécute est refusé, et inversement : les deux
  partageraient `apps/<name>/`.

Un OpenBao configuré avant cette fonction a besoin **une fois de plus de droits pour
OpsTend** : la page le dit. OpenBao 2.5.3 et plus récent ne crée un jeton root sans
connexion (generate-root) que là où c'est permis explicitement ; la version 1.1.0 de
l'adaptateur d'OpenBao ajoute donc un **socket local** dans le volume de données
d'OpenBao : il appartient à l'utilisateur propre d'OpenBao (mode 0600), seul root sur
l'hôte d'OpenBao l'atteint, et generate-root n'est permis que là. L'écoute réseau
continue de le refuser.

1. **Mettez OpenBao à jour** vers cette version de l'adaptateur sur sa page (Versions,
   une mise à jour d'adaptateur ordinaire avec sauvegarde et essai sur une copie).
   OpenBao redémarre une fois et est scellé ensuite : en mode automatique, OpsTend le
   descelle ; en mode manuel, vous le descellez dans Paramètres → Secrets. Une nouvelle
   installation a le socket dès le départ.
2. **Donnez les droits à OpsTend** : l'agent d'hôte d'OpsTend sur l'hôte d'OpenBao
   (`opstend openbao-rights`, root) crée via le socket un jeton root unique avec les
   clés de déverrouillage (celles qu'OpsTend garde en mode automatique ; vous les
   saisissez en mode manuel), écrit la politique propre d'OpsTend telle qu'elle est
   compilée dans cette version - rien d'autre, et la demande ne peut nommer aucun autre
   texte -, la relit et révoque aussitôt le jeton, même si une étape échoue. Le jeton ne
   quitte jamais l'agent ; rien des clés ni du jeton n'est conservé.

Pour votre propre OpenBao ou Vault, ajoutez à la politique d'OpsTend :

```hcl
path "sys/policies/acl/opstend-app-*"  { capabilities = ["create", "read", "update", "delete"] }
path "auth/approle/role/opstend-app-*" { capabilities = ["create", "read", "update", "delete", "list"] }
path "auth/approle/role"               { capabilities = ["list"] }
```

## Votre propre OpenBao ou Vault

Choisi sur l'écran de configuration, ou sous **Paramètres → Secrets** avant qu'OpenBao
soit utilisé : l'adresse, le certificat de la CA s'il n'est pas public, et un AppRole
pour OpsTend. Rien n'est installé. Il faut un montage KV version 2 `opstend` et cette
politique :

```hcl
path "opstend/data/*"     { capabilities = ["create", "read", "update", "delete"] }
path "opstend/metadata/*" { capabilities = ["read", "list", "delete"] }
path "sys/seal-status"    { capabilities = ["read"] }
```

OpsTend l'essaie avant de l'enregistrer ; les secrets encore intégrés y sont déplacés
dans une tâche que vous approuvez. Desceller, sauvegarder et restaurer votre propre
OpenBao vous revient. Tant qu'il n'est pas saisi, installer une application qui a besoin
d'un secret dit où le saisir.

## Comment les applications reçoivent leurs secrets

OpsTend donne à une application ses secrets sous forme de secrets Podman, de variables
d'environnement ou de fichiers. Quand un secret change, OpsTend supprime l'ancien secret
Podman et le recrée ; le conteneur en cours d'exécution n'en souffre pas. Podman relit un
secret donné en variable d'environnement au redémarrage d'un conteneur, mais pas un fichier
monté ; un simple redémarrage laisserait l'ancienne valeur dans le fichier. Ce n'est pas le
cas ici : OpsTend remplace toujours le conteneur, et le nouveau démarre avec la nouvelle
valeur dans les deux cas.

## Mémoire et petites installations

Mesuré avec l'image et la configuration qu'utilise OpsTend (OpenBao 2.7, stockage Raft,
TLS, journal d'audit), comme mémoire du conteneur (cgroup) :

| État | Mémoire |
| --- | --- |
| démarré, scellé | environ 16 Mo |
| configuré et descellé | environ 25 Mo |
| 300 secrets écrits et lus, au repos | environ 30–33 Mo |
| plus haut observé | moins de 50 Mo |

Ses données occupaient moins de 3 Mo sur le disque. OpsTend lui réserve 128 Mo et le
limite à cela, de sorte qu'un hôte avec 1 Go de mémoire fait tourner OpsTend et OpenBao ;
voir les [prérequis](exploitation.md#prerequis).

## Normes

L'[API HTTP d'OpenBao/Vault](https://openbao.org/api-docs/) : KV version 2, connexion
AppRole, connexion par certificat pour les nœuds, descellement Shamir, sur TLS avec le
certificat du serveur épinglé.
