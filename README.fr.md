<h1 align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/brand/logo-dark.svg" />
    <img src="docs/brand/logo-light.svg" alt="OpsTend" width="340" />
  </picture>
</h1>

<p align="center"><a href="README.md">English</a> · <a href="README.de.md">Deutsch</a> · <b>Français</b> · <a href="README.it.md">Italiano</a> · <a href="README.es.md">Español</a></p>

<p align="center">
  <b>Un parc de machines qui prend soin de lui-même – sur tous vos sites.</b>
</p>

<p align="center">
  <a href="https://grethel-labs.github.io/opstend/demo/"><b>▶ Démo en ligne (dans votre navigateur)</b></a> ·
  <a href="#lessayer">L'essayer en local</a> ·
  <a href="#installer">Installer sur n'importe quel Linux</a> ·
  <a href="https://grethel-labs.github.io/opstend/fr/index.html">📖 Documentation</a> ·
  <a href="#lidée">L'idée</a> ·
  <a href="docs/architecture.md">Comment ça marche</a>
</p>

<p align="center">
  <a href="https://github.com/grethel-labs/opstend/actions/workflows/release.yml"><img src="https://github.com/grethel-labs/opstend/actions/workflows/release.yml/badge.svg" alt="Release" /></a>
  <a href="https://github.com/grethel-labs/opstend/actions/workflows/architectures.yml"><img src="https://github.com/grethel-labs/opstend/actions/workflows/architectures.yml/badge.svg" alt="Tests d'installation sur armv7, ppc64le, s390x, riscv64 et 386" /></a>
  <a href="https://github.com/grethel-labs/opstend/releases/latest"><img src="https://img.shields.io/github/v/release/grethel-labs/opstend?color=0b7168&label=release" alt="dernière version" /></a>
  <img src="https://img.shields.io/badge/architectures-amd64%20·%20arm64%20·%20armv7%20·%20ppc64le%20·%20s390x%20·%20riscv64%20·%20386-0b7168" alt="architectures" />
  <img src="https://img.shields.io/badge/app-PWA-0b7168" alt="application web installable" />
  <a href="./LICENSE"><img src="https://img.shields.io/badge/license-Apache--2.0-0b7168" alt="Apache-2.0" /></a>
</p>

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="https://grethel-labs.github.io/opstend/screenshots/operations-dark.png" />
    <img src="https://grethel-labs.github.io/opstend/screenshots/operations.png" alt="OpsTend s'ouvre sur les incidents et les décisions" width="100%" />
  </picture>
</p>

<p align="center">
  <kbd>Proxmox VE</kbd> <kbd>Debian · Ubuntu · Fedora · openSUSE · Alpine · Arch</kbd> <kbd>Podman</kbd>
  <kbd>libvirt</kbd> <kbd>UniFi · SNMP · OPNsense · OpenWrt · MikroTik</kbd> <kbd>WireGuard</kbd> <kbd>Trivy · OSV · KEV · EPSS</kbd>
  <kbd>Ollama · llama.cpp · vLLM</kbd> <kbd>Claude · OpenAI · Gemini</kbd>
</p>

## Qu'est-ce qu'OpsTend ?

**OpsTend est un système qui gère lui-même vos machines.** Serveurs, mini-PC, VM et
conteneurs – à la maison, au bureau, sur un serveur loué – fonctionnent comme un seul
système avec une application simple. Il surveille ce qui y tourne, le répare, le met à jour
et le protège, et ne vous demande que lorsqu'une personne doit décider. Chaque logiciel
arrive par un **adaptateur** que l'IA écrit entre ce logiciel et OpsTend ; il apporte la
surveillance, les mises à jour, les sauvegardes, le pilotage et l'adaptation. Tout tourne
**isolé**, pour qu'une application compromise ne prenne pas le contrôle de votre système.

