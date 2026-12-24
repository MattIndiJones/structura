# Référence du langage PayScript

Document unique décrivant tout ce qu'un script a le droit d'écrire. Il sert à
deux usages :

1. documentation pour l'utilisateur ;
2. corps du prompt système de l'assistant IA (`services/llm/prompt.py`).

> **Ce fichier est sous test.** `backend/tests/test_payscript_reference.py`
> compare la section « Vocabulaire » ci-dessous au vocabulaire réellement
> accepté par `parser.py` (`language_vocabulary()`). Un mot ajouté au langage
> sans être documenté ici — ou documenté ici sans exister — fait échouer la
> suite. Sans ce garde-fou, le prompt promettrait au modèle une syntaxe que le
> parser refuse, et l'assistant produirait des scripts systématiquement cassés.

---

## 1. Principes

Un script décrit **les flux d'un produit structuré**, observation par
observation. Le moteur simule des trajectoires de sous-jacents et exécute le
script sur chacune.

- Tous les niveaux sont exprimés **en fraction du niveau initial** : `1.0` = 100 %
  du spot d'origine, `0.6` = 60 %.
- Tout `PAY` est un flux **en fraction du nominal** : `PAY 1` rembourse le pair,
  `PAY 0.08` verse 8 % du nominal.
- L'**indentation** délimite les blocs (comme en Python). Les déclarations et
  les blocs `AT` sont à l'indentation 0 ; leur corps est indenté.
  Chaque instruction d'un même bloc doit avoir le même retrait en espaces.
  Seuls `IF`, `ELSE IF` et `ELSE` ouvrent un sous-bloc dans le corps d'un `AT`.
  Une indentation supplémentaire sur un `PAY` ou un `STOP`, un bloc vide ou
  une tabulation d'indentation provoquent une erreur avec le numéro de ligne ;
  aucune instruction mal indentée n'est ignorée.
- Les mots-clés sont **insensibles à la casse**, les identifiants sont
  normalisés en majuscules.
- `#` commence un commentaire jusqu'à la fin de la ligne.

---

## 2. Structure d'un script

```
UNDERLYING Basket

# Autocall Athena — barrière de protection observée à maturité
PARAM COUPON
PARAM M_AC_BAR
PARAM M_KI_BAR

CONSTAT StartDate
CONSTAT() ObservationDates

AT StartDate:
  Basket.spot0 = Basket.spot@StartDate

AT Date FROM ObservationDates:
  SET PERF = WORSTOF(Basket.yield)
  IF PERF >= M_AC_BAR:
    PAY COUPON * INDEX "Coupons cumulés"
    PAY 1 "Capital — remboursement au rappel"
    STOP

AT ObservationDates.last:
  SET KI = INDIC(WORSTOF(Basket.yield) < M_KI_BAR)
  PAY 1 "Capital — remboursement à maturité"
  PAY -KI * MAX(1 - WORSTOF(Basket.yield), 0) "Put vendu — perte en capital"
```

Le dernier bloc solde le produit à `ObservationDates.last`. `STOP` empêche
un second remboursement lorsque le rappel a lieu à cette dernière date.

Compiler vérifie la syntaxe ; un prix de contrôle vérifie une exécution.
La présence de `STOP` ou d'une affectation `MEMO` ne prouve pas le payoff.
La qualification économique des scripts du catalogue utilise une empreinte
de source approuvée et un panel versionné de trajectoires : coupons manqués,
rattrapage, remise à zéro, mémoire impayée, rappels, maturité et seuils.
Toute modification du script exige une nouvelle qualification de son adaptateur
Optimizer. Les fins de ligne CRLF/LF et les retours finaux sont normalisés ;
les instructions, espaces et commentaires restent dans l'empreinte.
Ce panel porte sur les flux d'une grille synthétique, sans certifier les termes
du produit, les calendriers de production ou le modèle de pricing. Pour les
autres scripts, la fiche de l'assistant présente des indicateurs structurels.

---

## 3. Vocabulaire

<!-- VOCABULAIRE:DEBUT -->

### 3.1 Niveaux de marché

| Nom | Sens |
|---|---|
| `WOF` | Worst-of : niveau **courant** du plus bas sous-jacent, à cette observation |
| `BOF` | Best-of : niveau courant du plus haut sous-jacent |
| `WOF_MIN` | Minimum **atteint depuis l'origine** par le worst-of (barrière américaine) |
| `BOF_MAX` | Maximum atteint depuis l'origine par le best-of |
| `WOF_MAX` | Maximum atteint depuis l'origine par le worst-of : le plus haut, dans le temps, du plus bas des sous-jacents (barrière désactivante d'une Shark note worst-of). En panier sous monitoring continu, il se lit sur la grille MC |
| `BASKET` | Moyenne des sous-jacents. `BASKET` ou `BASKET()` = équipondérée ; `BASKET(0.6, 0.4)` = pondérée, **exactement un poids par sous-jacent** |
| `S` | `S[i]` : niveau du sous-jacent *i*, **indicé de 1 à N** |
| `S_MIN` | `S_MIN[i]` : minimum atteint par le sous-jacent *i* depuis l'origine |
| `S_MAX` | `S_MAX[i]` : maximum atteint par le sous-jacent *i* depuis l'origine |
| `S_PREV` | `S_PREV[i]` : niveau du sous-jacent *i* à l'observation **précédente** |

### 3.2 État du contrat

