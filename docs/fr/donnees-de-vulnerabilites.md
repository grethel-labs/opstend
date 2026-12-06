# Données de vulnérabilités

[English](../vulnerability-data.md) · [Deutsch](../de/schwachstellendaten.md) · **Français** · [Italiano](../it/dati-di-vulnerabilita.md) · [Español](../es/datos-de-vulnerabilidades.md)

L'analyse de sécurité doit savoir quels paquets et quelles images ont des failles
connues. D'où vient ce savoir est un service système à part entière, **Données de
vulnérabilités**, sous **Applications → Services système**. Trois choses peuvent le
remplir :

| | Ce qui répond | Ce qui quitte votre réseau |
| --- | --- | --- |
| **Intégré** (par défaut) | [osv.dev](https://osv.dev), le catalogue KEV de la CISA et l'API EPSS, interrogés directement par le nœud qui dirige | les noms et versions des paquets installés, vers osv.dev ; les numéros CVE trouvés, vers api.first.org |
| **Géré par OpsTend** | le [service de données de vulnérabilités](https://github.com/grethel-labs/advisories), qui tourne comme application sur l'un de vos hôtes | rien de l'analyse ; le service télécharge ses données |
| **Le vôtre** | un tel service qui tourne ailleurs, à une adresse que vous indiquez | rien de l'analyse, si le service est dans votre réseau |

Le modifier est réservé aux administrateurs. Chaque changement est écrit dans le journal
d'audit.

## Intégré

Rien à configurer. Le nœud qui dirige doit atteindre `api.osv.dev`, `www.cisa.gov` et
`api.first.org`. Il demande aussi peu que possible : une entrée d'osv.dev est téléchargée
une fois et gardée jusqu'à ce qu'osv.dev dise qu'elle a changé, le catalogue KEV est
récupéré par une requête conditionnelle au plus une fois par heure, et les scores EPSS
sont gardés un jour. Ces copies se trouvent dans `cache/vulnerabilities.json` dans le
répertoire de données du nœud ; elles ne sont pas répliquées et peuvent être supprimées à
tout moment. Quand osv.dev répond « trop de requêtes », OpsTend attend aussi longtemps
qu'il le demande.

Les images des applications sont analysées par Trivy, qui tourne comme conteneur d'un
digest fixe sur le nœud qui dirige et télécharge sa propre base de données depuis
`ghcr.io` (ou `mirror.gcr.io`).

## Un service de données de vulnérabilités

Le service garde sa propre copie de la base OSV, du catalogue KEV et des scores EPSS et
répond en une requête par hôte ou par image. OpsTend lui envoie :

- pour un **hôte** : la liste des paquets installés avec leurs versions et le nom OSV de
  la distribution (par exemple `Debian:12`) ;
- pour une **image** : la liste de son contenu sous forme de document **CycloneDX**.
  Trivy écrit cette liste (`trivy image --format cyclonedx`) sans analyser et sans
  télécharger de base de vulnérabilités.

Rien d'autre n'est envoyé : aucun nom d'hôte, aucune adresse, aucune configuration. La
clé qu'envoie OpsTend est gardée chiffrée dans le stockage propre d'OpsTend, quoi qui
remplisse l'emplacement des secrets, et n'apparaît dans aucune tâche, aucun journal ni
aucune réponse de l'API.

Un parc sans internet peut être analysé ainsi, tant que le service a ses données. L'image
de Trivy elle-même doit alors être récupérée une fois, ou venir de votre miroir de
registre.

### Votre propre service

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

Pour cesser de l'utiliser, **Revenir à « Intégré »** : l'analyse interroge de nouveau les
services publics et OpsTend oublie la clé.

### Géré par OpsTend

**Laisser OpsTend gérer le service** prépare une tâche :

1. l'application *Advisories* est installée sur l'hôte que vous choisissez (ou sur un
   hôte qui a assez de place), avec une clé créée par OpsTend et l'adresse de l'hôte dans
   son paramètre `names` ;
2. OpsTend lit l'adresse et l'autorité de certification dans l'application elle-même
   (son action `connection`, exécutée par le moteur de conteneurs de l'hôte, pas par le
   réseau). Dès lors, il ne se fie qu'à cette autorité pour le service ;
3. OpsTend attend que le service ait chargé ses données pour la première fois. Cela fait
   plusieurs gigaoctets et peut prendre des heures ; la tâche et la carte disent où il en
   est. D'ici là, l'analyse continue d'utiliser ce qu'elle utilisait avant ;
4. OpsTend pose une vraie question au service, et ce n'est que si la réponse est juste
   que l'analyse l'utilise.

**Revenir à « Intégré » et supprimer le service** est aussi une seule tâche : l'analyse
bascule d'abord, puis l'application et les données qu'elle a téléchargées sont
supprimées.

L'application peut atteindre `storage.googleapis.com` (les archives OSV),
`www.cisa.gov` et `epss.empiricalsecurity.com`, et rien d'autre. Ses données peuvent être
téléchargées de nouveau ; elles ne font donc pas partie des sauvegardes.

#### HTTPS

L'adaptateur livré (advisories 1.0.0) sert **uniquement en HTTPS**, sur le port 8444 ;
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

Un service que vous faites tourner sans OpsTend doit seulement répondre à l'API du même
contrat : connectez-le comme le vôtre.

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

## Quand le service ne répond pas

L'analyse le dit une fois, comme constat et comme incident : *Service de données de
vulnérabilités injoignable depuis le …*, avec la raison (pas de connexion, certificat non
accepté, clé refusée, …) et quoi faire. Les constats d'avant restent tels quels. Ensuite,
selon **Tant que le service ne répond pas, interroger directement les services
publics** :

- **activée** (par défaut) : l'analyse utilise la recherche intégrée jusqu'à ce que le
  service réponde de nouveau. Les noms et versions des paquets vont alors à osv.dev.
- **désactivée** : rien ne quitte votre réseau. La page montre les constats de la
  dernière analyse qui a fonctionné, et les nouvelles failles ne sont pas trouvées
  jusqu'à ce que le service réponde de nouveau.

Un service dont les données ont plus de sept jours reçoit un constat à part. Ce pour quoi
le service n'a pas de données n'est jamais montré comme sain : chaque distribution dans
ce cas est un constat *Analyse de sécurité incomplète* sur son hôte ou son application,
qui dit combien de paquets sont inconnus. Le contenu d'une image qui n'est pas un paquet
système et qu'aucune donnée de vulnérabilités ne décrit (un type de paquet pour lequel OSV
n'a pas de données) est nommé une fois par image, comme constat de faible gravité.

## Ce qu'aucune source ne couvre

Personne ne publie, pour **Fedora** et **Arch Linux ARM**, de données vérifiables paquet par
paquet : OSV n'en a pas, et Trivy ne vérifie pas ces systèmes. OpsTend installe leurs
mises à jour, mais ne peut pas dire quelles failles connues ont leurs paquets. Un tel
hôte affiche *Analyse de sécurité incomplète* avec cette raison, quoi qui remplisse cet
emplacement.

**Arch Linux** n'est pas non plus dans OSV. Avec la recherche intégrée, OpsTend compare
ses paquets au [suivi de sécurité d'Arch Linux](https://security.archlinux.org/)
(`https://security.archlinux.org/issues/all.json`, téléchargé au plus une fois par heure
par le nœud qui dirige). Un service de données de vulnérabilités ne couvre pas Arch
Linux ; avec un tel service dans cet emplacement, un hôte Arch Linux affiche *Analyse de
sécurité incomplète*.

Les mêmes constats disent quelles mises à jour en attente d'Alpine, d'openSUSE Tumbleweed
et d'Arch Linux corrigent un problème de sécurité (leurs gestionnaires de paquets ne le
disent pas) : voir [Mises à jour des machines Linux](exploitation.md#mises-a-jour-des-machines-linux).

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
  avaient les données du service.
- **Analyser maintenant** (opérateurs et administrateurs) lance une analyse sans attendre
  la suivante, au plus une fois toutes les dix minutes.
- **Corrigé au cours des 30 derniers jours** : les constats qu'une analyse ultérieure n'a
  plus trouvés, avec le jour où ils ont été vus pour la première fois. Un hôte est
  réexaminé dès qu'une tâche a installé ses mises à jour.

Zorec répond à « D'où viennent les données de vulnérabilités ? » et à « Quel âge ont les
données de vulnérabilités ? » à partir des mêmes faits, dans chaque langue de
l'application et sans modèle de langage.

## API

`GET /api/vulnerability-data` (tout compte connecté) montre l'emplacement, jamais la clé.
Les routes qui le modifient sont dans la [référence de l'API
HTTP](../reference/api.md#vulnerability-data). `GET /api/security` contient `source` (ce
qu'a utilisé la dernière analyse) et `resolved`.
