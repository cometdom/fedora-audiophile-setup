<!-- Translated from docs/en/web-ui.md — last sync: 2026-12-23 -->

# Interface web (optionnelle)

Une page de navigateur optionnelle, accessible sur votre réseau local, avec deux écrans :

- **Setup** — exécute cet assistant depuis le navigateur (plus besoin de terminal après la première commande).
- **Updates** — indique si **DirettaRendererUPnP**, **slim2Diretta**, **Tune Server** et **ce dépôt** ont une nouvelle version, et applique la mise à jour.

## Langue

La page existe en **anglais et en français** : l'interrupteur *EN | FR* en haut à droite est mémorisé par le navigateur ; la première fois, la page suit la langue du navigateur (ou celle choisie dans l'assistant en terminal). Les questions de l'assistant affichées en mode *Pas à pas* suivent la langue de la page. En terminal, l'assistant demande « Language / Langue » au démarrage (ou `--lang en|fr`, `UA_LANG=fr`).

## Démarrage

Sur une installation neuve, lancez la commande habituelle :

```bash
sudo ./setup.sh
```

En mode interactif, l'assistant demande d'abord **navigateur web ou terminal ?**. Choisissez le navigateur : l'assistant affiche une adresse (`http://<ip-de-l-hôte>:8090/`) — sans mot de passe dans ce mode — puis vous poursuivez depuis un autre appareil de votre réseau. Raccourcis : `sudo ./setup.sh --web` (navigateur) et `sudo ./setup.sh --cli` (terminal, sans question). La question est ignorée avec `--unattended`, `--only` ou `--dry-run`, donc les intégrations Tune OS / kickstart ne sont pas affectées.

Quand l'installation se termine, la page propose un interrupteur **Keep this page available**. Activez-le : la page passe immédiatement en mode persistant, reste disponible après le redémarrage et est protégée par un code d'accès affiché une seule fois (et stocké dans `/etc/audiophile-ui/token`). Laissé désactivé, la page se ferme d'elle-même, comme décrit plus bas.

Sur un hôte déjà installé, l'écran **Updates** peut aussi être installé par le module `15-web-ui` (proposé en fin d'assistant, **N** par défaut).

## SDK Diretta Host

DirettaRendererUPnP et slim2Diretta sont compilés avec le **SDK Diretta Host**, que ce dépôt ne peut pas embarquer (licence : redistribution interdite). L'écran Setup contient une carte *Diretta Host SDK* qui le télécharge pour vous depuis la liste publiée par Diretta (`https://preview.diretta.link/checkdl.json`) ; rien à copier par SSH :

