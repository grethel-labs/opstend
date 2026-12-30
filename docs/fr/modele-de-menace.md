# Modèle de menace

[English](../threat-model.md) · [Deutsch](../de/bedrohungsmodell.md) · **Français** · [Italiano](../it/modello-delle-minacce.md) · [Español](../es/modelo-de-amenazas.md)

Ce qu'OpsTend protège, contre qui, où sont les limites, et ce qui reste. Cette page va
avec [Sécurité](securite.md), qui décrit chaque protection en détail. Relue pour la 1.0
le 1er décembre 2026 ; chaque affirmation ci-dessous est couverte par un test nommé dans
la dernière section.

## Ce qui mérite d'être protégé

| Bien | Où il se trouve |
| --- | --- |
| Root sur chaque machine | L'agent sur chaque machine (`opstend-agent`, root, socket Unix) |
| Données des applications | Les volumes sur les machines, les sauvegardes (locales et hors du parc) |
| Secrets des applications et des services (mots de passe, clés des fournisseurs d'IA) | Dans OpenBao : son volume et ses sauvegardes |
| Données d'accès propres à OpsTend : comptes Proxmox et sources réseau (UniFi, SNMP, OPNsense, OpenWrt, MikroTik), jetons, l'accès à OpenBao ; la clé de données | Chiffrés dans le stockage répliqué ; la clé de données dans `/etc/opstend/secrets` |
| Le contrôle du parc | Comptes et sessions, jetons d'API, accès d'IA, les certificats du cluster |
| L'intégrité d'OpsTend lui-même | Versions signées, l'installation sous `/opt/opstend` (root) |

## Qui pourrait attaquer

1. **Quelqu'un sur le réseau** qui peut atteindre le port web ou le port de cluster.
2. **Une application** dont on a pris le contrôle (une faille connue dans son image).
3. **Une personne avec un compte** qui veut plus que ce que son rôle permet.
4. **Un programme d'IA** avec un accès d'IA, ou Zorec induit en erreur par ce qu'il lit.
5. **Une machine sur un autre site** (un serveur loué) dont on a pris le contrôle.
6. **Le service OpsTend lui-même**, pris par une faille dans OpsTend ou l'une de ses
   bibliothèques : il tourne sous l'utilisateur non privilégié `opstend`.
7. **Une version falsifiée** ou un téléchargement modifié.

## Les limites, et ce qui arrête chaque attaquant

| Attaquant | Arrêté par | Testé par |
| --- | --- | --- |
| 1 Réseau | HTTPS, en-tête CSRF, limites de débit, chaque route de l'API exige un rôle (sauf la connexion, le code de configuration et la preuve d'adhésion au cluster) ; port de cluster seulement avec un certificat de l'autorité du cluster | `test_access_matrix.py`, `test_restricted_nodes.py`, `test_cluster.py`, `test_join_answer.py`, `test_join_tls.py` |
| 2 Application | Propre espace de noms utilisateur, aucune capacité au-delà de quelques-unes inoffensives, `no-new-privileges`, pare-feu vers l'hôte et le LAN (`opstend isolate`) ; analyses d'images ; une application avec une faille exploitée qu'internet atteint se voit proposer d'être isolée. Une copie essayée dans un bac à sable (mise à jour, paramètres, test de restauration) atteint au plus ce que l'application peut atteindre, jamais le LAN | `test_isolation.py`, `test_image_scans.py`, `test_rehearsal.py`, job de CI *Public entry and sandboxes* |
| 2 Application, publiée | La même chose, et : seule l'entrée publique est ouverte sur internet ; elle atteint une adresse et un port par publication ; un port destiné au public n'accepte que l'entrée tant que c'est publié ; une configuration refusée n'est jamais chargée ; une entrée derrière laquelle se trouve une faille exploitée se voit proposer d'être retirée | `test_entry_config.py`, `test_entry_service.py`, `test_entry_api.py`, job de CI *Public entry and sandboxes* |
| 3 Personne | Rôle vérifié sur chaque route par rapport au compte tel qu'il est *maintenant* ; un changement de rôle ou de mot de passe met fin aux sessions plus anciennes sur chaque nœud ; les changements sensibles demandent de nouveau le mot de passe (ou une nouvelle connexion auprès du fournisseur d'identité) | `test_access_matrix.py`, `test_users.py`, `test_oidc.py` |
| 4 IA | Un accès d'IA ne fonctionne que sur `/mcp` et `/a2a` ; au plus le rôle d'opérateur, quoi qu'il prétende (seule exception : Zorec pour un administrateur qui l'interroge dans l'application web, `test_zorec_admin_rights.py`) ; les routes d'approbation refusent la session d'un modèle ; Zorec propose les changements sous forme de boutons sur lesquels une personne appuie, et prépare pour un autre agent des tâches qui attendent une personne, avec les droits de cet accès, limités par accès | `test_access_matrix.py::test_a_model_never_acts_as_an_administrator_and_never_decides`, `test_ai_tools.py`, `test_zorec_agents.py` |
| 5 Machine distante | Ne détient qu'une vue ; exécute, ne commande jamais ; refusée sur toutes les routes du cluster qui changent quelque chose ; une copie d'un volume ne quitte une machine qu'avec un ticket à usage unique | `test_restricted_nodes.py` |
| 6 Utilisateur du service | Root seulement par l'agent, dont les règles n'autorisent chaque programme que sous les formes qu'OpsTend utilise (ci-dessous) | `test_agent_rules.py` (évasions connues, commandes d'OpsTend lui-même, 20 000 variations aléatoires) |
| 7 Version | Signature Sigstore de `SHA256SUMS` liée au workflow de publication ; somme de contrôle du wheel ; chaque dépendance installée dans la version avec laquelle la publication a été testée ; dépendances vérifiées contre les vulnérabilités connues dans chaque pull request ; un SBOM CycloneDX avec chaque version | `test_selfupdate.py`, job de CI *Known vulnerabilities in dependencies* |

