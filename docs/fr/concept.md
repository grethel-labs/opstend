# Ce qu'est OpsTend

[English](../concept.md) · [Deutsch](../de/konzept.md) · **Français** · [Italiano](../it/concept.md) · [Español](../es/concept.md)

**OpsTend est un système qui gère lui-même un parc de machines.** Serveurs, mini-PC,
machines virtuelles et conteneurs – à la maison, au bureau, sur un serveur loué –
fonctionnent comme un seul système. Il se surveille lui-même, répare, met à jour et
protège ce qui y tourne, et ne vous demande que lorsqu'une personne doit décider.

Le but : exploiter de nombreuses machines sur plusieurs sites ne doit pas demander plus
d'efforts qu'une seule :

1. **Vous ajoutez une machine.** Elle rejoint le parc et prend sa part du travail.
2. **Vous ajoutez un logiciel.** Un adaptateur – écrit avec l'IA – le relie à OpsTend :
   installation, paramètres, surveillance, mises à jour, sauvegardes, pilotage et
   adaptation à votre environnement.
3. **Le parc s'en occupe.** Les problèmes sont remarqués et corrigés, dans le cadre de vos règles.
4. **Une intrusion reste à l'intérieur.** Les logiciels tournent isolés et n'atteignent
   pas le système qui les entoure.