| Nom | Sens |
|---|---|
| `INDEX` | **Rang de la date dans l'échéancier que le bloc nomme**, base 1 — voir §4.3. Refusé dans `AT MATURITY`, qui ne nomme aucun échéancier |
| `T` | Temps contractuel en années entre le strike et l'observation du bloc, ou la maturité pour `AT MATURITY`. Le montant lu au même événement reste identique lors d'une valorisation en cours de vie ou d'un Mark-to-Future. Le règlement et l'actualisation suivent leurs propres dates. |
| `N` | Nombre de sous-jacents |
| `ACCUM` | Accumulateur alimenté par `ACCRUE` |
| `REALVOL` | Volatilité réalisée annualisée du worst-of depuis l'origine |

### 3.3 Fonctions

| Nom | Sens |
|---|---|
| `WORSTOF` | `WORSTOF(Basket.yield)` : minimum des ratios individuels |
| `BESTOF` | `BESTOF(Basket.yield)` : maximum des ratios individuels |
| `MAX` | `MAX(a, b)` — maximum |
| `MIN` | `MIN(a, b)` — minimum |
| `ABS` | Valeur absolue |
| `FLOOR` | Partie entière inférieure |
| `CEIL` | Partie entière supérieure |
| `SQRT` | Racine carrée |
| `LOG` | Logarithme népérien |
| `EXP` | Exponentielle |
| `ROUND` | Arrondi |
| `INDIC` | **Indicatrice** : `INDIC(cond)` vaut 1 si la condition est vraie, 0 sinon. C'est la façon idiomatique d'écrire un payoff sans `IF` |

### 3.4 Logique

| Nom | Sens |
|---|---|
| `AND` | Et logique |
| `OR` | Ou logique |
| `NOT` | Négation |
| `TRUE` | Vrai |
| `FALSE` | Faux |

### 3.5 Déclarations (indentation 0)

| Nom | Sens |
|---|---|
| `UNDERLYING` | `UNDERLYING Basket` lie le panier aux sous-jacents Economics, dans leur ordre contractuel |
| `PARAM` | `PARAM NOM [= valeur[%]] ["description"]` — sans valeur : pourcentage obligatoire dans Economics ; avec valeur : défaut explicite, brut si sans `%` |
| `PARAM()` | `PARAM() NOM [= valeur[%]]` — une valeur par observation. Sans défaut, série obligatoire dans Economics ; la dernière ligne s’étend aux observations suivantes |
| `CONSTAT` | `CONSTAT Nom [MIN\|MAX\|AVG]` — une date unique, renseignée depuis l'interface |
| `CONSTAT()` | `CONSTAT() Nom [MIN\|MAX\|AVG]` — un calendrier (début / fin / roll / fréquence / stub) |
| `CONSTAT()()` | `CONSTAT()() Nom` — un calendrier dont chaque intervalle est subdivisé. La sous-grille **se recale** sur chaque date principale au lieu de courir en continu — voir §4.2 |
| `MIN` | Réduction d'une constatation sur période — voir §4.1 |
| `MAX` | Réduction d'une constatation sur période — voir §4.1 |
| `AVG` | Réduction d'une constatation sur période — voir §4.1 |
| `PERIOD` | Portée de la fenêtre : la période écoulée, et non une longueur — voir §4.1 |
| `STRIKE_FIX` | Nom de `CONSTAT` réservé : il porte la fenêtre de départ, celle qui fixe `S0` |
| `AT` | `AT 1, 2, 3:` — bloc d'observation à des dates en années. Voir §4 |
| `AT MATURITY` | Bloc exécuté à maturité si le contrat n'a pas été arrêté |
| `SET` | Au niveau 0 : initialise une variable avant toute observation |

### 3.6 Instructions (dans un bloc)

| Nom | Sens |
|---|---|
| `PAY` | `PAY expression ["libellé"]` — verse un flux, en fraction du nominal. Le libellé apparaît dans la table des flux |
| `FLOW` | Synonyme de `PAY` |
| `ACCRUE` | `ACCRUE expression` — ajoute à `ACCUM` sans verser de flux |
| `SET` | `SET NOM = expression` — affecte une variable (mémoire du contrat) |
| `STOP` | Arrête le contrat pour cette trajectoire. **Indispensable à tout rappel anticipé** |
| `IF` | `IF condition:` — bloc conditionnel |
| `ELSE IF` | `ELSE IF condition:` |
| `ELSE` | `ELSE:` |

<!-- VOCABULAIRE:FIN -->

### 3.7 Opérateurs

`+` `-` `*` `/` `(` `)` pour l'arithmétique.

Comparaisons : `>=` `<=` `>` `<` `!=` (ou `<>`) et **`=` qui teste l'égalité**
dans une expression (`IF CALL = 1:`). L'affectation se fait uniquement par `SET`.

---

## Objet Basket et Economics (version du 06/10/2026)

`Basket.yield` est le vecteur des ratios individuels spot courant / spot initial.
110 sur un strike de 100 donne **1,10**, et non 0,10. L’agrégation est explicite :
`WORSTOF`, `BESTOF` ou `AVG` (moyenne équipondérée). Le panier ne choisit jamais
un ticker lui-même : son identité et son ordre viennent d’Economics.

`CONSTAT StartDate` et `AT StartDate: Basket.spot0 = Basket.spot@StartDate`
fixent une seule fois les références individuelles. Ce bloc ne verse aucun flux
et ne consomme aucun rang INDEX. Pour une fenêtre initiale, écrire
`CONSTAT StartDate AVG`, `MIN` ou `MAX` et saisir sa longueur et sa fréquence.
`CONSTAT() StartDate` est refusé : réinitialiser les strikes à chaque date serait
un autre contrat. La première observation doit suivre le fixing initial, et ne
peut pas précéder la fin de sa fenêtre.

