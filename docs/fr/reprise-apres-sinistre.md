# Reprise après sinistre

[English](../disaster-recovery.md) · [Deutsch](../de/wiederherstellung.md) · **Français** · [Italiano](../it/ripristino-dopo-disastro.md) · [Español](../es/recuperacion-ante-desastres.md)

OpsTend tourne sur les machines dont il s'occupe ; il doit donc survivre à la perte de
certaines d'entre elles. Cette page dit ce qu'il faut configurer une fois, et ce qu'il
faut faire quand quelque chose a disparu.

## Le configurer une fois

Ouvrez **Paramètres → Sauvegarde OpsTend** et choisissez **Créer un code de
récupération**.

- Le code est affiché **une seule fois**. OpsTend ne le garde pas. Mettez-le dans votre
  gestionnaire de mots de passe ou notez-le, et gardez-le **hors du parc**.
- À partir de là, le nœud qui dirige enregistre de lui-même l'état d'OpsTend : au plus
  dix minutes après une modification, et au moins une fois par jour.
- Chaque nœud garde les copies les plus récentes, y compris les machines d'autres sites,
  dans `/var/lib/opstend/recovery/`. Ils ne peuvent pas les lire.

Tant qu'il n'y a pas de code, la page d'accueil vous le rappelle.

Quand toutes les machines peuvent être perdues à la fois – toutes dans une même
maison –, gardez aussi une copie ailleurs. Avec un [stockage hors du
parc](sauvegardes.md#hors-du-parc) configuré, la copie la plus récente y part d'elle-même
avec les sauvegardes de vos applications (la page montre quand elle est partie pour la
dernière fois). Sans lui, téléchargez de temps en temps la copie la plus récente sur
cette page et gardez-la avec le code.

### Ce que contient une copie

| Contenu | Non contenu |
| --- | --- |
| Comptes, seconds facteurs, clés des jetons d'API | Les données de vos applications (voir [sauvegardes](sauvegardes.md)) |
| Paramètres, politique, intégrations, notifications | Les mesures et l'inventaire plus anciens que la copie (ils sont relus) |
| Les applications et leurs adaptateurs, le registre des sauvegardes | Ce qui a été décidé après la copie |
| Le journal d'audit de chaque contrôleur, avec sa chaîne de contrôle | Les entrées faites après la copie |
| Les données d'accès propres à OpsTend (dont l'accès à OpenBao et au stockage hors de la flotte), la clé qui les ouvre, l'autorité de certification du cluster | Les secrets des applications et des services : OpenBao les garde, sauvegardé comme une application |

Qui ouvre une copie contrôle le parc. C'est pourquoi elle n'est jamais enregistrée que
chiffrée : une nouvelle paire de clés par code de récupération (X25519), AES-256-GCM pour
le contenu. Le cluster ne détient que la moitié publique ; il peut donc écrire des copies
que personne ne peut ouvrir sans le code, pas même un nœud compromis.

