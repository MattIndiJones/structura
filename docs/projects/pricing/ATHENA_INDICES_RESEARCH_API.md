# API de recherche · indices Athena SX5E

Structura calcule le prix d'émission, le coupon, les constats contractuels, le MTM résiduel et les créances. QISTRA fournit les instantanés de marché et les fixings datés, tient les poches et le cash et chaîne le niveau dans l'ordre des séances. L'API traite des millésimes de recherche avec des hypothèses figées.

## Utiliser Athena depuis le dossier Structura habituel

L’API de pricing et le worker Athena sont intégrés à `main` de Structura. Sur chaque poste, mettre le dossier Structura existant à jour avec `git pull --ff-only` depuis `main`. Utiliser son environnement Python, préparé avec le `requirements.txt` du dépôt.

Depuis la racine de QISTRA, démarrer le service avec le compte Windows qui utilise le lanceur QISTRA. Adapter les chemins de l’exemple au dossier Structura du poste.

```powershell
& .\.venv\Scripts\python.exe -B scripts/manage_athena_structura.py start `
  --checkout 'C:\chemin\structura' `
  --python 'C:\chemin\structura\.venv\Scripts\python.exe'
& .\.venv\Scripts\python.exe -B scripts/manage_athena_structura.py status
```

Le gestionnaire crée le profil de connexion Windows et démarre l’API et le worker sur la même base de recherche isolée. Quand `status` indique `running`, ouvrir le lanceur QISTRA habituel, puis **Structured Product Indices → Athena → Calculer avec Structura**. Charger **Exemple synthétique**, choisir le coupon déterminé au prix cible et lancer le backtest. Le statut **Terminé**, les coupons résolus, les constats et les MTM vérifient le parcours jusqu’au worker.

## Parcours d'un backtest

| Appel | Entrée et sortie |
|---|---|
| `GET /api/v1/structured-indices/athena/pricing-models` | Catalogue versionné des modèles disponibles à l’émission et en cours de vie. Fournit le modèle par défaut, les réglages numériques et les hypothèses de marché du Pricer avec bornes, unités et valeurs initiales. |
| `POST /api/v1/structured-indices/athena/schedules` | Résout de 1 à 256 dates candidates en ordre de soumission. Renvoie les strikes et constats avant et après ajustement, les paiements TARGET, la version des calendriers et une empreinte par candidat. |
| `POST /api/v1/structured-indices/athena/issue-batches` | Un job par émission au roll. Retourne un ticket `202`. Chaque résultat donne un reçu, un prix par 100 et le millésime à conserver avec son coupon annuel et sa référence de termes. |
| `POST /api/v1/structured-indices/athena/lifecycle` | Reçoit le millésime, `as_of` et les fixings contractuels échus. Retourne l'état `active`, `called` ou `matured`, les contrôles de barrières et l'éventuel remboursement déterminé. Un fixing requis et absent produit `422`. |
| `POST /api/v1/structured-indices/athena/mtm-batches` | Un job par couple `(millésime, séance)` avec le marché de cette séance et les fixings acquis. Retourne un ticket `202`. Chaque résultat donne `residual_pv` hors créances, `claims`, les `barriers` de la séance et un reçu. |
| `GET /api/compute/batches/{id}` | Polling du `results_path` communiqué dans le ticket. Les jobs conservent l'ordre de soumission, avec leur statut, `result`, `error` et numéro de tentative. Lire les résultats seulement pour les jobs `done`. |

L'identité Structura portant le droit `business.price` soumet les calculs et lit ses lots avec son jeton de session. Chaque soumission contient `request_key`, `jobs`, et éventuellement `label` et `max_workers`. Réutiliser la même clé et le même corps après une perte de réponse retrouve le même lot. Un changement sous la même clé reçoit `409`. Une relance métier ou un nouveau calcul utilise une clé distincte. Un lot contient de 1 à 128 jobs et demande jusqu'à quatre processus. Le worker applique aussi son propre plafond serveur. La file enregistre les résultats au fil de l'eau et le worker garde un pool par lot Athena. Après interruption du worker, le bail permet de reprendre les jobs restants.

