# Publier Structura par un tunnel Cloudflare — 07/12/2026

Objectif : présenter Structura depuis un autre PC, sans portable, ce PC
restant le serveur. Le site TP Advisory est statique (Cloudflare Pages) et ne
peut pas exécuter le backend Python. Cloudflare relie donc une adresse du
domaine à ce PC par un tunnel, protégé par Cloudflare Access (code à usage
unique envoyé par e-mail). C'est le dispositif de la démo QISTRA
(`QISTRA/docs/operations/QISTRA_DEMO_ONLINE_HANDOFF.md`). Changements locaux,
sans commit.

## Ce qui empêchait la publication

Toute l'architecture hybride est épinglée sur `http://127.0.0.1:<port>`. Après
la connexion, le front lisait l'adresse de l'installation (`/api/auth/identity`)
et y envoyait tous ses appels. Depuis un autre PC, il aurait appelé son propre
127.0.0.1. Le même code est dans Vue (`frontend/src/utils/session.js`) et React
(`src/legacy-core/utils/session.js`).

À l'inverse, `cloudflared` se connecte depuis 127.0.0.1 : sans contrôle
supplémentaire, une page publiée ressemble au navigateur du poste. Elle aurait
reçu les accès réservés au poste local (Admin sans mot de passe, tickets
développeur, simulation déléguée).

## Ce qui a changé

- **`core/published_access.py`** reconnaît une requête relayée par
  Cloudflare à ses en-têtes (`CF-Connecting-IP`, `CF-Ray`,
  `Cf-Access-Jwt-Assertion`, `X-Forwarded-For`, `Forwarded`, `X-Real-IP`).
  Aucun lanceur, test ou proxy de comparaison de Structura ne les envoie.
- **Accès locaux** : la session Admin sans mot de passe
  (`admin_workbench._require_local_development`), les tickets développeur
  (`development.require_access`) et la simulation déléguée refusent toute
  requête relayée, même avec une origine locale falsifiée.
- **Options de connexion** (`/api/auth/options`, `/api/auth/me`) : une page
  publiée ne reçoit ni la carte « Ouvrir Structura Admin », ni l'adresse du
  portail. « Changer de compte » et « Accès aux six organisations »
  disparaissent sans toucher aux composants.
- **Front Vue et React** : `installationUrl()` renvoie l'origine de la page
  quand celle-ci ne vient pas de 127.0.0.1, `localhost` ou `[::1]`. Le contrôle
  de forme de l'adresse annoncée reste en place. Le serveur vérifie que le jeton
  appartient à l'installation (émetteur et audience).
- **Mot de passe Admin** : le compte Admin a un mot de passe généré, scellé par
  Windows et jamais affiché. Le changement personnel exige l'ancien mot de passe.
  `scripts/set_admin_password.py vue|react` en pose un choisi par Philippe :
  saisie masquée, hachage bcrypt, sessions ouvertes fermées, événement
  `PASSWORD_CHANGE` chaîné dans le journal d'audit.
- **Connecteur** : `scripts/publication/Publier_Structura.bat` lance
  `cloudflared` avec le jeton de `%LOCALAPPDATA%\StructuraPublication\tunnel-token.txt`.
  Avant la connexion, il vérifie que chaque version qui tourne sert le nouveau
  code. Une version antérieure refuse la publication. Ctrl+C ferme le tunnel
  sans arrêter Structura.

## Publier, pas à pas

1. **Cloudflare (une fois)**. Créer un tunnel dédié à ce PC, par exemple
   `structura-pc-bureau`. Ne pas réutiliser `qistra-demo-pilote` : si son
   connecteur tourne sur l'autre PC, Cloudflare répartit les requêtes entre
   les deux. Déclarer deux noms publics, chacun avec « Protect with Access » :
   - `structura.tpadvisoryservices.com` → `http://127.0.0.1:8000` (Vue) ;
   - `structura-react.tpadvisoryservices.com` → `http://127.0.0.1:18108` (React).

   Ajouter une application Access sur les deux noms, avec une règle limitée à
   l'adresse de Philippe et la méthode One-time PIN. Les noms ne figurent dans
   le script qu'à titre d'affichage (`SERVICES`).

   **Fait le 10/12/2026**, depuis le Chrome de Philippe :
   - tunnel `structura-pc-bureau` ;
   - application Access « Structura - presentation » sur les deux noms, avec
     la règle « Structura - Philippe ». Elle est limitée à l'adresse e-mail du
     compte Cloudflare, la même que pour la démo QISTRA ;
   - deux routes « Published application », vers 8000 et vers 18108.
     Cloudflare a créé lui-même les enregistrements DNS.

   Vérifié de l'extérieur, tunnel arrêté : les deux noms répondent 302 vers la
   page de connexion Access.