Une copie contient chaque clé de données en usage au moment où elle a été faite. Après
avoir [remplacé la clé de données](securite.md#remplacer-la-cle-de-donnees), une nouvelle
copie est faite tout de suite. Les copies plus anciennes s'ouvrent toujours avec le même
code de récupération et contiennent ce qui était enregistré à l'époque.

### Le journal d'audit

Chaque contrôleur écrit son propre journal. Le nœud principal les prend tous dans la copie. Un
journal qu'il n'obtient pas (le contrôleur ne répond pas ou a une version plus ancienne) est
nommé dans l'application web, sous la sauvegarde propre d'OpsTend, et la copie est faite sans
lui. D'un journal de plus de 50 Mo (avant compression), la partie la plus récente est gardée,
et l'application web le dit.

Une restauration rend son journal au contrôleur restauré : l'entrée suivante,
`cluster.restore`, poursuit la chaîne de la copie et dit où elle s'arrêtait. Le journal de
l'installation neuve est renommé `audit-before-restore-<time>.db`, pas supprimé. Les journaux
des autres contrôleurs sont dans le dossier `audit-restored` du répertoire de données,
lisibles seulement par root et le service. Une chaîne qui ne tient pas est restaurée telle
quelle et signalée ; elle n'arrête pas la restauration.

OpsTend ne retire aucune entrée, sauf si vous choisissez un emplacement de stockage pour les années
terminées (ci-dessous). Il le signale sur la page d'accueil quand un journal dépasse 500 Mo ou
quand son disque a peu de place à côté.

### Les années terminées, dans un emplacement de stockage

Sous **Paramètres → Sauvegarde OpsTend → Journal d'audit**, vous choisissez l'un de vos
[emplacements de stockage](sauvegardes.md) ou aucun (par défaut). Ce choix est une tâche qu'une
personne approuve. Ensuite, quand un contrôleur a des entrées d'une année terminée, OpsTend
propose la tâche **Sortir les anciennes entrées du journal** ; le réglage d'automatisation des
sauvegardes dit si elle vous attend.

Chaque contrôleur fait tout pour son propre journal : il écrit un fichier pour l'année, le
copie vers l'emplacement, le relit de là, vérifie sa chaîne, et seulement alors retire ces
entrées, en une seule étape avec une entrée `audit.archived` dans son propre journal. Aucun
nœud ne peut faire retirer quoi que ce soit à un autre. Si quelque chose échoue, tout reste et
l'exécution suivante est sûre. Les entrées de l'année en cours ne sont jamais déplacées. Un
contrôleur avec un OpsTend plus ancien, injoignable ou qui ne reçoit pas les identifiants du
stockage garde son journal : la tâche dit lequel et pourquoi, et l'entrée de l'étape dans le journal indique `partial`. Si aucun contrôleur n'a rien pu sortir, la tâche échoue. Les journaux rangés dans `audit-restored`
après une restauration ne sont pas sortis.

La page du journal et l'historique d'une tâche disent jusqu'à quelle année des entrées ont été
sorties, et où. Désactiver ou changer le choix ne ramène rien et ne supprime rien. Si vous
retirez l'emplacement, la page d'accueil dit que des fichiers y sont encore. Restaurer une
copie faite avant la sortie d'une année ramène ces entrées ; l'exécution suivante trouve le
même fichier dans le stockage, le lit et retire seulement les entrées à nouveau. Les versions
d'OpsTend antérieures à celle qui a mis le journal dans la copie ne peuvent pas vérifier la
chaîne d'un journal raccourci.

### Lire un fichier sans OpsTend

L'emplacement est un dépôt [restic](https://restic.net) ordinaire. Avec son adresse et son mot
de passe (affiché quand vous avez ajouté l'emplacement) :

```sh
restic -r <repository> snapshots --tag opstend-audit
restic -r <repository> restore <snapshot> --target audit
```

Un fichier s'appelle `opstend-audit-<node>-<year>-<end>.jsonl.gz` : gzip, un objet JSON par
ligne. La première ligne dit de quel nœud et de quelle année il s'agit, à quoi fait suite la
première entrée (`follows`) et l'empreinte de la dernière (`ends`). `follows` d'une année est
`ends` de l'année précédente ; la plus ancienne entrée encore sur le contrôleur fait suite à
`ends` du fichier le plus récent. Pour vérifier un fichier :

```python
import gzip, hashlib, json, sys

lines = [json.loads(line) for line in gzip.open(sys.argv[1], "rt")]
head, entries = lines[0], lines[1:]
prev = head["follows"]
for e in entries:
    fields = ("at", "actor", "action", "target", "job_id", "outcome", "detail")
    body = json.dumps({k: e[k] for k in fields}, sort_keys=True, separators=(",", ":"))
    assert e["prev"] == prev and e["hash"] == hashlib.sha256(f"{prev}\n{body}".encode()).hexdigest()
    prev = e["hash"]
assert len(entries) == head["entries"] and prev == head["ends"]
print("the chain holds:", len(entries), "entries")
```

## Il reste un contrôleur

Avec trois contrôleurs, OpsTend continue de fonctionner quand l'un est perdu. Quand deux
ont disparu, le dernier ne peut pas décider seul : rien ne peut être modifié, et
l'application le dit.

Avec deux nœuds, les deux sont contrôleurs, mais celui qui a rejoint le cluster en dernier
a une **demi-voix**. S'il est perdu, l'ancien continue seul. Si l'ancien est perdu, le
nouveau ne prend pas la main de lui-même : il attend le retour de l'ancien, ou que vous
confirmiez avec la commande ci-dessous qu'il peut continuer seul. **Cluster et rôles**
indique pour chaque nœud ce qui se passe s'il tombe en panne.

Si les autres reviennent, attendez-les ; il n'y a rien à faire. S'ils ont **disparu pour
de bon**, exécutez ceci sur le contrôleur qui tourne encore :

```sh
sudo systemctl stop opstend
sudo opstend recovery quorum
sudo systemctl start opstend
```

- Il garde tout ce dont ce nœud avait connaissance, y compris les tâches qui attendent
  leur heure. Les tâches en cours sont marquées comme échouées.
- Les modifications que seuls les contrôleurs perdus avaient acceptées sont perdues.
- Il refuse tant qu'un autre contrôleur répond encore.
- Il refuse aussi quand ce nœud ne détient pas la clé de certains secrets enregistrés.
  Cela ne peut arriver qu'à un contrôleur qui était absent pendant que la [clé de données
  était remplacée](securite.md#remplacer-la-cle-de-donnees). Exécutez-le sur un autre
  contrôleur survivant, ou restaurez à partir d'une copie.
- Une fois de nouveau aux commandes, OpsTend refait des autres des votants s'ils
  reviennent.

Si les machines qui gardaient les sauvegardes des applications ont aussi disparu, les
copies [hors du parc](sauvegardes.md#hors-du-parc) ramènent les données.

## Il ne reste aucun contrôleur

Il vous faut une copie et le code de récupération. Installez OpsTend sur une machine
neuve comme d'habitude et **ne le configurez pas** comme un nouvel OpsTend. Puis prenez
l'une de ces voies.

### Depuis le stockage hors du parc, dans l'application

Avec un [stockage hors du parc](sauvegardes.md#hors-du-parc) configuré, la copie la plus
récente s'y trouve. Il vous faut ce que vous avez saisi sous **Paramètres → Stockage**
pour l'un des emplacements : S3 (adresse du serveur, bucket, dossier, clé d'accès et clé
secrète), SFTP (serveur, port, utilisateur, dossier, clé d'hôte et clé privée), WebDAV
(adresse, type de serveur, utilisateur, dossier, mot de passe), Internxt (adresse e-mail
du compte, mot de passe, dossier), rclone (le remote que vous avez collé) ou un serveur
REST (adresse, dossier, utilisateur et mot de passe, le certificat du serveur s'il ne
vient pas d'une autorité connue). Il faut aussi le mot de passe du dépôt qu'OpsTend a
affiché alors, et le code de récupération. Internxt est construit et testé par des tests
unitaires, mais n'a pas encore été essayé avec un vrai compte.

1. Ouvrez le lien affiché par l'installateur. Sur le premier écran, choisissez
   **Restaurer mon OpsTend**.
2. Saisissez le stockage et le mot de passe du dépôt, puis **Chercher des copies**.
   OpsTend liste les copies qui s'y trouvent avec leur date et leur taille ; la plus
   récente est choisie.
3. Saisissez le code de récupération. Pour prendre la place d'un contrôleur perdu
   précis, ouvrez **Prendre la place d'un autre contrôleur perdu** et saisissez son nom ;
   vide signifie le premier contrôleur de la copie. Choisissez **Restaurer**.
4. La machine redémarre avec l'état restauré. Connectez-vous avec votre compte comme
   avant.

Le code de configuration protège cet écran comme toute autre première étape. Les données
du stockage, son mot de passe et le code de récupération ne servent qu'à cette
restauration : OpsTend ne les garde pas, ne les journalise pas et ne les affiche pas. La
copie est vérifiée comme un fichier donné à `opstend recovery restore` : sa taille est
limitée, et elle doit s'ouvrir avec le code de récupération. Rien ne change sur la
machine avant cela.

### Depuis le stockage hors du parc, en ligne de commande

Sans navigateur, `opstend recovery fetch` liste les copies qui s'y trouvent et en
enregistre une (la plus récente, ou celle nommée avec `--copy`). Il utilise le restic
qu'OpsTend installe, et pour les types fondés sur rclone le rclone épinglé qu'OpsTend
installe. Le mot de passe du dépôt vient de `--password-file` ou de `RESTIC_PASSWORD`, les
clés S3 de `AWS_ACCESS_KEY_ID` et `AWS_SECRET_ACCESS_KEY`, le mot de passe d'un serveur
WebDAV ou REST de `--login-file` ou `OPSTEND_STORAGE_LOGIN`, le mot de passe d'Internxt de
`OPSTEND_STORAGE_LOGIN` et son code à deux étapes (seulement s'il est demandé) de
`OPSTEND_STORAGE_CODE` ; ce qui manque, il le demande.

```sh
# S3
sudo opstend recovery fetch --s3 https://s3.example.com/bucket/folder --list
sudo opstend recovery fetch --s3 https://s3.example.com/bucket/folder
# SFTP
sudo opstend recovery fetch --sftp backup@storage.example.com:/srv/opstend \
  --host-key "ssh-ed25519 AAAA…" --ssh-key-file /root/storage-key
# WebDAV (--vendor nextcloud, owncloud … if it is one of those)
sudo opstend recovery fetch --webdav https://cloud.example.com/remote.php/dav/files/me \
  --user me --path opstend
# rclone: a file with the remote, as `rclone config show` prints it
sudo opstend recovery fetch --rclone-config /root/remote.conf --path opstend
# Internxt
sudo opstend recovery fetch --internxt me@example.com --path opstend
# restic REST server (--cacert for a certificate that is not from a known authority)
sudo opstend recovery fetch --rest https://nas.example.com:8000 --user me --path opstend
```

Il enregistre `opstend-state-….opr` dans le dossier courant (`--to` en indique un autre,
créé s'il n'existe pas) et n'écrase jamais un fichier ; si la même copie s'y trouve
déjà, il le dit. Restaurez-le ensuite comme ci-dessous.

### Depuis un fichier

Prenez le fichier `.opr` le plus récent du dossier `recovery` d'un nœud qui a survécu,
celui que vous avez téléchargé, ou celui que `opstend recovery fetch` a enregistré.

1. Voir ce qu'est la copie, sans code : `opstend recovery show opstend-state-….opr`
2. Restaurez-la. Nommez l'un des contrôleurs perdus ; la nouvelle machine prend sa place,
   pour que les machines survivantes la reconnaissent :

   ```sh
   sudo systemctl stop opstend
   sudo opstend recovery restore opstend-state-….opr --as <name of a lost controller>
   sudo systemctl start opstend
   ```

   Il demande le code de récupération. `--code-file` le lit plutôt dans un fichier.
3. Connectez-vous avec votre compte comme avant.

### Deux machines ne sont jamais le même contrôleur

Deux machines portant le nom d'un même contrôleur revendiqueraient toutes deux sa voix.
Avant d'écrire quoi que ce soit, la restauration vérifie si une autre machine est déjà
le contrôleur que vous avez nommé. Elle utilise pour cela les certificats du cluster
contenus dans la copie : seules comptent les machines de ce cluster.

**Tant que le cluster fonctionne, rien n'est restauré.** La restauration interroge d'abord
les autres nœuds de la copie, ses contrôleurs en premier. Si l'un d'eux suit un leader que
suit une majorité, elle s'arrête : *« Le cluster fonctionne encore : a le dirige avec 2
contrôleurs sur 3. Ne restaurez pas à partir d'une copie : cela annulerait ce que le
cluster a décidé depuis la création de la copie. Pour remplacer b, ouvrez Cluster et
rôles, choisissez Supprimer à côté de celui-ci et approuvez, puis ajoutez la nouvelle
machine avec Connecter un nœud. »* Une copie commencerait un nouvel historique et
jetterait ce qui a été décidé depuis. Remplacez plutôt le contrôleur dans le cluster en
marche : ouvrez **Cluster et rôles**, choisissez **Supprimer** à côté du contrôleur perdu,
puis **Créer un aperçu** et **Approuver et exécuter**. Ajoutez la nouvelle machine avec
**Connecter un nœud** ; OpsTend lui donne la voix de lui-même. Cela passe en premier, même
quand l'ancien contrôleur fonctionne encore.

Quand le cluster ne fonctionne pas, la restauration cherche le contrôleur elle-même :

1. **Sa dernière adresse.** Si le contrôleur y répond encore avec son propre
   certificat, la restauration s'arrête : *« b répond encore à 192.0.2.12 en tant que ce
   contrôleur. Ne le restaurez que lorsque cette machine est éteinte pour de bon :
   arrêtez OpsTend sur celle-ci ou éteignez-la, puis réessayez. »* Chaque adresse a trois
   secondes ; une adresse qui ne répond pas, ou à laquelle autre chose répond, peut être
   remplacée.
2. **Les autres nœuds de la copie.** D'abord ses contrôleurs, puis jusqu'à 32 autres
   nœuds qu'elle connaît, les derniers vus en premier. Une copie faite juste après une
   restauration ou `recovery quorum` ne nomme que ce contrôleur, alors que les autres
   font peut-être de nouveau fonctionner le cluster. Chacun des nœuds qui répondent en
   cinq secondes dit ce qu'il sait :
   - il a eu des nouvelles de ce contrôleur au cours des 90 dernières secondes : une autre
     machine fonctionne encore en tant que lui. Éteignez cette machine, attendez deux
     minutes et réessayez.
   - une machine a été restaurée en tant que lui, ou l'a rejoint en tant que lui, **après
     la création de la copie** : c'est cette machine qui est désormais le contrôleur. Si
     elle a disparu pour de bon, restaurez à partir d'une copie plus récente ; le nœud qui
     a répondu les conserve dans `/var/lib/opstend/recovery/`. Pour cela, chaque
     restauration et chaque arrivée dans le cluster sont notées dans l'état du cluster.

Quand tout a pu être vérifié, elle dit auprès de qui : *« Vérifié auprès de a, c : aucune
autre machine n'est b. »* Quand personne n'a pu être interrogé - l'ancienne adresse et les
autres nœuds se taisent, comme après un vrai sinistre -, la restauration continue et dit
qu'elle n'a pas pu vérifier. Il vous revient alors de veiller à ce que l'ancienne machine
reste éteinte.

Aucune option ne permet de restaurer malgré un refus. Chaque refus repose sur ce qu'une
machine du cluster a dit, et chacun a une issue qui n'en a pas besoin : remplacer le
contrôleur dans le cluster qui fonctionne, éteindre l'autre machine, ou prendre une copie
plus récente. Passer outre ne ferait que créer deux machines
avec une seule identité. La même vérification a lieu sur le premier écran d'une
nouvelle installation (**Restaurer mon OpsTend**) ; un refus y apparaît dans votre langue.

À quoi vous attendre :

- Les machines qui ont survécu se reconnectent d'elles-mêmes. Le VPN d'OpsTend revient
  sur la nouvelle machine avec les mêmes clés et la même adresse. Si votre routeur
  redirige le port du VPN vers une adresse fixe, faites-le pointer vers la nouvelle
  machine, ou donnez à la nouvelle machine l'ancienne adresse.
- Les tâches planifiées sont **annulées** : elles ont pu s'exécuter depuis la copie.
- Les applications qui étaient sur la machine perdue sont affichées comme en panne.
  **OpsTend ne les démarre pas avec des données vides.** Restaurez chacune à partir
  d'une sauvegarde sur une machine qui a survécu (ouvrez l'application, **Sauvegardes**).
  Celles de la machine que la nouvelle a remplacée disent que leurs données ne sont plus
  sur leur hôte : ramenez leur copie la plus récente depuis l'extérieur du parc
  (**Paramètres → Stockage**) si aucune machine n'en a gardé une, puis restaurez-la.
  Testé le 2 décembre 2026 : un site entier perdu, OpsTend et une application restaurés
  sur une machine neuve à partir des copies extérieures.
- Les sauvegardes faites après la copie ne sont pas listées. La copie a au plus dix
  minutes de retard sur la dernière modification, si l'enregistrement a fonctionné.

## Ce qu'une reprise ne peut pas ramener

Une copie est une image d'un instant. Reprendre depuis elle ramène cet instant, pas le
parc tel qu'il était quand le site a été perdu. Testé en réel le 13 décembre 2026 (un site
entier détruit, reprise sur des machines neuves à partir du seul stockage extérieur) :

| Perdu par conception | Pourquoi, et que faire |
| --- | --- |
| Tout ce qui a été décidé après la copie la plus récente : au plus dix minutes de changements sur les machines, et autant que le temps écoulé depuis la copie la plus récente arrivée au stockage extérieur | OpsTend envoie lui-même chaque nouvelle copie de son état à l'extérieur, sans attendre la prochaine sauvegarde d'une application. Regarde l'âge affiché sous **Paramètres → Hors site**. |
| **Révocations après la copie** : un jeton d'API, un compte, un second facteur ou une machine révoqué ou retiré depuis fonctionne ou figure de nouveau dans la liste. Les jetons et comptes créés depuis ont disparu | Après une restauration, OpsTend le dit sur la page d'accueil pendant deux semaines. Regarde Comptes, Jetons d'API et Cluster et rôles, et retire de nouveau ce qui doit rester retiré. Remplace la [clé de données](securite.md#remplacer-la-cle-de-donnees) si une machine a été retirée parce qu'on ne pouvait pas lui faire confiance. |
| Les données des applications créées après leur dernière sauvegarde (dont les secrets d'OpenBao) | Les sauvegardes ont lieu chaque jour. Une entrée publique est sauvegardée de nouveau dès qu'un nouveau nom est en ligne, pour que ses certificats ne soient pas perdus. |
| Tes enregistrements DNS et la redirection de ports du routeur pour l'entrée publique | Ils ne sont pas dans OpsTend. Pointe les noms vers la machine d'entrée de remplacement (ou donne-lui l'ancienne adresse). Tant que le nom n'y répond pas, OpsTend refuse de le servir de nouveau et dit quel enregistrement manque. |
| Les tâches planifiées ou en cours | Elles sont annulées ou marquées comme échouées : elles ont pu s'exécuter depuis. |

Les applications ne démarrent jamais avec des données vides. OpenBao, une application qui
détenait des données et une entrée publique dont la sauvegarde manque restent arrêtées et
disent pourquoi ; restaure chacune depuis la copie extérieure (**Paramètres → Hors site**,
puis **Restaurer**).

## Pourquoi des contrôleurs qui reviennent ne peuvent pas reprendre la main

Les contrôleurs abandonnés ne le savent pas. Deux d'entre eux ensemble seraient encore
une majorité de l'*ancien* cluster. C'est pourquoi chaque reprise commence un nouvel
**historique**, un numéro que porte chaque message entre les nœuds :

- les messages d'un historique plus ancien sont refusés ;
- un nœud qui entend parler d'un historique plus récent cesse aussitôt de voter et
  reprend cet historique, avec toutes ses données, dès que son leader l'atteint ;
- de deux reprises, c'est la plus récente qui compte.

Un cas qu'aucun logiciel ne peut empêcher : si les anciens contrôleurs revenus peuvent
s'atteindre entre eux mais **pas** le contrôleur restauré, ils fonctionnent comme
l'ancien cluster jusqu'à ce qu'ils l'atteignent. Ce qu'ils décident pendant ce temps est
abandonné. N'exécutez `recovery quorum` que quand les autres ont vraiment disparu, ou
éteignez-les.

## S'y exercer

Une sauvegarde ne vaut que ce que vaut la dernière fois où elle a fonctionné.
`opstend recovery show FILE --open` demande le code et vérifie que la copie s'ouvre. Il
ne change rien.

Les deux voies ont été testées sur des machines virtuelles du lab le 30 novembre 2026 :
deux contrôleurs sur trois éteints et récupérés, puis rallumés ; et les trois
contrôleurs perdus, restaurés sur une nouvelle machine à partir d'une copie détenue par
une machine d'un autre site, avec les données des applications ramenées depuis les
sauvegardes.
