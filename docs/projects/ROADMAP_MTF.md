# Feuille de route du Mark-to-Future

**Statut du chantier** · La phase 4 est livrée et le lot 1 traite ses trois défauts P0. L’audit du 20 décembre 2026 et sa preuve de concept documentent les phases 4.1 à 9 et leurs critères de qualification.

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

## 2. Correctifs P0 du lot 1

### MTF-P0-01 · Instabilité du Heston QE aux faibles valeurs de vol de vol

- **Reproduction et preuve** · Dans les sorties `fallbacks-original-baseline.json` et `fallbacks-final-candidate.json`, cas `heston_near_zero_vol_of_vol`. Call ATM de 0,55 an, taux 2,5 %, dividende 1 %, `v0 = theta = 0.0625` (volatilité de 25 %), `kappa = 2`, `rho_h = -0.4`, `xi = 1e-8` et graine 42. Le prix observé sur les deux versions atteint environ `4,42 × 10²³ %`, contre environ **7,7311 %** pour l’oracle à variance déterministe du cas. Le cas standard de contrôle utilise `xi = 0.15`.
- **Cause et impact** · Dans `diffusion.py`, le plancher du ratio de dispersion `psi` du QE introduit une dispersion numérique dans la variance. La reconstruction du terme corrélé du log-spot amplifie cette erreur par `rho_h / xi`. L’explosion des prix perturbe les distributions et les sensibilités dans cette zone.
- **Correction** · Le tirage QE reste stable quand sa dispersion conditionnelle tend vers zéro. Le pas spot utilise la variance intégrée conditionnelle en régime quasi déterministe et conserve les deux composantes browniennes. Dans la transition, une compensation par le moment conditionnel QE maîtrise le drift du forward. La compensation s’applique aussi lorsque l’estimation de l’erreur de drift liée au pas et à la vitesse de retour à la moyenne dépasse son seuil. Le calcul historique est conservé hors des zones activées.
- **Recette** · Le call témoin à `xi = 10⁻⁸` revient à **7,7076 %** avec un intervalle **[7,6474 %, 7,7678 %]** qui contient l’oracle **7,7311 %**. Les tests comparent la limite de variance déterministe, les Greeks, le prix et le détail MtF, avec `v0 != theta` et plusieurs corrélations. Des témoins de transition à 52 et 104 pas/an, avec corrélation jusqu’à ±0,98 et retour à la moyenne jusqu’à 40, contrôlent le forward. [Tests Heston](../../backend/tests/test_heston_near_deterministic.py)

### MTF-P0-02 · Sous-estimation de la mémoire du P₀ Legacy

- **Reproduction et preuve** · Athena Legacy dans `legacy-standard-q.json`, 1 000 × 256, 20 dates, 100 000 chemins indépendants P₀, mesure du processus sur les graines de référence. **537,6 Mio estimés** pour environ **2,7 Gio de RSS** observés. Le profil cible 10 000 × 1 000 avait séparément été refusé sur la charge.
- **Cause et impact** · Le pic réel de la référence sur grille complète dépasse l’estimateur d’admission. Les plafonds serveur de 2 Gio estimés et d’un milliard d’unités de travail constituent des gardes d’admission. L’attribution précise du pic entre tenseurs de diffusion, antithétiques, évaluation, réduction et transport reste à profiler. Des jobs admis peuvent consommer plus de mémoire que prévu et affecter les autres calculs ou s’interrompre.
- **Correction** · Le P₀ réutilise les trajectoires et évalue le payoff par tranches. La graine, les paires antithétiques, l’ordre des trajectoires et les réductions restent identiques. L’admission API et la garde du worker dimensionnent les allocations denses et la matrice de travail par tranche. La comparaison A/B réserve le budget des deux calculs.
- **Recette** · Sur Athena à 1 000 × 256 et 20 dates, avec 100 000 paires P₀ et la graine 42, le pic RSS mesuré passe de **2 780,47 à 1 193,36 Mio**. L’estimation du P₀ corrigée est **1 391,4 Mio**. P₀ **95,1542 %**, intervalle de confiance et résultats du fan identiques. La mesure porte sur un job isolé. Le RSS cumulé en concurrence réelle et les grilles multi-modèles restent à mesurer.

### MTF-P0-03 · Origine de la variable temporelle PayScript `T`

- **Reproduction et preuve** · `backend/tests/test_exact_event_gbm_phase4.py::test_contract_time_reads_are_excluded_till_clock_semantics_are_reconciled`. `AT MATURITY` puis `PAY T` pour une échéance d’un an, avec taux et volatilité nuls et une marque à 0,25 an. Le payoff complet lit un an et le MtF Legacy publie 75 % à la première marque. Le moteur événementiel exclut cette lecture.
- **Cause et impact** · Le rebasage de l’échéancier résiduel fait lire à l’évaluateur un temps de 0,75 an. Un payoff dont le montant dépend de l’horloge peut changer en cours de vie. Le sens métier de `T` doit être établi avant correction.
- **Correction** · Le temps lu par PayScript reste celui du constat sur l’axe du strike, y compris après plusieurs rebasages. L’actualisation utilise la date de paiement sur l’axe de valorisation. Les anciens contextes sans marqueur conservent leur convention de rejeu. Les éventails et reçus portant un payoff qui lit `T` identifient la convention corrigée. Le moteur événementiel continue de passer la main à Legacy pour ce payoff.
- **Recette** · Pour le flux `PAY T` d’un an, avec un taux nul, le P₀ et le mark à 0,25 an valent **100 %**. Au taux de 3 %, le même flux vaut **97,775124 %** à 0,25 an, valeur identique dans la file et le détail à la précision affichée. Les tests couvrent les constats intermédiaires, le règlement différé et le rejeu de la convention archivée.

### Autres observations documentées

| Suivi | Preuve et portée | Validation à la reprise |
|---|---|---|
| `MTF-41-04` · LSV à faible effectif | Phase 2, graine 42 à 0,285 an, écart de tour de −166,26 pb en aperçu, `z = −2,81`. Les trois graines passent la bande simultanée à 320 × 192, avec des alertes ponctuelles restantes pour la graine 42. En phase 4, la comparaison ponctuelle LSV à 6,26 s puis 7,35 s appelle une campagne contrôlée. | Répéter par graine, grille, taille, cache et calibrage. Isoler la variance de P₀, des marks et de la qualification du levier. Toute dérive persistante doit être expliquée avant d’élargir le périmètre. |
| `MTF-41-04` · Phoenix 8 ans et queues | Phase 3, graine 8047 à 104 pas/an et faible budget, score maximal 2,932. À 512 × 128, les grilles 52/104 passent avec des scores 1,824/0,885. Des percentiles extrêmes peuvent rester mal identifiés après de nombreux rappels. | Refaire des tirages appariés par horizon et par population. Suivre la précision du repricing, les intervalles par rang et la couverture des queues sur plusieurs graines. |
| `MTF-41-05` · Reprise d’un job interrompu | La file fournit état, progression, échéance et annulation. Aucun point de reprise persistant interne au calcul MtF n’est documenté. | Si la durée des calculs futurs le justifie, reprendre depuis un point vérifié en conservant l’état financier et l’aléa, sans doublon de contribution ou de sortie. |

