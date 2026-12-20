# Feuille de route du Mark-to-Future

**Statut du chantier** · Développements suspendus après la phase 4 pour prioriser la préparation de la présentation Structura. Ce document constitue le point de reprise. Les phases 4.1 à 9 décrivent des travaux futurs.

## 1. État actuel du moteur

Le MtF Equity du Pricer valorise un produit par trajectoire et date. Il résout le Product et le deal dans leurs versions contractuelles, puis projette les spots, les constats et les états du payoff. Le mode **Q/Q** projette sous Q et revalorise sous Q. Le mode **P/Q** projette les actions sous P avec un rendement total attendu ou une prime de risque par sous-jacent. Les repricings conditionnels et le prix initial P₀ restent sous Q. Les validations de phase 4 couvrent des produits et marchés synthétiques documentés.

| Phase | Éléments qualifiés dans le périmètre des recettes |
|---|---|
| 1 | Nested Monte Carlo Q/Q et P/Q, reprise des fixings et états officiels, créances après rappel ou maturité, flux encaissés et P&L, détail apparié, comparaison A/B et diagnostics initiaux. |
| 2 | Actualisation aux dates exactes de paiement, rapprochement P₀ avec le Pricer et avec la date de valeur, courbes de dividendes forward par tranche, qualification de configurations Heston QE et LSV avec courbes déterministes, intervalles ponctuels et simultanés de tour. |
| 3 | Modes de grille alignée ou indépendante, provenance des courbes et conservation du mode Legacy pour les archives, PayScript vectorisé avec évaluateur scalaire de référence, lots adaptatifs et tirages `scenario_v1`, tests sur autocalls longs et quantiles par population. |
| 4 | GBM événementiel et repricing analytique avec contrôle d’éligibilité, covariance déterministe intégrée sur des profils ATM hétérogènes, budget propre au moteur sélectionné, compression des états de continuation, benchmark complet Athena et vérification via la file asynchrone. |

Une marque est calculée après les observations et paiements dus à la date. Un `STOP` éteint l’optionnalité. Une créance acquise à régler plus tard reste au MtM pour sa valeur actualisée. Elle rejoint les flux encaissés à sa date de paiement. La vue Valeur & P&L combine le MtM et les flux du porteur et applique le prix payé dans sa convention de date de valeur. Les populations tous scénarios, engagements non réglés, optionnalité active et scénarios réglés restent identifiables. Pour un produit en vie, la date de valorisation est l’origine du calcul résiduel. Le fixing contractuel et la date de valeur gardent leurs fonctions propres.

Les zéros continus de la courbe de taux déterminent le carry de chaque tranche et les facteurs de paiement. Les dividendes forward continus sont intégrés sur les tranches consommées depuis l’origine économique. Le passage à une date future utilise les rapports de facteurs. Le champ `curve_origin` distingue les piliers datés du contexte Legacy. Un changement de date ou d’origine doit expliciter la provenance des piliers. La réconciliation P₀ indique l’origine, la base de date de valeur, les créances acquises et la comparabilité du reçu du Pricer.

| Modèle | Périmètre MtF actuel |
|---|---|
| GBM constant ou ATM déterministe | Q/Q et P/Q, taux et dividendes déterministes. Le moteur événementiel utilise des transitions lognormales exactes et l’intégrale des covariances entre dates pour les payoffs compatibles. Il conserve les dates contractuelles, les fenêtres utiles et les dates de projection nécessaires. |
| Repricing analytique | Décomposition prouvée du payoff mono-actif en morceaux affines du spot normalisé pour flux fixes, forwards, options vanilles et digitales compatibles. Intégration de la loi conditionnelle et actualisation au règlement. Un autocall du benchmark conserve ses continuations Monte Carlo jusqu’à sa dernière période active. |
| Dupire | Grille complète, courbes déterministes dans le périmètre qualifié et nappe Q ancrée, aussi utilisée en P/Q. Les prolongations admissibles des ailes extérieures sont tracées. |
| Heston QE | Grille complète. Courbes déterministes qualifiées avec paramètres manuels admissibles. La calibration automatique signée a été qualifiée à marché plat. Le repricing reprend le facteur de variance atteint. La variance reste sous sa dynamique Q en P/Q. Voir `MTF-P0-01`. |
| LSV | Grille complète après fixing, levier Q qualifié sur le contexte et contrôle indépendant. Courbes déterministes dans les recettes amont. En P/Q, variance et levier Q conservés. Le délai et la mémoire de calibration doivent rester visibles. |
| SABR | Grille complète sous Q/Q à taux et dividendes plats dans le MtF. |

Le mode `auto` sélectionne le plan analytique démontré, le GBM événementiel admissible ou la grille complète avec un motif de repli. Une demande explicite incompatible est refusée. L’éligibilité événementielle se fonde sur le PayScript compilé. Elle exclut les dépendances à la grille telles que certains extrema, la volatilité réalisée, les lectures de spot précédent et la variable `T`. Le monitoring continu et certains traitements FX restent soumis aux gardes propres au MtF, dont le refus du quanto/compo en P/Q. Dividendes discrets, dynamiques stochastiques de taux ou de dividendes, funding MtF, risque émetteur, variance physique autonome, Greeks futurs et MtF portefeuille constituent des extensions.

### Composants et dépendances