StartDate reçoit la date effective du fixing. Si une convention de jour ouvré
déplacerait cette date, le moteur demande de saisir la date effective plutôt
que de déplacer silencieusement l'origine de simulation.

`AT Date FROM ObservationDates:` exécute le bloc à chaque date. Dans le bloc,
`Basket.spot@Date` désigne le fixing courant. Les références futures ou à des
dates arbitraires sont refusées. `Basket.spot / Basket.spot0` est équivalent à
`Basket.yield`. Les cours absolus nécessitent des références individuelles
explicites ; leur absence n’est jamais remplacée par des cours fictifs de 1.
Pour un payoff en pourcentages, aucun cours en devise n’est nécessaire au
pricing initial : la normalisation du moteur suffit, y compris pour
`Basket.spot / Basket.spot0`. Par exemple, un cours courant de 45 pour un fixing
initial de 50 donne `Basket.yield = 0.90`, soit 90 % du niveau initial.
Si le payoff lit les cours absolus, le Pricer propose une hypothèse de cours
initial par actif dans Economics, sous « Cours en devise —
scripts spécifiques ». Cette saisie de simulation n’enregistre pas un fixing
contractuel dans Events.
En cours de vie, les fixings contractuels et leur historique fournissent ces
références ; un choc de marché ne les réinitialise pas.

Les calendriers utilisent `first_observation_date` **incluse**, `end_date`,
`frequency`, le roll facultatif et les conventions de règlement. La date de
strike est portée exclusivement par StartDate, jamais par le début d’un
échéancier. Pour `PERIOD`, `period_start_date` ouvre la première période ; sans
saisie distincte, c’est StartDate. Les périodes suivantes commencent à
l’observation précédente. Aucun coupon n’est dû au début de période.

Dans les entrées API, un `CONSTAT()` reçoit un objet de configuration de calendrier ;
une liste de dates ou une valeur simple est refusée avant de figer la RFQ.

`PARAM COUPON` n’a aucun défaut. 8 dans Economics signifie 8 %, soit 0,08 dans
le moteur. `COUPON * 100` fournit 8 si le calcul attend une quantité brute.
`PARAM MULTIPLIER = 1.5` déclare au contraire une valeur brute avec un défaut
explicite. Les paramètres manquants bloquent les calculs ; les brouillons peuvent
rester incomplets. `COUPON * INDEX` cumule un coupon **par observation**, sans
annualisation implicite.

Les modèles génériques ne portent ni durée, ni dates, ni valeurs de paramètres.
L’éditeur est unique, sans sélecteur Normal/Expert. Les réglages de roll et de
stub restent accessibles sous « Réglages avancés du calendrier », dans le
Pricer comme dans la RFQ. Les cours en devise apparaissent lorsqu’un script
lit des cours absolus ou qu’un cours initial a déjà été saisi.

« Exemples préremplis… » propose 15 jeux de termes : Autocall 3Y/4Y/5Y,
Autocall à barrière américaine 3Y, Autocall dégressif 5Y, Phoenix et Phoenix
mémoire trimestriels 3Y/5Y, Reverse Convertible 1Y, Capital garanti 5Y,
Twin Win 3Y, Call/Put/Call Spread 1Y. Le script reste celui du modèle générique ;
les exemples fournissent les paramètres et les dates dans Economics. Leur
aperçu annonce les termes remplacés, la convention « jour ouvré suivant » et
le règlement J+3 ouvrés selon la devise. StartDate et date de valeur sont
proposées au départ ajusté ; la première observation est ultérieure. Le panier
et les hypothèses de marché sont conservés. Tous ces termes sont modifiables.

Une configuration conserve séparément une
version du script, les valeurs, les dates et, facultativement, le panier.
« Sauvegarder » conserve un modèle sans ses saisies Economics. Utiliser
« Mes configurations enregistrées… » pour conserver puis appliquer un jeu de termes
prérempli ; son aperçu annonce les données qui seront remplacées.

Chaque `PAY` représente une jambe distincte : coupon, capital, put vendu.
Une perte s’écrit `PAY -KI * MAX(1 - PERF, 0)` après `PAY 1`, ce qui sépare la
protection du remboursement nominal. Les lignes nulles restent dans la
décomposition et ne créent pas de paiement dans les statistiques de durée.

Les notations historiques `AT 1, 2`, `WOF`, `BASKET` et `STRIKE_FIX` restent
acceptées pour les calculs et scripts techniques. Les exemples historiques
ci-dessous expliquent ces primitives ; les nouveaux modèles utilisent Basket
et StartDate comme dans le script complet ci-dessus.

## 4. Dates d'observation

```
AT 1, 2, 3:              trois dates, en années
AT 0.5, 1, 1.5, 2:       semestriel sur 2 ans
AT 1..5:                 raccourci pour 1, 2, 3, 4, 5
AT 0.25..3:0.25:         de 0,25 à 3 par pas de 0,25 (trimestriel)
AT 1Y, 2Y:               le suffixe Y est accepté et ignoré
```

Les dates sont **strictement positives** et exprimées en **années depuis la date
de strike** : t = 0 est la constatation du niveau initial, rien d'autre ne s'y
observe. La maturité du produit ne peut pas précéder la dernière date `AT`.