L’écart phase 1 d’environ 6,76 pb sur l’actualisation hors grille du forward a été traité en phase 2. Les quatre écarts de rejeu causés par la taille des lots historiques ont été corrigés dans la recette de phase 3. La comparaison historique 59/54 pas a donné lieu à un contrôle indépendant sur grille et chocs alignés. Les écarts entre reçus hétérogènes restent à qualifier selon la provenance. La [proposition historique d’un scénario isolé à taux plat](pricing/MTF_SCENARIO_TAUX_PLAT_A_ETUDIER.md) est une option d’interface différée, à réexaminer selon la matrice de modèles actuelle.

## Conclusions de l'audit du bruit Monte Carlo — 20 décembre 2026

### Cas rejoué et portée

Athena mono-sous-jacent STMicroelectronics (`STMPA.PA`), valorisé le **20/12/2026** avant le fixing initial du **21/12/2026**, également date de valeur. Modèle **Local Vol Dupire**, projection et repricing **Q/Q**, **2 000 Outer × 220 Inner**, graine **137**, grille à **52 pas/an** enrichie des jalons, 8 dates demandées et 12 dates affichées. Taux plat **3 %**, dividende continu **0,7775 %**, ATM implicite **60,5645 %**, surface SSVI indicative. Rappel annuel à **100 %**, coupon cumulé **10 %** l’an, protection européenne à **60 %**, maturité **21/12/2029** et règlement final **28/12/2029**. Prix d’achat du brouillon **76,6235 %**, P₀ recalculé **76,8134 %**. Les entrées ont été reconstruites à partir des traces de session, avec concordance des résultats du fixing. Le reçu original complet était indisponible.

| Indicateur au fixing | MtF actuel, 220 Inner | Référence Dupire backward |
|---|---:|---:|
| MtM moyen | 76,889 % | 76,874 % |
| P01 | 68,88 % | 74,41 % |
| P05 | 71,52 % | 75,25 % |
| P50 | 77,06 % | 76,87 % |
| P95 | 82,21 % | 78,53 % |
| P99 | 84,22 % | 79,17 % |
| Amplitude P95 − P05 | 10,69 pts | 3,28 pts |
| Probabilité de MtM inférieur au prix d’achat au fixing | 45,30 % | 40,15 % |

Les probabilités sont calculées **sous Q/Q**. Au fixing, les flux encaissés sont nuls et le P&L est égal au MtM diminué du prix d’achat. L’indicateur `P(MtM ≥ P₀)` utilise le P₀ du modèle. La probabilité de franchir le prix d’achat utilise le prix traité ou le prix hypothétique renseigné.

- Chaque Outer fixe son propre niveau. Le ratio spot/strike vaut **100 %** à la précision machine et le niveau fixé est transmis aux Inner. Le payoff utilise ses coordonnées contractuelles, tandis que la diffusion Dupire garde les coordonnées de marché et l’horloge absolue. La formule indépendante de remboursement et d’actualisation concorde avec PayScript sur **440 000 continuations** à chemins identiques.
- La moyenne du MtM est cohérente avec la référence. La propriété de la tour Q/Q rapproche **la moyenne des flux et du MtM actualisés** de P₀. Elle peut être satisfaite alors que les marks individuels, les percentiles et les probabilités de seuil sont fortement contaminés.
- Le contrôle GBM du même Athena est dégénéré au fixing en théorie. À carry déterministe, les performances futures relatives ont la même loi pour tout fixing. L’oracle indépendant donne **76,3011 %** au fixing, tandis que les grilles complète et Exact Event à 220 Inner affichent encore des distributions dispersées. Avec tirages communs, leurs marks coïncident à la précision numérique. En Dupire, les tirages communs laissent environ **1,03 point** d’écart-type entre fixings.
- Les conditions de marché, l’ancrage, la SSVI indicative et la mesure Q/Q restent des hypothèses financières. Les intervalles statistiques portent sur l’échantillonnage sous ces hypothèses. Les résultats décrivent ce produit et ses paramètres.

### Mesures du bruit et limites actuelles

| Grandeur au fixing | Valeur | Nature de la mesure |
|---|---:|---|
| Variance totale des marks | 10,7489 pt² | Rejeu des 2 000 états Outer |
| Variance numérique Inner | 9,3048 pt² | Moyenne des variances conditionnelles estimées à 220 Inner |
| Variance économique brute par soustraction | 1,4441 pt² | Résidu statistique sur ce rejeu |
| Part numérique | 86,57 % | IC95 par bootstrap Outer **[81,4 % ; 92,1 %]** |
| Erreur-type d’un MtM individuel, moyenne quadratique | 3,05 pts | Bruit des marks conditionnels |
| Erreur-type Inner de la moyenne des MtM | 0,068 pt | Bruit sur la moyenne des 2 000 marks |
| Variance économique backward | 1,014 pt² | Référence conditionnelle évaluée sur les états Outer |
| Écart-type économique backward | 1,007 pt | Racine de la variance de référence |

La soustraction utilise les valorisations bruitées et les variances Inner estimées. La référence backward calcule une valeur conditionnelle à chaque état, puis mesure la variance de ces valeurs sur les mêmes états Outer. Les deux estimateurs ont des incertitudes différentes. Le premier est sensible au bruit d’échantillonnage Inner et Outer. Le second dépend aussi de la quadrature, de l’interpolation, de la troncature du domaine et de la discrétisation retenue.

| Horizon | Part de bruit estimée à 220 Inner |
|---|---:|
| Fixing, rejeu original | 86,6 % |
| 1 mois | 7,2 % |
| 3 mois | 2,3 % |
| 6 mois | 1,1 % |
| 1 an, après le premier constat | 0,3 % |

Les horizons après fixing ont été testés sur **224 états appariés par horizon**, avec trois réplications et les dates intermédiaires ajoutées à l’axe. Au premier constat annuel, la créance de rappel reste au MtM jusqu’au règlement. Une faible part de bruit dans la variance totale peut encore déplacer un percentile ou une probabilité de seuil.

### MTF-P0-04 · Diagnostic de bruit numérique par horizon