Pour un backtest, résoudre le coupon à chaque nouveau roll, puis soumettre en parallèle les MTM des millésimes connus sur une fenêtre de séances. Un rappel transforme l'optionalité en créance. QISTRA peut écarter les valorisations futures d'une note après son règlement. Un job en échec bloque l'utilisation de sa séance jusqu'à résolution. Les dates de roll et les mouvements du portefeuille restent séquentiels.

## Échéanciers SX5E Following

Le service d’échéanciers traite des dates théoriques indépendamment des cotations. QISTRA garde la décision de roll et les poches. Le profil de recherche `SX5E-FOLLOWING-V1` utilise XEUR pour les fixings et TARGET pour les règlements. Il distingue la séance de valorisation du portefeuille du jour de fixing du produit.

Exemple de demande pour une note à constats trimestriels

```json
{
  "underlying": "SX5E",
  "convention": "following",
  "fixing_calendar": "XEUR",
  "settlement_calendar": "TARGET",
  "anchor": "effective_strike",
  "maturity_months": 12,
  "observation_months": 3,
  "single_maturity": false,
  "settlement_lag": 2,
  "candidates": [{"candidate_id": "roll-2020-05", "theoretical_strike_date": "2020-05-01"}]
}
```

Chaque `candidate_id` doit être unique dans son lot. Plusieurs dates théoriques peuvent conduire à la même date effective. La réponse conserve chaque candidat dans `schedules`. QISTRA décide de l’émission effective et évite les doublons par poche. Pour les produits à constat unique, transmettre `single_maturity: true` et la fréquence conventionnelle de 12 mois. Seule l’échéance est alors utilisée.

Le 1er mai 2020, XEUR est fermé. Le strike effectif est le 4 mai, le premier constat est le 4 août et le règlement éventuel le 6 août. Tous les anniversaires partent du strike effectif. Un constat théorique du 31 janvier 2021 est reporté au 1er février, même en cas de changement de mois. Les motifs `strike_adjustment` et `adjustment` valent `none` ou `market_closed`. Une clôture manquante sur séance ouverte ne déplace aucune date.

Archiver `calendar_reference` et les lignes complètes, y compris les dates théoriques. La référence de calendrier porte la version du profil et celles des bibliothèques XEUR et TARGET. Chaque `schedule_reference` est le SHA-256 hexadécimal du JSON de la ligne sans son empreinte, enrichie de `calendar_reference` au même niveau. Utiliser les dates ISO, les clés triées et l’UTF-8 sans échappement des caractères non ASCII ni espaces de présentation.

Pour le pricing, conserver la référence de calendrier à l’identique et renseigner dans `terms` le strike effectif, la maturité en mois et les couples constat effectif et paiement. Structura vérifie les dates contre le profil annoncé. Une version différente doit être qualifiée avant un nouveau calcul. Les dossiers antérieurs conservent leurs dates et leur contrôle historique.

### Première date de rappel de l’Athena classique

Le champ facultatif `first_call_months` se transmet à la racine de la demande d’échéanciers, puis dans les `terms` de l’émission. Il indique le premier rappel possible en mois depuis le strike effectif. La valeur doit être un multiple entier de `observation_months`, compris entre une période et la maturité incluse. La maturité en mois est obligatoire dans ce cas. L’omission du champ conserve la première observation habituelle et les anciennes empreintes.

Structura fixe tous les anniversaires sur la grille d’origine, applique Following, puis ne retient que les constats éligibles. Un mois exclu ne demande aucun fixing et ne peut déclencher de rappel. Pour une note trimestrielle à douze mois, une première date à six mois laisse les constats à six, neuf et douze mois. À neuf mois, seuls les deux derniers subsistent. Les paiements conservent le décalage TARGET prévu pour chaque date effective.

