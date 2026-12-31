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

**Ensuite OpsTend vérifie que l'application a redémarré**, pendant 30 secondes au plus :
chaque conteneur doit être vu en marche trois fois de suite sans avoir redémarré entre-temps.
Sinon, la sauvegarde est tout de même conservée, complète et restaurable, et la tâche échoue
en disant que l'application est arrêtée. Son état de santé le montre aussitôt, et elle n'est
pas sauvegardée à nouveau pour cela. La copie à l'extérieur suit comme d'habitude.

**Si l'autre hôte est absent un moment**, par exemple parce qu'OpsTend y redémarre pour
sa propre mise à jour, la même copie est refaite depuis le début. Tant que l'application
fonctionne, OpsTend réessaie pendant 10 minutes. Quand elle est arrêtée pour la dernière
copie, il y a une seule limite pour tout l'arrêt et tous ses volumes : dès qu'un essai
échoue, OpsTend lance de nouveaux essais pendant 2 minutes et pas davantage, et un essai en
cours n'est pas interrompu. L'arrêt peut durer ces 2 minutes plus la copie elle-même.
L'application redémarre alors comme avant, et la tâche dit que la copie n'a pas eu lieu. Il
en va de même quand une application passe sur un autre hôte.

Quand aucun autre hôte ne peut garder une sauvegarde, elle reste sur l'hôte de
l'application. La tâche qui l'a faite le dit dans son résultat, et si le second hôte est
seulement absent ou s'il n'y en a pas. La section **Sauvegardes** de l'application dit la
même chose. Une telle sauvegarde ne survit pas à la perte de cette machine.

Si un emplacement de stockage extérieur prend la copie de lui-même, la tâche indique à la place que la copie suit.

Pendant qu'OpsTend arrête son propre OpenBao pour une sauvegarde ou une mise à jour, les tâches qui ont besoin d'un secret attendent pour démarrer, et cette tâche attend celles qui sont déjà en cours (2 heures au plus).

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

**Maintenu sain.** Après chaque sauvegarde, restic vérifie le dépôt sur l'hôte qui la
garde : sa structure et la présence des données, sans les relire. Un dépôt endommagé accepte
une nouvelle sauvegarde sans rien dire et omet ce qu'il croit déjà contenir ; sans la
vérification, cette sauvegarde semblerait réussie alors qu'il lui manquerait des données.
Supprimer une sauvegarde, à la main ou parce qu'elle est plus ancienne que ce qui est gardé,
retire son instantané et les données qu'aucune autre sauvegarde n'utilise. Le test de
restauration lit les données de la sauvegarde elle-même.

**Un dépôt endommagé est mis de côté.** Si la vérification après une sauvegarde trouve le
dépôt endommagé sur l'hôte qui le garde, OpsTend le renomme tel quel
(`.repository-damaged-<time>`), en crée un nouveau et y écrit en entier la sauvegarde la
plus récente à partir de `.current/` : l'application n'est pas arrêtée une nouvelle fois. La
page de l'application et une notification indiquent la machine et la place qu'occupe
l'ancien, et le journal d'audit le consigne. Les sauvegardes plus anciennes y sont toujours
lues. Aucune règle n'en supprime rien ; vous pouvez les supprimer une par une, ou toutes à la
fois avec **Supprimer les sauvegardes endommagées**, qui indique celles qui n'existent que
là.

