# Paniers en vol stochastique : variances corrélées comme les spots — 07/12/2026

Correction demandée par Philippe le 07/12/2026, à la suite d'une campagne de comparaison
GBM / Dupire / LSV sur autocalls (Athéna 3 ans, données au 04/12/2026). Les chiffres ci-dessous
sont des **mesures d'instance** sur ces produits et ces marchés, pas des constantes.

## Le défaut

En Heston, en SABR et en LSV, chaque sous-jacent tirait son choc de vol de façon indépendante
(`Zv` / `Za` dans `monte_carlo.py`). La vol d'un titre n'était reliée aux autres que par son propre
spot, via ρ_h (ou ρ en SABR). Deux variances n'étaient donc corrélées qu'à ρ_h,i × ρ_h,j × ρ_ij,
soit **0,41** pour trois banques françaises à 0,84 avec ρ_h = −0,7.

Conséquence : les vols se dispersaient et le panier se **décorrélait** d'autant plus que la vol de
vol montait. Aucun paramètre ne réglait cette corrélation, et rien ne la signalait à l'écran.

Sur le worst-of BNP / GLE / ACA (corrélation saisie 0,84), le put worst-of à 3 ans sans rappel se
pricait en LSV comme un panier Dupire à corrélation réduite. La corrélation équivalente s'obtient
en baissant celle de Dupire jusqu'à retrouver le prix du put :

| LSV | Put worst-of sans rappel | Corrélation Dupire équivalente |
|---|---|---|
| ξ 35 % (défaut) | 24,09 % | 0,81 |
| ξ 100 % | 27,43 % | 0,63 |

L'émetteur est long de ce put. La décorrélation lui affichait une marge qui n'existe pas dès que
la corrélation se couvre ou se price à son niveau de marché.

## La correction

`diffusion._correlated_vol_shocks` fait passer, à chaque pas, la jambe indépendante de la vol par
le facteur de corrélation des actifs (le même que celui des spots). La corrélation entre deux vols
vaut alors ρ_ij quand les ρ_h des deux titres sont égaux. La corrélation spot-spot ne change pas, et
la matrice jointe reste définie positive par construction.

- **Les trois modèles :** Heston, SABR et LSV, en pricing, en Greeks et en Mark-to-Future, qui
  partagent ces diffusions.