Le coupon s’accumule depuis le strike, y compris pendant la période sans rappel. À 8 % l’an et pour 100 de nominal, un rappel au premier constat autorisé à six mois paie 104. Si ce rappel échoue, un rappel à neuf mois paie 106. Ces montants utilisent les périodes contractuelles, indépendamment du report des jours fermés. Le prix d’émission, la recherche de barrière, le MtM, la projection du prochain rappel et les créances utilisent tous les mêmes rangs. Le millésime renvoyé par Structura doit être retransmis sans modification.

## Termes, marché et conventions

- Le catalogue `athena-pricing-v1` expose le GBM à volatilité constante, identifiant `constant`. Les nouvelles demandes peuvent fournir `model`, `n_paths`, `seed`, `steps_per_year` et `antithetic`. Les valeurs initiales de la simulation viennent du Pricer, soit 20 000 tirages, la graine 42, 52 pas/an et les variantes antithétiques actives. `n_paths` compte les tirages indépendants, soit le nombre de paires avec les antithétiques activées. Le budget Athena limite le produit du nombre de tirages et du nombre estimé de pas à huit millions par valorisation.
- Dans `terms`, le champ facultatif `maturity_months` accepte un entier de 3 à 120. La fréquence `observation_months` des notes à constats périodiques peut être de 1, 3, 6 ou 12 mois. La fréquence doit diviser la maturité renseignée. Les contrats antérieurs à `SX5E-FOLLOWING-V1` contrôlent le nombre et le mois civil des constats transmis par QISTRA. La version Following contrôle les dates effectives complètes, y compris les ajustements au mois suivant. Les payoffs à constat unique gardent leur constat à échéance. Les requêtes historiques sans `maturity_months` gardent leur échéancier daté et leur format.
- Produit pilote en EUR sur SX5E Price, nominal normalisé à 100. Les observations et règlements sont datés dans les termes, avec la référence du calendrier source. Structura contrôle le règlement TARGET à J+`settlement_lag`. Au rappel, le coupon annualisé est multiplié par `observation_months / 12` et par le nombre de périodes contractuelles écoulées depuis le strike. Les seuils `call_barrier` et `protection_barrier` sont en ratios du fixing initial et déclenchent au seuil inclus. Au dernier constat, le test de rappel précède celui de protection.
- Chaque job de calcul reçoit la date et la référence de son instantané, le spot, le taux, le dividende, la volatilité et le spread de funding. Les taux, volatilités et coupons sont décimaux. Le modèle pilote est le GBM à paramètres plats. Le funding affecte l'actualisation et les dividendes entrent dans le drift. Les réglages Monte Carlo et la graine figurent dans le reçu. Les fixings historiques ont chacun leur référence, indépendamment du spot de simulation. Aucun chargement de marché ni remplacement automatique de fixing n'intervient dans ce parcours.
- Le mode `fixed` demande `fixed_coupon`. Le mode `solve_to_target` demande `target_price`, `min_coupon`, `max_coupon` et accepte une tolérance jusqu'à 0,01 EUR par 100. Le moteur exploite la dépendance affine du prix au coupon sur les mêmes trajectoires et vérifie le coupon publié au repricing. Une cible hors bornes retourne `no_coupon_in_bounds` et son reçu. Un résultat qui échoue au contrôle de tolérance produit un job en échec.
- Le prix, les montants et les valeurs actuelles sont exprimés en EUR par 100 de nominal. Une créance porte un identifiant stable, le constat, le règlement, le montant et sa valeur actuelle. Elle est actualisée sur le temps restant jusqu'au paiement et apparaît lors du constat, y compris pour un règlement le jour même. Le MTM d'une note terminée vaut zéro hors créances et ne déclenche plus de Monte Carlo.
- Conserver la demande, le reçu et les références de termes et de marché dans le run QISTRA. Les reçus sont des empreintes du calcul de recherche et de ses entrées. Le connecteur QISTRA devra projeter les champs économiques du résultat Structura dans le contrat de lot QISTRA et reprendre les champs supplémentaires dans les éléments d'audit.

