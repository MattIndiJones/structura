# Reprise — présenter Structura à distance par un tunnel Cloudflare — 07/12/2026

Point de reprise de la session du 07/12/2026. Le détail technique est dans
[PUBLICATION_CLOUDFLARE_2026-12-07.md](../projects/platform/PUBLICATION_CLOUDFLARE_2026-12-07.md),
et côté React dans `structura-react/docs/projects/platform/PUBLICATION_TUNNEL_2026-12-07.md`.
**Rien n'est commité.**

## Le besoin

Philippe doit faire une présentation sans PC portable. L'idée : utiliser un
autre PC comme simple navigateur, ce PC-ci (PC-BUREAU, Windows 11 Famille,
Ethernet) servant Structura (Vue) et Structura React.

## Les décisions

| Option | Verdict |
|---|---|
| Héberger Structura comme le site TP Advisory | Impossible : le site est statique (Cloudflare Pages) et ne fait pas tourner de backend Python |
| Ouvrir le serveur au réseau (0.0.0.0, pare-feu) | Écarté : HTTP en clair, vrai book exposé, cinq verrous 127.0.0.1 à démonter |
| Chrome Remote Desktop | Plan B, sans aucun code ; le Bureau à distance Windows n'existe pas sous Famille |
| **Tunnel Cloudflare + Cloudflare Access** | **Retenu** : adresse HTTPS du domaine, code par e-mail, puis mot de passe Structura |

Le dispositif tunnel + Access existait déjà pour la démo QISTRA
(`QISTRA/docs/operations/QISTRA_DEMO_ONLINE_HANDOFF.md`). La « demande de démo
depuis le site » dont Philippe se souvenait est celle de QISTRA, pas de
Structura. Pour Structura, seule l'analyse SaaS du 11/09 en parlait, sans code.

## Ce qui est fait

**Code** (Structura et Structura React) :
- `backend/app/core/published_access.py` reconnaît une requête relayée par
  Cloudflare à ses en-têtes. L'Admin sans mot de passe, les tickets
  développeur et la simulation déléguée la refusent.
- Une page publiée ne se voit proposer ni la carte « Ouvrir Structura Admin »,
  ni le portail, ni « Changer de compte » (`/api/auth/options`,
  `/api/auth/me`).
- Le front appelle l'origine de la page quand celle-ci ne vient pas de ce PC :
  `installationUrl()` dans `frontend/src/utils/session.js`, à l'identique dans
  `structura-react/src/legacy-core/utils/session.js`.
- `scripts/set_admin_password.py vue|react` pose un mot de passe Admin choisi
  par Philippe : saisie masquée, sessions fermées, événement audité et chaîné.
- `scripts/publication/Publier_Structura.bat` lance `cloudflared`. Il refuse de
  publier une version qui n'a pas ces protections ; Ctrl+C ferme le tunnel.

**Poste** :
- `cloudflared` 2026.12.0 installé par winget dans
  `C:\Program Files (x86)\cloudflared`, sans service Windows, à l'arrêt.
- `npm run build` Vue fait. Le paquet React a été reconstruit par « Mettre à
  jour React » (`react-bb547df3fc5e586f`, en service).

**Documentation** : note de projet et entrée d'index, note de migration React,
mémoire `publication_cloudflare`.

## Ce qui est vérifié

- **Tests ciblés.**
  - Backend : 14 tests nouveaux et 60 tests des fichiers touchés, tous verts.
  - Vue : 53 tests verts.
  - React : 18 tests verts. Les 3 échecs de `risk-analysis-tabs.test.tsx`
    existaient avant ce changement.
- **Script de mot de passe** : essayé sur des copies des deux bases Admin
  réelles. La chaîne d'audit reste intègre (Vue 53 → 54 maillons, React
  164 → 165) ; copies supprimées.
