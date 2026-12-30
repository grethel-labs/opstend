# Sécurité

[English](../security.md) · [Deutsch](../de/sicherheit.md) · **Français** · [Italiano](../it/sicurezza.md) · [Español](../es/seguridad.md)

Qui pourrait attaquer et ce qui reste : [modèle de menace](modele-de-menace.md).

## Limites de confiance

| Limite | Protection |
| --- | --- |
| Navigateur → API | HTTPS, mots de passe scrypt, session HttpOnly SameSite=Strict, en-tête CSRF, vérification des rôles (lecteur, opérateur, administrateur), limite de débit de la connexion, CSP stricte |
| Premier démarrage | Un nœud neuf ne peut être configuré ou connecté qu'avec son code de configuration (avec limite de débit, supprimé ensuite) |
| Scripts → API | Jetons d'API : affichés une fois ; le secret est la moitié privée d'une paire de clés et seule la moitié publique est enregistrée ; jamais plus de droits que leur créateur n'en a maintenant, ne peuvent pas gérer de jetons, ouvrir de consoles ni changer l'endroit où sont gardés les secrets ; ne créent des codes de connexion pour de nouveaux nœuds ou ne modifient la politique d'automatisation que là où un administrateur l'a autorisé (Paramètres, Accès API) ; révoqués sur chaque nœud à la fois |
| API → hôte | Service non privilégié ; le travail root seulement par l'agent, qui n'autorise chaque programme que sous les formes qu'OpsTend utilise ([modèle de menace](modele-de-menace.md#les-regles-de-lagent)) ; aucune chaîne de shell. Le socket de l'agent appartient au seul utilisateur du service, et l'agent vérifie l'identifiant d'utilisateur de l'appelant |
| Nœud ↔ nœud | TLS 1.3 mutuel avec l'autorité du cluster ; qui reçoit une voix n'est jamais décidé par le réseau ; un volume ou une sauvegarde ne quitte une machine qu'avec un ticket à usage unique du leader ; les jetons d'adhésion sont à usage unique, expirent après 30 min et sont liés à la demande de certificat et à ce que le nœud dit de lui-même. Un nœud qui rejoint n'envoie sa demande que sur une connexion épinglée au certificat web de l'émetteur, après que l'autorité du jeton a signé pour ce certificat. Le cluster signe sa réponse (certificat, pairs, clé de données) pour cette demande, si bien que rien entre les deux machines ne peut la modifier |
| OpsTend → Proxmox et sources réseau | Comptes aux droits minimaux (lecture seule là où une source ne fait que lire) ; certificat HTTPS épinglé à l'ajout ; SNMPv3 signé et chiffré, SNMPv2c seulement là où une personne l'a choisi |
| OpsTend → Linux | Clés SSH, `StrictHostKeyChecking=yes` avec un known_hosts épinglé |
| Sources de nouveaux services → catalogue | Un adaptateur trouvé est une donnée non fiable : lu avec les règles de vos propres adaptateurs, images épinglées par digest, attestations de build signées vérifiées et affichées, seuls des hôtes fixes interrogés avec des limites de taille et de temps, un jeton GitHub envoyé uniquement à `api.github.com`. Rien n'est installé ; une personne l'ajoute comme brouillon, qui tourne dans des bacs à sable jusqu'à ce qu'un administrateur l'approuve. Une version plus récente d'un service approuvé ou fourni ne le remplace d'elle-même que si ses images sont signées par son propre dépôt et qu'elle ne peut rien atteindre de plus ; sinon un administrateur l'approuve, et les applications la reçoivent toujours comme mise à jour essayée. ([détails](../adapters.md#services-their-projects-publish)) |
| Ajout d'un hôte | La personne confirme d'abord la clé d'hôte SSH ou l'empreinte du certificat ; le mot de passe ou la clé sert une fois, n'est gardé qu'en mémoire et n'est jamais répliqué |
| Hôte externe → votre réseau | Le pare-feu du hub VPN ne lui laisse atteindre que les deux ports d'OpsTend, sauf si vous lui autorisez tout votre réseau ; un VPS pris n'ouvre pas votre LAN |
| Configuration du VPN (root) | Un schéma validé sans hooks ni texte libre ; appliqué avec des listes d'arguments pour `ip`, `wg` et `nft` |
| Déplacement de données | De nœud à nœud par le TLS mutuel du cluster ; l'import côté root ne suit jamais les liens symboliques et ne supprime rien à partir d'un flux incomplet |
| Adresses fixes | Seulement des adresses privées ; une adresse utilisée ailleurs n'est pas prise, et seules les adresses ajoutées par OpsTend sont retirées |
| Copie d'une application (mise à jour, paramètres, test de restauration) → réseau | Un bac à sable isolé sur l'hôte de l'application : aucun port ouvert, aucun appareil, aucune adresse fixe, aucun chemin vers d'autres applications. Elle reçoit la même voie de sortie que l'application en exploitation et rien de plus (aucune, sa liste autorisée par un proxy sortant qui lui est propre, ou internet), jamais le réseau local ni l'hôte, quoi que l'application puisse y atteindre ([ce que la copie peut atteindre](mises-a-jour-applications.md#ce-que-la-copie-peut-atteindre)). Ses caches sont une copie de ceux de l'application, qui ne revient jamais en arrière. Tout ce qui la concerne est supprimé ensuite. Les bacs à sable des adaptateurs écrits par un modèle n'atteignent rien |
| Construction d'adaptateur → image construite depuis les sources | Seulement quand le projet ne publie pas d'image ou qu'une personne choisit de construire. Root récupère les sources d'un commit depuis GitHub dans un dossier à part et note leur SHA-256. `podman build` s'exécute dans son propre espace de noms utilisateur, sans aucune capacité sauf cinq pour décompresser des fichiers, avec `--pull=never`, au plus 2 CPU, 4 Go de mémoire et une heure, dans le réseau d'un bac à sable isolé : aucun hôte, aucun réseau local, aucune autre application, Internet seulement par un proxy sortant vers les hôtes qu'une personne a autorisés. Les arguments de construction ne portent que l'adresse du proxy, jamais un secret. Le journal du proxy dit quels hôtes la construction a joints et lesquels lui ont été refusés. Les conteneurs lancent l'image par son ID et ne la téléchargent jamais ; entre hôtes, elle ne voyage que comme archive OCI par le TLS mutuel des nœuds avec un ticket à usage unique ([construire depuis les sources](../adapters.md#building-from-source)) |
| Application → hôte et réseau | Un pare-feu d'hôte (`opstend isolate`) ferme chaque réseau de charges de travail : depuis l'extérieur des conteneurs, seuls les ports publiés y mènent (une connexion routée directement vers l'adresse d'un conteneur est rejetée) ; là où ufw est actif, il n'est ouvert pour une application que comme une personne l'a approuvé ([un hôte avec ufw](exploitation.md#un-hote-avec-ufw)), et cette approbation suit l'application sur un autre hôte ; vers son propre hôte, seulement le DNS ; aucun réseau privé (LAN, VPN, autres applications) sauf si une personne lui autorise « Peut atteindre des appareils de votre réseau local », et même alors pas son propre hôte. Il est posé avant le démarrage du premier conteneur, rétabli au démarrage avant le retour des conteneurs, reconstruit chaque fois que l'agent ou le nœud démarre (aussi après une mise à jour vers une nouvelle version, dont les règles peuvent différer) et par l'agent s'il a été retiré. Les conteneurs tournent aussi dans leur propre espace de noms utilisateur, toutes capacités retirées et sans pouvoir acquérir de nouveaux privilèges ; l'agent ne démarre aucun conteneur sans les trois (il accepte les redirections, le proxy sortant et les sondes d'OpsTend 1.111.4 et antérieurs, sous leur forme exacte, le temps qu'une flotte se mette à jour). Sur les hôtes avec AppArmor, ils tournent sous le profil `opstend-containers` d'OpsTend. Avant que des conteneurs ne démarrent, OpsTend vérifie sous l'étiquette qu'ils porteront qu'ils peuvent ouvrir des sockets réseau, garde la forme du profil sous laquelle ce noyau les autorise (avec ou sans ABI 4.0) et ne démarre rien si AppArmor les refuse sous toutes les formes ; AppArmor n'est jamais désactivé. Une partie qui lance ses propres conteneurs (un runner CI, un vérificateur avec des bacs à sable ; champ d'adaptateur `nested_containers`, que seule une personne peut accorder) voit en plus les chemins sous `/proc` que Podman masque, afin que ses conteneurs puissent monter leur propre `/proc`. Sur les hôtes avec AppArmor, elle tourne sous le profil `opstend-nested` : celui de tout conteneur, plus les espaces de noms utilisateur et des montages à l'intérieur. Ces montages ne se limitent pas à ce dont un conteneur est fait : le profil permet à la partie de monter, dans ses propres espaces de noms, tout type de système de fichiers que le noyau y autorise. Elle garde son espace de noms utilisateur et n'obtient ni capacité ni périphérique ; l'agent refuse cette option sous toute autre forme ou sans les deux. Le filtre seccomp du conteneur et les autres règles du profil restent en vigueur. Aucun moyen de sortir du conteneur par là n'est connu, mais une telle partie atteint plus de code du noyau que les autres applications : ne l'accordez qu'à un service auquel vous faites confiance à ce point, ou placez-la sur un hôte à part, par exemple une machine virtuelle. Là où AppArmor applique aussi des profils de l'hôte selon le chemin d'un programme (AppArmor 5, Ubuntu 26.04), ils s'appliqueraient aux programmes de même chemin dans les conteneurs, car le profil de `crun` s'empile avec celui du conteneur. Podman y lance crun via `/usr/local/libexec/opstend-crun` (déclaré dans `/etc/containers/containers.conf.d/51-opstend-runtime.conf`), qui entre dans les conteneurs sous `opstend-containers` ou `opstend-nested` depuis le profil imposé `opstend-runtime` ; celui-ci autorise tout, de sorte que les conteneurs n'ont plus que le profil d'OpsTend et que les programmes de l'hôte gardent les leurs. Cela vaut aussi pour un conteneur root que vous démarrez à la main sous l'un de ces deux profils ; tous les autres utilisent crun comme avant, de même que tout conteneur tant que l'enveloppe ou `opstend-runtime` manque, ou qu'un OpsTend antérieur a réécrit le profil du conteneur. Votre propre réglage du programme de `crun` est conservé. Un conteneur déjà en marche l'obtient à son prochain démarrage. Pour le retirer, supprimez d'abord le fichier `.conf`, puis l'enveloppe (`opstend prepare-containers` les rajouterait). |
| Internet → application publiée | Seule l'entrée publique est ouverte sur internet (TCP 80 et 443). Son conteneur est isolé comme une application, avec une capacité supplémentaire pour tenir ces ports ; il atteint exactement l'adresse et le port de chaque service publié et rien d'autre sur son hôte, votre réseau local ou le VPN. Son interface d'administration est un socket Unix dans le conteneur. Une configuration est vérifiée avant d'être chargée, et un nom qui ne répond pas est repris ([Publier une application](../publishing.md)) |
| Notification → approbation | Désactivé par défaut. Un lien est signé par une clé du cluster (HMAC-SHA256), nomme une tâche telle qu'elle a été prévisualisée et un compte, dure quatre heures et fonctionne une fois (mémorisé sur chaque nœud) ; l'ouvrir ne décide rien ; le rôle du compte est vérifié à l'usage ; les changements qui demandent un administrateur ne sont jamais approuvés ainsi ; désactiver la fonction supprime la clé. Les messages Web Push sont chiffrés pour le navigateur (RFC 8291) ; les services push doivent être des adresses HTTPS publiques |
| Versions → nœuds | Signature Sigstore de SHA256SUMS liée à l'identité du workflow de publication ; somme de contrôle du wheel ; chaque dépendance installée dans la version avec laquelle la publication a été testée (son `uv.lock` voyage dans le wheel) ; fermé en cas de doute ; retour automatique en arrière quand la nouvelle version n'est pas en bonne santé |
| Construction d'adaptateur → pages web | Seulement des pages `http(s)` qu'une personne nomme ou vers lesquelles le README renvoie, quatre par construction ; chaque adresse vers laquelle le nom se résout doit être publique, la connexion va à l'adresse vérifiée, les redirections sont vérifiées à nouveau ; limites de taille et de temps ; texte seulement, donné au modèle comme données ([documentation sur d'autres sites web](../adapters.md#documentation-on-other-web-sites)) |
| Modèle → actions | La sortie du modèle est une donnée ; les actions sont vérifiées par rapport au registre et demandent la même approbation que toute tâche |
| Autres programmes d'IA → OpsTend ([MCP](../mcp.md)) | Un accès d'IA séparé qui ne fonctionne que sur `/mcp` et `/a2a` ; au plus le rôle d'opérateur ; aucun outil n'approuve une tâche ni ne touche un secret, et les routes d'approbation refusent les sessions d'IA ; origines de navigateur étrangères refusées ; chaque appel audité |
| Autres agents → Zorec ([MCP `ask_zorec`, A2A](../agents.md)) | Le même accès d'IA décide de ce que voit Zorec et s'il prépare des tâches ; une tâche préparée attend une personne ; Zorec n'obtient ni shell, ni console, ni application pour un autre programme ; son modèle et la permission d'envoyer des données du parc à l'extérieur sont des paramètres d'OpsTend, jamais ceux de l'appelant ; 20 questions par accès en 5 minutes ; chaque question auditée avec l'accès, le protocole et les tâches ; un seul interrupteur le désactive |
| Zorec pour un administrateur | Interrogé dans l'application web, Zorec travaille avec les droits de la personne qui demande, administrateur compris, revérifiés avant chaque offre et chaque appel d'outil ; avec un jeton d'API, par MCP ou A2A, il reste au plus opérateur. Un changement n'est toujours qu'un bouton, puis une tâche qu'une personne approuve ; une tâche rédigée par Zorec que seuls les administrateurs peuvent approuver n'est jamais lancée par les règles. Zorec peut proposer tout réglage, même un réglage qui déplace des droits ou le contrôle (automatisation et règles d'approbation, connexion, Zorec lui-même, secrets et contrôleurs, journal d'audit) : l'aperçu de la tâche dit alors ce qu'il déplace. Les valeurs des réglages d'administrateur sont montrées à la personne sur le bouton, pas envoyées au modèle |

## Autres systèmes d'agents

Des systèmes d'agents comme Hermes Agent, Claude Code ou Codex peuvent poser des
questions à Zorec et lui confier des tâches par MCP (`ask_zorec`) ou A2A
([comment](../agents.md)). Ce qui vaut, quoi que fasse l'autre agent :

- **L'accès d'IA décide.** Zorec reçoit les droits de l'accès, jamais plus qu'un
  opérateur. Un accès en lecture seule reçoit des réponses et des propositions, jamais
  une tâche préparée.
- **Une personne approuve.** Les changements de Zorec deviennent des tâches demandées par
  `ai:<access>` ; aucun protocole n'a de moyen d'approuver, et les routes d'approbation
  refusent les sessions d'IA.
- **Moins que dans l'application.** Pour un autre programme, Zorec n'a ni commandes de
  shell, ni console, ni application dans laquelle agir, quoi que les paramètres
  permettent aux personnes.
- **Les règles d'OpsTend pour le modèle.** Le modèle, et le droit pour les données du
  parc de quitter le réseau, sont des paramètres d'OpsTend. Un modèle hors du réseau sans
  cette permission n'est pas utilisé.
- **Limité et enregistré.** 20 questions par accès en 5 minutes ; chaque question figure
  dans le journal d'audit (`zorec.agent`) avec l'accès, le protocole, les tâches et le
  modèle. Le nom propre du programme est enregistré tel qu'il le donne, ce qui ne prouve
  rien.
- **Désactivable.** *Travailler pour d'autres agents d'IA* sous Paramètres → Zorec et IA
  le désactive.

Ce qu'OpsTend ne peut pas contrôler, c'est ce que l'autre agent fait avec ses autres
outils et avec les réponses. Une réponse contient des noms et des états de votre parc ;
ne donnez à cet agent qu'un accès avec les droits dont il a besoin, et lisez une tâche
préparée avant de l'approuver. L'Agent Card sous `/.well-known/agent-card.json` est
publique, comme la page de connexion : elle dit que Zorec est là et en quelle version,
rien sur le parc.

## Machines sur un autre site

Un hôte ajouté comme **externe** est le plus exposé à l'extérieur. En l'ajoutant, vous
choisissez jusqu'où vous lui faites confiance. **Entièrement de confiance** le traite
comme une machine à la maison : il peut recevoir une voix et reprendre des applications,
par exemple dans un cluster de serveurs loués, et quiconque le prend contrôle le parc.
**Géré**, le réglage par défaut, reçoit les mêmes mises à jour, sauvegardes et
applications que toute autre machine, mais ne fait qu'exécuter :

- De tout ce qu'un membre du cluster peut demander à un autre, il ne peut que rendre
  compte de lui-même : qu'il est en vie, l'inventaire de sa propre machine, la santé de
  ses propres applications et qu'il a supprimé l'ancienne copie de l'une d'elles. Le
  leader vérifie chaque rapport par rapport au certificat du nœud. Toute autre demande
  est refusée et enregistrée, de même que chaque nouveau point d'accès tant qu'il n'est
  pas listé.
- Il ne peut ni recevoir de voix, ni distribuer de codes de connexion, ni commander
  d'autres machines. La planification n'en fait jamais un votant.
- Qu'une machine soit externe est décidé par qui crée son code de connexion, pas par la
  machine qui l'utilise.
- Son application web ne montre que l'endroit où se connecter. Les jetons d'API n'y
  fonctionnent pas.

Sous **Cluster et rôles → Peut décider**, vous choisissez lesquels de vos nœuds
entièrement de confiance peuvent être contrôleurs. Un nœud exclu perd sa voix, un nœud à
la fois, même s'il dirige à ce moment-là. Il reste un membre à part entière avec les
données du cluster ; pour lui retirer cela aussi, ajoutez-le à nouveau comme géré.

### Ce que détient une machine gérée

Une machine gérée ne fait pas partie du consensus du cluster. Elle ne garde **aucune
copie des données du cluster et aucune clé des secrets enregistrés**. Le leader lui
envoie toutes les quelques secondes une *vue* avec seulement :

- les noms et adresses des nœuds, et lesquels peuvent décider ;
- sa propre machine, ses propres applications (et celles déplacées ailleurs dont elle
  doit arrêter l'ancienne copie), leurs adaptateurs et leur santé ;
- les certificats qui ne sont plus les bienvenus, et le nom de la copie la plus récente
  de l'état d'OpsTend (elle garde cette [copie](reprise-apres-sinistre.md), qu'elle ne
  peut pas lire).

Quand les secrets sont dans OpenBao, la vue dit aussi où il se trouve et à quel certificat se
fier, mais rien qui permette de s'y connecter. La machine s'authentifie avec son propre
certificat du cluster, et OpenBao ne la laisse lire que les secrets de ses propres applications
(et ce qu'une personne a accordé).

Elle ne détient ni comptes, ni jetons d'API, ni secrets, ni règles d'automatisation, ni
tâches, ni rien sur les applications des autres machines. Quand un contrôleur lui
demande de démarrer ou de modifier une application, la commande porte juste les secrets
dont cette application a besoin, et ils sont enregistrés sur cette machine comme secrets
propres de l'application.

**Les machines ajoutées avant cela** avaient une copie complète. Dès qu'elles exécutent
cette version, elles la suppriment, clé comprise, et réécrivent leurs fichiers de base de
données. Ce qui était sur le disque avant peut encore être récupérable. Si vous avez un
jour douté d'une telle machine, supprimez-la, [remplacez la clé de
données](#remplacer-la-cle-de-donnees) et changez les secrets que vous aviez enregistrés.

Qui s'introduit dans une machine gérée peut lire ce que détiennent ses propres
applications, et peut rapporter des choses fausses sur elle-même. Il ne peut rien lire
ni modifier d'autre par OpsTend.

## Connexion

Les mots de passe sont enregistrés sous forme de hachages scrypt ; les sessions sont des
cookies HttpOnly avec protection CSRF, et les tentatives de connexion sont limitées. Pour
qu'un redémarrage ou une mise à jour ne déconnecte personne, chaque nœud garde ses
sessions dans un fichier à lui (`sessions.db` dans le répertoire de données, mode 0600,
jamais dans le stockage répliqué ni dans une sauvegarde) : seulement un hachage SHA-256
de chaque jeton de session, le compte, son état à la connexion et l'expiration. Le jeton
CSRF est dérivé du jeton de session et n'est pas conservé du tout. La déconnexion, un mot
de passe ou un rôle modifié, un second facteur et la suppression du compte mettent fin
aux sessions conservées comme avant ; rejoindre un autre cluster ou une restauration les
oublie. Sous
**Paramètres → Sécurité de connexion**, vous pouvez ajouter un **second facteur** : un
code temporel d'une application d'authentification (RFC 6238), configuré avec un code
QR.

- Un code fonctionne une fois, sur chaque nœud du cluster.
- Dix codes de récupération sont affichés une fois, pour un téléphone perdu ; chacun
  fonctionne une fois. Seuls leurs hachages sont gardés, et la clé partagée est
  enregistrée chiffrée.
- Les tentatives sont limitées par personne, quelle que soit l'adresse d'où elles
  viennent. Quelqu'un qui a le mot de passe peut donc aussi vous bloquer quelques
  minutes.
- Le désactiver ou obtenir de nouveaux codes de récupération demande le mot de passe et
  un code. Les jetons d'API ne peuvent pas changer la façon dont quelqu'un se connecte.
- Les deux perdus : `sudo opstend second-factor-off <user name>` sur une machine de votre
  propre réseau. Qui est root là-bas contrôle OpsTend de toute façon ; les machines d'un
  autre site ne peuvent pas le faire.
- Les jetons d'API sont des identifiants à part : un second facteur ne s'applique pas à
  eux. Donnez-leur des durées de vie courtes.

### Comptes

Les administrateurs ajoutent des personnes sous **Paramètres → Comptes**. Un rôle vaut
pour tout le parc ; les droits par site n'existent pas encore.

| Rôle | Peut |
| --- | --- |
| Lecteur | tout voir et ne rien changer, sauf son propre mot de passe, son second facteur et sa langue |
| Opérateur | en plus, modifier les systèmes et approuver les tâches |
| Administrateur | en plus, gérer les comptes, le cluster, les paramètres et les consoles |

- Ajouter, modifier ou supprimer un compte demande le mot de passe de l'administrateur
  lui-même.
- Chaque requête relit le compte : un nouveau rôle, un nouveau mot de passe ou une
  suppression met fin aux sessions de cette personne sur chaque nœud, dès que le nœud a
  le changement. Activer un second facteur met fin à ses autres sessions de la même façon.
- Supprimer un compte supprime aussi les jetons d'API que cette personne a créés. Un
  jeton n'a jamais plus de droits que son créateur n'en a maintenant.
- Il y a toujours au moins un administrateur, et personne ne supprime son propre compte.
- Une tâche déjà approuvée s'exécute quand même si la personne qui l'a approuvée est
  supprimée.

**Le compte de secours.** Un administrateur local est le compte de secours : le premier
administrateur créé à l'installation et, sur une installation plus ancienne, le plus ancien
administrateur local (marqué automatiquement, une fois). **Paramètres → Comptes** le
signale. Il se connecte avec un mot de passe enregistré ici ; il fonctionne donc quand un
fournisseur d'identité est hors service, sur une machine isolée du cluster et après une
restauration. Il ne peut être ni supprimé ni rétrogradé, pas même par un autre
administrateur. Pour le remplacer, ouvrez **Modifier** sur un autre administrateur local et
faites de ce compte le compte de secours ; il y en a toujours exactement un. D'autres
comptes locaux restent possibles : seul celui-ci bénéficie de la protection supplémentaire.

**Mot de passe de l'unique administrateur perdu ?** Exécutez `sudo opstend emergency-reset`
dans un terminal sur une machine disposant d'une voix (`ssh -t` convient). Après que vous
avez tapé `reset`, la commande définit un mot de passe aléatoire pour le compte de secours
(`--user <name>` choisit un autre administrateur local), désactive son second facteur,
met fin à ses sessions sur tous les nœuds et affiche le mot de passe une seule fois. Le mot
de passe n'est ni journalisé ni écrit dans un fichier, et le journal d'audit indique « root
on this machine » sans lui. La commande a besoin du service en marche et de la majorité du
cluster : si l'un manque, elle le dit et ne change rien. Une machine d'un autre site la
refuse. Qui est root sur une machine disposant d'une voix contrôle OpsTend de toute façon.
Les jetons d'API du compte continuent de fonctionner ; révoquez-les sous **Paramètres →
Accès API** s'ils faisaient partie de la perte.

Les passkeys ne sont pas encore prises en charge.

### Se connecter avec votre fournisseur d'identité

Sous **Paramètres → Comptes**, OpsTend peut proposer un bouton pour se connecter avec
n'importe quel fournisseur **OpenID Connect** : authentik, Keycloak, Zitadel, Microsoft
Entra ID, Google et d'autres.

1. Chez le fournisseur, créez un client pour OpsTend et enregistrez les adresses de
   redirection que la page affiche, une par contrôleur
   (`https://<controller>:8443/api/auth/oidc/callback`). Un client confidentiel reçoit un
   secret ; un client public fonctionne aussi, avec PKCE seul.
   Avec le service de connexion de la flotte, un nouveau client n'admet que les membres de
   son **groupe** (`<name>-users` si vous n'en nommez pas un autre ; `*` signifie tous les
   comptes) : ajoutez-y celles et ceux qui doivent se connecter, dans l'interface
   d'administration d'authentik, ou nommez un groupe de l'annuaire (Directory). Qui n'y
   figure pas est refusé ; votre compte local continue de fonctionner.
2. Dans OpsTend, saisissez l'adresse du fournisseur (son *issuer*), l'identifiant et le
   secret du client, et quels **groupes** deviennent administrateurs, opérateurs ou
   lecteurs. *Tester la connexion* lit les paramètres et les clés du fournisseur.

Comment c'est vérifié :

- Flux Authorization Code avec **PKCE** (S256), `state` et `nonce` ; le code ne compte
  que dans le navigateur qui a commencé la connexion, et une seule fois.
- La signature du jeton d'identité est vérifiée avec les clés publiées du fournisseur
  (RSA, ECDSA, EdDSA ; jamais HMAC ni "none"), ainsi que son émetteur, son audience, son
  expiration et son nonce.
- Les groupes viennent du jeton ou du point d'accès userinfo (claim `groups` par défaut ;
  `realm_access.roles` pour les rôles de realm de Keycloak). **Personne n'entre sans un
  groupe qui reçoit un rôle**, et le rôle suit les groupes à chaque connexion.
- Le secret du client est enregistré chiffré comme les autres secrets ; on peut faire
  confiance à une autorité privée du fournisseur pour cette seule connexion.

Ce qui change pour les personnes qui se connectent ainsi :

- Elles n'ont pas de mot de passe dans OpsTend. Là où une action demande votre mot de
  passe (comptes, code de récupération, clé de données, stockage hors du parc), une
  connexion des **dix dernières minutes** compte à la place ; sinon, déconnectez-vous et
  reconnectez-vous.
- Leur second facteur est l'affaire du fournisseur.
- **Les comptes locaux continuent de fonctionner**, et personne ne peut supprimer ou
  rétrograder le dernier administrateur local : quand le fournisseur est en panne, ce
  compte est le moyen de revenir.

Testé le 1er décembre 2026 avec Keycloak 26.8 dans le lab, dans un vrai navigateur, avec
un client confidentiel et l'autorité propre du fournisseur.

## Les tâches et ce qu'on peut leur donner

Chaque changement est une tâche. `POST /api/jobs` ne crée des tâches libres que pour des
actions dont les paramètres n'ont pas besoin d'autre vérification ; les actions qui
modifient des applications, le cluster ou le VPN sont préparées par leurs propres points
d'accès. Quoi qui ait préparé une tâche, son exécution vérifie de nouveau ce qui compte :
une application ne reçoit que les secrets enregistrés pour elle, une sauvegarde doit
appartenir à l'application nommée dans l'aperçu, et rien n'est démarré une seconde fois
tant que son hôte répond. Supprimer des nœuds et modifier le VPN demandent l'approbation
d'un administrateur.

## Vulnérabilités des hôtes et des applications

Toutes les six heures, le leader analyse chaque hôte Linux géré et l'image de chaque
application en cours ; **Analyser maintenant** sur la page Sécurité lance une analyse
entre-temps (au plus une fois toutes les dix minutes), et un hôte est réexaminé quand une
tâche a installé ses mises à jour.

D'où vient le savoir sur les failles est un service système, décrit dans
[Données de vulnérabilités](donnees-de-vulnerabilites.md) :

- Le [service de données de vulnérabilités](https://github.com/grethel-labs/advisories),
  géré par OpsTend comme service système (une nouvelle installation le met en place
  d'elle-même) ou le vôtre ailleurs. L'analyse n'interroge que ce service ; OpsTend n'a
  pas de recherche propre. Pour les images, Trivy tourne comme conteneur d'un digest
  fixe, ainsi aucun scanner n'est installé nulle part, et ne fait que lister le contenu
  (un document CycloneDX) du digest qui tourne réellement ; il ne télécharge aucune base.
  Rien de l'analyse ne quitte votre réseau ; un parc sans internet peut être analysé tant
  que le service a ses données.

Ce qui ne peut pas être vérifié n'est jamais montré comme sain : une image qui ne peut
pas être analysée, un hôte qui ne répond pas, une distribution pour laquelle le service
n'a pas de données (Fedora et Arch Linux ARM n'en ont nulle part ; Arch Linux seulement dans un service qui copie son propre suivi de sécurité) apparaissent chacun comme
*Analyse de sécurité incomplète* avec la raison et quoi faire. Sans données de
vulnérabilités (pas de service, chargement en cours, pas de réponse), un constat et un
incident indiquent *Données de vulnérabilités indisponibles depuis …* et pourquoi ; ce
qui était connu reste, le durcissement des hôtes est toujours vérifié, et les mesures de
protection fondées sur des constats connus continuent. OpsTend répare et déplace un
service qu'il gère comme toute application.

Une image qu'une mise à jour propose est vérifiée dès qu'elle est proposée (secrets intégrés
et réglages de l'image), et l'aperçu de la mise à jour en donne le résultat
([Mises à jour des applications](mises-a-jour-applications.md#ce-que-contient-une-image-nouvellement-proposee)). Les constats sont à examiner ;
ils ne bloquent rien.

En plus des failles des paquets d'une image, l'analyse signale les **avis de sécurité du
logiciel de l'application lui-même** qui concernent sa version en service : les avis de
GitHub sur son dépôt source et les entrées d'OSV le concernant, que le service de données de
vulnérabilités récupère quand OpsTend recherche de nouvelles versions (voir
[Mises à jour des applications](mises-a-jour-applications.md#notes-de-version-et-avis-de-securite)).
Ce sont des constats du même type, classés de la même façon ; GitHub et OSV n'apprennent
du service que le nom du dépôt et la version en service. Une version qui en corrige un est proposée de
façon plus urgente, jamais installée d'elle-même là où elle demanderait sinon.

Un constat garde le jour où il a été vu pour la première fois. Un constat qu'une analyse
ultérieure ne trouve plus est montré comme corrigé pendant 30 jours.

Une application compte comme atteinte depuis internet quand elle a une entrée publique
active et ouverte à des adresses hors des réseaux privés – par l'entrée d'OpsTend ou par
votre propre proxy inverse –, ou quand elle propose un port sur une machine d'un autre
site (un serveur loué n'a pas de réseau devant lui). L'entrée publique elle-même compte
aussi. Un port qu'un adaptateur marque comme destiné au public, sans entrée, n'est
joignable que dans le réseau local et ne compte pas. Quand une application qu'internet
atteint a une faille de la liste de la CISA des vulnérabilités exploitées connues,
OpsTend propose de **retirer ses entrées publiques** (le nom cesse de répondre,
l'application continue de tourner à l'intérieur) et de l'**isoler** : elle redémarre une
fois sans port publié et garde ses données. *Rouvrir* rétablit exactement les ports
qu'elle avait. Ce sont toutes des tâches ordinaires avec aperçu et retour en arrière.

### Proxmox VE

L’analyse complète vérifie aussi chaque système Proxmox qu’utilise OpsTend, par son API
et avec le jeton d’OpsTend (en lecture seule) :

| Constat | Gravité | Quand |
| --- | --- | --- |
| Le pare-feu Proxmox est désactivé | élevée | le pare-feu du centre de données est désactivé : aucune règle d’un nœud ou d’un invité n’est appliquée |
| Le pare-feu d’un invité est désactivé | faible | le pare-feu du centre de données est activé, mais pas celui de l’invité, ou aucune de ses cartes réseau ne l’utilise |
| root peut se connecter sans second facteur | élevée | `root@pam` n’a aucun facteur TOTP, WebAuthn, U2F ou Yubico (les clés de récupération seules ne comptent pas) |
| Un utilisateur peut se connecter sans second facteur | moyenne | tout autre utilisateur actif, sauf `opstend@pve` (qui ne se connecte qu’avec son jeton) |
| Un jeton d’API a tous les droits de root | élevée | un jeton de `root@pam` sans séparation des privilèges |
| Un jeton d’API a tous les droits de son utilisateur | moyenne | tout autre jeton sans séparation des privilèges, sauf celui d’OpsTend |
| Proxmox ne sauvegarde rien | moyenne | aucune tâche de sauvegarde n’est activée |
| Un invité ne fait partie d’aucune tâche de sauvegarde | faible | des tâches de sauvegarde sont activées, mais aucune ne sélectionne l’invité (une tâche désactivée ne compte pas, même si la liste de Proxmox la compte) |
| Il manque des privilèges au rôle d’OpsTend dans Proxmox | moyenne (configuration) | le rôle `OpsTend` a moins de privilèges qu’il n’en reçoit ([exploitation](exploitation.md#ajouter-des-hotes-dans-lapplication-web)) ; seulement pour un système Proxmox ajouté dans l’application web avec le propre jeton d’OpsTend, jamais pour un système du fichier de configuration |

Les constats sur tout le cluster apparaissent une fois, sur son premier nœud. Proxmox ne
répond aux listes des utilisateurs et des seconds facteurs qu’avec l’utilisateur du compte
lorsque celui-ci n’a ni `Sys.Audit` ni `User.Modify` sur `/access/groups` ; OpsTend le
vérifie d’abord, et sans ces droits la vérification est « incomplète », pas « en ordre ».
Un système Proxmox qui ne répond pas garde ses constats. Les règles du pare-feu se trouvent
sous **Réseau → Sources**
([sources réseau](../network-sources.md#the-firewall-of-a-proxmox-system)).

## L'entrée publique

L'entrée est le seul endroit d'un parc destiné à être ouvert sur internet ; elle est donc
construite pour détenir peu et atteindre peu.

**Ce qu'elle est.** Un conteneur avec Caddy, sur un hôte que vous choisissez : à partir de
l'image officielle dans la version que nomme l'adaptateur d'OpsTend, ou d'une image à
vous, nommée par son digest et vérifiée avant de tourner ([contrat
d'emplacement](../reference/interfaces.md#public-entry)). Elle tourne comme toute
application : sa propre plage d'utilisateurs, aucun nouveau privilège, un système de
fichiers racine en lecture seule, toutes les capacités retirées sauf celles que reçoit
chaque conteneur et `NET_BIND_SERVICE`, la seule qu'un adaptateur peut demander. Elle
détient les clés privées des certificats des noms publiés et son compte auprès de
l'autorité de certification, et rien d'OpsTend : aucun jeton, aucun certificat de
cluster, aucun secret d'application.

**Ce qu'elle peut atteindre.** D'elle-même, rien d'autre qu'internet (pour l'autorité de
certification ; une autorité à vous dans un réseau privé est ouverte comme une adresse et
un port). Pour chaque publication active, exactement une adresse et un port : par un
réseau qui lui est propre avec le seul service sur le même hôte, ou par une règle de
pare-feu vers un autre hôte. Tant qu'une publication est active, un port marqué pour le
public n'accepte de nouvelles connexions que de l'entrée ; une seconde règle de pare-feu
sur l'hôte de l'application y veille. Une entrée sur un hôte externe passe par le VPN, où
le hub la laisse atteindre cette seule adresse et ce seul port. Retirer ou supprimer une
publication retire de nouveau ces chemins ; `nft list table inet opstend_isolation` sur
un hôte les montre.

**Ce que signifie une intrusion là.** Quelqu'un qui prend le conteneur de l'entrée peut
lire et modifier le trafic de chaque nom publié, utiliser les clés des certificats
jusqu'à leur révocation, et parler aux ports publiés des applications publiées – ce
qu'internet peut faire de toute façon pour les entrées ouvertes, et plus qu'il ne peut
faire pour les entrées limitées à des plages d'adresses. Il ne peut atteindre ni l'hôte,
ni d'autres applications, ni d'autres ports, ni le réseau local, ni OpsTend. Limiter une
entrée à des plages d'adresses ne remplace donc pas la connexion propre d'une
application.

**Comment elle est modifiée.** Seulement par des tâches. La configuration est générée à
partir de ce qui est enregistré et ne contient jamais de texte d'une personne en dehors
du nom d'hôte vérifié, des plages d'adresses et des paramètres de l'autorité de
certification. Caddy la valide avant qu'elle ne soit chargée ; une configuration refusée
ne remplace jamais celle en service. L'interface d'administration écoute sur un socket
Unix dans le conteneur, pas sur un réseau. L'agent root d'OpsTend n'accepte les règles de
pare-feu de l'entrée que sous forme de liste validée (adresses, ports, noms
d'interfaces), jamais sous forme de texte pour le pare-feu.

**Une image à vous.** Les vérifications disent que l'image contient un Caddy 2 qui
accepte la configuration d'OpsTend et démarre dans l'isolation. Elles ne disent pas ce
qu'il y a d'autre dedans. Un plugin tourne dans la même isolation – il n'atteint pas plus
de l'hôte ou du réseau que l'entrée –, mais il voit chaque requête de chaque nom publié et
les clés des certificats. Utilisez une image que vous avez construite ou à laquelle vous
faites confiance. Son digest fixe ce qui tourne ; OpsTend l'analyse pour les
vulnérabilités connues comme toute image en cours et ne propose pas de mises à jour pour
elle. Avec votre propre proxy inverse, rien de cette section ne vaut : OpsTend n'y isole
rien.

**Cibles qui parlent HTTPS.** L'entrée vérifie leur certificat par rapport à ce qu'une personne
a confirmé ([le certificat de la cible](../publishing.md#the-targets-certificate)) ; une
machine qui prend l'adresse de la cible ne reçoit donc aucune requête. Pour montrer un
certificat avant que quoi que ce soit ne soit ouvert, l'agent root d'OpsTend exécute une seule
commande fixe, `opstend entry-certificate`, sur un hôte proche de la cible. Elle prend une
adresse IPv4 d'un réseau privé (RFC 1918, ou la plage partagée 100.64.0.0/10), un port et ce à
quoi comparer. Elle ne se connecte jamais à l'hôte lui-même, à son lien local ni à internet, ne
fait que des négociations TLS, se termine après 45 secondes et n'affiche que des certificats et
le résultat de la vérification.

**Pages d'administration.** Un adaptateur peut nommer des chemins qui ne devraient pas être
ouverts sur internet, et la publication les bloque sauf si une personne en décide autrement
([chemins fermés](../publishing.md#closed-paths)). L'entrée refuse aussi les autres
graphies d'un tel chemin, y compris avec des paramètres de chemin ou des barres obliques
inverses. Elle ne peut pas savoir ce qu'une application lit de plus dans un chemin (un chemin
qu'elle décode deux fois, des caractères Unicode ressemblants, ou un en-tête qui en nomme un
autre) : la connexion propre à l'application reste nécessaire.

**Ce qui n'y est pas.** L'entrée ne demande une connexion que devant les noms qui
l'exigent, par le service système Utilisateurs et connexion ; elle ne filtre pas les
requêtes (pas de pare-feu applicatif web) et ne limite pas la fréquence à laquelle une
adresse peut demander. Les métriques propres de Caddy sont désactivées : elles tiennent
des compteurs par graphie du nom demandé, qu'un inconnu pourrait utiliser pour remplir la
mémoire. OpsTend compte les requêtes à partir du journal d'accès à la place.

**OpsTend lui-même sous un nom public.** L'application web d'OpsTend se publie comme
n'importe quel port d'un hôte (cible : le contrôleur, port 8443, la cible parle HTTPS).
Le port 8443 compte comme port d'administration, la connexion devant lui est donc le
réglage par défaut. Si la connexion d'OpsTend utilise le même service d'identité
(*Se connecter avec votre fournisseur d'identité*, avec l'adresse de retour du nom
public), la connexion à l'entrée est reprise : le bouton connecte sans redemander. Les
comptes locaux restent utilisables derrière l'entrée et à l'adresse propre du
contrôleur. OpsTend voit le nom public dans `Host`, même quand la cible parle HTTPS, et
ne prend l'adresse de la personne dans `X-Forwarded-For` que pour les requêtes venant
de l'adresse de tunnel d'une entrée : les limites de tentatives et le journal nomment
ainsi la personne, et non l'entrée.

## Secrets

OpenBao garde les secrets des applications et des services ; OpsTend ne garde intégrées
que ses propres données d'accès. Voir [Secrets et OpenBao](secrets.md).

Un secret qu'OpsTend a généré pour une application (le mot de passe de sa propre page,
par exemple) n'est montré qu'à un administrateur connecté à l'application web, jamais
avec un jeton d'API, un à la fois sous **Secrets générés** sur la page de l'application.
Chaque fois est enregistrée dans le journal d'audit (`workload.secret.reveal`), et la
réponse n'est pas mise en cache.

Les secrets se trouvent dans des fichiers sous `/etc/opstend/secrets` (0600,
propriétaire `opstend`) ou dans des identifiants systemd. Ils ne sont jamais enregistrés
dans l'état répliqué, les tâches, les journaux ni le contexte de Zorec. Les jetons
d'adhésion sont l'exception : le secret à usage unique est répliqué pour que tout votant
puisse vérifier la preuve ; il expire après 30 minutes et est supprimé à l'usage.
Un jeton créé par une tâche pour sa propre nouvelle machine virtuelle cesse aussi d'être valable
quand cette tâche se termine : une machine que personne ne finit ne peut donc pas adhérer plus
tard. Les jetons créés par une personne ne sont liés à aucune tâche, pas plus que ceux d'un
leader dans une version antérieure.

### Valeurs supprimées

Une valeur qu'OpsTend supprime (une clé ou un jeton qui attendait une tâche, un secret) est
effacée dans ses fichiers de base de données au moment de la suppression. Le journal répliqué
la porte encore jusqu'à son compactage : après 1000 changements, et dans tous les cas en un
jour. Les journaux d'écriture anticipée sont ensuite vidés. Les fichiers écrits par une
version plus ancienne sont réécrits une fois, quand le disque a la place pour le double de
leur taille.

Ce qui reste au-delà : les copies de l'état d'OpsTend faites avant la suppression (chiffrées,
sept sur chaque nœud et une à l'extérieur), les sauvegardes ou instantanés du disque ou de la
machine virtuelle, et ce que le disque garde lui-même des blocs réécrits (courant avec les
SSD). Si une valeur supprimée a pu fuiter, changez-la.

## Remplacer la clé de données

Les secrets enregistrés sont chiffrés avec une **clé de données** que détient chaque nœud
qui garde les données du cluster. Remplacez-la sous **Paramètres → Sauvegarde OpsTend**
(cela demande votre mot de passe ; les jetons d'API ne le peuvent pas), par exemple après
avoir supprimé une machine à laquelle vous ne faites plus confiance.

1. Le leader crée la nouvelle clé. Chaque nœud qui garde les données la récupère,
   chiffrée pour son propre certificat ; les machines gérées n'en reçoivent jamais.
2. Une fois que chaque contrôleur joignable l'a, et au moins une majorité, tous les
   secrets sont chiffrés à nouveau et la clé actuelle change, en une seule étape. Un
   secret enregistré à ce moment précis n'est pas écrasé ; il suit juste après.
3. À partir de là, plus rien de chiffré avec une clé antérieure n'est accepté. Chaque
   nœud retire l'ancienne clé dès que rien dans sa copie n'en a besoin. Un nœud qui était
   absent récupère la nouvelle clé à son retour.

Vos applications continuent de tourner ; rien ne doit être redémarré. Une nouvelle
[copie de l'état d'OpsTend](reprise-apres-sinistre.md) est faite tout de suite. Les
copies plus anciennes s'ouvrent toujours avec le code de récupération et contiennent
l'ancienne clé.

**Ce que cela ne fait pas :** cela ne rend pas de nouveau secret un mot de passe que
quelqu'un a peut-être déjà lu, par exemple sur un disque volé. Changez ces mots de passe
eux-mêmes.

## Limites de l'automatisation

Le travail perturbant attend la fenêtre de maintenance, sauf si un problème dont
l'exploitation est connue est joignable de l'extérieur. Quand les mises à jour de sécurité
s'installent (tout de suite, exploitation connue tout de suite, ou toutes dans la fenêtre,
avec un seuil facultatif selon la gravité ou l'EPSS) est un réglage à part
([exploitation](exploitation.md#quand-les-mises-a-jour-de-securite-sinstallent)). Chaque cible a un budget de
nouvelles tentatives et un délai de refroidissement ; quand ils sont épuisés, OpsTend
s'arrête et demande. L'arrêt d'urgence met en pause tous les changements automatiques.

Les tâches que les règles ont approuvées et qui attendent encore sont jugées selon les
règles telles qu'elles sont au moment où elles démarreraient : l'arrêt d'urgence les
retient, une catégorie qui n'est plus automatique vous demande, et une fenêtre de
maintenance déplacée les déplace. Ce que vous avez approuvé vous-même s'exécute comme
approuvé.

## La sauvegarde et la reprise d'OpsTend lui-même

Les copies de l'état d'OpsTend contiennent tout ce qu'il faut pour contrôler le parc ;
elles n'existent donc que chiffrées. Seul le code de récupération les ouvre ; le cluster
garde la moitié publique de sa paire de clés. Créer un code demande le mot de passe de
l'administrateur, et les jetons d'API ne peuvent ni en créer un ni télécharger une copie.
La reprise demande d'être root sur un nœud.

Après une reprise, les messages d'avant sont refusés ; un contrôleur abandonné ne peut
donc pas reprendre le cluster (voir [reprise après sinistre](reprise-apres-sinistre.md)).
Un nœud qui reçoit un historique plus récent ne le reprend que d'un contrôleur qu'il
connaît. Sur le port de cluster, un nœud ne peut demander des voix ou envoyer des données
qu'en son propre nom.

## Signaler

Veuillez signaler les vulnérabilités de façon confidentielle par les GitHub security
advisories de `grethel-labs/opstend`.

## Certificats du cluster et retrait de machines

Les nœuds ne se parlent que par TLS 1.3 avec des certificats de l'autorité propre du
cluster. Chaque requête est aussi vérifiée par rapport au certificat présenté sur cette
connexion :

- Un nœud ne rend compte que de lui-même.
- Un nœud d'un autre site **sans voix** (en général la machine la plus exposée) ne peut
  pas commander les autres : ni commandes, ni consoles, ni mises à jour, ni données
  poussées, ni trafic de consensus.
- Les certificats des nœuds supprimés sont refusés, même tant qu'ils sont encore valides.

Les certificats des nœuds sont valables 90 jours. Chaque nœud renouvelle le sien, avec la
même clé, 30 à 40 jours avant la fin, sans redémarrage. La clé de l'autorité est détenue
par les nœuds votants ; perdre ou supprimer le premier nœud n'empêche donc pas de
nouveaux certificats. Si un nœud n'a pas pu renouveler à temps, **Exploitation** vous
sollicite 14 jours avant la fin.

**Supprimer une machine** (Cluster et rôles → Supprimer) est une tâche. L'aperçu nomme ce
qui fait obstacle (applications qui tournent encore sur une machine en bonne santé, le
service VPN, trop peu de votants restants) et ce qui sera perdu. L'approuver refuse dès
lors le certificat de la machine et oublie ses applications, ses sauvegardes et son
inventaire.

Ce qu'elle avait déjà, elle le garde. Une machine **gérée** n'avait ni copie des données
du cluster ni clé. Un **contrôleur ou membre** avait les deux : s'il a été volé ou
compromis, [remplacez la clé de données](#remplacer-la-cle-de-donnees) **et** changez
les mots de passe, jetons et clés que vous avez enregistrés dans OpsTend.

### Limite connue : tout membre peut écrire les données du cluster

Tout membre actuel, y compris un nœud sans voix, peut transmettre des écritures au
leader, parce que son application web permet d'y travailler. Une machine compromise
pourrait s'en servir pour modifier les données du cluster, ce qui inclut les tâches.
Traitez chaque nœud comme une infrastructure de confiance, et supprimez-en un tout de
suite si vous le soupçonnez.

## Échange de clés et ordinateurs quantiques

Quelqu'un qui enregistre aujourd'hui du trafic chiffré pourrait l'ouvrir plus tard avec
un ordinateur quantique. Voici ce qu'utilise chaque connexion d'OpsTend :

| Connexion | Échange de clés |
| --- | --- |
| Nœud ↔ nœud (port du cluster, TLS 1.3 mutuel) | `X25519MLKEM768`, X25519 combiné à ML-KEM-768. Là où le Python du nœud peut choisir les groupes TLS (3.15 et plus), le port du cluster n'accepte rien d'autre, tant que chaque nœud sait utiliser ce groupe ; tant qu'un nœud ne le peut pas (un nœud d'une version antérieure pendant une mise à jour, ou un nœud avec un OpenSSL plus ancien), les autres acceptent aussi les groupes classiques, pour qu'il reste joignable. Avec un Python plus ancien, OpenSSL 3.5 place ce groupe en premier, si bien que les nœuds s'accordent sur lui, mais un client qui ne propose que des groupes classiques n'est pas refusé. `cluster.post_quantum: preferred` accepte aussi les groupes classiques, pour un nœud dont l'OpenSSL ne connaît pas le groupe hybride |
| Navigateurs et autres clients ↔ port web | `X25519MLKEM768` d'abord ; X25519 et les courbes NIST restent acceptés, pour que les clients plus anciens continuent de fonctionner. Les clients qui ne parlent que TLS 1.2 obtiennent un groupe classique |
| Clés remises à un nœud (la clé de données à l'adhésion, les clés de données et la clé de la CA par le port du cluster) | ECDH P-256 et ML-KEM-768 ensemble : les deux secrets partagés entrent dans un seul HKDF-SHA256, comme dans X-Wing. Un nœud d'une version antérieure ne propose pas de clé ML-KEM et reçoit ECDH P-256 seul |
| WireGuard entre le hub VPN et les nœuds d'OpsTend sur d'autres sites | Curve25519 et une clé pré-partagée aléatoire pour chaque paire, gardée chiffrée dans le cluster, remplacée chaque jour et après le retrait d'un nœud. Les tunnels existants en reçoivent une d'eux-mêmes dès que chaque nœud a une version qui la conserve. Un VPN que vous gérez vous-même utilise ce que dit sa configuration |
| SSH vers les hôtes | Le choix d'OpenSSH, avec les versions actuelles `mlkem768x25519-sha256` |

Non couvert : les signatures des certificats (ECDSA, Ed25519), Web Push (P-256, fixé
par sa norme) et le chiffrement des copies d'état d'OpsTend lui-même.

Un nœud dans une machine virtuelle libvirt est joint par un port de son serveur (47500 à
47599). Ce port ne laisse passer que les adresses des nœuds de la flotte, et le port de
cluster continue de décider qui appelle d’après le seul certificat client. La liste des
adresses vient de ce que la flotte sait de ses nœuds, jamais de ce que le nœud de la machine
dit de lui-même. Le serveur configure la nouvelle machine : il reçoit la clé de configuration
à usage unique et le jeton d’adhésion à usage unique sur l’entrée standard. Cela ne lui donne
aucun pouvoir nouveau, car un serveur peut de toute façon lire les disques de ses machines.
Si un nœud est inscrit sous un nom, les dernières adresses de ce nom passent aussi (jusqu’à
8) ; c’est toujours le certificat qui décide.

## Ce que l'isolation ne couvre pas

- **Les VM et conteneurs que vous créez vous-même** dans Proxmox ou libvirt utilisent vos
  réseaux tels que vous les avez configurés ; OpsTend ne les isole pas.
- Une application **autorisée dans le réseau local** peut atteindre vos appareils ;
  autorisez-le seulement là où c'est nécessaire. Les autres appareils de ce réseau la
  voient comme son hôte.
- Une **faille du noyau** qui s'échappe d'un conteneur brise aussi cette limite. Gardez
  les hôtes à jour ; faites tourner dans une VM un logiciel auquel vous ne faites pas du
  tout confiance.
- Les appareils que vous passez à un conteneur (GPU, USB) sont partagés avec lui.

## Copies de conteneurs

La commande `container clone` de Podman n'emporte pas la protection : observé avec Podman 5.7,
la copie d'un conteneur avec son propre espace de noms utilisateur, des capabilities retirées
et no-new-privileges n'a aucun des trois, root à l'intérieur est donc root sur l'hôte. L'agent
la refuse. Sur un hôte Linux, OpsTend crée la copie à nouveau à partir de la commande qui a
créé l'original, sous le nouveau nom, avec les réseaux et la règle de redémarrage que
l'original a maintenant ; les volumes sont partagés et montés avec la correspondance
d'identifiants de l'original, aucun propriétaire ne change sur le disque.
L'agent la vérifie comme tout nouveau conteneur : sans la protection elle est refusée, quel
que soit l'auteur de l'original. Cela vaut pour les volumes donnés avec `--volume` et avec `--mount` ; le changement de
propriétaire (`U`) de l'original ne passe pas à la copie. Un volume avec sa propre
correspondance d'utilisateurs (`idmap`), ou qui propage les montages (`shared`, `slave`),
empêche la copie, et la tâche le dit.
Le `.Config.Env` du conteneur n'est pas lu. Les valeurs
données avec `--env` font partie de la commande : elles passent à la copie et sont retirées
des messages d'erreur.

Une copie qu'une version antérieure a créée avec `container clone` est détectée et peut être recréée.
Tant que son original existe, elle reçoit sa correspondance d'identifiants. Si l'original n'existe
plus, elle reçoit une plage à elle : toutes les copies des mêmes volumes sont recréées ensemble, leurs
fichiers (ceux écrits en tant qu'utilisateurs de l'hôte et ceux de la plage de l'original) passent aux
mêmes utilisateurs de la nouvelle plage, et les bits set-user-ID des fichiers écrits en tant que root
sont supprimés. Tous les nouveaux conteneurs sont créés avant que rien ne change sur le disque ; tant
que le premier n'a pas démarré, un échec remet en place conteneurs et propriétaires. La tâche indique
les commandes pour sauvegarder d'abord les volumes. Une copie qui accède à des dossiers ou au réseau
de l'hôte, partage ses données avec un conteneur qu'OpsTend n'a pas créé, ou contient des fichiers
dont rien n'indique la plage, peut seulement être supprimée ; ses volumes restent.
Podman 4 ne sait pas désigner la plage de l'original par rapport à celle de la copie. Avec
Podman 4.3 à 4.9, OpsTend écrit les deux : il demande à Podman quelle plage il attribuerait, crée la
copie avec cette plage et vérifie avant son premier démarrage qu'aucun autre conteneur ne l'a. La
copie est aussi séparée que les autres. Il en va de même à la copie. Avant Podman 4.3, seule une copie
unique peut être recréée. Podman 4 ne sait pas non plus changer après coup si un conteneur démarre
avec la machine : les conteneurs arrêtés y sont recréés avec les mêmes volumes ; si une application
déménage et que son ancien emplacement ne peut pas être empêché de démarrer, le déménagement est annulé.

## SSH avec des clés seulement

L'analyse de durcissement signale un hôte qui accepte les mots de passe en SSH. Le constat
propose une tâche qui écrit `/etc/ssh/sshd_config.d/01-opstend-ssh.conf`
(`PasswordAuthentication no`, `KbdInteractiveAuthentication no`) ; ce fichier est lu avant
celui de cloud-init, et dans OpenSSH la première valeur l'emporte. Rien n'est écrit sans
qu'une personne ayant encore un compte se soit connectée avec une clé au cours des 90 derniers
jours ; `sshd -t` et les réglages effectifs sont vérifiés avant le rechargement, et l'ancien
état revient en cas de problème. Pour un hôte accessible depuis Internet, OpsTend propose la
tâche de lui-même ; la refuser garde les mots de passe. Rien ne change sans tâche approuvée.
Pour autoriser à nouveau les mots de passe, supprimez le fichier et rechargez SSH.

Les tâches qui corrigent un constat de sécurité ont leur propre règle, **Corriger les constats
de sécurité** dans **Paramètres → Automatisation**, distincte des changements réseau. Une tâche
lancée depuis un constat attend toujours votre approbation. Avec **Signaler seulement**,
OpsTend n'en propose pas non plus de lui-même. Tant que vous ne fixez pas cette règle, elle
suit celle des changements réseau.

Avec un annuaire connecté, l'analyse signale aussi la règle FreeIPA `allow_all` (tout compte
sur tous les hôtes). OpsTend ne modifie pas les règles de l'annuaire.