### Les règles de l'agent

Si l'utilisateur du service est pris, il ne doit pas devenir root par l'agent. Chaque
programme de la liste de l'agent a une règle dans `src/opstend/agent_rules.py` ; un
programme sans règle est refusé. Les règles sont des listes d'autorisation, pas des
listes d'interdiction :

- les programmes sont nommés, jamais donnés par un chemin (sauf la commande d'OpsTend
  lui-même, qui appartient à root) ;
- chaque option doit être listée pour le programme ; les valeurs des options ne sont
  jamais des chemins ni des adresses, sauf si l'option existe pour cela (un dépôt
  restic) ;
- les gestionnaires de paquets installent des paquets **par leur nom depuis leurs sources
  configurées** – pas de fichiers, d'URL, de dépôts supplémentaires, de hooks ni de
  paramètres qui exécutent des commandes ;
- `podman run` et `create` n'acceptent que des volumes nommés, aucun espace de noms de
  l'hôte, pas de `--privileged`, des capacités seulement dans une courte liste, aucun
  appareil qui soit un disque ou de la mémoire, aucun fichier écrit ou lu sur l'hôte ;
  les options propres à podman qui nomment d'autres programmes ou répertoires sont
  refusées partout ; les secrets arrivent par l'entrée standard ;
- `podman build` ne construit que le dossier que root a récupéré pour cette
  construction, dans le réseau de son bac à sable, dans son propre espace de noms
  utilisateur, avec des limites et des capacités fixes ; les arguments de construction ne
  nomment que le proxy sortant, les étiquettes seulement la source, la révision et la
  version OCI, et le nom de l'image commence par `localhost/opstend-built/` ;
- `cat` lit sept fichiers nommés et les attributs des cartes réseau ; `systemctl` prend
  des noms d'unités, jamais des chemins, et aucun verbe qui écrit des unités ou
  l'environnement ; `ip` n'exécute rien dans d'autres espaces de noms ; `restic` ne fait
  que sauvegarder les données des invités et lister ; il ne peut pas restaurer, vider ni
  utiliser un autre mot de passe.

