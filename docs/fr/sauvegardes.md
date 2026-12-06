# Sauvegardes des applications

[English](../backups.md) · [Deutsch](../de/backups.md) · **Français** · [Italiano](../it/backup.md) · [Español](../es/copias-de-seguridad.md)

OpsTend sauvegarde les données de chaque application installée dont l'adaptateur marque
des données à conserver, prouve que les sauvegardes se restaurent, et peut ramener une
application à n'importe laquelle d'entre elles.

## Ce qui se passe, et quand

| | Par défaut |
| --- | --- |
| À quelle fréquence | chaque nuit (entre 01:00 et 05:00 dans le fuseau horaire de la fenêtre de maintenance) |
| Où | sur un autre hôte en bonne santé : celui qui garde déjà les sauvegardes précédentes, sinon un hôte du même site |
| Combien de temps | les 3 sauvegardes planifiées les plus récentes ; 1 d'avant une restauration ; les manuelles jusqu'à ce que vous les supprimiez. La sauvegarde la plus récente qui a réussi un test de restauration reste toujours |
| Test de restauration | la sauvegarde la plus récente une fois par semaine |

Modifiez cela par application sous **Sauvegardes** sur sa page. Une sauvegarde en retard
de plus d'un intervalle, par exemple parce que les machines étaient éteintes la nuit,
s'exécute tout de suite. Les sauvegardes planifiées et les tests suivent les règles
d'automatisation (catégorie *backup*, automatique par défaut) ; l'arrêt d'urgence les
arrête.

## Comment une sauvegarde est faite

1. Les données sont copiées pendant que l'application tourne.
2. L'application s'arrête, seul ce qui a changé depuis l'étape 1 est copié, et elle
   redémarre.

La copie est donc cohérente, aussi pour les bases de données, et l'arrêt est court :
0,8 seconde pour une base Postgres de 67 Mo dans le lab. La durée augmente avec ce qui
change pendant la première copie et avec le nombre de fichiers.

## Le test de restauration

Une sauvegarde ne compte qu'une fois restaurée. Le test démarre l'application à partir de
la sauvegarde dans un **bac à sable isolé** : aucun port ouvert, aucun appareil, aucun
réseau local, rien de l'hôte ni des autres applications. Il atteint ce que l'application
atteint en exploitation et rien de plus, comme la copie sur laquelle une [mise à
jour](mises-a-jour-applications.md#ce-que-la-copie-peut-atteindre) est essayée : une
application sans internet n'en a pas dans le test, une application avec une liste
autorisée reçoit la même liste par un proxy sortant qui lui est propre. Le test d'une
application qui peut envoyer des e-mails par un hôte autorisé pourrait donc en envoyer
aussi. Il reçoit une copie des téléchargements de l'application (volumes avec
`backup: false`) et attend un premier démarrage qui prend du temps. Les vérifications de
l'application doivent réussir et ses conteneurs doivent rester en marche. Un test échoué
montre ce qu'a dit le journal de l'application et reste sous **Exploitation → Nécessite
votre intervention** jusqu'à ce qu'un test plus récent réussisse ou que vous supprimiez
cette sauvegarde.

Le test planifié prend la sauvegarde la plus récente de l'application telle qu'elle
tourne maintenant, jamais une sauvegarde qu'une mise à jour a faite pour elle-même. Il ne
tourne jamais en même temps qu'une autre tâche sur la même application : un test qui
tombe pendant une mise à jour ou un déplacement l'attend, et une mise à jour ou un
déplacement attend un test en cours. Quand le test en attente trouve sa sauvegarde
supprimée, ou l'application sur d'autres images que la sauvegarde, il est **ignoré** et
la tâche dit pourquoi (*Ignoré : l'application a été mise à jour après cette sauvegarde ;
sa prochaine sauvegarde sera testée.*). Un test ignoré n'est pas un échec ; la sauvegarde
suivante est testée.

## Restaurer

**Restaurer** sauvegarde d'abord les données du jour, puis remet les données *et la
version* de l'application telles qu'elles étaient dans la sauvegarde. Si cela échoue,
OpsTend revient aux données et à la version du jour. L'emplacement (hôte, adresse, règles
réseau, appareils) reste tel qu'il est maintenant.

Si toutes les données d'une application ont disparu de son hôte (un disque remplacé, une
machine reconstruite), il n'y a rien à sauvegarder d'abord, et la restauration se fait
sans cela. OpsTend ne recrée jamais des volumes de données manquants : une réparation ou
un redéploiement s'arrête et vous demande de restaurer, car une application aux données
vides aurait l'air en bonne santé et serait sauvegardée par-dessus les bonnes sauvegardes.

