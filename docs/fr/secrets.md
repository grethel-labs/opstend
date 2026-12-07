# Secrets et OpenBao

[English](../secrets.md) · [Deutsch](../de/geheimnisse.md) · **Français** · [Italiano](../it/segreti.md) · [Español](../es/secretos.md)

Les applications ont besoin de mots de passe et de clés. Par défaut, OpsTend les garde
dans son propre stockage : chiffrés avec la clé de données du cluster (AES-256-GCM) dans
l'état répliqué, jamais dans les tâches, les journaux ni les réponses de l'API. Vous
pouvez les garder dans **OpenBao** à la place – géré par OpsTend, ou votre propre OpenBao
ou HashiCorp Vault. **Paramètres → Secrets.**

## Ce qui reste dans le stockage d'OpsTend

Le chemin vers OpenBao (son adresse, le certificat auquel se fier, l'AppRole d'OpsTend),
les clés de descellement en mode automatique, les secrets d'OpsTend lui-même (jetons des
notifications, paramètres de connexion, le VPN) et les secrets d'OpenBao lui-même. Ainsi,
rien de ce qui est nécessaire pour atteindre ou restaurer OpenBao ne se trouve
uniquement à l'intérieur.

## OpenBao géré par OpsTend

**Faire tourner OpenBao** prépare une tâche : OpenBao 2.7 démarre sur l'hôte que vous
choisissez, avec un certificat qui lui est propre – pas un certificat de l'autorité du
cluster, pour que son conteneur ne puisse jamais se faire passer pour un nœud –, OpsTend
le configure (stockage Raft, un montage KV version 2 `opstend`, une AppRole pour
lui-même), renonce au jeton root et y déplace les secrets des applications. Les secrets
se trouvent sous `opstend/apps/<application>/<secret>`.

## Descellement

OpenBao est scellé après chaque redémarrage. Vous choisissez qui l'ouvre :

- **OpsTend, de lui-même** (par défaut). Pratique. Quiconque prend le contrôle d'un
  contrôleur d'OpsTend peut alors ouvrir OpenBao aussi.
- **Une personne.** Plus sûr. Lors de la configuration d'OpenBao, vous recevez les clés
  de descellement **une seule fois** (par exemple 2 sur 3 nécessaires) – gardez-les
  séparément. Après un redémarrage, OpenBao apparaît sous *Nécessite votre
  intervention*, votre téléphone en est averti, et dans **Paramètres → Secrets** vous
  collez les clés l'une après l'autre, avec la progression et les applications qui
  attendent. OpsTend transmet chaque clé et n'en garde rien.

Vous pouvez changer plus tard : vers le mode manuel (vous recevez les clés une fois,
OpsTend supprime sa copie) ou revenir au mode automatique (vous donnez les clés).

Tant qu'OpenBao est scellé ou injoignable, **les applications en cours continuent de
tourner**. Ce qui démonterait une application pour la reconstruire – une mise à jour, un
changement de paramètres, un déplacement, une isolation – s'arrête avant de changer quoi
que ce soit et dit pourquoi.

## Accès par nœud

Chaque nœud se connecte à OpenBao avec son propre certificat de cluster (la méthode par
certificat d'OpenBao, liée à l'identifiant du nœud) et reçoit une politique qui lui est
propre :

- **de lui-même**, un nœud peut lire les secrets des applications sur sa machine ; quand
  une application se déplace, l'accès à ses secrets la suit. Un nœud qui va démarrer une
  application – la cible d'un déplacement ou d'une reprise, un bac à sable – peut lire ses
  secrets dès que l'étape de sa tâche commence, et plus une fois l'étape terminée, sauf si
  l'application y est restée ;
- **davantage**, une personne l'accorde sous **Paramètres → Secrets → Accès par nœud** :
  une zone (`apps/<application>/` ou une zone à vous sous `opstend/`), en lecture ou en
  lecture et modification, avec un motif. Les nœuds d'un autre site sont signalés ;
  quiconque en prend un peut lire ce qui lui a été accordé ;
- retirer un accès compte immédiatement. Ce que le nœud a lu avant peut encore s'y
  trouver – changez ces secrets si cela compte.

Quand une application est construite sur un nœud, **ce nœud lit lui-même ses secrets** ;
le nœud qui dirige vérifie seulement qu'ils existent (d'après leurs métadonnées) et ne
voit jamais les valeurs. Un nœud qui ne peut pas du tout atteindre OpenBao – sur un autre
site, derrière le pare-feu du VPN – reçoit la valeur transmise par le nœud qui dirige,
comme avant ; un nœud qu'OpenBao *refuse* ne la reçoit jamais. OpenBao inscrit chaque
usage dans son journal d'audit (`/openbao/data/audit.log` dans son volume, valeurs
hachées).

Pour votre propre OpenBao, l'AppRole d'OpsTend a besoin en plus de :

```hcl
path "sys/auth"                       { capabilities = ["read"] }
path "auth/cert/certs/opstend-node-*" { capabilities = ["create", "read", "update", "delete"] }
path "auth/cert/certs"                { capabilities = ["list"] }
path "sys/policies/acl/opstend-node-*" { capabilities = ["create", "read", "update", "delete"] }
path "sys/policies/acl"               { capabilities = ["list"] }
```

et de la méthode d'authentification par certificat activée sur `cert/`. Sans eux, les
paramètres le disent, et le nœud qui dirige transmet les secrets.

## Votre propre OpenBao ou Vault

**Utiliser votre propre OpenBao ou Vault** : l'adresse, le certificat de l'autorité s'il
n'est pas public, et une AppRole pour OpsTend. Il faut un montage KV version 2 `opstend`
et cette politique :

```hcl
path "opstend/data/*"     { capabilities = ["create", "read", "update", "delete"] }
path "opstend/metadata/*" { capabilities = ["read", "list", "delete"] }
path "sys/seal-status"    { capabilities = ["read"] }
```

OpsTend l'essaie avant de l'enregistrer, puis **Les déplacer dans OpenBao**. Desceller
votre propre OpenBao est votre affaire.

## Comment les applications reçoivent leurs secrets

OpsTend donne à une application ses secrets sous forme de secrets Podman, de variables
d'environnement ou de fichiers. Quand un secret change, OpsTend supprime l'ancien secret
Podman et le recrée ; le conteneur en cours d'exécution n'en souffre pas. Podman relit un
secret donné en variable d'environnement au redémarrage d'un conteneur, mais pas un fichier
monté ; un simple redémarrage laisserait l'ancienne valeur dans le fichier. Ce n'est pas le
cas ici : OpsTend remplace toujours le conteneur, et le nouveau démarre avec la nouvelle
valeur dans les deux cas.

## Revenir en arrière

**Les replacer dans le stockage d'OpsTend** est une tâche, comme le déplacement dans
OpenBao ; chacun peut être annulé. Ensuite, **Cesser d'utiliser OpenBao** oublie le
chemin d'accès. Un OpenBao géré par OpsTend reste comme application jusqu'à ce que vous
le supprimiez.

## Standards

L'[API HTTP d'OpenBao/Vault](https://openbao.org/api-docs/) : KV version 2, connexion par
AppRole, descellement Shamir, sur TLS avec le certificat du serveur épinglé.
