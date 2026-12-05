# Audit — Études · backtest d’un portefeuille de produits structurés et de sa couverture

**5 décembre 2026 — `main`, commit `778858e` (backend et Vue), `structura-react` sur `main`.**
Revue de code complète du module, 54 tests ciblés relancés, quatre sondes sur le moteur réel.
Aucun code applicatif modifié, rien commité.

**Suivi au 05/12 (même jour)** — lot « Conventions de desk » codé : M2, M3, M4 et M5 corrigés,
B1 traité pour les dividendes et les conventions. Puis M1 codé : book netté des émissions.
Statut sous chaque constat, mesures en section 5. Rien commité.

## Périmètre retenu

Dans **Études**, le seul backtest est **Backtest de couverture** (`/etudes/couverture`), présent
dans les deux fronts. Il rejoue une **campagne** : jusqu’à 6 sous-jacents × 36 dates de départ
(48 émissions au plus). Chaque émission est un produit vendu par le desk : Athéna, Phoenix,
Phoenix mémoire, call, put ou straddle européens. Le moteur le couvre selon plusieurs règles delta
et vega, au fil de l’historique. C’est ce module qui est audité, sous l’angle « portefeuille de
produits structurés ».

| Couche | Fichiers relus intégralement |
|---|---|
| Contrat | [hedge_study.py](../../backend/app/core/hedge_study.py) |
| Moteur | [hedge_backtest.py](../../backend/app/core/hedge_backtest.py) (1 037 l.), [hedge_pricing.py](../../backend/app/core/hedge_pricing.py), [hedge_pnl.py](../../backend/app/core/hedge_pnl.py), [hedge_vega_target.py](../../backend/app/core/hedge_vega_target.py), [hedge_search.py](../../backend/app/core/hedge_search.py) |
| Services, API, base | [services/hedge_studies.py](../../backend/app/services/hedge_studies.py), [hedge_market_vol.py](../../backend/app/services/hedge_market_vol.py), [api/hedge_studies.py](../../backend/app/api/hedge_studies.py), migration `m0004` |
| Fronts | [HedgeStudyView.vue](../../frontend/src/views/HedgeStudyView.vue) ; React : `HedgeData.ts`, `HedgeComparison.ts`, `HedgeResults.tsx`, `HedgeAssumptions.tsx`, `HedgeForm.tsx` (lus en partie) |
| Notes | [BACKTEST_COUVERTURE.md](../projects/studies/BACKTEST_COUVERTURE.md), [audit du 03/12](AUDIT_BACKTEST_COUVERTURE_2026-12-03.md) |

## Verdict desk

**La comptabilité est saine. Le module ne fait pas encore ce qu’un desk appelle un backtest de
portefeuille, et plusieurs conventions faussent le P&L qu’on en tire.**

- **Ce qui tient.** Le book est autofinancé et le pont de P&L se réconcilie : tests verts,
  contrôles du 03/12 sur 23 816 arrêtés. Trois des quatre P1 du 03/12 sont corrigés :
  - séance manquante refusée ;
  - vente sans bid refusée ;
  - comparatif React par configuration et par empreintes.
- **Ce qui manque.** Une campagne n’est pas un portefeuille : chaque émission porte son propre book.
  Il n’y a ni netting des deltas et vegas, ni Greeks agrégés. La concentration des barrières reste
  invisible, ainsi que le drawdown du book.
- **Ce qui biaise le P&L.**
  - Couverture initiale et débouclage décalés d’une séance.
  - Indices sans dividendes.
  - Taux figés sur l’historique ; bénéfice de funding compté à J0 puis repris.
  - Hedge vega 1:1 en options 6 mois sur un produit de 2 ou 3 ans, avec une vol de marquage
    réalisée.
  - Solveur entraîné sur les seules émissions soldées.
- **Bugs.**
  - Le front Vue est resté sur l’ancienne version (sans dividendes par défaut, comparatif par
    nom).
  - Le budget de calcul ne mesure qu’un seul Monte Carlo.
  - Le cache de marks peut survivre à une modification des formules.

Les montants des sondes ci-dessous sont **des mesures d’instance** : un produit synthétique, un
chemin construit et des hypothèses plates. Ils démontrent un mécanisme et ne constituent pas des
ordres de grandeur généraux.

---

## 1. Mauvaises compréhensions métier

### M1 · P1 — Une campagne n’est pas un portefeuille