Ce sont les sauvegardes de vos applications. L'état d'OpsTend lui-même a [ses propres
copies](reprise-apres-sinistre.md) ; avec un stockage hors du parc configuré, sa copie la
plus récente – chiffrée pour le code de récupération – y part aussi, marquée
`opstend-state`.

## Hors du parc

Les sauvegardes sur vos propres machines n'aident pas quand toutes sont perdues, brûlent
ou sont volées. Sous **Paramètres → Hors site**, OpsTend copie la sauvegarde la plus
récente de chaque application vers un stockage ailleurs, avec [restic](https://restic.net) :

- **Chiffrée avant de partir.** Un nouveau dépôt reçoit un mot de passe créé par OpsTend
  et affiché une fois ; gardez-le avec votre [code de
  récupération](reprise-apres-sinistre.md). Avec lui, restic lit les copies même sans
  OpsTend. OpsTend le garde avec ses propres données d'accès, pour pouvoir aussi restaurer OpenBao depuis là.
- **Seul ce qui est nouveau est envoyé**, et les données identiques sont stockées une
  seule fois.
- **S3** (AWS et services compatibles comme Garage ; n'indiquez une région que si votre
  fournisseur en demande une) ou **SFTP**. Pour SFTP, vous saisissez la clé d'hôte du
  serveur (`/etc/ssh/ssh_host_ed25519_key.pub` sur le serveur) : OpsTend ne se connecte
  qu'à un serveur qui a exactement cette clé.
- **Combien de temps :** par application, un nombre de copies quotidiennes,
  hebdomadaires et mensuelles (7, 4, 6 par défaut), indépendamment de ce qui reste sur
  vos machines ; les deux plus récentes restent toujours.
- **Quelles machines :** seules les vôtres copient les sauvegardes vers l'extérieur. Une
  [machine gérée](securite.md#ce-que-detient-une-machine-geree) ne reçoit jamais les
  identifiants du stockage ; les sauvegardes sont donc gardées sur vos propres machines
  tant qu'un stockage extérieur est configuré.

Chaque copie est une tâche comme une autre, s'exécute d'elle-même sous la règle
*backup*, et une copie échouée est réessayée après six heures et affichée sous
**Exploitation**.

**Récupérer des données :** **Paramètres → Hors site → Ce qui existe → Consulter** liste
chaque copie, aussi celles qu'OpsTend ne liste plus. **Récupérer** en place une sur l'une
de vos machines ; ensuite **Restaurer** sur la page de l'application. Si une application
a disparu, installez-la d'abord à nouveau.

**Configuration la plus sûre :** donnez à OpsTend une clé qui peut écrire mais pas
supprimer, et activez le verrouillage d'objets (object lock) pour le bucket. Alors même
quelqu'un qui prend le contrôle de l'une de vos machines ne peut pas détruire les copies
plus anciennes. L'élagage échoue alors (et le dit dans le journal) ; laissez plutôt le
stockage faire expirer les anciens objets.

## Où sont les fichiers

Sur l'hôte qui les garde, sous `/var/lib/opstend-backups/<application>/<backup>/`, un
dossier par volume de données, lisible par root uniquement. Les fichiers portent les
identifiants d'utilisateur de l'intérieur du conteneur, donc une sauvegarde peut être
restaurée sur n'importe quel hôte.

## Limites aujourd'hui

- Sur vos propres machines, une sauvegarde **n'est pas chiffrée au repos** : quiconque
  est root sur l'hôte qui la garde peut la lire. Les copies hors du parc sont chiffrées.
- Sur vos machines, chaque sauvegarde est une copie complète : trois sauvegardes de 10 Go
  occupent 30 Go (seules les copies extérieures sont incrémentielles). OpsTend ne vérifie
  pas encore l'espace libre avant de commencer ; une sauvegarde qui en manque échoue et
  est supprimée.
- Avec un seul hôte, les sauvegardes restent sur cet hôte et ne survivent pas à sa perte
  si elles ne sont pas copiées à l'extérieur.
- Seuls les volumes de données que l'adaptateur marque sont couverts. Les machines
  virtuelles et les conteneurs que vous gérez dans Proxmox y ont leur propre tâche de
  sauvegarde.
- Quand un hôte tombe en panne, les applications peuvent [démarrer
  ailleurs](../resilience.md) à partir de ces sauvegardes.
