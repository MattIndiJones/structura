# Audit du backtest de couverture de Structura React

**3 décembre 2026 — Études → Backtest de couverture.** La revue porte sur le formulaire, le moteur, le journal, les archives, le solveur de couverture et les deux supports de méthodologie. Références de base des checkouts `e4df7db` côté backend et `f653465` côté React. Les constats portent sur les fichiers locaux, y compris les développements présents dans les répertoires de travail.

## Conclusion desk

**Le P&L comptable est cohérent sur les archives contrôlées. La comparaison et la sélection automatique restent à fiabiliser avant d’en tirer une règle de couverture desk.** Le résultat du backtest est conditionnel au chemin historique, à la vol de scénario, à la liquidité modélisée et au décalage d’exécution. Sur SG, le vega moyen en valeur absolue diminue de **79 %** avec la couverture options, tandis que le P&L net se dégrade de **446 450 €** et que le drawdown augmente. La décomposition attribue l’essentiel du coût économique aux mouvements du spot sur les puts, à l’effet spot au-delà du delta linéaire et aux frais. L’effet de la variation de vol de scénario est **positif** sur la poche options.

Les priorités sont de rendre les stratégies et les bandes de marché comparables, de refuser les exécutions sans prix praticable et d’évaluer le risque de décrochage avant d’optimiser le P&L terminal. La note Markdown et l’onglet React décrivent l’essentiel des conventions de calcul. Des précisions importantes manquent sur la disponibilité du journal, les données incomplètes, l’arrêté et la portée du rejeu.

## Vérifications réalisées

| Volet | Contrôle | Résultat |
| --- | --- | --- |
| Backend | `backend/tests/test_hedge_studies.py` | **41 tests passés**. Cas ciblés sur émission, rappel, règlement, gaps, calendrier du Pricer, dividendes, Greeks, cache, réconciliation et solveur. |
| React | `HedgeForm.test.tsx`, `HedgeResults.test.tsx`, `charts.test.tsx` | **41 tests passés**. Formulaire, résultats, graphiques et dates, avec les fixtures des suites. |
| Comptabilité | 9 archives consultées en SQLite en lecture seule, dont 8 contenant des stratégies. 38 résultats de stratégie, 23 816 arrêtés et 15 657 ordres spot ou options. | Écart maximal de **3,1 × 10⁻⁹ €** entre le pont et le P&L. Écart maximal de **7,0 × 10⁻¹⁰ €** entre les frais et la somme des ordres. Le dernier arrêté et le cumul quotidien concordent. |
| Comportements hors parcours nominal | Sondes hors ligne sur les fonctions réelles du moteur et sur les données archivées | Clôture manquante, bid à zéro, roll incohérent, choix d’échéance cotée, horizon commun, disponibilité du journal et stabilité des Greeks contrôlés ci-dessous. |

Les tests sont ciblés et les sondes utilisent des bandes contrôlées. Les exécutions réelles et le modèle de liquidité sont hors de portée des relevés disponibles. La revue React repose sur les sources, les tests de composants et la comparaison des paquets locaux. Aucun backtest utilisateur, paramétrage, code applicatif ou service n’a été modifié.

## Constats prioritaires

### P1 · Le comparatif assimile des règles portant le même nom