- **Parcours réel**, sur une copie du workspace Admin Vue, derrière un proxy
  qui ajoute les en-têtes Cloudflare :
  - l'écran de connexion ne propose que le mot de passe ;
  - l'entrée sans mot de passe répond 403, même avec une origine locale
    falsifiée ;
  - après connexion, Booking, MtM, watchlist et portefeuilles se chargent
    depuis l'origine de la page.
- **Lanceur** : il trouve `cloudflared` même sans PATH à jour, puis s'arrête
  sur le jeton absent, comme prévu.
- **Cloudflare (10/12)** : les deux adresses se résolvent. Sans session
  Access, elles répondent 302 vers la page de connexion Access, alors que le
  tunnel est encore arrêté. Cette page, « Log in to Structura -
  presentation », propose « Email → Send login code », comme la démo QISTRA,
  et aussi « Cloudflare ». Dans les deux cas, la règle n'admet que l'e-mail du
  compte.
- **Jeton (10/12)** : déposé par `Deposer_Jeton.bat` (184 octets, tunnel
  `structura-pc-bureau`). Auparavant, la commande `service install` de la page
  Cloudflare avait été lancée : un service Windows `cloudflared` publiait le
  tunnel en permanence, avec une copie du jeton lisible par tous dans
  `C:\ProgramData\cloudflared`. Service désinstallé et dossier supprimé le
  10/12, avec l'accord de Philippe. Vérifié : ni service, ni processus.
- **Mots de passe Admin (10/12)** : posés par Philippe. Le premier essai Vue
  a été refusé à la saisie, d'où le choix Vue/React/les deux ajouté au `.bat`.
  Résultat : Vue en version d'authentification 1 (chaîne d'audit intacte,
  54 maillons), React en version 2, posé deux fois (169 maillons, intacte).
- **Non vérifié** : le passage réel par le tunnel, qui attend le jeton, et le
  parcours React publié de bout en bout. React partage le même code de session
  et son paquet contient le nouveau backend.

## Ce qu'il reste à faire

### Avant la présentation, dans l'ordre

