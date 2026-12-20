# Dossiers de projet Structura

[Index général de la documentation](../README.md) · [Dossiers de l’interface React](https://github.com/MattIndiJones/structura-react/tree/main/docs)

Les notes de conception, de mise en œuvre et de recette sont regroupées par chantier. Les dates et les états des notes décrivent leur période de rédaction. L’index général donne aussi accès aux audits, aux références, aux reprises de session et aux archives.

| Domaine | Chantiers |
| --- | --- |
| [Pricing](#pricing) | Mark to Future · Product Optimizer · Backtest historique et comparateur · Volatilité, taux, crédit et simulations · PayScript, catalogue et conventions du Pricer |
| [Cycle de vie et valorisation](#cycle-de-vie-et-valorisation) | Booking, événements et fixings · MtM, déclinaisons et explication de la valorisation |
| [Clients et chaîne commerciale](#clients-et-chaîne-commerciale) | Module Clients |
| [Plateforme et opérations](#plateforme-et-opérations) | RFQ réseau · Agents, simulation et atelier · Accès, déploiement et exploitation · Données, architecture et application |
| [Études et backtest de couverture](#études-et-backtest-de-couverture) | Couverture · Études, procédures et recettes |

## Pricing

### Mark to Future

- [Mark to Future — feuille de route et procédure de reprise](ROADMAP_MTF.md)
- [Mark to Future avec scénario isolé à taux plat](pricing/MTF_SCENARIO_TAUX_PLAT_A_ETUDIER.md) — proposition à reprendre plus tard.
- [MTF : paiements différés, créances et deux populations](pricing/MTF_DEFERRED_SETTLEMENT_2026-11-03.md)

### Product Optimizer

- [Product Optimizer V1](pricing/PRODUCT_OPTIMIZER_V1.md)
- [Product Optimizer — marché automatique et recherche complète, 08/10/2026](pricing/PRODUCT_OPTIMIZER_AUTOMATIC_MARKET_SEARCH_2026-10-08.md)
- [Product Optimizer — marché et économie d’émission, 08/10/2026](pricing/PRODUCT_OPTIMIZER_MARKET_ECONOMICS_2026-10-08.md)
- [Optimizer — capital protégé, booster et gear put](pricing/PRODUCT_OPTIMIZER_PARTICIPATION_GEAR_2026-10-08.md)
- [Product Optimizer — payoffs et champs dynamiques, 08/10/2026](pricing/PRODUCT_OPTIMIZER_PAYOFFS_2026-10-08.md)
- [Product Optimizer — validation quantitative du 08/10/2026](pricing/PRODUCT_OPTIMIZER_QUANT_VALIDATION_2026-10-08.md)
- [Optimizer — dossiers de recherche et page de résultats](pricing/PRODUCT_OPTIMIZER_RESEARCH_WORKSPACE_2026-10-08.md)

### Backtest historique et comparateur

- [Backtest historique : début commun et Following explicite](pricing/BACKTEST_HISTORY_FOLLOWING_2026-11-01.md)
- [Calendriers compacts et comparateur Following](pricing/CALENDARS_COMPARATOR_2026-11-01.md)
- [Comparateur : prix indicatif et détail graphique d'une ligne](pricing/COMPARATOR_DETAILS_PRICING_2026-11-01.md)
- [Historique maximal Yahoo et contrôle de tout le référentiel](pricing/YAHOO_MAX_HISTORY_2026-11-03.md)

### Volatilité, taux, crédit et simulations

- [CCR — inventaire de livraison du 28/09/2026](pricing/CCR_FILES_2026-09-28.md)
- [CCR — intégration STRUCTURA](pricing/CCR_IMPLEMENTATION_2026-09-28.md)
- [Jeu de données CCR du compte `test`](pricing/CCR_UAT_TEST_CLIENT_2026-09-29.md)
- [Comparaison d’un autocall Athena 4 ans — 06/10/2026](pricing/COMPARAISON_AUTOCALL_4ANS_MODELES_2026-10-06.md)
- [Autocall 4 ans : smile actions baissier renforcé — 06/10/2026](pricing/COMPARAISON_AUTOCALL_SMILE_ACTIONS_2026-10-06.md)
- [Paniers en vol stochastique : variances corrélées comme les spots — 07/12/2026](pricing/CORRELATION_VOLS_PANIER_2026-12-07.md)
- [LSV résiduel : STM et SG–STM — 05/11/2026](pricing/LSV_RESIDUAL_2026-11-05.md)
- [Rechargement du marché : séances de bourse](pricing/MARKET_RELOAD_SESSIONS_2026-11-03.md)
- [Sous-jacents quanto et compo — 26/11/2026](pricing/QUANTO_COMPO_2026-11-26.md)
- [Produits de taux et de crédit — plan d’implémentation](pricing/RATES_CREDIT_IMPLEMENTATION_PLAN.md)
- [Projet futur — SA-CCR pour dérivés OTC et portefeuille mixte](pricing/SA_CCR_PORTEFEUILLE_MIXTE_ROADMAP_2026-09-29.md)
- [Grille de diffusion du Pricer et du MtM — 05/11/2026](pricing/SIMULATION_GRID_2026-11-05.md)
- [URGENT — reprendre le smile actions et les ailes basses](pricing/SMILE_ACTIONS_URGENT_2026-10-08.md)
- [Smiles par classe d’actif et éditeur de surface — 07/10/2026](pricing/VOL_SURFACE_EDITOR_2026-10-07.md)

### PayScript, catalogue et conventions du Pricer

- [API de recherche · indices Athena SX5E](pricing/ATHENA_INDICES_RESEARCH_API.md)
- [Constatations sur période — note de conception](pricing/CONSTATATIONS_PERIODE_DESIGN.md)
- [Découpage d'engine.py — 18/11/2026](pricing/DECOUPAGE_ENGINE_2026-11-18.md)
- [Découpage du store du Pricer — 18/11/2026](pricing/DECOUPAGE_STORE_PRICING_2026-11-18.md)
- [Éditeur PayScript et Economics — note de travail](pricing/EDITEUR_ECONOMICS_DESIGN.md)
- [KID : méthode de Catégorie 3 — 18/11/2026](pricing/KID_CATEGORIE_3_2026-11-18.md)
- [Modèles de produits, éditeur et maturité — note de travail](pricing/MODELES_PRODUITS_DESIGN.md)
- [PARAM à valeurs multiples, une par observation — IMPLÉMENTÉ](pricing/PAYSCRIPT_PARAM_PAR_OBSERVATION.md)
- [Éditeur unique et exemples PayScript préremplis — 07/10/2026](pricing/PAYSCRIPT_PRESETS_EDITOR_2026-10-07.md)
- [PayScript — Basket / StartDate : implémentation du 06/10/2026](pricing/PAYSCRIPT_STARTDATE_IMPLEMENTATION_2026-10-06.md)
- [PayScript — UNDERLYING, StartDate et paramètres Economics](pricing/PAYSCRIPT_STARTDATE_UNDERLYING_DESIGN_2026-10-06.md)
- [Authentification des appels du pricer — 24/09/2026](pricing/PRICING_AUTHENTIFICATION_2026-09-24.md)
- [Ligne de crédit par contrepartie — cadrage, sans implémentation](pricing/RFQ_CREDIT_LINE_DESIGN_2026-09-24.md)
- [Scripting assisté par IA — plan d'action](pricing/SCRIPTING_IA_DESIGN.md)


## Cycle de vie et valorisation

### Booking, événements et fixings

- [Cycle de vie des deals — booking, valorisation quotidienne, alertes barrières](lifecycle/DEAL_LIFECYCLE_2026-07.md)
- [Rapport de mise en œuvre — sécurisation RFQ → pricing → booking → lifecycle](lifecycle/IMPLEMENTATION_RFQ_BOOKING_LIFECYCLE_PHASE_0_1_2026-07-31.md)
- [Rapport d’implémentation — phase 2 RFQ → pricing → booking → lifecycle](lifecycle/IMPLEMENTATION_RFQ_BOOKING_LIFECYCLE_PHASE_2_2026-07-31.md)
- [Rapport d’implémentation — Lot 1 fixing et lifecycle](lifecycle/RAPPORT_IMPLEMENTATION_LOT_1_FIXING_LIFECYCLE_HORS_AMC_2026-07-31.md)
- [Spécification de remédiation — Vague 1 lifecycle](lifecycle/SPECIFICATION_REMEDIATION_VAGUE_1_LIFECYCLE_HORS_AMC_2026-07-31.md)

### MtM, déclinaisons et explication de la valorisation

- [Booking : MtM quotidien et progression du calcul — 17/09/2026](lifecycle/BOOKING_MTM_QUOTIDIEN_2026-09-17.md)
- [Déclinaisons — trois points ouverts](lifecycle/DECLINAISONS_POINTS_OUVERTS.md)
- [Explication de valo (P&L explain entre deux dates) — design (2026-07-19)](lifecycle/EXPLICATION_VALO_DESIGN.md)
- [MtM résiduel d'un deal actif — design (2026-07-19)](lifecycle/MTM_RESIDUEL_DESIGN.md)
- [Note de valorisation client (PDF) — design (2026-07-19)](lifecycle/NOTE_VALO_DESIGN.md)
- [Valo Explain — 17 septembre 2026](lifecycle/VALO_EXPLAIN_2026-09-17.md)


## Clients et chaîne commerciale

### Module Clients

- [Clients — Lot 0 : doctrine métier et référentiel](clients/CLIENTS_LOT_0_DOCTRINE_METIER.md)
- [Clients — Lot 1 : contexte Client optionnel dans la chaîne Produit → RFQ → Deal](clients/CLIENTS_LOT_1_CHAINE_COMMERCIALE.md)
- [Clients — Lot 2 : habitudes de trading explicables et multi-périmètres](clients/CLIENTS_LOT_2_HABITUDES_TRADING.md)
- [Clients — Lot 3 : intégration au Life Cycle](clients/CLIENTS_LOT_3_INTEGRATION_LIFECYCLE.md)


## Plateforme et opérations

### RFQ réseau

- [Flux RFQ entre entités Structura — chantier différé](platform/INTER_ENTITY_RFQ_BACKLOG_2026-10-08.md)
- [RFQ — navigation séparée entre demandeur et répondant](platform/RFQ_NAVIGATION_2026-10-13.md)
- [Plan de réalisation du réseau RFQ Structura](platform/RFQ_NETWORK_ACTION_PLAN_2026-10-12.md)
- [Lot 0 RFQ — prototype et raccordement aux objets existants](platform/RFQ_NETWORK_LOT_0_IMPLEMENTATION_2026-10-12.md)
- [Spécification fonctionnelle du lot 0 du réseau RFQ Structura](platform/RFQ_NETWORK_LOT_0_SPECIFICATION_2026-10-12.md)
- [Lot 1 RFQ — propriété et accès par desk, premier incrément](platform/RFQ_NETWORK_LOT_1_IMPLEMENTATION_2026-10-12.md)
- [Propriété et habilitations du lot 1 RFQ](platform/RFQ_NETWORK_LOT_1_SPECIFICATION_2026-10-12.md)
- [Lot 2 RFQ — relations reconnues et destinataires autorisés](platform/RFQ_NETWORK_LOT_2_IMPLEMENTATION_2026-10-12.md)
- [RFQ réseau — lot 3 : demande figée et envoi persistant](platform/RFQ_NETWORK_LOT_3_IMPLEMENTATION_2026-10-12.md)
- [RFQ réseau — lot 4 : prise en charge et pricing bancaire privé](platform/RFQ_NETWORK_LOT_4_IMPLEMENTATION_2026-10-12.md)
- [RFQ réseau — lot 5 : validation et publication bancaire](platform/RFQ_NETWORK_LOT_5_IMPLEMENTATION_2026-10-12.md)
- [RFQ réseau — lot 6 : échanges entre installations](platform/RFQ_NETWORK_LOT_6_IMPLEMENTATION_2026-10-12.md)
- [RFQ réseau — lot 7 : confirmation et booking local unique](platform/RFQ_NETWORK_LOT_7_IMPLEMENTATION_2026-10-12.md)
- [RFQ réseau — lot 8 : recette et ouverture progressive](platform/RFQ_NETWORK_LOT_8_ACCEPTANCE_2026-10-13.md)
- [RFQ réseau — exploitation et reprise du pilote](platform/RFQ_NETWORK_OPERATIONS_2026-10-12.md)

### Agents, simulation et atelier

- [Bilan de la campagne réelle arrêtée le 12 octobre 2026](platform/AGENT_SIMULATION_BILAN_2026-10-12.md)
- [Consultation des installations après arrêt d'une campagne](platform/AGENT_SIMULATION_CONSULTATION_2026-10-12.md)
- [Simulation entre agents — pilotage des campagnes](platform/AGENT_SIMULATION_PILOT_2026-10-12.md)
- [Simulation entre agents — tests restants et reprise RFQ](platform/AGENT_SIMULATION_TESTS_RESTANTS_2026-10-12.md)
- [Campagnes agents — environnement hybride et RFQ natives](platform/AGENT_WORKSHOP_NATIVE_RFQ_2026-10-13.md)
- [Plan de simulation du desk pour tester et améliorer Structura](platform/DESK_SIMULATION_ACTION_PLAN_2026-10-08.md)
- [Socle IA commun — 17 septembre 2026](platform/IA_COMMUNE_2026-09-17.md)
- [Plan d'action — agents IA utilisateurs de plusieurs Structura](platform/MULTI_STRUCTURA_AGENT_ACTION_PLAN_2026-10-08.md)
- [Recette par utilisateurs IA — livraison et preuves](platform/MULTI_STRUCTURA_AGENT_IMPLEMENTATION_2026-10-09.md)
- [Paramétrage des campagnes de diagnostic — 14 octobre 2026](platform/WORKSHOP_DIAGNOSTIC_CONFIGURATION_2026-10-14.md)

### Accès, déploiement et exploitation

- [Administration de l'organisation cliente — proposition fonctionnelle](platform/CLIENT_ADMIN_DESIGN_2026-09-24.md)
- [Déploiement on-premise chez les clients — notes de discussion](platform/DEPLOIEMENT_ONPREM.md)
- [SaaS hybride — remise à zéro et accès commun](platform/HYBRID_SAAS_ACCESS_2026-10-13.md)
- [Socle SaaS hybride — installations et initialisation](platform/HYBRID_SAAS_FOUNDATION_2026-10-13.md)
- [Organisations, admission des utilisateurs et droits d'accès](platform/ORGANIZATION_ACCESS_DESIGN_2026-09-24.md)
- [Publier Structura par un tunnel Cloudflare — 07/12/2026](platform/PUBLICATION_CLOUDFLARE_2026-12-07.md)
- [Protections web, sessions, secrets, audit et dépendances](platform/SECURITE_P1_8_2026-11-19.md)
- [Lanceur et retour de Structura Admin complet](platform/STRUCTURA_LAUNCHER_2026-10-13.md)

### Données, architecture et application

- [Contrats de réponse et client généré](platform/API_TYPEE_P1_11_2026-11-19.md)
- [Diagnostic d'une installation : journaux, erreurs absorbées, santé](platform/DIAGNOSTIC_P1_9_2026-11-19.md)
- [Écran d'erreur, vues découpées et parcours de bout en bout](platform/ECRANS_P1_10_2026-11-19.md)
- [Integration FRED dans STRUCTURA](platform/FRED_INTEGRATION_ROADMAP.md)
- [Accueil — 4 catégories + drill-down (design 2026-07-19)](platform/HOME_REDESIGN_DESIGN.md)
- [Isolation des tests et intégrité référentielle sans exemption](platform/ISOLATION_TESTS_2026-11-19.md)
- [Migrations numérotées et version du schéma](platform/MIGRATIONS_P1_7_2026-11-19.md)
- [Plan d’implémentation de l’objet Product dans Structura](platform/PLAN_IMPLEMENTATION_OBJET_PRODUCT.md)
- [Pricing interactif en file : délai et annulation](platform/PRICING_INTERACTIF_P1_4_2026-11-19.md)
- [Sources gratuites de taux et de donnees options pour STRUCTURA](platform/SOURCES_DONNEES_TAUX_OPTIONS.md)
- [Structura — atlas fonctionnel et comptes au 13/10/2026](platform/STRUCTURA_APPLICATION_OVERVIEW_2026-10-13.md)


## Études et backtest de couverture

Sur ce poste, le dossier `studies/` contient aussi trois feuilles de route locales, déjà signalées dans l’index général : qualité des décisions, empreinte du gérant et talent ou hasard.

### Couverture

- [Backtest de couverture](studies/BACKTEST_COUVERTURE.md)

### Études, procédures et recettes

- [Recette Studies exécutée dans l’application — 22 septembre 2026](studies/COMPTE_RENDU_RECETTE_UI_2026-09-22.md)
- [Corrections de recette Studies — 22 septembre 2026](studies/CORRECTIONS_RECETTE_2026-09-22.md)
- [Fonds 2A — souscriptions et rachats](studies/FONDS_2A_PROCEDURE.md)
- [Fonds fictif long only — données et référence indépendantes](studies/INDEPENDENT_LONG_ONLY_DATASET_2026-09-21.md)
- [Présentation partenariat TP Advisory Services](studies/PRESENTATION_MERCREDI_CONTENU_2026-09-23.md)
- [Recette utilisateur Studies — Long only 2020–2025](studies/RECETTE_LONG_ONLY_2026-09-22.md)
- [Studies — pitch de partenariat pour un cabinet de consulting](studies/STUDIES_CONSULTING_PITCH_2026-09-20.md)
- [Studies 2.2 — dividendes, créances et réinvestissement](studies/STUDIES_DIVIDENDS_2026-09-21.md)
- [Studies 2.4 — fiabilisation des fonctions existantes](studies/STUDIES_EXISTING_FIXES_2026-09-21.md)
- [Studies — jeu de référence étendu A à K](studies/STUDIES_EXTENDED_REFERENCE_2026-09-21.md)
- [Studies — organisation de l’interface](studies/STUDIES_INTERFACE_2026-09-21.md)
- [Studies 2.3 — VAG, Brinson et ratio FX](studies/STUDIES_METHODOLOGY_2026-09-21.md)
- [Studies — processus, corrections et recette](studies/STUDIES_PROCESS_ET_CORRECTIONS_2026-09-20.md)
- [Studies 2.1 — rapprochement et conventions de frais](studies/STUDIES_RECONCILIATION_AND_FEES_2026-09-21.md)
- [Tester tous les blocs avec un seul dossier](studies/STUDIES_SETUP_COMPLET_2026-09-21.md)
- [Study Comparison Engine — Feuille de Route](studies/STUDY_COMPARISON_ENGINE.md)