Pour une population de $m$ états Outer et des tirages Inner indépendants conditionnellement à l’état, $\widehat M_i = M_i + \varepsilon_i$, avec $\widehat M_i$ la moyenne des payoffs Inner actualisés et $s_i^2$ leur variance empirique non biaisée. $N_i$ désigne le nombre de tirages pour l’état $i$.

$$
\widehat V_{\mathrm{tot}}=\operatorname{Var}_i(\widehat M_i),\qquad
\widehat V_{\mathrm{num}}=\frac{1}{m}\sum_i\frac{s_i^2}{N_i},\qquad
\widehat V_{\mathrm{éco}}=\widehat V_{\mathrm{tot}}-\widehat V_{\mathrm{num}},\qquad
\widehat b=\frac{\widehat V_{\mathrm{num}}}{\widehat V_{\mathrm{tot}}}.
$$

- **Antithétiques** · Estimer la variance sur les moyennes des paires indépendantes, avec le bon nombre d’unités statistiques.
- **Tirages communs** · Tenir compte de la covariance des erreurs entre états. Avec une matrice de covariance $\Sigma$ des erreurs et le projecteur de centrage $P=I-\mathbf{1}\mathbf{1}^\top/m$, leur contribution à la variance transversale vaut $\operatorname{tr}(P\Sigma)/(m-1)$. Estimer cette contribution par réplications indépendantes à états Outer fixés et conserver l’appariement dans le bootstrap. Pour deux réplications indépendantes à précision égale, la demi-variance des différences estime le bruit et la covariance des marks estime la variance économique.
- **Variables de contrôle** · Estimer la variance des payoffs ajustés au moyen d’un pilote indépendant ou d’une validation croisée. Propager l’incertitude d’estimation des coefficients dans les IC.
- **Quasi-Monte Carlo randomisé** · Estimer l’erreur à partir de scrambles indépendants et de la variance entre estimateurs par scramble. Les points d’un même scramble forment une unité de calcul dépendante.

Publier la variance économique brute **signée**, son IC et le nombre d’unités statistiques. Un résidu négatif reste visible et s’interprète au regard de son incertitude. Afficher un statut indéterminé lorsque la variance totale ou l’effectif ne permet pas de lire le ratio. Lorsque la variance économique théorique est nulle, utiliser un objectif d’erreur absolue sur le mark ou la distribution.

Dans **Structura-React**, prévoir par date et population le nombre de scénarios et de tirages effectifs, la variance totale, les variances numérique et économique estimées, le ratio de bruit, l’erreur-type conditionnelle des marks, l’erreur-type de la moyenne, les IC et un indicateur de fiabilité des quantiles. Seuils **indicatifs à qualifier** pour le ratio de bruit exprimé en pourcentage.

| Ratio | Libellé proposé |
|---:|---|
| < 5 % | Faible |
| ≥ 5 % et < 15 % | Modéré |
| ≥ 15 % et ≤ 30 % | Important |
| > 30 % | Forte contamination |

### MTF-P0-05 · Qualification des distributions conditionnelles

Qualifier séparément l’espérance sous Q/Q, la précision des marks individuels, la distribution et les percentiles. Comparer à états Outer et population fixés la moyenne, les erreurs par état, P01/P05/P50/P95/P99, les masses de rappel, les flux, le MtM et les probabilités de seuil. Utiliser une référence indépendante de haute précision, des réplications et des IC de rang ou de bootstrap adaptés. Tester les queues, les masses aux points de discontinuité et les effectifs réduits après rappel. Conserver les quantiles bruts identifiés comme tels. La soustraction de variance sert à diagnostiquer le bruit, tandis que les percentiles de référence sont recalculés à partir de valeurs conditionnelles qualifiées.

### MTF-P0-06 · Valorisation conditionnelle backward par quadrature

Remplacer les simulations **Inner** par une valorisation conditionnelle déterministe numérique pour les produits mono-sous-jacents éligibles. L’**Outer** continue à générer les états sous P ou Q. Les grilles conditionnelles sont calculées **sous Q**.

```mermaid
flowchart TD
    M[Données de marché] --> C[Surface implicite SSVI]
    C --> L[Nappe de volatilité locale Dupire]
    L --> B[Valorisation backward sous Q]
    B --> V[Grilles de valeurs conditionnelles]
    L --> O[Simulation Outer sous P ou Q]
    O --> I[Interpolation aux états Outer]
    V --> I
    I --> D[Distributions de MtM, flux et P&L]
```

Entre deux événements, sur une grille de temps $t_k$, appliquer $V(t_k,S)=D(t_k,t_{k+1})\,E_Q[V(t_{k+1},S_{t_{k+1}})\mid S_{t_k}=S]$ par quadrature sur le **noyau conditionnel log-Euler actuel**. À chaque date d’événement, appliquer dans l’ordre exact les instructions PayScript, notamment l’observation, la condition de rappel et le `STOP`. Actualiser les flux déclenchés jusqu’à leur date de paiement. Une créance acquise reste valorisée jusqu’au règlement et rejoint ensuite les flux encaissés. Une **PDE continue en différences finies** peut servir de voie de qualification alternative, avec mesure du biais face à l’Outer log-Euler sur grille finie.

La preuve de concept numérique de l’audit a réutilisé la nappe Dupire, le noyau log-Euler et les dates de paiement. Elle emploie la quadrature de Gauss–Hermite aux pas lisses, une intégration scindée autour des seuils de rappel et une intégration tronquée de la dernière constatation. La validation indépendante a utilisé **240 000 chemins IID par niveau** sur neuf quantiles du fixing. Les neuf écarts sont compatibles avec les IC simultanés à 95 %. Résultat de référence **76,874 %**, écart-type économique **1,007 point**, amplitude P05–P95 **3,28 points**. L’expérience a été exécutée temporairement hors intégration. Le moteur backward est **en projet**.

#### Périmètre et phases backward

| Phase | Périmètre cible | État, conditions et validation |
|---|---|---|
| A · GBM mono après fixing | Athena simple, variance déterministe, rappels discrets et protection européenne | Backward sur transitions GBM. Oracles Black–Scholes pour les jambes compatibles, Exact Event GBM et calendrier contractuel pour l’Athena. |
| B · Local Vol après fixing | Nappe $V(t,S)$ pour Athena à fixing officiel connu | Garder la nappe Dupire existante, l’horloge absolue, l’ancre, le carry et les courbes déterministes. Couvrir rappel, coupons accumulés, barrières discrètes, créances et paiements différés. |
| C · Local Vol avant fixing | Famille $V(t,S;F)$ indexée par le fixing $F$ | Raccorder sur la diagonale $V_{\rm fix}(S)=V(t_{\rm fix},S;F=S)$, puis remonter avant fixing. La diffusion reste ancrée dans les coordonnées absolues du marché. L’invariance d’échelle en $S/F$ doit être démontrée avant de réduire la dimension. Qualifier l’interpolation en $F$ et son coût. |
| D · Phoenix mémoire | $V(t,S,M)$ ou, avant fixing, $V(t,S,F,M)$ | $M$ représente la mémoire. Couvrir coupons acquis, rattrapage, remise à zéro, paiements conditionnels, coupons non acquis à maturité, remboursements anticipés et créances à régler. |
| E · Extensions | Step-down, protection américaine, participation, autres payoffs PayScript, paniers de faible dimension | Ajouter l’état de franchissement et le monitoring pour une barrière américaine. Prouver l’éligibilité du payoff compilé. Limiter les dimensions spot, fixing, mémoire et états de chemin pour maîtriser le nombre de nœuds, le coût et la mémoire. |