La sauvegarde échoue au contraire, sans rien déplacer, quand la place manque pour une
sauvegarde entière à côté de l'ancien dépôt, ou quand le dépôt est de nouveau endommagé dans
les 30 jours (même si vous avez
supprimé l'ancien) : le disque de cette machine est alors probablement défaillant. Vérifiez-le, ou
gardez les sauvegardes sur une autre machine ou dans un emplacement de stockage. Un hôte qui
exécute encore une version plus ancienne d'OpsTend ne vérifie pas de cette façon ; tant qu'il
n'est pas à jour, OpsTend n'y supprime rien d'ancien de lui-même et le dit.

Si vous avez vérifié ou réparé le disque, son câble ou la mémoire, choisissez sur la page de
l'application **J'ai vérifié le disque : commencer un nouveau dépôt** et approuvez la tâche :
un nouveau dépôt est commencé, l'endommagé est conservé et l'application est sauvegardée
aussitôt.

**Rien d'ancien n'est supprimé tant qu'un dépôt ne passe pas la vérification.** Avant
qu'OpsTend supprime de lui-même d'anciennes sauvegardes, sur l'hôte qui les garde ou dans un
emplacement de stockage, restic vérifie le dépôt : sa structure et la présence des données,
sans les relire. Dans un dépôt endommagé, restic supprimerait des sauvegardes plus
anciennes, peut-être les dernières complètes, et il peut manquer des données aux plus
récentes bien qu'elles aient été annoncées comme réussies. Rien n'est donc supprimé, et
OpsTend le dit jusqu'à ce qu'une vérification réussisse : sur la page de l'application
(hôte qui garde), sous **Réglages → Stockage** (emplacements de stockage) et par une
notification, à nouveau chaque semaine. Le dépôt prend entre-temps plus de place. Un dépôt
seulement utilisé ou injoignable n'est pas dit endommagé ; rien n'est supprimé tant qu'il
n'a pas pu être vérifié. Vous pouvez toujours supprimer vous-même une sauvegarde. La vérification prend du temps quand le stockage est loin :
en SFTP avec un aller-retour de 100 ms, elle a duré environ 110 secondes, quelle que soit la
taille, à peu près autant que la suppression elle-même.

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

La restauration ramène les données et le logiciel, jamais plus d’accès qu’aujourd’hui : qui
peut atteindre l’application (ports, noms d’hôte, règles réseau et ce qui a été fermé), ce
que le pare-feu laisse passer et les clés des services utilisés restent ceux d’aujourd’hui.
Un port que seule l’ancienne version possède reçoit au plus ce qu’une nouvelle installation
lui donnerait. Une application que vous avez arrêtée ne tourne que le temps de la
vérification, puis est de nouveau arrêtée.

Si toutes les données d'une application ont disparu de son hôte (un disque remplacé, une
machine reconstruite), il n'y a rien à sauvegarder d'abord, et la restauration se fait
sans cela. OpsTend ne recrée jamais des volumes de données manquants : une réparation ou
un redéploiement s'arrête et vous demande de restaurer, car une application aux données
vides aurait l'air en bonne santé et serait sauvegardée par-dessus les bonnes sauvegardes.

**Restaurer l'OpenBao d'OpsTend lui-même.** Les données d'accès enregistrées après la
sauvegarde seraient perdues alors qu'OpsTend continue de pointer vers elles. À côté de la
liste des sauvegardes, vous choisissez ce qu'elles deviennent, et la question que vous
approuvez nomme les entrées :

- **réécrire les entrées nouvelles et modifiées** (par défaut) : elles restent telles
  qu'elles sont maintenant.
- **réécrire seulement les nouvelles entrées** : ce que la sauvegarde contient reprend la
  valeur de la sauvegarde. Choisissez ceci quand une valeur a été écrasée par erreur.
- **comme au moment de la sauvegarde** : rien n'est réécrit.

OpsTend lit ces entrées avant la restauration, ne les garde qu'en mémoire et écrit ce qui
diffère dès qu'OpenBao est de nouveau ouvert ; d'ici là aucun secret n'y est pris. Les
entrées supprimées depuis la sauvegarde reviennent. Seules les entrées gérées par OpsTend
sont comparées. Les programmes extérieurs à OpsTend dont l'accès a été créé ou renouvelé
depuis la sauvegarde ne peuvent plus se connecter ; la question les nomme, donnez-leur-en
un nouveau. Si OpenBao est descellé à la main, quelqu'un doit le faire dans la demi-heure.
Si rien n'a pu être réécrit, la page de l'application nomme les entrées : restaurez la
sauvegarde faite avant cette restauration pour les récupérer. Pendant ce temps, OpsTend
n'enregistre rien dans OpenBao et le dit à qui essaie ; ce qu'un autre programme y
enregistre alors peut être perdu.

Ce sont les sauvegardes de vos applications. L'état d'OpsTend lui-même a [ses propres
copies](reprise-apres-sinistre.md) ; avec un stockage hors du parc configuré, sa copie la
plus récente – chiffrée pour le code de récupération – y part aussi, marquée
`opstend-state`.

## Hors du parc

