# Données de vulnérabilités

[English](../vulnerability-data.md) · [Deutsch](../de/schwachstellendaten.md) · **Français** · [Italiano](../it/dati-di-vulnerabilita.md) · [Español](../es/datos-de-vulnerabilidades.md)

L'analyse de sécurité doit savoir quels paquets et quelles images ont des failles
connues, et la carte des versions d'une application, quels avis de sécurité concernent
son propre logiciel. D'où vient ce savoir est un service système à part entière,
**Données de vulnérabilités**, sous **Applications → Services système**. Il est rempli
par le [service de données de vulnérabilités](https://github.com/grethel-labs/advisories),
et par rien d'autre :

| | Ce qui répond | Ce qui quitte votre réseau |
| --- | --- | --- |
| **Géré par OpsTend** (par défaut) | le service, qui tourne comme application sur l'un de vos hôtes | rien de l'analyse ; le service télécharge ses données |
| **Le vôtre** | un tel service qui tourne ailleurs, à une adresse que vous indiquez | rien de l'analyse, si le service est dans votre réseau |

OpsTend n'a pas de recherche propre : il n'interroge lui-même ni osv.dev, ni le catalogue
KEV de la CISA, ni EPSS, ni les avis de GitHub. Sans le service, il n'y a pas de données
de vulnérabilités, et OpsTend le dit partout (voir [Sans données](#sans-donnees)).

Le modifier est réservé aux administrateurs. Chaque changement est écrit dans le journal
d'audit.

## Une nouvelle installation

OpsTend met le service en place lui-même, comme service système : aucune étape pour une
personne. La tâche est celle décrite sous [Géré par OpsTend](#gere-par-opstend) ;
l'autogestion la crée dans ses premières minutes, dans le domaine **Configurer et
réparer les services système** (Paramètres → Automatisation) :

- avec **Équilibré** et **Automatisation complète**, elle s'exécute aussitôt ;
- avec **Attention**, elle attend une approbation. La page Automatisation et
  **Applications → Services système** l'affichent avec **Examiner et approuver**.

OpsTend choisit l'hôte : un hôte Linux avec Podman et de la place pour le service (voir
[Ressources](#ressources)), un hôte à la maison avant un hôte extérieur, jamais l'hôte
de l'entrée publique, et parmi ceux-là celui qui a le plus de place. Si aucun hôte ne
convient, rien n'est installé et l'emplacement dit pourquoi et ce dont le service a
besoin.

Jusqu'à la fin du premier chargement, l'emplacement indique *Données de vulnérabilités
indisponibles depuis …* avec la raison *Le service de données de vulnérabilités est en
cours de configuration*.

## Une installation qui utilisait la recherche intégrée

Les versions précédentes d'OpsTend interrogeaient directement osv.dev, le catalogue KEV
de la CISA et EPSS quand aucun service n'était configuré, et s'y repliaient tant qu'un
service ne répondait pas. Cette recherche est supprimée. Après la mise à jour :

- les constats trouvés avec elle restent tels quels ; rien n'est considéré comme corrigé
  parce qu'elle a disparu ;
- l'emplacement, la page Sécurité et Zorec indiquent *Données de vulnérabilités
  indisponibles depuis …* (le moment de la mise à jour), *les constats affichés
  proviennent de l'ancienne recherche intégrée d'OpsTend* et ce qui se passe ensuite ;
- OpsTend prépare la tâche **Passer les données de vulnérabilités au service
  advisories**. Elle attend toujours une approbation, quels que soient les paramètres
  d'automatisation : elle montre chaque étape avant de l'exécuter, vérifie le service
  avec une vraie question avant que l'analyse ne l'utilise, et revient en arrière si une
  étape échoue. **Arrêter et supprimer le service** l'annule plus tard.
- Si la tâche est refusée, OpsTend ne la propose plus de lui-même ; **Laisser OpsTend
  gérer le service** sur l'emplacement la prépare de nouveau. Si elle échoue, elle est
  proposée de nouveau à l'approbation, avec la raison dans la tâche échouée.

Un service que vous aviez connecté (le vôtre ou un service géré par OpsTend) reste
utilisé ; seule l'option *Tant que le service ne répond pas, interroger directement les
services publics* disparaît.

## Géré par OpsTend

**Laisser OpsTend gérer le service** (ou l'autogestion, voir plus haut) prépare une
tâche :

1. l'application *Advisories* est enregistrée sur l'hôte choisi, avec une clé
   qu'OpsTend génère et scelle aussitôt, et l'adresse de l'hôte dans son paramètre
   `names` ;
2. elle est déployée comme toute application : scellée, sauvegardée (sans ses données,
   voir plus bas), mise à jour selon les règles de son adaptateur ;
3. OpsTend lit l'adresse et l'autorité de certification dans l'application elle-même (son
   action `connection`, exécutée par l'environnement de conteneurs de l'hôte, pas par le
   réseau). Dès lors, il ne fait confiance qu'à cette autorité pour le service ;
4. OpsTend attend que le service ait chargé ses données pour la première fois ; la tâche
   et la carte indiquent où il en est. D'ici là, l'analyse utilise ce qu'elle utilisait
   avant, ou indique qu'elle n'a pas de données ;
5. OpsTend pose une vraie question au service, et l'analyse ne l'utilise que si la
   réponse est juste.

**Arrêter et supprimer le service** est aussi une tâche : l'analyse cesse d'abord de
l'utiliser, puis l'application et les données qu'elle a téléchargées sont supprimées.
Dès lors, il n'y a plus de données de vulnérabilités jusqu'à ce que vous configuriez de
nouveau le service ou connectiez le vôtre ; OpsTend ne le remet pas en place de lui-même
après qu'une personne l'a supprimé.

L'application peut joindre `storage.googleapis.com` (les archives OSV), `www.cisa.gov`,
`epss.empiricalsecurity.com` et, dans un adaptateur qui répond aux questions sur les
dépôts, pour les avis des applications, `api.osv.dev` et `api.github.com` ; rien
d'autre. Ses données peuvent être téléchargées de nouveau, elles
ne font donc pas partie des sauvegardes.

### Réparé et déplacé comme toute application

Le service est une application comme une autre : OpsTend le redémarre quand il tombe et
le déplace vers un autre hôte quand son hôte disparaît. Une reprise n'a pas besoin de
données de vulnérabilités. Quand, après un déplacement, le service répond à une nouvelle
adresse, son certificat ne nomme pas encore cette adresse : OpsTend exécute alors de
lui-même **Se connecter au service de données de vulnérabilités à sa nouvelle adresse**
(domaine *Configurer et réparer les services système*), qui écrit la nouvelle adresse
dans son certificat et relit sa connexion. Ses données sont téléchargées de nouveau sur
le nouvel hôte ; d'ici là, l'emplacement indique depuis quand il n'y a pas de données.

### HTTPS

L'adaptateur livré (advisories 1.1.0) sert **uniquement en HTTPS**, sur le port 8444 ;
le HTTP simple n'est pas publié. À son premier démarrage, le service crée sa propre
autorité de certification et un certificat pour les noms de son paramètre `names`, et
garde les deux dans son volume. OpsTend n'envoie la clé que sur TLS vérifié par rapport à
cette autorité, jamais par rapport aux autorités publiques.

- **Mises à jour et changements.** Après une mise à jour, un changement de paramètres,
  une restauration ou un déplacement de l'application, OpsTend relit sa connexion dans la
  même tâche. Une nouvelle autorité (son volume a été perdu et le service en a créé une
  nouvelle) ou une nouvelle adresse est utilisée dès lors, et une nouvelle autorité est
  écrite dans le journal d'audit.
- **Relire la connexion** (sur la carte, pour les administrateurs) fait la même chose
  dans une tâche à part : nécessaire quand l'analyse signale que le certificat du service
  n'a pas été accepté, par exemple après que ses données ont été recréées en dehors
  d'OpsTend.
- **Jamais de retour au HTTP simple.** Une fois qu'une autorité est connue pour
  l'application, OpsTend ne lui parle plus en HTTP ; il dit quoi faire à la place.
- **Passer à HTTPS.** Un service installé à partir de l'adaptateur d'une version plus
  ancienne (advisories 0.2.0, HTTP simple sur le port 8080) continue de fonctionner comme
  avant. La carte dit que sa clé traverse le réseau en clair et propose **Passer à
  HTTPS** : une tâche qui fait passer l'application à l'adaptateur tel qu'il est livré
  maintenant (HTTPS uniquement, l'adresse à laquelle OpsTend l'atteint dans son
  certificat), essayée d'abord sur une copie de ses données comme tout changement de
  paramètres, puis relit sa connexion et laisse l'analyse l'utiliser. Si une étape
  échoue, la tâche revient en arrière : l'application tourne en HTTP simple comme avant et
  l'analyse continue de l'utiliser. Le miroir reste dans le volume et n'est pas
  téléchargé de nouveau. Le passage est la [mise à jour
  d'adaptateur](mises-a-jour-applications.md#mises-a-jour-dadaptateur) que reçoit chaque
  application, avec l'adresse dans son certificat ; la mise à jour d'adaptateur proposée
  sous **Versions** sur la page de l'application exécute la même tâche. Une fois le
  service atteint en HTTPS, une mise à jour d'adaptateur est une mise à jour simple,
  après laquelle OpsTend relit la connexion.

### Votre propre image

Le service de [grethel-labs/advisories](https://github.com/grethel-labs/advisories) est
le choix par défaut, pas le seul. OpsTend fait tourner tout adaptateur qui propose
l'emplacement (`provides: [vulnerability-data]`) et respecte le contrat décrit dans
[Interfaces → Slot contracts](../reference/interfaces.md#vulnerability-data) : un
adaptateur à vous, approuvé, par exemple avec votre build du service ou une image de
votre miroir de registre. Quand il y en a plusieurs, la carte demande lequel ; un
adaptateur à qui manque une partie du contrat est listé avec ce qui lui manque et n'est
pas proposé.

### Applications qui utilisent le service

Une application qui indique `uses: [{slot: vulnerability-data}]` dans son adaptateur
reçoit le service sans que personne ne saisisse une adresse ou une clé : les variables
`OPSTEND_VULNERABILITY_DATA_URL`, `OPSTEND_VULNERABILITY_DATA_TOKEN` et, pour un service
avec sa propre autorité, `OPSTEND_VULNERABILITY_DATA_CA_FILE`. La clé est créée pour cette
seule application, conservée scellée comme tout secret, jamais affichée ni journalisée, et
désactivée quand l'application est supprimée. Le réseau de l'application reste fermé, sauf
l'unique adresse et l'unique port du service. OpsTend maintient cela à jour quand le
service se déplace ou que sa clé change. Cela fonctionne pour un service qu'OpsTend
exécute et dont l'adaptateur a les actions `client-key-add` et `client-key-revoke` ; pour
un autre, OpsTend le dit et ne transmet pas sa propre clé. Détails :
[Services an application uses](../reference/interfaces.md#services-an-application-uses).

## Votre propre service

**Connecter votre propre service** demande l'adresse, une clé et, si le certificat du
service ne vient pas d'une autorité publique, l'autorité à laquelle se fier (PEM).

- L'adresse commence par `https://`. Le simple `http://` n'est accepté que pour une
  adresse dans votre propre réseau : l'adresse d'une machine gérée par OpsTend, ou une
  adresse privée.
- **Tester** demande son état au service et lui pose une vraie question (une ancienne
  version d'`openssl`). Il indique si le service répond et l'âge de ses données, et
  n'enregistre rien.
- **Tester et enregistrer** fait la même chose et n'enregistre qu'un service qui répond.
- La clé enregistrée n'est envoyée qu'à l'adresse pour laquelle elle a été enregistrée :
  une adresse modifiée demande à nouveau la clé.

Tant qu'OpsTend gère le service, arrêtez-le d'abord, puis connectez le vôtre.
**Déconnecter** cesse d'utiliser votre service et oublie la clé ; dès lors, il n'y a pas
de données de vulnérabilités jusqu'à ce que vous en connectiez un de nouveau ou laissiez
OpsTend le gérer.

**Ce que vous choisissez pendant qu'OpsTend met en place son propre service reste.** Le
premier chargement prend un moment ; si vous connectez ou déconnectez votre service
entre-temps, la mise en place ne bascule pas l'analyse vers le service installé. Sa tâche
le dit. L'application reste installée et inutilisée ; retirez-la sous Applications si vous
n'en voulez pas. Une clé ne va qu'à l'adresse pour laquelle elle a été donnée, aussi quand
un changement est annulé : si un autre nœud dirige alors et n'a plus votre ancienne clé,
la tâche dit qu'il faut la saisir de nouveau.

## Ce qu'OpsTend envoie

Le service garde sa propre copie de la base OSV, du catalogue KEV et des scores EPSS et
répond en une requête par hôte ou par image. OpsTend lui envoie :

- pour un **hôte** : la liste des paquets installés avec leurs versions et le nom OSV de
  la distribution (par exemple `Debian:12`) ;
- pour une **image** : la liste de son contenu sous forme de document **CycloneDX**.
  Trivy écrit cette liste (`trivy rootfs --format cyclonedx`) sans analyser et sans
  télécharger de base de vulnérabilités ; il tourne comme conteneur d'un digest fixe là
  où tourne l'image ;
- pour les **avis d'une application** (la carte des versions, voir
  [mises à jour des applications](mises-a-jour-applications.md#notes-de-version-et-avis-de-securite)) : le dépôt GitHub de son
  logiciel et l'étiquette de la version en cours, et les numéros CVE des avis trouvés,
  pour leur entrée KEV et leur score EPSS. Le service interroge pour cela api.osv.dev et
  GitHub et garde chaque réponse six heures. Un service qui ne sait pas répondre
  à ces questions (advisories 1.0.0 et antérieurs) sert toujours l'analyse ; la carte des versions indique qu'il faut mettre à jour son application.

Rien d'autre n'est envoyé : aucun nom d'hôte, aucune adresse, aucune configuration. La
clé qu'envoie OpsTend est gardée dans OpenBao avec les secrets des autres services, seul
OpsTend la lit, et elle n'apparaît dans aucune tâche, aucun journal ni aucune réponse de
l'API.

## Le scanner

Trivy se contente de lister le contenu d'une image ; il s'exécute comme un conteneur d'un digest fixe. Ce scanner est contrôlé comme tout logiciel dont OpsTend dépend, et non par Trivy :

- **Approuvé par digest exact.** Les versions que OpsTend peut exécuter sont listées avec le digest de l'index multi-architecture et de chaque manifeste de plateforme (amd64, arm64, ppc64le, s390x). L'épinglage d'un hôte doit en faire partie ; tout autre digest est refusé.
- **Signé par l'amont.** Chaque index approuvé porte la signature Sigstore de Trivy, de l'identité du workflow de publication de Trivy pour cette version précise (émetteur GitHub Actions). Les signatures sont livrées avec OpsTend : une flotte sans internet ou avec un miroir de registre vérifie de la même façon, car seul le digest compte, jamais le registre. `opstend verify-scanner` contrôle l'épinglage ; avec `--version 0.77.0 --index sha256:…` (et `--registry` pour un miroir) il contrôle un candidat sur un nœud de laboratoire et affiche l'entrée à approuver.
- **Révocable immédiatement.** Un administrateur peut révoquer un digest sur un hôte sans attendre une version : `/etc/opstend/scanner-policy.json` avec `{"revoked": {"sha256:…": "why"}}`.
- **Ce qui se passe.** Un scanner non approuvé, révoqué ou non vérifié ne s'exécute pas : les images restent comme elles étaient connues, avec un constat par application (non sain) et un constat sur le scanner sous **scanner/trivy**. Si seul le renouvellement de la preuve échoue (pas de route vers la racine de confiance de Sigstore), l'analyse continue 14 jours, avec un constat *La preuve n'a pas pu être renouvelée*. Les hôtes, les autres analyses et toutes les commandes restent inchangés.
- **Inventaire sans Trivy.** L'index signé désigne par digest l'inventaire SPDX de l'image issu de la construction : ses paquets Alpine et les modules Go du binaire de Trivy. OpsTend interroge le service de données de vulnérabilités à ce sujet, comme pour toute image, et lit les avis de sécurité de `aquasecurity/trivy` (alertes de chaîne d'approvisionnement comprises). La page Sécurité montre ce que cela couvre (composants, types, âge des données).
- **Identité observée.** Chaque exécution consigne le digest de l'image du scanner tel que les machines l'ont ; un nœud qui en a un autre est un constat.

## Sans données

Quand il n'y a pas de données de vulnérabilités utilisables (aucun service, un service
qui charge encore, un service qui ne répond pas, ou un service qu'OpsTend ne joint plus
après un déplacement), OpsTend ne le montre jamais comme « aucun constat » :

- **Analyse de sécurité.** Un constat et un incident : *Données de vulnérabilités
  indisponibles depuis …*, avec la raison (aucun service configuré, en cours de
  configuration, en attente d'approbation, pas de connexion, certificat refusé, clé
  refusée, …) et ce qu'il faut faire. Les vulnérabilités connues avant restent ouvertes,
  aucune n'est considérée comme corrigée. Le durcissement des hôtes est toujours vérifié
  (SSH, pare-feu, ports ouverts, mises à jour automatiques), ce qui ne demande pas de
  données. Rien ne quitte votre réseau. OpsTend demande au service chaque minute s'il
  répond de nouveau, et analyse dès qu'il le fait.
- **Avis des applications.** La carte des versions indique *Données de vulnérabilités
  indisponibles depuis … : les avis de sécurité ne sont pas connus*. Les avis connus avant
  restent, avec leurs constats.
- **Décisions.** Ce qui est connu reste connu, donc les mesures de protection qui en
  dépendent continuent : un correctif urgent pour une faille connue comme exploitée, la
  mise hors ligne d'un service exposé, une mise à jour qui corrige un avis connu. Rien
  n'est décidé parce qu'un constat semble avoir disparu. Chaque proposition qui dépend
  des données dit depuis quand elles manquent et pourquoi.
- **Réparation.** OpsTend redémarre ou déplace le service comme toute application ; cela
  ne demande pas de données de vulnérabilités.

Un service dont les données ont plus de sept jours reçoit un constat à part. Ce pour quoi
le service n'a pas de données n'est jamais montré comme sain : chaque distribution dans
ce cas est un constat *Analyse de sécurité incomplète* sur son hôte ou son application,
qui dit combien de paquets sont inconnus. Le contenu d'une image qui n'est pas un paquet
système et qu'aucune donnée de vulnérabilités ne décrit (un type de paquet pour lequel OSV
n'a pas de données) est nommé une fois par image, comme constat de faible gravité.

## Sans internet

Le service lui-même doit joindre ses sources : `storage.googleapis.com`, `www.cisa.gov`
et `epss.empiricalsecurity.com` pour sa copie, et `api.osv.dev` et `api.github.com` pour
les avis des applications. OpsTend et l'analyse n'envoient rien sur internet, dans aucun
cas.

- **Pas d'internet du tout.** Le service qu'OpsTend installe ne peut pas charger ses
  données ; la tâche attend à *Attendre que … ait chargé ses données de vulnérabilités
  pour la première fois*, et l'emplacement indique depuis quand il n'y a pas de données.
  Chargez-les plutôt depuis une copie : sur une machine avec internet,
  `advisories bundle export` écrit les données dans un fichier avec un manifeste ;
  `advisories bundle import FILE --manifest-sha256 SHA256` dans l'application les
  charge (voir le
  [guide d'exploitation](https://github.com/grethel-labs/advisories/blob/main/docs/operations.md)
  du service). Répétez-le pour garder les données à jour : au bout de sept jours,
  l'analyse indique que les données sont anciennes. Ou connectez un service à vous qui
  tourne là où il y a internet.
- **Le service ne joint pas api.osv.dev ou GitHub.** Les analyses fonctionnent ; la carte
  des versions indique que les avis des applications n'ont pas pu être récupérés, avec la
  raison du service, et garde ce qu'elle savait. Une réponse gardée sert tant que la
  source est injoignable.
- **L'image de Trivy** doit être téléchargée une fois, ou venir de votre miroir de
  registre, pour lister le contenu des images.

## Ressources

Ce qu'utilise le service, mesuré avec advisories 1.0 (les
[mesures](https://github.com/grethel-labs/advisories/blob/main/docs/operations.md#measured)
du service lui-même sur une grosse machine, et les valeurs marquées *ici* sur une
deuxième machine pour cette page) :

| | Écosystèmes par défaut (16) | Debian et Alpine seulement |
| --- | --- | --- |
| Premier chargement : téléchargement | 1,4 Go ; 1,5 Go (*ici*) | 0,1 Go (*ici*) |
| Premier chargement : durée | 4 min 42 s ; 5 min 46 s (*ici*) | 19 s (*ici*) |
| Disque après le premier chargement | 1,9 Go, de même *ici* | 0,2 Go (*ici*) |
| Disque au maximum, pendant le premier chargement | 3,0 Go, de même *ici* | – |
| Mémoire au maximum, pendant une actualisation | 506 Mo ; 508 Mo (*ici*) | 374 Mo (*ici*) |
| Mémoire du serveur au repos | 54 Mo | – |
| Mémoire au maximum, par rapport | 66–554 Mo (554 Mo : tous les noyaux d'une version d'Ubuntu non corrigée à la fois) | – |

advisories 1.1 ajoute Arch Linux au défaut : environ 1 Mo et 2 s de plus.

L'adaptateur demande **2 processeurs, 1 Go de mémoire et 8 Go de disque**, et OpsTend ne
place le service que sur un hôte qui a cette place. Sur une petite installation :

- un hôte avec 2 Go de mémoire peut faire tourner le service à côté de quelques
  applications ; une actualisation utilise un cœur pendant quelques minutes toutes les
  six heures ;
- le service qu'OpsTend installe ne copie que ce dont la flotte a besoin : les
  distributions de ses hôtes, Debian et Alpine (la base de la plupart des images de
  conteneur) et les langages des applications ; l'aperçu de la tâche les nomme.
  Avant de proposer le service, OpsTend demande à chaque hôte quelle distribution il
  utilise ; tant que l'un d'eux ne répond pas, il propose tout le défaut. Sans
  hôte Ubuntu, cela fait au plus environ 0,6 Go à télécharger au lieu de 1,5 Go : Ubuntu
  seul représente deux tiers du défaut. Un hôte avec une autre distribution qui arrive
  plus tard est ajouté tout seul (*Reproduire aussi … dans le service de données de
  vulnérabilités*). Une distribution que seule une version plus récente de l'adaptateur
  propose (Arch Linux depuis advisories 1.1) est ajoutée une fois l'application mise à
  jour ;
- vous pouvez changer le paramètre *Écosystèmes à copier* de l'application (par exemple
  `Debian,Alpine`). Un écosystème qui manque apparaît comme *Analyse de sécurité
  incomplète* sur les hôtes et les images qui en ont besoin, jamais comme sain ;
- juste avant l'installation, OpsTend demande à l'hôte combien de disque est libre sous
  `/var/lib`, où Podman garde les données des applications. Avec moins des 8 Go que
  demande l'adaptateur, ou si l'hôte ne peut pas le dire, rien n'est installé et la
  tâche dit pourquoi. Si un disque de données monté (sous `/srv`, `/mnt`, `/media`,
  `/data`, `/opt` ou `/home`) a assez de place, la tâche le nomme. Une configuration
  qui a échoué est réessayée d'elle-même après 10 et 30 minutes ; après le troisième
  échec, un incident nomme l'étape et la dernière erreur, et l'essai suivant attend votre
  approbation ;
- si un Raspberry Pi ou équivalent est le seul hôte, donnez au service un disque USB ou
  laissez un autre hôte le faire tourner.

## Ce qu'aucune source ne couvre

Personne ne publie, pour **Fedora**, de données vérifiables paquet par
paquet : OSV n'en a pas. OpsTend installe leurs mises à jour, mais ne peut pas dire
quelles failles connues ont leurs paquets. Un tel hôte affiche *Analyse de sécurité
incomplète* avec cette raison, quoi qui remplisse cet emplacement.

**Arch Linux** n'est pas non plus dans OSV ; la source est son propre
[suivi de sécurité](https://security.archlinux.org/). Un service de données de
vulnérabilités qui le copie répond pour les hôtes Arch Linux comme pour les autres ; l'adaptateur livré
(advisories 1.1.0) le copie. Un service plus ancien les laisse en *Analyse de sécurité incomplète*. OpsTend ne télécharge pas le suivi lui-même.

Les mêmes constats disent quelles mises à jour en attente d'Alpine, d'openSUSE Tumbleweed
et d'Arch Linux corrigent un problème de sécurité (leurs gestionnaires de paquets ne le
disent pas) : voir [Mises à jour des machines Linux](exploitation.md#mises-a-jour-des-machines-linux).

Sur **Arch Linux ARM**, les paquets que lui seul construit (les noyaux nommés linux-aarch64 et semblables, les fichiers de démarrage des cartes, ses propres dépôts alarm et aur, et tout paquet sans dépôt) apparaissent dans une note de la page Sécurité : *Paquets qu'aucune donnée de vulnérabilités ne couvre*. Leurs mises à jour ne sont jamais présentées comme mises à jour de sécurité ; le reste de la machine est classé comme sur Arch Linux, car Arch Linux ARM construit la même version de la plupart des paquets.

## Versions d'une distribution

Les distributions corrigent les failles dans les paquets de chaque version sans relever
la version upstream (rétroportages) : bash 4.4 sur openSUSE Leap 15.6 est corrigé, bien
qu'un avis sur Tumbleweed dise que bash est touché jusqu'à la version 7.0. Un avis sur
une autre version ne dit donc rien des paquets d'un hôte.

- OpsTend interroge avec le nom OSV de la version de l'hôte : `Debian:12`,
  `Ubuntu:24.04:LTS`, `Alpine:v3.21`, `openSUSE:Leap 15.6`, `openSUSE:Tumbleweed`,
  `SUSE:Linux Enterprise Micro 5.5`.
- **SUSE Linux Enterprise**, **SUSE Linux Micro** et **Red Hat Enterprise Linux** n'ont
  pas de tel nom : leurs avis nomment les produits et modules d'un service pack, ou les
  flux d'une version. OpsTend interroge avec le nom simple (`SUSE`, `Red Hat`) et ne
  compte que ce qu'un avis dit de la version de l'hôte (par exemple chaque produit de
  SUSE Linux Enterprise 15 SP6, ou RHEL 9 et le flux EUS de 9.4). Un avis qui ne
  concerne que d'autres versions est *inconnu*, jamais une faille ouverte : l'hôte
  affiche une seule note de faible gravité, *Avis d'autres versions non appliqués*,
  avec leur nombre. Avec un service de données de vulnérabilités, OpsTend lit ces avis
  auprès du service (`/v1/vulns/<id>`).

## Ce que montre la page Sécurité

- D'où venaient les données de la dernière analyse, quand l'analyse a tourné et quel âge
  avaient les données du service ; sans données, depuis quand et pourquoi.
- **Analyser maintenant** (opérateurs et administrateurs) lance une analyse sans attendre
  la suivante, au plus une fois toutes les dix minutes.
- **Corrigé au cours des 30 derniers jours** : les constats qu'une analyse ultérieure n'a
  plus trouvés, avec le jour où ils ont été vus pour la première fois. Un hôte est
  réexaminé dès qu'une tâche a installé ses mises à jour.
- **Couverture de la version en cours** : pour chaque version d'OpsTend que les nœuds exécutent (versions mélangées pendant un déploiement ou après un retour en arrière comprises), si les SBOM signés de la version ont été trouvés et vérifiés (*preuve vérifiée*), diffèrent de ce qui est installé sur ce nœud (*la preuve ne correspond pas*) ou manquent (*aucune preuve* : une lacune, jamais sain), avec les nœuds concernés ; et les services de sécurité (OpenBao, le service de données de vulnérabilités) avec le digest exact de l'image que chacun exécute et si son image a été analysée. Les SBOM vont au service à chaque analyse ; un nouvel avis pour une version inchangée est donc trouvé à l'analyse suivante ; si le service est hors service, les constats précédents restent.

Zorec répond à « D'où viennent les données de vulnérabilités ? » et à « Quel âge ont les
données de vulnérabilités ? » à partir des mêmes faits, dans chaque langue de
l'application et sans modèle de langage.

## API

`GET /api/vulnerability-data` (tout compte connecté) montre l'emplacement, jamais la
clé : `provider` (`managed`, `external` ou `none`), `unavailable` (depuis quand et
pourquoi il n'y a pas de données, ou null) et `pending` (la tâche qui met le service en
place, tant qu'elle est ouverte). Les routes qui le modifient sont dans la [référence de
l'API HTTP](../reference/api.md#vulnerability-data). `GET /api/security` contient
`source` (ce qu'a utilisé la dernière analyse ; `unreachable_since` et `problem` tant
qu'il n'y a pas de données) et `resolved`. `PUT /api/vulnerability-data` et le champ
`fallback` sont [dépréciés](compatibilite.md) et ne changent rien.
