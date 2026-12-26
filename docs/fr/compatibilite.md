# Compatibilité

OpsTend numérote ses versions comme le décrit le [Semantic Versioning](https://semver.org) :
**MAJEURE.MINEURE.CORRECTIF** – un correctif répare, une version mineure ajoute, une
version majeure peut retirer quelque chose.

## Ce que vérifient les tests

Les interfaces de la 1.0 sont enregistrées dans `tests/contract/1.json` : chaque opération
de l'API HTTP sous `/api` ([référence](../reference/api.md)), chaque outil du serveur MCP
([programmes d'IA](../mcp.md)), chaque clé de la configuration d'un nœud
([référence](../reference/config.md)) ainsi que des formats d'adaptateur et de
`opstend apply` ([adaptateurs](../reference/adapter.md), [apply](../reference/apply.md)).
Les tests échouent quand une modification en retire une, rend obligatoire un nouveau
paramètre ou champ, ou n'accepte plus un champ (`scripts/contract.py`,
`tests/test_contract.py`).

Ce contrôle ne couvre pas : l'aspect et l'agencement des pages, la formulation des
messages, l'ordre des champs d'une réponse, les préversions (le canal de mise à jour
`preview`), la démo et l'intérieur (modules Python, protocole entre les nœuds, fichiers
sous `/var/lib/opstend`).

## Mises à niveau testées

Le 5 décembre 2026, sur des machines de laboratoire : la dernière version corrective de
chaque version mineure de 0.2 à 0.46, et 0.47.0 (46 versions), chacune installée avec son
propre installateur et configurée, puis mise à jour vers 0.47.1. Les 46 ont redémarré en
bonne santé avec leurs données. 0.47.1 a ensuite été mise à jour depuis l'application
vers 0.47.3, puis un laboratoire de cinq nœuds de 0.47.3 vers 0.47.4, le code de la
1.0, un nœud après l'autre.

- 0.22 et les suivantes se mettent à jour depuis l'application ; 24 d'entre elles l'ont
  fait ici.
- 0.32 et 0.33 ne demandent une nouvelle version qu'à l'API de GitHub ; les versions plus
  récentes se rabattent sur les pages des versions quand la limite de l'API, 60 requêtes
  par heure et par adresse, est épuisée. Au laboratoire, une dizaine de machines
  partagent une adresse et l'avaient épuisée : ces deux versions ont donc pris
  l'installateur, comme le dit l'application, vers 0.47.1 et vers 0.47.3, et ont
  redémarré en bonne santé avec leurs données. Le 2 décembre 2026, la limite étant
  libre, elles se sont mises à jour depuis l'application.
- 0.2 à 0.21 ne peuvent pas se mettre à jour depuis l'application, le disent à cet
  endroit, et ont été mises à jour une fois avec l'installateur
  (`install.sh --version …`).

Pendant un déploiement, les nœuds de l'ancienne et de la nouvelle version travaillent
ensemble ; un nœud qui ne revient pas en bonne santé est remis sur son ancienne version.

## Quand une opération est dépréciée

Une opération destinée à disparaître est signalée dans les réponses de l'API par l'en-tête
`Deprecation` ([RFC 9745](https://www.rfc-editor.org/rfc/rfc9745)), par `Sunset`
([RFC 8594](https://www.rfc-editor.org/rfc/rfc8594)) dès qu'une date est fixée, et par
`deprecated` dans la description OpenAPI. Dépréciés dans la 1.0, et toujours
utilisables :

| Déprécié | Depuis | À la place | Sunset |
| --- | --- | --- | --- |
| `GET /api/network/modules` | 4 décembre 2026 | `GET /api/network/sources` (la même liste) | aucun |
| clé de configuration `integrations.unifi` | 4 décembre 2026 | `integrations.network` avec `type: unifi` ; l'ancienne clé est toujours lue et reprise, avec un avertissement dans le journal | aucun |
| noms d'actions `unifi.*` (par exemple `unifi.device_restart`) | 4 décembre 2026 | `network.*` ; les anciens noms exécutent les nouvelles actions | aucun |
| `PUT /api/vulnerability-data` et le champ `fallback` de `PUT /api/vulnerability-data/external` | 6 décembre 2026 | rien : OpsTend n'interroge plus lui-même osv.dev, KEV et EPSS, il n'y a donc rien sur quoi se replier. Les deux sont acceptés et ne changent rien ; `fallback` vaut toujours `false` dans les réponses | aucun |

## Un changement fait pour la sécurité

`DELETE /api/offsite` (ne plus copier les sauvegardes vers la première cible de
sauvegarde) demande `your_password`, le mot de passe de l'administrateur qui l'appelle,
dans son corps. Depuis les emplacements de stockage, l'appel supprime tout cet
emplacement avec ses secrets, et chacun de ces changements demande une identité
confirmée, comme `DELETE /api/storage/locations/{id}`. Un appel sans ce champ reçoit 422,
un appel avec un mauvais mot de passe 403. Le test de contrat ne le signale pas, car le
champ a une valeur par défaut dans la description de l'API.

## Les réglages changent par une tâche

Jusqu'au 23 décembre 2026, les appels qui changent des réglages enregistraient aussitôt. Ils
préparent maintenant une tâche : la réponse est `202`, sous la même forme qu'avant avec les
valeurs encore en vigueur, plus `job` et son adresse dans `Location` ; le changement vaut dès
qu'une personne a approuvé la tâche. `200` signifie que rien n'attend : tout était déjà ainsi.
Activer l'arrêt d'urgence dans l'application web agit toujours aussitôt. Cela concerne `PUT`
sur `/api/policy`, `/api/zorec/settings`,
`/api/notifications`, `/api/apps/update-default`, `/api/catalog/look`,
`/api/relocation/settings`, `/api/public-entry/external`, `/api/network/modules/router`
(sa réponse est une liste, seul `Location` nomme donc la tâche), `/api/hosts/{id}/update-mode` et
`/api/workloads/{id}/update-policy`, `/backup-policy` et `/recovery-policy`, ainsi que
`POST /api/policy/preset`. Un script qui comptait sur un changement immédiat doit attendre sa
tâche. Cela concerne aussi `PUT` sur `/api/catalog/sources`, `/api/catalog/{id}/build-hosts`,
`/api/cluster/nodes/{id}/controller`, `/api/directory/external`, `/api/storage/rules` et
`/api/vulnerability-data/external` (ici `DELETE` également). Seul un
administrateur connecté à l'application web approuve les tâches du contrôleur, du Directory
et des règles de stockage. `POST /api/settings/changes` change chacun d'eux par son nom, sauf
le Directory et les règles de stockage.

## Sécurité

Signalez une vulnérabilité en privé comme décrit dans
[SECURITY.md](https://github.com/grethel-labs/opstend/blob/main/SECURITY.md).

## Ce qui n'a pas été testé

Tout ce qui précède a été testé sur des machines virtuelles dans un laboratoire. Les
sources réseau OPNsense 26.7, OpenWrt 25.12.6, RouterOS 7.24.7 (par REST et par SNMP) et
Net-SNMP 5.9 sur Debian 13 aussi, mais pas sur des commutateurs, pare-feu ou points
d'accès matériels ; UniFi seulement avec des réponses enregistrées
([sources réseau](../network-sources.md#kinds-of-source)). Les serveurs arm64 ainsi que
de vrais Mac et téléphones au-delà des tests dans le navigateur n'ont pas été testés.
Voir la [ROADMAP](https://github.com/grethel-labs/opstend/blob/main/ROADMAP.md).

Sur Debian 12, deux choses ne marchent pas encore : avec son Podman 4.3, les applications avec
une liste d'autorisation pour les connexions sortantes ne s'installent pas, parce que leur proxy
de sortie ne démarre pas ([#924](https://github.com/grethel-labs/opstend/issues/924)) ; avec son restic 0.14, aucun emplacement de stockage
ne peut être ajouté, il n'y a donc pas de sauvegarde hors du parc ([#925](https://github.com/grethel-labs/opstend/issues/925)). Le coffre à
secrets (OpenBao) s'installe.
