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

1. Ce qui a changé depuis la sauvegarde précédente est copié pendant que l'application
   tourne.
2. L'application s'arrête, seul ce qui a changé depuis l'étape 1 est copié, et elle
   redémarre.
3. L'hôte qui garde les sauvegardes les enregistre avec [restic](https://restic.net), dans
   un dépôt propre à l'application. L'application tourne déjà de nouveau entre-temps.

La copie est donc cohérente, aussi pour les bases de données, et l'arrêt est court :
0,8 seconde pour une base Postgres de 67 Mo dans le lab. La durée augmente avec ce qui
change pendant la première copie et avec le nombre de fichiers.

**Chaque sauvegarde n'ajoute que ce qui a changé.** Seul ce qui a changé passe par le
réseau, et restic n'enregistre qu'une fois les données déjà présentes dans le dépôt. Sept
sauvegardes nocturnes d'un volume de 1,3 Go qui change peu occupent environ 1,3 Go dans
le dépôt (moins, car restic compresse) et 1,3 Go pour la sauvegarde la plus récente en
fichiers ordinaires (voir plus bas), plus ce qui a changé - pas sept fois 1,3 Go. À côté
de chaque sauvegarde, l'application montre la taille de ses données et la part
enregistrée pour la première fois. La première sauvegarde d'une application sur un hôte
envoie et enregistre tout ; de même la première après le déplacement de l'application
vers un autre hôte.

restic est installé à partir des paquets de l'hôte s'il manque. Un hôte de conservation
où il n'est pas disponible, ou qui fait tourner un OpsTend plus ancien, garde comme avant
des copies complètes en fichiers ordinaires.

**Chiffré.** Le dépôt est chiffré avec un mot de passe qu'OpsTend crée lors de la
première sauvegarde de l'application et garde scellé comme tout secret, dans son propre
stockage, même quand [OpenBao](secrets.md) garde les secrets de l'application. L'hôte qui
garde les sauvegardes ne le reçoit que pour une opération à la fois et ne l'enregistre
jamais : une sauvegarde qui n'est pas la plus récente ne peut donc pas être lue à partir
du seul disque de cet hôte.

**Maintenu sain.** Une fois par semaine, restic vérifie le dépôt après une sauvegarde ; un
dépôt endommagé fait échouer la sauvegarde, qui apparaît alors sous **Exploitation →
Nécessite votre intervention**. Supprimer une sauvegarde, à la main ou parce qu'elle est
plus ancienne que ce qui est gardé, retire son instantané et les données qu'aucune autre
sauvegarde n'utilise. Le test de restauration lit les données de la sauvegarde elle-même.

**Rien ne passe inaperçu.** À chaque sauvegarde, l'hôte qui les garde indique quelles
sauvegardes de l'application il détient sans qu'aucun enregistrement ne les nomme chez
lui. Chaque machine est aussi interrogée une fois par jour, et juste après le démarrage
d'OpsTend : même une machine qui ne garde plus de nouvelles sauvegardes, par exemple après
le déplacement de l'application. Celle dont l'enregistrement se trouve sur une autre
machine est un reste et est retirée. Tout le reste - par exemple après la restauration de
l'état d'OpsTend à partir d'une copie plus ancienne - apparaît comme *Trouvée sans
enregistrement* et est gardé jusqu'à ce que vous le supprimiez ; il ne peut pas être
restauré, car sa version n'est pas connue. Dès qu'une machine ne détient plus rien de
l'application, la dernière sauvegarde qu'elle gardait en fichiers ordinaires (`.current/`)
est retirée aussi.

**Retirer une application.** Si vous gardez ses données, ses sauvegardes, ses secrets et
son enregistrement restent aussi, pour qu'elle puisse revenir. Si vous la retirez avec ses
données, ses sauvegardes sur vos machines partent aussi : sur chaque machine qui en
détient une, même là où l'application n'a fait que tourner, avec leurs enregistrements et
leur mot de passe. Peu après, ses propres secrets partent aussi, où qu'ils soient gardés
(y compris dans OpenBao), et OpsTend oublie l'application. Une machine absente à ce moment
est vidée dès son retour ; d'ici là, aucune nouvelle sauvegarde d'une application du même
nom n'y est gardée. Les copies hors de la flotte restent ; supprimez-les là-bas si vous
n'en avez plus besoin. Les applications retirées avec leurs données par une version
antérieure sont traitées de la même façon une fois après la mise à jour.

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

