# OpsTend

[English](../index.md){ hreflang=en } · [Deutsch](../de/index.md){ hreflang=de } · **Français** · [Italiano](../it/index.md){ hreflang=it } · [Español](../es/index.md){ hreflang=es }

**Un parc de machines qui prend soin de lui-même – sur tous vos sites.** Serveurs, mini-PC,
VM et conteneurs fonctionnent comme un seul système avec une application simple qui
surveille, répare, met à jour et protège ce qui y tourne, et ne demande que lorsqu'une
personne doit décider. Les logiciels arrivent par des adaptateurs et tournent isolés.

**[▶ Démo en ligne](https://grethel-labs.github.io/opstend/demo/)** – toute l'application
avec des données d'exemple ; rien à installer, rien ne change vraiment. Si vous le
souhaitez, Zorec répond avec un petit modèle de langage dans votre navigateur
([ce qui est téléchargé](../online-demo.md)).

![Page d'exploitation](../screenshots/operations.png)

## Je veux …

| … | Par ici |
| --- | --- |
| comprendre ce qu'est OpsTend et où il en est | [Ce qu'est OpsTend](concept.md) |
| voir tout ce qu'il fait, avec des captures et le catalogue d'applications | [OpsTend en détail](fonctionnalites.md) |
| installer OpsTend et connecter des machines | [Configurer et connecter](../guide/fr/start.md) |
| **faire tourner mon propre logiciel comme service** – écrit avec l'IA ou par moi, illustré pas à pas | [**Ajouter votre propre service**](../guide/fr/services.md) |
| utiliser l'application au quotidien | [Exploitation quotidienne](../guide/fr/daily.md) · [Réseau et clusters](../guide/fr/network.md) |
| configurer l'IA, les comptes, les notifications et l'API | [Zorec, paramètres, API](../guide/fr/settings.md) |
| exploiter, mettre à jour et sauvegarder OpsTend | [Exploitation](exploitation.md) · [Mises à jour des applications](mises-a-jour-applications.md) · [Sauvegardes](sauvegardes.md) |
| savoir comment OpsTend protège et ce qu'il ne couvre pas | [Sécurité](securite.md) · [Modèle de menace](modele-de-menace.md) |
| savoir ce que vérifient les tests et quelles mises à niveau ont été testées | [Compatibilité](compatibilite.md) |
| repartir après une panne | [Reprise après sinistre](reprise-apres-sinistre.md) |

!!! info "Encore en anglais"
    Les pages sur l'architecture, les adaptateurs, les programmes d'IA, la publication,
    les notifications et les sources réseau, ainsi que la référence, n'existent pour
    l'instant qu'en anglais.

## Installer

Sur n'importe quel serveur Linux ; la liste complète est dans
[exploitation](exploitation.md).

```sh
curl -fsSL https://github.com/grethel-labs/opstend/releases/latest/download/install.sh | sudo sh
```

Ouvrez le lien de configuration affiché par l'installateur, puis suivez
[Configurer et connecter](../guide/fr/start.md).

L'application parle français si votre navigateur est réglé en français ; vous pouvez la
changer sous **Paramètres → Apparence et langue**.