Trouvé par cette revue le 1er décembre 2026 et corrigé : auparavant, les règles ne
vérifiaient que le nom du programme et quelques mots, et laissaient passer ces onze cas –
un programme depuis `/tmp`, `/proc/self/root/etc/shadow`, `ip netns exec`, un hook apt,
`systemctl link`, un conteneur avec `/` monté ou `--privileged=true`, `podman --runtime`,
un volume monté par bind et `restic dump`. Chacun est maintenant refusé par l'agent en
service.

## Ce qui reste (accepté, et comment le réduire)

- **Les consoles.** Un administrateur peut ouvrir une console root sur une machine par
  l'application web. L'agent ne peut pas distinguer une console ouverte par un
  administrateur d'une console que demande l'utilisateur du service ; sur une machine
  avec consoles, un service pris *est* donc root sur cette machine. Là où cela compte,
  désactivez-les dans `/etc/opstend/opstend.yaml` (le fichier de root) :
  `agent: {consoles: false}`. Alors les règles ci-dessus sont la limite.
- **Ce qu'OpsTend lui-même peut faire.** Un service pris peut encore faire ce que fait
  OpsTend : arrêter, démarrer et supprimer des applications, exécuter n'importe quelle
  image (isolée comme ci-dessus), installer des mises à jour depuis les sources
  configurées, modifier son propre pare-feu et son VPN par ses propres commandes
  validées. Tout cela est visible dans le journal de l'agent de chaque machine.
- **Le leader.** Qui contrôle le contrôleur qui dirige contrôle les décisions du parc.
  Les contrôleurs devraient être les machines auxquelles vous faites le plus confiance ;
  les machines gérées d'autres sites ne dirigent jamais.
- **Les comptes Proxmox et les comptes des sources réseau** sont aussi puissants que les
  rôles que vous leur donnez ; OpsTend crée un rôle avec seulement ce dont il a besoin
  quand il ajoute un hôte Proxmox ([Exploitation](exploitation.md)), et
  [sources réseau](../network-sources.md) liste le minimum dont chaque type de source a
  besoin. Les réponses des sources réseau sont des données : OpsTend ne suit aucune
  redirection, ne reprend aucun texte de leurs erreurs dans ses propres réponses, et une
  source ne peut rien changer qu'elle n'a pas déclaré.
- **Les logiciels construits depuis les sources.** Leurs étapes de construction
  exécutent ce que le projet a écrit, isolées comme ci-dessus. La construction ne joint
  que les hôtes qu'une personne a autorisés, mais ce qu'elle y télécharge et ce que
  contient le dépôt se retrouvent dans l'image. Ne construis que des logiciels dont tu
  fais confiance au dépôt ; l'image est analysée comme toute autre.
- **Une faille du noyau** qui s'échappe d'un conteneur brise l'isolation des
  applications. Gardez les machines à jour (OpsTend le fait) et faites tourner dans une
  VM un logiciel auquel vous ne faites pas du tout confiance.
- **L'entrée publique.** Elle est ouverte sur internet à dessein. Qui la prend lit et
  modifie le trafic des noms publiés et détient les clés de leurs certificats
  ([Sécurité](securite.md#lentree-publique)). Elle ne remplace pas la connexion propre
  d'une application, et elle ne ralentit pas quelqu'un qui demande très souvent.
- **L'hameçonnage d'une personne.** Un second facteur ou la connexion par votre
  fournisseur d'identité aide ; une IA ne peut rien approuver.

## Comment cela reste vrai

- Les nouvelles routes de l'API doivent déclarer un rôle ou être ajoutées délibérément à
  la liste publique : sinon, `test_every_route_declares_who_may_call_it_or_is_public`
  échoue.
- Un nouveau programme sur la liste de l'agent a besoin d'une règle :
  `test_every_program_on_the_allowlist_has_a_rule`.
- Les nouvelles commandes d'OpsTend que l'agent refuserait apparaissent dans les tests
  qui les exécutent et dans le lab, où le journal de l'agent nomme chaque demande
  refusée.
- Les dépendances sont auditées dans chaque pull request (`pip-audit` sur les
  dépendances d'exécution verrouillées et hachées ; `npm audit` pour l'application web).