Les chemins backend ci-dessous partent de la racine **Structura**. Les chemins d’interface et de campagne portant la mention **React** partent du dépôt **Structura-React**.

| Couche | Fichiers et responsabilités |
|---|---|
| API, job et contrat | [`api/pricing.py`](../../backend/app/api/pricing.py) résout notamment `_pricer_mtf_job`, l’admission et le détail. [`api/pricing_jobs.py`](../../backend/app/api/pricing_jobs.py) expose `/api/price/jobs/mtf`, `mtf-compare` et `mtf-drilldown` et délègue à [`core/compute/interactive.py`](../../backend/app/core/compute/interactive.py). Les schémas `MtfRequest`, `MtfComparisonRequest` et `MtfDrilldownRequest` vivent dans [`core/schemas.py`](../../backend/app/core/schemas.py). |
| Contexte et état officiel | [`core/valuation_context.py`](../../backend/app/core/valuation_context.py), [`api/inlife.py`](../../backend/app/api/inlife.py), [`core/official_history.py`](../../backend/app/core/official_history.py) et [`core/curve_origins.py`](../../backend/app/core/curve_origins.py) fournissent les termes, l’état, les entrées de marché et l’origine. Les versions, événements et hypothèses déterminent l’empreinte qui protège le rejeu du détail. |
| Orchestration de valorisation | [`core/compute/pricers/mtf.py`](../../backend/app/core/compute/pricers/mtf.py) prépare le prix initial indépendant, gère les contrôles de grille et lance le calcul. [`mtf_event_reference.py`](../../backend/app/core/compute/pricers/mtf_event_reference.py) valorise la référence du moteur événementiel. [`p0_reconciliation.py`](../../backend/app/core/p0_reconciliation.py) porte la comparabilité avec le Pricer. |
| Projection, créances et détail | [`core/payscript/mark_to_future.py`](../../backend/app/core/payscript/mark_to_future.py) contient `run_mark_to_future`, `_mtf_replay` et `_mtf_payment_args`. [`mtf_drilldown.py`](../../backend/app/core/payscript/mtf_drilldown.py) rejoue sur le même contexte. [`mtf_diagnostics.py`](../../backend/app/core/payscript/mtf_diagnostics.py) contrôle la tour, la mesure et la précision statistique. |
| Moteurs et PayScript | [`mtf_modes.py`](../../backend/app/core/payscript/mtf_modes.py) sélectionne le moteur et estime sa charge. [`exact_event_gbm.py`](../../backend/app/core/payscript/exact_event_gbm.py), [`mtf_analytical.py`](../../backend/app/core/payscript/mtf_analytical.py) et [`diffusion.py`](../../backend/app/core/payscript/diffusion.py) fournissent les transitions ou le repricing. La grille, les taux et l’évaluation reposent sur `mc_axis.py`, `rates.py`, `parser.py`, `evaluation.py` et `batch_evaluation.py` dans le même dossier. |
| Lots, aléa et admission | [`mtf_execution.py`](../../backend/app/core/payscript/mtf_execution.py) porte les lots et les sous-séquences. Avec `scenario_v1`, les tirages inner sont indexés par graine, horizon, scénario et famille brownienne. Une modification de lot ou la sortie d’un scénario voisin ne les décale pas. [`compute_budget.py`](../../backend/app/core/compute_budget.py) fournit les plafonds communs. |
| React | `src/legacy-core/stores/pricing/mtf.js` soumet et rejoue les requêtes. `src/features/pricer/results/` contient `MtfTab.tsx`, `MtfNumericalDiagnostics.tsx`, `MtfDrilldownModal.tsx`, `MtfCharts.tsx`, `MtfValuePanel.tsx` et les adaptateurs de données. Le parcours Vue historique et les autres consommateurs de l’évaluateur restent des surfaces de compatibilité. |

La propriété de la tour sous Q/Q rapproche P₀ de la moyenne du MtM et des paiements déjà réalisés, tous actualisés à l’origine du MtF. Le diagnostic utilise la covariance des contributions appariées, distingue le bruit inner et tient compte de l’incertitude indépendante de P₀. Il publie les intervalles par date, une bande simultanée et les effectifs utiles à la lecture des queues. Sous P/Q, l’écart à P₀ reflète notamment la mesure de projection. Pour les comparaisons de modèles, la provenance précise si les dates et les chocs sont appariés.

### Référence de performance et de non-régression

Athena mono-actif à 5 ans, fixing et spot 100, volatilité 20 %, taux 2,50 %, dividende continu 3 %, rappel annuel à 100 %, coupon cumulé 8 % l’an et protection européenne à 60 %. Les 20 marques sont trimestrielles. P₀ est calculé avec 100 000 chemins indépendants par graine. Poste Intel i7-9700 à 3 GHz sous Windows, Python 3.11.13, NumPy 1.26.4 et SciPy 1.11.4. Les essais directs chronomètrent le traitement moteur. L’essai en file ajoute la mise en attente et le transport du résultat.