Cette règle s'applique aussi aux dates issues des calendriers nommés, après
ajustement ouvré, aux relevés visés par un bloc `AT` et aux calendriers figés.
Une observation à l'origine ou antérieure est refusée ; elle n'est jamais
reportée au premier pas simulé. Les observations passées doivent être reprises
par le rejeu des fixings réalisés. Le fixing initial et sa fenêtre de départ
restent distincts des événements de paiement `AT`.

Quand un `CONSTAT` est déclaré, un bloc peut viser son calendrier :

```
AT Observations:          toutes les dates du calendrier
AT Observations.first:    uniquement la première
AT Observations.last:     uniquement la dernière
AT Observations[3]:       uniquement la 3ᵉ (indicé à partir de 1)
AT Observations.last.last: le dernier RELEVÉ de la dernière constatation
```

Un **second** qualificateur descend d'un niveau : du calendrier vers la fenêtre
de constatation. Un seul niveau désigne une constatation, et lit ce que le
CONSTAT déclare — donc la réduction. Deux niveaux désignent un fixing dans sa
fenêtre, et lisent le **cours brut** de ce jour-là. Voir §4.1.

### 4.1 Constatations sur période

Une constatation n'est pas forcément un point. Ajoutez `MIN`, `MAX` ou `AVG`
après le nom d'un `CONSTAT` et chacune de ses dates devient une réduction sur
une **fenêtre** :

```
CONSTAT STRIKE_FIX  AVG      niveau initial = moyenne de la fenêtre de départ
CONSTAT MATURITE    AVG      niveau final   = moyenne des N derniers jours
CONSTAT() OBSERVATIONS MIN   chaque date du calendrier porte sa fenêtre
```

Trois règles, et elles suffisent :

1. **La réduction est toujours par sous-jacent.** Chaque actif est réduit sur sa
   propre fenêtre ; `WOF`, `BOF` et `BASKET` agrègent **ensuite**. Réduire
   l'agrégat au lieu de chaque actif donne un autre produit : `moyenne(min)` et
   `min(moyennes)` ne sont pas la même chose, et l'écart se chiffre en dizaines
   de points de base sur un worst-of.
2. **La longueur de la fenêtre n'est pas dans le script.** Elle se saisit à
   l'écran avec les dates (longueur et fréquence d'échantillonnage), parce que
   c'est une donnée de term sheet : passer de 10 à 30 jours ne doit pas modifier
   un payoff. Ce qui change le payoff — `MIN` contre `AVG` — reste ici.
3. **La fenêtre de départ part de sa date, les autres y arrivent.**
   `STRIKE_FIX` regarde en avant à partir du strike ; toute autre constatation
   regarde en arrière jusqu'à sa date, incluse.

#### Fenêtre de longueur, fenêtre de période

Une fenêtre a par défaut une **longueur** — « les 30 derniers jours de bourse ».
Le mot `PERIOD` en fait la **période écoulée depuis la constatation
précédente** :

```
CONSTAT() OBSERVATIONS AVG PERIOD
```

Trois constatations annuelles, chacune moyennée sur les relevés de son année.
Il n'y a alors pas de longueur à saisir — seulement la fréquence de relevé — et
les bornes sont ouvertes à gauche, fermées à droite, si bien qu'une date de roll
partagée par deux périodes n'est comptée qu'une fois. `PERIOD` suppose un
calendrier : sur une date unique il n'y a pas de période précédente.

#### Calendriers contractuels dans Economics

L'aperçu, Product, les analyses de pricing et le booking utilisent le même
résolveur. Les dates de roll sont calculées depuis l'ancre originale : un roll
mensuel au 31 donne le 28 ou le 29 février puis retrouve le 31 mars. L'ajustement
de jour ouvré intervient ensuite. Sans convention renseignée, **aucun ajustement
d'observation** n'est appliqué, y compris dans l'aperçu.

Chaque configuration CONSTAT peut porter deux choix indépendants :

| Champ Economics | Signification |
|---|---|
| `observation_calendars` | Liste des places ou calendriers d'observation, par exemple NYSE et XETR. |
| `observation_join` | `all_open` : toutes les places ouvertes ; `any_open` : au moins une ouverte. Choix explicite obligatoire pour plusieurs calendriers. |
| `settlement_calendars` | Centres de règlement, par exemple TARGET, USD ou GBP ; distincts des places d'observation. |
| `settlement_join` | Même choix explicite pour la combinaison de plusieurs centres. |
| `settlement_lag` | Entier de 0 à 30 jours ouvrés sur les centres de règlement, sans conversion ni troncature. |

Le formulaire propose pour les nouveaux calendriers une place déduite du ticker
ou de son marché et le calendrier de règlement de la devise du deal (EUR → TARGET).
Milan (`XMIL`) et Paris (`XPAR`) sont des places d'observation, pas des centres
de règlement. Une place inconnue produit une approximation bancaire signalée.
Les choix sont présentés dans des sélecteurs repliables ; la combinaison est
masquée avec un seul calendrier et proposée à « toutes ouvertes » avec plusieurs.
Les deux combinaisons restent indépendantes. Une surcharge arrête le suivi du
défaut pour le champ concerné ; les termes chargés et les contrats figés sont
préservés. Voir [la note de mise en œuvre](../projects/pricing/CALENDARS_COMPARATOR_2026-11-01.md).