### Profils de smile indicatifs

Pour l’Athena classique en EUR natif, le modèle `localvol` du catalogue
`athena-pricing-v1` expose deux `smile_profiles`. Les profils reproduisent
les paramètres automatiques du Pricer Structura. La pente et la courbure
manuelles du modèle doivent être nulles quand la surface est fournie.

| Profil | Identifiant | ρ | η |
|---|---|---:|---:|
| Indice | `index` | −0,80 | 1,05 |
| Actions (Stocks) | `equity` | −0,75 | 0,85 |

À chaque émission et chaque MTM, transmettre la surface complète dans
`market.vol_surface` avec `version=1`, `mode=automatic`, `profile` égal à
l’identifiant du profil, `rho`, `eta`, `shape_scale=0.04` et `max_expiry=10`.
Pour chaque maturité de `tenors` (0,25 à 10 ans), un couple de `atm_nodes`
associe la maturité à la volatilité ATM datée en fraction après ajustement.
Le profil modifie la forme du smile. Il laisse le sous-jacent et la source
de volatilité ATM inchangés. Cette hypothèse de recherche ne constitue
pas une surface de marché historique.

Le pricer valide les bornes SSVI sur tout l’horizon annoncé, puis la grille
de volatilité locale aux dates du calcul. Une ATM de 70 % sur dix ans
échoue au contrôle SSVI du profil Indice. En cas de rejet, conserver
l’erreur et la date concernée sans réduire le niveau ATM ou changer de profil.

## Ajustement de la protection à l’émission

Sur l’Athena classique en EUR natif, QISTRA peut demander un coupon plancher ou un coupon exact tout en encadrant la protection. Porter la barrière de 70 % à 85 % du fixing initial augmente le risque de perte en capital pour l’investisseur. La recherche retient la première barrière admissible, en commençant par `terms.protection_barrier` et en progressant par pas croissants. Elle inclut le plafond, même si le dernier pas est plus court.

Exemple de bloc `coupon` pour un prix cible de 98 par 100 de nominal et un coupon annuel d’au moins 5 %

```json
{
  "mode": "solve_to_target",
  "target_price": 98,
  "min_coupon": 0,
  "max_coupon": 0.20,
  "price_tolerance": 0.01,
  "barrier_adjustment": {
    "objective": "minimum",
    "target_coupon_rate": 0.05,
    "maximum_barrier": 0.85,
    "barrier_step": 0.01
  }
}
```

- En mode `minimum`, le coupon résolu doit atteindre au moins la cible. La note porte le coupon effectivement résolu.
- En mode `exact`, le prix du coupon demandé doit être à la tolérance près du prix cible. La note porte exactement le coupon demandé. Le prix est contrôlé sur les points de la grille uniquement.
- Le pas est compris entre 0,001 et 0,50. La grille comporte au maximum 101 essais. La borne maximale doit dépasser la barrière initiale, sans excéder 100 % ni le seuil de rappel. La cible annuelle reste dans les bornes du coupon.
- Le solveur conserve dans `solver.barrier_search` les réglages, les barrières initiale et choisie et la liste `trials`. Chaque essai indique la barrière, les prix aux bornes, le prix du coupon cible, le coupon résolu s’il existe et le motif de sélection ou de refus. Sans solution, le statut vaut `no_coupon_in_bounds`, le millésime et la barrière retenue sont nuls et le solveur expose les dernières bornes testées.
- Transmettre le millésime reçu tel quel à chaque MTM et constat. La protection est figée dans `vintage.terms.protection_barrier`. L’absence de `barrier_adjustment` conserve le contrat précédent.

## Évaluation par trajectoires pour Athena classique

