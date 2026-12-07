# Backtest de couverture

Depuis **Études → Backtest de couverture**, choisir un ou plusieurs sous-jacents en EUR,
une date ou une série de dates de départ, et un arrêté antérieur à la date du jour.
Les produits disponibles sont l’Athéna européen, le Phoenix, le Phoenix mémoire,
le call européen, le put européen et le straddle européen. Une émission porte
sur un sous-jacent. Une campagne compare les émissions individuellement et peut aussi les
rejouer ensemble comme un book netté (voir [Book netté des émissions](#book-netté-des-émissions)).

## Parcours

1. Renseigner **Émission** et **Marché et valorisation**. Choisir le prix client
   ou la marge cible.
   **Calculer le prix de lancement** fournit le prix desk, son intervalle Monte Carlo,
   les frais de distribution, la marge et le calendrier.
2. Saisir la fréquence delta pour chaque règle dans **Couverture**. Une
   fréquence de 5 vise une revue toutes les cinq séances du sous-jacent.
   Une fréquence delta à zéro désactive le hedge spot. **Activer le vega**
   ouvre la fréquence et les paramètres de la couverture options.
   La poignée et les flèches réordonnent les règles. L’ordre est conservé dans
   l’étude sauvegardée et dans ses résultats. Les détails de chaque règle
   donnent accès aux seuils, au type, au strike et à la maturité de la vanille,
   au seuil de roll en jours calendaires et aux gaps de barrière.
   **Supprimer** retire une règle depuis sa ligne dans le formulaire. Le
   lancement utilise les règles restantes, avec au moins une règle requise.
   **Générer des combinaisons** croise deux listes de fréquences et crée
   une règle par paire. Les autres paramètres viennent de la règle modèle.
   Les règles du brouillon peuvent être conservées ou remplacées.
3. Renseigner **Frais et exécution**, puis **Calcul et solveur** pour piloter la
   précision Monte Carlo et les analyses. La fourchette de durée réagit aux
   hypothèses du formulaire et suppose des valorisations à calculer. Le cache,
   un rappel anticipé, la machine et la disponibilité des historiques peuvent
   modifier la durée. L’API vérifie la charge et la mémoire estimées avant de
   mettre en file la campagne entière. Elle tient compte des émissions, de
   l’horizon, du modèle, des trajectoires, des règles, des analyses et des chocs.
   Le service exécute une étude à la fois, dans un processus enfant avec une
   limite de 30 minutes. La progression distingue attente, calcul, annulation
   et échec. Un arrêt du serveur interrompt l’étude en cours.
4. Relire les hypothèses du calcul en tête du résultat React. La **Synthèse** affiche
   le P&L, les règles de couverture simulées et la vol du scénario par arrêté. Elle
   permet aussi de classer les stratégies par P&L, frais ou drawdown.
   Elle affiche la vol implicite au modèle de l’option détenue lorsqu’elle a été
   enregistrée. Sélectionner un arrêté pour vérifier les transactions et les flux.
   Les graphiques temporels indiquent la période effectivement affichée. Les
   graduations et les lectures par point donnent le jour, le mois et l’année.
   L’en-tête du résultat indique les émissions demandées, rejouées et exclues.
   Une campagne partielle affiche ses exclusions au-dessus des onglets. Le book
   utilise les émissions rejouées et requiert au moins deux cas. Des résultats
   individuels restent disponibles si le book échoue.
   Les études sont sauvegardées au lancement. **Dupliquer et
   modifier** conserve le lien avec l’original. **Recalculer avec les données
   archivées** reprend les bandes disponibles et les valorisations compatibles
   avec le moteur courant. Une bande absente ou incomplète peut être rechargée.
   Le résultat indique par titre quelles bandes ont changé. Le moteur courant
   peut changer la qualification ou le résultat d’une ancienne étude recalculée.
5. **Comparer deux études** rapproche les émissions par sous-jacent, strike
   effectif, arrêté et statut de règlement. Le rapprochement des stratégies
   porte sur la configuration effective, y compris les cadences, les bandes,
   les paramètres d’options et les gaps actifs. Les noms restent des libellés
   libres. Les configurations homonymes différentes sont signalées. Les
   empreintes des bandes, du moteur et du producteur des marks, les termes du
   produit, les frais, le marché et la précision qualifient les écarts entre variantes. Une empreinte
   indisponible sur une archive est visible dans le comparatif.
6. Dans **Études sauvegardées**, ouvrir le calcul et choisir **Supprimer
   l’étude**. Après confirmation, les résultats, les hypothèses et la bande
   propres à l’étude sont supprimés. Les variantes déjà sauvegardées et le
   cache de valorisation sont conservés. Si le calcul ou celui d’une variante
   est actif, attendre sa fin ou l’annuler avant la suppression.

L’onglet **Méthodologie** est accessible sans ouvrir d’étude. Sa présentation est
centralisée dans `src/features/studies/hedge/HedgeMethodology.tsx` du dépôt React.
Lors d’une évolution des conventions de rejeu, de P&L ou de couverture, mettre à
jour cet écran et la présente note avec le changement moteur.
[Admission API](../../../backend/app/api/hedge_studies.py#L40) ·
[Processus d’exécution](../../../backend/app/core/compute/hedge_worker.py#L18) ·
[Journal, empreintes et cache](../../../backend/app/services/hedge_studies.py#L441)

## Conventions de rejeu

- Pour les options européennes, le strike est un pourcentage du fixing initial
  et la durée est comprise entre 1 et 60 mois. Au fixing final, le call paie
  la partie positive de la hausse au-dessus du strike, le put la partie
  positive de la baisse sous le strike, et le straddle la somme des deux au
  même strike. Le nombre d’unités de sous-jacent est le nominal de référence
  divisé par le fixing initial. La prime client ou la marge cible se saisit en
  pourcentage de ce nominal. Le règlement se fait en espèces avec le délai
  choisi. Les scénarios au fixing encadrent le strike de l’option.
- Le desk porte le produit vendu. Le cash d’émission est reçu au strike dans cette
  version. Les flux du payoff restent des dettes jusqu’à leur date de règlement TARGET.
- Le signal est calculé à la clôture. L’ordre vise la clôture de la séance
  négociable suivante, selon le calendrier et les clôtures observées figés avec
  l’étude. Avec l’exécution au fixing, le hedge initial et le débouclage contractuel
  peuvent se traiter dans l’enchère du fixing avec une clôture observée.
  Le strike correspond à la première séance ouverte à compter du départ demandé.
  Choisir un autre strike revient à changer la date de départ. L’émission est
  écartée avec la date et la place en cas de clôture absente ou invalide au
  strike, pendant la vie du produit ou tant qu’une couverture reste détenue.
  Une fermeture de marché ne compte pas dans les cadences. Un fixing
  contractuel manquant bloque aussi le cas. Exception : une séance que le
  fournisseur laisse sans clôture alors que l’indice est calculé (les fériés
  suisses de `^STOXX50E` chez Yahoo) prend la clôture précédente pour le strike,
  les constatations et les marks. La séance reste dans le compte des cadences.
  Le moteur reporte les ordres en attente et les événements de couverture du
  fixing jusqu’à la prochaine clôture observée. Une revue échue est recalculée
  à cette clôture. Les résultats identifient la date substituée et la date du
  cours utilisé. Le délai de règlement contractuel court à partir du fixing
  effectif. Le financement du cash et l’emprunt des titres suivent le temps calendaire.
- Le hedge linéaire est une position en unités du spot. Sur un indice, c’est un
  équivalent spot synthétique, ou un future synthétique qui encaisse le rendement
  de pricing (voir Conventions de desk). Les options sont européennes et cash-settled sur le
  cours à l’échéance. Le mode bid/ask s’appuie sur les contrats et cotations importés.
  Une quote d’exécution manquante ou une vente dont le bid net de slippage
  est nul entraîne un refus du panier options. Le spot utilise la cible de
  repli prévue au signal. Un mark au modèle faute de mid observé est compté
  explicitement. Les cotations importées ne contiennent pas de profondeur
  et l’exécution est simulée sur toute la taille au prix retenu.
- Black-Scholes sur forward et Monte Carlo sont sélectionnables. Black-Scholes lit
  la vol du scénario plat, la surface SSVI en Dupire ou l’implicite du prix Fourier
  Heston. Le vega couvert mesure un déplacement de niveau par scénario. Heston
  utilise ses paramètres saisis. Dupire peut utiliser une courbe ATM et une forme
  SSVI datées. Avec des taux stochastiques Hull–White, le moteur Monte Carlo est
  requis pour les options de couverture. Le DV01 facultatif mesure l’effet d’un
  choc parallèle de +1 pb sur le produit résiduel, ses dettes et les options de
  couverture, aux positions détenues.
- Les études conservent leurs données observées et hypothèses. Le cache enregistre
  l’état du payoff et les prix de base ou choqués par contexte, indépendant des
  quantités et frais de trading. Une règle modifiée demande les mesures absentes
  de la version de pricing compatible. Une vol importée sur une date modifie les
  entrées de cette date. Une correction de fixing peut modifier les états suivants.
  Le cache est séparé par propriétaire et par empreinte du producteur. Après un
  calcul terminé, il conserve au plus 100 000 entrées par propriétaire et purge
  d’abord les anciennes générations. Chaque étude conserve indépendamment son
  résultat et la bande employée par le calcul.

### Conventions de desk

Lot du 05/12/2026, réponse aux constats M2 à M5 de
l’[audit du 05/12](../../audits/AUDIT_BACKTEST_COUVERTURE_2026-12-05.md). Une nouvelle
étude part sur les conventions du desk. Une étude archivée, ou dupliquée depuis une
archive, reprend les conventions de sa requête. Un champ absent vaut la convention
d’origine. Les résultats sauvegardés restent disponibles et une nouvelle exécution
applique les corrections du moteur courant.

| Champ de la requête | Nouvelle étude | Archive | Effet |
|---|---|---|---|
| `fixing_execution` | `true` | `false` | Hedge initial et débouclage dans l’enchère si la clôture est observée |
| `rates_source` | `ecb` | `manual` | Courbe AAA BCE datée pour les marks, €STR pour le cash |
| `funding_convention` | `ftp` | `ois` | Spread émetteur crédité sur le passif de la note |
| `dividend_yield_source` | `trailing` | `manual` | Rendement glissant 12 mois daté, par titre |
| `ticker_dividends` | `[]` | `[]` | Rendement saisi par titre, prioritaire |
| `index_hedge` | `synthetic_future` | `spot` | Indice couvert en future synthétique |

**Exécution au fixing.** Le scénario suppose que le desk peut traiter le delta initial
dans l’enchère qui fixe S₀, puis déboucler au rappel ou à l’échéance dans l’enchère de
constatation. Si le cours est substitué, l’exécution attend une clôture observée. Une
sortie contractuelle annule le signal de rééquilibrage devenu caduc. Le débouclage des
options détenues est soumis aux conditions de cotation. Les nouvelles positions vega
suivent leur cadence et visent la séance négociable suivante. Le P&L du jour du strike
se mesure contre la marge initiale.

**Taux datés.** La courbe zéro AAA de la zone euro (Svensson, série `YC` de la BCE,
publiée depuis le 06/09/2004) valorise le produit et les options à chaque arrêté. Le cash
capitalise les fixings overnight réalisés en ACT/360, y compris entre deux séances actions.
La série porte sur l’€STR et sur l’EONIA − 8,5 pb avant le 01/10/2019. La date de référence
du taux et sa date de publication sont distinguées dans la bande. Les deux
séries sont lues sur le portail de données de la BCE au lancement et figées dans le
snapshot de l’étude. Une variante avec les données figées les reprend si leur période
couvre la sienne. Une publication de plus de 7 jours avant l’arrêté bloque le cas. La
courbe AAA est souveraine : son écart avec l’OIS est une base que l’étude ne corrige pas.
La courbe de taux saisie est alors refusée, pour qu’une seule source fasse foi.

**Funding FTP.** La courbe de référence, BCE ou saisie, est majorée du spread émetteur
pour actualiser le produit et ses flux constatés à régler. Le spread intervient dans
l’actualisation. Avec le FTP, le portage crédite le spread sur les valeurs de la veille.
Le moteur prend le spread à la maturité de référence du produit résiduel vivant, puis à
la date de paiement propre à chaque dette constatée. Le DV01 inclut ces dettes jusqu’à
leur règlement et les présente séparément dans le journal du book. Le cash porte au
taux de trésorerie et un spread débiteur s’applique si son solde est négatif. En mode
sans FTP, le P&L ne reçoit aucun crédit FTP et conserve l’accrétion du passif.
[Portage daté](../../../backend/app/core/hedge_pricing.py#L208) ·
[Flux constatés et sensibilités](../../../backend/app/core/hedge_backtest.py#L219)

**Dividende glissant.** À chaque arrêté, q = somme des détachements dont la date est dans
les 365 jours précédents, divisée par le cours non ajusté de la dernière séance. Les
lignes importées remplacent Yahoo à la même date de détachement. La décroissance saisie
s’applique ensuite par année. Le chargement Yahoo remonte 370 jours avant le premier
strike. Une bande de détachements incomplète bloque le glissant. Une période complète
sans détachement fournit un rendement de zéro. Un rendement saisi par titre prime sur le glissant. Les indices
lisent le rendement saisi. Le glissant exige la source Yahoo pour les détachements cash,
puisque la même série sert aux deux.

**Indices en future synthétique.** La classe d’actif vient du catalogue des
sous-jacents (indice prioritaire sur action), à défaut de la liste de départ, et elle est
figée dans la bande. Sur un indice, la position du hedge encaisse en continu
`titres × spot de la veille × q × durée`, sans coût d’emprunt. Les détachements cash
de l’indice sont ignorés et listés dans le résultat. Le risque de dividende réalisé
contre implicite est donc exclu : le future en garde la base. Une action garde ses
détachements cash.

**Attribution.** Le facteur **Taux et dividende implicite** prend le déplacement de la
courbe BCE et du dividende glissant entre deux arrêtés. L’ordre est temps, spot, vol,
taux, puis fixing. Le facteur est nul avec un taux et un dividende saisis.

## Book netté des émissions

La case **Book netté des émissions** rejoue aussi les émissions ensemble, en backtest, dès
que deux émissions au moins ont été rejouées. Elle est cochée sur une nouvelle étude et
décochée sur une archive qui ne la portait pas. Le rejeu par émission reste accessible.
Le book répond à la question du desk : combien coûte la couverture de ce flux d’émissions,
et où se trouve son risque de queue. Code : [`hedge_book.py`](../../../backend/app/core/hedge_book.py),
tests : [`test_hedge_book.py`](../../../backend/tests/test_hedge_book.py).

**Netting.** Les émissions vivantes d’un même sous-jacent additionnent leurs deltas et leurs
vegas. Une émission est vivante de la clôture de son fixing initial jusqu’à la clôture qui la
rappelle ou l’échoit. Chaque règle tient une seule couverture par sous-jacent :

- une ligne spot sur le delta net ;
- si la règle couvre le vega, une poche d’options sur le vega net, avec les mêmes contrats que
  le rejeu par émission (vanille à la maturité de la règle, roll au seuil de la règle).

Les bandes, la tolérance vega, le budget de la cible vega, le budget de perte en scénario et
les limites de nominal options s’appliquent au **nominal vivant** du sous-jacent, recalculé
chaque jour. Le plafond en nombre de contrats reste un compte brut fixe pour la poche options
de la règle et du sous-jacent. Il additionne les lots longs et courts de toutes les séries
sans appliquer leurs multiplicateurs. Le rejeu isolé accorde ce plafond à chaque émission.

**Fixing.** Avec l’exécution au fixing, la ligne spot ajoute le delta des nouvelles émissions
et retranche celui de la veille des lignes rappelées ou échues. Le moteur combine cette
variation contractuelle avec la cible d’un ordre éventuel déjà prévu pour la même clôture,
arrondit au lot et impute les frais sur l’ordre net. Un fixing à cours substitué reporte cette
variation à une clôture observée. Les nouvelles positions vega et leurs ajustements suivent
le calendrier de revue et l’exécution à la prochaine séance négociable. Lorsque la dernière
émission du sous-jacent s’éteint, le book cherche à déboucler le spot et les options dans
l’enchère du fixing observé. Un refus laisse les options en portefeuille jusqu’à une nouvelle
tentative ou à leur échéance. Tant que des émissions restent vivantes, un événement options
peut déclencher une revue du delta si le contrôle est activé.
[Boucle de couverture par sous-jacent](../../../backend/app/core/hedge_book.py#L253)

**Cadence.** Les séances se comptent depuis la première émission du sous-jacent : une
fréquence de 5 revoit le book toutes les cinq séances de ce calendrier, quelle que soit la
date de strike des émissions. Le rejeu par émission compte depuis chaque strike, donc ses
revues ne tombent pas les mêmes jours.

**Trésorerie.** Il y a une trésorerie par règle :

- le portage s’applique au cash total, trésorerie et cash des couvertures ;
- le FTP s’applique au produit résiduel et à chaque dette constatée avec sa propre échéance ;
- l’emprunt de titres s’applique à chaque sous-jacent vendu, hors future synthétique.

Chaque règle cesse de porter sa trésorerie lorsque les produits, dettes, couvertures, dividendes
à payer et ordres en attente sont soldés. Le book traite ce critère sur l’ensemble de la
campagne et le rejeu isolé sur chaque émission. Une clôture plus tardive d’une règle ne
prolonge pas le financement d’une règle déjà soldée.

**Mesures de risque.**

- Le **P&L du book** est la somme des marges d’émission et du P&L de marché.
- Le **drawdown** se mesure sur le P&L de marché, hors marges. C’est cohérent avec le rejeu par
  émission, dont le pic part de la marge.
- La **VaR historique 99 %** sur une séance et l’**ES 97,5 %** prennent le quantile et la moyenne
  empiriques des pertes de marché, avec un plancher à zéro et sans lissage. L’échantillon
  cumule les variations de marché entre clôtures observées, y compris les événements survenus
  entre elles. Les événements postérieurs à la dernière clôture restent dans le P&L total et
  le drawdown. Le résultat donne la taille de l’échantillon et de chaque queue. Sur 220 séances,
  la VaR est la troisième pire séance et l’ES la moyenne des cinq pires. Ces mesures décrivent
  le chemin rejoué.
- Le **vega des émissions** est rangé par maturité contractuelle résiduelle (moins d’un an, 1 à
  2 ans, 2 à 3 ans, au-delà). Il est mesuré toutes les cinq séances, en fin de mois et à chaque
  arrêté quand une règle vega est active. La couverture vise le vega parallèle net tous
  buckets confondus.
- Les **chocs de fin de mois** s’appliquent à tous les sous-jacents à la fois. Ils couvrent
  spot −30, −20, −10 et +10 %, vol −5 et +5 points, ainsi que deux chocs conjoints.
  Le premier combine spot −20 % et vol +5 points à toutes les maturités. Le deuxième
  combine spot −20 % et vol +10 points jusqu’à 1 an de maturité résiduelle inclus, puis
  +5 points au-delà. Le choc de vol est déterminé instrument par instrument, selon la
  maturité contractuelle résiduelle du produit ou l’échéance résiduelle de la vanille.
  Le moteur retient la dernière clôture observée de chaque mois couvert par l’étude, y
  compris le dernier mois quand il est incomplet.
  - Chaque émission vivante est revalorisée par Monte Carlo complet, sans approximation par
    Greeks, les constatations passées restant acquises.
  - La couverture est revalorisée au même choc sans réajustement : titres × écart de spot,
    options revalorisées au modèle sous le choc. Le contraste entre prix modèle et prix
    coté reste figé. [Revalorisation de la couverture](../../../backend/app/core/hedge_book.py#L402)

**Comparaison avec les émissions isolées.** Chaque règle du book s’affiche à côté de la somme
des émissions rejouées seules sous la même règle. L’écart mêle quatre effets :

- le netting des ordres, des bandes et des frais ;
- le calendrier des revues ;
- la trésorerie ;
- le plafond en contrats, qui borne la poche du book alors que chaque émission isolée a le
  sien. Le nombre d’ordres plafonnés est affiché.

Il ne se lit donc pas comme le seul gain du netting. Les frais d’options sont un pourcentage
de la prime. Moins d’ordres ne veut donc pas dire moins de frais : le netting économise sur les
variations de vega qui se compensent d’une émission à l’autre, pas sur un vega de même signe
partout.

**Affichage.**

- **React** :
  - un onglet **Book netté**, à côté de l’onglet **Émissions**, avec la synthèse, le P&L, les
    Greeks nets, le vega par bucket, la carte des barrières et les chocs ;
  - un journal par règle et par arrêté avec trésorerie, produit vivant, dette à régler,
    cash payé, ordres et rapprochement journalier du P&L. Le journal comptabilise l’écart
    entre deux cumuls de marge, produit, couvertures, frais et financement. Il fournit le
    DV01 net et sa poche dette si l’analyse est activée ;
  - un bouton **Échelle mensuelle** qui remplit les dates mois par mois depuis la première,
    jusqu’à l’arrêté, dans la limite de 48 émissions tous sous-jacents confondus et de
    36 dates.
- **Vue** : la case, et un tableau de synthèse par règle avec le pire choc mensuel.

Un échec du book est signalé sans perdre les émissions.

**Coût de calcul.** Les mesures Monte Carlo compatibles sont reprises du cache du rejeu par
émission. Le book ajoute jusqu’à huit chocs à chaque fin de mois pour chaque émission
vivante, ainsi que l’échantillonnage du vega par bucket. L’estimation d’admission inclut un
forfait pour ces mesures. Le nombre de calculs effectifs dépend des rappels et du cache.

**Limites.**

- Une campagne a des termes uniques : un book qui mélange produits, nominaux ou maturités
  n’est pas encore saisissable.
- Il n’y a pas de netting entre sous-jacents corrélés.
- Le solveur reste sur le rejeu par émission.

## Couverture combinée delta et vega

Les règles sont identifiées par leur nom dans les tableaux. Les fréquences
effectives du delta et du vega figurent sous chaque nom dans la synthèse. Le
formulaire et la synthèse signalent les règles qui utilisent les mêmes paramètres
de couverture.

**Vega seul** ajuste les options à la fréquence vega et laisse la fréquence
delta à zéro. Le moteur conserve le delta des options dans les Greeks. Cette
règle ne génère aucun ordre spot. Pour comparer à **Delta + vega**, le bouton
**Ajouter Vega seul** reprend les paramètres options d'une règle combinée de
l’étude. Le modèle des nouvelles études propose par défaut une revue vega toutes
les cinq séances, avec les mêmes caractéristiques d'option que **Delta + vega**.

En mode **Forward du jour à chaque revue**, un ordre vega utilise une série à
la moneyness cible sur le forward de la clôture du signal. Hors roll, le
changement de strike conserve l’échéance en synthétique. En cotations, la série
admissible la plus proche peut avoir une échéance différente de la cible. Un
roll calendaire renouvelle la maturité cible.
Le dimensionnement part du vega net du produit et de toutes les séries détenues.
Le moteur compare la conservation des anciennes séries, avec réduction partielle
si la place manque, à leur remplacement. À couverture équivalente, le coût
d’exécution estimé des options et du spot départage les deux solutions.
Le plafond compte la somme des quantités absolues. Le vega non couvert reste dans
les Greeks. Le mode **Strike conservé jusqu’au roll** reprend l’option conservée
tant que l’échéance reste hors de la fenêtre de roll. L’admission impose un seuil
de roll strictement inférieur à 28 jours par mois de ténor saisi.

### Plafond en nominal et contrôle spot-vol

Dans **Couverture → Détails de la règle**, **Plafond options (% du nominal)**
limite l’équivalent spot brut à `spot × somme(|contrats| × multiplicateur)`.
Le spot utilisé est celui de chaque arrêté. Les deux sens de position entrent
en valeur absolue, y compris si leurs Greeks se compensent. Saisir `100`
plafonne cette valeur au nominal de l’émission isolée ou au nominal vivant du
sous-jacent dans le book. Saisir `0` désactive ce plafond. Le plafond brut en
contrats compte les quantités absolues sur l’ensemble de la poche, quelle que
soit la valeur de leur multiplicateur.

**Limiter la perte sous choc spot-vol** fixe un choc relatif de spot, un choc
absolu de vol en points et un budget de perte en % du nominal. Les quatre
scénarios combinent `S × (1 ± choc spot)` avec `σ ± choc vol` à échéance,
date, courbes et positions fixes. Le moteur revalorise entièrement les
vanilles avec leur moteur de pricing. Le plancher de vol choquée est de 1 %.
Pour une règle avec delta, il inclut le P&L du spot théorique à hauteur de
`−delta des options au marché courant`. Pour un vega seul, il utilise les
options sans ce spot. Le budget porte sur la valeur absolue du plus mauvais
P&L négatif de la poche de couverture ainsi définie. Les frais, le funding et
la valorisation du produit vendu restent dans le P&L historique du desk.

Le moteur propose les quantités à la revue vega. Une cible hors limite est
réduite proportionnellement et arrondie en lots entiers, avec recontrôle des
plafonds. Une position existante en dépassement peut être réduite hors cadence
vega. Le moteur recontrôle les tailles à l’exécution aux conditions de la
clôture et ajuste la cible spot associée à partir des Greeks du signal. Un
déplacement de marché entre les clôtures ou un refus de cotation peut laisser
une position détenue en dépassement jusqu’à la prochaine exécution. La
synthèse distingue les réductions à la préparation ou à l’exécution d’une
cible et les séances en dépassement sur le portefeuille détenu.

Le vega d’une vanille est une différence centrée, remise à l’échelle de 1 point
de vol et exprimée en euros par unité de sous-jacent. Le moteur réduit le choc
symétrique si nécessaire pour garder des niveaux valides. Une surface SSVI qui
ne permet aucun des chocs symétriques testés entraîne un échec explicite. Le
vega de position est `vega unitaire ×
quantité signée × multiplicateur`. Un put acheté a un vega positif en
Black-Scholes. Une vente porte le signe opposé. En Heston, le choc de niveau
porte sur les volatilités initiale et long terme. En Dupire avec surface, il
déplace les niveaux ATM. Le **vega résiduel** est le vega du produit vendu plus
celui des options détenues et s’exprime en euros par point. La synthèse
donne sa valeur signée au dernier arrêté et sa valeur absolue moyenne sur les
séances. Les règles historiques restent rejouables avec les limites désactivées.

### Cible vega fixe ou adaptative sur vol courte

L’onglet **Hedge dynamique** règle par stratégie le vega du produit vendu que
le desk souhaite conserver. En mode fixe, la fraction est constante. En mode
adaptatif, le signal utilise une vol réalisée courte annualisée à 252 séances
à partir de la moyenne quadratique des rendements logarithmiques des clôtures
ajustées. La fenêtre compte par défaut 20 rendements et sa variation est
mesurée sur 5 séances. La série est figée avec les données de l’étude. Le
signal utilise les données disponibles à la clôture. Les ordres éventuels
visent la clôture suivante.

Au-delà du seuil de variation, fixé par défaut à 2 points de vol, le régime
est favorable si la variation de vol et le vega du produit vendu ont le même
signe. Les fractions conservées sont par défaut 50 % en régime normal,
75 % en régime favorable et 25 % en régime défavorable. Une clôture manquante
dans les fenêtres utiles déclenche la cible normale. Le budget de perte vega
borne la valeur absolue de la cible à `budget en € / choc en points de vol`.
Un budget de 2 % sur 1 M€ et un choc de 5 points donnent une limite de
4 000 €/point. Mettre le budget à zéro désactive ce plafond. Les fenêtres,
seuils, fractions, tailles de choc et budgets sont réglables par règle.

Le contrôle du portefeuille au signal revalorise le produit vendu, le spot
et les options détenues ou projetées aux quatre coins du choc spot-vol.
Un ajustement est écarté s’il dépasse le budget de perte du portefeuille et
ne réduit pas la pire perte. La poche options conserve ses contrôles à
l’exécution. Le journal enregistre la cible brute, la cible bornée, le vega
projeté et les pires pertes des positions courantes et candidates. La vol
courte utilisée pour le signal est distincte de la vol utilisée pour le
pricing, qui suit les hypothèses du marché de l’étude.

### Revue du delta après un ordre options

Le spot couvre ensuite le delta résiduel du produit et de toutes les positions
options prévues, avec les quantités signées et leurs multiplicateurs. En bid/ask,
les jambes option d’un signal sont traitées ensemble. Le contrôle **Revoir le
delta après une exécution, un refus ou
une échéance option** force une revue à la clôture où l’événement est observé.
La revue utilise le portefeuille exécuté et les données de cette clôture. Un
ajustement respecte le lot et le seuil du delta, et vise la clôture suivante.
React préactive le contrôle pour une nouvelle étude. Une requête archivée sans
ce réglage conserve le mode historique lors d’un recalcul.
Le journal d’arrêté présente le strike, l’échéance, la quantité, le MtM, le delta
et le vega de chaque série détenue. Le graphique de volatilité permet de suivre
une série à la fois.

Le journal complet couvre les émissions d’un backtest qui en demande jusqu’à
quatre. Au-delà, et en mode solveur, le premier cas réussi dispose du détail
quotidien. Les autres cas conservent leurs agrégats de stratégie. Les Greeks
Monte Carlo près des barrières doivent être contrôlés à plusieurs précisions
avant de dimensionner un hedge sur le delta ou le gamma calculé.

Dans **Couvertures à l’arrêté**, choisir une stratégie et une date pour lire le
cours du sous-jacent, la valeur du produit et les expositions nettes. Les ordres
affichent la prime au milieu de marché, le prix exécuté et les Greeks signés de
la quantité négociée, au signal puis à l’exécution. Le delta en pourcentage de
prime mesure l’effet linéaire de +1 % spot. Le vega en pourcentage de prime
mesure l’effet de +1 point de vol. Ces deux ratios utilisent la prime unitaire
et les sensibilités d’une option achetée. Les prix de marché importés servent de
référence lorsqu’ils existent, et les sensibilités viennent du modèle.

Les **Greeks** décomposent le delta entre le produit, les options et le spot,
en équivalent sous-jacent et en euros pour un choc de +1 %. La **Synthèse**
attribue le P&L des options delta-couvertes à une poche analytique. Quand une
cible spot est traitée, la poche reçoit la part qui neutralise le delta des options
au signal, au milieu de marché. Elle reçoit les dividendes liés à cette position
et sa part des frais du spot effectivement négocié, proportionnelle à sa quantité
dans le sens de l’ordre net et plafonnée aux frais payés. Les frais options sont
intégralement imputés à cette poche. Cette lecture hors financement est incluse
dans la décomposition du P&L global du desk.

## Gamma net et scénarios au fixing

Dans **Greeks**, sélectionner **Gamma net** pour suivre la convexité du book et lire
la contribution du produit vendu et des options détenues. Le moteur revalorise
chaque instrument avec les chocs spot symétriques du calcul de delta (±0,50 %),
puis exprime le terme de second ordre `½ Γ (1 % × spot)²` en euros. Les quantités
signées et les multiplicateurs entrent dans le gamma options. Le spot a un gamma
nul. Le mark quotidien utilise l’état après constatation et exécution.

**Scénarios au fixing** compare le rappel, le coupon conditionnel des Phoenix
et la protection finale. Chaque comparaison conserve les fixings antérieurs,
remplace uniquement le cours du jour et rejoue les clauses contractuelles. Les
cours sont placés à ±0,10 % du seuil avec un écart resserré en présence d’une
autre barrière distincte très proche. Les options sont valorisées au même
modèle aux trois cours et à l’intrinsèque si elles expirent le jour du fixing.
Le book est celui détenu avant l’exécution des ordres à cette clôture. Les
variations de valeur du produit, du spot et des options sont rapportées au
fixing observé. L’écart haut moins bas isole la variation entre les deux
côtés. Les écritures et le P&L historique restent calculés sur la bande
observée. Le contrôle est préactivé pour une nouvelle étude React et s’applique
aux émissions disposant du détail journalier.

## Theta et attribution quotidienne du P&L

Dans **P&L quotidien**, choisir une stratégie et un arrêté. Le tableau rapproche
le P&L du jour et le cumul par facteur. La marge initiale est affichée séparément.
Le graphique suit le P&L net ou une contribution, jour par jour ou en cumul. Le
**Theta historique du book** est aussi disponible dans **Greeks**. Le calcul est
activé pour une nouvelle étude React et s’applique aux émissions détaillées.

Le moteur part des positions de l’arrêté précédent. Il fait avancer le calendrier
à l’ancien spot et à l’ancienne vol, applique le nouveau spot, puis la vol du
nouvel arrêté, avec la même graine Monte Carlo. La ligne vol reprend le niveau
ou la surface de scénario et ses paramètres effectivement disponibles. Avec la
courbe BCE ou le dividende glissant, une étape **Taux et dividende implicite**
applique ensuite la courbe et le rendement du nouvel arrêté. Sinon les taux,
dividendes de pricing et le funding émetteur suivent les hypothèses du run.

Sur un jour de fixing du produit ou d’échéance d’une vanille, l’attribution de
marché de l’instrument concerné s’arrête à la veille calendaire sous l’état
contractuel antérieur. Le passage final jusqu’au fixing, avec son dernier jour
de portage, entre dans **Fixings et échéances**. Les autres instruments avancent
jusqu’à l’arrêté. La dette nouvellement constatée entre à sa valeur actualisée
au fixing et le portage des dettes déjà connues entre dans le theta. Le paiement
transfère la dette au cash sans enregistrer une deuxième contribution de fixing.
Le theta est un montant historique sur l’intervalle entre deux arrêtés.

Le journal attribue les frais aux seuls ordres exécutés et le funding net au
portage de trésorerie après emprunt des titres. Les dividendes spot entrent au
détachement. La variation de la base cotation-modèle de la position option est
distincte de la vol et du résidu. Les facteurs sont sommés avant arrondi, puis
rapprochés avec le P&L du jour. Le cumul de ces variations et la marge initiale
reconstituent le P&L net à l’arrêté.

### Décomposition du P&L des options par stratégie

La **Synthèse** rapproche le P&L de la position options de chaque stratégie,
avant financement. Le delta linéaire est estimé en multipliant le delta signé
des options détenues à la clôture précédente par le mouvement de spot. Le
reste de l’effet spot est la différence avec la revalorisation complète au
nouveau spot sous la vol précédente. Il inclut notamment la convexité et
l’effet du smile. La variation de la vol et le passage du temps sont comptés
séparément. Les règlements à échéance, l’écart cotation-modèle et le résidu
restent disponibles dans le rapprochement. Le P&L net options déduit les
frais des seuls ordres options.

La maturité cible vient de la règle. Les maturités observées sont mesurées
entre le premier ordre exécuté et l’échéance de chaque contrat, en jours
calendaires. Le détail donne le type, le strike, le multiplicateur et les dates.
La décomposition utilise l’option **Calculer le theta et la décomposition du
P&L quotidien**. Pour une étude archivée, le détail est reconstitué à partir
des journaux s’ils contiennent l’attribution d’une stratégie de référence sans
options sur les mêmes arrêtés.

## Gap de barrière

Dans **Règles de couverture → Gap de barrière**, dupliquer la règle de référence,
puis activer les barrières voulues sur sa variante. Rappel et protection sont
disponibles pour l’Athéna. Les Phoenix exposent aussi le coupon conditionnel.
Deux points du strike font passer 60 % à 58 %, et une réduction relative de 2 %
à 58,8 %. Le seuil effectif et la fenêtre en séances se règlent pour chaque barrière.

Dans la fenêtre, à partir du seuil gappé inclus jusqu’au seuil contractuel exclu,
le moteur calcule les Greeks d’une variante résiduelle qui déplace le seuil à
la prochaine constatation concernée. Le calendrier passé, les flux et les marks
du produit vendu utilisent le contrat. La règle gappée pilote le delta à la
fréquence configurée. Le signal de vega conserve sa base contractuelle. Une
exécution spot imputée au gap doit précéder la constatation ciblée. Le journal
distingue les détections, les gaps pour lesquels une clôture négociable intervient
avant le fixing et les ordres effectivement imputés au gap.

**Greeks** affiche les sensibilités contractuelles et gappées, les seuils, les
cibles et les ordres exécutés. **Synthèse** affiche le pire P&L journalier sur
les dates de fixing du produit et les écarts de P&L et de frais si une règle
standard équivalente est présente. Un gap à zéro désactive ce calcul. Les marks
gappés sont conservés dans le même cache, identifiés par leurs niveaux et dates
effectives.

## Fichiers d’entrée

Dans **Marché et valorisation → Courbes et données**, les boutons
**Modèle JSON · taux** et **Modèle JSON · funding** préparent une demande à copier
dans une IA et permettent de coller le tableau obtenu. La date de référence
proposée est la première date de départ. Le modèle funding permet de préciser
l’émetteur et le rang de dette.

- **Taux** — paires `[maturité en années, taux zéro en %]`. Par exemple,
  `[[1, 2.5], [5, 3]]`. La courbe EUR €STR OIS alimente le forward et
  l’actualisation.
- **Funding** — paires `[maturité en années, spread émetteur en pb]`. Par
  exemple, `[[1, 60], [5, 90]]`. Le spread au-dessus de l’OIS s’applique à
  l’actualisation du produit.

Les maturités sont positives et strictement croissantes. Les deux courbes
importées sont des hypothèses uniques utilisées à tous les arrêtés de l’étude.
La date inscrite dans la demande sert à rechercher une courbe historique
cohérente. L’import conserve les piliers et leurs niveaux.

Importer des tableaux JSON dans les paramètres avancés. Les dates suivent
`AAAA-MM-JJ`. Les montants, strikes et cours sont dans les mêmes unités que la série
du sous-jacent. Les niveaux de vol sont décimaux.

En bid/ask historique, l’admission exige des cotations dans la période de campagne
pour chaque sous-jacent à couvrir. Le moteur contrôle ensuite chaque série et sa
cotation au signal et à l’exécution. Une couverture nominale du fichier par titre
ne suffit pas à démontrer l’exécutabilité des ordres. Les refus et les signaux sans
série admissible sont comptés séparément.

```json
[{"ticker":"EXEMPLE.PA","date":"2024-01-03","expiry":"2024-07-19","strike":90,"kind":"put","bid":2.12,"ask":2.24,"multiplier":100}]
```

```json
[{"ticker":"EXEMPLE.PA","date":"2024-01-03","level":0.22,"atm_nodes":[[0.5,0.21],[1,0.22],[2,0.24]]}]
```

```json
[{"ticker":"EXEMPLE.PA","ex_date":"2024-05-14","payment_date":"2024-05-16","amount":2.30}]
```

**Marché et valorisation → Source de volatilité** sélectionne par défaut
**Marché · convention Pricer (252 séances)** pour toute nouvelle étude React.
Le moteur applique le même fournisseur de clôtures ajustées, le même contrôle
des séances de cotation et le même estimateur RMS annualisé que le Pricer. Il
prépare avant le pricing une bande de séances et de rendements par titre, puis
lit la fenêtre à la date du strike et à chaque arrêté. Toute clôture manquante
après le début de la fenêtre observée invalide cette fenêtre, sauf une lacune
connue du fournisseur : le rendement qui l’enjambe est alors écarté, sans cours
remplacé, comme dans le Pricer. La vol cible les 252 derniers
rendements. Comme dans le Pricer, un historique plus court est accepté à partir
de 20 rendements valides. Hors séance, la dernière clôture réelle est utilisée.
La date de cette clôture et le nombre de rendements sont conservés avec le niveau.

La variante **60 séances** garde sa fenêtre courte. La valeur saisie et les
niveaux ou surfaces implicites importés restent sélectionnables pour chaque titre.
Le VSTOXX est proposé pour l’Euro Stoxx 50.
Le [fichier de clôtures STOXX V2TX](https://www.stoxx.com/document/Indices/Current/HistoricalData/h_v2tx.txt)
alimente le niveau du scénario en tant que proxy 30 jours. Le niveau pilote la
vol GBM, la vol initiale Heston ou le niveau de la surface Dupire. Les autres
paramètres du modèle restent ceux du scénario. Une surface importée peut porter
des piliers ATM et la forme du smile par date.

Les imports datés et le VSTOXX s’appliquent à leur date exacte. Une surface importée
est unique par titre et par date. Le résultat signale la volatilité de secours aux
arrêtés sans source exploitable, y compris au strike. Un cas en source de marché
explicite requiert au moins une observation de la source choisie qui valorise le
produit vivant. Une observation uniquement après la constatation qui éteint le
produit ne qualifie pas le cas. Le solveur contrôle aussi cette présence avant sa
coupure. Les niveaux et leur provenance sont figés avec la bande. Les variantes
héritent de la source de la requête dont elles partent.

### Unités du spot, splits et provenance

Le spot provient de la clôture hors ajustement de dividendes. Quand la source est Yahoo,
la clôture peut être retraitée des splits. Le résultat conserve la devise, la base
d’unités, les événements de split et les plages couvertes par les métadonnées disponibles.
Une devise connue autre que l’EUR écarte l’émission. Un split détecté entre le strike
et le dernier arrêté du cas l’écarte aussi, faute de reconstitution des unités
contractuelles, des tailles de couverture et des strikes options. Une couverture de
provenance absente ou incomplète reste visible comme telle. Les montants des dividendes
et les primes et strikes importés doivent utiliser les unités de la série du sous-jacent.
[Métadonnées des clôtures](../../../backend/app/services/market_data.py#L314) ·
[Contrôle des unités à l’émission](../../../backend/app/services/hedge_studies.py#L322)

### Dividendes cash du hedge spot

Dans **Marché et valorisation → Dividendes de pricing et du hedge**, les nouvelles
études React et Vue sélectionnent **Yahoo Finance · automatique**. Sous le rendement
glissant, cette source est imposée. Le backtest charge
la colonne `Dividends` de l’historique quotidien Yahoo par sous-jacent avec les
clôtures non ajustées. Il conserve les détachements et les montants dans le
snapshot de l’étude. Une variante avec les données figées peut reprendre cette
série. Une étude existante garde son choix et peut activer Yahoo dans une variante.

Le journal reconnaît le dividende sur la position détenue avant le détachement,
et l’enregistre en trésorerie à la date de paiement. Le flux historique Yahoo
fournit le détachement et le montant. Pour un événement Yahoo, le moteur estime
le paiement au jour du détachement. Le résultat indique les dates estimées et
les détachements utilisés. Si Yahoo est indisponible, les résultats le signalent
et utilisent les événements importés.

**Modèle JSON et collage** prépare une demande qui reprend les symboles et la
période du formulaire. On peut copier la demande puis coller le tableau obtenu
ou importer un fichier JSON. En mode Yahoo, les lignes importées ont priorité
par titre et date de détachement, et peuvent compléter les événements absents.
**Import JSON uniquement** utilise les dates et les montants importés. Le
rendement de dividende saisi dans les hypothèses de pricing alimente le forward.

Pour comparer des fréquences ou des frais, dupliquer l’étude avec les données
figées réutilise la bande de vol et les prix et Greeks compatibles. Le Monte
Carlo du produit reste le poste principal sur le cas de recette. Les vanilles
Black-Scholes, une grille ou un nombre de trajectoires réduits et la désactivation
des analyses détaillées diminuent la charge à des degrés différents. Conserver
une précision identique pour la comparaison finale des stratégies.

## Solveur

Le classement explore les règles saisies et une petite grille delta et delta-vega. Les
nouvelles études React ont un horizon commun de 90 jours calendaires après le strike
effectif, configurable de 10 à 365 jours. Chaque règle est évaluée sur les mêmes émissions
et jusqu’à la même coupure. Une émission ouverte contribue par son MtM, sa trésorerie et
ses positions à la coupure. Un jour sans séance prend le dernier cours disponible et
valorise le portefeuille sans traiter d’ordre. Après règlement complet et débouclage, le
P&L est cristallisé. Le P&L à l’horizon soustrait la marge d’émission et s’exprime en points
de base du nominal initial. Les métriques terminales hors marge portent sur les émissions
entièrement soldées des titres de réglage, avec leur propre effectif.

Le solveur minimise la moyenne des drawdowns les plus élevés par émission, ou la moyenne
des pertes les plus élevées à la coupure. Le tableau affiche aussi le P&L et les frais moyens,
les revues options, les signaux sans série admissible, les ordres exécutés, les refus et les
tailles plafonnées. Le budget moyen porte sur les frais. Le drawdown, la pire perte
journalière, le delta net pour +1 % spot et le vega net pour +1 point de vol sont plafonnés
au pire niveau observé par émission. Zéro désactive une limite. L’exclusion des refus
porte sur les ordres options refusés. Le filtre d’exécutabilité écarte aussi une règle dès
qu’un signal option manque de série admissible.

Le classement exploratoire apparaît à part de la validation hors échantillon. Le delta
quotidien est la référence. Pour chaque strike évalué, le réglage utilise seulement les
coupures observables strictement avant ce strike et exclut les titres réservés. Cette
condition vaut aussi pour les titres rappelés avant la fin de leur horizon. Un incident
postérieur à la coupure peut empêcher le calcul terminal tout en laissant le rejeu borné
admissible. Si la source de volatilité demandée ne valorise aucune note vivante avant la
coupure, l’horizon est écarté. La synthèse donne les dates et les effectifs demandés,
rejoués, éligibles, incomplets, exclus et testés. Les requêtes historiques sans horizon
explicite conservent leur règle de validation sur émissions entièrement soldées avant le
strike et leurs définitions de P&L historiques.

Le régime initial utilise 60 rendements de clôture ajustée, comparés à leurs terciles
historiques calculés avant le strike. Une lacune connue du fournisseur écarte le rendement
qui l’enjambe. Une clôture attendue et manquante invalide les fenêtres concernées. Le
dernier cours retenu est daté et le régime reste indéterminé si la dernière séance est
indisponible ou que la profondeur de l’échantillon est insuffisante. La validation affiche
les effectifs et les blocs par échantillon, titre et régime. L’intervalle de gain rééchantillonne
ensemble les émissions dont les horizons se recouvrent. La conclusion demeure indéterminée
si l’effectif est insuffisant, si l’intervalle n’établit pas de réduction du risque, si une
contrainte est dépassée ou si la règle n’a pu être sélectionnée pour tout l’échantillon évalué.
La lecture « globale sur le même échantillon » limite son effectif éligible aux émissions
pour lesquelles le réglage par régime a sélectionné une règle. Elle interprète son résultat
sur ce sous-ensemble.
[Construire et tester l’échantillon](../../../backend/app/core/hedge_search.py#L231) ·
[Rejeu borné lorsqu’un calcul terminal échoue](../../../backend/app/services/hedge_studies.py#L339)

La couverture taux par swap ou future, les books hétérogènes (produits, nominaux ou
termes différents dans une même campagne) et la calibration automatique sur des chaînes
historiques relèvent des extensions du pilote.