Le rapprochement utilise l’identifiant d’émission, le strike effectif, l’arrêté et le statut soldé. Pour la stratégie, seul le **nom** est comparé. Les fréquences, les paramètres d’options, le payoff, les frais et l’empreinte marché ne sont pas contrôlés dans cette vue. Un écart affiché peut ainsi cumuler un changement de stratégie avec un changement d’hypothèses. [Comparatif React](../../../structura-react/src/features/studies/hedge/HedgeView.tsx#L33)

**Preuve.** Sur SG, les runs 4 et 5 ont la même émission et le même arrêté. « Delta quotidien » désigne un delta 1 séance sans vega dans le run 4 et un delta 5 séances avec vega 5 séances dans le run 5. Le comparatif peut afficher leur écart **−152 921 €**, soit environ **−1 529 pb**, comme un écart sur une règle commune. Dans le run 5, « Produit seul », « Delta quotidien » et « Delta + vega » partagent les mêmes paramètres et donnent tous **−37 060 €**. Le code courant affiche les cadences et signale les configurations dupliquées. Les études peuvent toujours garder un libellé en contradiction avec leur comportement.

**Critère de correction.** Comparer les règles par leur configuration normalisée et afficher les hypothèses divergentes. Qualifier explicitement les comparaisons entre variantes. Dès le tableau, faire apparaître « Delta 5 · Vega 5 » avec le nom libre.

### P1 · Une clôture manquante déplace les ordres et les cadences

Le moteur contrôle les fixings du produit et de ses options. Hors fixing, la bande de spot est parcourue d’après les dates reçues, sans rapprochement général des séances attendues avec le calendrier. Une séance sans cours disparaît du compteur et la prochaine clôture reçue devient la date possible d’exécution. Une date de strike demandée sans cours peut elle-même être reportée jusqu’à dix jours. La cohérence de la fenêtre de **vol du Pricer** est contrôlée séparément et ne garantit pas la couverture de la bande de **spot négociable**. [Chargement des clôtures](../../backend/app/services/hedge_studies.py#L45) · [Calendrier du rejeu](../../backend/app/core/hedge_backtest.py#L520)

**Preuve.** Dans une sonde delta tous les deux jours, le signal du **4 janvier 2024** exécuté le **5 janvier** devient un signal du **5 janvier** exécuté le **8 janvier** si l’on retire la clôture du 4. Les deux backtests aboutissent et les signaux suivants sont également décalés. Sur l’Euro Stoxx 50 archivé, le run 2 demandé au 2 janvier porte un strike effectif au **3 janvier à 4 448,13**. Le run 3 avec le fixing ajouté porte bien le strike du **2 janvier à 4 512,81**. Le règlement est respectivement arrêté au **8** et au **5 avril 2024**. Les deux cases représentent des émissions et des échéanciers différents.

**Critère de correction.** Pointer les séances manquantes avant calcul et distinguer un jour fermé, une suspension et un trou de données. Soumettre un report imprévu de strike à validation explicite. Quantifier les exécutions décalées et les émissions exclues avant de comparer les stratégies.

### P1 · Le moteur enregistre une vente à zéro sans bid positif

Le choix d’une nouvelle série exige un bid positif au signal. À l’exécution, le moteur contrôle seulement la présence de la cotation. Une cotation `bid = 0, ask = 1` est valide pour l’import. La sonde a exécuté la vente de **5 puts avec multiplicateur 100 à 0 €**, inscrit **250 €** de frais par rapport au mid et ouvert effectivement les cinq contrats courts. La taille négociable au bid ou à l’ask n’entre pas dans la simulation. Les refus par manque de cotation fonctionnent et les jambes d’un ajustement sont traitées ensemble. [Sélection et exécution des options](../../backend/app/core/hedge_backtest.py#L62) · [Contrat de cotation](../../backend/app/core/hedge_study.py#L93)

**Critère de correction.** Contrôler le côté exécuté pour chaque ordre et refuser le panier si un côté vendeur est inexécutable. Tester une vente d’ouverture, un débouclage et un roll quand le bid disparaît après le signal.

### P1 · Le classement optimise le P&L terminal, avec une mesure de risque incomplète

Le solveur compare la queue des **P&L finaux par émission**, sous un budget moyen de frais, face au delta quotidien. Il n’utilise dans son classement ni le drawdown, ni les chocs, ni le vega ou le delta résiduels, ni la gravité des plafonnements et des refus. Les coûts sont calculés sur la vie de l’émission. Un rappel au premier fixing et une émission de plusieurs années peuvent entrer dans le même score. Les rolls tardifs d’une autre règle peuvent également prolonger l’horizon commun d’un cas. [Score, échantillons et validation](../../backend/app/core/hedge_search.py#L61)

La validation chronologique est utile. Elle sépare les titres réservés, utilise uniquement les émissions soldées avant le strike évalué et regroupe les vies qui se recouvrent pour estimer l’incertitude. Une campagne peut néanmoins avoir un classement exploratoire et aucune fenêtre de validation exploitable. Trois blocs indépendants suffisent au calcul de l’intervalle dans certains cas. Un intervalle calculé sur un petit nombre de blocs reste fragile, notamment par régime ou par titre. Les archives consultées ne fournissent aucune validation historique multi-titres du solveur.

**Critère de correction.** Identifier le classement exploratoire et la validation hors échantillon dans le résultat. Afficher les effectifs par titre, régime et blocs indépendants. Inclure des contraintes de risque de desk définies avant le test, par exemple drawdown, perte en scénario spot/vol et temps passé au-delà d’un seuil de Greek. Vérifier la robustesse à la fréquence, au débit d’ordres et au coût.

## Autres constats et limites d’utilisation

| Priorité | Sujet | Constat et résultat attendu |
| --- | --- | --- |
| P2 | Rejeu et version du cache | **Rejouer à l’identique** envoie `reuse_market`. Le worker recharge les bandes qui manquent ou ne couvrent pas la demande et exécute le moteur courant. Le résultat archive une empreinte de bande, sans attestation d’identité complète du moteur ni assertion d’égalité avec le parent. Le hash de cache commun omet notamment `hedge_pricing.py`. Un changement de formules dans ce fichier dépend d’un changement manuel de `PRICING_VERSION` pour invalider les anciens marks. Il faut distinguer « recalculer sur les données d’origine » du rejeu strict, versionner le pricing et l’exécution du BT, et exposer leurs empreintes avec la bande. [Rejeu](../../backend/app/services/hedge_studies.py#L266) · [Clé de cache](../../backend/app/core/hedge_pricing.py#L108) · [Identité numérique](../../backend/app/core/valuation_runs.py#L22) |
| P2 | Horizon dépendant des règles | Chaque émission s’arrête quand **toutes** ses poches sont vidées. La trésorerie d’une stratégie soldée continue à porter jusqu’à la fin commune. Dans la sonde, « Produit seul » s’arrête le **05/04** seul et le **09/04** lorsqu’une autre stratégie a quatre refus de débouclage. Sur un nominal de 10 000 €, son P&L passe de **−223,27 €** à **−223,34 €**, par le seul funding. Afficher les dates individuelles et l’arrêté commun, puis fixer une convention de comparaison indépendante des règles ajoutées. [Arrêt du rejeu](../../backend/app/core/hedge_backtest.py#L787) |
| P2 | Roll et ténor | Le formulaire et l’API permettent **maturité 1 mois, roll à 60 jours**. En synthétique, avec vega tous les 22 jours, la sonde génère **15 ordres** sur une période où le roll à 5 jours en génère **un**, pour des frais de **5,64 €** contre **0,45 €**. En mode cotations, la sélection peut changer d’échéance avant le roll si le gain sur le strike l’emporte. La sonde obtient le **4 avril** pour une cible **2 avril** malgré une série disponible le 2. Contrôler la cohérence du ténor, afficher les échéances cible et obtenue et expliciter la tolérance en mode cotations. [Sélection par distance](../../backend/app/core/hedge_backtest.py#L74) · [Déclenchement du roll](../../backend/app/core/hedge_backtest.py#L347) |
| P2 | Taille et coût du hedge vega | Le dimensionnement tient compte du multiplicateur, des anciennes séries, du vega résiduel, d’un seuil numérique et d’un plafond en nombre brut de contrats. Il peut rester beaucoup de vega ou de delta après la revue. Les contraintes sur la profondeur, les primes brutes et les Greeks sous choc restent absentes. Une position à très faible vega unitaire peut appeler une quantité économiquement disproportionnée. Présenter le vega par lot, le besoin, la quantité théorique et exécutée, le résidu et les frais en regard du volume de primes. Évaluer les séries candidates avec des contraintes de taille et de risque. [Dimensionnement](../../backend/app/core/hedge_backtest.py#L287) |
| P2 | Décalage du delta et risques de franchissement | La cible spot utilise le delta du produit et des options au signal. La correction après exécution est calculée à partir du book effectivement détenu, puis exécutée à la clôture suivante. Le mécanisme est cohérent avec la convention connue d’avance et laisse du risque entre les clôtures. Le gap décale le seuil du **signal** et conserve le payoff contractuel. Le test au fixing compare des points très proches du seuil, à positions figées. Il manque un stress indépendant du fixing sur un choc spot/vol simultané, avec exécution différée et écartement des spreads. [Signal et repli](../../backend/app/core/hedge_backtest.py#L400) · [Stress au fixing](../../backend/app/core/hedge_backtest.py#L455) |
| P2 | Journaux des campagnes | Jusqu’à quatre émissions demandées, le BT enregistre les détails quotidiens de toutes les émissions réussies. Au-delà, et en mode solveur, le premier cas réussi est le seul à recevoir le journal complet. Dans une campagne de cinq émissions, la sonde a produit **7 lignes pour le premier cas, zéro pour les quatre autres**, malgré l’activation du P&L quotidien. L’interface doit rendre cette politique explicite et permettre de calculer en détail un cas sélectionné avec les hypothèses et le snapshot de la campagne. [Périmètre du détail](../../backend/app/services/hedge_studies.py#L174) · [Sélecteur des émissions](../../../structura-react/src/features/studies/hedge/HedgeResults.tsx#L310) |
| P2 | Base de valorisation et frais | La vol 252 séances est **réalisée**, utilisable comme niveau de scénario. Les vanilles synthétiques utilisent ce scénario et des spreads paramétrés. En cotations, les mids peuvent être observés tandis que les Greeks restent au modèle. Black-Scholes sur forward utilise des taux déterministes même lorsque le produit MC est sous Hull–White. Les courbes de taux et funding sont fixes au fil du rejeu et il n’existe pas de couverture instrumentée du DV01. Le rendement de dividende du scénario alimente le forward et la série Yahoo alimente les flux de stock, avec paiement estimé au détachement. Ces conventions créent des écarts de base et limitent l’interprétation du P&L. [Vanilles et courbes](../../backend/app/core/hedge_pricing.py#L333) · [Cash et emprunt](../../backend/app/core/hedge_backtest.py#L139) |
| P3 | Prévision de durée | L’écran estime un intervalle avant lancement. Le calcul partage les marks et les chocs, prépare la vol du Pricer et intègre une progression par émission et arrêté. La durée dépend aussi du nombre de séries accumulées, des rolls, des chocs et du cache effectivement réutilisable. La latence multi-titres sous charge reste à mesurer. Instrumenter séparément les temps données, produit, vanilles et journal pour calibrer la fourchette sur les runs réels. [Estimation React](../../../structura-react/src/features/studies/hedge/HedgeLaunchEstimate.tsx) · [Suivi du calcul](../../backend/app/services/hedge_studies.py#L149) |

## Lecture des deux études de référence

### Athéna Euro Stoxx 50 · fixing du 2 janvier 2024

P&L desk cumulé jusqu’au **5 avril 2024**, archive 3, nominal **1 000 000 €**.

| Stratégie | P&L net | Frais | Drawdown |
| --- | ---: | ---: | ---: |
| Produit seul | −22 327 € | 0 € | 30 905 € |
| Delta quotidien | −4 067 € | 471 € | 12 144 € |
| Delta hebdomadaire | −1 034 € | 137 € | 9 588 € |
| Delta + vega | +4 628 € | 1 783 € | 3 485 € |

Le MtM du produit à la fin est nul après règlement. Le P&L net **−22 327 €** du produit seul cumule **4 431 €** de marge, **−34 431 €** de variation du produit et de flux et **+7 673 €** de financement net. La valeur de marché à une date et le cumul du P&L répondent à deux questions différentes. Le résultat delta + vega sur ce chemin illustre une baisse du drawdown avec les hypothèses de l’époque.

### Athéna Société Générale · du 2 janvier 2020 au 5 janvier 2023

Archive 9, nominal **1 000 000 €**, vol réalisée du Pricer, options synthétiques, demi-spread **2 % de la prime** et plafond **100 000 contrats**, avec multiplicateur synthétique 1. Le contrôle delta après exécution est activé. Les deux stratégies ci-dessous ont la même marge et le même P&L produit. Leurs rendements dépendent du même chemin de marché.

| Contribution sur toute la période | Delta quotidien | Delta quotidien + vega tous les 5 jours | Écart du combiné |
| --- | ---: | ---: | ---: |
| Marge | +30 000 € | +30 000 € | 0 € |
| Variation et flux du produit | −61 038 € | −61 038 € | 0 € |
| Hedge spot, dividendes inclus | +63 693 € | +423 485 € | +359 791 € |
| Hedge options brut | 0 € | −692 215 € | −692 215 € |
| Frais | −11 300 € | −154 967 € | −143 667 € |
| Financement net | +19 934 € | +49 575 € | +29 641 € |
| **P&L net desk** | **+41 289 €** | **−405 161 €** | **−446 450 €** |
| Drawdown maximum | 213 574 € | 448 043 € | +234 470 € |
| Vega net moyen en valeur absolue | 3 057 €/pt | 635 €/pt | −79 % |

L’attribution des puts du combiné donne **−491 076 €** d’effet delta linéaire, **−1 011 902 €** de reste dû au spot, **+793 768 €** de theta et **+16 995 €** d’effet vol. Le reste spot inclut les effets non linéaires et les interactions du schéma de revalorisation. Les **343 ordres options** correspondent à **6,98 M€** de primes brutes cumulées et à **139 557 €** de frais options. Les tailles ont été plafonnées à **40** reprises. Le montant de primes additionne tous les achats et ventes en valeur absolue sur la vie du produit.

Le **6 mars 2020** au soir, le combiné portait environ **+19 056 actions de delta net** malgré un vega net de **+96 €/pt**. À la clôture suivante, le **9 mars**, le spot est passé de **21,40 € à 17,62 €**. Le combiné a marqué **−133 955 €** sur la séance, contre **+17 234 €** pour le delta quotidien. Cela matérialise le risque d’une cible delta calculée à une clôture avec des ordres pour la suivante. L’archive suffit à mettre en évidence ce risque et à vérifier la comptabilité. Elle ne contient pas les cotations nécessaires pour confronter la prime et le coût théoriques à une exécution réelle.

### Stabilité des Greeks Monte Carlo sur SG

Sonde hors ligne au **6 mars 2020** sur le contrat et la bande du run 9. Les différences finies utilisent un choc spot de ±0,5 % et un choc vol de ±1 point. Le gamma ci-dessous est présenté comme dans l’interface, en euros pour la composante quadratique d’un mouvement spot de 1 %. [Calcul des Greeks](../../backend/app/core/hedge_pricing.py#L318) · [Unité du gamma](../../backend/app/core/hedge_backtest.py#L755)

| Trajectoires · pas par an | MtM produit desk | Delta produit | Vega produit | Gamma produit à 1 % |
| --- | ---: | ---: | ---: | ---: |
| 2 048 · 104, réglage archivé | −724 519 € | −28 846 actions | +4 640 €/pt | +1 566 € |
| 8 192 · 104 | −721 355 € | −31 612 actions | +4 469 €/pt | −518 € |
| 8 192 · 208 | −720 588 € | −31 748 actions | +4 503 €/pt | −1 476 € |
| 32 768 · 208 | −722 130 € | −30 523 actions | +4 525 €/pt | +112 € |

Le signe du gamma change selon la précision et la cible delta bouge de près de **2 900 actions** entre ces réglages. L’intervalle de confiance affiché au lancement porte sur le prix. Il ne valide pas les Greeks ni les ordres. Avant d’utiliser le gamma pour calibrer un gap ou conclure sur une cadence, contrôler plusieurs tailles de choc et plusieurs graines, avec un test spécifique au voisinage des barrières. Vérifier ensuite si le classement tient avec des Greeks numériquement stables.

## Vérification de la note méthodologique

Le document [Backtest de couverture](../projects/studies/BACKTEST_COUVERTURE.md) et l’onglet [Méthodologie React](../../../structura-react/src/features/studies/hedge/HedgeMethodology.tsx) sont à jour sur le cœur du workflow. Ils couvrent l’émission, le calcul du P&L desk, la vol du Pricer, le fallback, les dividendes, le générateur de combinaisons, le hedge delta des options, le roll, les gaps et l’ordre de l’attribution quotidienne.

| Sujet | État de la documentation | Mise à jour nécessaire |
| --- | --- | --- |
| Données et exécution | Sources et convention signal → clôture suivante décrites. | Expliquer la différence entre les séances du calendrier et les séances reçues, les reports de strike, les contrôles au bid/ask et les hypothèses de liquidité. |
| Expositions et durées | Le vega est décrit comme un choc de niveau et le roll est détaillé. | Donner les unités exactes, le multiplicateur, la stabilité des Greeks de barrière, le choc Heston sur la vol initiale **et** long terme, la tolérance de ténor en mode cotations et le comportement si la maturité est déjà dans la fenêtre de roll. |
| Frais, taux et dividendes | Les deux textes séparent cours, rendement de dividende, flux cash et courbes fixes. | Ajouter l’exemple chiffré du demi-spread appliqué à chaque ordre, la différence de base entre taux du produit MC et taux des vanilles BS, et le portage jusqu’au dernier débouclage commun. |
| Rejeu et comparaison | Le libellé « à l’identique » promet davantage que le mécanisme de reprise de données et de marks compatibles. | Définir les conditions d’un rejeu strict, les cas où le marché est rechargé ou le moteur a changé, et les critères de comparabilité des études. |
| Journaux et solveur | Les textes mentionnent les émissions détaillées et le critère de queue. | Écrire le plafond de quatre émissions, le cas unique détaillé en campagne et au solveur, la distinction entre **queue terminale** et **drawdown**, et la signification d’un score sans validation suffisante. |

**Écart de version local.** Le marqueur du lanceur désigne `react-b1ee5e144a903364`. Le dernier paquet préparé déclaré dans le cache est `react-fa46c755896dbb6b`. La trace des Greeks par ordre `risk_at_execution` apparaît dans le bundle React et le backend du second paquet. Elle est absente dans les fichiers équivalents du premier. La méthodologie source récente décrit donc un détail qui dépend du paquet ouvert et de la génération du journal archivé.

## Ordre de traitement proposé

1. **Rendre les études comparables.** Normaliser l’identifiant des règles, matérialiser les hypothèses différentes, contrôler le calendrier du spot et distinguer strike demandé, strike effectif et clôture de la dernière poche. Recette sur les archives SX5E 2/3, SG 4/5 et la sonde de séance manquante.
2. **Sécuriser le hedge options et son contexte.** Gérer les deux côtés de cotation, les rolls incohérents et les séries à faible vega. Afficher la quantité visée, le résidu, la prime brute et les frais associés. Ajouter un scénario spot–vol avec et sans exécution décalée, à frais faibles, centraux puis stressés. Garder les mêmes fixings et les mêmes modèles pour comparer les stratégies.
3. **Sécuriser le rejeu et le diagnostic.** Enregistrer les empreintes des données, du pricing et de l’exécution. Rendre l’horizon d’évaluation explicite et pouvoir rouvrir le journal détaillé de n’importe quelle émission. Contrôler la stabilité des Greeks près des barrières et des conclusions à plusieurs précisions de calcul.
4. **Valider le solveur sur des objectifs de desk.** Commencer par un échantillon chronologique comportant plusieurs vies non superposées, plusieurs sous-jacents et des épisodes de stress. Valider sur des titres et fenêtres réservés. Faire porter le classement sur le risque retenu, en affichant séparément le coût, le risque résiduel, le résultat terminal et l’incertitude.
5. **Aligner les deux notes et la version ouverte.** Dater la méthodologie avec le moteur, préciser la disponibilité des champs dans les anciennes études et vérifier les résultats dans le paquet React distribué après chaque modification de convention.