Les téléchargements sont mesurés avant d'être copiés. Si une copie laissait à l'hôte
moins d'espace libre qu'il n'en garde pour ses applications (2 Go, ou un dixième du
système de fichiers si c'est plus), ou si la copie s'interrompt, les téléchargements ne
sont **pas mis à disposition** : le test restaure les données de la sauvegarde et vérifie
qu'elles sont revenues complètes, mais ne démarre pas l'application, qui ne ferait que
tout retélécharger sur le même hôte. La sauvegarde affiche alors **Données restaurées, non
démarrée**, et la tâche indique quels volumes sont revenus, leur taille, quels
téléchargements ont été laissés de côté et pourquoi (par exemple *Une copie nécessite
36.0 GB ; l’hôte a 20.0 GB de libre et en réserve 2.0 GB pour ses applications.*). Ce
n'est pas un échec : la sauvegarde n'a aucun défaut, mais son application n'a pas été
essayée. Le bac à sable ne reçoit jamais le volume de l'application elle-même, pas même en
lecture : l'application en service continue de servir et rien d'elle n'est modifié. Pour
retrouver le test complet, donnez à l'hôte la place d'une seconde copie des
téléchargements. Une [mise à jour](mises-a-jour-applications.md#comment-se-deroule-une-mise-a-jour)
ne peut pas non plus être essayée sans ses téléchargements ; une personne peut l'approuver
sans l'essai. Jusqu'à ce qu'un test ultérieur démarre de nouveau l'application, la
sauvegarde figure aussi sous **Exploitation → Analyses** : pas une perturbation, rien
d'urgent.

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
a disparu, installez-la d'abord à nouveau. Une copie ramenée est une sauvegarde à part
entière (*Ramenée de l'extérieur*), à côté de la sauvegarde dont elle a été faite si
celle-ci est encore gardée ; cette dernière reste telle quelle.

**Configuration la plus sûre :** donnez à OpsTend une clé qui peut écrire mais pas
supprimer, et activez le verrouillage d'objets (object lock) pour le bucket. Alors même
quelqu'un qui prend le contrôle de l'une de vos machines ne peut pas détruire les copies
plus anciennes. L'élagage échoue alors (et le dit dans le journal) ; laissez plutôt le
stockage faire expirer les anciens objets.

## Où sont les fichiers

Sur l'hôte qui les garde, sous `/var/lib/opstend-backups/<application>/`, lisible par root
uniquement :

- `.repository/` - le dépôt restic avec toutes les sauvegardes de l'application.
- `.current/` - la sauvegarde la plus récente en fichiers ordinaires, un dossier par
  volume de données. La sauvegarde suivante n'envoie que ce qui a changé depuis, et la
  plus récente est restaurée et testée d'ici sans être dépaquetée.
- `<backup>/` - une sauvegarde plus ancienne, dépaquetée du dépôt le temps d'être
  restaurée, testée ou copiée hors du parc, puis retirée. Les sauvegardes faites par
  OpsTend 1.0 et les copies ramenées de l'extérieur sont aussi de tels dossiers, chacun une
  copie complète ; elles sont restaurées telles quelles et disparaissent quand elles sont
  supprimées ou plus anciennes que ce qui est gardé.

Les fichiers portent les identifiants d'utilisateur de l'intérieur du conteneur, donc une
sauvegarde peut être restaurée sur n'importe quel hôte. L'hôte de l'application garde,
sous `.sent/`, la liste des fichiers (noms, tailles, dates ; aucun contenu) qu'il a
envoyés en dernier, pour savoir ce qui a changé à la sauvegarde suivante.

## Limites aujourd'hui

- La sauvegarde la plus récente est aussi gardée en fichiers ordinaires (`.current/`) :
  quiconque est root sur l'hôte qui la garde peut la lire, et elle occupe sa taille une
  deuxième fois à côté du dépôt. Les sauvegardes plus anciennes y sont chiffrées ; les
  copies hors du parc sont chiffrées.
- Restaurer ou tester une sauvegarde plus ancienne la dépaquette d'abord sur l'hôte qui la
  garde, ce qui demande sa taille en espace libre pendant ce temps. OpsTend ne vérifie pas
  l'espace libre avant de commencer ; une sauvegarde ou une restauration qui en manque
  échoue, et une sauvegarde échouée est supprimée.
- Avec un seul hôte, les sauvegardes restent sur cet hôte et ne survivent pas à sa perte
  si elles ne sont pas copiées à l'extérieur.
- Seuls les volumes de données que l'adaptateur marque sont couverts. Les machines
  virtuelles et les conteneurs que vous gérez dans Proxmox y ont leur propre tâche de
  sauvegarde.
- Quand un hôte tombe en panne, les applications peuvent [démarrer
  ailleurs](../resilience.md) à partir de ces sauvegardes.