- **Taux stochastique :** avec un facteur de taux actif, le bloc spot devient chol(R − a a'), dont
  les lignes ne sont plus de norme 1. Le moteur passe donc `vol_factor = chol(R)` aux jambes de vol
  (`monte_carlo.run_mc`) ; sinon chaque vol de vol aurait été réduite.
- **Un sous-jacent seul est inchangé au bit près :** sa jambe est rendue telle quelle.

## Mesures après correction — worst-of BNP / GLE / ACA

Réglages : Athéna 3 ans annuelle, barrière à maturité, coupon 10 %, profil Actions, taux plat
3,04 %, 20 000 trajectoires, 52 pas par an. Écart à GBM en bp :

| | Dupire | LSV ξ 35 % | LSV ξ 70 % | LSV ξ 100 % |
|---|---|---|---|---|
| Avant | −57 | −114 | −337 | −577 |
| **Après** | −57 | **−40** | −117 | −232 |

Le put worst-of sans rappel, lui, revient vers le niveau Dupire :

| | Avant | Après | Corrélation équivalente après |
|---|---|---|---|
| Put worst-of, LSV ξ 35 % | 24,09 % | 23,49 % | 0,83 |
| Put worst-of, LSV ξ 100 % | 27,43 % | 24,64 % | 0,78 |

Les vanilles de chaque titre sont identiques avant et après, ce qui est attendu : la loi marginale
n'est pas touchée.

En LSV ξ 35 %, le panier se comporte désormais comme le SX5E et STM : le LSV **réduit** le gain de
smile mesuré en Dupire (+17 bp par rapport à Dupire). En effet, une partie de la queue gauche
provient de trajectoires déjà rappelées.

À ξ 100 %, il reste une décorrélation (0,78). Elle tient au modèle, pas au code : des vols
corrélées à 0,84, et non à 1, divergent encore. Sur deux actifs à 0,84 avec une vol de vol de
100 %, la corrélation des rendements à 1 an passe de 0,50–0,58 à 0,72–0,76 selon le modèle
(`test_stochastic_vol_correlation.py`).

## Paramètre exposé : la corrélation des vols

Demandé par Philippe le 07/12/2026, pour caler ou stresser la corrélation vol-vol, que la
correction avait figée à celle des spots.

- **Le paramètre.** `vol_corr_share`, par sous-jacent, entre 0 et 1, appelé λ ci-dessous. Les
  jambes de vol de i et j sont corrélées à √(λi·λj)·ρij (`diffusion.vol_leg_factor`). Cette
  matrice vaut D·C·D + (I − D²), avec D = diag(√λ), et reste donc définie positive par
  construction.
  - **100 % (défaut)** : les vols sont corrélées comme les spots, ce qui est la correction
    ci-dessus.
  - **0 %** : les vols sont indépendantes, comme avant le 07/12. Le résultat est identique au bit
    près, ce qu'un test vérifie.
- **Où le saisir.** Le champ « Corr. des vols (% corr. spots) » prend des valeurs de 0 à 100 %, par
  pas de 5. Il n'apparaît qu'en Heston, SABR ou LSV, et sur un panier de deux sous-jacents ou plus.
  - Il est présent dans l'onglet Marché du Pricer et dans la RFQ (création et détail).
  - Il est repris dans la revue de pricing au booking et dans le récapitulatif.
  - Le front React a reçu la même passe (`docs/projects/pricing/CORRELATION_VOLS_PANIER_2026-12-07.md`
    du dépôt structura-react).
- **Payloads inchangés.** `UnderlyingParams` omet le champ quand il vaut 1. Un deal, une RFQ ou
  une configuration enregistrés avant le 07/12 repartent à 100 %.
- **En cours de vie.** La revalorisation recopie le sous-jacent du snapshot de booking champ par
  champ (`api/inlife._snapshot_underlying`, `inlife_valuation._engine_underlyings`,
  `valuation_context._PCT_FIELDS`). Le champ y a été ajouté. Sans lui, un deal booké à 60 % se
  serait revalorisé à 100 % sans que rien ne le signale.
- **Le prix bouge.** Sur deux titres à 0,84 en Heston, SABR et LSV, le put worst-of 2 ans
  renchérit quand la part passe de 100 % à 50 %, puis à 0 % (`test_share_moves_a_worst_of_put`).

## Ce que cela change

- **Prix multi-sous-jacents :** tout prix en Heston, SABR ou LSV sur plusieurs sous-jacents bouge,
  y compris la revalorisation d'un deal booké dans ces modèles. Les prix mono-sous-jacent, GBM et
  Dupire sont inchangés.
- **Tests :**
  - `test_engine.py` : les boucles de référence Heston et SABR corrèlent maintenant leurs jambes de vol ;
  - `test_vol_model_validation.py` : la réplique mono reçoit le choc de vol corrélé de son titre ;
  - `test_stochastic_vol_correlation.py`, nouveau, exige que deux titres identiques à corrélation 1
    suivent une seule trajectoire, que la corrélation du panier remonte et que les jambes de vol
    gardent la corrélation actions sous facteur de taux.

## Constats de la campagne qui restent valables

- **Dupire contre GBM.**
  - Le moteur fait bien bouger le prix, et le signe dépend du produit : −162 bp sur l'Athéna
    SX5E, +142 bp sur STM avec un coupon de 20 %.
  - Un écart nul à l'écran signale le plus souvent un sous-jacent sans surface de vol.
- **LSV sur un titre seul.**
  - Le gain de smile se réduit quand ξ monte : SX5E −162 → −117 bp à ξ 35 %.
  - ξ 100 % est mal calibré à 52 pas sur un indice à 16 % de vol ; 208 pas corrigent les puts.
- **Grille 52 contre 208 pas.**
  - En mode « weekly », la barrière américaine est observée sur la grille de simulation.
  - 208 pas la renchérissent de 2 à 19 bp, à peu près autant dans tous les modèles.
  - Sur un worst-of de 3 titres sur 3 ans, le budget de calcul refuse 10 000 trajectoires à
    208 pas.

## Reste à faire

- **Calibrage de la corrélation des vols :** le paramètre se saisit, mais aucune source de marché
  ne le propose encore. Ni la calibration ni le profil de marché ne le remplissent.
- **Client API généré :** `frontend/src/api/generated.js` n'est pas régénéré. Sa régénération
  emporterait une quarantaine de routes taux et crédit déjà en retard, sans rapport avec cette
  passe, et `test_les_fonctions_generees_ont_des_noms_uniques` y échoue (85 contre 83).
- **^STOXX50E :** le q = 0 de l'indice reste à corriger, une fois que Philippe l'aura redemandé.