| # | Étape | Qui | Comment |
|---|---|---|---|
| 1 | ~~Créer un tunnel dédié à ce PC~~ **Fait le 10/12** | Assistant, dans le Chrome de Philippe | Tunnel `structura-pc-bureau` (Networking → Tunnels). `qistra-demo-pilote` est intact |
| 2 | ~~Déclarer les adresses publiques~~ **Fait le 10/12** | Assistant | Onglet Routes du tunnel, « Published application » : `structura.tpadvisoryservices.com` → `http://127.0.0.1:8000` ; `structura-react.tpadvisoryservices.com` → `http://127.0.0.1:18108`. DNS créés par Cloudflare. Si les noms changent, mettre à jour `SERVICES` dans `publier_structura.py` (affichage seulement) |
| 3 | ~~Application Access~~ **Fait le 10/12** | Assistant | « Structura - presentation » sur les deux adresses. Règle « Structura - Philippe » : la seule adresse e-mail du compte Cloudflare, celle de la démo QISTRA. Fournisseurs d'identité : ceux du compte (One-time PIN) |
| 4 | ~~Déposer le jeton du tunnel~~ **Fait le 10/12** | Philippe | Page du tunnel → Overview → cadre « Tunnel token » → copier, puis double-cliquer `scripts\publication\Deposer_Jeton.bat`. Il prend le jeton dans le presse-papiers (ou le demande en saisie masquée), refuse le jeton d'un autre tunnel, l'écrit dans `%LOCALAPPDATA%\StructuraPublication\tunnel-token.txt` et vide le presse-papiers. Ne pas lancer l'installateur ni `service install` proposés par Cloudflare : cloudflared est déjà là, et le service publierait à chaque démarrage. L'assistant ne manipule pas le jeton |
| 5 | ~~Choisir les mots de passe Admin~~ **Fait le 10/12** | Philippe | Double-clic sur `scripts\publication\Mots_De_Passe_Admin.bat` : choix Vue, React ou les deux, puis saisie masquée deux fois. Il appelle `scripts\set_admin_password.py`. Identifiant `admin` dans les deux versions. Ferme les sessions Admin : les rouvrir depuis le lanceur |
| 6 | Couper la mise en veille sur secteur (aujourd'hui 1 h) | Philippe : il s'en charge lui-même (décision du 10/12), l'assistant n'y touche pas | `powercfg /change standby-timeout-ac 0` |
| 7 | Suspendre Windows Update une semaine | Philippe | Paramètres → Windows Update |
| 8 | Premier essai réel | Philippe + assistant | Lanceur → ouvrir Vue et React (fenêtre laissée ouverte) → `Publier_Structura.bat` → depuis le téléphone en 4G : code Access, connexion `admin`, Booking, un pricing léger |
| 9 | Plan B | Philippe | Chrome Remote Desktop configuré, et `demo-video/structura-ai-demo.mp4` sur une clé USB |
| 10 | Commit | Sur instruction de Philippe | Deux dépôts, voir ci-dessous |

### Plus tard

- **Démo prospects depuis le site** (« Request a demo » pour Structura) : une
  instance de démonstration isolée, avec des données fictives, jamais le book
  réel. Elle reprendrait la limite d'essai de 45 minutes et les boutons prévus
  pour QISTRA.
- **Défense en profondeur, optionnelle** : vérifier côté backend le jeton
  Cloudflare Access (`Cf-Access-Jwt-Assertion`, signature et audience) en plus
  de la règle Access.
- Les six organisations et le portail ne passent pas par le tunnel : la RFQ
  entre organisations ne se montre pas à distance.

## Servir depuis un autre PC que PC-BUREAU

Possible, mais plus lourd que de garder PC-BUREAU, qui est prêt. Rien de ce
qui suit n'a été essayé (10/12/2026).

**0. Sur PC-BUREAU, d'abord.** Committer et pousser les deux dépôts, sur
instruction de Philippe. Tant que la publication n'est pas commitée, un clone
n'a ni `core/published_access.py`, ni les trois `.bat` de `scripts/publication/`.

**1. Installer Structura sur l'autre PC.**
- Installer Git, Python 3.11, Node.js et Chrome.
- Cloner `MattIndiJones/structura` et `MattIndiJones/structura-react` **côte à
  côte** dans un même dossier : le lanceur et `set_admin_password.py` cherchent
  `structura-react` à côté de `structura`.
- Dans `structura` : `.venv`, puis `pip install -r requirements.txt`, puis
  `npm ci` et `npm run build` dans `frontend`.
- Dans `structura-react` : `npm ci` et `npm run build`, puis « Mettre à jour
  React » depuis le lanceur.

**2. Copier les deux workspaces Admin**, Structura arrêté sur PC-BUREAU. On les
copie, on ne les déplace pas :
- `structura\.runtime\hybrid-saas\admin-workbench` (219 Mo au 10/12) ;
- `structura-react\.runtime\launcher\data\admin-workbench` (29 Mo).

Ce qui suit les bases :
- le book, les deals, le journal d'audit ;
- les mots de passe Admin, hachés dans `users`.

Ce qui ne suit pas, parce que DPAPI les scelle pour le compte Windows
(`core/secret_store.py`) :
- la clé de session, régénérée seule, ce qui ferme les sessions ;
- les clés des fournisseurs d'IA, à ressaisir ;
- les identifiants de bootstrap.

`.jwt_secret` (signature des reçus de pricing) n'est pas scellé et suit les
bases. Les caches de cours se reconstruisent.

Deux réserves :
- **Non éprouvé** : l'acceptation, au démarrage, d'un workspace venu d'une
  autre machine. Le contrôle d'identité de l'installation n'a jamais été
  essayé dans ce cas, et la sauvegarde/restauration reste à réaliser
  (`HYBRID_SAAS_ACCESS_2026-10-13.md`, étape 8). En cas de refus, s'arrêter :
  ne jamais remplacer une base pour forcer le bootstrap (`CLAUDE.md`).
- **Deux copies du book** existent ensuite. Ce qui est booké sur l'autre PC
  n'existe pas sur PC-BUREAU : décider laquelle fait foi.

**3. Le tunnel.**
- `winget install Cloudflare.cloudflared`. Ni l'installateur ni le
  `service install` de la page Cloudflare.
- Copier le jeton depuis la page du tunnel `structura-pc-bureau`, puis lancer
  `Deposer_Jeton.bat`. C'est le même tunnel : il est accepté.
- **Un seul PC publie à la fois.** Deux connecteurs sur un même tunnel se
  partagent les visites, donc deux books différents. PC-BUREAU ne publie plus
  que par son `.bat`, le service ayant été retiré.
- Le nom `structura-pc-bureau` reste correct : il désigne le tunnel, pas le
  PC.

**4. Le jour J.** Lanceur → Vue et React → `Publier_Structura.bat`, mise en
veille coupée sur ce PC-là. Côté présentation, rien ne change : mêmes
adresses, même code par e-mail, mêmes mots de passe.

**Variante sans le vrai book.** Une installation neuve avec des données
fictives, sans rien copier. C'est l'instance de démonstration isolée de
« Plus tard », qui reste à construire.

## État des dépôts (non commité)

**structura** :
- modifiés : `backend/app/api/auth.py`, `backend/app/hybrid/admin_workbench.py`,
  `development.py`, `simulation.py`, `frontend/src/utils/session.js` et son
  test, `frontend/dist/` (build : `index.html` et 142 fichiers d'assets
  renommés), `docs/README.md` ;
- nouveaux : `backend/app/core/published_access.py`,
  `backend/app/hybrid/admin_password.py`,
  `backend/tests/test_published_access.py`, `backend/tests/test_admin_password.py`,
  `backend/tests/test_publication_token.py`,
  `scripts/set_admin_password.py`, `scripts/publication/` (lanceur, dépôt du
  jeton, mots de passe Admin),
  `docs/projects/platform/PUBLICATION_CLOUDFLARE_2026-12-07.md`, cette note.

**structura-react** :
- modifiés : `src/legacy-core/utils/session.js` et son test (LF) ;
- nouveau : `docs/projects/platform/PUBLICATION_TUNNEL_2026-12-07.md`.

## Points d'attention

- **Après toute modification du backend** : « Mettre à jour React », sinon
  `Publier_Structura.bat` refuse la version React. Côté Vue : `npm run build`
  si le front change, puis redémarrer Structura (`reload=False`).
- **La fenêtre du lanceur reste ouverte** : la fermer arrête les services React.
- **Jamais de service `cloudflared`** : la page du tunnel propose un
  installateur et `cloudflared.exe service install …`. Le service publierait
  tout Structura lancé sur ce PC, à chaque démarrage, sans le contrôle de
  version du lanceur. Seul `Publier_Structura.bat` ouvre le tunnel. Pour
  vérifier : `Get-Service cloudflared` ne doit rien trouver.
- **C'est le vrai book qui est publié** : activer le « Mode Démo » pendant la
  présentation et ne jamais élargir la règle Access à un tiers.
- **Sur le PC de la présentation** : fenêtre privée, puis déconnexion à la fin.
- **Toute retouche** de `installationUrl`, des gardes « poste local » ou des
  options de connexion doit passer par `core/published_access.py` et ses tests.

## Pour reprendre dans une nouvelle session

> Lis `docs/handoffs/REPRISE_PUBLICATION_2026-12-07.md`, vérifie l'état des
> deux dépôts, puis reprends à l'étape du tableau « Avant la présentation » où
> nous en sommes.