#### Campagne indépendante de qualification

- Faire converger séparément maillage spatial, grille temporelle, ordre de quadrature et bornes du domaine. Contrôler ailes, interpolation et discontinuités, avec raffinement près des seuils et tests de part et d’autre. La preuve de concept montre qu’une borne log-spot gauche trop proche peut déplacer le prix malgré un maillage spatial fin.
- Contrôler conservation de la masse de probabilité, transitions, reproduction des forwards et martingale actualisée avec réintégration du carry de dividende sous Q. Réconcilier P₀, la tour Q/Q, le calendrier, le ledger des flux et les créances entre maturité ou rappel et paiement.
- Comparer valorisations conditionnelles, distributions, percentiles, probabilités de seuil et détail par flux sur **les mêmes états Outer** au Nested Monte Carlo existant, conservé comme référence indépendante. Prévoir des contrôles de rappel et durée attendue si le détail du moteur est exposé.
- Mesurer séparément erreur Monte Carlo, discrétisation backward, interpolation, quadrature, troncature, temps et mémoire. Publier les tolérances, coûts, domaines et motifs de repli. La qualification documentée est un prérequis à toute activation automatique en production.

## 3. Phase 4.1 · Finalisation des optimisations

- **Parallélisation interne** · Partir de l’allocateur de lots actifs actuel. Distribuer dynamiquement les lots sur les cœurs en gardant un identifiant stable de scénario et une réduction dans un ordre défini. Mesurer les coûts de transfert, la contention mémoire et la latence. Conserver un budget global d’admission et des réservations par worker qui incluent P₀, outer, inner, états, repli scalaire, calibration et transport. Préserver la progression et l’annulation de la file.
- **Qualification de la répartition** · Le pilote phase 4 à un seul horizon Athena a mesuré 1,971 s, 1,254 s et 1,082 s avec 1, 2 et 4 threads. Les marques ont la même empreinte sur les neuf passages. Le code de production exécute un job MtF dans un worker. Refaire le benchmark complet en variant workers, interruptions et taille de lot. Contrôler marques, flux, états et diagnostics à l’identité ou à la tolérance publiée pour les réductions.
- **Réduction de variance** · Étudier Sobol randomisé avec scrambles indépendants, ordre brownien de type Brownian Bridge sur grilles irrégulières et paniers corrélés, antithétiques et variables de contrôle calculées sous la bonne mesure. Conserver des pilotes indépendants pour ajuster les coefficients de contrôle ou une estimation séparée. Le Monte Carlo pseudo-aléatoire actuel reste la référence. Les antithétiques déjà utilisés pour le prix de référence se traitent par paires. Les gains constatés en phase 4 sur quatre spots d’un seul horizon concernent le repricing local.
- **Qualification sur autocalls complets** · Comparer à coût égal en chemins et en temps, sur Athena, Phoenix mémoire, worst-of et cas comportant des barrières proches. Mesurer biais, RMSE, taux de rappel, flux, prix, tour et quantiles par population. Calculer l’IC Sobol sur les réplications randomisées. Tester la stabilité des résultats et du replay selon graine, lot et workers avant toute activation dans le moteur livré.
- **Benchmarks Dupire, Heston et LSV** · Préparer des cas mono et multi-actifs, plats et courbés lorsque compatibles, avant ou après fixing selon les gardes. Publier le coût du levier et de la calibration à froid et à chaud avec temps d’attente, de simulation, de PayScript et RSS. La résolution des anomalies P0 conditionne les comparaisons aux frontières de domaine.

### MTF-41-08 · Monte Carlo Inner adaptatif par horizon

Commencer par un pilote indépendant, estimer la variance économique et le bruit numérique par date et population, fixer un budget Inner cible, allouer les trajectoires complémentaires puis vérifier la convergence sur un échantillon de contrôle indépendant. Prédéfinir la règle d’allocation et d’arrêt. Vérifier le biais lié aux tailles choisies sur les mêmes payoffs que ceux utilisés pour publier le résultat. Utiliser un pilote réservé ou une méthode d’estimation validée qui tient compte de l’arrêt adaptatif. À coût comparable, contrôler la stabilité des marks, des queues et des probabilités de seuil, et préserver le budget de calcul, les plafonds de mémoire, la progression et l’annulation.

| Inner | Part de bruit mesurée sur 128 états Outer figés, cinq réplications |
|---:|---:|
| 220 | 91,7 % |
| 500 | 79,3 % |
| 1 000 | 69,1 % |
| 2 000 | 48,8 % |
| 5 000 | 29,1 % |
| 10 000 | 17,3 % |

Cette série d’expériences au seul fixing utilise un sous-échantillon fixe distinct du rejeu à 2 000 états. Le point à 10 000 Inner a été calculé hors interface. Sur cet Athena, la variance numérique suit approximativement $A/N$ avec $A \simeq 2\,047\ \mathrm{pt}^2\cdot\mathrm{chemins}$. Avec la variance économique backward de 1,014 pt², atteindre une part strictement inférieure à $b$ demande $N > A(1-b)/(bV_{\rm éco})$.

| Part cible au fixing | Inner extrapolés par état |
|---:|---:|
| < 10 % | Environ 18 200 |
| < 5 % | Environ 38 400 |
| < 1 % | Environ 200 000 |

Ces niveaux sont des **extrapolations propres à cette configuration**, au-delà du plafond de **5 000 Inner** de la requête actuelle. Lorsque la variance économique théorique est nulle, fixer un objectif d’erreur absolue et des critères de stabilité de distribution. Conserver un refus explicite si le budget ou la fiabilité demandée est incompatible avec le périmètre disponible.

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