Pour les émissions sans ajustement et les MTM de l’Athena classique SX5E en EUR, le service regroupe les trajectoires selon le premier rappel en GBM à volatilité constante et avec au plus quatre constats contractuels. À l’émission avec ajustement, cette projection s’applique aux quatre modèles du catalogue Athena classique et aux fréquences admises. Elle conserve les niveaux simulés aux seuls constats pour réutiliser les mêmes tirages pendant toute la recherche. L’activation dépend de l’empreinte du script PayScript qualifié. Une structure de script incompatible entraîne le retour au calcul général à graine inchangée.

La projection lit les mêmes trajectoires et les mêmes facteurs d’actualisation aux dates de paiement. Elle conserve le rang du coupon après les fixings passés, la priorité du rappel au constat final, l’appariement antithétique et l’ordre des additions. Les calculs de portefeuille consomment le prix, l’intervalle de confiance et les flux de rappel. L’histogramme et les quantiles restent disponibles dans les analyses du Pricer. Les tests de parité comparent les octets de chaque trajectoire actualisée, les flux et les reçus de calcul.

## Reverse Convertible à barrière européenne

Le catalogue publie le payoff `reverse-convertible-sx5e` en version `reverse-convertible-sx5e-v1` avec le modèle `constant` à l’émission et au MTM. Les mêmes routes traitent l’émission, les constats et la valorisation de ce millésime.

- Envoyer `reverse_convertible: true`, une maturité sous la forme `maturity_months` et une seule observation datée à échéance. Le format historique avec `maturity_years`, entier de 1 à 10, reste accepté en alternative. Cette observation contient le fixing effectif et son jour de paiement TARGET. Les champs communs `observation_months: 12` et `call_barrier: 1` ont une valeur conventionnelle. La `protection_barrier` est un ratio du fixing initial, au plus égal à 1.
- À maturité, le coupon par 100 vaut `100 × annual_coupon × maturity_months / 12`, quel que soit le fixing. Avec le format historique, le taux annuel est multiplié par `maturity_years`. Au seuil de protection inclus, le remboursement est de 100. En dessous du seuil, il vaut `100 × fixing_final / fixing_initial`. Il n’y a aucun constat intermédiaire.
- Sur le constat, le statut passe à `matured` et le contrôle de barrière a pour type `capital`. Le cycle de vie expose le remboursement via `redemption` et le coupon positif via `coupon_claims`. Le MTM expose les créances de type `coupon` et `redemption` séparément, y compris un remboursement à zéro. Le diagnostic `next_call` est absent.

## Capital garanti, Booster et Autocall Gear Put

Le catalogue expose `capital-guaranteed-sx5e-v1`, `booster-sx5e-v1` et `autocall-gear-put-sx5e-v1` avec le GBM (`constant`) à l’émission et au MTM. Les termes incluent un objet `payoff` identifié par le code du catalogue, sans le suffixe de version.

| `payoff.id` | Termes | Quantité à résoudre |
|---|---|---|
| `capital-guaranteed-sx5e` | `participation_strike` de 0,50 à 1,50 et `participation` de 0 à 5. | `participation` à strike fixé. |
| `booster-sx5e` | `participation` de 0 à 5 et `redemption_cap` de 1 à 3. Un cap de 1,30 représente un remboursement total maximal de 130 par 100. | `participation` à cap fixé ou `redemption_cap` à participation fixée d’au moins 0,005. |
| `autocall-gear-put-sx5e` | `put_strike` de 0,30 à 1,20 et au plus égal au seuil de rappel, `gearing` de 1 à 5 en multiple, `single_coupon` de 0 à 0,50. Seuil de rappel constant de 0,80 à 1,20. Constats trimestriels, semestriels ou annuels. | `single_coupon` en fraction du nominal, payé en une fois au rappel. |

Fournir `quote: {mode: "fixed"}` avec les termes complets pour un prix ferme. Pour résoudre une quantité, fournir `quote` avec `mode: "solve_to_target"`, `quantity`, `target_price`, `minimum`, `maximum` et éventuellement `price_tolerance` (0,01 EUR par 100 par défaut). Omettre la seule quantité à résoudre dans `terms.payoff`. Le solveur utilise la même graine, la même grille et le même marché pour toutes les valorisations. La participation du Capital garanti et le coupon du Gear Put ont un prix affine. Le Booster utilise une dichotomie et retient la borne haute si son prix est déjà dans la tolérance. Une cible inaccessible renvoie `no_parameter_in_bounds` avec les prix aux bornes. Une résolution réussie fige la valeur dans `vintage.terms.payoff` et la renvoie dans `quote_result` avec sa quantité économique et son unité.