Ces champs appartiennent aux termes économiques du produit, pas à la syntaxe
PayScript. Les relevés des fenêtres utilisent les calendriers **d'observation**.
Un choix `any_open` ne fournit aucun fixing pour une place fermée : la
disponibilité et la qualification des cours restent des contrôles distincts.
J+0 règle le jour de l'observation s'il est ouvert au règlement, sinon au jour
ouvré suivant. Un règlement n'est jamais antérieur à son observation.

Les configurations historiques sans ces champs gardent leur correspondance
bancaire par devise, signalée « Hérité » dans Economics. Une sélection explicite
vide ou inconnue et une règle de combinaison manquante sont refusées, sans repli
vers la devise. Le catalogue disponible vient de `/api/calendar/catalog` ; il ne
prétend pas couvrir toutes les places mondiales.

Pour les **nouveaux calendriers résolus**, un stub long fusionne systématiquement
la période irrégulière de bord avec sa période régulière voisine. Aucun seuil de
demi-période n'intervient ; une frontière déjà régulière ne fusionne pas.
Les calendriers déjà figés conservent leurs dates, leurs rangs, leurs relevés et
leurs paiements. L'interface consulte leur snapshot, sans régénération automatique.

Un PARAM() associé à un calendrier nommé est étiqueté avec les dates de ce
calendrier, même si d'autres calendriers du produit ont des fréquences différentes.
Sans association connue, seul le rang est affiché, sans date déduite d'une union.

Le scan de réinvestissement refuse un changement de maturité des produits à
calendriers ou observations littérales : reconstruire leurs termes dans le Pricer.
Même à maturité inchangée, un déplacement qui change le nombre de constatations
ou de relevés, ou les rangs figés, est refusé avant le calcul.

#### Chronologie et horizon de simulation — C14

Les occurrences des blocs `AT` sont exécutées par date contractuelle croissante.
Deux dates distinctes conservent cet ordre même lorsqu'elles lisent le même nœud
de diffusion. Pour des blocs à la même date, l'ordre du script départage leur
exécution. Les blocs `AT MATURITY` viennent après les blocs datés encore actifs ;
`STOP` empêche tout bloc ultérieur, y compris ceux de maturité.

Chaque occurrence conserve son rang, sa fenêtre et son paiement. Trier le calcul
ne modifie pas le calendrier figé du Product. La tolérance de représentation des
temps résiduels est de `1e-6` année, cohérente avec leur stockage à six décimales ;
elle ne permet pas d'exécuter une observation du lendemain hors horizon.

Le prix, les probabilités, les trajectoires et le profil utilisent un axe dont le
dernier nœud est exactement l'horizon demandé : `dt = T / max(1, round(T × 52))`.
À un jour de maturité, il y a un pas d'un jour, sans plancher d'une semaine.
`REALVOL` annualise la variation quadratique par le temps effectivement diffusé.
La grille de monitoring reste approximativement hebdomadaire : la correction
d'ordre n'ajoute pas de nœuds de diffusion ni de monitoring aux barrières.
Les résultats exposent la politique et l'axe effectif dans `time_axis`.

#### Taux stochastiques et funding — C15

La dynamique des taux est construite exclusivement sur la courbe sans risque,
avec son éventuel choc parallèle de taux. Le funding, plat ou en courbe, et le
choc de spread interviennent une seule fois dans l'actualisation des flux.
Ils ne modifient ni les trajectoires de taux sans risque, ni le drift des actifs.

Le facteur résiduel de corrélation est appliqué aussi en mono-sous-jacent :
le choc action conserve une variance unitaire lorsque `rho_rS` change.
Une matrice jointe taux/actions incompatible reste refusée.

La transition gaussienne et la correction de convexité discrète sont continues
lorsque `a_r` tend vers zéro. Les paramètres non finis ou négatifs et les facteurs
d'actualisation non finis ou nuls sont refusés dans cette branche. Ces contrôles
ne valent pas qualification de tous les modèles et usages : voir le
[rapport C15](../audits/REMEDIATION_C15_2026-10-21.md).

#### Profil de taux déterministe

Le Pricer FRN et IRS utilise le profil `rates-deterministic-v1`. Les dates et conventions viennent de l’échéancier Product. Chaque occurrence de `AT FLOATING_COUPON:` lit `EURIBOR_RATE` en fraction signée, `YEAR_FRACTION` et `IS_FIXED`. `AT FIXED_COUPON:` lit `YEAR_FRACTION` sur la jambe fixe de l’IRS. `AT PRINCIPAL:` désigne le remboursement du FRN.

`PARAM MARGIN` lit la marge contractuelle convertie de points de base en fraction. `PARAM FIXED_RATE` lit le taux de la jambe fixe. Ces paramètres se déclarent sans valeur par défaut dans le script. Les autres paramètres scalaires peuvent être déclarés dans le script ou renseignés avec leurs valeurs effectives. `PAY` et `FLOW` expriment une fraction signée du nominal, dans le sens porteur pour le FRN et receveur fixe pour l’IRS. Le moteur applique ensuite le sens de la position et actualise à la date de paiement.

Le profil accepte les conditions de paiement et les opérateurs scalaires sur les données de la période. Les blocs accèdent aux seuls observables de leur jambe. Le résultat d’un payoff personnalisé est étiqueté scénario déterministe. Un taux au pair est calculé sur la formule linéaire qualifiée du swap. La conservation rattache la source et les paramètres effectivement exécutés au reçu de calcul. [Modèles exécutables](../../backend/app/core/product/rates_payscript.py) · [Recette taux](../../backend/tests/test_rates_credit_payscript.py)

