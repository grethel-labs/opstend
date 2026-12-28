# Mises à jour des applications

[English](../app-updates.md) · [Deutsch](../de/anwendungs-updates.md) · **Français** · [Italiano](../it/aggiornamenti-applicazioni.md) · [Español](../es/actualizaciones-aplicaciones.md)

OpsTend cherche des versions plus récentes des images que chaque application exécute
toutes les 6 heures par défaut (toutes les 1 à 24 heures, ou seulement sur demande :
`GET`/`PUT /api/catalog/look`), et quand vous appuyez sur **Rechercher de nouvelles
versions** sur sa page ; une recherche dans le catalogue
(`POST /api/catalog/published/look`) vérifie ensuite aussi toutes les applications en
service. Il les installe de façon sûre, et avec la règle *autonome* il les examine d'abord
sur une copie ([mises à jour autonomes](#mises-a-jour-autonomes)).

## Ce qui compte comme mise à jour

| Type | Signification | Installée |
| --- | --- | --- |
| Reconstruite | le même tag pointe maintenant vers une nouvelle image, souvent avec des correctifs de sécurité dans sa base | d'elle-même, dans la fenêtre de maintenance |
| Version corrective | `2.2.3` → `2.2.5` | d'elle-même, dans la fenêtre de maintenance |
| Version plus récente | `2.2` → `2.3` | après votre approbation |
| Nouvelle version majeure | `2.x` → `3.x` | seulement quand vous la choisissez vous-même |
| Plus récente que ce que l'adaptateur permet de lui-même | `2.2` → `2.3` quand son champ `update` vaut `patch` | seulement quand vous la choisissez vous-même |

Une version plus récente doit être un tag de **même forme et même variante** : `2.2.3`
peut devenir `2.2.5` ou `2.3.0`, jamais `2.4` ni `2.3.0-alpine`. Les préversions sont
ignorées. Jusqu'où les versions plus récentes vont d'elles-mêmes (`patch`, `minor`,
`none`) est fixé par le champ `update` de l'adaptateur. Avec `patch`, les versions plus
récentes sont tout de même affichées, pour que vous les choisissiez. Réglez **Installer
les mises à jour** de l'application sur *Toujours demander* ou *Ne pas proposer de
lui-même*. « D'elle-même » suit votre politique d'automatisation : la règle des
correctifs de sécurité pour les deux premiers types, la règle des mises à niveau (qui
demande par défaut) pour les versions plus récentes. L'arrêt d'urgence arrête les deux.

Chaque offre nomme l'image exacte : le tag **et le digest** vers lequel pointait le tag
quand OpsTend a regardé (`ghcr.io/acme/notes:2.3@sha256:…`). L'aperçu montre le début de
ce digest, et l'approbation couvre exactement ces octets. Si la vérification auprès du
registre trouve le tag sur un autre digest avant votre approbation, l'aperçu est périmé et
l'approbation est refusée ; si le tag a bougé après votre approbation, la mise à jour
s'arrête avant que quoi que ce soit ne change et le dit. Une image nommée par son digest
(celle de chaque service système) reste nommée ainsi après la mise à jour ; une image
nommée par son seul tag garde son tag et exécute le digest approuvé.

## Ce que contient une image nouvellement proposée

Une fois une offre enregistrée, OpsTend vérifie chaque image nouvellement proposée par un
registre, à la recherche de [secrets intégrés et de réglages de l'image](securite.md), en
arrière-plan, sur l'hôte de l'application. L'aperçu de la mise à jour dit ce qui a été
trouvé, pour ce condensat exactement : la règle, l'endroit dans l'image, la gravité et l'ID
de l'image, jamais une valeur ; et quels réglages le déploiement remplace ou limite.

**Bon à savoir :** l'hôte télécharge une image nouvellement proposée dès cette
vérification, pas seulement quand vous approuvez. Ce qui n'a été téléchargé que pour la
vérification est supprimé juste après (l'approbation la télécharge à nouveau), et une image
qu'un conteneur utilise n'est jamais supprimée. Chaque condensat est vérifié une fois par
plateforme, une image à la fois sur un hôte. La recherche suit le calendrier du catalogue.
Une vérification encore en cours, échouée ou impossible ne retient ni ne retarde jamais une
offre : l'aperçu dit que l'image n'a pas été vérifiée, et vous pouvez approuver quand même.
La mise à jour qu'OpsTend propose de lui-même attend la vérification, pour que la tâche que
vous approuvez dise ce que contient la nouvelle image ; au plus tard après la limite de
temps du scanner (45 minutes), elle est proposée sans résultat. Vous pouvez mettre à jour à
la main à tout moment. Une version construite à partir du code source est vérifiée à sa
construction, donc après que vous avez approuvé sa mise à jour. Une mise à jour d'adaptateur vers une version déjà construite dit ce que cette construction a trouvé dans ses images.

## Notes de version et avis de sécurité

Sous **Versions**, sur la page d'une application, chaque version proposée (sauf une
reconstruction) a ses **notes de version** : les publications du dépôt source de
l'application après la version en service et jusqu'à celle proposée, repliées, les plus
récentes en premier. Au-dessus, les **avis de sécurité** du logiciel de l'application
lui-même qui concernent la version en service.

**D'où vient la source.** De l'étiquette ou de l'annotation
`org.opencontainers.image.source` de l'image en service, lue dans son registre. Sans elle,
de `origin` ou de `homepage` de l'adaptateur quand ils nomment un dépôt public pris en charge, et
seulement pour le logiciel propre de l'adaptateur : l'adaptateur a un seul service, ou
l'image porte le nom du dépôt (une base de données à côté, non). Une étiquette qui nomme
un dépôt qui ne fait qu'empaqueter le logiciel n'est pas sa source : celles des images
officielles de Docker (`docker.io/library/…`, construites dans `docker-library/…` et des
dépôts semblables), `bitnami/containers`
et `linuxserver/docker-…`. L'adaptateur est alors consulté comme ci-dessus ; sinon la
carte dit que l'étiquette nomme un dépôt d'empaquetage.

Chaque version proposée (sauf une reconstruction) montre soit ses notes de version, soit
pourquoi il n'y en a pas : pas de source, un dépôt d'empaquetage, une source non prise en charge, un dépôt sans publications pour ces versions, pas encore lues pour cette version,
ou la raison de l'échec de la dernière recherche.

**Quelles publications appartiennent à une version.** Le tag d'une publication nomme une
version (`v1.2.3`, `1.2.3`, `release-1.2.3`, `app@1.2.3`) ; les préversions, les brouillons
et les tags qui ne sont pas des versions sont laissés de côté. Une version est comparée
aussi loin que le tag de l'image la nomme : après le tag `1` vient `2.0.0`, jusqu'au tag
`2` va chaque `2.x`. Avec plus de huit publications entre les deux, les sept plus récentes
et la première après la version en service sont montrées, et les autres sont comptées.

**Comment elles sont lues.** Le nœud meneur utilise les API de GitHub, GitLab.com et Codeberg. Sans compte, GitHub
autorise 60 requêtes par heure et par adresse. Ensuite, OpsTend lit les dix dernières
publications dans le flux Atom. Si les publications concernées n’ont pas de notes,
OpsTend cherche des titres de version dans `CHANGELOG.md`, `CHANGES.md` ou `HISTORY.md`
à la racine de la branche par défaut. Jusqu’à 400 réponses sont conservées six heures
dans `cache/upstream.json`. Les réponses de l’API GitHub sont vérifiées avec leur ETag.
Chaque requête est limitée à 15 secondes et à 4 Mo.

**Texte brut uniquement.** Les notes de version sont des textes écrits par d'autres.
OpsTend les garde en texte brut (le HTML du flux devient du texte), 20 000 caractères au
plus par publication avec un lien vers la suite, et ne les donne à un modèle que sous la règle *autonome*, coupées et isolées comme
données ([ce que Zorec peut faire](#ce-que-zorec-peut-faire)). L'app ne
les affiche jamais comme du HTML : elle montre une petite partie de leur Markdown avec ses
propres éléments (titres, listes, citations et encadrés de GitHub avec un libellé simple,
code, et liens uniquement vers des adresses https, qui montrent où ils mènent), et tout le
reste comme du texte.

**Lignes signalées.** Les lignes sont signalées par des règles fixes de mots-clés, sans
modèle ; le résumé des notes repliées dit ce qu'elles mentionnent :

| Signal | Une ligne mentionne (casse indifférente) |
| --- | --- |
| Changement incompatible | *breaking*, *backward(s) incompatible*, *incompatible*, *no longer supported*, *removed support*, *drop(ped/s) support*, *action required* |
| Migration | *migrate(s/d)*, *migration(s)*, *migrating*, *upgrade guide/notes/steps/instructions*, *schema change*, *manual step(s)/action/intervention*, *before upgrading* |
| Sécurité | *security*, un identifiant CVE ou GHSA, *vulnerab…*, *XSS*, *CSRF*, *SSRF*, *RCE*, *injection*, *exploit…* |

**Avis.** Pour la version en service, OpsTend demande au
[service de données de vulnérabilités](donnees-de-vulnerabilites.md) les avis de sécurité
publiés du dépôt sur GitHub et les entrées d'OSV pour le dépôt au tag de la version, et
compte une faille une seule fois. Le service interroge GitHub et api.osv.dev et garde
chaque réponse six heures ; OpsTend n'interroge aucun des deux lui-même. Chacun dit quelle version le corrige et si la version proposée le fait. Ils ne
sont associés qu'à une version **exacte** : l'étiquette
`org.opencontainers.image.version` de l'image quand elle concorde avec le tag, ou un tag à
trois nombres. Pour une image fixée par son empreinte avec un tag flottant, OpsTend peut déduire la
version active de `org.opencontainers.image.revision`. OpsTend vérifie l’empreinte du
manifeste et cherche une seule version stable parmi les 100 derniers tags du dépôt GitHub
qui pointent vers ce commit. Pour les images multiplateformes, la révision doit figurer dans
l’index. La carte indique si la version reste inconnue.

Chaque avis devient un **constat** de l'application, du même type que ceux de l'analyse des
images, lors de la prochaine [analyse de sécurité](securite.md) : classé avec les autres
selon le catalogue KEV, l'EPSS et selon qu'Internet atteint l'application. Quand les avis
n'ont pas pu être lus, les constats connus auparavant restent.

**Ce que cela change aux mises à jour.** Un avis n'installe jamais rien qui ne
s'installerait pas de toute façon :

- Une mise à jour proposée qui en corrige un le dit dans sa raison (*Corrige les avis de
  sécurité …*). C'est une mise à jour de sécurité : qu'elle attende la fenêtre de
  maintenance suit le
  [réglage des mises à jour de sécurité](exploitation.md#quand-les-mises-a-jour-de-securite-sinstallent) ;
  par défaut, une faille dont l'exploitation est connue n'attend pas. Qu'elle s'installe
  d'elle-même ou demande reste comme décrit plus haut.
- Une version plus récente ou majeure que seule une personne choisit, et qui corrige un
  avis qu'aucune autre offre ne corrige, est proposée comme une tâche **qui attend toujours
  votre accord**, avec ce qu'elle corrige et le conseil de lire d'abord ses notes de
  version. Le même réglage peut la rendre urgente ; elle ne s'installe jamais
  d'elle-même. *Ne pas proposer de lui-même* désactive cela.

**Sans Internet.** Rien d'autre n'en dépend : la recherche de nouvelles versions fonctionne
comme avant, et la carte dit pourquoi il n'y a ni notes ni avis (*Les notes de version
n'ont pas pu être récupérées : …*, *GitHub n'a pas de dépôt …*, *Les notes de version ne
sont lues que sur GitHub ; cette image provient de …*).

## Mises à jour d'adaptateur

Une application garde la définition de l'[adaptateur](../adapters.md) avec laquelle elle a
été installée : ce qu'elle peut atteindre, ses vérifications, commandes, ressources,
volumes, services et fichiers. Une mise à jour d'image ne fait qu'échanger des images ; un
adaptateur plus récent (un nouveau paramètre, un autre hôte que son logiciel doit
atteindre) ne l'atteindrait donc jamais. Quand le catalogue a une version plus récente de
l'adaptateur de l'application (livré avec OpsTend, ou importé et approuvé par une
personne), sa page propose une **mise à jour d'adaptateur** sous **Versions** : la version
de l'adaptateur qu'elle exécute et celle proposée, et ce qui change, en mots simples :

- les images, par tag et digest, et les services nouveaux ou retirés ;
- les paramètres nouveaux et retirés, avec la valeur de départ de chaque nouveau ;
- les hôtes qu'elle peut atteindre en plus ou plus du tout, internet, le réseau local ;
- les ports nouveaux ou retirés et comment ils sont joignables, les nouveaux volumes et
  les volumes qui ne servent plus ;
- les appareils et capacités, les ressources, les vérifications, les commandes et les
  fichiers de configuration.

L'approuver reconstruit l'application à partir de la nouvelle définition et garde ce qui
est à vous : les valeurs de vos paramètres, les secrets créés par OpsTend, les volumes de
données, l'hôte, l'adresse fixe, ses chemins vers d'autres applications, et chaque choix
que vous avez fait par rapport à l'ancienne définition (un autre hôte qu'elle peut
atteindre, plus de mémoire, la façon dont un port est joignable, un port fermé). Un
paramètre que la nouvelle version n'a plus est abandonné ; un paramètre dont le type a
changé (un texte devenu un choix, par exemple) revient à la nouvelle valeur par défaut.
L'aperçu dit les deux. Un secret que la nouvelle version ajoute est créé ou composé par
OpsTend, comme à l'installation.

Elle se déroule [comme toute mise à jour](#comment-se-deroule-une-mise-a-jour) : une
sauvegarde, la nouvelle définition d'abord sur une copie des données, puis la bascule,
les vérifications, et en cas d'échec le retour à l'ancienne définition, à ses images et
aux données de juste avant.

**Images construites à partir des sources.** Un service que l'adaptateur construit à partir
des sources n'a pas de digest dans un registre : l'offre nomme son image par l'ID que la
construction a produit (`name:tag@sha256:…`, la construction dans le bac à sable de la
nouvelle version) et dit à partir de quel commit de quel dépôt elle est construite. Avant
l'essai sur la copie, exactement cette image est apportée sur l'hôte de l'application
depuis un hôte qui l'a. Si plus aucun hôte ne l'a, ou si la version n'a jamais été
construite, le commit de l'adaptateur est d'abord construit sur l'hôte de l'application
(une construction de la même source déjà présente y est réutilisée). Une image d'un
registre dans le même adaptateur a toujours besoin de son digest, comme avant.

**Ce que la copie peut atteindre.** La copie de la nouvelle définition reçoit la voie de
sortie que décrit **la nouvelle définition**, pas l'ancienne : un logiciel qui a besoin
d'un hôte que seule la nouvelle version nomme (le service de modèles télécharge les
signatures ClamAV depuis `database.clamav.net` quand son paramètre `malware_scan` est
activé) échouerait sur une copie sans lui, et le test ne dirait rien. Cette voie de
sortie n'est jamais plus que ce que vous approuvez : une définition qui peut atteindre
plus que ce que l'application pouvait avant attend toujours une personne (voir
ci-dessous), et la copie n'atteint toujours jamais le réseau local, l'hôte ni d'autres
applications. Un hôte que la nouvelle définition ne nomme plus n'est pas non plus
atteint par la copie.

**Quand elle s'installe d'elle-même.** Les mêmes règles que pour les images, selon ce qui
change :

| Ce qui change | Installée |
| --- | --- |
| Seulement des images dans des versions correctives (ou un nouveau digest) et des vérifications | d'elle-même dans la fenêtre de maintenance, selon la règle des correctifs |
| Plus de voie de sortie (un hôte, internet, le réseau local), un port joignable de l'extérieur, un appareil ou une capacité | **toujours après votre approbation**, comme une nouvelle version majeure |
| Tout le reste (paramètres, ressources, ports qui disparaissent, fichiers) | selon la règle des mises à niveau, qui demande par défaut |

*Toujours demander* et *Ne pas proposer de lui-même* sur l'application s'appliquent, tout
comme l'arrêt d'urgence. Une mise à jour d'adaptateur qui n'a pas fonctionné n'est pas
retentée d'elle-même.

**À côté des offres d'images.** Une mise à jour d'adaptateur remplace les offres d'images
qu'elle couvre : pour un service dont elle change l'image, seule la mise à jour
d'adaptateur est proposée. Pour un adaptateur livré avec OpsTend, aucune image n'est
proposée seule tant qu'une mise à jour d'adaptateur attend : les images d'un service
système (le service de modèles, la passerelle d'IA, le service de données de
vulnérabilités, l'entrée publique, OpenBao) sont essayées ensemble dans les versions que
nomme l'adaptateur, et une image plus récente est proposée une fois que l'application
exécute cette version de l'adaptateur. Pour votre propre adaptateur, les images des
services que la mise à jour d'adaptateur laisse tels quels restent proposées. Une image
plus récente que celle du nouvel adaptateur (une mise à jour d'image précédente est allée
au-delà) est conservée, et l'aperçu le dit.

**Octets exacts.** L'aperçu nomme chaque image par son digest. Un adaptateur qui nomme une
image par son seul tag reçoit le digest du registre quand OpsTend cherche de nouvelles
versions ; d'ici là, l'offre dit qu'il faut d'abord chercher. L'approbation couvre la
version de l'adaptateur et ces digests : si le catalogue a entre-temps une autre version,
ou si une image est proposée avec un autre digest, l'aperçu est périmé et rien ne change.

**Non proposée** quand la nouvelle version n'a plus un volume qui contient les données de
l'application, ou quand elle a besoin d'une valeur pour un nouveau paramètre sans valeur
par défaut ; l'offre dit pourquoi et quoi faire. Les **paramètres** d'une application
sont ceux de la version qu'elle exécute : un paramètre que seule une version plus récente
possède est refusé avec *Mettez d'abord à jour l'application vers la version … de
l'adaptateur*.

**Services système.** Après une mise à jour d'adaptateur (et après un changement de
paramètres, une restauration ou un déplacement), OpsTend relit la connexion du [service
de modèles](../model-service.md) qu'utilise Zorec, comme après son installation, ainsi
que celle du [service de données de vulnérabilités](donnees-de-vulnerabilites.md#https).
Pour le service de données de vulnérabilités en HTTP simple, la mise à jour d'adaptateur
est le passage à HTTPS sur sa carte : la même tâche, qui relit aussi sa connexion et y
déplace l'analyse. Avec la règle *autonome*, cette tâche porte l'examen sur lequel elle
repose et n'installe que la version et les images examinées ; une version adaptée par Zorec
attend ici une personne.

## Comment se déroule une mise à jour

1. L'application est [sauvegardée](sauvegardes.md).
2. La nouvelle version démarre **dans un bac à sable isolé sur une copie de ces
   données** et doit réussir les vérifications de l'application et rester en marche. Une
   migration de base de données qui échoue échoue ici. L'application en cours n'est pas
   touchée (voir [ce que la copie peut atteindre](#ce-que-la-copie-peut-atteindre)).
3. Encore une sauvegarde, après laquelle l'application reste arrêtée, pour que rien ne
   soit écrit entre-temps.
4. La nouvelle version démarre et est vérifiée de nouveau.
5. Si cela échoue, OpsTend remet cette dernière sauvegarde et **exactement les images qui
   tournaient avant**, identifiées par leur digest, et non par ce vers quoi leurs tags
   pointent alors.

Les [paramètres](../adapters.md#commands-and-settings) modifiés et une image à vous pour
l'entrée publique sont essayés de la même façon.

**Une application arrêtée** est aussi mise à jour, et reste arrêtée ; l'aperçu le dit. La
nouvelle version est tout de même essayée d'abord sur une copie. Ensuite, les conteneurs
sont créés à partir d'elle sans être démarrés : les étapes 3 et 4 n'ont donc pas lieu. Les
réglages transmis par une action et les vérifications de l'application elle-même suivent
quand quelqu'un la démarre. OpsTend ne met jamais à jour de lui-même une application
arrêtée.

Qui arrête une application pour un moment peut dire pourquoi
(`POST /api/workloads/{id}/actions` avec `"action": "stop"` et un `reason`). L'aperçu du
démarrage suivant indique alors qui l'a arrêtée, quand, avec quelle tâche et pour quelle
raison, afin que personne ne la démarre par mégarde pendant un test. Sans raison, il le dit
aussi.

**Quand aucun essai n'est possible.** Une application dont les téléchargements (volumes
avec `backup: false`, comme les modèles d'un moteur d'IA) ne tiennent pas une seconde fois
sur son hôte ne peut pas être essayée sur une copie : la copie devrait les retélécharger
sur le même disque. Rien ne change alors, et la mise à jour indique *Aucun essai sur une
copie n'a été possible* et pourquoi (par exemple *Une copie nécessite 36.0 GB ; l'hôte a
20.0 GB de libre et en réserve 2.0 GB pour ses applications.*). Elle propose **Mettre à
jour sans essai**. Cette tâche le dit dans son aperçu, attend une personne et n'est jamais
approuvée par la politique, par Zorec ou une autre IA, par un jeton d'API ni par un lien
dans un message : seule une personne connectée à OpsTend peut l'approuver. Les sauvegardes
avant la mise à jour (étapes 1 et 3) et le retour en arrière en cas d'échec (étape 5)
restent inchangés. Si les téléchargements tiennent au moment où elle s'exécute, l'essai a
lieu quand même.

Les **conteneurs Proxmox** sont essayés sur une copie qui n'atteint pas internet, et leurs mises à jour attendent une personne ([comment](sauvegardes.md#applications-dans-des-conteneurs-proxmox)).

**Les données restent inscriptibles pour l'application.** Chaque conteneur tourne dans
son propre espace de noms d'utilisateurs (`--userns=auto`), et ses fichiers appartiennent
à des identifiants de l'hôte dans la plage que Podman lui a donnée. Un conteneur créé à
nouveau (une mise à jour, le retour en arrière, un arrêt puis un démarrage, une
reconstruction) peut recevoir une autre plage, car des plages libérées entre-temps
déplacent l'endroit où la suivante trouve sa place. OpsTend crée donc le conteneur,
déplace les fichiers du volume de la plage enregistrée vers la nouvelle (chaque fichier
garde son utilisateur et son groupe dans le conteneur ; bits set-ID, capacités de
fichier et ACL suivent), et seulement ensuite le démarre. Jusque-là, le volume est
fermé à tout conteneur : un démarrage entre-temps (après un redémarrage, par exemple) ne
peut pas écrire à côté de fichiers à moitié déplacés. Si la tâche s'arrête entre-temps
(l'hôte redémarre, son agent s'arrête), l'application apparaît en échec et quelqu'un doit
la démarrer : le démarrage termine d'abord le déplacement et ouvre le volume (un
conteneur que Podman a démarré au boot est arrêté pour cela). OpsTend ne le fait pas
encore de lui-même après un tel arrêt brutal. Après l'étape 4, une courte
vérification écrit puis supprime un fichier dans chaque volume en tant que root du
conteneur ; si elle échoue, la mise à jour compte comme échouée et revient en arrière
(étape 5). Là où rien n'a enregistré la plage (des données qui appartiennent déjà à une
plage que personne n'a notée), OpsTend ne change rien et le dit. De telles données sont
ce qu'un OpsTend d'avant ce changement a laissé : quand une application échoue alors à
ses vérifications, OpsTend regarde ses volumes et, là où tous les fichiers appartiennent
à une plage précédente qu'il reconnaît au dossier du volume, propose la tâche **Rendre
ses données à …**. Son aperçu nomme chaque volume avec le nombre de fichiers et leur
taille ; elle attend toujours une personne, quoi que dise la politique. La tâche arrête
l'application, déplace les fichiers dans sa plage comme une mise à jour (chacun garde son
utilisateur dans le conteneur), la démarre et vérifie qu'elle peut écrire. Là où les
fichiers ne tiennent dans aucune plage unique, rien n'est proposé ; restaurer la
sauvegarde la plus récente rend aux données leur bon propriétaire.

## Ce que la copie peut atteindre

La copie reçoit **la même voie de sortie que l'application, et rien de plus** :

| L'application en exploitation | La copie |
| --- | --- |
| Pas d'internet | pas d'internet |
| Seulement les hôtes de sa liste autorisée | les mêmes hôtes, par un proxy sortant qui lui est propre, avec la même liste et la même image |
| Internet | internet |
| Peut atteindre des appareils de votre réseau local | jamais : pas de réseau local, pas de VPN |

Jamais l'hôte lui-même, jamais d'autres applications, aucun port ouvert, aucun appareil.
Un logiciel qui télécharge ce dont il a besoin à son premier démarrage, comme le [service
de modèles](../model-service.md) qui charge son modèle, a besoin de cette voie de sortie
pour démarrer tout court. Ce que la copie peut atteindre, l'application approuvée peut de
toute façon l'atteindre ; la copie n'ajoute donc aucun risque au-delà. Cela veut dire
toutefois que la copie peut y faire ce que fait l'application : un logiciel qui envoie
des e-mails ou des messages par un hôte autorisé peut aussi les envoyer depuis la copie,
pendant le test.

**Les téléchargements qu'elle a déjà.** Les volumes que l'adaptateur exclut des
sauvegardes (`backup: false`) contiennent ce que le logiciel peut télécharger de nouveau,
comme des modèles. La copie en reçoit une copie depuis l'application en cours, sur le même
hôte, et ne retélécharge donc pas des gigaoctets. Cela demande leur taille une fois de
plus sur l'hôte pendant le test ; la copie s'arrête avant qu'il reste moins de 10 % du
disque (au moins 2 Go) de libre, et le test échoue alors sans rien changer. Un volume que
l'application n'a pas reste vide, et la nouvelle version télécharge ce dont elle a
besoin. La copie n'écrit que dans sa propre copie ; tout ce qui la concerne est supprimé
ensuite : conteneurs, proxy sortant, réseaux, secrets et volumes.

**Un premier démarrage qui prend du temps** est attendu comme à l'installation : aussi
longtemps que ce qu'il télécharge demande à 1 Mo/s, plus une demi-heure (voir
[adaptateurs](../adapters.md#a-first-start-that-takes-long)). La tâche dit où elle en est.

Une version qui n'a pas fonctionné n'est pas retentée d'elle-même. Elle apparaît sous
**Exploitation → Nécessite votre intervention** avec la ligne du journal qui dit
pourquoi, et vous pouvez la réessayer.

**Un test qui n'a pas pu avoir lieu** ne dit rien de la version. Quand la connexion à
l'hôte qui garde la sauvegarde est coupée, OpsTend récupère les données de nouveau,
pendant 10 minutes au plus (voir [sauvegardes](sauvegardes.md)). Si cet hôte reste
absent, rien n'est modifié, la tâche le dit, et OpsTend réessaie la même version de
lui-même, trois fois en tout. Après la troisième fois, il vous attend : **Exploitation →
Nécessite votre intervention** dit pourquoi, et vous relancez la mise à jour sous
**Versions** quand les deux hôtes sont là.

## Exemple du lab

Un adaptateur écrit par un modèle, Miniflux avec Postgres, mis à jour de 2.2.3 à 2.3.5 :
la base de données a migré du schéma 99 au 135 et toutes les données sont restées ; test
en bac à sable, sauvegarde et bascule ont pris 80 secondes. Postgres 19 pour la même
application a été arrêté dans le bac à sable, parce qu'il ne sait pas lire des données
écrites par Postgres 17 ; les conteneurs en cours n'ont jamais été touchés.

## Mises à jour autonomes

Avec **Installer les mises à jour** sur *autonome*, chaque version proposée est d'abord
**examinée sur une copie des données**, et une version qui réussit est reprise d'elle-même
dans la fenêtre de maintenance, avec un rapport. Le choix se fait par application ;
**Réglages, Applications** contient la valeur par défaut des nouvelles
(`GET`/`PUT /api/apps/update-default`). Trois interrupteurs l'étendent, tous éteints au
départ : *aussi les nouvelles versions majeures*, *aussi quand elle peut faire plus*
(seul un administrateur l'allume, jamais une IA) et *aussi les correctifs dont une ligne des
notes est marquée*. Tant qu'un nœud exécute encore un
OpsTend plus ancien, *autonome* agit comme *automatique* et les points d'accès des examens
répondent `409`.

**Les six étapes.** Chaque examen est un document à part
(`GET /api/workloads/{id}/reviews`), dans l'onglet **Versions** de l'application :

| # | Étape | Sans modèle | Avec le modèle de Zorec |
| --- | --- | --- | --- |
| 1 | Trouvé | les images exactes, par digest | pareil |
| 2 | Notes | lignes marquées par les règles de mots-clés ; pour une version plus récente, une ligne marquée vous attend | pareil, et les notes sont lues dans un formulaire : ruptures, étapes à la main, nouveaux réglages, éléments déplacés, migrations, chacun citant sa ligne ; ce qu'il nomme vous attend, même pour un correctif |
| 3 | Fonction | sauvegarde, la nouvelle version sur une copie, les vérifications de l'adaptateur, des sondes contre la version en service et la copie | plus des sondes que Zorec choisit, et un jugement des journaux de la copie |
| 4 | Sécurité | droits comparés avec la version en service, analyse des images, nouvelles découvertes | pareil ; les règles décident |
| 5 | Adaptateur | sautée | si l'étape 3 a échoué : jusqu'à trois nouvelles versions de l'adaptateur (`<version>+zorec.<n>`), les étapes 3 et 4 de nouveau avec chacune |
| 6 | Plan | le verdict par des règles fixes | pareil |

**Le verdict** suit des règles fixes, jamais un modèle seul. *Réussi* : essai,
vérifications et sondes réussis, pas de droits plus larges, pas de nouvelle découverte à
partir de *haute* (ou exploitée connue), aucune étape à la main ni nouveau réglage
obligatoire nommé. *Attend* : quelque chose demande une personne (droits plus larges ou
version majeure sans son interrupteur, une étape à la main, un nouveau réglage, une
nouvelle découverte, un modèle qui a trouvé des erreurs dans les journaux, aucun essai
possible). *Échoué* : l'essai, une vérification ou une sonde a échoué et aucun adaptateur
adapté ne l'a réparé.

**Les règles de mots-clés et le modèle s'additionnent.** Les règles s'appliquent avec ou
sans modèle. Un modèle peut ajouter une raison d'attendre, jamais en retirer une : une ligne
que les règles marquent dans les notes d'une version plus récente vous attend même si le
modèle ne nomme rien. Les règles ne distinguent pas une étape d'un correctif ; une ligne
comme « Fixed an upgrade failure of migration 127 » attend donc aussi. Un correctif attend
aussi pour une ligne marquée. Cela coûte de fausses alertes ; avec l'interrupteur *aussi les
correctifs dont une ligne des notes est marquée*, une telle ligne d'un correctif est
seulement montrée, et une étape manuelle peut être manquée. Seule une personne connectée
l'allume, ni une IA ni un jeton ; quiconque peut changer la règle l'éteint. Le rapport dit
quel choix s'est appliqué. Une
condition sans mot-clé (« définissez X pour garder Y ») n'est trouvée que par un modèle qui
la nomme. Qu'un examen attende à cause de ce que le modèle a nommé est couvert par des tests
automatiques avec des notes enregistrées ; aucun essai avec un vrai modèle ne l'a encore
montré.

**Des notes qui n'ont pas été lues en entier attendent.** Si les notes d'une publication sont
plus longues que ce qu'OpsTend garde, ou si des publications intermédiaires ont été omises,
l'examen vous attend et nomme ce qui n'a pas été lu, aussi pour un correctif. Si aucune note n'a
été trouvée, le rapport le dit et l'examen n'attend pas. Un modèle reçoit au plus 12 000
caractères par publication et 24 000 en tout ; ce qu'il n'a pas lu est nommé, et les règles de
mots-clés le lisent quand même.

**Les sondes** sont de types fixes : `http` (un GET avec un statut et un texte attendus),
`tcp`, `command` (une des vérifications propres à l'adaptateur, jamais une commande libre),
`page` (la page d'accueil et jusqu'à dix liens qu'elle nomme dans l'application, chacun sous
500) et `same` (même statut et même forme sur la version en service et la copie). Vingt au
plus ; chacune part du réseau propre à l'application, vers la copie et, en lecture seule,
vers l'application en service. Les redirections ne sont pas suivies.

Une nouvelle version peut faire passer un service de HTTP à HTTPS. Une sonde ne le suit que
si l'ancien port a disparu, si le service a exactement un port TCP dans la nouvelle version
et si ce port répond en HTTPS avec un certificat de l'autorité que le service nomme
lui-même (l'action `connection` de l'adaptateur). Le rapport nomme alors le port et le
protocole. Dans tout autre cas, la sonde échoue et une personne décide ; de même dans les
conteneurs Proxmox, où OpsTend ne sonde qu'en HTTP.

**La reprise.** Un examen réussi planifie la tâche de mise à jour d'aujourd'hui pour la
prochaine fenêtre de maintenance. Elle garde sa catégorie (correctifs ou versions plus
récentes) ; la politique l'approuve grâce à l'examen, tandis que l'arrêt d'urgence, les
budgets, les délais et la fenêtre s'appliquent toujours. Là où cette catégorie ne fait que
signaler, rien n'est repris. À son heure, la tâche se déroule comme toute mise à jour :
sauvegarde, la nouvelle version **de nouveau** sur une copie, bascule, vérifications, retour
en arrière en cas d'échec. Une version annulée n'est pas reprise d'elle-même : aucun nouvel examen ni nouvelle tâche de reprise n'est créé pour elle, et la raison de l'échec figure avec l'offre. L'examen lui-même commence aussi dans la fenêtre de maintenance, car la sauvegarde de son essai arrête brièvement l'application. Avec `autonomous`, une mise à jour d'adaptateur dont les images sont construites à partir des sources est reprise comme les autres, avec exactement les images que l'essai a exécutées : rien n'est construit à la reprise. Si l'une d'elles a disparu, ou si la version, l'application ou ses paramètres ont changé depuis l'examen, rien ne change et l'examen attend et dit pourquoi. Avec les autres règles, une telle reprise reconstruit les images manquantes et attend donc une personne. Sur l'examen,
vous pouvez **reprendre maintenant**, la **déplacer** à plus tard ou la **suspendre**
(`POST …/reviews/{review}/plan`, opérateur) ; un administrateur **approuve** un examen qui
attend (`POST …/approve`). *Mise à jour sans essai* reste la décision d'une personne
connectée à OpsTend.

**Un adaptateur adapté** garde son id et son origine, utilise exactement les images
examinées et n'en nomme aucune autre. La politique l'approuve (audit `adapter.approve`,
acteur `zorec`) pour la mise à jour de cette application seulement quand l'examen a réussi
avec lui. Un adaptateur écrit dans votre cluster reçoit alors cette version ; un adaptateur
intégré à OpsTend reste tel quel, l'application tourne avec la définition adaptée, et la
prochaine version de la source l'emporte de nouveau.

### Ce que Zorec peut faire

- **Lire comme des données :** notes de version, journaux de la copie, réponses des sondes,
  coupés à une longueur fixe et isolés comme texte non fiable. Zorec n'a aucun outil
  pendant un examen.
- **Répondre dans des formulaires :** le formulaire des notes, une liste de sondes, un
  jugement des journaux, un brouillon d'adaptateur. Un élément ne compte que s'il cite une
  vraie ligne ou une partie de celle-ci ; une sonde seulement si elle convient à son type et à l'application. Une
  réponse qui ne convient pas deux fois ne compte pas, et l'étape continue comme sans modèle.
- **Jamais :** un shell sur un hôte, une requête hors de l'application, un changement de
  l'application en service, l'approbation d'une *mise à jour sans essai*, un changement de
  sa propre règle.
- **Quel modèle :** comme pour rédiger des adaptateurs (**Réglages, IA**) : un modèle hors
  de votre réseau seulement avec la permission d'envoyer des données de la flotte. Un
  examen avec modèle à la fois ; le rapport ne nomme le modèle que si l'examen a
  utilisé au moins une de ses réponses.

**Les notifications** disent quand une mise à jour vous attend, a été reprise ou annulée
(en nommant ce qu'une version peut faire de plus), et, si vous l'activez, quand une est
planifiée ([notifications](../notifications.md)). Les programmes d'IA peuvent lister et lire
les examens et en préparer un (`list_update_reviews`, `get_update_review`,
`prepare_update_review`) ; une personne le lance.

## Limites aujourd'hui

- L'application est indisponible entre l'étape 3 et la fin de l'étape 4.
- Les vérifications et les sondes décident. Une nouvelle version qui répond mais se
  comporte mal là où aucune sonde ne regarde n'est pas remarquée.
- Les étapes qu'un éditeur veut voir faites à la main entre deux versions ne sont pas
  effectuées par OpsTend : lisez les notes de version sous **Versions** avant les versions
  plus récentes et majeures. Sous *autonome*, un examen qui trouve une telle étape vous
  attend.
- Les notes de version couvrent les dépôts publics sur GitHub, GitLab.com et Codeberg.
  Les fichiers de changements ont besoin de titres de version en Markdown. Les avis
  exigent une version en service connue exactement.
- Les images sont trouvées par les tags de leur registre ; un logiciel sans tags de
  version ne reçoit que des reconstructions.
