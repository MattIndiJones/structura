# Backtest de couverture

Depuis **Études → Backtest de couverture**, choisir un ou plusieurs sous-jacents en EUR,
une date ou une série de dates de départ, et un arrêté antérieur à la date du jour.
Les produits disponibles sont l’Athéna européen, le Phoenix, le Phoenix mémoire,
le call européen, le put européen et le straddle européen. Une émission porte
sur un sous-jacent. Une campagne compare les émissions individuellement.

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
   modifier la durée. Après lancement, la roue reprend l’étape remontée par le
   moteur jusqu’à la fin du calcul ou à son annulation.
4. Relire les hypothèses du calcul en tête du résultat React. La **Synthèse** affiche
   le P&L, les règles de couverture simulées et la vol du scénario par arrêté. Elle
   permet aussi de classer les stratégies par P&L, frais ou drawdown.
   Elle affiche la vol implicite au modèle de l’option détenue lorsqu’elle a été
   enregistrée. Sélectionner un arrêté pour vérifier les transactions et les flux.
   Les graphiques temporels indiquent la période effectivement affichée. Les
   graduations et les lectures par point donnent le jour, le mois et l’année.
   Les études sont sauvegardées au lancement. **Dupliquer et
   modifier** conserve le lien avec l’original. **Recalculer avec les données
   archivées** reprend les bandes disponibles et les valorisations compatibles
   avec le moteur courant. Une donnée absente ou une bande qui ne couvre pas
   les dates demandées peut être rechargée. Le moteur courant peut changer la
   qualification d’un ancien run.
5. **Comparer deux études** rapproche les émissions par sous-jacent, strike
   effectif, arrêté et statut de règlement. Le rapprochement des stratégies
   porte sur la configuration effective, y compris les cadences, les bandes,
   les paramètres d’options et les gaps actifs. Les noms restent des libellés
   libres. Les configurations homonymes différentes sont signalées. Les
   empreintes des bandes et du moteur, les termes du produit, les frais, le
   marché et la précision qualifient les écarts entre variantes. Une empreinte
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
  ouverte suivante, selon le calendrier du sous-jacent figé avec les cours.
  Le strike correspond à la première séance ouverte à compter du départ demandé.
  Choisir un autre strike revient à changer la date de départ. L’émission est
  écartée avec la date et la place en cas de clôture absente ou invalide au
  strike, pendant la vie du produit ou tant qu’une couverture reste détenue.
  Une fermeture de marché ne compte pas dans les cadences. Un fixing
  contractuel manquant bloque aussi le cas. Le rappel fixe la dette et génère
  le signal de débouclage. Le financement du cash et l’emprunt des titres
  suivent le temps calendaire.
- Le hedge linéaire est une position en unités du spot. Sur un indice, c’est un
  équivalent spot synthétique. Les options sont européennes et cash-settled sur le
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
  SSVI datées. Le DV01 affichable mesure un choc parallèle de taux.
- Les études conservent leurs données observées et hypothèses. Le cache enregistre
  l’état du payoff et les prix de base ou choqués par contexte, indépendant des
  quantités et frais de trading. Une règle de trading modifiée redemande uniquement
  les valorisations absentes. Une vol importée sur une date modifie les entrées de
  cette date. Une correction de fixing peut également modifier les états suivants.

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
Le plafond compte la somme des quantités
absolues, et le vega non couvert reste dans les Greeks. Le mode **Strike conservé
jusqu’au roll** reproduit la règle des études archivées.

### Plafond en nominal et contrôle spot-vol

Dans **Couverture → Détails de la règle**, **Plafond options (% du nominal)**
limite l’équivalent spot brut à `spot × somme(|contrats| × multiplicateur)`.
Le spot utilisé est celui de chaque arrêté. Les deux sens de position entrent
en valeur absolue, y compris si leurs Greeks se compensent. Saisir `100`
plafonne cette valeur au nominal de l’émission. Saisir `0` désactive le
plafond. Le plafond global en contrats s’applique toujours au dimensionnement.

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

Le vega d’une vanille est `(prime(σ + 1 pt) − prime(σ − 1 pt)) / 2`, en euros
par point et par unité de sous-jacent. Le vega de position est `vega unitaire ×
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
ou la surface de scénario et ses paramètres effectivement disponibles. Les taux,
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
exécution spot imputée au gap doit précéder la constatation ciblée.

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
après le début de la fenêtre observée invalide cette fenêtre. La vol cible les 252 derniers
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

Les imports datés et le VSTOXX s’appliquent à leur date exacte. Pour chaque source,
les résultats signalent la volatilité de secours si un arrêté est indisponible,
y compris au strike. Une étude en source marché explicite exige au moins une
observation de cette source sur les arrêtés de l’émission. Les niveaux et leur
provenance sont figés dans l’étude et repris lors d’un rejeu avec ces données.
Les études archivées conservent la source de volatilité de leur requête.
### Dividendes cash du hedge spot

Dans **Marché et valorisation → Dividendes cash du hedge spot**, les nouvelles
études React sélectionnent **Yahoo Finance · automatique**. Le backtest charge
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

Le classement explore les règles saisies et une petite grille delta et
delta-vega. Par défaut, il minimise la moyenne des drawdowns les plus élevés
par émission. On peut sélectionner la moyenne des pertes terminales les plus
élevées. Ces scores sont exprimés en points de base du nominal. Le tableau
affiche aussi le P&L final moyen, les frais moyens, les ordres, refus et tailles
plafonnées.

Une règle respecte le budget moyen de frais et les limites activées. Le
drawdown, la pire perte journalière, le delta net pour +1 % spot et le vega
net pour +1 point de vol sont plafonnés au pire niveau observé par émission.
Zéro désactive une limite. L’option d’exclusion des refus porte sur les ordres
options refusés. Les limites s’appliquent aux arrêtés simulés. Les scénarios
au fixing restent consultables séparément.

Le classement exploratoire apparaît à part de la validation hors
échantillon. La référence de validation est le delta quotidien. Le réglage
n’utilise que les émissions entièrement soldées avant le strike évalué et
exclut les titres réservés. Le régime initial vient de la volatilité réalisée
sur 60 séances ajustées, comparée aux terciles historiques connus avant le
strike. La validation affiche le nombre d’émissions couvertes et de blocs
indépendants par échantillon, titre et régime. L’intervalle de gain
rééchantillonne ensemble les émissions dont les vies se recouvrent. La
conclusion reste indéterminée si l’effectif est insuffisant, si l’intervalle
n’établit pas de réduction du risque, si une contrainte est dépassée ou si la
règle n’a pas pu être sélectionnée pour tout l’échantillon évalué.

La couverture taux par swap ou future, les books à plusieurs lignes simultanées
et la calibration automatique sur des chaînes historiques relèvent des extensions
du pilote.