- Elle indique si un SDK est déjà présent dans votre dossier personnel, et lequel Diretta propose actuellement.
- **Vous devez cocher la case acceptant les conditions du SDK Diretta Host** (la carte renvoie vers elles) avant que *Download* soit activé — le serveur refuse aussi la requête sans acceptation explicite, et l'enregistre dans le journal de la tâche. Elles ne sont jamais acceptées à votre place.
- Seule la forme annoncée de la liste est acceptée (`DirettaHostSDK_<n>_<n>_<n>.tar.zst` sur l'hôte Diretta) ; l'archive est extraite avec votre utilisateur non privilégié, et refusée si un membre sort d'un dossier racine `DirettaHostSDK_*`.
- C'est le canal **preview** de Diretta : il peut être instable, et le matériel commercial nécessite une licence payante — lisez leurs conditions.

**Mise à jour du SDK.** Quand Diretta publie un SDK plus récent que le plus récent de votre dossier personnel, la carte affiche *Update available* et le bouton devient *Update the SDK*. Les anciens et nouveaux schémas de nommage (`DirettaHostSDK_160_3`, `DirettaHostSDK_0_160_4`) sont comparés selon leurs vrais numéros de version. Le nouveau SDK est décompressé à côté des anciens (rien n'est supprimé). Il ne prend effet pour DirettaRendererUPnP / slim2Diretta qu'après une recompilation : appuyez sur **Rebuild** sur leur ligne dans l'onglet Updates. Les recompilations, ainsi que les modules 10/11 de l'assistant, transmettent désormais explicitement le SDK le plus récent (`DIRETTA_SDK_PATH`), car un simple `sort -V` classe `0_160_4` *sous* `149` et continuerait à compiler avec un ancien SDK.

Si la liste est injoignable (hors ligne), la carte le signale ; copiez alors le SDK vous-même dans votre dossier personnel, comme avant (`tar --zstd -xf DirettaHostSDK_*.tar.zst`).

## Tune Server (édition gratuite, avec Diretta)

Le module `14-install-tune-server` (proposé dans l'assistant, **N** par défaut ; une entrée du *formulaire avancé*) installe **Tune Server** en lançant l'installateur officiel de Tune, `install-tune-server.sh`, publié à chaque version sur `download.tune.audio`. Le module se contente de choisir la version (la dernière publiée, ou `UA_TUNE_VERSION`), d'installer `minisign` pour que la signature de la version soit réellement vérifiée, et de transmettre vos réponses. Les options premium se débloquent dans Tune Server lui-même ; rien sur les licences ne se trouve ici.

- **Version Diretta** (par défaut *oui*, x86_64, glibc ≥ 2.38 — toutes les Fedora prises en charge) : Tune Server compilé avec la sortie Diretta, pour jouer vers une cible Diretta. Elle embarque son propre SDK : le **SDK Diretta Host n'est pas nécessaire** pour elle (ce SDK ne sert qu'à DirettaRendererUPnP / slim2Diretta).
- Installés par l'installateur de Tune : `/opt/tune`, données dans `/var/lib/tune`, réglages dans `/etc/default/tune-server`, utilisateur système `tune`, `tune-server.service` et (version Diretta) un drop-in séparé accordant uniquement `CAP_NET_RAW`. L'interface web est sur le port **8888**.
- **Prérequis :** le module installe `samba-client` et `cifs-utils` s'ils sont absents (Tune en a besoin pour accéder à la musique sur des partages réseau).
- **Musique sur un NAS (partage SMB) :** le service de Tune tourne sans privilèges (et son unité interdit l'élévation), il ne peut donc pas monter lui-même un partage réseau. Le module demande *Is your music on a NAS / network share?* (**N** par défaut). Si oui : nom ou IP du NAS, utilisateur (vide = invité), mot de passe (saisi masqué — la page web transforme la zone en champ mot de passe et rien n'est journalisé), puis il **liste les partages du NAS sous forme de menu numéroté**, teste la connexion avec des erreurs en langage clair (mot de passe refusé / NAS injoignable / version de SMB — les serveurs anciens sont réessayés automatiquement en SMB 3.0, 2.1, 2.0), et monte le partage **en lecture seule** sur `/mnt/music`. Le montage est permanent (`/etc/fstab`, monté au premier accès, `nofail` : un NAS éteint ne bloque jamais le démarrage) ; le mot de passe va dans `/etc/tune-smb.cred` (réservé à root, 0600), jamais dans `fstab` ni dans les journaux. Il reste à ajouter `/mnt/music` comme dossier de musique dans *Tune → Réglages*. Relancer le module remplace l'entrée. Clés non interactives : `UA_TUNE_SMB`, `UA_TUNE_SMB_HOST`, `UA_TUNE_SMB_USER`, `UA_TUNE_SMB_SHARE`, `UA_TUNE_SMB_MOUNT` ; le mot de passe est lu dans l'**environnement** (`UA_TUNE_SMB_PASSWORD`), pas dans le fichier de réponses.
- Un dossier de musique sous `/home` est fermé aux autres comptes sous Fedora ; le module propose de donner au compte `tune` un accès en lecture à ce seul dossier (`setfacl`).
- **Réseau Diretta (MTU) :** quand la carte Diretta est configurée, l'onglet Updates affiche l'unique MTU commun à DirettaRendererUPnP, slim2Diretta et Tune Server et permet de le changer (toute valeur de 1400 à 16128 ; 1500, 9014 et 16128 sont suggérées). Il relance le module `09-diretta-network` du wizard et s'applique au prochain redémarrage (la ligne l'indique) ; la cible Diretta doit utiliser la même valeur.
- **Mise à jour de la version Diretta :** l'onglet **Updates** liste *Tune Server* avec la version installée et la dernière publiée (la plus récente qui contient réellement la version Diretta). **Update** relance ce module avec les mêmes choix qu'à la première installation (version, port, dossier de musique) ; le service redémarre, et le bouton est refusé tant qu'un flux audio est actif. La version installée est lue sur le programme installé lui-même (`/opt/tune/tune-server --version`), elle reste donc juste après une mise à jour manuelle ; le module l'enregistre aussi dans `/var/lib/audiophile-setup/tune.env` en repli. Depuis un terminal : `sudo ./setup.sh --only install-tune-server`. N'utilisez **pas** le programme de mise à jour intégré à Tune pour la version Diretta : il installerait la version sans Diretta.
- Confiance : l'installateur est récupéré en HTTPS sur l'hôte de téléchargement de Tune et exécuté en root, exactement comme l'indique la page de téléchargement de Tune ; son SHA-256 est journalisé. Le fichier signé `SHA256SUMS` qu'il vérifie ensuite couvre l'archive du programme.

## Redémarrer et éteindre

Deux boutons en haut de chaque écran (avec confirmation). Ils sont refusés tant qu'une installation ou une mise à jour est en cours, et avertissent d'abord si un flux audio est actif. Après **Reboot**, la page attend la machine et se recharge toute seule — sauf si l'installation était déjà terminée : la page web s'est alors fermée d'elle-même, comme prévu.

## Écran Setup

Deux modes :

- **Pas à pas** (par défaut) : l'assistant tourne dans un pseudo-terminal et **chaque question est relayée au navigateur** avec une zone de réponse — y compris les questions posées par les `install.sh` de DRUP et slim2Diretta, qui n'ont pas de clé `UA_`. Boutons rapides : Entrée / y / n.
- **Formulaire avancé** : les options du contrat de réponses non interactives (générées depuis `extras/answers-example.env`, donc jamais désynchronisées). Seules les options que vous modifiez sont envoyées ; tout le reste garde la valeur par défaut de l'assistant. Exécuté comme `setup.sh --unattended --answers …`. Les sélecteurs d'interface réseau retombent sur leurs valeurs par défaut dans ce mode — utilisez *Pas à pas* si vous devez choisir les cartes réseau.

Une case **Preview** lance `--dry-run`. La sortie s'affiche en direct. L'étape du noyau demande un **redémarrage** : l'interface est un service à activation par socket, elle revient donc à la même adresse après le démarrage et présente l'exécution comme *interrupted* — relancez-la, les modules terminés sont ignorés. Un bouton **Stop** envoie Ctrl-C à l'assistant.

> **Statut — à lire d'abord.** La détection, l'authentification, la couche HTTP et le relais de terminal (piloté par un faux `setup.sh`) sont couverts par des tests unitaires (`python3 -I web-ui/tests/test_ui.py`). Pas encore validés sur matériel réel : l'**exécution complète du setup** (navigateur ↔ assistant ↔ redémarrage ↔ navigateur) et le chemin d'**application** (recompilation + redéploiement), qui rejoue les points d'entrée non interactifs propres aux composants (`./install.sh --build` + `systemd/install-systemd.sh` pour DRUP, `./install.sh --update` pour slim2Diretta). Essayez les deux à un moment non critique.

## Ce qu'elle ne fait pas

- **Pas de `dnf update`.** Les paquets système peuvent installer un noyau standard non-RT, déplacer l'entrée GRUB par défaut et défaire le réglage. Mettez Fedora à jour vous-même, délibérément.
- **Les mises à jour laissent le service comme elles l'ont trouvé.** Un service DRUP / slim2Diretta arrêté et désactivé (par exemple parce que Tune pilote la cible Diretta) est mis à jour mais **ni démarré ni réactivé** ; des étiquettes (tags) déplacées en amont ne font plus échouer l'étape `git pull` (`git fetch --tags --force`).
- **Mettre à jour ce dépôt** rafraîchit aussi l'interface web installée (`/usr/local/lib/audiophile-ui/`), puis la redémarre quelques secondes plus tard : rechargez la page (Ctrl+F5). Les interfaces installées **avant la v2.4.8** ne faisaient que le `git pull` : lancez une fois `sudo ./setup.sh --only web-ui` pour les mettre à niveau (mêmes réponses qu'à l'installation) ; ensuite l'onglet Mises à jour se tient à jour tout seul.
- Elle ne touche jamais aux arborescences source de DRUP / slim2Diretta au-delà d'un `git pull` en avance rapide et de leurs propres scripts de compilation. L'interface vit uniquement dans ce dépôt.

## Conception

| Sujet | Choix |
|---|---|
| Gigue (jitter) | **Activation par socket** (`audiophile-ui.socket`, port **8090**) et le processus **s'arrête après 5 min d'inactivité**. Rien de résident pendant la lecture. |
| Exposition | Refuse toujours tout pair qui n'est pas loopback / privé / lien-local / ULA (une adresse IPv6 globale joignable depuis Internet est donc refusée au niveau applicatif, même avec `firewalld` désactivé), **et** tout en-tête `Host` qui est un nom DNS public (bloque le DNS-rebinding). Aucune de ces vérifications ne peut être désactivée. |
| Authentification | Deux modes, fixés à l'installation de l'interface. **Mode setup** (`sudo ./setup.sh --web`) : **sans connexion** — tapez `<ip>:8090` comme sur GentooPlayer/AudioLinux — et le port **se ferme tout seul** à la fin de l'installation (à l'arrêt sur inactivité, au prochain démarrage, ou immédiatement avec le bouton *Switch it off now*). **Mode persistant** (module `15-web-ui`, l'écran Updates qui reste actif) : jeton aléatoire dans `/etc/audiophile-ui/token` (root, 0600), cookie `HttpOnly; SameSite=Strict`, `Authorization: Bearer <jeton>` pour les scripts. Les requêtes qui modifient l'état exigent un en-tête `X-AUI: 1` (pas de formulaires inter-sites). |
| Garde de lecture | Les mises à jour sont refusées tant qu'un flux ALSA est `RUNNING`. C'est au mieux — le trafic Diretta ne passe pas par ALSA — donc l'interface demande aussi une confirmation, car appliquer une mise à jour **arrête et relance** le service du renderer. |
| Options de compilation | Une recompilation rejoue les options choisies à l'installation (`DRUP_BUILD_ENV` / `S2D_BUILD_ENV` dans `/etc/audiophile-ui/components.env`, `LLVM=1` par défaut), donc une mise à jour ne remplace jamais silencieusement Clang+LTO par une compilation ordinaire. |
| Dépendances | Bibliothèque standard de Python 3 uniquement. |

## Installation / utilisation

```bash
sudo ./setup.sh --only web-ui      # écran Updates sur un hôte existant
# puis, depuis une machine du réseau local :
#   http://<ip-de-l-hôte>:8090/      jeton : sudo cat /etc/audiophile-ui/token   (mode persistant uniquement)
```

Clés du module 15 : `UA_WEBUI_INSTALL`, `UA_WEBUI_DRUP_BUILD_ENV`, `UA_WEBUI_S2D_BUILD_ENV` (voir `extras/answers-example.env`).

Le journal de la tâche affiché dans la page se trouve aussi dans `/var/lib/audiophile-ui/job.log`.

## Feuille de route (non implémenté)

Un mode non interactif pour les installations de DRUP / slim2Diretta (pour que le *formulaire avancé* n'ait plus à relayer de questions).