#### Profil de coupon de taux Monte Carlo

Le profil `rates-exotic-coupon-v1` valorise une formule de coupon sur les trajectoires Hull–White. Il accepte des `PARAM` scalaires et un unique `PAY` en fraction du nominal. Le marché, les fixings acquis, les dates et les règles d’exercice sont fournis par le moteur.

| Événement | Observables du coupon |
|---|---|
| `AT CMS_COUPON:` | `CMS_RATE`, `YEAR_FRACTION` |
| `AT CMS_SPREAD_COUPON:` | `CMS_SPREAD`, `YEAR_FRACTION` |
| `AT RANGE_COUPON:` | `RANGE_FRACTION`, `YEAR_FRACTION`, `ANNUAL_RATE` |

Une formule peut employer les opérations arithmétiques, `MIN`, `MAX`, `ABS` et `INDIC` avec une comparaison simple. Les taux et les seuils sont des fractions. Dans le range accrual, la fraction correspond à la somme des poids des constats éligibles divisée par le poids total. Le reçu trace les observables, la source du script et les valeurs effectives des paramètres.

```
PARAM CAP_STRIKE = 2%
AT CMS_COUPON:
  PAY MAX(CMS_RATE - CAP_STRIKE, 0) * YEAR_FRACTION "Caplet CMS"
```

[Profil de calcul](../../backend/app/core/product/exotic_rates_payscript.py) · [Recette scriptée](../../backend/tests/test_exotic_rates_payscript.py)

#### Profil de payoff crédit Monte Carlo

Le profil `credit-exotic-payoff-v1` accepte une formule de prime ou coupon, une formule de règlement au défaut, ou les deux. Chaque formule contient des `PARAM` scalaires et un bloc avec un seul `PAY`. Les paramètres de l’arrêté priment sur leurs valeurs par défaut. Le bloc `PAY` renvoie une fraction numérique comprise entre 0 et 1.

| Événement | Observables | Unité de `PAY` |
|---|---|---|
| `AT CDS_PREMIUM:` | `COUPON_RATE` | Fraction annuelle du nominal |
| `AT CLN_COUPON:` | `COUPON_RATE` | Fraction annuelle du nominal |
| `AT CDS_PROTECTION:` | `RECOVERY_FRACTION`, `DEFAULT_RANK` | Fraction du nominal au défaut |
| `AT CLN_DEFAULT_REDEMPTION:` | `RECOVERY_FRACTION`, `DEFAULT_RANK` | Fraction du nominal au défaut |

Le moteur fixe les fractions de période, le prorata de la prime CDS au défaut, le rang de déclenchement, les délais, le nominal et le sens signé. Le remboursement en survie de la CLN reste au pair. Les legs emploient les montants scriptés dans les trajectoires et la référence déterministe. Le reçu conserve les recouvrements bruts et trace séparément les fractions de règlement effectivement calculées pour chaque nom.

```
PARAM MULTIPLIER = 0.5
AT CDS_PROTECTION:
  PAY MULTIPLIER * (1 - RECOVERY_FRACTION) "Protection partielle"
```

Le profil s’applique aux scénarios sur contrats vivants de la recette Monte Carlo. Le booking et le traitement des faits réalisés au défaut demandent la qualification opérationnelle de ces formules. [Compilateur](../../backend/app/core/product/exotic_credit_payscript.py) · [Recette crédit](../../backend/tests/test_exotic_credit_payscript.py)

#### Extrema et barrières continues — C16

En mono, chaque extremum marginal est tiré selon sa loi conditionnelle analytique
sous GBM à volatilité constante et taux déterministes. Cela ne rend pas exacte
la loi jointe minimum/maximum. Les autres modèles conservent leur approximation
intra-pas à volatilité figée.

Les copies GBM équivalentes, corrélées à 1 et partageant le même pont conditionnel,
réutilisent les mêmes extrema : dupliquer un actif ne crée pas un franchissement
supplémentaire. Les facteurs singuliers ne reçoivent plus de bruit artificiel.

Le domaine panier admis localement est le GBM à **deux actifs**, taux déterministes,
avec `|rho| <= 0,99`, ainsi que les copies équivalentes. La reconstruction utilise
des milieux de ponts corrélés puis des extrema marginaux sur les sous-intervalles.
Elle conserve une approximation de dépendance résiduelle. Le raffinement est
explicite : **64 sous-pas jusqu'à |rho| = 0,5 ; 256 jusqu'à 0,9 ; 1 024 au-delà**.
Les copies équivalentes utilisent directement le tirage marginal commun.
Le calcul et son budget appliquent la même règle ; les repricings du Greek de
corrélation conservent un raffinement commun.

Philippe a retenu une tolérance de **10 pb du nominal sur le panel de qualification**.
Les sorties exposent la méthode, le raffinement et les limites dans
`barrier_monitoring_details` et `barrier_monitoring_note`. Le seuil ne constitue
pas une borne d'erreur de chaque valorisation : `per_run_error_bound` reste nul
au sens JSON (`null`). Les configurations panier hors domaine sont refusées,
sans changement automatique de monitoring. La qualification des autres modèles,
des doubles barrières et des usages de production reste ouverte :
[rapport et mesures C16](../audits/REMEDIATION_C16_2026-10-21.md).

#### Calibration des surfaces — C17