Les grilles backward pourraient fournir le Delta et le Gamma par dérivées spatiales, le Vega par recalcul sous surfaces perturbées et les sensibilités futures aux états Outer. La qualification devra isoler les sauts contractuels, le comportement près des barrières, la stabilité des tailles de perturbation et la convergence des dérivées. La projection des sensibilités peut alimenter l’agrégation des risques, les besoins de couverture et la NAV. Mutualiser les scénarios Outer et, sous preuve d’équivalence, les calculs conditionnels. Le partage d’une grille de prix entre produits exige des contrats, états, fixings, dates, conventions et entrées de marché équivalents, avec une clé d’identité vérifiable. Adapter le calcul de gestion dynamique aux contraintes de liquidité, de calendrier et de réinvestissement documentées en phase 8.

## 6. Phase 7 · Méthodes d’accélération avancées

Évaluer séparément Least Squares Monte Carlo, régression conditionnelle, proxys de prix et surfaces de valorisation précalculées. Construire des états explicites comprenant mémoire, maturité, niveaux et variables de marché nécessaires. Versionner les variables, grilles et jeux d’entraînement. Réserver des scénarios hors échantillon, avec ciblage des barrières, rappels, états rares, paniers et surfaces stressées. Tester les masses ponctuelles et les ruptures, les sorties de domaine et un retour traçable à la référence.

Comparer chaque méthode au Nested Monte Carlo de référence à budget et précision documentés. Publier biais, erreur globale et sur les queues de P&L et d’ES, erreur de rappel, flux, temps total, coût d’entretien et empreinte mémoire. Évaluer une accélération GPU seulement après profilage des facteurs dominants, en incluant les transferts, la précision, la portabilité et la reproductibilité. L’admissibilité d’un proxy pour un usage de projection ou de stress devra être décidée à partir des seuils métier et de la qualification correspondante.

### Architecture cible et sélection des moteurs

| Moteur | État | Périmètre |
|---|---|---|
| Analytical Conditional Pricing | Implémenté, qualifié dans le périmètre de phase 4 | Payoffs mono-actif dont la décomposition analytique est démontrée. |
| Exact Event GBM | Implémenté, qualifié dans le périmètre de phase 4 | Variance et carry déterministes, transition événementielle et PayScript compilé éligible. |
| Backward Quadrature GBM | En projet, phase A | Mono-actif après fixing, produit reconnu et oracles GBM. |
| Backward Quadrature Local Vol | En projet, phases B à E | Athena mono-actif après fixing en premier. Les extensions avant fixing, mémoire et autres états ont chacune leur qualification. |
| Full Grid Nested Monte Carlo | Implémenté, référence avec les limites connues | Moteur de compatibilité pour les contrats et modèles admissibles et référence indépendante de la quadrature. |
| LSMC et proxy pricing | En projet, phase 7 | À qualifier sur jeux hors échantillon, queues, discontinuités et sorties de domaine. |

Partir du sélecteur actuel de `mtf_modes.py`. L’éligibilité future examine le modèle de diffusion, la dimension, l’état du fixing, la dépendance au chemin, les instructions PayScript compilées, la mémoire contractuelle, le monitoring des barrières, la précision demandée, le budget et le niveau de qualification du moteur. Figer les règles de sélection par version et conserver la possibilité de forcer les moteurs compatibles pour comparaison. Le résultat doit porter le moteur utilisé, sa version, ses hypothèses, sa qualification et le motif d’un refus ou d’un repli. La référence Nested Monte Carlo doit rester sélectionnable pour les comparaisons sur les mêmes états Outer.

## 7. Phase 8 · Gestion dynamique

- Joindre un moteur de décisions datées à la projection de portefeuille. Simuler les stratégies de couverture à fréquence définie, avec contraintes de liquidité, délai d’action, tailles et coûts de transaction. Les décisions utilisent l’information disponible à la date de simulation. Contrôler les positions, le cash, les couvertures et les frais après chaque transition.
- Attribuer le P&L selon les facteurs de risque et les flux, avec un résidu identifiable et un rapprochement jusqu’à la NAV. Gérer les coupons, l’encaissement des rappels, le réinvestissement du cash et le renouvellement des autocalls selon des règles de budget, timing, capacité, termes et conditions de marché. Comparer scénario sans renouvellement, règles de roll et réinvestissement variable sur les mêmes tirages.
- Définir séparément le coût de financement du book, la convention de valorisation, le spread de crédit émetteur et les événements de défaut ou de recouvrement. Valider les actualisations, créances et positions en cas de défaut sous une politique explicite. Les dynamiques physiques de volatilité exigent une convention P documentée et une qualification propre, avec repricing sous Q au même nœud de marché. Mesurer leur impact sur le risque, la volatilité de couverture et les queues.

## 8. Phase 9 · Intégration avec QISTRA

L’API de recherche Athena SX5E offre déjà des termes et échéanciers, du pricing d’émission et du MtM par millésime sur instantanés et fixings datés. QISTRA détient le calendrier et les décisions de roll, les poches et le cash de la stratégie de recherche. Le raccordement prospectif doit figer la version des termes, des règles d’indice, du jeu de données et de la provenance de marché, en réutilisant le référentiel commun avant de demander des données nouvelles. La procédure de reprise de ce référentiel est dans `docs/operations/QISTRA_STRUCTURA_REPRISE_REFERENTIEL.md` du dépôt QISTRA. [API de recherche Athena SX5E](pricing/ATHENA_INDICES_RESEARCH_API.md) · [Référentiel de marché commun](../../backend/app/services/common_market.py)

Étendre cette séparation au MtF en liant une projection Structura à une spécification de stratégie QISTRA. Simuler les générations de produits et les renouvellements dans la trajectoire selon les règles de sélection, de taille, de liquidité et de calendrier. Permettre l’analyse prospective d’indices, de fonds et d’ETF d’autocalls, avec composantes, cash, frais et réinvestissements traçables. Contrôler la cohérence avec le backtest en injectant les mêmes fixings, termes et règlements sur des séances de contrôle. Le calcul historique et la projection prospective gardent leur provenance et leurs mesures. Toute qualification opérationnelle ou de production constitue un contrôle distinct du module de recherche.

## 9. Backlog opérationnel

Les priorités définissent l’ordre de reprise après la suspension. Les statuts détaillent le niveau de preuve disponible. La complexité est indicative.

### Historique qualifié