| Cas phase 4 | Mesure |
|---|---|
| Q/Q exact, graines 42, 137 et 8047, 10 000 × 1 000 × 20 | Médiane moteur **35,17 s**, min–max 34,86–35,68 s. Pic RSS maximal d’un processus **356,27 Mio**. Les trois graines passent le contrôle simultané aux vingt dates. |
| P/Q exact, ERP 5 %, mêmes dimensions et graines | Médiane **32,74 s** dans la campagne optimisée, puis rejeu de la graine 42 sous le budget final en **31,27 s** avec la même empreinte financière. P₀ identique au Q/Q pour chaque graine. |
| File réelle Q/Q, graine 42 | **45,60 s** au total, 2,77 s en attente, 42,84 s côté worker, encodage et transport. Pic RSS cumulé **713,28 Mio**. P₀ 95,0895 %, 98,936 millions de continuations effectives, empreinte identique à l’exécution directe. |
| Q/Q exact avec 20 dates, 128 × 64 / 1 000 × 256 / 5 000 × 512 | Médianes **0,41 / 1,91 / 12,30 s**. La grille complète est refusée à 5 000 × 512 et à 10 000 × 1 000 sur cette recette. |

La référence de phase 4 a fait passer **1 014 tests backend**, dont 45 nouveaux contrôles, puis rejoué ces 45 tests après copie vers Structura. **220 tests React**, TypeScript et les builds de production React et Vue passent. Chrome a vérifié le repricing analytique automatique et le GBM exact forcé, l’éventail, la vue Valeur & P&L et le détail sur une instance isolée. Les modèles de repli Dupire, Heston standard, SABR et LSV ont reproduit les empreintes financières de leurs cas de contrôle. Les temps des modèles de repli sont des mesures ponctuelles.

## 2. Anomalies résiduelles et priorités P0

### MTF-P0-01 · Instabilité du Heston QE aux faibles valeurs de vol de vol

- **Reproduction et preuve** · Dans les sorties `fallbacks-original-baseline.json` et `fallbacks-final-candidate.json`, cas `heston_near_zero_vol_of_vol`. Call ATM de 0,55 an, taux 2,5 %, dividende 1 %, `v0 = theta = 0.0625` (volatilité de 25 %), `kappa = 2`, `rho_h = -0.4`, `xi = 1e-8` et graine 42. Le prix observé sur les deux versions atteint environ `4,42 × 10²³ %`, contre environ **7,7311 %** pour l’oracle à variance déterministe du cas. Le cas standard de contrôle utilise `xi = 0.15`.
- **Cause et impact** · Dans `diffusion.py`, le plancher du ratio de dispersion `psi` du QE introduit une dispersion numérique dans la variance. La reconstruction du terme corrélé du log-spot amplifie cette erreur par `rho_h / xi`. L’explosion des prix perturbe les distributions et les sensibilités dans cette zone.
- **Acceptation future** · Vérifier, dans le pricer et le MtF, la convergence continue vers la limite de variance déterministe, y compris si `v0 != theta`. Comparer prix, forward et variance du log-spot à un oracle, sur une grille de `xi` incluant le cas pathologique, avec corrélations positives, nulles et négatives. Garder la contribution brownienne du spot dans la limite. Rejouer les cas Heston ordinaires appariés et les consommateurs de la diffusion touchée.

### MTF-P0-02 · Sous-estimation de la mémoire du P₀ Legacy

- **Reproduction et preuve** · Athena Legacy dans `legacy-standard-q.json`, 1 000 × 256, 20 dates, 100 000 chemins indépendants P₀, mesure du processus sur les graines de référence. **537,6 Mio estimés** pour environ **2,7 Gio de RSS** observés. Le profil cible 10 000 × 1 000 avait séparément été refusé sur la charge.
- **Cause et impact** · Le pic réel de la référence sur grille complète dépasse l’estimateur d’admission. Les plafonds serveur de 2 Gio estimés et d’un milliard d’unités de travail constituent des gardes d’admission. L’attribution précise du pic entre tenseurs de diffusion, antithétiques, évaluation, réduction et transport reste à profiler. Des jobs admis peuvent consommer plus de mémoire que prévu et affecter les autres calculs ou s’interrompre.
- **Acceptation future** · Isoler l’allocation de P₀ et le RSS individuel et cumulé, à froid et à chaud, avec et sans antithétiques, puis sur plusieurs tailles de grilles, de paniers et de files. Dimensionner le pic simultané ou borner les lots P₀. Vérifier l’admission et le refus autour du plafond, la stabilité de la référence aux tailles de lots, l’absence de baisse implicite du nombre de chemins et la compatibilité des reçus et prix Legacy.

### MTF-P0-03 · Origine de la variable temporelle PayScript `T`

- **Reproduction et preuve** · `backend/tests/test_exact_event_gbm_phase4.py::test_contract_time_reads_are_excluded_till_clock_semantics_are_reconciled`. `AT MATURITY` puis `PAY T` pour une échéance d’un an, avec taux et volatilité nuls et une marque à 0,25 an. Le payoff complet lit un an et le MtF Legacy publie 75 % à la première marque. Le moteur événementiel exclut cette lecture.
- **Cause et impact** · Le rebasage de l’échéancier résiduel fait lire à l’évaluateur un temps de 0,75 an. Un payoff dont le montant dépend de l’horloge peut changer en cours de vie. Le sens métier de `T` doit être établi avant correction.
- **Acceptation future** · Spécifier les horloges contrat, valeur et calcul résiduel. Définir le traitement des scripts sauvegardés et des reçus puis tester les échéances, constats intermédiaires, fixings futurs, appels d’état réalisé, paiements et le rejeu du détail. Le cas déterministe doit réconcilier P₀, éventail, mark natif compatible et détail sur la convention retenue. Rouvrir l’éligibilité événementielle uniquement après preuve de parité.

