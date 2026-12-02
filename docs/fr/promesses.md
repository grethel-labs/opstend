# Ce que promet la 1.0

OpsTend numérote ses versions comme le fait le [versionnage sémantique](https://semver.org) :
**1.MINEURE.CORRECTIF**. Un correctif répare ; une version mineure ajoute ; seule la 2.0
peut retirer quelque chose.

## Ce qui reste tel quel dans chaque 1.x

- **L'API HTTP** sous `/api` ([référence](../reference/api.md)) : chaque opération de la 1.0
  garde son chemin et sa méthode, n'exige aucun nouveau paramètre ou champ obligatoire, et
  accepte toujours chaque champ qu'elle acceptait.
- **Le serveur MCP** ([programmes d'IA](../mcp.md)) : chaque outil garde son nom et accepte
  ses arguments de la même façon.
- **La configuration d'un nœud** `/etc/opstend/opstend.yaml`
  ([référence](../reference/config.md)) : un fichier que la 1.0 lisait, chaque 1.x le lit.
- **Les formats de fichier** : les adaptateurs ([format](../reference/adapter.md)) et
  `opstend apply` ([format](../reference/apply.md)) valides pour la 1.0 restent valides.
- **Vos données** : l'état du cluster, les sauvegardes et les secrets écrits par une 1.x
  sont lus par chaque 1.x ultérieure. Une sauvegarde peut être restaurée par la même
  version ou une plus récente.

C'est vérifié, pas seulement écrit : `tests/contract/1.json` contient chaque opération,
chaque outil MCP et chaque clé de la 1.0, et les tests échouent quand une modification en
retire un ou le rend obligatoire (`scripts/contract.py`).

Ne compte pas comme une interface et peut changer dans une version mineure : l'apparence
et l'agencement des pages, la formulation des messages, l'ordre des champs dans une
réponse, les préversions (le canal de mise à jour `preview`), la démo et l'intérieur
(modules Python, le protocole entre les nœuds, l'organisation des fichiers sous
`/var/lib/opstend`).

## Mises à jour

- **De chaque 1.x vers chaque 1.x ultérieure, directement et depuis l'application** :
  aucune version intermédiaire à installer. Pendant un déploiement, les nœuds de l'ancienne
  et de la nouvelle version fonctionnent ensemble ; un nœud qui ne revient pas en bonne
  santé est remis à son ancienne version.
- Avant chaque version mineure, la mise à jour depuis chaque version mineure précédente est
  essayée sur des machines de laboratoire.
- **Depuis la 0.x** : les versions qui savent se mettre à jour depuis l'application (à
  partir de la 0.22) le font ; les plus anciennes indiquent dans l'application qu'elles
  sont trop anciennes et sont mises à jour une fois avec l'installateur
  (`install.sh --version 1.0.0`) ; leurs données sont conservées.

## Quand quelque chose doit disparaître

Ce que la 2.0 retirera est signalé dans la 1.x au moins six mois avant : dans les notes de
version, dans cette référence et dans les réponses de l'API avec l'en-tête `Deprecation`
([RFC 9745](https://www.rfc-editor.org/rfc/rfc9745)) et, une fois la date fixée, `Sunset`
([RFC 8594](https://www.rfc-editor.org/rfc/rfc8594)).

## Correctifs de sécurité

- La 1.x la plus récente reçoit chaque correctif de sécurité, sous forme de version
  corrective que l'application propose comme toute autre mise à jour.
- Après la sortie de la 2.0, la dernière 1.x reçoit encore des correctifs de sécurité
  pendant **douze mois**.
- Signalez une vulnérabilité en privé comme décrit dans
  [SECURITY.md](https://github.com/grethel-labs/opstend/blob/main/SECURITY.md).

## Ce que la 1.0 ne prétend pas

Tout dans la 1.0 a été testé sur des machines virtuelles dans un laboratoire. Là où seul du
vrai matériel peut trancher, ce n'est pas encore affirmé : les modifications sur des
appareils UniFi (affichées comme impossibles, avec la raison), les serveurs arm64, et les
vrais Mac et téléphones au-delà des tests de navigateur. Voir la
[ROADMAP](https://github.com/grethel-labs/opstend/blob/main/ROADMAP.md).