| Chantier et phase | Priorité et statut | Objectif et justification financière | Dépendances et complexité | Fichiers ou composants concernés | Critères d’acceptation | Tests de non-régression |
|---|---|---|---|---|---|---|
| `MTF-BASE-01` · 1–3 | P1 · Terminée et qualifiée | **Rejeu contractuel mono-produit, courbes et diagnostics**<br>Préserver les termes, les créances et le P&L lors des repricings d’un contrat vivant. | Product, fixings, calendrier<br>Complexité élevée | `valuation_context.py`, `mark_to_future.py`, `mtf_drilldown.py` | États, créances, prix et détail réconciliés sur le périmètre documenté | Rejouer les recettes des phases 1–3, notamment fixing officiel, échéances décalées, cash réglé et drill-down. |
| `MTF-BASE-02` · 4 | P1 · Terminée et qualifiée | **GBM événementiel, analytique et sélection**<br>Utiliser les transitions événementielles et l’intégration conditionnelle lorsque le payoff le permet. | MTF-BASE-01<br>Complexité élevée | `exact_event_gbm.py`, `mtf_analytical.py`, `mtf_modes.py` | Parité aux oracles, identité du replay, refus ou repli motivé, benchmark répliqué | Rejouer `test_exact_event_gbm_phase4.py`, `test_mtf_analytical_phase4.py` et `test_mtf_modes_phase4.py`. |

### P0 · Fiabilisation quantitative

| Chantier et phase | Priorité et statut | Objectif et justification financière | Dépendances et complexité | Fichiers ou composants concernés | Critères d’acceptation | Tests de non-régression |
|---|---|---|---|---|---|---|
| `MTF-P0-01` · 4.1 | P0 · À corriger | **Limite Heston QE à faible `xi`**<br>Éviter des prix et distributions aberrants au voisinage d’une variance déterministe. | Oracle déterministe et contrôle standard<br>Complexité élevée | `payscript/diffusion.py`, pricer et MtF | Prix, moments et trajectoires stables selon le plan du §2 | Couvrir faible `xi`, `v0 ≠ theta`, les trois signes de corrélation et les cas usuels Heston dans le Pricer et le MtF. |
| `MTF-P0-02` · 4.1 | P0 · À corriger | **Mémoire de P₀ Legacy et file**<br>Préserver le P₀ et l’accès au calcul lorsque plusieurs jobs se partagent la mémoire. | Profil des allocations et tailles maximales<br>Complexité élevée | `compute_budget.py`, `compute/pricers/mtf.py`, `interactive.py` | Pic estimé réconcilié au RSS, refus vérifié et empreintes préservées | Contrôler le seuil d’admission, les antithétiques, les reçus Legacy et les RSS d’un worker et de la file. |
| `MTF-P0-03` · 4.1 | P0 · À corriger | **Horloges PayScript et `T` en continuation**<br>Éviter qu’un paiement exprimé en temps contractuel change de montant lors d’un repricing en vie. | Convention métier et compatibilité des archives<br>Complexité élevée | `parser.py`, `evaluation.py`, MtF, drilldown | `PAY T` réconcilié sur contrat, résiduel, marque et détail | Rejouer `PAY T`, états historiques, fixing futur, constats intermédiaires, paiements et détail. |
| `MTF-P0-04` · 4.1 | P0 · À concevoir, audit réalisé | **Diagnostic du bruit Inner par horizon et par population**<br>Identifier les horizons où le bruit déforme l’éventail ou une décision de seuil. | Estimateur de variance et convention de tirages<br>Complexité élevée | `mtf_diagnostics.py`, `mark_to_future.py`, schémas, React `MtfNumericalDiagnostics.tsx` et `MtfCharts.tsx` | Variance brute signée, IC, erreur-type du mark et de la moyenne, diagnostic de fiabilité et ratio indéterminé si nécessaire | Tester GBM homogène, Athena Dupire, variance théorique nulle, résidu signé négatif, paires, covariances, variables de contrôle et scrambles. |
| `MTF-P0-05` · 4.1 | P0 · À qualifier, cas Athena documenté | **Qualifier les distributions et les probabilités conditionnelles**<br>Éviter d’interpréter un contrôle de moyenne comme une validation de la distribution. | MTF-P0-04, jeux gelés et oracles indépendants<br>Complexité élevée | `mtf_diagnostics.py`, campagnes de qualification, React `MtfTab.tsx` et `MtfValuePanel.tsx` | Quantiles, masses de rappel, P&L et franchissements de seuil rapprochés sur états appariés, séparément du contrôle de la moyenne | Vérifier queues, sauts, scénarios réglés, petites populations, seuil d’achat et P₀ face à des oracles indépendants. |
| `MTF-P0-06` · 4.1 · A/B | P0 · Preuve de concept temporaire, intégration à réaliser | **Backward Quadrature GBM et Local Vol, mono-actif après fixing**<br>Réduire le coût et le bruit des continuations éligibles tout en conservant leur dynamique discrète. | MTF-P0-03, MTF-P0-05, Product et fixing officiel, nappe Dupire<br>Complexité très élevée | `mtf_modes.py`, `compute/pricers/mtf.py`, `local_vol.py`, `valuation_context.py`, `mark_to_future.py`, futur moteur backward | Parité aux oracles, convergence séparée, créances et flux exacts, comparaison de coût, éligibilité et repli qualifiés | Couvrir BS, Exact Event GBM, Athéna Dupire, égalité aux barrières, paiements différés, tour Q/Q et repli Nested MC. |

### P1 · Performance et précision