2. **Sur ce PC (une fois)** : `winget install Cloudflare.cloudflared`. Fait le
   07/12 : version 2026.12.0 dans `C:\Program Files (x86)\cloudflared`, sans
   service Windows. Le lanceur le cherche aussi à cet endroit si le PATH n'est
   pas à jour. Enregistrer le jeton du tunnel, seul sur une ligne, dans
   `%LOCALAPPDATA%\StructuraPublication\tunnel-token.txt` : copier le cadre
   « Tunnel token » de la page du tunnel, puis double-cliquer
   `scripts\publication\Deposer_Jeton.bat`. Le script n'affiche jamais le
   jeton, refuse celui d'un autre tunnel que `structura-pc-bureau`
   (`TUNNEL_ID` dans `deposer_jeton.py`) et vide le presse-papiers. Tests :
   `backend/tests/test_publication_token.py`. L'installateur et la commande
   `service install` que propose Cloudflare sont inutiles ici ; le service
   publierait même sans le lanceur.
3. **Mot de passe Admin (une fois par version)** :
   `.venv\Scripts\python.exe scripts\set_admin_password.py vue`, puis `react`.
4. **Avant de partir** : couper la mise en veille sur secteur. Ouvrir Vue et/ou
   React depuis le lanceur et laisser sa fenêtre ouverte. Lancer
   `scripts\publication\Publier_Structura.bat`.
5. **Sur place** : ouvrir l'adresse publique, recevoir le code Cloudflare,
   puis se connecter avec `admin` et le mot de passe choisi. Le « Mode Démo »
   masque les montants réels.

## Limites

- Seul le workspace Admin, l'application complète, est publié. Les six
  organisations et le portail restent sur 127.0.0.1 : la RFQ entre
  organisations ne se montre pas par le tunnel.
- Le book publié est le vrai. Access limité à une seule adresse e-mail plus le
  mot de passe Admin forment deux facteurs ; ne pas élargir la règle Access à un
  prospect.
- Un seul PC connecteur par tunnel.

## Vérifications

- 14 tests backend nouveaux (`test_published_access.py`,
  `test_admin_password.py`) et 60 tests des fichiers touchés
  (`test_hybrid_development`, `test_portal_account_start`,
  `test_installation_identity_security`, `test_central_simulation`,
  `test_public_registration`).
- 53 tests Vue (session, auth, login, sélecteur) et 18 React (session,
  ContextSelector) ; `npm run build` Vue. Les 3 échecs de
  `risk-analysis-tabs.test.tsx` existaient avant ce changement.
- Sonde du mot de passe sur des copies des deux bases Admin réelles : chaîne
  d'audit intègre avant et après (Vue 53 → 54 maillons, React 164 → 165).
  Copies supprimées.
- Parcours réel sur une copie du workspace Admin Vue, derrière un proxy qui
  ajoute les en-têtes Cloudflare (`http://structura.localhost:18951`) :
  - l'écran de connexion ne propose que le mot de passe ;
  - l'entrée sans mot de passe répond 403 même avec une origine locale
    falsifiée (200 en local) ;
  - après connexion, Booking, MtM, watchlist et portefeuilles sont tous
    appelés sur l'origine de la page (200) ;
  - « Changer de compte » est absent.

## Reste à faire

- Configuration Cloudflare, installation de `cloudflared`, mots de passe,
  puis répétition depuis un autre réseau (4G).
- Démo sur invitation pour les prospects (« Request a demo ») : une instance
  de démonstration isolée avec des données fictives, jamais le book réel.
  Elle reprendrait la limite d'essai prévue pour QISTRA.