La convergence de l'optimiseur et la qualification économique sont distinctes.
Les seuils retenus sont **5 pb du nominal pour les vanilles** et **10 pb pour les
digitales**, au maximum sur les points publiés. Tous les piliers ATM matériels
dans l'horizon participent à l'objectif ; les exclusions sont publiées.
Un résultat non convergé, hors seuil ou hors domaine reste exploratoire et
n'est pas appliqué automatiquement.

La preuve serveur conserve la cible, les entrées, la grille, les poids, la méthode,
les paramètres et les diagnostics avec le prix. Son application automatique
exige le même contexte à taux/dividende plats, sans quanto. SABR reste exploratoire ;
un ajustement Heston ne qualifie pas le LSV complet. Une preuve passée ne vaut
pas qualification du MtM à une nouvelle date.

Le Dupire legacy refuse les densités, variances calendaires et volatilités hors
domaine ; aucun repli silencieux en volatilité implicite. Les archives ne sont
pas migrées automatiquement. Voir le [rapport C17](../audits/REMEDIATION_C17_2026-10-21.md)
pour les mesures et limites. Le domaine de barrières C16 reste inchangé.

#### Contexte de valorisation et statistiques — C18

Prix, probabilités et trajectoires utilisent le même Monte Carlo, avec le contexte
daté complet : modèle, courbes, funding, taux stochastiques, antithétiques, dates
de paiement/valeur et état réalisé. Cela inclut l'attente du fixing avant strike.
Une taille d'échantillon dédiée est publiée ; elle ne supprime aucune hypothèse.

Le signe du total nominal, le retour au pair, la perte face au prix payé et les
quantiles actualisés sont distincts. Un flux certain de 10 % est positif ; être
sous le pair ne le rend pas OTM. La clé historique `ki` des probabilités désigne
une classification sous le pair sans STOP, pas une preuve de barrière KI.

La sensibilité de corrélation publie son choc signé effectif et emploie cette
amplitude au dénominateur ; elle est indisponible si aucun choc isolé admissible
n'existe. Le vega LSV reste un choc de volatilité locale effective, processus de
variance figé, sans recalibration. Son périmètre est séparé du GBM/Heston.

Les créances détachées impayées sont réactualisées à leurs paiements réels sous
choc de taux. Le funding reste en actualisation seule. Les seuils et domaines
C16/C17 sont inchangés. Voir le [rapport C18](../audits/REMEDIATION_C18_2026-10-21.md).

### 4.3 `INDEX` — le rang, pas un compteur

`INDEX` est le **rang de la date dans l'échéancier que le bloc nomme**. `AT
OBSERVATIONS:` sur un calendrier de trois dates donne 1, 2, 3 — et les relevés
d'une constatation sur période n'y changent rien : ce sont des relevés, pas des
observations.

| écriture | `INDEX` |
|---|---|
| `AT OBSERVATIONS:` | 1, 2, 3 |
| `AT OBSERVATIONS.last:` | **3** — le rang dans le calendrier, pas dans le bloc |
| `AT OBSERVATIONS[2][1]:` | **2** — celui de la constatation parente, pas du relevé |
| `AT 1, 2, 3:` | 1, 2, 3 — l'échéancier est la liste du bloc |
| `AT MATURITY:` | **refusé** — ce bloc ne nomme aucun échéancier |

Deux conséquences qui comptent :

**Le rang est indépendant par échéancier.** Si un `CONSTAT MATURITE` tombe le
même jour que la dernière date d'`OBSERVATIONS`, alors `AT OBSERVATIONS:` y voit
3 et `AT MATURITE:` y voit 1. Deux façons d'écrire la même date, deux
sémantiques, et c'est le nom du calendrier qui tranche. Pour l'idiome Athena —
dernier coupon `COUPON * INDEX` — c'est `AT OBSERVATIONS.last:` qu'il faut.

**Le rang appartient à la date, pas à l'exécution.** La troisième constatation
porte 3 qu'on price le produit neuf ou à mi-vie : rien n'est à réamorcer quand
un deal est valorisé en cours de vie. Un script qui veut compter autre chose —
coupons effectivement versés, observations sous barrière — l'écrit avec `SET` :

```
SET PASSAGE = 0

AT OBSERVATIONS:
  SET PASSAGE = PASSAGE + 1
```

`PARAM()` suit la même règle : « une valeur par observation » désigne les
observations du calendrier que le bloc nomme. Un `PARAM()` lu depuis deux
calendriers différents est refusé — son nombre de lignes ne serait plus défini.

#### Quand prendre `CONSTAT()()` — §4.2

`CONSTAT()()` subdivise chaque intervalle du calendrier principal, et **toutes**
les dates obtenues sont des observations. Sa seule propriété propre est que la
sous-grille **repart de chaque date principale** au lieu de courir en continu.

Quand la sous-fréquence divise la fréquence — 3M dans 1Y — elle donne
exactement le même calendrier qu'un `CONSTAT()` en 3M : dans ce cas courant,
`CONSTAT()()` n'apporte rien. Elle se distingue sur une fréquence **non
divisible** : en 1Y sous-fréquencé 5M, les observations repassent par chaque
anniversaire annuel, là où un 5M continu dérive et tombe à des dates
différentes chaque année.

Donc :

| Ce que la grille fine doit faire | À écrire |
|---|---|
| **observer** (chaque date paie ou teste) | `CONSTAT()() Nom` |
| **moyenner** (une constatation par période) | `CONSTAT() Nom AVG PERIOD` |

Les deux ensemble sont refusés : ce serait deux grilles fines pour un seul
calendrier, et l'une serait ignorée sans rien dire.

#### Deux lectures d'une même date

Un coupon constaté sur une moyenne et une protection constatée sur le cours de
clôture tombent le même jour. Le second niveau de qualificateur les sépare :

```
AT OBSERVATIONS:            → la constatation, donc la moyenne
AT OBSERVATIONS.last.last:  → son dernier relevé, donc le cours
```

Deux blocs, un seul calendrier, donc une seule source de dates : deux `CONSTAT`
distincts auraient deux dates à saisir, qui peuvent cesser de coïncider sans que
rien ne le signale.

Après réduction, `WOF`, `BOF`, `BASKET` et `S[i]` valent directement la
performance contre `S0` — il n'y a aucun rapport à écrire à la main.

Tant que la fenêtre de départ n'est pas close, `S0` n'existe pas : les
observations américaines (`WOF_MIN`, `BOF_MAX`, `WOF_MAX`, `S_MIN[i]`, `S_MAX[i]`) ne
commencent à accumuler qu'après elle. Il n'y a rien dont une barrière puisse
être le pourcentage avant.

Un call panier à strike moyenné 10 jours et niveau final moyenné 30 jours
s'écrit donc en entier ainsi :

```
PARAM STRIKE = 100%

