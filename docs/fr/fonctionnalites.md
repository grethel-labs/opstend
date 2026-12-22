# OpsTend en détail

[English](../features.md) · [Deutsch](../de/funktionen.md) · **Français** · [Italiano](../it/funzionalita.md) · [Español](../es/funciones.md)

**Fonctionne avec:** Proxmox VE · Debian · Ubuntu · Fedora · openSUSE · Alpine · Arch · Podman · libvirt · UniFi · SNMP · OPNsense · OpenWrt · MikroTik · WireGuard · Trivy · OSV · KEV · EPSS · Ollama · llama.cpp · vLLM · Claude · OpenAI · Gemini

## Qu'est-ce qu'OpsTend ?

**OpsTend est un système qui gère lui-même vos machines.** Serveurs, mini-PC, VM et
conteneurs – à la maison, au bureau, sur un serveur loué – fonctionnent comme un seul
système avec une application simple. Il surveille ce qui y tourne, le répare, le met à jour
et le protège, et ne vous demande que lorsqu'une personne doit décider. Chaque logiciel
arrive par un **adaptateur** que l'IA écrit entre ce logiciel et OpsTend ; il apporte la
surveillance, les mises à jour, les sauvegardes, le pilotage et l'adaptation. Tout tourne
**isolé**, pour qu'une application compromise ne prenne pas le contrôle de votre système.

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
    <td width="50%"><img src="../screenshots/add-host.png" alt="Recherche réseau de nouveaux hôtes" /><br /><sub><b>Recherche réseau :</b> choisissez un hôte, confirmez son empreinte, connectez-vous une fois.</sub></td>
    <td width="50%"><img src="../screenshots/vpn.png" alt="VPN de site avec un hôte externe connecté" /><br /><sub><b>VPN de site :</b> hôtes externes, handshakes et déplacement du service VPN.</sub></td>
  </tr>
  <tr>
    <td><img src="../screenshots/move.png" alt="Déplacer une application vers un autre hôte" /><br /><sub><b>Déplacer</b> une application, si besoin avec une adresse fixe qui suit.</sub></td>
    <td><img src="../screenshots/proxmox-clusters.png" alt="Vue des clusters Proxmox" /><br /><sub><b>Clusters Proxmox :</b> quorum, nœuds et VM et conteneurs hautement disponibles.</sub></td>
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
| [AI gateway (engines elsewhere)](https://github.com/grethel-labs/inference) | Une API compatible OpenAI pour vos propres abonnements (ChatGPT via Codex, Gemini, Ollama) et les API cloud avec une clé, avec une page de gestion. |
| [AI gateway (GPU)](https://github.com/grethel-labs/inference) | Une API compatible OpenAI pour les modèles locaux (llama.cpp sur un GPU via Vulkan), vos propres abonnements (ChatGPT via Codex, Gemini, Ollama) et les API cloud avec une clé, avec une page de gestion. |
| [Gitea](https://gitea.com) | Hébergement Git avec tickets, pull requests et paquets. |
| [Home Assistant](https://www.home-assistant.io) | Domotique pour l'éclairage, les capteurs et les appareils. |
| [Inference](https://github.com/grethel-labs/inference) | Modèles de langage sur votre propre matériel derrière une API compatible OpenAI (llama.cpp). Tourne sur le CPU. |
| [Inference (GPU)](https://github.com/grethel-labs/inference) | Modèles de langage sur votre propre matériel derrière une API compatible OpenAI (llama.cpp). Tourne sur un GPU via Vulkan. |
| [Inference engine (CPU)](https://github.com/grethel-labs/inference) | Un modèle de langage local en tant que service autonome (llama.cpp sur CPU), accessible à la passerelle d’IA depuis tout hôte du parc. |
| [Inference engine (GPU)](https://github.com/grethel-labs/inference) | Un modèle de langage local en tant que service autonome (llama.cpp sur GPU avec Vulkan), accessible à la passerelle d’IA depuis tout hôte du parc. |
| [Internxt WebDAV](https://github.com/internxt/cli) | Le serveur WebDAV propre à Internxt. Il se connecte à votre compte Internxt et propose le stockage comme emplacement WebDAV dans la flotte, en alternative à la voie directe sous Paramètres, Stockage. |
| [Jellyfin](https://jellyfin.org) | Serveur multimédia pour films, séries, musique et photos. |
| [Mosquitto MQTT](https://mosquitto.org) | Broker MQTT pour capteurs et domotique. |
| [OpenBao](https://openbao.org) | Coffre à secrets (le fork libre de Vault) qui garde les secrets de vos applications et services. OpsTend le fait tourner comme service système. |
| [Paperless-ngx](https://docs.paperless-ngx.com) | Numérise, reconnaît et archive des documents. |
| [Public entry (Caddy)](https://caddyserver.com) | La seule porte depuis l'extérieur. Sert vos applications sous leurs noms d'hôte en HTTPS et obtient leurs certificats. |
| [quality-guard](https://github.com/grethel-labs/quality-guard) | Vérifie chaque dépôt selon une même norme maison : linters, vérificateurs de types, tests et règles de structure pour chaque langage, exécutés isolés après chaque push, avec les résultats en statuts de commit et en vérifications de pull request sur GitHub, GitLab ou Forgejo. |
| [repo-guard](https://github.com/grethel-labs/repo-guard) | Garde à jour et sûres les dépendances des dépôts sur GitHub, GitLab ou Forgejo : pull requests de mise à jour, tests propres dans un bac à sable, agents de relecture, fusion automatique selon des règles. |
| [Uptime Kuma](https://github.com/louislam/uptime-kuma) | Surveille les sites web et les services et vous prévient en cas de panne. |
| [Vaultwarden](https://github.com/dani-garcia/vaultwarden) | Gestionnaire de mots de passe compatible avec les applications Bitwarden, avec connexion par le compte du Directory (OpenID Connect). |
| [Whoami test service](https://github.com/traefik/whoami) | Petit service web qui affiche les détails des requêtes. Pratique pour tester les réseaux et la publication. |

<!-- /generated:catalog -->

## Pourquoi OpsTend ?

- **D'abord les décisions, pas des tableaux de bord.** La page d'accueil montre ce qui a besoin de vous : incidents, approbations en attente et ce qu'OpsTend est en train de corriger. Chaque modification est une tâche avec un aperçu en langage clair, une approbation (ou votre règle), l'exécution, la relecture et l'annulation.
- **Proxmox et au-delà.** Démarrer, arrêter, faire des instantanés, sauvegarder, cloner et migrer des VM, LXC et conteneurs avec les mêmes boutons sur Proxmox VE, libvirt et Podman – sur toute distribution Linux et toute architecture.
- **Une vue réseau qui relie les points.** Ports, VLAN, PoE et Wi-Fi de vos sources réseau (UniFi, SNMP, OPNsense, OpenWrt, MikroTik, routeurs Linux ; plusieurs à la fois) réunis avec les ponts Proxmox, les cartes réseau des VM et conteneurs, les règles de pare-feu et WireGuard. OpsTend trouve ce qu'aucun système ne voit seul – *une VM étiquetée VLAN 40 sur un port qui ne le transporte pas* – et explique les chemins : *pourquoi mon téléphone n'atteint-il pas le serveur multimédia ?*
- **Des applications dans des boîtes fermées.** Chaque application a son propre réseau. Un pare-feu de l'hôte la tient éloignée de son hôte et de votre réseau local sauf si vous l'autorisez. Internet est coupé, limité à des hôtes nommés ou ouvert – à vous de choisir ; deux applications ne se parlent que par un lien que vous créez. Les conteneurs tournent dans leur propre espace de noms utilisateur : root à l'intérieur est un utilisateur non privilégié sur l'hôte.
- **Des applications qui se mettent à jour en toute sécurité.** Les nouvelles versions sont d'abord essayées sur une copie des données ; si l'une échoue en réel, les données et l'ancienne version exacte reviennent ([comment](mises-a-jour-applications.md)).
- **Un hôte en panne n'est pas la fin.** Ses applications peuvent démarrer sur un autre hôte à partir de leurs sauvegardes, après demande ou d'elles-mêmes ([comment, et ses limites](../resilience.md)).
- **Des sauvegardes prouvées.** Chaque nuit, chaque application est sauvegardée vers un autre hôte, en ne l'arrêtant que brièvement ; OpsTend restaure la sauvegarde la plus récente dans un bac à sable isolé pour prouver qu'elle fonctionne et peut ramener une application à n'importe laquelle d'entre elles ([détails et limites](sauvegardes.md)).
- **N'importe quel logiciel.** Indiquez un dépôt GitHub ou des instructions d'installation : votre modèle écrit l'adaptateur, OpsTend l'essaie dans un bac à sable isolé, et le modèle l'améliore d'après les résultats jusqu'à ce que les vérifications réussissent. Vous l'approuvez avant qu'il ne tourne ([comment ça marche et ses règles de sécurité](../adapters.md)). Sans IA, des règles fixes produisent un premier brouillon.
- **Des bacs à sable avant l'exploitation.** Essayez une application dans une copie limitée dans le temps avec des vérifications, puis passez-la en exploitation en un clic.
- **La sécurité d'elle-même.** Paquets et images analysés avec Trivy ou OSV, classés selon CISA KEV, EPSS et l'exposition d'un service depuis l'extérieur ; contrôles de durcissement pour chaque hôte.
- **Autogéré et hautement disponible.** Les applications sont vérifiées toutes les 30 secondes et réparées, les mises à jour de sécurité tournent dans la fenêtre de maintenance, OpsTend se met à jour par vagues coordonnées sans perdre le quorum, et les rôles quittent les nœuds en panne – dans le cadre de budgets, de délais de carence et d'un arrêt d'urgence. Plusieurs nœuds se partagent le travail ; un état répliqué par Raft survit à la perte du leader. (Les sources réseau autres que les routeurs Linux, et les déploiements vers les appareils UniFi, ne sont testés qu'avec des réponses enregistrées ou écrites à la main.)
- **Fonctionne sans IA.** Inventaire, analyses, mises à jour et auto-réparation n'ont besoin d'aucun modèle. L'IA ajoute des réponses, des conseils et de l'aide dans les consoles – avec des autorisations qui montrent exactement ce que chacune apporte.

## Zorec

Zorec connaît l'état actuel de vos systèmes et travaille *dans* l'application : il ouvre la
bonne page, désigne l'élément dont il parle, remplit des formulaires que vous vérifiez,
dessine des diagrammes dans un panneau latéral et prépare des tâches qui s'exécutent après
votre approbation – avec leur progression directement dans le chat.
<p align="center">
  <img src="../zorec/mood-quiet.svg" width="72" alt="calme" /> <img src="../zorec/gesture-thinking.svg" width="72" alt="réfléchit" />
  <img src="../zorec/gesture-awaiting-approval.svg" width="72" alt="vous attend" /> <img src="../zorec/gesture-recovered.svg" width="72" alt="rétabli" />
  <img src="../zorec/mood-critical.svg" width="64" alt="critique" /> <img src="../zorec/mood-sleepy.svg" width="64" alt="assoupi" /><br />
  <sub>Le visage de Zorec montre ce qu'il fait et comment vont vos systèmes –
  <a href="../zorec.md">ses 18 gestes et 10 humeurs</a> (en anglais).</sub>
</p>

Dans une console d'hôte ou de conteneur, tapez `@zorec` et une question : il lit l'écran,
explique et propose des commandes qui ne s'exécutent dans votre shell que lorsque vous
appuyez sur Entrée.

Zorec travaille aussi comme agent d'infrastructure dans d'autres systèmes d'agents comme
[Hermes Agent](https://hermes-agent.nousresearch.com/), Claude Code ou Codex : ils lui posent des
questions ou lui confient des tâches via MCP ou A2A, et chaque modification attend toujours votre
approbation ([Utiliser Zorec depuis Hermes et d'autres agents](../agents.md), en anglais).

Apportez votre propre modèle : un serveur dans votre réseau (Ollama, llama.cpp, vLLM,
LM Studio), une clé d'API pour Claude, OpenAI, Gemini, Mistral ou OpenRouter, ou un
abonnement (ChatGPT via Codex, Gemini) via l'AI gateway du catalogue. Une
recherche automatique de modèle teste les modèles de vos fournisseurs avec des
vérifications fixes et ne change que pour un meilleur ; le précédent reste en secours.

<table>
  <tr>
    <td width="50%"><picture><source media="(prefers-color-scheme: dark)" srcset="../screenshots/zorec-dark.png" /><img src="../screenshots/zorec.png" alt="Zorec explique un chemin réseau et le dessine" /></picture><br /><sub><b>Zorec</b> explique comment deux appareils se joignent et dessine le chemin.</sub></td>
    <td width="50%"><img src="../screenshots/console.png" alt="Console d'hôte" /><br /><sub><b>Consoles</b> pour les hôtes et les conteneurs, avec <code>@zorec</code> intégré. Les VM Proxmox ouvrent leur écran par noVNC.</sub></td>
  </tr>
  <tr>
    <td><img src="../screenshots/install.png" alt="Assistant d'installation avec aperçu de l'isolation" /><br /><sub><b>Les applications</b> s'installent en trois étapes : paramètres, hôte, et une vérification qui dessine l'isolation ; ressources, appareils (GPU, USB, HDMI) et réseau sont sous **Avancé**.</sub></td>
    <td><img src="../screenshots/ai.png" alt="Paramètres d'IA" /><br /><sub><b>Paramètres d'IA :</b> modèles, autorisations avec ce qu'elles ajoutent, et la recherche automatique de modèle.</sub></td>
  </tr>
  <tr>
    <td><picture><source media="(prefers-color-scheme: dark)" srcset="../screenshots/topology-dark.png" /><img src="../screenshots/topology.png" alt="Topologie du réseau" /></picture><br /><sub><b>Topologie</b> dessinée avec <a href="https://github.com/grethel-labs/excaliplant">excaliplant</a> : cliquable, proportions fixes, couches pour le câblage, les réseaux et l'accès.</sub></td>
    <td><img src="../screenshots/cluster.png" alt="Cluster et rôles" /><br /><sub><b>Cluster :</b> rôles répartis sur les nœuds selon la capacité et les étiquettes, votants Raft choisis pour la panne que vous voulez survivre.</sub></td>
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
  <source media="(prefers-color-scheme: dark)" srcset="../diagrams/architecture-dark.svg" />
  <img src="../diagrams/architecture-light.svg" alt="Architecture d'OpsTend : l'application web et l'automatisation tournent sans privilèges ; un petit agent root exécute des commandes autorisées ; l'état est répliqué par Raft sur TLS mutuel" width="760" />
</picture>

- **Service sans privilèges, minuscule agent root.** L'application web, l'API et l'automatisation tournent en tant que `opstend` ; un agent root sur un socket local n'exécute que des commandes d'une liste d'autorisation.
- **Un seul état répliqué.** Raft sur TLS mutuel ; secrets chiffrés avec une clé de cluster que les nouveaux nœuds reçoivent scellée pour leur propre clé.
- **Chaque modification est une tâche.** Aperçu avec empreinte, approbation ou règle, exécution protégée par le leader, relecture, annulation et piste d'audit chaînée par hachage.

Lisez [docs/architecture.md](../architecture.md) (en anglais) et
[Sécurité](securite.md). Ce qui est vérifié : [ROADMAP.md](https://github.com/grethel-labs/opstend/blob/main/ROADMAP.md).

## Développer

```sh
uv sync && (cd web && npm ci && npm run build)
uv run pytest && (cd web && npm run test:e2e)
```

Les conventions, les règles de sécurité et les étapes de maintenance sont écrites sous
forme de skills pour les personnes et les agents de code : [`.claude/skills`](https://github.com/grethel-labs/opstend/blob/main/.claude/skills).
Les titres des pull requests suivent Conventional Commits ; une fusion dans `main` publie,
signe et distribue automatiquement.