### Autres observations documentées

| Suivi | Preuve et portée | Validation à la reprise |
|---|---|---|
| `MTF-41-04` · LSV à faible effectif | Phase 2, graine 42 à 0,285 an, écart de tour de −166,26 pb en aperçu, `z = −2,81`. Les trois graines passent la bande simultanée à 320 × 192, avec des alertes ponctuelles restantes pour la graine 42. En phase 4, la comparaison ponctuelle LSV à 6,26 s puis 7,35 s appelle une campagne contrôlée. | Répéter par graine, grille, taille, cache et calibrage. Isoler la variance de P₀, des marks et de la qualification du levier. Toute dérive persistante doit être expliquée avant d’élargir le périmètre. |
| `MTF-41-04` · Phoenix 8 ans et queues | Phase 3, graine 8047 à 104 pas/an et faible budget, score maximal 2,932. À 512 × 128, les grilles 52/104 passent avec des scores 1,824/0,885. Des percentiles extrêmes peuvent rester mal identifiés après de nombreux rappels. | Refaire des tirages appariés par horizon et par population. Suivre la précision du repricing, les intervalles par rang et la couverture des queues sur plusieurs graines. |
| `MTF-41-05` · Reprise d’un job interrompu | La file fournit état, progression, échéance et annulation. Aucun point de reprise persistant interne au calcul MtF n’est documenté. | Si la durée des calculs futurs le justifie, reprendre depuis un point vérifié en conservant l’état financier et l’aléa, sans doublon de contribution ou de sortie. |

L’écart phase 1 d’environ 6,76 pb sur l’actualisation hors grille du forward a été traité en phase 2. Les quatre écarts de rejeu causés par la taille des lots historiques ont été corrigés dans la recette de phase 3. La comparaison historique 59/54 pas a donné lieu à un contrôle indépendant sur grille et chocs alignés. Les écarts entre reçus hétérogènes restent à qualifier selon la provenance. La [proposition historique d’un scénario isolé à taux plat](pricing/MTF_SCENARIO_TAUX_PLAT_A_ETUDIER.md) est une option d’interface différée, à réexaminer selon la matrice de modèles actuelle.

## 3. Phase 4.1 · Finalisation des optimisations

- **Parallélisation interne** · Partir de l’allocateur de lots actifs actuel. Distribuer dynamiquement les lots sur les cœurs en gardant un identifiant stable de scénario et une réduction dans un ordre défini. Mesurer les coûts de transfert, la contention mémoire et la latence. Conserver un budget global d’admission et des réservations par worker qui incluent P₀, outer, inner, états, repli scalaire, calibration et transport. Préserver la progression et l’annulation de la file.
- **Qualification de la répartition** · Le pilote phase 4 à un seul horizon Athena a mesuré 1,971 s, 1,254 s et 1,082 s avec 1, 2 et 4 threads. Les marques ont la même empreinte sur les neuf passages. Le code de production exécute un job MtF dans un worker. Refaire le benchmark complet en variant workers, interruptions et taille de lot. Contrôler marques, flux, états et diagnostics à l’identité ou à la tolérance publiée pour les réductions.
- **Réduction de variance** · Étudier Sobol randomisé avec scrambles indépendants, ordre brownien de type Brownian Bridge sur grilles irrégulières et paniers corrélés, antithétiques et variables de contrôle calculées sous la bonne mesure. Conserver des pilotes indépendants pour ajuster les coefficients de contrôle ou une estimation séparée. Le Monte Carlo pseudo-aléatoire actuel reste la référence. Les antithétiques déjà utilisés pour le prix de référence se traitent par paires. Les gains constatés en phase 4 sur quatre spots d’un seul horizon concernent le repricing local.
- **Qualification sur autocalls complets** · Comparer à coût égal en chemins et en temps, sur Athena, Phoenix mémoire, worst-of et cas comportant des barrières proches. Mesurer biais, RMSE, taux de rappel, flux, prix, tour et quantiles par population. Calculer l’IC Sobol sur les réplications randomisées. Tester la stabilité des résultats et du replay selon graine, lot et workers avant toute activation dans le moteur livré.
- **Benchmarks Dupire, Heston et LSV** · Préparer des cas mono et multi-actifs, plats et courbés lorsque compatibles, avant ou après fixing selon les gardes. Publier le coût du levier et de la calibration à froid et à chaud avec temps d’attente, de simulation, de PayScript et RSS. La résolution des anomalies P0 conditionne les comparaisons aux frontières de domaine.

## 4. Phase 5 · Mark-to-Future portefeuille

**Architecture cible** · Créer un générateur de marché commun avec instantané daté, ordre stable des facteurs et scénarios outer identifiables sur un calendrier maître. Unionner les dates de restitution et les calendriers contractuels, en conservant chaque convention locale de calendrier, fixing et paiement. Gérer plusieurs sous-jacents corrélés, produits et générations d’autocalls. Chaque Product conserve sa version, ses niveaux initiaux, son état de mémoire, ses flux acquis et son évaluateur PayScript. L’architecture doit pouvoir lire les positions de portefeuille existantes et figer sens de position, quantités, nominaux et devise de chacun à l’entrée du run.