Le Capital garanti et le Booster ont un seul constat à maturité. Utiliser les valeurs communes `observation_months: 12`, `call_barrier: 1` et `protection_barrier: .60` pour ces deux payoffs. Le Gear Put utilise sa propre grille de rappel, et `protection_barrier: .60` reste conventionnel. Toutes les dates effectives de paiement sont contrôlées selon TARGET, avec `settlement_lag` ouvrés.

Les flux suivants sont exprimés par 100 de nominal, avec `x = fixing_final / fixing_initial` pour les produits restés en vie jusqu’à maturité.

- Capital garanti. Remboursement de 100 et participation de `100 × max(x − participation_strike, 0) × participation`.
- Booster. Remboursement de `100 × min(x, 1)` et participation de `100 × min(redemption_cap − 1, participation × max(x − 1, 0))`.
- Gear Put. Au rappel, remboursement de 100 et coupon de `100 × single_coupon` quel que soit le rang du constat. Sans rappel, remboursement de `100 × [1 − min(1, gearing × max(1 − x / put_strike, 0))]` à maturité. Le diagnostic `next_call` porte sur le prochain constat et son montant brut inclut le coupon unique.

Le cycle de vie fournit le principal dans `redemption` et les gains positifs via `participation_claims` pour le Capital garanti et le Booster, ou `coupon_claims` pour le Gear Put. Le MTM expose les mêmes identifiants de flux et valeurs actuelles jusqu’au règlement. Le remboursement existe même à zéro. Les deux payoffs à échéance ont une liste de barrières vide et conservent la référence du fixing de maturité. Le Gear Put produit un contrôle de rappel à chaque constat échu jusqu’à sortie et un contrôle du strike du put à maturité en l’absence de rappel.

## Options européennes SX5E

Le catalogue expose `european-put-sx5e-v1` et `european-call-sx5e-v1` avec le GBM (`constant`). Fournir `payoff: {id, strike_ratio: K / S0}` avec l’identifiant du produit souhaité sans suffixe de version, `quote: {mode: "fixed"}` et un seul constat européen avec sa date de règlement TARGET. Les valeurs communes `observation_months: 12`, `call_barrier: 1` et `protection_barrier: .60` servent à la compatibilité du transport.

Le prix d’émission et le MTM représentent une position longue en EUR par 100 de référence au fixing initial. La prime peut être nulle. À maturité, le flux `option_payoff` est `100 × max(0, strike_ratio − fixing_final / fixing_initial)` pour le put, ou `100 × max(0, fixing_final / fixing_initial − strike_ratio)` pour le call. Le reçu de cycle de vie le conserve dans `option_settlement`, y compris à zéro, avec `redemption: null` et la référence du fixing. Le MTM expose ce même flux et sa valeur actuelle jusqu’au règlement. QISTRA applique le signe des positions et tient le collatéral dans son portefeuille.

## Mesure sur le poste Windows

Le témoin utilise quatre Athena de deux ans sur seize séances, soit 64 MTM actifs, avec `n_paths=4096`, `seed=42` et `steps_per_year=52`. La mesure inclut le démarrage des processus. Elle isole le calcul du transport HTTP et de la persistance SQLite.

| Processus | Temps | Accélération |
|---:|---:|---:|
| 1 | 24,90 s | 1,00× |
| 2 | 15,30 s | 1,63× |
| 4 | 10,72 s | 2,32× |

Les 64 résultats et reçus sont identiques pour les trois exécutions. Le débit d'un backtest QISTRA complet dépendra aussi des rolls, des données, des attentes en file et des écritures.