Le Directory qu'OpsTend exécute dans sa propre VM va aussi aux emplacements de stockage :
la sauvegarde nocturne des données et la copie hebdomadaire de son état complet (avec les
clés de l'autorité de certification ; il s'arrête un court instant pour cela). Pour revenir :
d'abord **Ce qui existe → Récupérer**, puis exécutez le Directory dans sa propre VM depuis
cette copie, avec le même nom et la même adresse. OpsTend ne sauvegarde pas un Directory
qu'il n'exploite pas.
Le [Directory dans sa propre VM](../managed-directory.md#the-whole-state) (en anglais).

Les sauvegardes sur vos propres machines ne servent à rien quand elles sont toutes perdues,
brûlent ou sont volées. Sous **Paramètres → Stockage**, vous tenez une liste
d'**emplacements de stockage**, et la sauvegarde la plus récente de chaque application est
copiée vers chacun des emplacements que vous choisissez comme **cibles de sauvegarde**,
avec [restic](https://restic.net) :

- **Chiffrée avant de partir.** Le premier emplacement reçoit un mot de passe de dépôt
  créé par OpsTend et affiché une seule fois ; conservez-le avec votre [code de
  récupération](reprise-apres-sinistre.md). Tous les emplacements partagent ce mot de
  passe : un seul, à côté du code de récupération, suffit. Avec lui, restic lit les
  copies même sans OpsTend. OpsTend le garde avec ses propres données d'accès, pour
  pouvoir aussi restaurer OpenBao à partir de là. Un emplacement qui contient déjà un
  dépôt demande à la place le mot de passe de ce dépôt.
- **Seul ce qui est nouveau est envoyé**, et les données identiques ne sont stockées
  qu'une fois.
- **Six types d'emplacement :**
  - **S3** : AWS et services compatibles comme Garage ; indiquez une région seulement si
    votre fournisseur en demande une.
  - **SFTP** : vous saisissez la clé d'hôte du serveur
    (`/etc/ssh/ssh_host_ed25519_key.pub` sur le serveur) ; OpsTend ne se connecte qu'à un
    serveur qui a exactement cette clé.
  - **WebDAV** : un serveur comme Nextcloud ou ownCloud ; utilisez un mot de passe
    d'application si le serveur en propose un. Sans https, le formulaire avertit que le
    mot de passe circule en clair.
  - **rclone** : collez un remote tel que `rclone config show` l'affiche, pour tout
    stockage en ligne que rclone atteint. Les options qui lancent des programmes ou lisent
    des fichiers de la machine, et les types qui mènent au disque de la machine
    (`local`, `alias`, `union` et semblables), sont refusés ; le message nomme la clé ou le
    type.
  - **Internxt** : l'adresse e-mail du compte, son mot de passe et un dossier. Si le
    compte utilise la connexion en deux étapes, OpsTend demande un code une fois. Il faut
    une offre Internxt qui autorise rclone. **Internxt est construit et testé par des
    tests unitaires, mais il n'a pas encore été essayé avec un vrai compte.** Internxt
    délivre un nouveau jeton à chaque appel ; OpsTend n'exécute donc qu'une opération à la
    fois sur un tel emplacement et garde le jeton le plus récent. S'il est perdu, OpsTend
    se reconnecte de lui-même, ou demande le code de la connexion en deux étapes sous
    **Se reconnecter** pendant que les autres cibles continuent.
    Une autre voie est le serveur WebDAV propre à Internxt, une application du catalogue
    (« Internxt WebDAV ») : ajoutez-la, puis saisissez-la comme emplacement **WebDAV** avec
    le port et l'adresse que donne son action « Afficher les données de connexion », et le
    nom d'utilisateur et le mot de passe de sa page sous « Secrets générés » (bouton
    « Afficher » ; l'affichage est consigné dans le journal d'audit). Toutes les copies
    passent alors par la machine qui l'exécute, et l'image place le mot de passe Internxt
    sur une ligne de commande dans son propre conteneur. La voie directe ci-dessus reste
    la recommandée.
  - **Serveur REST** : un serveur REST de restic (`rest-server`) joint en https, avec un
    utilisateur et un mot de passe, et le certificat du serveur s'il ne vient pas d'une
    autorité connue. Le plus sûr : `--append-only` sur le serveur ; alors personne qui
    prend le contrôle d'une machine ne peut supprimer les copies plus anciennes.
- **Testé avant d'être gardé.** Quand vous ajoutez ou modifiez un emplacement, il est
  testé depuis chacune de vos machines qui peuvent copier, et gardé si au moins une
  l'atteint. La liste indique par emplacement s'il a été atteint, combien de machines
  l'atteignent, quand il a été essayé la dernière fois et, là où le stockage peut le dire,
  la place libre. **Tester maintenant** répète le test ; chaque emplacement est aussi
  testé une fois par jour. Une sauvegarde est gardée sur une machine qui atteint toutes
  les cibles de l'application, quand il y en a une.
- **Cibles de sauvegarde, chacune avec sa propre conservation.** Les cibles de sauvegarde
  forment une liste ordonnée ; chacune garde son propre nombre de copies quotidiennes,
  hebdomadaires et mensuelles (7, 4, 6 par défaut), indépendamment de ce qui reste sur vos
  machines ; les deux plus récentes restent toujours. Une cible en panne ne retient pas
  les autres et est retentée après six heures. Un emplacement qui refuse la suppression
  (**Ce stockage refuse la suppression**, pour un serveur en ajout seul ou une clé qui ne
  peut pas supprimer) n'est jamais éclairci par OpsTend ; c'est le serveur qui décide
  combien de temps les copies restent. Un emplacement qui est une cible de sauvegarde ne
  peut être retiré qu'une fois sorti des règles.
- **Par application :** sur la page de l'application, sous **Sauvegardes**, **Copies hors
  du parc** vaut *vers toutes les cibles de sauvegarde*, *aucune* ou *seulement vers le
  stockage choisi*.
- **Quelles machines :** seules les vôtres copient les sauvegardes vers l'extérieur. Une
  [machine gérée](securite.md#ce-que-detient-une-machine-geree) ne reçoit jamais les
  identifiants du stockage ; les sauvegardes sont donc gardées sur vos propres machines
  tant qu'un stockage externe est configuré.
- **Avertissements :** la page le dit quand les copies vers une cible n'ont pas
  fonctionné pendant un jour, et quand moins d'un dixième d'un emplacement est libre.
- **Avant cette page :** un parc qui avait une cible S3 ou SFTP la garde de lui-même comme
  premier emplacement et première cible de sauvegarde ; rien n'est recopié. `/api/offsite`
  répond comme avant pour cette cible.

Chaque copie est une tâche comme les autres, s'exécute d'elle-même selon la règle
*backup*, et une copie échouée est affichée sous **Opérations**. L'état propre d'OpsTend
va aussi vers chaque cible de sauvegarde.

**Récupérer des données :** **Paramètres → Stockage → Ce qui existe** : choisissez
l'emplacement, puis **Consulter** liste chaque copie, même celles qu'OpsTend ne liste plus.
**Récupérer** en place une sur l'une de vos machines ; ensuite **Restaurer** sur la page de
l'application. Si une application a disparu, réinstallez-la d'abord. Une copie ramenée est
une sauvegarde à part entière (*Ramenée de l'extérieur*), à côté de la sauvegarde dont elle
provient si celle-ci est encore conservée, qui reste telle quelle. Sur une machine neuve
sans OpsTend, la [reprise après sinistre](reprise-apres-sinistre.md) lit chaque type
d'emplacement.

**Configuration la plus sûre :** donnez à OpsTend une clé qui peut écrire mais pas
supprimer, et activez le verrouillage d'objets (object lock) du bucket (ou lancez le
serveur REST en ajout seul). Alors même quelqu'un qui prend le contrôle d'une de vos
machines ne peut pas détruire les copies plus anciennes. L'éclaircissement échoue alors
(et le dit dans le journal) tant que vous ne marquez pas l'emplacement comme refusant la
suppression ; laissez plutôt le stockage faire expirer les anciens objets.

### Une copie endommagée

OpsTend vérifie le dépôt d'un emplacement de stockage après chaque copie qu'il y envoie,
y compris un dépôt où il n'a pas le droit de supprimer : sa structure et la présence des
données, sans les relire. Quand cette vérification, ou la relecture d'une copie, trouve un
dommage, chaque copie à cet endroit dit ce que cela signifie pour elle, sur la page de
l'application et dans **Paramètres → Stockage** :

- *Touchée par le dommage à cet endroit* : elle contient des données perdues ou fausses.
  Une sauvegarde touchée dès son envoi est signalée comme échouée.
- *Non atteinte par le dommage trouvé (non relue)* : rien du dommage trouvé n'en fait
  partie. Seule sa vérification dit si toutes ses données se relisent.
- *Relue et entière, bien que le stockage y soit endommagé* : chacun de ses fichiers a été
  restauré et vérifié. La relecture d'une copie dans un dépôt endommagé la lit en entier ;
  elle demande pendant ce temps sa taille en place libre sur la machine.
- *Étendue du dommage inconnue* : le dommage ne permet pas à restic de dire quelles copies
  il touche.

Une notification nomme les applications, et les pages de restauration ne comptent ni une
copie touchée ni une copie d'étendue inconnue. Les autres emplacements ne sont pas touchés.

1. **La voie simple :** sous **Réglages → Stockage**, choisissez **Commencer un nouveau
   dossier** sur cet emplacement et approuvez la tâche. OpsTend crée dans le dossier
   endommagé un dossier nommé d'après le jour, le met à sa place parmi les cibles de
   sauvegarde, y copie aussitôt son propre état et renvoie la sauvegarde la plus récente de
   chaque application. La tâche indique environ quel volume cela représente ; tant que vous
   n'avez pas retiré l'ancien emplacement, les deux occupent de la place chez le
   fournisseur. L'ancien emplacement ne reçoit plus de copie ni de rappel ; ce qui s'y
   trouve peut toujours être rapatrié. En le retirant, les copies qui n'existent que là
   sont indiquées. Le nouveau dossier se
   trouve dans l'ancien : ne supprimez jamais tout l'ancien dossier chez le fournisseur,
   sinon les nouvelles copies disparaissent aussi. La tâche et le retrait nomment le nouveau
   dossier. Pour Internxt, ou si le fournisseur n'autorise pas d'autre
   dossier, ajoutez vous-même un nouvel emplacement et faites-en la cible de sauvegarde.
2. **Seulement s'il vous faut une copie plus ancienne qui n'existe nulle part ailleurs,**
   réparez le dépôt endommagé avec restic et le mot de passe du dépôt. La première commande
   nomme les fichiers endommagés (prenez l'identifiant complet qu'elle affiche) :

   ```sh
   restic -r <repository> check --read-data
   restic -r <repository> repair packs <pack-id>
   restic -r <repository> repair snapshots --forget
   ```

   Il **manque** à une copie réparée ce qui était endommagé. Pour les copies envoyées par cette
   version d'OpsTend, la relecture le remarque et le dit ; pour les plus anciennes, elle ne
   le peut pas : vérifiez après la restauration que l'application a toutes ses données. Dès que
   le dépôt passe à nouveau la vérification, les anciennes copies sont de nouveau supprimées
   comme d'habitude, y compris d'anciennes encore complètes. Copiez-les d'abord ailleurs si
   vous en avez besoin.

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

## Applications dans des conteneurs Proxmox

Les données d'un conteneur Proxmox ne peuvent être lues que lorsqu'il est arrêté. Une telle
application **reste donc arrêtée pendant toute la copie** d'une sauvegarde ou d'un changement
d'environnement d'exécution ; l'aperçu indique pour combien de temps environ. Sa première
sauvegarde automatique attend la nuit. Si la copie s'interrompt, l'application est redémarrée.

Une mise à jour est d'abord essayée sur une copie, et le test de restauration fonctionne, dans un **bac à sable étanche** : les conteneurs d'essai n'ont pas de carte réseau. LXC donne à chacun un réseau vide à lui et un câble vers un espace de noms réseau créé pour cet essai, qui contient un pont et rien d'autre : aucune interface du serveur, aucune route, aucun transfert. Ils se joignent donc entre eux et rien d'autre, même si le pare-feu Proxmox est désactivé. Cela est vérifié avant et après chaque démarrage ; si on ne peut pas le montrer, rien ne démarre. Un conteneur d'essai reçoit sa propre plage d'identifiants, son numéro et son adresse, les limites de mémoire, de processeur et de processus de l'application, et n'apparaît jamais dans les listes ni les sauvegardes. Un seul essai tourne à la fois sur un serveur, et aucun s'il laissait le serveur à court de mémoire ou de disque.

Les volumes que l'adaptateur exclut des sauvegardes (des téléchargements comme des modèles ou des médias) ne peuvent pas être lus pendant que l'application tourne. Dans une copie isolée, ils démarrent vides ; si la copie échoue alors, ce n'est pas non plus un verdict.

Une telle copie **n'atteint pas internet**, quels que soient les droits de l'application :

- Une application sans sortie est essayée comme les autres : si la copie échoue, la mise à jour s'arrête, et le test de restauration compte. L'offre propose alors de mettre à jour **sans essai** : aucune copie n'est créée, et c'est dit clairement.
- Une application qui a besoin d'internet peut échouer pour cette seule raison. Un tel échec n'est pas un verdict : la modification se poursuit, et la tâche dit que l'essai s'est fait sans accès à internet. Aucun test de restauration n'est proposé d'office pour elle.
- Si aucune copie ne peut être créée (pas assez de place, un serveur avec un OpsTend plus ancien), la tâche dit pourquoi.

C'est pourquoi la modification d'une application dans un conteneur Proxmox attend toujours une personne, qui l'approuve en sachant qu'elle se poursuit sans essai là où il n'est pas possible. La sauvegarde faite juste avant reste le moyen de revenir en arrière.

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