La mutualisation des continuations inner est possible lorsqu’un même nœud de marché, une même mesure de pricing, des facteurs et paramètres compatibles ainsi que des dates observées cohérentes permettent une diffusion commune. Les échantillons partagés conservent leur structure de corrélation. Chaque produit conditionne ensuite sa propre valorisation sur son historique contractuel. Les groupes incompatibles gardent des continuations dédiées. Toute optimisation de grille doit être validée contre les trajectoires et flux de la référence produit.

**Consolidation** · Produire une valeur par scénario et date dans la devise de référence avec une convention FX explicite. Réconcilier le ledger des flux encaissés, créances et engagements avec la projection de NAV et la distribution du P&L. Définir le signe du P&L, la base d’investissement, le traitement du cash, des coupons, des frais et l’hypothèse de réinvestissement. Calculer la VaR et l’Expected Shortfall sur la distribution agrégée, selon un horizon, une devise, un niveau de confiance et une mesure identifiés. Sous P/Q, tracer les hypothèses P retenues. Étudier concentrations par actif, maturité, contrepartie et millésime, contributions au risque, diversification et risque de réinvestissement.

| Taille de recette | Objectif de benchmark |
|---|---|
| 10 produits | Réconcilier chaque produit et la somme par scénario avec des valorisations indépendantes calculées sur les mêmes états de marché. Couvrir les positions signées, les poids, les devises et une créance différée. |
| 50 produits | Étendre la recette à plusieurs facteurs corrélés, dates et générations. Comparer les continuations mutualisées aux continuations dédiées à même grille et mêmes chocs. |
| 100 produits | Mesurer P&L, VaR/ES, contributions et queues avec un oracle synthétique contrôlable. Publier les temps par étape, RSS, effet de la concurrence et coût du stockage des sorties. |
| 500 produits | Valider montée en charge, annulation et refus contrôlé autour des budgets, puis vérifier un échantillon de produits, de scénarios et les agrégats. Comparer aux tailles inférieures sur une configuration documentée. |

L’API Portefeuilles expose déjà les positions et leurs agrégats courants. Le CCR clean GBM construit déjà un outer joint pour plusieurs deals, sur une union de dates et une matrice de corrélation contrôlée, avec réinjection des scénarios par deal. Ce parcours traite l’exposition CCR dans une seule devise. La validation de la NAV, de la VaR et de la diversification du futur MtF exige un ledger portefeuille et une politique de devise adaptés. [API Portefeuilles](../../backend/app/api/portfolios.py) · [Service CCR](../../backend/app/core/ccr/service.py) · [Architecture CCR](pricing/CCR_IMPLEMENTATION_2026-09-28.md)

## 5. Phase 6 · Forward Greeks

- Calculer au nœud extérieur les **Forward Delta, Gamma, Vega, Theta et Rho**, ainsi que les sensibilités dividendes et corrélations. Fixer la définition et l’unité de chaque perturbation. Distinguer une perturbation du spot d’un changement des fixings historiques, le Vega de surface de toute recalibration, le rho de taux du spread et le passage du temps d’un événement contractuel.
- Appliquer des bumps compatibles avec les courbes et la matrice de corrélation, avec chocs communs entre repricings Q, taille de bump documentée et contrôles sur plusieurs pas. Traiter les discontinuités près des barrières, la date de rappel et les créances. Préciser si l’on mesure une sensibilité conditionnelle à l’état ou un changement de la distribution des états.
- Publier les distributions à chaque horizon et agréger scénario par scénario après conversion en unités économiques et en devise. Réconcilier les besoins de couverture en sous-jacents ou instruments définis, selon côté du book, tailles, liquidité et contraintes retenues. Valider sur vanilles à formule, créances, produits rappelés et worst-of, puis comparer l’agrégat au repricing autour du book entier sur les mêmes facteurs.

## 6. Phase 7 · Méthodes d’accélération avancées

Évaluer séparément Least Squares Monte Carlo, régression conditionnelle, proxys de prix et surfaces de valorisation précalculées. Construire des états explicites comprenant mémoire, maturité, niveaux et variables de marché nécessaires. Versionner les variables, grilles et jeux d’entraînement. Réserver des scénarios hors échantillon, avec ciblage des barrières, rappels, états rares, paniers et surfaces stressées. Tester les masses ponctuelles et les ruptures, les sorties de domaine et un retour traçable à la référence.

Comparer chaque méthode au Nested Monte Carlo de référence à budget et précision documentés. Publier biais, erreur globale et sur les queues de P&L et d’ES, erreur de rappel, flux, temps total, coût d’entretien et empreinte mémoire. Évaluer une accélération GPU seulement après profilage des facteurs dominants, en incluant les transferts, la précision, la portabilité et la reproductibilité. L’admissibilité d’un proxy pour un usage de projection ou de stress devra être décidée à partir des seuils métier et de la qualification correspondante.

## 7. Phase 8 · Gestion dynamique

