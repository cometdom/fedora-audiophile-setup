<!-- Translated from EN docs v0.1 — last sync: 2026-05-15 -->

# Guide pas à pas pour débutant — Fedora 43/44/45 + installation audiophile, à partir de zéro

> 🇬🇧 This page is also available in **[English](../en/newbie-walkthrough.md)** — or as a [PDF](https://github.com/cometdom/fedora-audiophile-setup/releases/latest/download/newbie-walkthrough-en.pdf).
> 🇫🇷 Version PDF de cette page française : [newbie-walkthrough-fr.pdf](https://github.com/cometdom/fedora-audiophile-setup/releases/latest/download/newbie-walkthrough-fr.pdf).

Ce guide vous emmène d'un PC vide jusqu'à un hôte de lecture audiophile entièrement réglé, exécutant [DirettaRendererUPnP](https://github.com/cometdom/DirettaRendererUPnP) et/ou [slim2Diretta](https://github.com/cometdom/slim2Diretta). Aucune expérience Linux préalable n'est requise — chaque étape donne la commande exacte à taper.

**Temps nécessaire :** environ 2 à 3 heures au total. L'essentiel est la compilation du noyau + FFmpeg + DRUP, qui tourne sans surveillance.

**Ce que vous aurez à la fin :** un PC ou mini-PC sans écran dédié à la lecture audio, avec un noyau temps réel, des cœurs CPU isolés, de l'Ethernet jumbo vers votre DAC Diretta, et un renderer audio (UPnP et/ou LMS) qui apparaît simplement sur votre réseau pour être piloté par votre point de contrôle.

## Table des matières

- [Avant de commencer](#avant-de-commencer)
- **Partie A — à la machine (écran, clavier, souris)**
  - [1. Choisir le bon matériel](#1-choisir-le-bon-matériel)
  - [2. Réglages BIOS](#2-réglages-bios)
  - [3. Télécharger l'ISO Fedora](#3-télécharger-liso-fedora)
  - [4. Créer la clé USB de démarrage](#4-créer-la-clé-usb-de-démarrage)
  - [5. Installer Fedora minimal](#5-installer-fedora-minimal)
  - [6. Noter l'adresse IP](#6-noter-ladresse-ip)
- **Partie B — depuis votre canapé (SSH)**
  - [7. Se connecter en SSH](#7-se-connecter-en-ssh)
  - [8. Installer les prérequis](#8-installer-les-prérequis)
  - [9. Télécharger le SDK Diretta](#9-télécharger-le-sdk-diretta)
  - [10. Transférer le SDK](#10-transférer-le-sdk)
  - [11. Cloner l'assistant et le lancer](#11-cloner-lassistant-et-le-lancer)
  - [12. Parcourir le menu de l'assistant](#12-parcourir-le-menu-de-lassistant)
  - [13. Répondre aux questions des modules](#13-répondre-aux-questions-des-modules)
  - [14. Redémarrer](#14-redémarrer)
- **Partie C — après le redémarrage**
  - [15. Vérifier que tout tourne](#15-vérifier-que-tout-tourne)
  - [16. Premier test d'écoute](#16-premier-test-découte)
  - [17. Dépannage](#17-dépannage)
- [Référence rapide (TL;DR)](#référence-rapide-tldr)

---

## Avant de commencer

Il vous faut :

- Un **PC ou mini-PC** (Intel NUC, petit boîtier AMD, etc.) — x86_64, au moins 8 Go de RAM (16–32 Go recommandés) et 30 Go de disque libre. L'architecture ARM n'est pas prise en charge par cet assistant.
- Un **second ordinateur** (votre portable/poste principal) pour préparer la clé USB puis vous connecter en SSH.
- Une **clé USB**, 8 Go minimum. Son contenu sera effacé.
- Un **câble Ethernet** relié à votre réseau domestique — le Wi-Fi est déconseillé pour du streaming audio soutenu.
- (Optionnel mais recommandé pour le meilleur lien Diretta) **Une seconde carte réseau** dédiée au lien Diretta — un adaptateur USB-Ethernet à puce **Realtek RTL8156** est le choix de référence et le seul moyen de pousser le MTU jusqu'à 16128 (le meilleur compromis sinon est le jumbo 9014, géré par toute carte récente).
- Une **cible Diretta / DAC** sur votre réseau audio (c'est vers elle que l'hôte audio diffusera).
- L'adresse IP ou un accès admin à votre **box / routeur** (pour retrouver l'IP de l'hôte audio plus tard).
- **Environ 1 heure de patience** pendant l'étape de compilation FFmpeg + DRUP en [§13](#13-répondre-aux-questions-des-modules).

---

# Partie A — à la machine

Vous aurez besoin d'un écran, d'un clavier et d'une souris branchés sur l'hôte audio pour cette partie. Après le [§6](#6-noter-ladresse-ip), vous pourrez les débrancher et finir à distance.

## 1. Choisir le bon matériel

Une configuration type :

- **PC audio** : petit mini-PC sans ventilateur. Intel NUC, ASRock DeskMini, Beelink, Minisforum — n'importe quel boîtier x86_64 récent avec au moins 4 cœurs. **8 Go de RAM est le strict minimum ; 16–32 Go sont recommandés** (l'assistant tourne sans souci en 8 Go, mais la marge aide le noyau à garder le flux musical en cache et évite qu'une tâche dnf/mise à jour en arrière-plan n'écrive sur le disque pendant la lecture).
- **Stockage** : un SSD interne suffit largement — 60 à 120 Go sont plus que suffisants. Les fichiers musicaux ne résident pas ici ; ils sont sur votre serveur LMS/Minimserver/Roon ou en streaming depuis Qobuz/Tidal…
- **Deux cartes réseau (optionnel mais idéal)** : une pour votre LAN (points de contrôle, internet), une pour un lien point à point direct vers la cible Diretta. Pour le lien Diretta, un **adaptateur USB-Ethernet à puce Realtek RTL8156** est le choix de référence — c'est aussi la seule famille de cartes qui prend en charge le MTU **16128** (les autres cartes récentes plafonnent au jumbo 9014, ce qui convient à la plupart des configurations). Branchez-le sur un port **USB 3.0** (le bleu, ou marqué « SS »), pas USB 2.0. Si vous avez un emplacement PCIe libre dans votre PC, vous pouvez y mettre une carte PCIe à puce **Realtek RTL8156**.

Les configurations à une seule carte réseau fonctionnent aussi — l'assistant gère ce cas automatiquement.

## 2. Réglages BIOS

Ces choix sont importants, et certains ne peuvent plus être changés une fois le système installé. Entrez dans le BIOS / l'UEFI (généralement en appuyant sur **F2**, **F12**, **Suppr** ou **Échap** juste après l'allumage).

- **Secure Boot : DÉSACTIVÉ** — obligatoire. Le noyau temps réel installé par cet assistant ne peut pas être signé, donc Secure Boot l'empêcherait de démarrer.
- **C-states CPU : DÉSACTIVÉS** (ou « C0/C1 uniquement ») — empêche le CPU d'entrer en sommeil profond, source de latence.
- **CPU SpeedStep / Cool'n'Quiet / P-states : DÉSACTIVÉS** — maintient le CPU à fréquence maximale.
- **CPU Boost (Intel Turbo Boost / AMD Core Performance Boost, le libellé varie selon votre BIOS) : DÉSACTIVÉ** — recommandé. Le module 06 le force aussi côté OS, mais le désactiver dans le BIOS est plus déterministe : le CPU ne booste jamais, même brièvement entre l'allumage et le démarrage du service systemd.
- **Hyper-Threading / SMT : ACTIVÉ** — laissez-le activé ; l'assistant peut le désactiver à l'exécution si vous le souhaitez.
- **Virtualisation (VT-x / AMD-V) : DÉSACTIVÉE** — inutile pour la lecture.
- **Puce audio de la carte mère : DÉSACTIVÉE** si vous ne l'utilisez jamais (l'audio sort par le réseau, pas par un DAC local).
- **Wake-on-LAN, IPMI, gestion serveur : DÉSACTIVÉS** sauf si vous en avez besoin.

Enregistrez, quittez et laissez la machine redémarrer.

> **Pour aller plus loin (optionnel, après une première écoute).** Le module 06 permet de plafonner la fréquence max du CPU côté OS (`/etc/default/audiophile-cpu-states`, `CPU_MAX_PCT=…`) — pratique pour itérer, redémarrer le service, écouter. Une fois une valeur qui vous plaît trouvée, vous pouvez la **consolider dans le BIOS** via le multiplicateur / ratio CPU, ou via les limites de puissance (`PL1`/`PL2` chez Intel, `PPT`/`EDC`/`TDC` chez AMD). Une limite au niveau BIOS est strictement plus déterministe (le CPU ne peut physiquement pas dépasser, même brièvement au boot) et supprime la dépendance au service runtime. La limite OS reste utile comme terrain de jeu sûr pour continuer à expérimenter. L'undervolt (offset `Vcore`) est l'étape suivante, mais c'est très matériel-spécifique et présente un risque d'instabilité — à n'entreprendre que si vous êtes à l'aise avec.

## 3. Télécharger l'ISO Fedora

Sur votre **ordinateur principal** (pas le PC audio) :

1. Ouvrez https://fedoraproject.org/server/download dans votre navigateur.
2. Choisissez **Network Install** (netinst) pour **x86_64**.
3. Enregistrez le fichier. Son nom ressemble à `Fedora-Server-netinst-x86_64-44-*.iso` (ou `-45-` / `-43-` — l'assistant gère 43, 44 et 45).

> Pourquoi netinst et pas l'image Live ? L'image Live installe une quantité de logiciels que vous retireriez ensuite. Le netinst permet de partir d'une base réellement minimale.

## 4. Créer la clé USB de démarrage

L'outil multiplateforme le plus simple est **balenaEtcher**.

1. Téléchargez balenaEtcher depuis https://etcher.balena.io et installez-le sur votre ordinateur principal.
2. Branchez votre clé USB sur votre ordinateur principal.
3. Lancez balenaEtcher.
4. Cliquez sur **Flash from file** → sélectionnez l'ISO Fedora téléchargée.
5. Cliquez sur **Select target** → choisissez votre clé USB. **Vérifiez trois fois** — tout ce qui est pointé sera effacé.
6. Cliquez sur **Flash!** et attendez la fin de l'opération et sa vérification.

![balenaEtcher — Flash from file, Select target, Flash](../images/fr/01-balena-etcher.jpg)

Éjectez proprement la clé USB une fois terminé.

## 5. Installer Fedora minimal

Branchez la clé USB sur le PC audio, plus l'écran, le clavier, la souris et le câble Ethernet vers votre LAN.

1. Allumez le PC audio et appuyez immédiatement sur la touche du **menu de démarrage** (souvent **F12**, **F11** ou **Échap** selon le fabricant).
2. Choisissez la clé USB dans le menu de démarrage. L'installeur Fedora (appelé Anaconda) se lance.
3. Après quelques secondes, l'écran **Bienvenue dans Fedora** apparaît. Cliquez sur **Installer Fedora**.

![Écran d'accueil d'Anaconda — Installer Fedora](../images/fr/02-anaconda-welcome.jpg)

### 5.1 Langue et clavier

Choisissez **Français (France)** et la disposition de clavier correspondante. Cliquez sur **Terminé**.

![Sélection de la langue et du clavier dans Anaconda](../images/fr/03-anaconda-language.jpg)

Vous voyez maintenant le **Résumé de l'installation** — le tableau de bord depuis lequel vous configurez chaque section. Vous y reviendrez entre chaque étape ci-dessous.

![Tableau de bord Résumé de l'installation d'Anaconda](../images/fr/04-anaconda-summary.jpg)

### 5.2 Destination de l'installation

Cliquez sur **Destination de l'installation**.

- Sélectionnez le SSD interne (PAS la clé USB — la clé est la source de l'installeur).
- Configuration du stockage : **Personnalisée** (pas Automatique — voir l'encadré ci-dessous).
- Cliquez sur **Terminé**.

![Destination de l'installation d'Anaconda — SSD interne, configuration du stockage Personnalisée](../images/fr/05b-anaconda-destination.png)

> **Pourquoi Personnalisée plutôt qu'Automatique ?** Le partitionnement Automatique de Fedora Server crée une seule partition pour `/`, qui occupe presque tout le disque — sans `/home` séparé. Or le module RAM-mode de ce wizard (vu plus loin) peut envelopper toute la racine `/` dans un stockage RAM éphémère : si `/home` n'est pas un point de montage à part, tout ce qui s'y trouve (vos propres fichiers, les données d'applis comme Lyrion Music Server ou Tune Server si vous les protégez via l'option "Persistent paths") disparaît au redémarrage suivant, silencieusement. Les quelques clics ci-dessous pour créer un `/home` séparé règlent ça définitivement, sans aucun risque puisque le disque est encore vierge à ce stade.

Vous arrivez sur l'écran **Partitionnement manuel**, vide au départ.

![Partitionnement manuel d'Anaconda — écran vide, aucun point de montage créé](../images/fr/05c-anaconda-destination.png)

Cliquez sur **« Cliquez ici pour les créer automatiquement »** pour générer les partitions de base (`/`, `/boot`, `/boot/efi`).

![Partitions de base créées automatiquement — / occupe presque tout l'espace disponible](../images/fr/05d-anaconda-destination.png)

Anaconda a tout attribué à `/` — il ne reste presque plus d'espace libre. Cliquez sur la ligne `/` (`fedora-root`) à gauche, réduisez la **Capacité souhaitée** pour libérer de la place pour `/home` (par exemple 10 Gio sur un disque de test de 20 Gio — sur un vrai disque, ajustez en gardant assez pour `/` et en réservant le reste à `/home`), puis cliquez sur **Mise à jour des paramètres**.

![Capacité de / réduite pour libérer de l'espace](../images/fr/05e-anaconda-destination.png)

Cliquez sur le bouton **« + »** en bas de la liste de gauche pour ajouter un nouveau point de montage.

![Survol du bouton d'ajout de point de montage](../images/fr/05f-anaconda-destination.png)

Dans la boîte de dialogue, choisissez `/home` comme point de montage, indiquez la capacité souhaitée (le reste de l'espace libéré), puis cliquez sur **« Ajouter un point de montage »**.

![Boîte de dialogue Ajouter un nouveau point de montage — /home](../images/fr/05g-anaconda-destination.png)

`/home` apparaît maintenant comme point de montage séparé (groupe « DONNÉES »), à côté de `/`, `/boot` et `/boot/efi` (groupe « SYSTÈME »).

![/home créé comme point de montage séparé, à côté de / /boot /boot/efi](../images/fr/05h-anaconda-destination.png)

Cliquez sur **Terminé**. Anaconda affiche un résumé des changements à venir — vérifiez qu'il correspond à ce que vous avez configuré (création de `/home` comprise, plus bas dans la liste), puis cliquez sur **« Accepter les changements »**.

![Résumé des changements avant application, incluant la création de /home](../images/fr/05j-anaconda-destination.png)

### 5.3 Sélection de logiciels (CRITIQUE)

Cliquez sur **Sélection de logiciels**.

- Environnement de base : **Système d'exploitation personnalisé Fedora** (*Fedora Custom Operating System*) — c'est l'étape la plus importante de tout l'installeur ; tout autre choix installe des logiciels qu'il faudrait retirer ensuite.
- **NE cochez AUCUN** groupe additionnel à droite.
- Cliquez sur **Terminé**.

![Sélection de logiciels d'Anaconda — Système personnalisé Fedora, aucun module additionnel](../images/fr/06-anaconda-software.jpg)

### 5.4 Réseau et nom d'hôte

Cliquez sur **Réseau et nom d'hôte**.

- Basculez l'interface Ethernet sur **Activé** (elle devrait obtenir une adresse DHCP de votre box).
- Définissez un nom d'hôte mémorisable, p. ex. `audio-pc` ou `diretta-renderer`.
- Cliquez sur **Terminé**.

![Écran Réseau et nom d'hôte d'Anaconda](../images/fr/07-anaconda-network.jpg)

### 5.5 Mot de passe administrateur (root)

Cliquez sur **Mot de passe administrateur**.

- Cochez **Activer le compte administrateur**.
- Définissez un mot de passe root robuste. Vous ne l'utiliserez pas souvent, mais il sera utile en cas d'urgence.
- Cochez **Autoriser la connexion SSH de root par mot de passe** pour pouvoir dépanner la machine à distance si besoin.
- Cliquez sur **Terminé**.

![Écran Mot de passe administrateur d'Anaconda](../images/fr/08-anaconda-rootpw.jpg)

### 5.6 Compte utilisateur

Cliquez sur **Création d'utilisateur**.

- Nom complet : ce que vous voulez.
- Nom d'utilisateur : court et en minuscules, p. ex. `dommusic`. C'est le compte que vous utiliserez au quotidien.
- Cochez **Faire de cet utilisateur un administrateur** (cela met l'utilisateur dans le groupe `wheel` et lui permet d'utiliser `sudo`).
- Définissez un mot de passe. Cliquez sur **Terminé**.

![Écran Création d'utilisateur d'Anaconda — faire de cet utilisateur un administrateur](../images/fr/09-anaconda-user.jpg)

### 5.7 Lancer l'installation + redémarrer

De retour sur le Résumé de l'installation, cliquez sur **Commencer l'installation**.

L'installeur télécharge et écrit les paquets — cela prend 5 à 15 minutes selon votre réseau. Une fois terminé, cliquez sur **Redémarrer le système**.

**Retirez la clé USB** pendant que la machine redémarre, pour qu'elle ne redémarre pas sur l'installeur.

Après le redémarrage, la machine affiche une invite de connexion. Connectez-vous avec le compte **utilisateur** que vous avez créé (pas root).

## 6. Noter l'adresse IP

Dans le terminal :

```bash
ip addr show
```

Cherchez une ligne du type `inet 192.168.1.104/24` sous votre interface Ethernet (p. ex. `enp5s0`). Notez cette adresse — vous vous y connecterez en SSH ensuite.

Assurez-vous ensuite que SSH tourne sur le PC audio. Pendant que vous avez encore une session locale sur le PC audio, lancez :

```bash
sudo dnf install -y openssh-server
sudo systemctl enable --now sshd
```
Vous pouvez maintenant débrancher l'écran, le clavier et la souris du PC audio. Passez à votre ordinateur principal.

---

# Partie B — depuis votre canapé

Tout ce qui suit se fait en SSH depuis votre ordinateur principal.

## 7. Se connecter en SSH

Depuis votre **ordinateur principal** (Terminal sur Mac/Linux, PowerShell sur Windows 10+) :

```bash
ssh dommusic@192.168.1.104
```

Remplacez `dommusic` par le nom d'utilisateur créé en [§5.6](#56-compte-utilisateur) et `192.168.1.104` par l'IP du [§6](#6-noter-ladresse-ip). La première fois, tapez `yes` pour accepter la clé d'hôte, puis saisissez le mot de passe.

Vous devriez voir une invite du type `[dommusic@audio-pc ~]$`. Vous êtes connecté.

## 8. Installer les prérequis

Une installation Fedora minimale ne contient presque rien. Mettez le système à jour et installez les quelques outils dont l'assistant dépend :

```bash
sudo dnf -y update
sudo dnf -y install git curl mokutil grubby dnf-plugins-core tar
```

- `git` est nécessaire pour cloner le dépôt de l'assistant (et DRUP, slim2Diretta).
- Les autres sont utilisés par l'assistant lui-même ; si vous en oubliez, `00-preflight` les installera comme filet de sécurité.

## 9. Télécharger le SDK Diretta

Le SDK Diretta Host est requis pour compiler DRUP et slim2Diretta. Sa licence n'autorise qu'un usage personnel : c'est donc **vous** qui devez en accepter les conditions ; l'assistant ne le fait jamais à votre place.

> **Raccourci — sautez les §9 et §10.** Si vous choisissez l'option **navigateur web** au §11, la page Setup contient une carte *Diretta Host SDK* qui télécharge et décompresse le SDK directement sur le PC audio, après que vous avez coché la case d'acceptation des conditions de Diretta. Pas de `scp`, pas de `tar`. La même carte affiche **Update available** quand Diretta publie un SDK plus récent (voir [Interface web](web-ui.md)). Poursuivez ci-dessous seulement si vous préférez passer par le terminal.

Sur votre **ordinateur principal** (pas le PC audio) :

1. Ouvrez https://www.diretta.link/hostsdk.html dans votre navigateur.
2. Téléchargez la dernière archive **DirettaHostSDK**. Le nom de fichier ressemble à `DirettaHostSDK_149_8.tar.zst`.

Conservez le fichier dans un dossier facile à retrouver — vous le copierez sur le PC audio ensuite.

## 10. Transférer le SDK

Depuis votre **ordinateur principal** (ouvrez une nouvelle fenêtre Terminal/PowerShell — gardez votre session SSH ouverte dans l'autre) :

```bash
scp ~/Downloads/DirettaHostSDK_149_8.tar.zst dommusic@192.168.1.104:~/
```

Adaptez le chemin, le nom d'utilisateur et l'IP à votre système. Le fichier est copié dans le dossier personnel de l'utilisateur sur le PC audio.

Puis, de retour dans la **session SSH** sur le PC audio :

```bash
cd ~
tar --zstd -xf DirettaHostSDK_149_8.tar.zst
ls -d DirettaHostSDK_*
```

Vous devriez voir un dossier nommé `DirettaHostSDK_149` (ou similaire) dans votre dossier personnel. L'assistant le détecte automatiquement à partir de là. Si plusieurs SDK sont présents, il compile avec le **plus récent selon son numéro de version** (le nouveau nommage `DirettaHostSDK_0_160_4` est correctement classé au-dessus de l'ancien `DirettaHostSDK_149`).

## 11. Cloner l'assistant et le lancer

Toujours dans la session SSH :

```bash
cd ~
git clone https://github.com/cometdom/fedora-audiophile-setup.git
cd fedora-audiophile-setup
sudo ./setup.sh
```

Au premier lancement, l'assistant demande d'abord **Language / Langue** (English ou Français — choisissez 2 pour le français ; toutes les questions suivantes, en terminal comme dans la page web, sont alors en français). Il demande ensuite **comment vous voulez exécuter l'installation** :

```
  1) In a web browser  (from another device on your network — recommended if you are new to this)
  2) In this terminal
```

- **1 — navigateur web :** l'assistant affiche une adresse du type `http://192.168.1.104:8090/`. Ouvrez-la depuis votre ordinateur ou téléphone sur le même réseau : pas de mot de passe, plus besoin de SSH. La page pose les mêmes questions qu'au §13 (sous forme de boutons Oui/Non), propose le téléchargement du SDK Diretta (§9), l'installation optionnelle de Tune Server, et dispose de boutons **Reboot** / **Shut down**. Quand vous avez terminé, la page se désactive d'elle-même. Voir [Interface web](web-ui.md). Dans ce mode, les §12–§13 ci-dessous correspondent à ce que la page vous montre.
- **2 — terminal :** poursuivez avec le §12. (`sudo ./setup.sh --cli` évite la question.)

En mode terminal, un menu numéroté apparaît.

## 12. Parcourir le menu de l'assistant

```
What do you want to do?

   1) Full install              all modules in order (recommended)
   2) 00 preflight            — verify hard pre-conditions...
   3) 01 kernel-rt            — install the PREEMPT_RT kernel...
   ...
  15) 13 ram-mode             — RAM-mode: full-root-in-RAM via overlayfs or systemd.volatile
  16) 14 install-tune-server  — Tune Server (free edition, Diretta build)
  17) 15 web-ui               — optional Updates page
  18) 99 finalize             — sanity-check + offer reboot
  19) Exit

Choose [1]:
```

Appuyez simplement sur **Entrée** (ou tapez `1`). L'assistant exécute tous les modules dans l'ordre. Des questions vous seront posées en chemin — la section suivante explique chacune d'elles.

> **Lire le menu.** Chaque ligne de module affiche deux numéros : le **`2)`, `3)`, …** en tête est le choix de menu (ce que vous tapez), et les deux chiffres juste après — **`00`, `01`, …, `99`** — sont le numéro du module, qui correspond à `modules/NN-name.sh` et aux références utilisées dans le §13 ci-dessous et ailleurs dans la doc. Les deux diffèrent parce que le menu contient des entrées supplémentaires (Full install, Exit) qui ne sont pas des modules. Quand le guide parle de « module 06 », cherchez le `06` sur la ligne, pas le choix `6`.

> Si vous devez relancer un seul module (p. ex. vous avez sauté DRUP la première fois), vous pouvez soit choisir son numéro dans ce menu, soit utiliser le raccourci : `sudo ./setup.sh --only kernel-rt`.

## 13. Répondre aux questions des modules

Pour chaque question, la **valeur par défaut** (entre crochets, du type `[Y/n]` ou `[y/N]`) est ce qui se produit si vous appuyez juste sur Entrée. La lettre en majuscule est le défaut.

| Module | Question | Réponse recommandée |
|---|---|---|
| 02 system-tuning | `Use the -nosmt tuner variant?` | **N** (Entrée) — gardez l'Hyper-Threading activé ; le système épingle quand même correctement les threads audio. |
| 03 network-stack | `Set up stable names by MAC?` | **Y** (Entrée) — renomme vos cartes réseau en `eth-lan` et `eth-diretta` à partir de leur adresse MAC. Met l'hôte à l'abri de tout changement matériel qui décalerait l'énumération PCI (remplacement de carte, ajout d'une carte PCIe, insertion/retrait d'une carte graphique sur un host sans GPU intégré). Si vous refusez, le wizard garde les noms `enpXsY` assignés par le noyau et tout changement matériel ultérieur peut nécessiter des édits manuels. Effectif au prochain démarrage. |
| 03 network-stack | `Use these roles?` (LAN/Diretta auto-détectés) | **Y** (Entrée) si le mapping affiché est correct. Le wizard pré-sélectionne LAN = carte avec route par défaut, Diretta = l'autre (quand vous avez exactement deux cartes Ethernet). Répondez **N** pour choisir les rôles manuellement dans un menu. |
| 03 network-stack | `K) Keep NetworkManager / S) Switch to systemd-networkd / N) Skip` | **K** (Entrée) — garder NetworkManager est plus sûr pour une première installation. |
| 04 tmpfs-disk | `Mount /var/log and /var/tmp as tmpfs?` | **Y** (Entrée) — zéro écriture disque pendant la lecture. |
| 05 services-cleanup | `Disable firewalld?` | **Y** (Entrée) — hôte audio dédié sur un LAN de confiance. |
| 05 services-cleanup | `Disable SELinux?` | **Y** (Entrée) — aucun surcoût. |
| 06 cpu-states | `Cap the CPU max frequency? (opt-in)` | **N** (Entrée) pour la première installation. Si vous voulez tester le réglage audiophile (fréquence max abaissée → moins de bruit électrique perçu sur la sortie analogique du DAC, subjectif), répondez **Y** et un pourcentage (50 est un bon point de départ ; essayez 75/100 ensuite). Vous pouvez ré-ajuster sans relancer le wizard : éditez `/etc/default/audiophile-cpu-states` puis `sudo systemctl restart audiophile-cpu-states.service`. |
| 10 install-drup | `Install DirettaRendererUPnP?` | **Y** si vous voulez UPnP / Audirvana / Roon / mConnect. Sinon **n**. |
| 10 install-drup | Choix de la carte réseau | Choisissez la carte reliée à votre cible Diretta. L'autre (celle qui a une IP) est votre côté LAN. |
| 10 install-drup | `Build DRUP with Clang + LTO?` | **Y** (Entrée) — meilleure qualité audio, compilation un peu plus longue. |
| 10 install-drup | Question `Configure firewall?` propre à DRUP | **N** — vous avez désactivé firewalld à l'étape 05. Répondre Y ici interromprait le script. |
| 09 diretta-network | `MTU for the Diretta NIC` (demandé **une seule fois** par le wizard — DRUP, slim2Diretta et Tune Server l'utilisent tous) | **2 = 9014** (jumbo, défaut) sur la plupart des cartes ; **3 = 16128** seulement avec une carte Realtek RTL8156 ET une cible qui le gère ; **1 = 1500** sinon. **4 = autre** permet de saisir n'importe quelle valeur de 1400 à 16128 (par exemple celle indiquée par le fabricant de votre cible Diretta). |
| 10 / 11 | Question MTU propre à `install.sh` de DRUP / slim2Diretta (plus tard) | Donnez la **même** réponse que ci-dessus (le wizard rappelle la valeur). C'est un doublon sans danger (basé sur nmcli) ; c'est le drop-in `.link` du wizard qui s'applique de façon fiable, y compris sous systemd-networkd. |
| 11 install-slim2diretta | `Install slim2Diretta?` | **Y** si vous diffusez depuis LMS / Lyrion Music Server. Sinon **n**. |
| 11 install-slim2diretta | `LMS server IP?` | Laissez vide pour l'auto-découverte, ou tapez l'IP du serveur LMS. |
| 12 install-slim2upnp | `Install slim2UPnP?` | **Y** si vous utilisez LMS et voulez la chaîne LMS → slim2UPnP → DRUP (installez DRUP aussi) ; c'est un player qui diffuse vers un renderer UPnP. Sinon **n**. |
| 12 install-slim2upnp | `Build from source with Clang + LTO?` | **N** (Entrée) — télécharge un binaire prêt à l'emploi (rapide). Répondez **Y** seulement si vous voulez un build depuis les sources. |
| 13 ram-mode | `Choice [e/d/p/N]:` | **N** (Entrée) pour une première installation — le mode RAM est une optimisation optionnelle à activer plus tard. Choisissez **E** pour l'activer : **V** (volatile) met uniquement `/var` en RAM (option la plus légère) ; **O** (overlayfs) charge toute la racine en RAM (les écritures n'existent qu'en RAM et sont perdues au redémarrage — pour rendre un changement permanent : Désactiver, redémarrer, modifier sur le disque, Réactiver). Le module affiche la marge mémoire disponible avant de demander ; il faut environ 256 Mio libres minimum. Juste après l'activation, le wizard enchaîne automatiquement sur les questions Persistent paths ci-dessous (ligne `P`) — ce n'est pas une passe séparée à déclencher soi-même. |
| 13 ram-mode | `Choice [e/d/p/N]:` → **P** (Persistent paths) | Optionnel, indépendant de E/D — à ignorer pour une première installation. Fait un bind-mount des données mutables d'une appli installée (Lyrion Music Server, Tune Server — pour Tune, c'est son dossier de données `/var/lib/tune`, où se trouvent la base, les tags et les réglages ; Tune OS garde `/opt/tune`) depuis `/home` vers le chemin qu'elle attend, pour qu'elles survivent aux redémarrages en mode RAM alors que `/var` (ou toute la racine `/` en overlay) ne le fait normalement pas. Le wizard détecte automatiquement les applis installées et propose chacune avec sa propre question Oui/Non ; permet aussi une paire de chemins personnalisée pour toute autre appli. À revisiter une fois LMS ou Tune installé et le mode RAM activé. |
| 14 install-tune-server | `Install Tune Server (free edition; premium options are unlocked inside Tune)?` | **N** (Entrée) sauf si vous voulez Tune Server sur ce PC. Si **Y** : gardez la version Diretta (**Y**) pour jouer vers une cible Diretta ; laissez la version vide pour la dernière ; le dossier de musique peut aussi être réglé plus tard dans Tune. Vient ensuite **`Is your music on a NAS / network share (SMB)?`** — **Y** si votre musique est sur un NAS : indiquez son nom ou son IP, l'utilisateur et le mot de passe, choisissez le partage dans la liste affichée, et l'assistant le monte pour vous sur `/mnt/music` (ajoutez ce dossier dans Tune → Réglages). Le module lance l'installateur officiel de Tune et n'a **pas** besoin du SDK Diretta. |
| 15 web-ui | `Install the optional web UI to check/apply updates from a browser?` | **N** (Entrée), ou **Y** si vous voulez une page Updates (DRUP / slim2Diretta / ce dépôt, avec un bouton **Rebuild** après une mise à jour du SDK). Elle est protégée par un jeton affiché à la fin. |
| 99 finalize | `Reboot now?` | **N** (Entrée) au premier passage — vérifions ce qui est installé avant de redémarrer. |

L'étape de loin la plus longue est **10 install-drup** : elle compile FFmpeg depuis les sources. Comptez ~30 minutes pendant lesquelles l'écran défile avec beaucoup de coches vertes. C'est normal.

## 14. Redémarrer

Une fois l'assistant terminé et après avoir parcouru le récapitulatif `[OK] / [--]` qu'affiche le module finalize, redémarrez :

```bash
sudo reboot
```

Attendez 1 à 2 minutes, puis reconnectez-vous en SSH (même commande qu'au [§7](#7-se-connecter-en-ssh)).

---

# Partie C — après le redémarrage

## 15. Vérifier que tout tourne

```bash
uname -r
```

La sortie doit contenir `rt`, par exemple `6.x.x-rt`. Cela confirme que le noyau temps réel est bien utilisé.

```bash
cat /proc/cmdline
```

Cherchez des mots comme `isolcpus`, `nohz_full`, `rcu_nocbs` — ce sont les options d'isolation CPU ajoutées à GRUB par le tuner DRUP.

```bash
systemctl status diretta-renderer
```

(ignorez ceci si vous n'avez pas installé DRUP) — vous devriez voir `Active: active (running)`. Idem pour `systemctl status slim2diretta` si vous l'avez installé.

```bash
ip link show
```

Repérez votre carte Diretta (celle choisie à l'étape 10) et confirmez que son MTU est `9014` (ou la valeur choisie).

```bash
# Si vous avez activé le mode RAM (module 13) :
findmnt -n -o FSTYPE /    # overlay (mode overlayfs) ou xfs (mode volatile ou désactivé)

# Si vous avez configuré un chemin persistant (module 13, choix P) :
findmnt /var/lib/lyrionmusicserver   # ou la cible que vous avez configurée — doit pointer vers votre source /home, pas vers tmpfs
```

En cas de problème, voir le [§17 Dépannage](#17-dépannage) ci-dessous.

## 16. Premier test d'écoute

### Si vous avez installé DirettaRendererUPnP

Sur votre téléphone, tablette ou ordinateur (même réseau), utilisez un point de contrôle UPnP :

- **Audirvana** (Mac / Windows / Linux)
- **JPlay** (iOS)
- **mConnect** (iOS / Android)
- **BubbleUPnP** (Android)
- **Tune Server** (Mac / Windows / Linux)

Cherchez un appareil nommé **Diretta Renderer** (ou ce que vous avez défini comme `NAME` dans `/etc/default/diretta-renderer`). Choisissez un morceau et lancez la lecture.

### Si vous avez installé slim2Diretta

Dans la page d'administration de votre serveur LMS / Lyrion Music Server, le PC audio apparaît comme un nouveau lecteur nommé `slim2diretta` (ou le nom choisi). Choisissez-le comme cible de lecture.
slim2Diretta fonctionne aussi avec Roon, en activant le mode Squeezebox dans Roon.

Le premier son devrait atteindre votre cible Diretta / DAC en moins d'une seconde.

## 17. Dépannage

### « Impossible de se connecter en SSH après le redémarrage »

- Attendez 2 à 3 minutes — le premier démarrage sur le nouveau noyau est plus lent que d'habitude.
- Essayez de pinguer le nom d'hôte : `ping audio-pc.local` (ou le nom d'hôte que vous avez défini).
- Si vous avez plusieurs cartes réseau, l'IP côté LAN a pu changer ; vérifiez la page d'admin de votre box.

### « Le service DRUP ne tourne pas »

```bash
sudo systemctl status diretta-renderer
sudo journalctl -u diretta-renderer -n 50
```

Les causes les plus fréquentes :
- **`INTERFACE` incorrect dans `/etc/default/diretta-renderer`** — ce doit être la carte côté LAN (côté points de contrôle), pas la carte Diretta.
- **Aucune cible Diretta trouvée** — vérifiez que la cible est allumée et sur le même réseau que votre carte Diretta.

Modifiez la configuration :

```bash
sudo nano /etc/default/diretta-renderer
sudo systemctl restart diretta-renderer
```

### « L'adaptateur USB-Ethernet n'est pas détecté »

```bash
lsusb
dmesg | tail -30
ip link
```

Si l'adaptateur est dans `lsusb` mais pas dans `ip link`, il vous faut peut-être un pilote — voir le script `usb-ethernet_driver_install.sh` dans le dépôt DRUP, sous `~/DirettaRendererUPnP/`.

### « Le MTU n'a pas tenu »

Le wizard fixe le MTU Diretta via un drop-in `.link` systemd-udevd, qui fonctionne **aussi bien** sous NetworkManager que sous systemd-networkd. Vérifiez-le ainsi que la valeur effective :

```bash
cat /etc/systemd/network/50-audiophile-diretta-*.link   # doit montrer MTUBytes=
ip link show <votre-iface>                               # mtu <valeur> après un redémarrage
```

Si le fichier manque ou est incorrect, relancez le module d'installation (il proposera de reconfigurer) :

```bash
sudo ./setup.sh --only install-drup        # ou : --only install-slim2diretta
```

Pour forcer à la main, éditez `MTUBytes=` dans ce fichier `.link` et redémarrez (la valeur est appliquée par udevd au coldplug). Sous NetworkManager, vous pouvez aussi la fixer à chaud pour la session courante :

```bash
sudo nmcli connection modify "diretta-<votre-iface>" 802-3-ethernet.mtu 9014
sudo nmcli connection up "diretta-<votre-iface>"
```

### « L'assistant s'est interrompu en cours de route »

Relancez-le. Chaque module est idempotent — les changements déjà appliqués sont détectés et sautés. Pour ne relancer qu'un seul module :

```bash
sudo ./setup.sh --only <nom-du-module>
```

Par exemple : `sudo ./setup.sh --only install-drup`.

---

# Référence rapide (TL;DR)

Pour quand vous voudrez tout refaire de mémoire :

```bash
# === Partie A : à la machine ===
# (Installer Fedora 43, 44 ou 45 Server netinst, installation minimale — voir §5.)

# === Partie B : SSH depuis votre ordinateur principal ===

# Sur le PC audio, après le premier démarrage, installer ssh et noter l'IP :
sudo dnf install -y openssh-server
sudo systemctl enable --now sshd
ip addr show

# Depuis votre ordinateur principal :
ssh dommusic@<ip-du-pc-audio>

# Dans la session SSH :
sudo dnf -y update
sudo dnf -y install git curl mokutil grubby dnf-plugins-core

# Télécharger le SDK Diretta depuis https://www.diretta.link/hostsdk.html
# Le transférer depuis votre ordinateur principal :
#   scp DirettaHostSDK_*.tar.zst dommusic@<ip-du-pc-audio>:~/

# De retour dans la session SSH :
cd ~
tar --zstd -xf DirettaHostSDK_*.tar.zst
git clone https://github.com/cometdom/fedora-audiophile-setup.git
cd fedora-audiophile-setup
sudo ./setup.sh
# Choisir l'option 1 (Full install). Répondre aux questions comme au §13.

# === Partie C : après le redémarrage ===
sudo reboot
# Attendre, se reconnecter en SSH, puis vérifier :
uname -r                          # doit contenir 'rt'
cat /proc/cmdline                 # doit contenir isolcpus / nohz_full
systemctl status diretta-renderer # si DRUP installé
systemctl status slim2diretta     # si slim2Diretta installé
```

Bonne écoute.
