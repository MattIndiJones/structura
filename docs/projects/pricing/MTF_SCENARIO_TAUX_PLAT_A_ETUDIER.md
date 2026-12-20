# Mark to Future avec scénario isolé à taux plat

**Statut — proposition à reprendre plus tard.** Le périmètre et la qualification seront arbitrés à la reprise.

## Constat

Quand le Pricer utilise une courbe de taux du deal, le Mark to Future refuse le lancement. Le message remonte dans la barre du Pricer, loin de l’action « Lancer ». Le moteur MTF attend un taux plat pour la simulation extérieure, la revalorisation intérieure et l’actualisation. Le prix initial sur courbe et l’éventail à taux plat correspondent à deux hypothèses distinctes.

## Parcours proposé

1. Afficher l’état de compatibilité dans la carte Mark to Future, près de « Lancer ». Quand une courbe est active, indiquer le blocage et proposer « Préparer un scénario MTF à taux plat ».
2. Saisir ou confirmer le taux plat dans la carte. Afficher le taux et sa provenance avant le lancement. Reprendre le produit, sa version, sa date de valorisation et le modèle admissible sélectionné dans l’onglet. Garder les dates de marque visibles et placer les nombres de simulations extérieure et intérieure ainsi que la graine dans les réglages avancés.
3. Calculer le prix de référence P₀ et l’éventail dans ce scénario isolé, au même taux plat et sur une grille cohérente. En comparaison A/B, chaque modèle utilise son propre P₀ sous le même scénario de taux. Le détail d’une trajectoire rejoue les paramètres de l’éventail qui l’a produite.
4. Afficher le taux, la date et le prix de référence avec les résultats. Le prix, la courbe et les paramètres de la session principale restent ceux du Pricer. Les autres incompatibilités MTF, comme une courbe de dividendes ou le monitoring continu, restent visibles et sont traitées selon les contrôles du moteur.

## Recette à préparer

- Avec une courbe active, la carte explique le blocage dès l’ouverture. Elle demande une hypothèse explicite de taux plat avant de lancer le scénario.
- Le prix de référence du scénario coïncide avec un calcul de contrôle effectué sous les mêmes hypothèses, à paramètres Monte Carlo et grille identiques. L’éventail et le détail reprennent cette hypothèse.
- Le prix et les paramètres de la session principale sont identiques avant et après le calcul, y compris si le scénario échoue ou est annulé.
- En mode A/B, chaque éventail et son détail affichent leur modèle, leur prix de référence et le taux retenu. Un changement d’entrée invalide le résultat du scénario concerné.

Le support natif de la courbe du deal en MTF reste un chantier distinct. Il nécessitera de traiter la dérive au fil du temps, les courbes résiduelles à chaque date de marque et l’actualisation des flux sur une même convention, puis de réconcilier l’éventail avec le prix de référence.

## Sources de reprise

- [Garde de compatibilité du moteur Mark to Future](../../../backend/app/core/payscript/mark_to_future.py)
- [Paiements différés, état du deal et comparaison des modèles](MTF_DEFERRED_SETTLEMENT_2026-11-03.md)
- [Audit MTF historique du 03/08/2026](../../audits/AUDIT_MTF_2026-08-03.md)