| Chantier et phase | Priorité et statut | Objectif et justification financière | Dépendances et complexité | Fichiers ou composants concernés | Critères d’acceptation | Tests de non-régression |
|---|---|---|---|---|---|---|
| `MTF-41-06` · 4.1 · C | P1 · À développer, diagonale étudiée sur Athena | **Backward Local Vol avant fixing, famille V(t,S;F)**<br>Repricer un produit forward-start avec son propre fixing simulé sans déplacer la nappe de marché. | MTF-P0-06, calendrier du fixing et ancre de marché<br>Complexité très élevée | Futur moteur backward, `mark_to_future.py`, `valuation_context.py` | Raccord à la diagonale, interpolation en F qualifiée, coût et biais bornés sur les mêmes états Outer | Couvrir la diagonale, l’ancrage, les états extrêmes de F, le P₀ avant fixing et une comparaison appariée au Nested MC. |
| `MTF-41-07` · 4.1 · D | P1 · À développer | **Backward Phoenix mémoire**<br>Conserver la valeur des coupons mémorisés et des créances après rappel. | MTF-P0-06, MTF-41-06 pour le cas avant fixing, état officiel de mémoire<br>Complexité très élevée | Futur moteur backward, PayScript, `official_history.py`, `mtf_drilldown.py` | Rattrapage, remise à zéro, coupon terminal et créances réconciliés sur états appariés | Tester mémoire nulle et accumulée, rattrapage, remise à zéro, échéance, rappel et règlement différé. |
| `MTF-41-08` · 4.1 | P1 · À concevoir, convergence mesurée sur un cas | **Adapter le budget Inner par date et population**<br>Allouer les tirages là où leur bruit affecte les décisions de risque. | MTF-P0-02, MTF-P0-04, MTF-P0-05<br>Complexité élevée | `mtf_execution.py`, `compute_budget.py`, `mtf_diagnostics.py`, file et React | Pilote indépendant, contrôle du biais d’arrêt, précision vérifiée au budget admis et repli explicite | Comparer à budget fixe sur horizon de fixing et horizons en vie, tester variance nulle, arrêt adaptatif, biais, mémoire et rejouabilité. |
| `MTF-41-02` · 4.1 | P1 · Expérimentale | **Sobol randomisé et pont brownien**<br>Améliorer les estimations de moyennes et de queues à coût fixé. | Ordre de facteurs et grilles, référence IID<br>Complexité élevée | Générateurs MtF, `qualify_mtf_variance_phase4.py` | Scrambles indépendants, IC correct, comparaisons autocalls et queues à coût égal | Rejouer autocalls longs et worst-of sur plusieurs scrambles, grilles et corrélations, avec référence pseudo-aléatoire. |
| `MTF-41-03` · 4.1 | P1 · Expérimentale | **Antithétiques et variables de contrôle en continuation**<br>Réduire l’erreur conditionnelle tout en préservant la cohérence du mark. | Contrôles sous Q et appariement<br>Complexité moyenne | `mtf_execution.py`, repricing et campagnes | Paire ou pilote traité correctement, variance et biais mesurés sur l’éventail complet | Vérifier moyenne par paires, contrôles sous Q et coefficients estimés sur un pilote indépendant, y compris au rappel. |
| `MTF-41-01` · 4.1 | P1 · Expérimentale | **Lots dynamiques et plusieurs workers au sein d’un job**<br>Réduire la durée des calculs longs sans modifier les états et les marks. | MTF-P0-02, pilote un horizon<br>Complexité élevée | `mtf_execution.py`, `mtf_modes.py`, `interactive.py` | Rejeu stable selon workers et lots, gain bout en bout mesuré, annulation testée | Comparer taille de lots et nombre de workers, rejouer arrêt et annulation puis contrôler RSS et contention. |
| `MTF-41-04` · 4.1 | P1 · Implémentée mais partiellement qualifiée, cas Athena Dupire documenté | **Qualifier Dupire, Heston, LSV et queues sur produits longs**<br>Vérifier que les résultats ponctuels tiennent sur marchés, horizons et familles de modèles différents. | MTF-P0-01, oracles et jeux gelés<br>Complexité élevée | `local_vol.py`, `diffusion.py`, `lsv_leverage.py`, diagnostics | Campagne multi-graines, comparaison chaud/froid, suivi des alertes de tour et quantiles | Rejouer Dupire et pré-fixing, Phoenix long, Heston et LSV sur plusieurs graines, budgets et grilles. |

### P1 · MtF portefeuille

| Chantier et phase | Priorité et statut | Objectif et justification financière | Dépendances et complexité | Fichiers ou composants concernés | Critères d’acceptation | Tests de non-régression |
|---|---|---|---|---|---|---|
| `MTF-50-01` · 5 | P1 · À développer | **Scénarios communs, facteurs et calendriers mutualisés**<br>Mesurer la dépendance de produits exposés aux mêmes marchés et générations. | MTF-P0-03, positions et marchés figés<br>Complexité très élevée | Portefeuilles, générateur partagé, versions Product | Additivité 10 produits, corrélations et dates exactes, paliers 10/50/100/500 | Réconcilier produits et agrégat sur scénarios communs, dates unions, positions signées et devises. |
| `MTF-50-02` · 5 | P1 · À développer | **Mutualiser les continuations financièrement compatibles**<br>Réduire le coût du portefeuille sans mélanger fixings, états ou payoffs incompatibles. | MTF-50-01, MTF-41-01<br>Complexité très élevée | Continuations, PayScript, contrôles d’éligibilité | Équivalence financière et états individuels réconciliés en présence de groupes incompatibles | Comparer continuations dédiées et mutualisées, y compris groupes incompatibles, différences de dates, mémoire et version contractuelle. |
| `MTF-50-03` · 5 | P1 · À développer | **NAV, P&L, cash-flows, VaR/ES et concentrations**<br>Produire des distributions de risque et une NAV explicables par scénario. | MTF-50-01, devise, quantité et convention cash<br>Complexité élevée | Portefeuilles et restitution de risque | Sommes par scénario et date, oracles de VaR/ES et attribution des concentrations | Tester additivité, conversion de devise, ledger de cash, créance différée, VaR/ES et benchmarks portefeuille. |

### P2 · Extensions quantitatives et métier

| Chantier et phase | Priorité et statut | Objectif et justification financière | Dépendances et complexité | Fichiers ou composants concernés | Critères d’acceptation | Tests de non-régression |
|---|---|---|---|---|---|---|
| `MTF-60-01` · 6 | P2 · À développer | **Forward Delta, Gamma, Vega, Theta, Rho, dividendes et corrélations**<br>Évaluer les besoins de couverture futurs et leurs ruptures près des barrières. | MTF-P0-03, repricing conditionnel et bumps<br>Complexité très élevée | `payscript/greeks.py`, état MtF, courbes | Oracles, stabilité des bumps et traitement du rappel/fixing | Tester oracles vanilles, convergence des pas spatiaux et des bumps, états rappelés, surfaces perturbées et sauts de payoff. |
| `MTF-60-02` · 6 | P2 · À développer | **Distributions et couvertures agrégées**<br>Agréger les besoins de couverture dans des unités économiquement exploitables. | MTF-60-01, MTF-50-03<br>Complexité élevée | Risque de portefeuille et simulation | Greeks du book réconciliés, besoins de couverture en unités négociables | Comparer les sensibilités agrégées à des repricings du book sur les mêmes facteurs, tailles et conventions de devise. |
| `MTF-80-01` · 8 | P2 · À développer | **Couverture, coûts de transaction et attribution du P&L**<br>Mesurer le coût et l’efficacité des couvertures futures à partir d’informations datées. | MTF-60-02 et MTF-50-03<br>Complexité très élevée | Portefeuille, Greeks, backtest de couverture | Trajectoires de positions et cash réconciliées, P&L explicable | Rejouer un hedge à fréquence, délai et frais contrôlés, puis rapprocher l’attribution de P&L jusqu’à la NAV. |
| `MTF-70-01` · 7 | P2 · À développer | **LSMC, régression, proxys et surfaces précalculées**<br>Accélérer le repricing tout en maîtrisant les erreurs de queue et de stress. | Référence MtF complète et jeux hors échantillon<br>Complexité très élevée | Repricing conditionnel, banc de validation | Biais, queues, coût et domaine d’emploi qualifiés face au Nested MC | Tester hors échantillon, barrières, rappels, créances, cas stressés et retour à la référence hors domaine. |
| `MTF-70-03` · 7 · E | P2 · À étudier | **Étendre l’éligibilité backward aux produits et états supplémentaires**<br>Élargir le périmètre backward avec les bons états contractuels et un coût maîtrisé. | MTF-P0-06, MTF-41-06, MTF-41-07 selon contrat<br>Complexité très élevée | `mtf_modes.py`, PayScript, futur moteur backward | Liste d’éligibilité par modèle et payoff, dimensions bornées, repli et performance qualifiés | Tester step-down, monitoring américain et état de franchissement, participation, panier de faible dimension et refus hors qualification. |
| `MTF-80-03` · 8 | P2 · À développer | **Funding, crédit émetteur et dynamique physique de volatilité**<br>Mesurer funding, risque de crédit et dynamique physique de volatilité selon les bonnes conventions de mesure. | Mesures et contrôles P/Q, politique crédit et funding<br>Complexité très élevée | Courbes, contexte de risque, état des créances | Absence de double comptage, stress défaut et limites P/Q contrôlés | Tester stress de défaut, recouvrement, absence de double comptage et repricing sous Q à état P fixé. |
| `MTF-41-05` · 4.1 | P2 · À développer | **Reprise persistante interne au job, si le besoin est établi**<br>Limiter les recalculs et préserver les contributions en cas d’interruption. | MTF-41-01, état de job et stockage<br>Complexité élevée | File interactive et orchestration MtF | Stop/reprise reproduit un run continu de même empreinte | Interrompre à plusieurs points, reprendre et comparer états, aléas, flux et marques à un job continu. |

