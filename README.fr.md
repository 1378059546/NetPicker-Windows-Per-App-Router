# NetPicker — Routage fractionné par application Windows et blocage réseau (WFP)

[简体中文](README.md) | [English](README.en.md) | [日本語](README.ja.md) | [Deutsch](README.de.md) | **Français** | [Español](README.es.md) | [Italiano](README.it.md) | [한국어](README.ko.md)

Un outil Windows de routage fractionné par application et de coupure Internet reposant sur un **pilote noyau WFP (Windows Filtering Platform)** : il associe différentes applications à une carte réseau sortante spécifique, tandis que les règles sont appliquées dans le noyau. Si la carte réseau cible est indisponible, l’application est **bloquée par défaut (fail-closed)** et ne bascule jamais vers la route par défaut. L’interface graphique est développée avec PySide6 + Qt Quick (thème sombre `FluentWinUI3`). C’est une alternative open source à ForceBindIP.

> Il s’agit d’une **version signée avec un certificat de test** : le pilote n’est ni signé officiellement ni certifié WHQL par Microsoft, et il est destiné uniquement à des machines de test personnelles ou internes. Le démarrage sécurisé (Secure Boot) doit être désactivé et la signature de test de Windows activée avant l’installation. Voir [Sécurité et limites connues](#sécurité-et-limites-connues).

## Sommaire

- [Fonctionnalités](#fonctionnalités)
- [Captures d’écran](#captures-décran)
- [Démarrage rapide](#démarrage-rapide)
- [Guide d’utilisation](#guide-dutilisation)
- [Configuration de l’environnement et exécution depuis les sources](#configuration-de-lenvironnement-et-exécution-depuis-les-sources)
- [Compilation et packaging](#compilation-et-packaging)
- [Arborescence du dépôt](#arborescence-du-dépôt)
- [FAQ](#faq)
- [Sécurité et limites connues](#sécurité-et-limites-connues)
- [Documents associés](#documents-associés)
- [Licence](#licence)

## Fonctionnalités

- **Routage fractionné par application au niveau du noyau** : `ALE_BIND_REDIRECT` + `ALE_CONNECT_REDIRECT` de WFP + blocage via `ALE_AUTH_CONNECT` + protection des flux sortants. Aucun proxy, relais en boucle locale ni moniteur résident n’est nécessaire. La réécriture des liaisons UDP (bind) et celle des connexions TCP (connect) s’effectuent toutes deux dans le noyau. Les règles de chemin comparent le chemin canonique complet de l’exécutable ; un exécutable de même nom situé dans un autre dossier n’est donc pas affecté.
- **Coupure d’applications au niveau du noyau** : des règles strictes à cible nulle combinées à `FwpsFlowAbort0` bloquent les nouvelles connexions et interrompent immédiatement les flux TCP/UDP établis.
- **Sécurité intégrée par conception (fail-closed)** : lorsque la carte réseau cible est désactivée ou hors service, qu’une famille d’adresses est absente ou que l’adresse locale d’un nouveau flux ne correspond pas à la cible, seule l’application liée est bloquée. Le trafic ne fuit jamais vers la route par défaut ; les applications non liées ne sont pas affectées.
- **Regroupement automatique des processus associés** : lors de la liaison ou du blocage d’une application principale, toute la racine d’installation du produit est analysée récursivement à la recherche de programmes de mise à jour, d’assistants, de services et de processus enfants (aucune limite à 8 ; seule reste la limite du budget de 512 règles ; les binaires système sous %SystemRoot% ne sont jamais ajoutés automatiquement) ; les processus associés apparus ultérieurement sont complétés automatiquement en cours d’exécution. Les lignes sont repliées par défaut sous forme de pastille « N associés » (`N related`) et peuvent être développées ; les changements de mode, les nouvelles liaisons et les suppressions s’appliquent à tout le groupe, et chaque ligne associée peut toujours être gérée séparément.
- **Sélecteur d’applications** : le panneau de gauche répertorie les applications installées (résolues à partir des raccourcis du menu Démarrer et du Bureau) fusionnées avec les applications en cours d’exécution, avec recherche et filtres Toutes / En cours / Installées, ainsi que des cases à cocher pour la sélection multiple. Le panneau de droite affiche la sélection courante. Une boîte de dialogue de fichiers Windows native permet d’ajouter tout fichier `.exe` ou `.lnk`.
- **Liste fractionnée par carte réseau** : la liste de routage fractionné n’affiche que les applications liées à la carte réseau cible actuellement sélectionnée. Les applications liées à d’autres cartes sont masquées, avec un compteur visible ; changer de carte cible ne relie pas à nouveau les applications existantes.
- **Interface multilingue** : basculez immédiatement entre le chinois simplifié, l’anglais, le japonais, l’allemand, le français, l’espagnol, l’italien et le coréen dans Paramètres → Langue ; le choix est enregistré dans `settings.json` et persiste entre les redémarrages.
- **Surveillance en direct** : débits montants et descendants par application (TCP ESTATS avec privilèges administrateur), débit en temps réel de la carte réseau et graphique sur 60 secondes, trafic cumulé par carte (réinitialisable et conservé entre les redémarrages), et liste des connexions actives.
- **Zone de notification et démarrage automatique** : instance unique, règles persistantes chargées automatiquement au démarrage ; la sortie libère les règles du pilote mais conserve la configuration enregistrée ; réduction optionnelle dans la zone de notification à la fermeture et tâche planifiée de démarrage à l’ouverture de session avec privilèges élevés.
- **Budget de règles** : le routage fractionné et le blocage partagent au maximum 512 règles noyau (les assistants associés consomment également des emplacements de règles).

## Captures d’écran

![Routage fractionné](docs/images/en/screenshot-split.png)

*Routage fractionné : seules les applications liées à la carte réseau cible sélectionnée sont répertoriées ; le bouton « Ajouter une application » se trouve dans l’en-tête de la carte de liste ; les assistants associés sont repliés sous « N associés ».*

![Sélecteur d’applications](docs/images/en/screenshot-picker.png)

*Sélecteur d’applications : recherchez, filtrez et sélectionnez plusieurs applications locales à gauche, vérifiez les applications sélectionnées à droite ou ouvrez le sélecteur de fichiers natif.*

![Blocage d’applications](docs/images/en/screenshot-block.png)

*Blocage d’applications : faites glisser les applications en cours d’exécution vers la droite, ou utilisez « Sélectionner une application » / « Sélection manuelle » pour ajouter des programmes.*

## Démarrage rapide

### Configuration système requise

- Windows 10 22H2 / Windows 11 (64 bits ; vérifié sur une machine virtuelle Windows 10 22H2 et un hôte Windows 11)
- Compte administrateur
- **Démarrage sécurisé (Secure Boot) désactivé** (requis par le pilote signé avec un certificat de test)
- **Signature de test Windows activée** (gérée par le programme d’installation ; redémarrage requis)
- Si BitLocker ou le chiffrement de l’appareil est activé, sauvegardez d’abord la clé de récupération ou suspendez la protection
- Les utilisateurs finaux n’ont besoin que de `NetPicker.exe` depuis le paquet ; aucune installation de Python ni d’un environnement d’exécution n’est nécessaire

### Installer la version de test

1. Procurez-vous le paquet de test (par exemple `NetPicker-friend-test.zip`) et **extrayez le dossier entier** dans un emplacement fixe (par exemple `D:\NetPicker`). Ne copiez pas uniquement `NetPicker.exe`. Le paquet contient `NetPicker.exe`, `tools\rulectl\wfp_setup.exe`, `build\poc0\NetPickerWfp.sys`, `NetPickerWfp.inf`, le certificat de test ainsi que les scripts d’installation et de désinstallation.
2. Double-cliquez sur `1-*.cmd` (le script d’installation de la version de test) et acceptez l’invite UAC. Le script va :
   - vérifier que le démarrage sécurisé est désactivé (et vous demander de le désactiver dans le BIOS/UEFI si ce n’est pas le cas) ;
   - importer le certificat de test dans les magasins de l’ordinateur local `Trusted Root Certification Authorities` et `Trusted Publishers` ;
   - exécuter `bcdedit /set testsigning on` et vous demander de redémarrer maintenant ou plus tard ;
   - après le redémarrage, exécuter à nouveau `1-*.cmd` : il enregistre et démarre le service de pilote noyau `NetPickerWfpPoc0` et le service de filtrage `NetPickerWfpAgent`, puis lance `NetPicker.exe`.
3. Le filigrane « Mode test » (Test Mode) dans l’angle inférieur droit du bureau est normal. Ne réactivez pas le démarrage sécurisé après l’installation, sinon le pilote ne pourra pas se charger.
4. NetPicker demande automatiquement les privilèges administrateur. Une seule instance peut fonctionner à la fois ; un nouveau lancement active la fenêtre existante.

### Désinstallation et restauration

Double-cliquez sur `2-*.cmd` (le script de désinstallation/restauration) et suivez les invites pour fermer NetPicker, supprimer les services de pilote et de filtrage ainsi que le certificat de test, puis désactiver la signature de test (un redémarrage est généralement nécessaire). Réactivez ensuite le démarrage sécurisé dans le BIOS/UEFI si vous le souhaitez.

### Vérifier manuellement le pilote et les services (facultatif)

Pour mettre à jour uniquement `NetPicker.exe`, conservez les services et le pilote existants, quittez l’ancienne interface graphique, remplacez l’exécutable et relancez-le. Exécutez en tant qu’administrateur :

```powershell
sc.exe query NetPickerWfpPoc0
sc.exe query NetPickerWfpAgent
```

Pour recharger le pilote, arrêtez d’abord `NetPickerWfpAgent` puis `NetPickerWfpPoc0` (sinon `sc stop` renvoie l’erreur 1051), puis redémarrez-les ; le pilote supprime les contextes de flux suivis et désenregistre les callouts au déchargement, et `rulectl.py status` doit ensuite indiquer `bfeReady: 1`. Si le pilote et les services ne sont pas encore installés, suivez [Installer la version de test](#installer-la-version-de-test) ou consultez [`docs/wfp-poc0-build.md`](docs/wfp-poc0-build.md).

## Guide d’utilisation

### Routage fractionné

1. **Choisir la carte réseau cible** : utilisez la liste déroulante en haut de la carte « Carte réseau cible » à droite (USB, Ethernet, Wi-Fi, etc.). Le bouton d’actualisation réénumère les adaptateurs. En dessous figurent l’état de la carte, le débit en temps réel, un graphique sur 60 secondes et les totaux cumulés de téléchargement et de téléversement ; « Réinitialiser » remet à zéro les compteurs cumulés de toutes les cartes sans affecter les débits en direct, les connexions ni les règles.
2. **Ajouter des applications** :
   - Cliquez sur **Ajouter une application** à droite de l’en-tête de la carte de liste « Applications liées » (juste au-dessus de la liste) ;
   - Ou faites glisser des fichiers `.exe` / `.lnk` depuis l’Explorateur vers la zone de liste.
   - Dans le sélecteur, le panneau de gauche répertorie les applications locales : les applications installées proviennent des raccourcis du menu Démarrer et du Bureau et sont fusionnées avec les applications en cours d’exécution. Recherchez et filtrez via Toutes / En cours / Installées ; cliquez sur les lignes pour en sélectionner plusieurs. La zone « Applications sélectionnées » à droite permet de retirer des éléments avant de confirmer. La carte réseau cible actuelle est indiquée en haut.
   - Cliquez sur « Parcourir les fichiers… » pour ouvrir la boîte de dialogue de fichiers native de Windows et ajouter des applications absentes de la liste. Cliquez sur « Lier la sélection » pour les lier à la carte réseau cible actuelle et revenir à la page de routage fractionné. Les raccourcis `.lnk` sont résolus vers les chemins réels des fichiers `.exe`.
3. **Liste filtrée par carte réseau cible** : la liste « Applications liées » à gauche n’affiche que les applications liées à la carte réseau cible sélectionnée. Les applications liées à d’autres cartes sont masquées, et leur nombre apparaît dans le sous-titre de la carte, la notification inférieure ou l’état vide. Changer de carte modifie uniquement la liste et ne relie jamais à nouveau les applications existantes.
4. **Mode Strict / Compat** : le bouton « Mode » de chaque ligne bascule la règle (l’appliquer à une application principale met à jour tout le groupe associé) :
   - **Strict (par défaut)** : réécrit à la fois les liaisons unicast génériques (wildcard) et explicites (recommandé pour TIM, QQ, les jeux et autres applications UDP qui se lient explicitement à une carte locale) ;
   - **Compat** : réécrit uniquement les liaisons génériques ; les liaisons explicites vers une adresse non cible sont bloquées par le comportement fail-closed et ne basculent jamais vers la carte par défaut.
   - Aucun des deux modes ne bascule vers la carte par défaut en cas d’échec.
5. **Regroupement automatique des processus associés** : la liaison d’une application principale analyse récursivement toute la racine d’installation du produit et ajoute les programmes de mise à jour, assistants, composants de gestionnaires de paquets, etc. comme règles associées ciblant la même carte réseau (aucune limite à 8 ; seule reste la limite du budget de 512 règles ; les binaires système sous `%SystemRoot%` sont exclus). Une vérification en arrière-plan détecte en continu les nouveaux assistants, processus enfants et services Windows et complète automatiquement les règles manquantes. La liste affiche par défaut les lignes principales, chacune munie d’une pastille « N associés » permettant de développer ou de replier le groupe (les lignes enfants portent un badge « Associé »). Relier à nouveau l’application ou changer de mode met à jour tout le groupe ; supprimer une application principale supprime le groupe, tandis que supprimer un enfant ne retire que celui-ci. Les assistants bloqués séparément restent bloqués. En cas de manque de place, l’application principale est prioritaire et une notification s’affiche.
6. **Données en direct et connexions** : chaque ligne de règle indique l’adresse cible, le protocole, l’état et les débits montant/descendant en direct ; la carte « Connexions en direct » ci-dessous répertorie les sockets actifs des applications liées et signale les processus/services non couverts ayant un trafic non loopback (rôle : application/service/assistant/descendant ; raison : binaire système / budget de règles). Les sockets des applications liées dont l’adresse IP locale diffère de la cible de la règle sont signalés comme anciens et peuvent être interrompus via « Interrompre les anciennes connexions » pour se reconnecter selon la règle actuelle. Les débits par application reposent sur TCP ESTATS avec privilèges administrateur (connexions TCP IPv4) ; les connexions UDP uniquement, IPv6 uniquement ou inactives peuvent afficher `0 B/s`. Les débits en direct au niveau de la carte proviennent des compteurs système.
7. **Prise en compte des règles** : les nouvelles règles de routage fractionné sont en mode Strict par défaut et sont appliquées immédiatement. Au lancement, l’application charge `rules.json` et pousse à nouveau les règles. Après l’ajout, la modification de la liaison ou le basculement d’une règle, les connexions existantes et les anciens sockets peuvent être interrompus via « Interrompre les anciennes connexions » dans la carte « Connexions en direct » (`FwpsFlowAbort0` du pilote plus repli `SetTcpEntry` pour TCP IPv4) ou entièrement fermés en redémarrant l’application pour se reconnecter selon la nouvelle règle ; d’ici là, ils ne fuitent jamais vers la route par défaut (la garde du noyau bloque les anciennes adresses sources en mode Strict).

### Blocage d’applications

- La liste « Applications locales » à gauche affiche les applications de bureau en cours d’exécution (avec recherche). Faites glisser une application vers la carte « Applications bloquées » à droite pour couper immédiatement tout son accès réseau. Vous pouvez aussi cliquer sur **Sélectionner une application** dans la barre supérieure ou sur **Sélection manuelle** à gauche pour ouvrir la boîte de dialogue de fichiers native de Windows et ajouter des fichiers `.exe`/`.lnk`, ou déposer des fichiers externes sur la carte de droite.
- Le noyau utilise des règles strictes à cible nulle + `FwpsFlowAbort0` : les connexions TCP/UDP établies sont interrompues et les nouvelles connexions sont bloquées au niveau de `ALE_AUTH_CONNECT`.
- Le blocage analyse aussi récursivement toute la racine d’installation du produit (aucune limite à 8 ; limité par le budget restant de 512 règles ; les binaires système sous `%SystemRoot%` sont exclus). Les lignes associées sont repliées par défaut sous forme de pastille « N associés ». Ramener l’application principale dans la liste ou cliquer sur « Restaurer » restaure tout le groupe ; restaurer un enfant ne restaure que celui-ci. « Tout restaurer » vide la liste des applications bloquées.
- La liste des applications bloquées est stockée dans `C:\ProgramData\NetPicker\blocked_apps.json` et fusionnée avec les règles de routage fractionné avant d’être envoyée au pilote (une règle stricte à cible nulle par application bloquée ; au maximum 512 règles partagées avec le routage fractionné ; en cas de manque de place, l’application principale est conservée et les assistants omis sont signalés).
- **Le blocage est prioritaire sur le routage fractionné** : si une application correspond à la fois à une règle de routage fractionné et à une règle de blocage, la règle de blocage s’applique. Après le déblocage, sa règle de routage fractionné redevient active automatiquement si elle existe toujours.
- **Remarque** : les assistants regroupés peuvent inclure des composants partagés par d’autres logiciels (par exemple `WindowsPackageManagerServer.exe`, `winget.exe`). Leur blocage affecte les autres processus appelants locaux du même exécutable ; développez la pastille « N associés » de la ligne principale et restaurez cet enfant individuellement s’il n’est pas nécessaire.

### Paramètres et zone de notification

- **Démarrer avec Windows** : crée la tâche planifiée d’ouverture de session élevée `NetPickerAutostart`, qui démarre réduite dans la zone de notification (`--minimized`). La décocher supprime la tâche.
- **Réduire dans la zone de notification à la fermeture** : lorsqu’elle est cochée, fermer la fenêtre la masque simplement dans la zone de notification et les règles restent actives. Un clic gauche ou un double-clic sur l’icône de la zone de notification affiche la fenêtre principale ; un clic droit propose « Afficher la fenêtre principale » ou « Quitter et libérer les règles ».
- Lorsqu’elle est décochée, la fermeture demande une confirmation puis quitte. La sortie (ou « Quitter et libérer les règles » dans la zone de notification) efface les règles du pilote et le bloc de règles persistant, mais conserve `rules.json` / `blocked_apps.json`, qui sont rechargés automatiquement au lancement suivant.
- **Langue** : choisissez le chinois simplifié, l’anglais, le japonais, l’allemand, le français, l’espagnol, l’italien ou le coréen dans la liste déroulante « Langue » de la page Paramètres ; l’interface se met à jour immédiatement et le choix est enregistré automatiquement pour les lancements futurs.
- La page Paramètres affiche l’état du moteur noyau, la version du pilote, le nombre de règles, les compteurs de réécriture et de blocage, ainsi que l’état du démarrage automatique et de la zone de notification.

### Données et fichiers d’état

| Chemin | Rôle |
| --- | --- |
| `C:\ProgramData\NetPicker\rules.json` | Règles de routage fractionné (adresse de la carte réseau cible, mode, informations sur le groupe associé) |
| `C:\ProgramData\NetPicker\blocked_apps.json` | Liste des applications bloquées (avec les groupes associés) |
| `C:\ProgramData\NetPicker\settings.json` | Préférences telles que le démarrage automatique, la réduction dans la zone de notification et la langue de l’interface |
| `C:\ProgramData\NetPicker\traffic_stats.json` | Octets cumulés de téléchargement et de téléversement par carte réseau (conservés entre les redémarrages, réinitialisables dans l’interface) |
| `C:\ProgramData\NetPicker\icons\` | Icônes d’applications en cache |
| `HKLM\SOFTWARE\NetPicker\RuleSetV1` | Bloc de règles persistant rejoué par `NetPickerWfpAgent` après un redémarrage ou un redémarrage de BFE |

Pour sauvegarder ou migrer, copiez les quatre premiers fichiers JSON. Le nombre total de règles est limité à 512 (partagées entre le routage fractionné et le blocage).

## Configuration de l’environnement et exécution depuis les sources

### Prérequis de développement

| Composant | Version / remarques |
| --- | --- |
| Système d’exploitation | Windows 10/11 x64 (privilèges administrateur) |
| Python | 3.12 x64 (vérifié avec 3.12.3) |
| Environnement graphique | PySide6 6.12.1 (Qt Quick / FluentWinUI3), shiboken6 6.12.1 |
| Système / COM | psutil (vérifié 7.2.2, >=5.9), pywin32 (vérifié 312, >=306) |
| Packaging (facultatif) | PyInstaller (vérifié 6.22.3) |
| Compilation du pilote (facultatif) | Visual Studio 2019/2022 Build Tools + Windows 10 SDK/WDK, outils de signature de test |

L’interface graphique est une application PySide6 autonome ; les utilisateurs finaux n’ont besoin que de `NetPicker.exe` depuis le paquet et n’ont pas besoin d’installer Python.

### Cloner le dépôt et installer les dépendances

```powershell
git clone https://github.com/1378059546/NetPicker-Windows-Per-App-Router.git
cd NetPicker-Windows-Per-App-Router
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -r requirements.txt
```

Dépendance de compilation facultative :

```powershell
pip install pyinstaller
```

> Si vous accédez à GitHub/PyPI via un proxy, configurez d’abord `HTTP_PROXY` / `HTTPS_PROXY` ou un miroir pip.

### Exécuter l’interface graphique depuis les sources

Assurez-vous que le pilote et le service de filtrage sont installés et en cours d’exécution (voir [Démarrage rapide](#démarrage-rapide) et [Notes de compilation WFP](docs/wfp-poc0-build.md)), puis exécutez depuis la racine du dépôt :

```powershell
python netpicker_main.py
```

- Lancé sans élévation, le programme demande les privilèges administrateur et se relance lui-même (UAC). Un mutex d’instance unique `Global\NetPickerGuiSingleton_v1` active la fenêtre existante en cas de lancement en double.
- Au démarrage, il charge les règles depuis `C:\ProgramData\NetPicker` et les transmet au pilote. Utilisez `--minimized` pour démarrer en mode masqué dans la zone de notification.
- **Mode démo** : ne lit ni n’écrit les règles réelles et ne touche pas au pilote WFP, ce qui facilite le débogage de l’interface et les captures d’écran :

```powershell
python netpicker_main.py --demo
python netpicker_main.py --demo --page 0 --screenshot build\split.png
```

`--page 0|1|2` sélectionne Routage fractionné / Blocage / Paramètres.

### Vérifier l’état du pilote et des règles

```powershell
python .\tools\rulectl\rulectl.py status
python .\tools\rulectl\rulectl.py version
python .\tools\rulectl\rulectl.py list-rules
```

`status` doit normalement renvoyer `driverVersion: 2`, `bfeReady: 1`, `rulesLoaded: 1` (lorsque des règles sont chargées) ; `packetsRewritten` / `packetsBlocked` augmentent avec le trafic.

### Compilation du pilote, installation et service de filtrage (avancé)

- `scripts\build-poc0.ps1` compile `driver\driver.c` et `driver\callout.c` avec MSVC `cl.exe` / `link.exe`, produit un pilote `build\poc0\NetPickerWfp.sys` signé avec un certificat de test et copie `NetPickerWfp.inf`. Le script code en dur les chemins de VS2019 Build Tools (MSVC 14.29) et Windows Kits 10.0.19041.0 ; adaptez-les à votre installation ou ouvrez `driver\NetPickerWfp.vcxproj` avec Visual Studio + WDK.
- Voir [`docs/wfp-poc0-build.md`](docs/wfp-poc0-build.md) pour les étapes complètes et les mises en garde. Commandes courantes exécutées avec élévation :

```powershell
# Enable test signing (Secure Boot must be off; takes effect after reboot)
bcdedit /set testsigning on

# Register and start the kernel driver service
sc.exe create NetPickerWfpPoc0 type= kernel start= auto binPath= C:\NetPicker\build\poc0\NetPickerWfp.sys
sc.exe start NetPickerWfpPoc0

# Install and start the user-mode filter service (NetPickerWfpAgent, replays rules)
C:\NetPicker\tools\rulectl\wfp_setup.exe install-service
```

- Après avoir modifié les couches et fonctions de rappel WFP dans `callout.c`, recompilez également `tools\rulectl\wfp_setup.c` → `wfp_setup.exe` (commande de compilation dans `docs/wfp-poc0-build.md`).

## Compilation et packaging

`packaging/NetPicker.spec` regroupe l’interface QML, les icônes et l’environnement d’exécution QML PySide6 dans un unique `NetPicker.exe`. Depuis la racine du dépôt :

```powershell
pip install pyinstaller
pyinstaller --noconfirm --clean --distpath build\gui-dist --workpath build\gui-work packaging\NetPicker.spec
```

Le résultat est `build\gui-dist\NetPicker.exe`. Un paquet de distribution doit également inclure les fichiers du pilote et des services (voir [Installer la version de test](#installer-la-version-de-test)) ; copier uniquement l’exécutable ne permet pas d’installer le pilote noyau.

## Arborescence du dépôt

```text
NetPicker/
├─ netpicker_main.py         # Qt GUI entry, single instance, elevation, --demo/--screenshot
├─ netpicker_qt.py           # Qt Quick backend (properties/slots, sampling, tray, rule push)
├─ netpicker_core.py         # Rule/block persistence, merging, related scan, watchdog
├─ adapters.py / launcher.py # NIC enumeration and .lnk shortcut resolution
├─ qml/                      # Main.qml, pages/, components/ (AppPicker, NpCard, ...)
├─ driver/                   # WFP callout driver (driver.c/callout.c/.inf/.vcxproj)
├─ tools/rulectl/            # rulectl.py and wfp_setup.c/exe
├─ monitor/                  # TCP ESTATS statistics module
├─ scripts/                  # Driver build/install/uninstall scripts
├─ packaging/NetPicker.spec  # PyInstaller spec
├─ requirements.txt          # Python runtime dependencies
├─ docs/                     # WFP design docs, compatibility matrix, build notes
└─ assets/                   # App icon
```

## FAQ

**Q : Pourquoi le démarrage sécurisé doit-il être désactivé et la signature de test activée ?**

R : Le pilote est signé avec un certificat de test local, et non avec la signature officielle/WHQL de Microsoft. Avec le démarrage sécurisé activé, le pilote signé avec un certificat de test ne peut pas se charger. Le filigrane « Mode test » sur le bureau est normal. Une distribution publique nécessite un certificat de signature de code EV et une attestation/WHQL Microsoft.

**Q : Aucune fenêtre n’apparaît après le lancement, ou un nouveau lancement ne fait rien ?**

R : Vérifiez si une instance est déjà en cours d’exécution (l’instance unique active la fenêtre existante) et assurez-vous d’exécuter le programme en tant qu’administrateur. Le premier lancement prend quelques secondes pour charger le pilote et les règles. Les journaux se trouvent dans `%TEMP%\netpicker-qml.log` et `%TEMP%\netpicker-crash.log`.

**Q : Pourquoi une application que je viens d’ajouter n’apparaît-elle pas dans la liste de routage fractionné ?**

R : La liste n’affiche que les applications liées à la carte réseau cible actuellement sélectionnée. Passez à cette carte ou vérifiez le sous-titre ou la notification inférieure de la carte indiquant « N applications masquées sur d’autres cartes ».

**Q : Pourquoi les débits en direct des applications affichent-ils 0 B/s alors que l’application est en ligne ?**

R : Les débits par application dépendent de TCP ESTATS de Windows avec des privilèges administrateur et ne comptabilisent les variations d’octets que pour les connexions TCP IPv4. Les applications utilisant uniquement UDP ou IPv6, sans connexion TCP ou inactives affichent `0 B/s`. Les débits au niveau de la carte et les totaux cumulés proviennent des compteurs système et reflètent le trafic global. Si une application reste à 0 même après plusieurs règles, mettez-la à jour vers la dernière version (un bogue de troncature de l’échantillonnage a été corrigé).

**Q : Pourquoi le blocage d’une application a-t-il aussi coupé d’autres logiciels ?**

R : Des composants partagés (par exemple `WindowsPackageManagerServer.exe`, `winget.exe`, des programmes de mise à jour génériques) ont peut-être été regroupés automatiquement. Développez la pastille « N associés » de la ligne principale dans la liste des applications bloquées et restaurez l’enfant concerné individuellement.

**Q : Les applications liées basculent-elles vers la carte réseau par défaut lorsque la carte se déconnecte ou que l’adresse IP change ?**

R : Non. Les règles sont fail-closed : lorsque la carte réseau cible est indisponible, qu’une cible de famille d’adresses est absente ou que l’adresse locale d’un nouveau flux ne correspond pas, seule cette application est bloquée ; elle ne bascule jamais vers la route par défaut et les applications non liées ne sont pas affectées. Lorsque la carte se rétablit ou que son adresse IP change, le mécanisme de surveillance (watchdog, environ 0,18 s) suit la nouvelle adresse IP principale et reprend ; les anciennes connexions peuvent être interrompues via « Interrompre les anciennes connexions » ou en redémarrant l’application.

**Q : Pourquoi une application emprunte-t-elle encore l’ancienne route après la modification des règles, du mode ou de la carte réseau ?**

R : Windows choisit l’interface de sortie au moment de l’établissement d’une connexion ; les sockets existants ne sont pas reliés à nouveau automatiquement. Cliquez sur « Interrompre les anciennes connexions » dans la carte « Connexions en direct » pour fermer les anciennes connexions de l’application liée (flux suivis par le pilote plus repli TCP IPv4), ou quittez complètement l’application puis redémarrez-la. D’ici là, la garde du noyau bloque les anciennes adresses sources afin qu’elles ne basculent jamais vers la carte réseau par défaut.

**Q : Les applications UWP ou tous les jeux sont-ils pris en charge ?**

R : La correspondance par famille de paquets UWP / AppContainer n’est pas implémentée et ces applications ne sont pas listées automatiquement. Vous pouvez essayer de les faire glisser ou de les parcourir, mais leur trafic réseau peut ne pas être intercepté. Certains processus anti-triche ou protégés peuvent également bloquer ou refuser de s’exécuter en présence d’un pilote signé avec un certificat de test.

## Sécurité et limites connues

- Le pilote signé avec un certificat de test et le programme d’installation sont destinés uniquement à des machines de test personnelles ou internes de confiance. Ne les installez pas sur des machines contenant des données sensibles, gérées par des politiques de sécurité d’entreprise ou utilisant BitLocker lorsque les redémarrages sont contraignants. Ne les installez pas sur des machines partagées ou multi-utilisateurs (les descripteurs de sécurité des IOCTL de la PoC sont permissifs).
- La correspondance par famille de paquets UWP / AppContainer n’est pas implémentée ; les services système ou courtiers COM hors du répertoire d’installation sont découverts/signalés à l’exécution via l’exécutable, le service et l’arbre des processus, mais les binaires système sous `%SystemRoot%` ne sont jamais ajoutés automatiquement et ne sont listés comme non couverts que s’ils possèdent du trafic non loopback.
- Les processus associés regroupés automatiquement dans l’arborescence du produit peuvent inclure des composants génériques partagés avec d’autres logiciels ; supprimez-les ou restaurez-les individuellement si nécessaire. Les binaires système sous `%SystemRoot%` ne sont jamais ajoutés automatiquement.
- Les flux UDP explicitement liés créés avant l’application d’une nouvelle règle (certains jeux et applications de messagerie instantanée) peuvent ne pas figurer dans la table des flux suivis du pilote ; utilisez « Interrompre les anciennes connexions » (les flux suivis sont interrompus par le pilote, TCP IPv4 via le repli `SetTcpEntry`) ou redémarrez l’application pour qu’ils se reconnectent selon la nouvelle règle ; d’ici là, la garde fail-closed empêche tout repli.
- Les débits en direct par application ne prennent en charge que TCP ESTATS IPv4 ; les connexions UDP uniquement ou IPv6 uniquement peuvent afficher `0 B/s` alors même que leur trafic est routé de manière fractionnée.
- La limite totale est de 512 règles (partagées entre le routage fractionné et le blocage ; les assistants associés consomment des emplacements).
- Vérifié uniquement sur une machine virtuelle Windows 10 22H2 (y compris l’arrêt/rechargement du pilote) et un hôte Windows 11 ; les autres versions de Windows et ARM64 n’ont pas été testés. Une version publique nécessite encore une signature de pilote appropriée, des ACL IOCTL plus strictes et un programme d’installation empaqueté.

## Documents associés

- [docs/wfp-plan.md](docs/wfp-plan.md) — Plan WFP et conception d’ensemble
- [docs/wfp-compat-matrix.md](docs/wfp-compat-matrix.md) — Matrice de compatibilité, notes de mise en œuvre et enregistrements de vérification
- [docs/wfp-poc0-build.md](docs/wfp-poc0-build.md) — Compilation, installation et débogage du pilote

## Licence

Le code du projet est distribué sous licence MIT ; voir [`LICENSE`](LICENSE). Les composants tiers (PySide6, psutil, pywin32, etc.) suivent leurs propres licences.

---

[简体中文](README.md) | [English](README.en.md) | [日本語](README.ja.md) | [Deutsch](README.de.md) | **Français** | [Español](README.es.md) | [Italiano](README.it.md) | [한국어](README.ko.md) · [Retour en haut](#netpicker)
