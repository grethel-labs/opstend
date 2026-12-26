# De l'installation à une flotte qui fonctionne

[English](../first-fleet.md) · [Deutsch](../de/erste-flotte.md) · **Français** · [Italiano](../it/prima-flotta.md) · [Español](../es/primera-flota.md)

Ce guide vous mène d'une machine vide à une flotte qui s'occupe d'elle-même : un
contrôleur, un deuxième hôte, les services système, Zorec et les vérifications du premier
jour. Il suit une vraie installation de la version actuelle sur une machine Debian 13
neuve, avec une deuxième machine Ubuntu 24.04 ; les durées ci-dessous y ont été mesurées.
L'application montre les mêmes étapes sous **Premiers pas** sur la feuille **Votre parc
sur une feuille** ; la page **Exploitation** y renvoie jusqu'à ce qu'elles soient faites.

## Ce qu'il vous faut

| Rôle | Mémoire | Disque | Remarques |
| --- | --- | --- | --- |
| Contrôleur | 2 Go, avec le service de données de vulnérabilités (il réserve 1 Go et 2 processeurs) | 8 Go libres sous `/var/lib` pour le service de données de vulnérabilités, plus vos applications | toute distribution ci-dessous ; il fait tourner l'application web, l'automatisation, OpenBao et en général le service de données de vulnérabilités |
| Hôte géré | environ 250 Mo pour OpsTend, plus ses applications | quelques centaines de Mo | Debian, Ubuntu, AlmaLinux, Rocky et autres parents de RHEL, Fedora, openSUSE, Alpine, Arch ou Proxmox VE |
| IA sur le CPU | 1,5 Go pour le modèle de test, 6,5 Go pour Qwen3.5 4B | 0,4 Go ou 2,7 Go pour le modèle | répond lentement ; suffit pour essayer Zorec |
| IA sur un GPU | 29 Go pour Qwen3.6 35B-A3B, 45 Go pour Qwen4 35B-A3B | 23 Go ou 36 Go pour le modèle | un GPU avec un pilote Vulkan (AMD ou Intel sont choisis d'eux-mêmes) |

Debian 12 a aujourd'hui deux limites : les [applications avec liste d'autorisation](compatibilite.md#ce-qui-na-pas-ete-teste) ne peuvent pas encore être installées, et aucun emplacement de stockage ne peut être ajouté, il n'y a donc pas de sauvegarde hors du parc.

Ports entre vos machines :

| Port | Pour quoi | Qui l'atteint |
| --- | --- | --- |
| 8443/tcp | application web et API, aussi pour rejoindre | votre navigateur, chaque nœud |
| 47471/tcp | trafic du cluster (TLS mutuel) | chaque nœud |
| 22/tcp | SSH, seulement pendant l'ajout d'un hôte | le contrôleur |
| 51820/udp | le VPN WireGuard d'OpsTend, seulement avec des hôtes externes | les hôtes externes |

Sur Proxmox VE sans abonnement, désactivez d'abord les dépôts enterprise et activez le
dépôt `pve-no-subscription` (dans l'interface web de Proxmox : nœud → Updates →
Repositories). Sinon `apt-get update` échoue avec `401 Unauthorized` et OpsTend ne peut
pas préparer l'hôte pour ses conteneurs.

## 1. Installer

Sur la machine qui devient le contrôleur :

```sh
curl -fsSL https://github.com/grethel-labs/opstend/releases/latest/download/install.sh | sudo sh
```

Cela a pris 16 secondes. L'installateur vérifie la version, l'installe dans
`/opt/opstend`, démarre les services `opstend` et `opstend-agent` et affiche le lien de
configuration, le code de configuration et l'empreinte du certificat.
`sudo opstend setup-code` affiche de nouveau le code. D'autres options sont décrites dans
[exploitation](exploitation.md).

## 2. L'assistant de configuration

Ouvrez le lien de configuration. Le navigateur avertit une fois, car OpsTend a créé son
certificat lui-même : comparez l'empreinte SHA-256 avec celle affichée par
l'installateur, puis continuez.

![La première page de l'assistant : un nouvel OpsTend, se connecter à un OpsTend existant ou restaurer](../first-fleet/setup-choice.png)

Choisissez **Un nouvel OpsTend**, puis créez le premier compte administrateur. La même page
décide de deux services système :

- **Secrets** : par défaut, OpsTend fait tourner OpenBao pour les mots de passe et les
  clés des applications. Cochez **Utiliser plutôt mon propre OpenBao ou Vault** seulement
  si vous en avez déjà un ([secrets](secrets.md)).
- **Annuaire Linux, DNS et certificats** : **Grethel Labs Directory (FreeIPA)** est choisi
  par défaut. Aujourd'hui, il ne démarre qu'une fois qu'un déploiement a été préparé pour
  lui ([annuaire géré](../managed-directory.md)) ; d'ici là, le service système attend.
  Choisissez **Continuer sans FreeIPA** si vous n'en avez pas besoin maintenant.

![Créer le premier compte administrateur, avec les choix pour les secrets et l'annuaire](../first-fleet/setup-account.png)

Après **Créer le compte**, la page **Exploitation** s'ouvre et OpsTend met en place les
services système de lui-même. Sur la machine de test :

| Après | Ce qui s'est passé |
| --- | --- |
| 1 minute | OpenBao installé et initialisé ; OpsTend garde sa clé de déverrouillage dans son propre stockage |
| 2 minutes | le service de données de vulnérabilités (Advisories) installé et son premier chargement fait pour Debian ; il reflète ce que la flotte fait tourner |
| tout de suite | un redémarrage de la nouvelle machine attend dans **Décisions en attente**, car la distribution avait installé une mise à jour ; approuvez-le quand cela vous convient |

![La page Exploitation quelques minutes après la configuration, pendant la mise en place des services système](../first-fleet/operations-setup.png)

Le réglage d'automatisation **Configurer et réparer les services système** décide si
OpsTend le fait de lui-même (par défaut) ou attend votre approbation. **Applications →
Services système** montre ce qui occupe chaque place.

![Les services système après la configuration : secrets et données de vulnérabilités tournent, l'annuaire attend](../first-fleet/system-services.png)

## 3. Ajouter des hôtes

**Systèmes → Ajouter un hôte**. Trois façons :

- **Dans mon réseau** : OpsTend cherche dans les réseaux privés qu'il connaît, ou dans
  celui que vous indiquez. Si l'hôte n'est pas trouvé, ouvrez **L'hôte ne figure pas dans
  la liste** et saisissez son adresse.
- **Hôte externe** : un serveur ailleurs, par exemple un VPS loué. Il reçoit d'abord une
  connexion WireGuard vers votre réseau ; ensuite il n'atteint par défaut qu'OpsTend, rien
  d'autre dans votre réseau.
- **Exécuter une commande vous-même** : une ligne à coller sur l'hôte, aucun mot de passe
  dans le navigateur.

Confirmez l'empreinte (comparez-la sur l'hôte avec `ssh-keygen -lf
/etc/ssh/ssh_host_ed25519_key.pub`), puis connectez-vous une fois en tant que `root` ou
qu'utilisateur avec `sudo`, avec un **Mot de passe** ou une **Clé privée**. Ni l'un ni
l'autre n'est conservé.

![Confirmer l'identité du nouvel hôte](../first-fleet/add-host-identity.png)

Ajouter l'hôte Ubuntu 24.04 a pris 31 secondes : connexion SSH, vérification du système,
copie d'OpsTend, installation et entrée dans le cluster, attente du premier rapport de
l'hôte.

![L'hôte a été ajouté](../first-fleet/add-host-done.png)

Ce qu'OpsTend fait ensuite de lui-même : comme la flotte fait maintenant tourner Ubuntu,
il ajoute Ubuntu au service de données de vulnérabilités (quelques minutes ; jusqu'à
1,5 Go à télécharger), puis vient la première analyse de sécurité de l'hôte.

| Type d'hôte | Comment il est ajouté |
| --- | --- |
| Debian, Ubuntu | par SSH ; OpsTend s'installe et l'hôte devient un nœud |
| AlmaLinux, Rocky, RHEL, Fedora | de même ; firewalld reçoit les ports 8443 et 47471 |
| openSUSE, Alpine, Arch | de même ; Arch n'accepte que des mises à niveau complètes |
| Proxmox VE | le mot de passe root une fois ; OpsTend ne garde qu'un jeton d'API pour `opstend@pve` |
| Un serveur externe | **Hôte externe** : le VPN d'OpsTend, votre propre serveur WireGuard ou un VPN déjà en place |

Détails : [exploitation](exploitation.md).

## 4. Activer Zorec

Zorec répond avec des règles tant qu'il n'a pas de modèle. **Paramètres → Inference** lui
en donne un en une seule étape :

1. Choisissez l'**Hôte**. OpsTend liste les modèles qui y tiennent, chacun
   **sur le GPU** ou **sur le CPU**, avec à peu près sa vitesse d'écriture, le contexte
   qu'il obtient, le téléchargement et la mémoire qu'il réserve. Les modèles qui ne
   tiennent pas sont listés dessous, chacun avec la raison.
2. Choisissez le modèle et appuyez sur **Préparer**. L'aperçu montre une seule tâche :
   installer le moteur du modèle, attendre son téléchargement, installer la passerelle IA
   à côté, et laisser Zorec utiliser le modèle après une vraie réponse.
   **Approuver et exécuter** la lance.

![Choisir un modèle dans Paramètres, Inference](../first-fleet/inference.png)

Sur la machine de test, sans GPU et avec environ 4 Go de mémoire libre, seul le petit
modèle de test tenait : Qwen3 0.6B sur le CPU, avec 16 384 tokens de contexte et 2387 Mo
réservés. Il suffit pour essayer Zorec, pas pour travailler. Détails et tailles des
modèles : [le modèle de Zorec](../model-service.md).

Ensuite, dans **Paramètres → Zorec et IA** :

- **Utiliser l'IA** active le modèle.
- Les **Autorisations** disent ce que Zorec a le droit de faire. **Préparer des
  modifications** transforme ses réponses en tâches que vous approuvez ; **Agir de
  lui-même** le laisse lancer des tâches là où l'automatisation le permet.
- Les **Commandes** disent ce que Zorec exécute sur les hôtes sans demander : **Demander à
  chaque fois**, **En lecture seule de lui-même** ou **Tout de lui-même**, séparément pour
  les consoles et pour le chat.
- L'**Arrêt d'urgence de l'automatisation** dans **Paramètres → Automatisation** arrête
  aussitôt toute modification automatique, y compris celles de Zorec.

## 5. Le premier jour

La feuille **Votre parc sur une feuille** montre ces étapes jusqu'à ce que chacune soit
faite ; après la connexion, vous y arrivez, et la page **Exploitation** y renvoie. **Ne plus
proposer au démarrage** fait d'**Exploitation** votre page de départ ; la feuille reste dans
la navigation, sous Aide. Une étape en échec dit pourquoi.

![Les premiers pas sur la feuille](../first-fleet/first-steps.png)

| Étape | Où | Faite quand |
| --- | --- | --- |
| Ajouter vos autres hôtes | **Systèmes → Ajouter un hôte** | la flotte a plus d'un hôte |
| Sauvegarder OpsTend lui-même | **Paramètres → Sauvegarde OpsTend** | un kit de récupération existe et une copie à jour est sur un nœud |
| Copier les sauvegardes hors de la flotte | **Paramètres → Stockage** | une copie est vraiment arrivée dans le stockage extérieur |
| Être prévenu quand OpsTend a besoin de vous | **Paramètres → Notifications** | un canal fonctionne, ou un navigateur reçoit les notifications |
| Vérifier la fenêtre de maintenance | **Paramètres → Automatisation** | vous avez enregistré une fois les réglages d'automatisation |
| Choisir ce qu'OpsTend fait seul | **Paramètres → Automatisation** | vous avez choisi **Attention**, **Équilibré** ou **Automatisation complète**, ou enregistré les réglages |
| Tester une restauration | les sauvegardes d'une application | un test de restauration a réussi |
| Donner un modèle à Zorec | **Paramètres → Inference** | Zorec répond avec un modèle |

Dans la fenêtre de maintenance commencent les redémarrages et les mises à jour, sauf pour
les failles connues comme exploitées. Par défaut, c'est le dimanche à partir de 02:00
pendant trois heures, dans le fuseau horaire `Europe/Berlin` : réglez le vôtre. Voir
[sauvegardes](sauvegardes.md) et [reprise après sinistre](reprise-apres-sinistre.md).

## 6. Quand quelque chose échoue

Les cinq échecs les plus fréquents lors d'une première installation, et que faire :

| Vous voyez | Cause | Que faire |
| --- | --- | --- |
| `401 Unauthorized` de `enterprise.proxmox.com` | Proxmox VE sans abonnement utilise les dépôts enterprise | activer `pve-no-subscription` (voir [Ce qu'il vous faut](#ce-quil-vous-faut)), puis relancer la tâche |
| « a besoin de 8 Go au maximum » pour le service de données de vulnérabilités | moins de 8 Go libres sous `/var/lib` | libérer de la place, agrandir le disque ou laisser OpsTend choisir un autre hôte ; sans Ubuntu, il faut bien moins |
| « OpenBao est injoignable » ou « OpenBao est scellé » | OpenBao ne tourne pas encore, ou a redémarré scellé | **Applications → Services système** montre son état ; OpsTend le répare comme service système. `sudo journalctl -u opstend` sur le contrôleur dit pourquoi |
| « no model yet » quand Zorec se connecte | seule une passerelle a été installée (sous Autres façons), sans moteur ni fournisseur | choisir un modèle dans **Paramètres → Inference**, qui installe le moteur et la passerelle ensemble, ou ajouter un fournisseur à la passerelle |
| Ajouter Ubuntu au miroir échoue avec « Instable » | le service de données de vulnérabilités a manqué de place ou de mémoire pendant le chargement plus grand | donner à son hôte plus de disque sous `/var/lib` et de mémoire (2 Go), puis réessayer |

Demandez à Zorec pour toute tâche en échec : il lit la tâche et ses étapes. Avec
**Exécuter des commandes depuis le chat**, il peut aussi consulter les journaux, après
votre confirmation.