- Joindre un moteur de décisions datées à la projection de portefeuille. Simuler les stratégies de couverture à fréquence définie, avec contraintes de liquidité, délai d’action, tailles et coûts de transaction. Les décisions utilisent l’information disponible à la date de simulation. Contrôler les positions, le cash, les couvertures et les frais après chaque transition.
- Attribuer le P&L selon les facteurs de risque et les flux, avec un résidu identifiable et un rapprochement jusqu’à la NAV. Gérer les coupons, l’encaissement des rappels, le réinvestissement du cash et le renouvellement des autocalls selon des règles de budget, timing, capacité, termes et conditions de marché. Comparer scénario sans renouvellement, règles de roll et réinvestissement variable sur les mêmes tirages.
- Définir séparément le coût de financement du book, la convention de valorisation, le spread de crédit émetteur et les événements de défaut ou de recouvrement. Valider les actualisations, créances et positions en cas de défaut sous une politique explicite. Les dynamiques physiques de volatilité exigent une convention P documentée et une qualification propre, avec repricing sous Q au même nœud de marché. Mesurer leur impact sur le risque, la volatilité de couverture et les queues.

## 8. Phase 9 · Intégration avec QISTRA

L’API de recherche Athena SX5E offre déjà des termes et échéanciers, du pricing d’émission et du MtM par millésime sur instantanés et fixings datés. QISTRA détient le calendrier et les décisions de roll, les poches et le cash de la stratégie de recherche. Le raccordement prospectif doit figer la version des termes, des règles d’indice, du jeu de données et de la provenance de marché, en réutilisant le référentiel commun avant de demander des données nouvelles. La procédure de reprise de ce référentiel est dans `docs/operations/QISTRA_STRUCTURA_REPRISE_REFERENTIEL.md` du dépôt QISTRA. [API de recherche Athena SX5E](pricing/ATHENA_INDICES_RESEARCH_API.md) · [Référentiel de marché commun](../../backend/app/services/common_market.py)

Étendre cette séparation au MtF en liant une projection Structura à une spécification de stratégie QISTRA. Simuler les générations de produits et les renouvellements dans la trajectoire selon les règles de sélection, de taille, de liquidité et de calendrier. Permettre l’analyse prospective d’indices, de fonds et d’ETF d’autocalls, avec composantes, cash, frais et réinvestissements traçables. Contrôler la cohérence avec le backtest en injectant les mêmes fixings, termes et règlements sur des séances de contrôle. Le calcul historique et la projection prospective gardent leur provenance et leurs mesures. Toute qualification opérationnelle ou de production constitue un contrôle distinct du module de recherche.

## 9. Backlog opérationnel

Les priorités expriment un ordre proposé pour la reprise. **P0** traite les défauts de prix et d’admission, **P1** la fiabilité et les blocs structurants, **P2** les extensions métier et **P3** les explorations à rendement incertain. La complexité est indicative.