### P3 · Intégration, gestion dynamique et explorations

| Chantier et phase | Priorité et statut | Objectif et justification financière | Dépendances et complexité | Fichiers ou composants concernés | Critères d’acceptation | Tests de non-régression |
|---|---|---|---|---|---|---|
| `MTF-80-02` · 8 | P3 · À développer | **Réinvestissement et renouvellement des autocalls**<br>Mesurer le risque de réinvestissement et de renouvellement des produits entre générations. | MTF-50-03 et règles de roll<br>Complexité très élevée | Portefeuille, calendrier, pricer d’émission | Flux, dates et générations reproductibles, décision causale | Comparer les mêmes scénarios avec et sans roll, vérifier calendrier, cash disponible, coûts et nouvelles émissions. |
| `MTF-80-04` · 8 | P3 · À développer | **Projection des décisions de gestion dynamique**<br>Projeter les effets de décisions de gestion exécutables sur la NAV et le risque. | MTF-50-03, MTF-80-01, MTF-80-02<br>Complexité très élevée | Portefeuille, ledger, calendrier et règles de décision | Décisions causales, coûts, contraintes, positions et cash réconciliés jusqu’à la NAV | Rejouer des décisions causales avec contraintes de liquidité, délai, coûts, réinvestissements et contrôles du ledger. |
| `MTF-90-01` · 9 | P3 · À développer | **Indices, stratégies, fonds et ETF d’autocalls prospectifs dans QISTRA**<br>Relier la projection des produits à une stratégie QISTRA versionnée et auditable. | MTF-50-03, MTF-80-02, références de marché communes<br>Complexité très élevée | `api/structured_indices.py`, moteur MtF et connecteur QISTRA | Rejeu causal des rolls et rapprochement historique/prospectif sur les mêmes entrées | Comparer historique et prospectif sur fixings et règlements identiques, puis contrôler rolls, flux, NAV, indices, fonds et ETF. |
| `MTF-70-02` · 7 | P3 · À développer | **Étude GPU**<br>Réduire le coût total des jobs en tenant compte des transferts et du matériel. | Profilage et baseline CPU<br>Complexité élevée | Diffusion, PayScript et banc de performance | Gain bout en bout après transferts, précision et mémoire vérifiées | Mesurer CPU/GPU à précision égale, compatibilité, allocations, empreinte financière et performance bout en bout. |

### Pointage de la reprise

- [x] Consigner la référence et les limites de phase 4.
- [x] Consigner l’audit du bruit du 20 décembre 2026 et sa preuve de concept backward temporaire.

**P0 · Fiabilisation quantitative**

- [ ] `MTF-P0-01` · Limite Heston QE à faible `xi`
- [ ] `MTF-P0-02` · Mémoire de P₀ Legacy et file
- [ ] `MTF-P0-03` · Horloges PayScript et `T` en continuation
- [ ] `MTF-P0-04` · Diagnostic du bruit Inner par horizon et par population
- [ ] `MTF-P0-05` · Qualifier les distributions et les probabilités conditionnelles
- [ ] `MTF-P0-06` · Backward Quadrature GBM et Local Vol, mono-actif après fixing

**P1 · Performance et précision**

- [ ] `MTF-41-06` · Backward Local Vol avant fixing, famille V(t,S;F)
- [ ] `MTF-41-07` · Backward Phoenix mémoire
- [ ] `MTF-41-08` · Adapter le budget Inner par date et population
- [ ] `MTF-41-02` · Sobol randomisé et pont brownien
- [ ] `MTF-41-03` · Antithétiques et variables de contrôle en continuation
- [ ] `MTF-41-01` · Lots dynamiques et plusieurs workers au sein d’un job
- [ ] `MTF-41-04` · Qualifier Dupire, Heston, LSV et queues sur produits longs

**P1 · MtF portefeuille**

- [ ] `MTF-50-01` · Scénarios communs, facteurs et calendriers mutualisés
- [ ] `MTF-50-02` · Mutualiser les continuations financièrement compatibles
- [ ] `MTF-50-03` · NAV, P&L, cash-flows, VaR/ES et concentrations

**P2 · Extensions quantitatives et métier**

- [ ] `MTF-60-01` · Forward Delta, Gamma, Vega, Theta, Rho, dividendes et corrélations
- [ ] `MTF-60-02` · Distributions et couvertures agrégées
- [ ] `MTF-80-01` · Couverture, coûts de transaction et attribution du P&L
- [ ] `MTF-70-01` · LSMC, régression, proxys et surfaces précalculées
- [ ] `MTF-70-03` · Étendre l’éligibilité backward aux produits et états supplémentaires
- [ ] `MTF-80-03` · Funding, crédit émetteur et dynamique physique de volatilité
- [ ] `MTF-41-05` · Reprise persistante interne au job, si le besoin est établi

**P3 · Intégration, gestion dynamique et explorations**

- [ ] `MTF-80-02` · Réinvestissement et renouvellement des autocalls
- [ ] `MTF-80-04` · Projection des décisions de gestion dynamique
- [ ] `MTF-90-01` · Indices, stratégies, fonds et ETF d’autocalls prospectifs dans QISTRA
- [ ] `MTF-70-02` · Étude GPU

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
