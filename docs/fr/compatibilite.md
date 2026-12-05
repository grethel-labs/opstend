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

Le 2 décembre 2026, sur des machines de laboratoire : la dernière version corrective de
chaque version mineure de 0.2 à 0.34 (33 versions), chacune installée avec son propre
installateur et configurée, puis mise à jour vers 0.35.2, le code de la 1.0. Les 33 ont
redémarré en bonne santé avec leurs données. 0.22 et les suivantes se sont mises à jour
depuis l'application ; 0.2 à 0.21 ne peuvent pas se mettre à jour depuis l'application,
le disent à cet endroit, et ont été mises à jour une fois avec l'installateur
(`install.sh --version …`).

Pendant un déploiement, les nœuds de l'ancienne et de la nouvelle version travaillent
ensemble ; un nœud qui ne revient pas en bonne santé est remis sur son ancienne version.

## Quand une opération est dépréciée

Une opération destinée à disparaître est signalée dans les réponses de l'API par l'en-tête
`Deprecation` ([RFC 9745](https://www.rfc-editor.org/rfc/rfc9745)), par `Sunset`
([RFC 8594](https://www.rfc-editor.org/rfc/rfc8594)) dès qu'une date est fixée, et par
`deprecated` dans la description OpenAPI. Aucune n'était dépréciée dans la 1.0. Depuis :

| Déprécié | Depuis | À la place | Sunset |
| --- | --- | --- | --- |
| `GET /api/network/modules` | 4 décembre 2026 | `GET /api/network/sources` (la même liste) | aucun |
| clé de configuration `integrations.unifi` | 4 décembre 2026 | `integrations.network` avec `type: unifi` ; l'ancienne clé est toujours lue et reprise, avec un avertissement dans le journal | aucun |
| noms d'actions `unifi.*` (par exemple `unifi.device_restart`) | 4 décembre 2026 | `network.*` ; les anciens noms exécutent les nouvelles actions | aucun |

## Sécurité

Signalez une vulnérabilité en privé comme décrit dans
[SECURITY.md](https://github.com/grethel-labs/opstend/blob/main/SECURITY.md).

## Ce qui n'a pas été testé

Tout ce qui précède a été testé sur des machines virtuelles dans un laboratoire. Les
sources réseau autres que les routeurs Linux sur de vrais appareils (UniFi, SNMP,
OPNsense, OpenWrt et MikroTik ont été testés avec des réponses enregistrées ou écrites à
la main et un simulateur SNMP), les serveurs arm64 ainsi que de vrais Mac et téléphones au-delà des tests dans le navigateur
ne l'ont pas été. Voir la
[ROADMAP](https://github.com/grethel-labs/opstend/blob/main/ROADMAP.md).