| Identifiant | Phase | Fonctionnalité | Priorité | Statut | Dépendances | Complexité | Critères d’acceptation | Fichiers ou composants concernés |
|---|---|---|---|---|---|---|---|---|
| MTF-BASE-01 | 1–3 | Rejeu contractuel mono-produit, courbes et diagnostics | P1 | Terminée et qualifiée | Product, fixings, calendrier | Élevée | États, créances, prix et détail réconciliés sur le périmètre documenté | `valuation_context.py`, `mark_to_future.py`, `mtf_drilldown.py` |
| MTF-BASE-02 | 4 | GBM événementiel, analytique et sélection | P1 | Terminée et qualifiée | MTF-BASE-01 | Élevée | Parité aux oracles, identité du replay, refus ou repli motivé, benchmark répliqué | `exact_event_gbm.py`, `mtf_analytical.py`, `mtf_modes.py` |
| MTF-P0-01 | 4.1 | Limite Heston QE à faible `xi` | P0 | À corriger | Oracle déterministe et contrôle standard | Élevée | Prix, moments et trajectoires stables selon le plan du §2 | `payscript/diffusion.py`, pricer et MtF |
| MTF-P0-02 | 4.1 | Mémoire de P₀ Legacy et file | P0 | À corriger | Profil des allocations et tailles maximales | Élevée | Pic estimé réconcilié au RSS, refus vérifié et empreintes préservées | `compute_budget.py`, `compute/pricers/mtf.py`, `interactive.py` |
| MTF-P0-03 | 4.1 | Horloges PayScript et `T` en continuation | P0 | À corriger | Convention métier et compatibilité des archives | Élevée | `PAY T` réconcilié sur contrat, résiduel, marque et détail | `parser.py`, `evaluation.py`, MtF, drilldown |
| MTF-41-01 | 4.1 | Lots dynamiques et plusieurs workers au sein d’un job | P1 | Expérimentale | MTF-P0-02, pilote un horizon | Élevée | Rejeu stable selon workers et lots, gain bout en bout mesuré, annulation testée | `mtf_execution.py`, `mtf_modes.py`, `interactive.py` |
| MTF-41-02 | 4.1 | Sobol randomisé et pont brownien | P1 | Expérimentale | Ordre de facteurs et grilles, référence IID | Élevée | Scrambles indépendants, IC correct, comparaisons autocalls et queues à coût égal | Générateurs MtF, `qualify_mtf_variance_phase4.py` |
| MTF-41-03 | 4.1 | Antithétiques et variables de contrôle en continuation | P1 | Expérimentale | Contrôles sous Q et appariement | Moyenne | Paire ou pilote traité correctement, variance et biais mesurés sur l’éventail complet | `mtf_execution.py`, repricing et campagnes |
| MTF-41-04 | 4.1 | Qualifier Dupire, Heston, LSV et queues sur produits longs | P1 | Implémentée mais partiellement qualifiée | MTF-P0-01, oracles et jeux gelés | Élevée | Campagne multi-graines, comparaison chaud/froid, suivi des alertes de tour et quantiles | `local_vol.py`, `diffusion.py`, `lsv_leverage.py`, diagnostics |
| MTF-41-05 | 4.1 | Reprise persistante interne au job, si le besoin est établi | P2 | À développer | MTF-41-01, état de job et stockage | Élevée | Stop/reprise reproduit un run continu de même empreinte | File interactive et orchestration MtF |
| MTF-50-01 | 5 | Scénarios communs, facteurs et calendriers mutualisés | P1 | À développer | MTF-P0-03, positions et marchés figés | Très élevée | Additivité 10 produits, corrélations et dates exactes, paliers 10/50/100/500 | Portefeuilles, générateur partagé, versions Product |
| MTF-50-02 | 5 | Mutualiser les continuations financièrement compatibles | P1 | À développer | MTF-50-01, MTF-41-01 | Très élevée | Équivalence financière et états individuels réconciliés en présence de groupes incompatibles | Continuations, PayScript, contrôles d’éligibilité |
| MTF-50-03 | 5 | NAV, P&L, cash-flows, VaR/ES et concentrations | P1 | À développer | MTF-50-01, devise, quantité et convention cash | Élevée | Sommes par scénario et date, oracles de VaR/ES et attribution des concentrations | Portefeuilles et restitution de risque |
| MTF-60-01 | 6 | Forward Delta, Gamma, Vega, Theta, Rho, dividendes et corrélations | P2 | À développer | MTF-P0-03, repricing conditionnel et bumps | Très élevée | Oracles, stabilité des bumps et traitement du rappel/fixing | `payscript/greeks.py`, état MtF, courbes |
| MTF-60-02 | 6 | Distributions et couvertures agrégées | P2 | À développer | MTF-60-01, MTF-50-03 | Élevée | Greeks du book réconciliés, besoins de couverture en unités négociables | Risque de portefeuille et simulation |
| MTF-70-01 | 7 | LSMC, régression, proxys et surfaces précalculées | P2 | À développer | Référence MtF complète et jeux hors échantillon | Très élevée | Biais, queues, coût et domaine d’emploi qualifiés face au Nested MC | Repricing conditionnel, banc de validation |
| MTF-70-02 | 7 | Étude GPU | P3 | À développer | Profilage et baseline CPU | Élevée | Gain bout en bout après transferts, précision et mémoire vérifiées | Diffusion, PayScript et banc de performance |
| MTF-80-01 | 8 | Couverture, coûts de transaction et attribution du P&L | P2 | À développer | MTF-60-02 et MTF-50-03 | Très élevée | Trajectoires de positions et cash réconciliées, P&L explicable | Portefeuille, Greeks, backtest de couverture |
| MTF-80-02 | 8 | Réinvestissement et renouvellement des autocalls | P2 | À développer | MTF-50-03 et règles de roll | Très élevée | Flux, dates et générations reproductibles, décision causale | Portefeuille, calendrier, pricer d’émission |
| MTF-80-03 | 8 | Funding, crédit émetteur et dynamique physique de volatilité | P2 | À développer | Mesures et contrôles P/Q, politique crédit et funding | Très élevée | Absence de double comptage, stress défaut et limites P/Q contrôlés | Courbes, contexte de risque, état des créances |
| MTF-90-01 | 9 | Indices, stratégies, fonds et ETF d’autocalls prospectifs dans QISTRA | P2 | À développer | MTF-50-03, MTF-80-02, références de marché communes | Très élevée | Rejeu causal des rolls et rapprochement historique/prospectif sur les mêmes entrées | `api/structured_indices.py`, moteur MtF et connecteur QISTRA |

### Pointage de la reprise

- [x] Consigner la référence et les limites de phase 4.
- [ ] MTF-P0-01 · Limite Heston
- [ ] MTF-P0-02 · Mémoire Legacy
- [ ] MTF-P0-03 · Horloges PayScript
- [ ] MTF-41-01 à 05 · Clôturer les contrôles de phase 4.1
- [ ] MTF-50-01 à 03 · Valider les paliers portefeuille 10, 50, 100 et 500
- [ ] MTF-60-01 et 02 · Qualifier les Forward Greeks
- [ ] MTF-70-01 et 02 · Évaluer les accélérations avancées
- [ ] MTF-80-01 à 03 · Qualifier la gestion dynamique
- [ ] MTF-90-01 · Qualifier le raccordement prospectif QISTRA

## 10. Procédure de reprise

