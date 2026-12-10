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
  <a href="https://grethel-labs.github.io/opstend/demo/"><b>▶ Démo en ligne</b></a> ·
  <a href="https://grethel-labs.github.io/opstend/fr/index.html">Documentation</a> ·
  <a href="#installer">Installer</a> ·
  <a href="#état">État</a>
</p>

<p align="center">
  <a href="https://github.com/grethel-labs/opstend/actions/workflows/release.yml"><img src="https://github.com/grethel-labs/opstend/actions/workflows/release.yml/badge.svg" alt="Release" /></a>
  <a href="https://github.com/grethel-labs/opstend/actions/workflows/architectures.yml"><img src="https://github.com/grethel-labs/opstend/actions/workflows/architectures.yml/badge.svg" alt="Install tests on armv7, ppc64le, s390x, riscv64 and 386" /></a>
  <a href="https://github.com/grethel-labs/opstend/releases/latest"><img src="https://img.shields.io/github/v/release/grethel-labs/opstend?color=0b7168&label=release" alt="latest release" /></a>
  <a href="./LICENSE"><img src="https://img.shields.io/badge/license-Apache--2.0-0b7168" alt="Apache-2.0" /></a>
</p>

**OpsTend est un système autogéré pour un parc de machines Linux réparties sur plusieurs
sites : il exploite, maintient et sécurise vos serveurs et les applications qui y tournent, et
ne vous sollicite que lorsqu'une personne doit décider.**

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="https://grethel-labs.github.io/opstend/screenshots/operations-dark.png" />
    <img src="https://grethel-labs.github.io/opstend/screenshots/operations.png" alt="OpsTend s'ouvre sur les incidents et les décisions" width="100%" />
  </picture>
</p>

## Ce qu'il fait pour vous

- **Se répare et se met à jour seul.** Les applications sont vérifiées toutes les 30 secondes
  et réparées. Les mises à jour de sécurité des machines et celles des applications s'exécutent
  dans votre fenêtre de maintenance ; chaque nouvelle version est d'abord répétée sur une copie
  des données de l'application, et un échec ramène les données et la version exacte
  précédente. OpsTend se met à jour lui-même un contrôleur après l'autre et revient en arrière
  si la nouvelle version ne répond pas.
- **Accueille n'importe quel logiciel grâce aux adaptateurs.** Indiquez un dépôt GitHub ou des
  instructions d'installation : votre modèle rédige un adaptateur, OpsTend l'essaie dans un bac à
  sable isolé, le modèle l'améliore jusqu'à ce que ses vérifications passent, et vous
  l'approuvez avant qu'il ne tourne. Sans IA, des règles fixes produisent un premier jet ; un
  catalogue vérifié est inclus.
- **Isole chaque application.** Chaque application tourne sans privilèges dans son propre
  espace de noms utilisateur et son propre réseau. Un pare-feu d'hôte la tient à l'écart de sa
  machine, de votre réseau local et des autres applications, sauf si vous l'autorisez ;
  l'accès à Internet est coupé, limité à des hôtes nommés, ou ouvert.
