# Reprise après sinistre

[English](../disaster-recovery.md) · [Deutsch](../de/wiederherstellung.md) · **Français** · [Italiano](../it/ripristino-dopo-disastro.md) · [Español](../es/recuperacion-ante-desastres.md)

OpsTend tourne sur les machines dont il s'occupe ; il doit donc survivre à la perte de
certaines d'entre elles. Cette page dit ce qu'il faut configurer une fois, et ce qu'il
faut faire quand quelque chose a disparu.

## Le configurer une fois

Ouvrez **Paramètres → Sauvegarde OpsTend** et choisissez **Créer un code de
récupération**.

- Le code est affiché **une seule fois**. OpsTend ne le garde pas. Mettez-le dans votre
  gestionnaire de mots de passe ou notez-le, et gardez-le **hors du parc**.
- À partir de là, le nœud qui dirige enregistre de lui-même l'état d'OpsTend : au plus
  dix minutes après une modification, et au moins une fois par jour.
- Chaque nœud garde les copies les plus récentes, y compris les machines d'autres sites,
  dans `/var/lib/opstend/recovery/`. Ils ne peuvent pas les lire.

Tant qu'il n'y a pas de code, la page d'accueil vous le rappelle.

Quand toutes les machines peuvent être perdues à la fois – toutes dans une même
maison –, gardez aussi une copie ailleurs. Avec un [stockage hors du
parc](sauvegardes.md#hors-du-parc) configuré, la copie la plus récente y part d'elle-même
avec les sauvegardes de vos applications (la page montre quand elle est partie pour la
dernière fois). Sans lui, téléchargez de temps en temps la copie la plus récente sur
cette page et gardez-la avec le code.

### Ce que contient une copie

| Contenu | Non contenu |
| --- | --- |
| Comptes, seconds facteurs, clés des jetons d'API | Les données de vos applications (voir [sauvegardes](sauvegardes.md)) |
| Paramètres, politique, intégrations, notifications | Les mesures et l'inventaire plus anciens que la copie (ils sont relus) |
| Les applications et leurs adaptateurs, le registre des sauvegardes | Ce qui a été décidé après la copie |
| Les secrets enregistrés, la clé qui les ouvre, l'autorité de certification du cluster | |

Qui ouvre une copie contrôle le parc. C'est pourquoi elle n'est jamais enregistrée que
chiffrée : une nouvelle paire de clés par code de récupération (X25519), AES-256-GCM pour
le contenu. Le cluster ne détient que la moitié publique ; il peut donc écrire des copies
que personne ne peut ouvrir sans le code, pas même un nœud compromis.

Une copie contient chaque clé de données en usage au moment où elle a été faite. Après
avoir [remplacé la clé de données](securite.md#remplacer-la-cle-de-donnees), une nouvelle
copie est faite tout de suite. Les copies plus anciennes s'ouvrent toujours avec le même
code de récupération et contiennent ce qui était enregistré à l'époque.

## Il reste un contrôleur

Avec trois contrôleurs, OpsTend continue de fonctionner quand l'un est perdu. Quand deux
ont disparu, le dernier ne peut pas décider seul : rien ne peut être modifié, et
l'application le dit.

Si les autres reviennent, attendez-les ; il n'y a rien à faire. S'ils ont **disparu pour
de bon**, exécutez ceci sur le contrôleur qui tourne encore :

```sh
sudo systemctl stop opstend
sudo opstend recovery quorum
sudo systemctl start opstend
```

- Il garde tout ce dont ce nœud avait connaissance, y compris les tâches qui attendent
  leur heure. Les tâches en cours sont marquées comme échouées.
- Les modifications que seuls les contrôleurs perdus avaient acceptées sont perdues.
- Il refuse tant qu'un autre contrôleur répond encore.
- Il refuse aussi quand ce nœud ne détient pas la clé de certains secrets enregistrés.
  Cela ne peut arriver qu'à un contrôleur qui était absent pendant que la [clé de données
  était remplacée](securite.md#remplacer-la-cle-de-donnees). Exécutez-le sur un autre
  contrôleur survivant, ou restaurez à partir d'une copie.
- Une fois de nouveau aux commandes, OpsTend refait des autres des votants s'ils
  reviennent.

Si les machines qui gardaient les sauvegardes des applications ont aussi disparu, les
copies [hors du parc](sauvegardes.md#hors-du-parc) ramènent les données.

## Il ne reste aucun contrôleur

Il vous faut une copie et le code de récupération. Prenez le fichier `.opr` le plus
récent du dossier `recovery` de n'importe quel nœud qui a survécu, utilisez celui que
vous avez téléchargé, ou récupérez-le dans le stockage hors du parc avec
[restic](https://restic.net) (`apt install restic`, ou le paquet de votre distribution) –
le mot de passe du dépôt est celui qu'OpsTend a affiché lors de la configuration :

```sh
# S3: also AWS_ACCESS_KEY_ID and AWS_SECRET_ACCESS_KEY; SFTP: -r sftp:user@host:/path
export RESTIC_REPOSITORY=s3:https://s3.example.com/bucket/prefix RESTIC_PASSWORD=…
restic restore latest --tag opstend-state --target /root/opstend-copy
find /root/opstend-copy -name 'opstend-state-*.opr'
```

1. Installez OpsTend sur une machine neuve comme d'habitude. **Ne le configurez pas**
   dans le navigateur.
2. Voyez ce qu'est la copie, sans code : `opstend recovery show opstend-state-….opr`
3. Restaurez-la. Nommez l'un des contrôleurs perdus ; la nouvelle machine prend sa place,
   pour que les machines survivantes la reconnaissent :

   ```sh
   sudo systemctl stop opstend
   sudo opstend recovery restore opstend-state-….opr --as <name of a lost controller>
   sudo systemctl start opstend
   ```

   Il demande le code de récupération. `--code-file` le lit plutôt dans un fichier.
4. Connectez-vous avec votre compte comme avant.

À quoi vous attendre :

- Les machines qui ont survécu se reconnectent d'elles-mêmes. Le VPN d'OpsTend revient
  sur la nouvelle machine avec les mêmes clés et la même adresse. Si votre routeur
  redirige le port du VPN vers une adresse fixe, faites-le pointer vers la nouvelle
  machine, ou donnez à la nouvelle machine l'ancienne adresse.
- Les tâches planifiées sont **annulées** : elles ont pu s'exécuter depuis la copie.
- Les applications qui étaient sur la machine perdue sont affichées comme en panne.
  **OpsTend ne les démarre pas avec des données vides.** Restaurez chacune à partir
  d'une sauvegarde sur une machine qui a survécu (ouvrez l'application, **Sauvegardes**).
  Celles de la machine que la nouvelle a remplacée disent que leurs données ne sont plus
  sur leur hôte : ramenez leur copie la plus récente depuis l'extérieur du parc
  (**Paramètres → Hors site**) si aucune machine n'en a gardé une, puis restaurez-la.
  Testé le 2 décembre 2026 : un site entier perdu, OpsTend et une application restaurés
  sur une machine neuve à partir des copies extérieures.
- Les sauvegardes faites après la copie ne sont pas listées. La copie a au plus dix
  minutes de retard sur la dernière modification, si l'enregistrement a fonctionné.

## Pourquoi des contrôleurs qui reviennent ne peuvent pas reprendre la main

Les contrôleurs abandonnés ne le savent pas. Deux d'entre eux ensemble seraient encore
une majorité de l'*ancien* cluster. C'est pourquoi chaque reprise commence un nouvel
**historique**, un numéro que porte chaque message entre les nœuds :

- les messages d'un historique plus ancien sont refusés ;
- un nœud qui entend parler d'un historique plus récent cesse aussitôt de voter et
  reprend cet historique, avec toutes ses données, dès que son leader l'atteint ;
- de deux reprises, c'est la plus récente qui compte.

Un cas qu'aucun logiciel ne peut empêcher : si les anciens contrôleurs revenus peuvent
s'atteindre entre eux mais **pas** le contrôleur restauré, ils fonctionnent comme
l'ancien cluster jusqu'à ce qu'ils l'atteignent. Ce qu'ils décident pendant ce temps est
abandonné. N'exécutez `recovery quorum` que quand les autres ont vraiment disparu, ou
éteignez-les.

## S'y exercer

Une sauvegarde ne vaut que ce que vaut la dernière fois où elle a fonctionné.
`opstend recovery show FILE --open` demande le code et vérifie que la copie s'ouvre. Il
ne change rien.

Les deux voies ont été testées sur des machines virtuelles du lab le 30 novembre 2026 :
deux contrôleurs sur trois éteints et récupérés, puis rallumés ; et les trois
contrôleurs perdus, restaurés sur une nouvelle machine à partir d'une copie détenue par
une machine d'un autre site, avec les données des applications ramenées depuis les
sauvegardes.