CONSTAT STRIKE_FIX  AVG
CONSTAT MATURITE    AVG

AT MATURITE:
  PAY MAX(0, BASKET - STRIKE) "Call panier, strike et final moyennés"
```

---

## 5. Pièges de modélisation

Ces points ne sont pas de la syntaxe : ce sont les erreurs qui **produisent un
script valide décrivant un autre produit**. Elles ne lèvent rien et sortent un
prix.

### `WOF` ou `WOF_MIN` — la question la plus importante

- `WOF` = niveau **à la date d'observation**. Barrière **européenne** :
  « le sous-jacent est-il sous 60 % *le jour de la constatation* ? »
- `WOF_MIN` = plus bas **atteint depuis l'origine**. Barrière **américaine** :
  « le sous-jacent est-il *passé* sous 60 % à un moment quelconque ? »

Une barrière knock-in de termsheet est presque toujours américaine (`WOF_MIN`).
Se tromper coûte plusieurs points de nominal, sans aucun symptôme.

### Un rappel sans `STOP` n'est pas un rappel

Si le bloc d'autocall ne contient pas `STOP`, le contrat continue d'observer
après avoir été « rappelé » et paiera aussi à maturité.

### Ne pas rembourser le nominal deux fois

Au rappel, on verse le nominal **et** le coupon :

```
PAY CALL * 1                 # nominal
PAY CALL * COUPON * INDEX    # coupons cumulés
```

`PAY CALL * (1 + COUPON)` est valide et cohérent aussi, mais mélanger les deux
formes dans le même script paie le nominal deux fois.

### Coupon à mémoire

Un coupon mémoire rattrape les coupons non versés. Il faut **mémoriser le
dernier index payé** :

```
PARAM COUPON = 8%
PARAM M_CPN_BAR = 70%

AT 1, 2, 3:
  IF WOF >= M_CPN_BAR:
    PAY COUPON * (INDEX - MEMO) "coupon mémoire"
    SET MEMO = INDEX
```

Sans le `SET MEMO = INDEX`, la mémoire ne mémorise rien.

### Convention `M_`

Un `PARAM` préfixé `M_` est **surveillé par la watchlist** du module Booking.
La direction (à la hausse / à la baisse) et l'observable sont déduites de la
façon dont le script le compare. Utiliser ce préfixe pour les barrières de
rappel et de knock-in.

### Indices

`S[i]` est indicé **de 1 à N**. `S[0]` lève une erreur.

### Noms réservés

Aucun `PARAM`, `PARAM()` ou `SET` ne peut porter un nom du vocabulaire du §3 :
le langage le résoudrait en priorité et le paramètre serait inaccessible.

- `PARAM FLOOR = 100%` → `FLOOR` est la fonction partie entière ; le script
  compile puis échoue au pricing.
- `PARAM T = 3` → `T` est le temps écoulé ; le paramètre **ne lève rien** et
  n'est simplement jamais lu. Valeur plausible, produit faux.

Le parser refuse ces déclarations avec un message explicite. Préférer
`PLANCHER`, `MATU`, `FLOOR_LVL`…

---

## 6. Exemple complet — Autocall Athena

```
UNDERLYING Basket

# Autocall Athena — barrière de protection observée à maturité
PARAM COUPON
PARAM M_AC_BAR
PARAM M_KI_BAR

CONSTAT StartDate
CONSTAT() ObservationDates

AT StartDate:
  Basket.spot0 = Basket.spot@StartDate

AT Date FROM ObservationDates:
  SET PERF = WORSTOF(Basket.yield)
  IF PERF >= M_AC_BAR:
    PAY COUPON * INDEX "Coupons cumulés"
    PAY 1 "Capital — remboursement au rappel"
    STOP

AT ObservationDates.last:
  SET KI = INDIC(WORSTOF(Basket.yield) < M_KI_BAR)
  PAY 1 "Capital — remboursement à maturité"
  PAY -KI * MAX(1 - WORSTOF(Basket.yield), 0) "Put vendu — perte en capital"
```

Les valeurs et le calendrier se renseignent dans Economics. Le coupon est payé
au rappel, y compris à la dernière observation si la barrière de rappel est
atteinte. Sinon, seul le capital diminué du put éventuel est versé.