- **Trouve les vulnérabilités.** Les machines et les images des applications sont analysées et
  les constats classés selon ce qui est activement exploité (CISA KEV), la probabilité (EPSS) et
  l'exposition du service depuis l'extérieur. Les données viennent du
  [service advisories](https://github.com/grethel-labs/advisories) d'OpsTend, qu'OpsTend met en place lui-même et qui fonctionne
  aussi sans Internet. Une analyse qui n'a pas pu s'exécuter est un constat, jamais « tout va
  bien ».
- **Voit tout le réseau.** UniFi, OPNsense, OpenWrt, MikroTik, commutateurs SNMP et routeurs
  Linux – plusieurs à la fois, reliés par adresse MAC, LLDP et adresse – avec les ponts
  Proxmox, les cartes réseau des VM et des conteneurs, les règles de pare-feu et WireGuard.
  OpsTend trouve ce qu'aucun système seul ne voit et explique pourquoi deux appareils se
  joignent ou non.
- **Zorec, l'agent d'infrastructure.** Dans l'application, il explique, ouvre la bonne page,
  dessine des schémas et prépare des tâches ; dans une console, `@zorec` répond sur ce qui
  est à l'écran. D'autres agents – par exemple Hermes Agent – lui confient questions
  et tâches via MCP ou A2A ([comment](docs/agents.md), en anglais). Il utilise un modèle
  local ou le fournisseur cloud de votre choix ; tout le reste fonctionne sans IA.
- **Vous décidez, et tout est consigné.** Chaque changement est une tâche : un aperçu en mots
  simples, l'approbation par vous ou par vos règles, l'exécution, la vérification du résultat et
  le retour en arrière. L'automatisation reste dans des budgets, des fenêtres de maintenance et
  un arrêt d'urgence. Chaque étape entre dans un journal infalsifiable, et les décisions en
  attente arrivent sur votre téléphone.

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="https://grethel-labs.github.io/opstend/screenshots/zorec-dark.png" />
    <img src="https://grethel-labs.github.io/opstend/screenshots/zorec.png" alt="Zorec explique comment deux appareils se joignent et dessine le chemin" width="100%" />
  </picture>
</p>

## Comment tout s'articule

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/diagrams/concept-dark.svg" />
  <img src="docs/diagrams/concept-light.svg" alt="Vous et d'autres agents IA atteignez un cluster OpsTend qui observe, décide selon vos règles et agit par des tâches vérifiées avec un journal ; il entretient les hôtes Linux et Proxmox de chaque site, avec des applications isolées et leurs adaptateurs, et lit les sources réseau" width="100%" />
</picture>

## Installer

Sur n'importe quelle machine Linux : Debian, Ubuntu, Fedora/RHEL, openSUSE, Alpine ou Arch ;
amd64, arm64, armv7, ppc64le, s390x, riscv64 ou 386.

```sh
curl -fsSL https://github.com/grethel-labs/opstend/releases/latest/download/install.sh | sudo sh
```

Ouvrez le lien de configuration affiché par l'installateur, puis suivez le guide :
[Configurer et connecter](https://grethel-labs.github.io/opstend/guide/fr/start.html) ·
[Set up and connect](https://grethel-labs.github.io/opstend/guide/en/start.html) (anglais).
Pour regarder d'abord : la [démo en ligne](https://grethel-labs.github.io/opstend/demo/) ou
[la démo en local](docs/fr/fonctionnalites.md#lessayer).

## État

Seul ce qui tourne sur de vrais systèmes compte comme fonctionnel. OpsTend est testé sur des
machines virtuelles ; les sources réseau n'ont pas été essayées sur des appareils matériels, et
UniFi seulement contre des réponses enregistrées. Ce qui manque pour chaque idée :
[Ce qu'est OpsTend](docs/fr/concept.md).

<!-- generated:pillars (scripts/docs_reference.py) -->

| L'idée | Aujourd'hui |
| --- | --- |
| **[Un seul parc, sur tous les sites](docs/fr/concept.md#fleet)**<br>Serveurs, mini-PC, VM et conteneurs à la maison, au bureau et sur un VPS sont exploités comme un seul système depuis une application simple. | ✅ fonctionne |
| **[Les serveurs et les applications s'entretiennent d'eux-mêmes](docs/fr/concept.md#self-maintenance)**<br>OpsTend remarque les problèmes et les corrige de lui-même, dans le cadre de règles, de budgets et d'un arrêt d'urgence que vous maîtrisez. | 🟡 en partie |
| **[N'importe quel logiciel, grâce à des adaptateurs écrits par l'IA](docs/fr/concept.md#adapters)**<br>Un adaptateur relie un logiciel à OpsTend, pour qu'il puisse être installé, surveillé, mis à jour, sauvegardé, piloté et adapté comme tout le reste. L'IA l'écrit. | 🟡 en partie |
| **[Des environnements isolés – une intrusion reste à l'intérieur](docs/fr/concept.md#isolation)**<br>Les logiciels s'exécutent encapsulés, pour qu'une application compromise ne puisse pas atteindre le système qui l'entoure. | ✅ fonctionne |
| **[Vous gardez le contrôle, avec ou sans IA](docs/fr/concept.md#control)**<br>Chaque modification est une tâche que vous pouvez lire avant qu'elle n'ait lieu. L'assistant Zorec aide, mais rien ne dépend d'un modèle de langage. | ✅ fonctionne |

<!-- /generated:pillars -->

## En savoir plus

- [OpsTend en détail](docs/fr/fonctionnalites.md) – ajouter des machines, déplacer des
  applications, le catalogue, Zorec en détail et d'autres captures
- [Exploitation](docs/fr/exploitation.md) · [Sécurité](docs/fr/securite.md) ·
  [Sauvegardes](docs/fr/sauvegardes.md)
- [Architecture](docs/architecture.md) · [Feuille de route et vérifications](ROADMAP.md)
  (en anglais)
- [Contribuer](CONTRIBUTING.md)

## Licence

[Apache-2.0](LICENSE).

> **Avis sur un projet généré par IA :** ce dépôt a été créé presque entièrement avec l'aide de l'IA. Relisez le code avant de vous y fier ; l'exclusion de garantie de la licence Apache-2.0 s'applique.