[`replay_issuance`](../../backend/app/core/hedge_backtest.py#L670) crée un `Book` par règle **et
par émission**. La note méthodologique l’assume : « Une campagne compare les émissions
individuellement ». Elle renvoie « les books à plusieurs lignes simultanées » aux extensions. Le
résultat React liste les émissions et n’affiche aucun agrégat
([HedgeResults.tsx](../../../structura-react/src/features/studies/hedge/HedgeResults.tsx#L387)).

Côté desk, c’est précisément le portefeuille qui porte le risque. Une échelle d’autocalls mensuels
sur un même sous-jacent a les conséquences suivantes :

- **Les deltas et les vegas se compensent en partie entre émissions.** Couvrir chaque ligne à part
  surestime les frais et le nombre d’ordres, et double les hedges vega.
- **Les barrières se concentrent.** Des dizaines de KI à 60 % du même niveau de départ, ou des
  barrières de rappel voisines, créent un gamma de book que l’analyse ligne à ligne ne montre pas.
  C’est le risque qui a coûté cher aux books autocall en mars 2020.
- **Le drawdown et la perte en scénario se mesurent au niveau du book**, pas comme une moyenne de
  drawdowns individuels.
- **Le solveur** traite des émissions qui se chevauchent comme des tirages distincts. Les blocs du
  bootstrap corrigent l’intervalle, pas l’objectif.

**Attendu** — un mode « book » :
- plusieurs émissions vivantes simultanément ;
- une ligne de hedge par sous-jacent sur le delta **net** ;
- vega net par bucket de maturité ;
- P&L, drawdown, VaR et chocs du book ;
- carte des barrières (nominal par niveau et par date d’observation).

Le rejeu par émission sert ensuite de vue de détail.

**Statut au 05/12 — corrigé**, mode « Book netté des émissions »
([`hedge_book.py`](../../backend/app/core/hedge_book.py), méthodologie dans
[BACKTEST_COUVERTURE.md](../projects/studies/BACKTEST_COUVERTURE.md#book-netté-des-émissions)).
Philippe a rendu trois arbitrages :

- netting du delta **et** du vega : une ligne spot et une poche options par sous-jacent et par
  règle ;
- chocs par revalorisation Monte Carlo complète de chaque émission vivante en fin de mois ;
- React complet, Vue en synthèse.

Le book a une trésorerie commune. Il affiche la VaR 99 %, l’ES 97,5 % et le drawdown sur le P&L
de marché, le vega par maturité résiduelle et la carte des barrières. Il est actif par défaut
pour une nouvelle étude et absent d’une archive.

**Sonde** [probe_book.py](backtest-couverture-2026-12-05/probe_book.py) : six Athéna 6 mois émis
chaque mois de janvier à juin 2024, 1 M€ chacun, sur un chemin synthétique avec un krach de
−25 % en quinze séances en mai.

| Règle | P&L book | Émissions isolées | Frais book / isolés | Ordres spot | Ordres options |
|---|---:|---:|---:|---:|---:|
| Produit seul | −27 760 € | −27 092 € | 0 / 0 | 0 / 0 | 0 / 0 |
| Delta quotidien | −110 000 € | −109 979 € | 1 420 / 2 204 € | 197 / 498 | 0 / 0 |
| Delta hebdomadaire | −78 003 € | −90 530 € | 383 / 628 € | 12 / 29 | 0 / 0 |
| Delta + vega | −57 937 € | −82 050 € | 9 584 / 8 576 € | 219 / 553 | 37 / 112 |

**Lecture, sur cette instance.**

- **Le delta se nette comme attendu.** En delta quotidien, le book place 60 % d’ordres spot en
  moins et paie 36 % de frais en moins. Son P&L ne s’écarte de celui des émissions isolées que
  de 21 €.
- **L’écart book − isolés n’est pas un gain de netting.** En delta hebdomadaire, il atteint
  12 527 €. Le book compte ses revues depuis la première émission, chaque émission isolée depuis
  son strike, et sur un krach de quinze séances la phase des revues décide du P&L. Le produit
  seul isole l’effet de trésorerie : −668 €, puisque le book porte le cash des émissions
  soldées.
- **Le vega se nette sur ses variations, pas sur son niveau.**
  - Chaque émission est longue de vega, puisque le desk détient le put à barrière, et la poche
    vend des puts.
  - Les frais d’options valent 2,0 % de la prime des deux côtés. Ils suivent la prime traitée,
    pas le nombre d’ordres. Détail dans
    [probe_book_vega.py](backtest-couverture-2026-12-05/probe_book_vega.py).

  | Revue vega | Contrats book / isolés | Prime book / isolés | Frais totaux book / isolés | P&L book / isolés | Ordres plafonnés |
  |---|---:|---:|---:|---:|---:|
  | Toutes les 5 séances | 442 362 / 404 130 | 369 207 / 311 144 € | 9 584 / 8 576 € | −57 937 / −82 050 € | 2 / 0 |
  | Chaque séance | 449 700 / 681 904 | 554 301 / 582 891 € | 13 100 / 13 951 € | −81 206 / −91 794 € | 15 / 0 |

  - **Revue quotidienne** : le calendrier ne joue plus. Le book traite 34 % de contrats en moins
    et paie 6 % de frais en moins, parce que les variations de vega d’une émission à l’autre se
    compensent.
  - **Revue toutes les cinq séances** : la phase des revues l’emporte. Le book place trois fois
    moins d’ordres, mais traite plus de prime.
  - Pendant le krach, le book bute sur le plafond de 100 000 contrats de la ligne, que chaque
    émission isolée a pour elle seule. Les P&L ne sont donc pas à périmètre égal.
- **Les chocs de fin de mois montrent un risque que la vue par émission ne montrait pas.** Ce
  sont des P&L desk : un chiffre positif est un gain.

  | Choc | Produit seul | Delta quotidien | Delta + vega |
  |---|---:|---:|---:|
  | Spot −30 % au 30/04 | +192 784 € | +98 654 € | +54 428 € |
  | Spot −30 % au 31/05 | +1 167 372 € | +989 786 € | −6 720 € |
  | Spot −10 % au 31/05 | +162 005 € | +102 810 € | −75 597 € |

  - Au 31/05, après le krach, trois émissions sont vivantes, à 26 à 28 % de leur protection.
  - Le desk détient leur put à barrière : non couvert ou couvert en delta seul, il gagne sous
    tous les chocs baissiers.
  - La poche vega a vendu 64 095 puts au plus bas pour aplatir ce vega. Elle a vendu en même
    temps la convexité. Le book couvert en delta + vega perd donc 75 597 € si le marché reprend
    10 % de baisse.
  - Le choc de vol de +5 points vaut 44 055 € sans poche vega et 9 267 € avec.

  Ce risque de queue ne se voyait dans aucune émission prise seule. Il rejoint M6 : un vega
  couvert à plat, en puts courts, sur un book dont le risque est concentré près des barrières.

### M2 · P1 — Couverture initiale et débouclage décalés d’une séance

Tout ordre est calculé à la clôture et exécuté à la clôture **suivante**
([`signal`](../../backend/app/core/hedge_backtest.py#L507) →
[`execute`](../../backend/app/core/hedge_backtest.py#L226)). C’est juste pour un rééquilibrage, car
cela évite le biais d’anticipation. C’est faux aux deux dates contractuelles :

- **Au strike**, le desk achète son delta dans l’enchère de clôture qui fixe S₀. Le delta initial en
  pourcentage du nominal est connu avant la clôture. L’ordre se passe en montant, sans regarder le
  cours, sans biais d’anticipation.
- **Au rappel ou à l’échéance**, le desk déboucle dans la même enchère de fixing. Le moteur garde
  les titres une nuit sans produit en face
  ([produit inactif → `Intent(day, 0.)`](../../backend/app/core/hedge_backtest.py#L514)).

**Sonde A** ([probe_hedge_lags.py](backtest-couverture-2026-12-05/probe_hedge_lags.py)). Le
produit est un Athéna 6 mois trimestriel de 1 M€, sur un chemin synthétique XPAR : +5 % la séance
qui suit le strike, rappel le 02/04/2024, −4,9 % la séance suivante.

| Règle « Delta quotidien » | Résultat |
|---|---|
| 1er ordre spot | signal 02/01, exécuté le **03/01 à 105** (strike 100) |
| P&L de la 1re séance, non couverte | **−4 067 €** |
| Titres détenus à la clôture du rappel, produit éteint | **1 113** |
| P&L de la séance suivant le rappel | **−5 598 €** |
| P&L final : delta quotidien / produit seul | −30 800 € / −22 327 € |

Sur ce chemin, les deux séances parasites coûtent 9 665 €. C’est plus que l’écart total entre
couvert et non couvert (−8 473 €) : le hedge paraît pire que l’absence de hedge pour un motif
purement conventionnel. En espérance, l’effet est nul. Sur un historique réel, il ajoute deux
expositions nues par émission. La plus coûteuse arrive au rappel, quand le delta du digital est
élevé.

**Attendu** — exécution au fixing pour le hedge initial et pour le débouclage contractuel, le
décalage d’une séance étant conservé pour les rééquilibrages. Si l’option reste désactivable,
isoler « première séance » et « débouclage » dans le pont.

**Statut au 05/12 — corrigé**, lot « Conventions de desk ». Option `fixing_execution`, active par
défaut pour une nouvelle étude, inactive pour une archive. Sonde A’
([probe_desk_conventions.py](backtest-couverture-2026-12-05/probe_desk_conventions.py)), même
chemin : 992 titres achetés au strike, aucun titre détenu après le rappel. Le P&L du delta quotidien
passe de −30 800 € à **−20 235 €**, soit +10 565 €. Le résidu d’attribution du jour du strike est nul.

### M3 · P1 — Dividendes du hedge spot : indice sans dividende, Vue sans dividende, un seul q

Trois défauts distincts produisent le même effet : la position longue de couverture perd des
dividendes que le pricing suppose.

1. **Indices.** Le hedge sur indice est un « équivalent spot synthétique » sur l’indice **prix**.
   Yahoo ne publie aucun dividende pour un indice prix. Vérifié le 05/12 :
   `load_yahoo_cash_dividends("^STOXX50E", 2023-01-01, 2024-12-31)` renvoie **0 ligne, sans
   erreur**, contre 2 pour `GLE.PA`. L’écran affiche « Yahoo Finance · aucun détachement »
   ([HedgeAssumptions.tsx](../../../structura-react/src/features/studies/hedge/HedgeAssumptions.tsx#L33)),
   comme pour une action qui ne verse rien. Le delta long du desk perd alors tout le rendement de
   l’indice, alors que le forward du pricing retient `q`. Un desk couvre un indice en **futures** :
   la base porte les dividendes implicites et le risque se limite à l’écart entre dividendes
   réalisés et implicites.
2. **Front Vue.** Le payload n’envoie pas `cash_dividend_source`
   ([HedgeStudyView.vue](../../frontend/src/views/HedgeStudyView.vue#L300)) : la source vaut
   `manual` avec une liste vide. Sonde B, même chemin avec un détachement de 3,00 au 15/02 : non
   importé, il coûte **2 030 €** (environ 677 titres × 3,00) au delta quotidien.
3. **Un seul `q` pour tous les titres.** `HedgeMarket.dividend`, `dividend_decay` et `borrow_rate`
   sont des scalaires ([hedge_study.py](../../backend/app/core/hedge_study.py#L69)). Une campagne
   SG + Euro Stoxx 50 price les deux avec le même rendement. Le CLAUDE.md impose pourtant
   `dividend_profile(ticker, asof)`.

**Attendu**
- Indice : P&L de future, F tiré de la courbe q, ou points de dividende importés ; « 0 détachement »
  sur un indice traité comme une erreur.
- `q` par titre et par date de départ, tiré de `dividend_profile` et figé dans la bande.
- Vue aligné sur React (Yahoo par défaut).

**Statut au 05/12 — corrigé**, avec trois arbitrages de Philippe :
- indice couvert en **future synthétique** : le hedge encaisse le `q` de pricing, les détachements
  de l’indice sont ignorés et signalés, le risque dividende réalisé contre implicite est exclu ;
- `q` **glissant 12 mois daté**, calculé à chaque arrêté sur la bande Yahoo figée (convention
  `yield_declared`) ; un rendement saisi par titre prime ; les indices lisent le rendement saisi ;
- Vue aligné sur React : Yahoo par défaut, rendement glissant, saisie par titre.

Sonde B’’, même chemin avec détachements de 3,00 en 2023 et en 2024 : `q` au strike 3,00 %, marge
−12 119 € contre −12 593 € à 2 % saisi, P&L du delta quotidien −17 105 € contre −18 205 €. Ce sont
des mesures d’instance, sur un chemin synthétique.

### M4 · P1 — Taux et funding figés sur tout l’historique

Une seule courbe, ou le taux plat de **3 %** par défaut, sert à tous les arrêtés. Elle porte à la
fois le portage du cash ([`Book.fund`](../../backend/app/core/hedge_backtest.py#L153)) et les marks.
Une étude 2020-2023 rémunère donc le cash à 3 % en pleine période de taux négatifs, et ne voit pas
la hausse de 2022 sur le MtM de la note.

L’effet ne se limite pas au niveau : il change le classement. Sur l’archive SG du 03/12, le
financement net vaut +19 934 € en delta seul et +49 575 € en delta + vega. L’écart vient du cash
des primes d’options vendues, rémunéré au taux fictif.

Les modèles JSON de courbes « préparent une demande à copier dans une IA ». Ce n’est pas une
source de marché auditable.

**Attendu** — courbe €STR/OIS **datée** (BCE), figée dans la bande, appliquée au portage
quotidien et aux marks de chaque arrêté ; spread émetteur daté s’il existe ; provenance affichée.

**Statut au 05/12 — corrigé**, sur l’arbitrage « courbe AAA BCE datée ». Les marks lisent la courbe
zéro AAA de la zone euro du jour, le cash l’€STR (EONIA − 8,5 pb avant octobre 2019), les deux
figés dans le snapshot avec leur provenance. Un facteur **Taux et dividende implicite** entre dans
l’attribution quotidienne. Deux limites restent : la courbe AAA est souveraine, sa base contre
l’OIS n’est pas corrigée ; le spread émetteur n’est pas daté.

### M5 · P2 — Le bénéfice de funding est compté à J0 puis repris sur la vie

Le produit est actualisé à OIS + spread émetteur, ce qui améliore la marge à l’émission. Le cash
encaissé ne rapporte que l’OIS (`cash_spread` ne s’applique qu’au découvert). Le passif s’accrète
donc au taux OIS + spread et efface la marge de funding.

**Sonde C**, 100 pb de spread émetteur, même chemin :

| | Spread 0 | Spread 100 pb |
|---|---:|---:|
| Marge initiale | −12 593 € | −8 749 € (**+3 844 €**) |
| Ligne « Variation et flux du produit » | −17 407 € | −21 251 € (**−3 844 €**) |
| P&L final « Produit seul » | **−22 327 €** | **−22 327 €** |

L’écran annonce une marge que le backtest ne laisse jamais au desk.

**Attendu** — choisir une convention et l’écrire :
- vue desk avec FTP : le cash levé par la note est rémunéré à la courbe de funding de l’émetteur ;
- ou marks OIS sans funding dans la marge.

**Statut au 05/12 — corrigé**, convention **FTP** retenue par Philippe. Le passif de la note est
crédité chaque jour du spread émetteur à sa maturité résiduelle, l’excédent de cash reste à l’€STR.
Sonde C’ à 100 pb : produit seul −22 327 € sans FTP, **−19 719 €** avec, dont FTP 2 598 €. Le gain de
funding se réalise sur la vie effective : le rappel au premier trimestre en abandonne une part par
rapport aux 3 844 € comptés à l’émission sur la vie espérée.

### M6 · P1 — Hedge vega : ténor inadapté et vega parallèle

Règle par défaut : put 90 % **6 mois**, strike au forward, roll à 15 jours, dimensionné 1:1 sur le
vega **parallèle** d’un produit de 2 à 3 ans ([`default_rules`](../../backend/app/core/hedge_study.py#L192)).
Or la vol courte bouge davantage que la vol longue, à peu près en √T. Un vega parallèle apparié
1:1 en options courtes revient à vendre du gamma court et de la convexité de krach pour neutraliser
un vega long.

**Sonde F** ([probe_vega_stress.py](backtest-couverture-2026-12-05/probe_vega_stress.py)) :
Athéna 2 ans trimestriel, vol plate 22 %, au strike. Le desk est long vega de **3 607 €/pt** et
long gamma. La neutralisation demande 17 222 puts 6 mois, contre 7 516 puts 2 ans. P&L d’une
séance, delta couvert à la clôture précédente :

| Choc | Produit seul | + puts 6M vendus | + puts 24M vendus |
|---|---:|---:|---:|
| Spot −20 %, vol +10 pts parallèle | +97 598 € | **−21 383 €** | +46 308 € |
| Spot −20 %, vol 2 ans +7 / 6 mois +14 pts | +82 843 € | **−50 478 €** | +41 317 € |

La couverture 6 mois transforme la convexité de krach naturelle du desk en perte. C’est cohérent
avec l’archive SG du 03/12 : −446 k€ pour le delta + vega, dont −1,01 M€ de « reste dû au spot ».
Le −79 % de vega moyen affiché mesure une sensibilité au modèle, pas une réduction de risque.

**Attendu**
- Vega par bucket de maturité, et de strike pour le skew.
- Vega pondéré √(T_ref/T) en option.
- Maturité de couverture proche de la vie espérée du produit.
- Scénario de krach (spot × vol en structure par terme) comme contrainte de dimensionnement.
- Gamma et perte de krach de la poche options affichés avant exécution.

### M7 · P1 — La vol de marquage est un proxy, pas l’implicite du produit

- Source par défaut React : vol **réalisée** 252 séances (convention Pricer,
  [hedge_market_vol.py](../../backend/app/services/hedge_market_vol.py#L39)). Elle accuse un retard
  d’environ six mois, n’a ni structure par terme ni skew. Après mars 2020, elle reste élevée
  jusqu’en 2021, alors que l’implicite est déjà redescendue.
- **VSTOXX** : vol implicite **30 jours**, appliquée à plat à un produit de 2 à 3 ans et aux options
  6 mois ([hedge_market_vol.py](../../backend/app/services/hedge_market_vol.py#L140)).

Le P&L terminal ne dépend du modèle qu’à travers les ratios de couverture : primes, payoffs et
hedges sont observés. En revanche le **drawdown**, objectif par défaut du solveur, et l’attribution
vega se lisent sur des marks fabriqués par ce proxy. L’« effet vol positif » relevé le 03/12 sur la
poche options en est un symptôme.

**Attendu**
- Libeller le résultat « scénario de vol », pas « marché ».
- Sur l’Euro Stoxx 50, utiliser les sous-indices VSTOXX par maturité, si le fichier STOXX les
  fournit (à vérifier).
- Sur une action, vol réalisée plus un écart implicite/réalisé et un skew déclarés comme hypothèses.

### M8 · P2 — Gap de barrière appliqué seulement sous la barrière

La barrière déplacée ne pilote le delta que si le spot est dans [B′, B[
([`active_barrier_gaps`](../../backend/app/core/hedge_backtest.py#L56)). Au-dessus de B, le delta
redevient contractuel.

**Sonde D** ([probe_gap_vega.py](backtest-couverture-2026-12-05/probe_gap_vega.py)) : Athéna
6 mois, rappel à 100 %, gap de 2 points, trois séances avant la constatation, 16 384 trajectoires.

| Spot | 97,5 | 98,5 | 99,5 | 99,9 | 100,1 | 100,5 |
|---|---:|---:|---:|---:|---:|---:|
| Delta retenu (titres) | −1 830 | −2 154 | −1 687 | **−1 499** | **−1 843** | −1 785 |

Le delta saute de 344 titres quand le spot franchit la barrière, et de 324 titres à 98 %. Les deux
discontinuités tombent là où le desk veut un hedge lisse.

**Attendu** — appliquer le niveau déplacé dans toute la fenêtre, des deux côtés de la barrière,
ou remplacer le digital par un call spread de surcouverture.

### M9 · P1 — Solveur : échantillon censuré et critère fragile

- **Censure.** Seules les émissions **soldées** entrent dans le réglage et la validation
  ([`solve_study`](../../backend/app/core/hedge_search.py#L177)). Une émission encore vivante à
  l’arrêté n’a pas été rappelée : c’est le chemin baissier. L’échantillon surpondère les rappels
  rapides, les plus bénins pour la couverture. Le nombre d’émissions écartées pour ce motif n’est
  pas affiché.
- **Critère.** Le drawdown par défaut dépend des marks (M7). Le P&L classé inclut la marge, qui
  varie d’une émission à l’autre avec la vol de pricing et n’a rien à voir avec la couverture.
- **Attendu.**
  - Comparer sur un horizon commun en incluant les émissions ouvertes (P&L et drawdown jusqu’à
    l’arrêté).
  - Classer l’erreur de couverture hors marge.
  - Afficher le nombre d’émissions censurées.

---

## 2. Bugs et défauts techniques

| Id | Prio | Constat | Preuve | Correction attendue |
|---|---|---|---|---|
| B1 | P1 | Le **front Vue** est resté sur l’ancienne version et reste accessible depuis l’accueil Études. Ses défauts : pas de dividendes (M3), vol manuelle plate à 22 %, pas de revue delta après option, comparatif **par nom** (P1 du 03/12, ouvert ici), bouton « Rejouer à l’identique ». Sa règle « Delta + vega » a un strike `fixed`, celle de React un strike `forward` : le même nom recouvre deux règles. | [payload](../../frontend/src/views/HedgeStudyView.vue#L300), [comparatif](../../frontend/src/views/HedgeStudyView.vue#L251), [bouton](../../frontend/src/views/HedgeStudyView.vue#L31) | Rediriger la route Vue vers React ou aligner défauts et comparatif. **05/12** : dividendes Yahoo et conventions de desk alignés ; vol plate, revue delta, comparatif et bouton restent ouverts. |
| B2 | P2 | **Budget de calcul** : `ensure_budget(estimate_mc(...))` évalue **un** Monte Carlo. La sonde A en a demandé **379** pour une vie de 3 mois et 2 règles. Une campagne de 48 émissions à 3 ans compte de l’ordre de 10⁵ Monte Carlo, exécutés dans un thread du processus API. | [API](../../backend/app/api/hedge_studies.py#L48), [worker](../../backend/app/services/hedge_studies.py#L379) | `estimate_mc_batch` (séances × réévaluations × émissions) et passage au module de calcul. |
| B3 | P2 | La **clé du cache de marks** ignore `hedge_pricing.py` (vanilles Black, `issue`, identités). Le résultat atteste désormais le moteur (`backtest_fingerprint`), mais un mark calculé avant une modification de formule reste servi si `PRICING_VERSION` n’est pas relevé à la main. | [clé](../../backend/app/core/hedge_pricing.py#L122), [empreinte](../../backend/app/services/hedge_studies.py#L108) | Inclure l’empreinte de `BACKTEST_ENGINE_FILES` dans `PriceCache.implementation`. |
| B4 | P2 | **Horizon dépendant des règles** (03/12, ouvert) : une émission s’arrête quand toutes ses poches sont vides. Le cash des stratégies déjà soldées continue de porter. | [arrêt](../../backend/app/core/hedge_backtest.py#L976) | Arrêté de comparaison indépendant des règles ajoutées. |
| B5 | P2 | **Ténor et roll** (03/12, ouvert) : `option_months=1` avec `roll_days=60` est accepté et provoque un roll à chaque revue. | [HedgeRule](../../backend/app/core/hedge_study.py#L175) | Validateur `roll_days < option_months × 30`. |
| B6 | P3 | **Vol de secours au jour le jour.** Si une source datée (VSTOXX, réalisée 60 séances, import) manque un jour, la vol manuelle (22 %) s’applique pour ce seul jour. Le mark saute et un faux effet vol apparaît. La source Pricer n’est pas touchée. À confirmer sur une archive. | [`volatility_input`](../../backend/app/core/hedge_pricing.py#L192) | Reporter le dernier niveau connu, ou refuser. |
| B7 | P3 | **Journal limité au 1er cas** au-delà de 4 émissions et en mode solveur (03/12, ouvert). Le P&L quotidien est absent des autres cas. | [detail](../../backend/app/services/hedge_studies.py#L225) | Calcul détaillé à la demande d’une émission, sur la bande figée. |
| B8 | P3 | **Cache jamais purgé** : `hedge_price_records` croît à chaque étude et survit à la suppression de l’étude. | [migration](../../backend/app/db/migrations/m0004_hedge_studies.py) | Politique de rétention par empreinte de moteur. |

## 3. Suivi des constats du 03/12

| Constat du 03/12 | État au 05/12 |
|---|---|
| P1 Comparatif par nom de règle | **Corrigé dans React** (clé de configuration, empreintes de bande et de moteur, hypothèses divergentes). **Ouvert dans Vue** (B1). |
| P1 Clôture manquante déplaçant les ordres | **Corrigé** : séances de place figées (`spot_sessions`), erreur explicite sur une séance ouverte sans cours. Test `test_spot_calendar_distinguishes_holiday_from_missing_close`. |
| P1 Vente à zéro sans bid | **Corrigé** : contrôle du côté exécuté après slippage, refus du panier. Test `test_option_sell_without_executable_bid_rejects_whole_order`. |
| P1 Classement sur le P&L terminal | **Partiel** : objectif drawdown, limites drawdown / perte journalière / delta / vega, refus. Restent la censure et le critère (M9). |
| P2 Rejeu et version du cache | **Partiel** : libellé React « Recalculer avec les données archivées », empreinte moteur dans le résultat. Clé de cache : B3. |
| P2 Horizon, roll, journaux | Ouverts (B4, B5, B7). |
| P2 Base de valorisation | Ouvert et précisé par M3, M4, M6 et M7. |

## 4. Axes d’amélioration, par ordre de traitement

1. **Conventions de desk (court).**
   - Exécution au fixing pour le strike et les constatations (M2). **Fait le 05/12.**
   - Dividendes : future sur indice, q par titre et par date, Vue aligné (M3, B1). **Fait le 05/12.**
   - €STR daté pour le portage et les marks (M4). **Fait le 05/12**, courbe AAA BCE pour les marks.
   - Convention de funding explicite (M5). **Fait le 05/12**, FTP.

   Ces corrections changent tous les P&L existants : à recetter sur les archives SX5E 2/3 et SG 4/5,
   puis à documenter dans la méthodologie.
2. **Vol et vega (moyen).**
   - Vega par bucket.
   - Maturité de couverture alignée sur la vie espérée.
   - Scénario de krach en structure par terme comme contrainte (M6).
   - Vol de scénario explicitement libellée, sous-indices VSTOXX par maturité (M7).
   - Gap appliqué des deux côtés de la barrière (M8).
3. **Vrai backtest de portefeuille (structurant, M1).** **Fait le 05/12** : book netté, delta et
   vega nets par sous-jacent, chocs de fin de mois, VaR/ES, carte des barrières. Le vega par
   bucket est affiché, pas couvert (reste dans le point 2).
   - Échelle d’émissions sur un sous-jacent ou un panier de titres.
   - Hedge sur le delta net, vega net par bucket.
   - P&L, drawdown et chocs du book, carte des barrières.
   - Coûts nettés.

   Le rejeu par émission devient la vue de détail. C’est l’outil qui répond à la question desk :
   « combien coûte la couverture de ce flux d’émissions, et où est le risque de queue du book ».
4. **Solveur.** Horizon commun avec émissions ouvertes, erreur de couverture hors marge, effectifs
   censurés affichés. Il ne devrait conclure qu’après les points 1 et 2 (M9).
5. **Industrialisation.** Budget réaliste et passage au module de calcul (B2), clé de cache (B3),
   rétention (B8), journal à la demande (B7).

## 5. Vérifications réalisées et limites

- **Tests** : `python -m pytest backend/tests/test_hedge_studies.py`, depuis la racine →
  **54 réussis** (41 fonctions, dont des cas paramétrés), 35 s.
- **Sondes** : quatre sondes sur les fonctions réelles du moteur, avec chemins synthétiques XPAR
  et 1 024 à 16 384 trajectoires. Les scripts et leurs sorties sont dans
  [backtest-couverture-2026-12-05/](backtest-couverture-2026-12-05/). Pour les rejouer, lancer
  `PYTHONIOENCODING=utf-8 ..\..\..\.venv\Scripts\python.exe <sonde>.py` depuis ce dossier, environ
  1 minute chacune. Rejouées une seconde fois depuis ce dossier : sorties identiques.
- **Donnée externe** : un appel Yahoo pour les dividendes de `^STOXX50E` et `GLE.PA`.
- **Non fait** :
  - Aucune archive d’étude relue : la base qui contient `hedge_study_runs` n’a pas été trouvée
    parmi les installations locales. Les chiffres SG et SX5E cités viennent de l’audit du 03/12.
  - Pas de parcours dans l’interface, pas de suite backend complète, pas de tests React relancés.
- **Lot « Conventions de desk » (05/12)** :
  - `backend/tests/test_hedge_studies.py` → 54 réussis, comportement archivé inchangé ;
    `backend/tests/test_hedge_desk_conventions.py` → 15 réussis (exécution au fixing, q glissant,
    future synthétique, courbe BCE avec portail simulé, FTP, validations).
  - Sonde [probe_desk_conventions.py](backtest-couverture-2026-12-05/probe_desk_conventions.py) :
    la référence A redonne −30 800 € à l’euro près ; A’, B’’ et C’ chiffrent les corrections.
  - Chargeur BCE vérifié en direct sur la fenêtre du 26/09 au 04/10/2019, qui raccorde EONIA et €STR.
  - React : typecheck, lint, 39 tests du domaine et build verts. Vue : build vert.
  - Pas de parcours dans l’interface ni d’étude réelle relancée sur la courbe BCE.
- **Lot M1 « book netté » (05/12)** :
  - `backend/tests/test_hedge_book.py` → 9 réussis :
    - book non couvert égal à la somme des émissions ;
    - ligne spot sur le delta net de la veille ;
    - delta de chaque émission traité dans la clôture de son fixing ;
    - poche options sur le vega net ;
    - choc mensuel recalculé émission par émission ;
    - vega par bucket ;
    - activation et échec ;
    - VaR/ES empiriques.
  - `test_hedge_studies.py` et `test_hedge_desk_conventions.py` → 69 réussis : le rejeu par
    émission est inchangé.
  - Sondes, à 1 024 trajectoires et environ trois minutes chacune :
    - [probe_book.py](backtest-couverture-2026-12-05/probe_book.py) ;
    - [probe_book_vega.py](backtest-couverture-2026-12-05/probe_book_vega.py), lancée avec `5`
      puis `1`. Le script garde les journaux de chaque émission, que l’étude retire au-delà de la
      première quand elle en compte plus de quatre.

    Deux passages ont donné des sorties identiques.
  - React : typecheck, lint, 43 tests des deux fichiers du domaine (5 nouveaux) et build verts.
    Vue : build vert.
  - Pas de parcours dans l’interface ni d’étude réelle relancée en mode book.
- **Portée des chiffres** : produit synthétique (Athéna 6 mois à coupon 2 % par trimestre et vol
  plate à 22 %, d’où une marge négative), chemins construits. Ils prouvent les mécanismes ; ils ne
  mesurent pas l’effet sur un historique réel.