1. Lire [`AGENTS.md`](../../AGENTS.md), [`CLAUDE.md`](../../CLAUDE.md), les quatre rapports et les modules concernés. Vérifier la révision Git, les changements locaux et la disponibilité des artefacts dans les deux dépôts. Les rapports et scripts de recette se trouvent dans **Structura-React**.
2. Figer les cas synthétiques, versions de Product, états officiels, paramètres, courbes, origines, conventions de paiement, mesures, graines et versions Python/NumPy/SciPy. Travailler dans une recette isolée sous `.runtime`. Préserver la base principale `backend/data/structura.db` et les résultats des campagnes d’origine.
3. Reproduire le défaut ou le coût initial. Comparer marks, créances, cash réglé et états chemin par chemin à chocs appariés lorsque les grilles le permettent. Contrôler la tour sous Q/Q, l’invariance de P₀ à la mesure outer et l’effet de graines et budgets distincts. Mesurer l’attente, le moteur, le transport et les pics RSS séparément.
4. Après une future correction autorisée, exécuter les tests ciblés depuis la racine du moteur. Préserver la compatibilité des requêtes historiques sans `engine_mode`, des reçus et des consommateurs KID, CCR, Greeks, suivi de deals et backtests selon le périmètre modifié. La suite backend entière suit l’autorisation prévue par `CLAUDE.md`. Une intervention de documentation seule ne déclenche aucun de ces tests.

### Rapports et données à consulter

| Référence dans Structura-React | Utilité |
|---|---|
| `docs/projects/pricing/RECETTE_MARK_TO_FUTURE_EQUITY.md` | Phase 1, Product et fixings, conventions, vues et créances. |
| `docs/projects/pricing/QUALIFICATION_MARK_TO_FUTURE_EQUITY_PHASE_2.md` | Paiements exacts, réconciliation P₀, modèles et courbes, LSV et tour. |
| `docs/projects/pricing/QUALIFICATION_MARK_TO_FUTURE_EQUITY_PHASE_3.md` | Origine des courbes, grilles, vectorisation, séquences et cas longs. |
| `docs/projects/pricing/QUALIFICATION_MARK_TO_FUTURE_EQUITY_PHASE_4.md` | Éligibilité, état livré, limites, benchmarks et preuves. |
| `.runtime/mtf-phase4-results/` | `benchmark-summary.json`, `exact-target-q-final.json`, `exact-target-p.json`, `exact-target-p-final-42.json`, `target-real-queue.json`, `workers.json`, `checkpoint-threads-athena.json`, `variance.json`, `legacy-standard-q.json`, `fallbacks-*.json`, traces Chrome et journaux. Répertoire local de campagne à retrouver ou reconstruire si absent. |

Les scripts précédents restent disponibles dans `scripts/` de Structura-React. `benchmark_mtf.py` couvre les cas phase 1. `qualify_mtf_phase2.py` couvre les contrôles par modèle, dont Heston et LSV. La phase 3 fournit `qualify_mtf_grid_phase3.py`, `benchmark_payscript_phase3.py`, `qualify_mtf_long_phase3.py` et `qualify_mtf_variance_phase3.py`.

### Commandes de référence pour une future reprise

Depuis la racine de **Structura**, activer l’environnement Python du projet. Adapter le chemin relatif du dépôt voisin si les deux copies ne sont pas côte à côte. Créer un nouveau répertoire de résultats local à chaque campagne.

```powershell
$react = (Resolve-Path ../structura-react).Path
$scripts = Join-Path $react 'scripts'
$out = Join-Path (Get-Location).Path '.runtime/mtf-reprise'
New-Item -ItemType Directory -Force $out | Out-Null
$env:STRUCTURA_DATA_DIR = Join-Path $out 'data-isolee'
python -B -m pytest -q -p no:cacheprovider --basetemp=.runtime/pytest-mtf-cible backend/tests/test_exact_event_gbm_phase4.py backend/tests/test_mtf_analytical_phase4.py backend/tests/test_mtf_modes_phase4.py
python -B "$scripts/qualify_mtf_complementary_phase4.py" --fallbacks-only --modes auto --seed 42 --output "$out/heston-fallbacks.json"
python -B "$scripts/qualify_mtf_phase4.py" --mode exact_event_gbm --tier target --seeds 42 137 8047 --cold --warmup --output "$out/exact-target-q.json"
python -B "$scripts/qualify_mtf_phase4.py" --mode exact_event_gbm --tier target --seeds 42 137 8047 --measure P/Q --cold --warmup --output "$out/exact-target-p.json"
python -B "$scripts/qualify_mtf_phase4.py" --tier target --seeds 42 --queue-workers 1 --output "$out/target-real-queue.json"
python -B "$scripts/qualify_mtf_phase4.py" --mode legacy_full_grid_mc --tier standard --seeds 42 137 8047 --output "$out/legacy-standard-q.json"
python -B "$scripts/qualify_mtf_complementary_phase4.py" --modes legacy_full_grid_mc exact_event_gbm auto analytical_repricing --output "$out/complementary.json"
python -B "$scripts/qualify_mtf_variance_phase4.py" --output "$out/variance.json"
python -B "$scripts/benchmark_mtf_checkpoint_phase4.py" --mark 1.25 --workers 1 2 4 --output "$out/checkpoint-threads-athena.json"
```

Le périmètre de qualification backend de phase 4 est défini dans `.runtime/mtf-phase4-results/candidate-suites.txt` de Structura-React. Pour le rejouer sur une copie de recette autorisée, passer cette liste de chemins à pytest depuis la racine backend et conserver le journal. Ce périmètre ciblé large se distingue de la suite backend entière. Pour une future modification React, les tests ciblés sont `tests/unit/pricer-mtf-tab.test.tsx`, `tests/unit/charts.test.tsx`, `tests/unit/mtfValueData.test.ts` et `tests/unit/pricer-mtf-preview.test.ts`. Sur un changement d’écran, compléter par le build et une recette Chrome sur instance isolée.