![L'idée : une application, un cluster qui observe, décide et agit, des sites avec des applications isolées et leurs adaptateurs](../diagrams/concept-light.svg)

L'image montre l'idée. Où en est chaque partie aujourd'hui figure ci-dessous – cette liste
est la seule source qui fait foi, et elle ne compte que ce qui tourne sur de vrais systèmes.

<!-- generated:pillars (scripts/docs_reference.py) -->

<a id="fleet"></a>

## Un seul parc, sur tous les sites

*✅ fonctionne* · Serveurs, mini-PC, VM et conteneurs à la maison, au bureau et sur un VPS sont exploités comme un seul système depuis une application simple.

**Ce qui fonctionne aujourd'hui**

- Ajoutez des machines Linux (toute distribution et architecture) et Proxmox VE par recherche réseau, une connexion, un fichier (`opstend apply`) ou l'API.
- Une machine d'un autre site ne fait qu'exécuter : elle reçoit les mêmes mises à jour, sauvegardes et applications, ne peut rien décider pour les autres et ne détient ni les données du cluster ni la clé de ses secrets.
- Les machines distantes se connectent par le service WireGuard d'OpsTend (déplaçable, avec basculement automatique), par votre propre serveur VPN, ou par tout VPN dont elles font déjà partie.
- Plusieurs nœuds se partagent le travail ; le cluster survit à la perte de son leader. Les nœuds Proxmox peuvent être réunis en cluster HA.
- Les machines peuvent être retirées ; leur certificat est ensuite refusé. Les certificats se renouvellent d'eux-mêmes.
- Une seule application web pour le téléphone et l'ordinateur, en anglais, allemand, français, italien et espagnol. Ses tests de navigateur tournent dans Chromium, Firefox et le moteur de Safari (sous Linux, pas sur de vrais Mac, iPhone ou PC Windows).
- Les sources réseau partagent une même interface, et plusieurs à la fois sont réunies par adresse MAC, LLDP et adresse. Une machine Linux qui route entre des réseaux affiche ses réseaux, VLAN et clients DHCP, et le trafic entre eux est bloqué ou de nouveau autorisé par une tâche.

**Pas encore**

- OPNsense, OpenWrt, MikroTik et SNMP ont été testés sur des machines virtuelles, pas sur des commutateurs, pare-feu ou points d'accès matériels ; L’inventaire UniFi via les deux API a été testé sur une console réelle ; les modifications UniFi restent à vérifier sur le matériel.
- Pour l'instant, OpsTend ne gère que Linux. Les machines Windows et macOS ne sont pas gérées ; elles servent à utiliser OpsTend dans le navigateur.
- Des droits par site (qui peut exploiter quel lieu).
- SNMP, OPNsense, OpenWrt et MikroTik ne font que lire ; les modifications passent par UniFi et les routeurs Linux.

<a id="self-maintenance"></a>

## Les serveurs et les applications s'entretiennent d'eux-mêmes

*🟡 en partie* · OpsTend remarque les problèmes et les corrige de lui-même, dans le cadre de règles, de budgets et d'un arrêt d'urgence que vous maîtrisez.

**Ce qui fonctionne aujourd'hui**

- Chaque nœud vérifie ses applications toutes les 30 secondes ; après trois échecs, OpsTend les redémarre, ou les redéploie quand des éléments ont disparu. Les redémarrages sans effet s'espacent – après trois, le suivant attend 1, 3, 6, puis toujours 12 heures – et vous savez pourquoi.
- Un nœud qui n'entend aucun contrôleur pendant 90 secondes ne s'occupe plus que de sa propre machine, dans le cadre des règles d'automatisation, tient un journal de ce qu'il fait et le remet au journal du cluster à son retour. Testé avec trois processus OpsTend et sur des machines du labo, y compris quand un nœud redémarre pendant qu'il est coupé.
- Les nœuds en panne cèdent leurs rôles aux nœuds en bonne santé ; le service VPN se déplace de lui-même.
- Analyses de sécurité des hôtes Linux, classées selon ce qui est activement exploité ; les mises à jour de sécurité s'exécutent comme tâches dans la fenêtre de maintenance. Les mises à jour sont recherchées et installées sur Debian, Ubuntu, AlmaLinux, Fedora, openSUSE, Alpine et Arch, testées avec de vraies mises à jour sur des machines de laboratoire.
- OpsTend se met à jour depuis l'application, un contrôleur à la fois et le dirigeant en dernier, avec vérification de signature et retour en arrière si la nouvelle version ne répond pas. Testé sur des machines de laboratoire avec deux versions publiées.
- La sauvegarde la plus récente de chaque application est copiée vers un stockage hors du parc (S3 ou SFTP), chiffrée, en n'envoyant que ce qui a changé, et peut être récupérée. Testé avec S3 et SFTP sur des machines de laboratoire.
- Les copies hors de la flotte sont relues et comparées à ce qui a été enregistré à l'envoi (après chaque copie, chaque semaine ou à la demande) ; la copie vérifiée la plus récente de chaque application et de l'état d'OpsTend est conservée quand les anciennes copies sont éclaircies, et une copie qui échoue à la vérification est signalée. Les restaurations désignent leur copie par le nom complet de l'instantané. Les exercices de reprise sont enregistrés avec le point et la durée de reprise atteints. Testé en direct avec S3 (Garage) sur une machine de laboratoire, y compris un objet endommagé.
- OpsTend enregistre son propre état, chiffré pour un code de récupération que vous seul détenez, sur chaque nœud et, si un stockage hors du parc est configuré, hors du parc. Avec un seul contrôleur restant, il continue ; sans aucun, il est restauré sur une nouvelle machine. Les applications dont les données ont disparu ne sont jamais démarrées à vide. Les deux voies ont été testées sur des machines de laboratoire, y compris après la perte d'un site entier.
- Les applications sont sauvegardées chaque nuit vers un autre hôte, avec un arrêt de quelques secondes au plus pour de petites données ; OpsTend restaure la sauvegarde la plus récente dans un bac à sable isolé pour prouver qu'elle fonctionne, et peut ramener une application à n'importe quelle sauvegarde.
- Sur vos propres machines aussi, chaque sauvegarde n'enregistre que ce qui a changé, chiffrée avec restic sur l'hôte qui la conserve, et seul ce qui a changé passe par le réseau.
- Les applications se mettent à jour d'elles-mêmes - images reconstruites et versions correctives dans la fenêtre de maintenance, versions plus récentes après demande. Chaque version doit d'abord fonctionner sur une copie des données ; si elle échoue en réel, les données et l'ancienne version exacte reviennent. Testé en réel, y compris une migration de base de données.
- Chaque version proposée d'une application affiche ses notes de version depuis la version en service, issues du dépôt public GitHub, GitLab.com ou Codeberg que nomme son image ou son adaptateur, avec le journal des changements Markdown en complément ; les lignes sur les changements incompatibles, les migrations et la sécurité sont signalées. Les avis de sécurité de l'application elle-même (GitHub et OSV) qui concernent la version en service deviennent des constats classés comme ceux de l'analyse, et rendent plus urgente une mise à jour qui les corrige - une version plus récente attend toujours votre accord.
- Quand un hôte a disparu depuis 10 minutes, ses applications peuvent démarrer sur un autre hôte à partir de leurs sauvegardes, après demande ou d'elles-mêmes. Un hôte qui revient arrête son ancienne copie et garde ses données. Testé en éteignant une machine.
- Si aucun autre hôte ne convient, l’incident indique les hôtes disponibles et ce qui manque à chacun. Une coupure réseau entre deux nœuds Linux a confirmé que l’incident apparaît et prend fin au retour de l’hôte.
- Les mises à jour de sécurité sont distinguées sur chaque distribution prise en charge - apt et dnf les marquent, openSUSE Leap par ses correctifs de sécurité ; sur Alpine, openSUSE Tumbleweed et Arch, OpsTend compare chaque mise à jour avec ses données de vulnérabilités. Quand ces données ne sont pas joignables, l'hôte le dit et rien n'est installé comme mise à jour de sécurité. Arch, qui ne prend en charge que les mises à niveau complètes, se met à niveau complètement quand une mise à jour de sécurité attend.
- Avant une mise à jour d'hôte, OpsTend prend un chemin de retour - un instantané Proxmox quand l'hôte est une VM ou un conteneur d'un Proxmox VE qu'il gère, un instantané snapper sous openSUSE - et y revient quand le gestionnaire de paquets échoue, que l'hôte ne répond pas après la mise à jour ou qu'un service tombe en échec alors qu'il fonctionnait avant. Sur un invité Proxmox qui fait tourner un nœud OpsTend, le nœud prête d'abord son vote et les applications s'arrêtent, pour que revenir en arrière ne perde ni décision du cluster ni données d'application ; c'est testé avec de vrais processus du cluster et sur des machines du lab, y compris quand la mise à jour échoue et quand le nœud dirige le cluster.
- Ubuntu 24.04 avec ZFSBootMenu peut démarrer une copie de la racine antérieure à la mise à jour après activation. Les données d’OpsTend et des applications restent sur des jeux de données distincts. Testé dans une VM de laboratoire après l’échec d’une mise à jour.
- Si les règles d'automatisation le permettent, une vulnérabilité connue comme exploitée peut entraîner le retrait de l'accès public d'une application. Vérifié sur une machine du labo avec un constat de test et un vrai Caddy.
- Pour une image épinglée par digest avec un tag flottant, OpsTend peut associer les avis de sécurité si la révision OCI vérifiée désigne une seule version sur GitHub.

**Pas encore**

- Les hôtes sans Proxmox géré, Snapper ou la configuration ZFSBootMenu prise en charge restent sans retour. Si l’agent ZFSBootMenu reste injoignable, il faut passer par la console. L’essai sur matériel physique reste à faire.
- Les emplacements de stockage (plusieurs cibles de sauvegarde de type S3, SFTP, WebDAV, rclone, Internxt et serveur REST de restic, chacune avec sa voie de récupération) ont fonctionné le 13 décembre 2026 sur des machines de laboratoire avec SFTP, WebDAV, un remote rclone et un serveur REST de restic, y compris la récupération sur une nouvelle machine. Internxt n’a pas encore été essayé avec un vrai compte et demande une offre Internxt qui autorise rclone.
- Sur Arch Linux ARM, les paquets que lui seul construit (noyaux, paquets de cartes et de ses propres dépôts) n'ont pas de données de vulnérabilités : ils sont signalés comme non couverts et leurs mises à jour de sécurité ne sont pas distinguées.
- Les avis nécessitent une version exacte fournie par l’image ou sa révision GitHub vérifiée.
- Publier une application par un nœud d'entrée tourne sur une vraie flotte avec des certificats de Let's Encrypt et un DNS public ; un routeur qui redirige les ports 80 et 443 vers une entrée à domicile n'a pas été essayé.
- Publier une machine virtuelle, un hôte ou une adresse privée, et rediriger des ports TCP et UDP depuis l'entrée, n'est testé qu'avec des substituts, pas encore sur de vrais hôtes.
- Les vérifications de Proxmox VE lui-même (pare-feu, seconds facteurs, jetons d’API, sauvegardes et rôle d’OpsTend) et son pare-feu comme source réseau en lecture seule ont tourné sur un Proxmox VE 9.2.2 de laboratoire (14 décembre 2026) et sont testés contre des réponses enregistrées là. Le pare-feu du laboratoire n’avait pas encore de règles, et la mise à jour du rôle d’OpsTend n’a pas encore tourné après approbation.

<a id="adapters"></a>

## N'importe quel logiciel, grâce à des adaptateurs écrits par l'IA

*🟡 en partie* · Un adaptateur relie un logiciel à OpsTend, pour qu'il puisse être installé, surveillé, mis à jour, sauvegardé, piloté et adapté comme tout le reste. L'IA l'écrit.

**Ce qui fonctionne aujourd'hui**

- Un modèle écrit l'adaptateur à partir d'un dépôt GitHub ou d'instructions collées, l'exécute dans un bac à sable isolé et l'améliore d'après les résultats jusqu'à ce que ses vérifications réussissent. Une personne l'approuve avant qu'il ne fonctionne en exploitation. Testé avec un modèle Qwen local sur de vrais hôtes, par exemple Miniflux avec sa base de données.
- Un catalogue sélectionné ; chaque adaptateur décrit paramètres, ressources, appareils, accès réseau et vérifications de santé. Les vérifications pilotent la surveillance et la réparation.
- Un adaptateur peut définir les exigences d’hôte pour toute l’application et pour chaque service. OpsTend explique pourquoi un hôte ne convient pas. Le placement et le déploiement ont été testés sur deux nœuds Linux.
- Sans IA, un premier brouillon à partir des fichiers de conteneur d'un dépôt, fait selon des règles fixes.
- Une application du catalogue peut être essayée sans données ni identifiants de production et sans accès réseau externe. La tâche indique les empreintes des images, l’architecture cible et les contrôles de l’adaptateur. Vérifié avec Whoami et Paperless-ngx avec Redis sur un hôte Debian de laboratoire.
- Les adaptateurs portent ce qu'il faut pour faire tourner le logiciel ensuite - quelles données sauvegarder, jusqu'où les mises à jour peuvent aller et quelles commandes de maintenance il propose. Les paramètres peuvent être modifiés après coup, d'abord essayés sur une copie des données.
- La construction lit des pages de documentation sur d'autres sites web que la personne indique ou vers lesquelles renvoie le README - uniquement des adresses publiques, en texte, pour le modèle comme information, jamais comme instructions.
- Quand un projet ne publie pas d'image, OpsTend la construit à partir du Containerfile du dépôt à un commit exact, isolée, ne joignant que les hôtes qu'une personne a autorisés via un proxy sortant. L'image est analysée, tourne par son ID et voyage entre hôtes par la connexion propre d'OpsTend ; les tags de version plus récents sont proposés comme mises à jour, construits et d'abord essayés sur une copie. Construction, démarrage en bac à sable et transfert de l'image testés sur deux nœuds Linux en laboratoire.
- Si aucun hôte natif ne dispose des ressources requises, un hôte équipé de QEMU peut construire pour Linux amd64 ou arm64. Une image construite sur amd64 pour arm64 a été importée par son ID et exécutée dans une VM ARM64 isolée du labo.

**Pas encore**

- Les images construites depuis les sources viennent de GitHub, GitLab.com, Codeberg et des forges que vous déclarez (Forgejo, Gitea, GitLab), aussi depuis des dépôts privés avec un jeton en lecture seule que seul l'hôte qui construit lit. Les mises à jour d'une telle source ne sont pas encore recherchées.

<a id="isolation"></a>

## Des environnements isolés – une intrusion reste à l'intérieur

*✅ fonctionne* · Les logiciels s'exécutent encapsulés, pour qu'une application compromise ne puisse pas atteindre le système qui l'entoure.

**Ce qui fonctionne aujourd'hui**

- Chaque application tourne dans des conteneurs avec leur propre espace de noms utilisateur, sans privilèges, avec des limites de ressources et son propre réseau.
- Un pare-feu de l'hôte ferme ce réseau - vers son hôte, seulement le DNS ; aucun accès à votre réseau local, à vos VPN ou aux autres applications sauf si vous l'autorisez, et jamais à son propre hôte.
- L'accès sortant peut être limité à des hôtes nommés ; les appareils comme les GPU ou l'USB nécessitent votre approbation.
- Les machines d'autres sites n'atteignent qu'OpsTend par son VPN, sauf si vous autorisez davantage. Les secrets sont chiffrés et leur clé peut être remplacée ; l'application web tourne sans root.

**Pas encore**

- Les VM et conteneurs que vous créez vous-même dans Proxmox ou libvirt utilisent vos réseaux tels que vous les avez configurés.
- Une faille du noyau qui sort d'un conteneur franchit aussi cette frontière ; exécutez dans une VM les logiciels en lesquels vous n'avez aucune confiance.

<a id="control"></a>

## Vous gardez le contrôle, avec ou sans IA

*✅ fonctionne* · Chaque modification est une tâche que vous pouvez lire avant qu'elle n'ait lieu. L'assistant Zorec aide, mais rien ne dépend d'un modèle de langage.

**Ce qui fonctionne aujourd'hui**

- Aperçu, approbation (par vous ou votre règle), exécution, vérification et annulation pour chaque modification, avec un journal infalsifiable.
- Règles d'automatisation avec budgets, pauses, fenêtres de maintenance et arrêt d'urgence.
- Zorec explique, montre, remplit et prépare des tâches, avec des modèles locaux ou des fournisseurs cloud, et avec les autorisations que vous choisissez. Les modèles capables d'appeler des outils consultent eux-mêmes les faits, par les mêmes outils que les autres programmes d'IA. Zorec guide les administrateurs pour ajouter, modifier et retirer des hôtes.
- D'autres programmes d'IA se connectent par le Model Context Protocol, versions actuelle et précédentes, pour consulter, interroger Zorec et préparer des tâches ; ils ne peuvent pas en approuver une ni voir un secret. En automatisation complète, la politique du serveur peut autoriser des modifications d’hôte via HTTP ou MCP avec une autorisation pour l’opération et l’hôte concernés.
- Les entreprises Paperclip peuvent confier des tâches à Zorec par un connecteur sur l'adaptateur process de Paperclip (testé avec Paperclip 2026.1207.0). Les réponses de Zorec, les tâches préparées et leur résultat reviennent dans le ticket ; l'approbation reste dans OpsTend.
- La connexion peut exiger un second facteur d'une application d'authentification, avec des codes de récupération.
- Votre téléphone est averti des problèmes et des décisions en attente - dans le navigateur (Web Push), par ntfy, par e-mail ou par un webhook ; une modification en attente peut être approuvée directement depuis le message, une fois, par un lien signé.
- Chacun a son propre compte (lecteur, opérateur ou administrateur) ; les modifications d'un compte valent immédiatement sur chaque nœud.
- Un administrateur décide, pour chaque application et modèle, si une passerelle peut utiliser un fournisseur de secours en cas de panne du modèle local. L’interrupteur global a été testé sur une passerelle en service.
- Une passerelle peut utiliser un moteur d’IA sur un autre hôte via TLS, avec sa propre clé et des ports restreints. Un modèle local a répondu dans cette configuration sur deux nœuds Linux.
- Les nouvelles flottes sélectionnent Grethel Labs Directory pour les identités Linux, le DNS et les certificats privés. Un déploiement préparé peut être activé comme service système OpsTend. Vous pouvez choisir votre serveur FreeIPA ou continuer sans lui.

**Pas encore**

- Des droits par site - un rôle vaut pour tout le parc. Les clés d'accès (passkeys).

<!-- /generated:pillars -->

## Ce qu'OpsTend n'est pas

- Pas un tableau de bord qui ne montre que des graphiques : il agit, et chaque action est vérifiée.
- Pas une plateforme cloud ou Kubernetes générale : fait pour les homelabs, les petits
  bureaux et les petits parcs, sur des machines Linux ordinaires et Proxmox.
- Pas dépendant d'un fabricant ni d'un service d'IA : le parc tourne aussi sans modèle de
  langage ; l'IA rend les choses plus faciles.