## L'idée

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/diagrams/concept-dark.svg" />
  <img src="docs/diagrams/concept-light.svg" alt="Une application ; un cluster qui observe, décide selon vos règles et agit par des tâches vérifiées ; des sites avec des applications isolées et leurs adaptateurs" width="100%" />
</picture>

Où en est chaque partie aujourd'hui – en ne comptant que ce qui tourne sur de vrais
systèmes. Détails et ce qui manque encore : [Ce qu'est OpsTend](docs/fr/concept.md).

<!-- generated:pillars (scripts/docs_reference.py) -->

| L'idée | Aujourd'hui |
| --- | --- |
| **[Un seul parc, sur tous les sites](docs/fr/concept.md#fleet)**<br>Serveurs, mini-PC, VM et conteneurs à la maison, au bureau et sur un VPS sont exploités comme un seul système depuis une application simple. | ✅ fonctionne |
| **[Les serveurs et les applications s'entretiennent d'eux-mêmes](docs/fr/concept.md#self-maintenance)**<br>OpsTend remarque les problèmes et les corrige de lui-même, dans le cadre de règles, de budgets et d'un arrêt d'urgence que vous maîtrisez. | 🟡 en partie |
| **[N'importe quel logiciel, grâce à des adaptateurs écrits par l'IA](docs/fr/concept.md#adapters)**<br>Un adaptateur relie un logiciel à OpsTend, pour qu'il puisse être installé, surveillé, mis à jour, sauvegardé, piloté et adapté comme tout le reste. L'IA l'écrit. | 🟡 en partie |
| **[Des environnements isolés – une intrusion reste à l'intérieur](docs/fr/concept.md#isolation)**<br>Les logiciels s'exécutent encapsulés, pour qu'une application compromise ne puisse pas atteindre le système qui l'entoure. | ✅ fonctionne |
| **[Vous gardez le contrôle, avec ou sans IA](docs/fr/concept.md#control)**<br>Chaque modification est une tâche que vous pouvez lire avant qu'elle n'ait lieu. L'assistant Zorec aide, mais rien ne dépend d'un modèle de langage. | ✅ fonctionne |

<!-- /generated:pillars -->

## Ajouter des machines, déplacer des services, survivre aux pannes

- **Apportez votre propre VPN** si vous en avez un : votre serveur WireGuard (wg-easy, OPNsense …), NetBird, Tailscale ou un autre.
- **Systèmes → +** cherche dans votre réseau. Confirmez une empreinte, connectez-vous une
  fois, c'est fait – pour Linux et Proxmox VE. Les **hôtes externes** reçoivent un tunnel
  WireGuard ; OpsTend crée le service VPN sur le nœud le mieux placé s'il n'y en a pas encore.
- **Déplacez des applications** vers un autre hôte pendant qu'elles tournent. Les données
  sont copiées d'abord, le service ne s'arrête que pour les dernières modifications, et un
  échec le remet là où il était.
- **Proxmox HA :** réunissez des nœuds isolés en un cluster dans l'application et voyez, pour
  chaque VM et conteneur, ce qui lui manque encore pour basculer.

<table>
  <tr>
    <td width="50%"><img src="https://grethel-labs.github.io/opstend/screenshots/add-host.png" alt="Recherche réseau de nouveaux hôtes" /><br /><sub><b>Recherche réseau :</b> choisissez un hôte, confirmez son empreinte, connectez-vous une fois.</sub></td>
    <td width="50%"><img src="https://grethel-labs.github.io/opstend/screenshots/vpn.png" alt="VPN de site avec un hôte externe connecté" /><br /><sub><b>VPN de site :</b> hôtes externes, handshakes et déplacement du service VPN.</sub></td>
  </tr>
  <tr>
    <td><img src="https://grethel-labs.github.io/opstend/screenshots/move.png" alt="Déplacer une application vers un autre hôte" /><br /><sub><b>Déplacer</b> une application, si besoin avec une adresse fixe qui suit.</sub></td>
    <td><img src="https://grethel-labs.github.io/opstend/screenshots/proxmox-clusters.png" alt="Vue des clusters Proxmox" /><br /><sub><b>Clusters Proxmox :</b> quorum, nœuds et VM et conteneurs hautement disponibles.</sub></td>
  </tr>
</table>

## Applications du catalogue

Chacune tourne isolée, avec les appareils et l'accès réseau que vous autorisez – essayez-la
d'abord dans un bac à sable.

<!-- generated:catalog (scripts/docs_reference.py) -->

| Application | Ce qu'elle fait |
| --- | --- |
| [Advisories](https://github.com/grethel-labs/advisories) | Indique quelles vulnérabilités connues touchent une liste de paquets, à partir d'une copie locale des données OSV, CISA KEV et FIRST EPSS. |
| [AI gateway](https://github.com/grethel-labs/inference) | Une API compatible OpenAI pour les modèles locaux (llama.cpp sur le processeur), vos propres abonnements (ChatGPT via Codex, Gemini, Ollama) et les API cloud avec une clé, avec une page de gestion. |
| [AI gateway (GPU)](https://github.com/grethel-labs/inference) | Une API compatible OpenAI pour les modèles locaux (llama.cpp sur un GPU via Vulkan), vos propres abonnements (ChatGPT via Codex, Gemini, Ollama) et les API cloud avec une clé, avec une page de gestion. |
| [AI gateway (no local models)](https://github.com/grethel-labs/inference) | Une API compatible OpenAI pour vos propres abonnements (ChatGPT via Codex, Gemini, Ollama) et les API cloud avec une clé, avec une page de gestion. |
| [Gitea](https://gitea.com) | Hébergement Git avec tickets, pull requests et paquets. |
| [Home Assistant](https://www.home-assistant.io) | Domotique pour l'éclairage, les capteurs et les appareils. |
| [Inference](https://github.com/grethel-labs/inference) | Modèles de langage sur votre propre matériel derrière une API compatible OpenAI (llama.cpp). Tourne sur le CPU. |
| [Inference (GPU)](https://github.com/grethel-labs/inference) | Modèles de langage sur votre propre matériel derrière une API compatible OpenAI (llama.cpp). Tourne sur un GPU via Vulkan. |
| [Jellyfin](https://jellyfin.org) | Serveur multimédia pour films, séries, musique et photos. |
| [Mosquitto MQTT](https://mosquitto.org) | Broker MQTT pour capteurs et domotique. |
| [OpenBao](https://openbao.org) | Coffre à secrets (le fork libre de Vault) pour les secrets de vos applications. |
| [Paperless-ngx](https://docs.paperless-ngx.com) | Numérise, reconnaît et archive des documents. |
| [Public entry (Caddy)](https://caddyserver.com) | La seule porte depuis l'extérieur. Sert vos applications sous leurs noms d'hôte en HTTPS et obtient leurs certificats. |
| [Uptime Kuma](https://github.com/louislam/uptime-kuma) | Surveille les sites web et les services et vous prévient en cas de panne. |
| [Vaultwarden](https://github.com/dani-garcia/vaultwarden) | Gestionnaire de mots de passe compatible avec les applications Bitwarden. |
| [Whoami test service](https://github.com/traefik/whoami) | Petit service web qui affiche les détails des requêtes. Pratique pour tester les réseaux et la publication. |

<!-- /generated:catalog -->

## Pourquoi OpsTend ?

- **D'abord les décisions, pas des tableaux de bord.** La page d'accueil montre ce qui a besoin de vous : incidents, approbations en attente et ce qu'OpsTend est en train de corriger. Chaque modification est une tâche avec un aperçu en langage clair, une approbation (ou votre règle), l'exécution, la relecture et l'annulation.
- **Proxmox et au-delà.** Démarrer, arrêter, faire des instantanés, sauvegarder, cloner et migrer des VM, LXC et conteneurs avec les mêmes boutons sur Proxmox VE, libvirt et Podman – sur toute distribution Linux et toute architecture.
- **Une vue réseau qui relie les points.** Ports, VLAN, PoE et Wi-Fi de vos sources réseau (UniFi, SNMP, OPNsense, OpenWrt, MikroTik, routeurs Linux ; plusieurs à la fois) réunis avec les ponts Proxmox, les cartes réseau des VM et conteneurs, les règles de pare-feu et WireGuard. OpsTend trouve ce qu'aucun système ne voit seul – *une VM étiquetée VLAN 40 sur un port qui ne le transporte pas* – et explique les chemins : *pourquoi mon téléphone n'atteint-il pas le serveur multimédia ?*
- **Des applications dans des boîtes fermées.** Chaque application a son propre réseau. Un pare-feu de l'hôte la tient éloignée de son hôte et de votre réseau local sauf si vous l'autorisez. Internet est coupé, limité à des hôtes nommés ou ouvert – à vous de choisir ; deux applications ne se parlent que par un lien que vous créez. Les conteneurs tournent dans leur propre espace de noms utilisateur : root à l'intérieur est un utilisateur non privilégié sur l'hôte.
- **Des applications qui se mettent à jour en toute sécurité.** Les nouvelles versions sont d'abord essayées sur une copie des données ; si l'une échoue en réel, les données et l'ancienne version exacte reviennent ([comment](docs/app-updates.md)).
- **Un hôte en panne n'est pas la fin.** Ses applications peuvent démarrer sur un autre hôte à partir de leurs sauvegardes, après demande ou d'elles-mêmes ([comment, et ses limites](docs/resilience.md)).
- **Des sauvegardes prouvées.** Chaque nuit, chaque application est sauvegardée vers un autre hôte, en ne l'arrêtant que brièvement ; OpsTend restaure la sauvegarde la plus récente dans un bac à sable isolé pour prouver qu'elle fonctionne et peut ramener une application à n'importe laquelle d'entre elles ([détails et limites](docs/backups.md)).
- **N'importe quel logiciel.** Indiquez un dépôt GitHub ou des instructions d'installation : votre modèle écrit l'adaptateur, OpsTend l'essaie dans un bac à sable isolé, et le modèle l'améliore d'après les résultats jusqu'à ce que les vérifications réussissent. Vous l'approuvez avant qu'il ne tourne ([comment ça marche et ses règles de sécurité](docs/adapters.md)). Sans IA, des règles fixes produisent un premier brouillon.
- **Des bacs à sable avant l'exploitation.** Essayez une application dans une copie limitée dans le temps avec des vérifications, puis passez-la en exploitation en un clic.
- **La sécurité d'elle-même.** Paquets et images analysés avec Trivy ou OSV, classés selon CISA KEV, EPSS et l'exposition d'un service depuis l'extérieur ; contrôles de durcissement pour chaque hôte.
- **Autogéré et hautement disponible.** Les applications sont vérifiées toutes les 30 secondes et réparées, les mises à jour de sécurité tournent dans la fenêtre de maintenance, OpsTend se met à jour par vagues coordonnées sans perdre le quorum, et les rôles quittent les nœuds en panne – dans le cadre de budgets, de délais de carence et d'un arrêt d'urgence. Plusieurs nœuds se partagent le travail ; un état répliqué par Raft survit à la perte du leader. (Les sources réseau autres que les routeurs Linux, et les déploiements vers les appareils UniFi, ne sont testés qu'avec des réponses enregistrées ou écrites à la main.)
- **Fonctionne sans IA.** Inventaire, analyses, mises à jour et auto-réparation n'ont besoin d'aucun modèle. L'IA ajoute des réponses, des conseils et de l'aide dans les consoles – avec des autorisations qui montrent exactement ce que chacune apporte.

## Zorec

<img src="web/public/brand/zorec.svg" alt="" width="72" align="right" />

Zorec connaît l'état actuel de vos systèmes et travaille *dans* l'application : il ouvre la
bonne page, désigne l'élément dont il parle, remplit des formulaires que vous vérifiez,
dessine des diagrammes dans un panneau latéral et prépare des tâches qui s'exécutent après
votre approbation – avec leur progression directement dans le chat.
<p align="center">
  <img src="docs/zorec/mood-quiet.svg" width="72" alt="calme" /> <img src="docs/zorec/gesture-thinking.svg" width="72" alt="réfléchit" />
  <img src="docs/zorec/gesture-awaiting-approval.svg" width="72" alt="vous attend" /> <img src="docs/zorec/gesture-recovered.svg" width="72" alt="rétabli" />
  <img src="docs/zorec/mood-critical.svg" width="64" alt="critique" /> <img src="docs/zorec/mood-sleepy.svg" width="64" alt="assoupi" /><br />
  <sub>Le visage de Zorec montre ce qu'il fait et comment vont vos systèmes –
  <a href="docs/zorec.md">ses 18 gestes et 10 humeurs</a> (en anglais).</sub>
</p>

Dans une console d'hôte ou de conteneur, tapez `@zorec` et une question : il lit l'écran,
explique et propose des commandes qui ne s'exécutent dans votre shell que lorsque vous
appuyez sur Entrée.

Zorec travaille aussi comme agent d'infrastructure dans d'autres systèmes d'agents comme
[Hermes Agent](https://hermes-agent.nousresearch.com/), Claude Code ou Codex : ils lui posent des
questions ou lui confient des tâches via MCP ou A2A, et chaque modification attend toujours votre
approbation ([Utiliser Zorec depuis Hermes et d'autres agents](docs/agents.md), en anglais).

Apportez votre propre modèle : un serveur dans votre réseau (Ollama, llama.cpp, vLLM,
LM Studio), une clé d'API pour Claude, OpenAI, Gemini, Mistral ou OpenRouter, ou un
abonnement via les outils en ligne de commande officiels de Codex ou de Gemini. Une
recherche automatique de modèle teste les modèles de vos fournisseurs avec des
vérifications fixes et ne change que pour un meilleur ; le précédent reste en secours.

<table>
  <tr>
    <td width="50%"><picture><source media="(prefers-color-scheme: dark)" srcset="https://grethel-labs.github.io/opstend/screenshots/zorec-dark.png" /><img src="https://grethel-labs.github.io/opstend/screenshots/zorec.png" alt="Zorec explique un chemin réseau et le dessine" /></picture><br /><sub><b>Zorec</b> explique comment deux appareils se joignent et dessine le chemin.</sub></td>
    <td width="50%"><img src="https://grethel-labs.github.io/opstend/screenshots/console.png" alt="Console d'hôte" /><br /><sub><b>Consoles</b> pour les hôtes et les conteneurs, avec <code>@zorec</code> intégré. Les VM Proxmox ouvrent leur écran par noVNC.</sub></td>
  </tr>
  <tr>
    <td><img src="https://grethel-labs.github.io/opstend/screenshots/install.png" alt="Assistant d'installation avec aperçu de l'isolation" /><br /><sub><b>Les applications</b> s'installent en cinq étapes : paramètres, ressources et appareils (GPU, USB, HDMI), réseau, hôte, et une vérification qui dessine l'isolation.</sub></td>
    <td><img src="https://grethel-labs.github.io/opstend/screenshots/ai.png" alt="Paramètres d'IA" /><br /><sub><b>Paramètres d'IA :</b> modèles, autorisations avec ce qu'elles ajoutent, et la recherche automatique de modèle.</sub></td>
  </tr>
  <tr>
    <td><picture><source media="(prefers-color-scheme: dark)" srcset="https://grethel-labs.github.io/opstend/screenshots/topology-dark.png" /><img src="https://grethel-labs.github.io/opstend/screenshots/topology.png" alt="Topologie du réseau" /></picture><br /><sub><b>Topologie</b> dessinée avec <a href="https://github.com/grethel-labs/excaliplant">excaliplant</a> : cliquable, proportions fixes, couches pour le câblage, les réseaux et l'accès.</sub></td>
    <td><img src="https://grethel-labs.github.io/opstend/screenshots/cluster.png" alt="Cluster et rôles" /><br /><sub><b>Cluster :</b> rôles répartis sur les nœuds selon la capacité et les étiquettes, votants Raft choisis pour la panne que vous voulez survivre.</sub></td>
  </tr>
</table>

Les captures montrent l'interface en anglais ; l'application parle français si votre
navigateur est réglé en français, et se change sous **Paramètres → Apparence et langue**.

## L'essayer

```sh
git clone https://github.com/grethel-labs/opstend && cd opstend
uv sync && (cd web && npm ci && npm run build) && uv run opstend demo
# ouvrez http://127.0.0.1:8080 – un site d'exemple avec Proxmox, Linux, deux sources réseau (UniFi et un commutateur SNMP) et quelques problèmes réalistes
```

## Installer

Sur n'importe quelle machine Linux – amd64, arm64, armv7, ppc64le, s390x, riscv64 ou 386 ;
Debian, Ubuntu, Fedora/RHEL, openSUSE, Alpine ou Arch ; systemd ou OpenRC :

```sh
curl -fsSL https://github.com/grethel-labs/opstend/releases/latest/download/install.sh | sudo sh
```

L'installateur affiche un lien de configuration. Ouvrez-le et choisissez **Un nouvel
OpsTend** ou **Me connecter à mon OpsTend existant** (collez un code de connexion). Votre
cluster peut aussi trouver lui-même les machines fraîchement installées (**Systèmes → +**),
les installer par SSH, ou tout configurer à partir d'un fichier :

```sh
opstend apply -f cluster.yaml   # comme un fichier Compose : montre le plan, puis l'applique
```

Les versions sont signées avec Sigstore ; OpsTend se met à jour dans la fenêtre de
maintenance et revient en arrière si la nouvelle version n'est pas en bonne santé. Pas à
pas : [Configurer et connecter](https://grethel-labs.github.io/opstend/guide/fr/start.html).

## Comment c'est construit

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/diagrams/architecture-dark.svg" />
  <img src="docs/diagrams/architecture-light.svg" alt="Architecture d'OpsTend : l'application web et l'automatisation tournent sans privilèges ; un petit agent root exécute des commandes autorisées ; l'état est répliqué par Raft sur TLS mutuel" width="760" />
</picture>

- **Service sans privilèges, minuscule agent root.** L'application web, l'API et l'automatisation tournent en tant que `opstend` ; un agent root sur un socket local n'exécute que des commandes d'une liste d'autorisation.
- **Un seul état répliqué.** Raft sur TLS mutuel ; secrets chiffrés avec une clé de cluster que les nouveaux nœuds reçoivent scellée pour leur propre clé.
- **Chaque modification est une tâche.** Aperçu avec empreinte, approbation ou règle, exécution protégée par le leader, relecture, annulation et piste d'audit chaînée par hachage.

Lisez [docs/architecture.md](docs/architecture.md) et [docs/security.md](docs/security.md)
(en anglais). Ce qui est vérifié et ce qui vient ensuite : [ROADMAP.md](ROADMAP.md).

## Développer

```sh
uv sync && (cd web && npm ci && npm run build)
uv run pytest && (cd web && npm run test:e2e)
```

Les conventions, les règles de sécurité et les étapes de maintenance sont écrites sous
forme de skills pour les personnes et les agents de code : [`.claude/skills`](.claude/skills).
Les titres des pull requests suivent Conventional Commits ; une fusion dans `main` publie,
signe et distribue automatiquement.

## Licence

[Apache-2.0](LICENSE).

> **Avis sur un projet généré par IA :** ce dépôt a été créé presque entièrement avec l'aide de l'IA. Relisez le code avant de vous y fier ; l'exclusion de garantie de la licence Apache-2.0 s'applique.
