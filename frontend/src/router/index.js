import { createRouter, createWebHashHistory } from 'vue-router'
import { useAuthStore } from '../stores/auth'

const routes = [
  { path: '/account/security', component: () => import('../views/AccountSecurityView.vue'), meta: { title: 'Sécurité du compte' } },
  { path: '/platform', component: () => import('../views/PlatformView.vue'), meta: { requiresPlatformAdmin: true, fixedViewport: true, title: 'Administration centrale' } },
  { path: '/consultation', component: () => import('../views/ConsultationView.vue'), meta: { public: true, title: 'Ouverture en consultation' } },
  { path: '/agent-workshop', component: () => import('../views/AgentWorkshopView.vue'), meta: { requiresTechnicalAdmin: true, fixedViewport: true, title: 'Simulation entre agents' } },
  { path: '/admin/agent-workshop', component: () => import('../views/AgentWorkshopView.vue'), meta: { requiresTechnicalAdmin: true, fixedViewport: true, title: 'Simulation entre agents' } },
  { path: '/trading', component: () => import('../views/TradingView.vue'), meta: { title: 'Relations et exécutions', fixedViewport: true } },
  {
    path: '/structuring',
    component: () => import('../views/StructuringView.vue'),
    meta: { title: 'Structuring Intelligence' },
  },
  {
    path: '/structuring/optimizer',
    component: () => import('../views/ProductOptimizerView.vue'),
    meta: { title: 'Product Optimizer', fixedViewport: true },
  },
  {
    path: '/structuring/researches',
    component: () => import('../views/OptimizerResearchListView.vue'),
    meta: { title: 'Recherches & pricings', fixedViewport: true },
  },
  {
    path: '/structuring/researches/:researchId',
    component: () => import('../views/OptimizerResultsView.vue'),
    meta: { title: 'Résultats de recherche', fixedViewport: true },
  },
  {
    path: '/login',
    component: () => import('../views/LoginView.vue'),
    meta: { public: true, fixedViewport: true },
  },
  {
    path: '/',
    component: () => import('../views/HomeView.vue'),
    meta: { title: 'Accueil' },
  },
  {
    path: '/scripts',
    component: () => import('../views/ScriptsView.vue'),
    meta: { title: 'Mes Scripts' },
  },
  {
    path: '/pricer',
    component: () => import('../views/PricerView.vue'),
    meta: { title: 'Pricer', fixedViewport: true },
  },
  {
    path: '/pricer/:id',
    component: () => import('../views/PricerView.vue'),
    meta: { title: 'Pricer', fixedViewport: true },
  },
  {
    // Une déclinaison s'ouvre par SON identifiant, pas par celui de son
    // parent : la barre de variantes retrouve l'origine toute seule, et un
    // lien partagé désigne sans ambiguïté ce qu'on voulait montrer.
    path: '/pricer/v/:variantId',
    component: () => import('../views/PricerView.vue'),
    meta: { title: 'Pricer', fixedViewport: true },
  },
  {
    path: '/products/:productId/pricer',
    component: () => import('../views/PricerView.vue'),
    meta: { title: 'Produit — Pricer', fixedViewport: true },
  },
  {
    path: '/products',
    component: () => import('../views/ProductsView.vue'),
    meta: { title: 'Mes Produits' },
  },
  {
    // A generic product, an underlying count, a tenor: the Pricer opens filled
    // (?modele=…). No extra input screen.
    path: '/product-models',
    component: () => import('../views/ProductModelsView.vue'),
    meta: { title: 'Modèles de produits' },
  },
  {
    path: '/documentation',
    component: () => import('../views/DocumentationView.vue'),
    meta: { title: 'Documentation' },
  },
  {
    path: '/rfq/:rfqId/booking',
    component: () => import('../views/RfqBookingView.vue'),
    meta: { title: 'Revue du booking RFQ', requiresBooking: true },
  },
  {
    path: '/booking',
    component: () => import('../views/BookingView.vue'),
    meta: { title: 'Booking — produits bookés', fixedViewport: true },
  },
  {
    path: '/valo-explain',
    component: () => import('../views/ValoExplainView.vue'),
    meta: { title: 'Valo Explain — notes de valorisation' },
  },
  {
    path: '/booking/:dealId/valuations',
    component: () => import('../views/DealValuationsView.vue'),
    meta: { title: 'Historique des MtM' },
  },
  {
    path: '/fonds/:fundId(\\d+)?',
    component: () => import('../views/InterfaceReactView.vue'),
    meta: { title: 'Fonds', public: true },
  },
  {
    path: '/pricing/equity/spot',
    component: () => import('../views/InterfaceReactView.vue'),
    meta: { title: 'Actions au comptant', public: true },
  },
  {
    path: '/risk',
    component: () => import('../views/RiskManagementView.vue'),
    meta: { title: 'Risk Management' },
  },
  {
    path: '/risk/ccr',
    component: () => import('../views/CcrView.vue'),
    meta: { title: 'Risque de contrepartie — CCR', fixedViewport: true },
  },
  {
    path: '/reinvest',
    component: () => import('../views/ReinvestView.vue'),
    meta: { title: 'Réinvestissement' },
  },
  {
    path: '/amc',
    component: () => import('../views/AmcView.vue'),
    meta: { title: 'Analyse AMC' },
  },
  {
    path: '/etudes/couverture',
    component: () => import('../views/HedgeStudyView.vue'),
    meta: { title: 'Backtest de couverture', requiresPricing: true },
  },
  {
    path: '/fifo',
    component: () => import('../views/FifoView.vue'),
    meta: { title: "Carnet d'ordres — FIFO" },
  },
  // ── Module Clients ────────────────────────────────────────────────
  // Chaque section est une ROUTE, pas un onglet local. Trois conséquences,
  // toutes voulues : le retour du navigateur ramène à la section précédente
  // et non hors du module, une section se partage par son lien, et revenir
  // d'une fiche retrouve l'onglet d'où l'on venait.
  //
  // La fiche client vit sous `/clients/fiche/:id` et non `/clients/:id` :
  // sinon `/clients/contacts` serait capturé comme une fiche d'identifiant
  // « contacts ». Un segment explicite vaut mieux qu'un ordre de déclaration
  // qu'on finit toujours par casser.
  // `/clients` n'est PAS une page : le menu du module est la grille de
  // l'accueil, catégorie Clients. Deux écrans qui font le même choix divergent
  // au premier sous-module ajouté — celui qu'on n'ajoute qu'à un seul des deux.
  {
    path: '/clients',
    redirect: { path: '/', query: { category: 'clients' } },
  },
  {
    path: '/clients/fiche/:id/:section?',
    component: () => import('../views/ClientDetailView.vue'),
    meta: { title: 'Client' },
  },
  {
    path: '/clients/contacts/:id(\\d+)',
    component: () => import('../views/PersonDetailView.vue'),
    meta: { title: 'Contact' },
  },
  {
    path: '/clients/opportunites/:id(\\d+)',
    component: () => import('../views/OpportunityDetailView.vue'),
    meta: { title: 'Opportunité' },
  },
  {
    path: '/clients/:section(apercu|liste|contacts|opportunites|signaux|analytics|import)',
    component: () => import('../views/ClientsView.vue'),
    meta: { title: 'Clients' },
  },
  {
    path: '/rfq',
    component: () => import('../views/RfqView.vue'),
    meta: { title: 'RFQ Fournisseurs', fixedViewport: true },
  },
  {
    path: '/rfq/recues',
    component: () => import('../views/RfqInboxView.vue'),
    meta: { title: 'RFQ reçues', fixedViewport: true },
  },
  {
    path: '/rfq/analyse',
    component: () => import('../views/RfqAnalysisView.vue'),
    meta: { title: 'Analyse Contreparties', fixedViewport: true },
  },
  {
    path: '/rfq/prototype-reseau',
    component: () => import('../views/RfqNetworkPrototypeView.vue'),
    meta: { title: 'RFQ réseau — prototype du lot 0', fixedViewport: true },
  },
  {
    path: '/admin',
    component: () => import('../views/AdminView.vue'),
    meta: { requiresAdmin: true, title: 'Administration' },
  },
  {
    path: '/admin/rfq-relations',
    component: () => import('../views/AdminRfqRelationsView.vue'),
    meta: { requiresAdmin: true, title: 'Relations RFQ', fixedViewport: true },
  },
  {
    path: '/admin/rfq-providers',
    component: () => import('../views/AdminRfqProvidersView.vue'),
    meta: { requiresAdmin: true, title: 'Fournisseurs RFQ' },
  },
  {
    path: '/admin/counterparties',
    component: () => import('../views/AdminCounterpartiesView.vue'),
    meta: { requiresAdmin: true, title: 'Contreparties deals' },
  },
  {
    path: '/admin/browse/:table?',
    component: () => import('../views/AdminBrowseView.vue'),
    meta: { requiresTechnicalAdmin: true, title: "Données de l'application" },
  },
  {
    path: '/admin/users',
    component: () => import('../views/AdminUsersView.vue'),
    meta: { requiresAdmin: true, title: 'Utilisateurs' },
  },
  {
    path: '/admin/entities',
    component: () => import('../views/AdminEntitiesView.vue'),
    meta: { requiresAdmin: true, title: 'Entités' },
  },
  {
    path: '/admin/underlyings',
    component: () => import('../views/AdminUnderlyingsView.vue'),
    meta: { requiresAdmin: true, title: 'Sous-jacents' },
  },
  {
    path: '/admin/market-data',
    component: () => import('../views/AdminMarketDataView.vue'),
    meta: { requiresAdmin: true, title: 'Données de marché' },
  },
  {
    path: '/admin/compute',
    component: () => import('../views/AdminComputeView.vue'),
    meta: { requiresAdmin: true, title: 'Files de calcul' },
  },
  {
    path: '/admin/uat-generator',
    component: () => import('../views/AdminUatGeneratorView.vue'),
    meta: { requiresAdmin: true, title: 'Générateur UAT' },
  },
  {
    path: '/:pathMatch(.*)*',
    redirect: '/',
  },
]

const router = createRouter({
  history: createWebHashHistory(),
  routes,
})

router.beforeEach(async (to) => {
  const auth = useAuthStore()
  if (to.meta.public) return true
  if (!auth.isAuthenticated) return '/login'
  if (auth.user?.password_change_required && to.path !== '/account/security') return '/account/security'
  // Restore user profile if missing (e.g. page refresh)
  if (!auth.user) await auth.fetchMe()
  if (!auth.isAuthenticated) return '/login'
  if (auth.user?.password_change_required && to.path !== '/account/security') return '/account/security'
  if (auth.isPlatformAdmin && !['/platform', '/admin', '/agent-workshop', '/admin/agent-workshop', '/account/security'].includes(to.path)) return '/platform'
  if (auth.isPlatformAdmin && to.path === '/admin') return '/platform'
  if (to.meta.requiresPlatformAdmin && !auth.isPlatformAdmin) return '/'
  if ((to.meta.requiresPricing || to.path.includes('pricer') || to.path.startsWith('/structuring/')) && !auth.canPrice) return '/'
  if (to.meta.requiresBooking && !auth.canBook) return '/'
  if (to.meta.requiresAdmin && !auth.canAdministerOrganization) return '/'
  if (to.meta.requiresTechnicalAdmin && !(to.path.includes('agent-workshop') ? auth.canManageSimulation : auth.isAdmin)) return '/'

  // Une déclinaison modifiée et non enregistrée se perd dès qu'on quitte
  // l'écran. La barre de déclinaisons prévenait pour SES propres boutons, donc
  // pour un seul chemin sur cinq : le retour navigateur, le lien « ← Retour »,
  // le menu du haut et les liens du tableau comparatif emportaient tout en
  // silence. Le garde de route les couvre tous d'un coup, parce qu'il est le
  // seul endroit que toute navigation traverse.
  //
  // Aller d'une déclinaison à une autre est exclu : la barre pose déjà la
  // question, et la poser deux fois apprend à cliquer sans lire.
  if (!String(to.path).startsWith('/pricer')) {
    const { usePricingStore } = await import('../stores/pricing.js')
    const store = usePricingStore()
    if (store.variantDirty) {
      const { confirmer } = await import('../composables/useConfirm.js')
      const partir = await confirmer({
        titre: 'Quitter sans enregistrer ?',
        message: 'La déclinaison ouverte porte des modifications qui ne sont pas '
               + 'encore écrites. Elles seront perdues.',
        confirmer: 'Quitter sans enregistrer', danger: true,
      })
      if (!partir) return false
      // Il vient d'abandonner ces modifications. Garder la déclinaison en
      // mémoire les lui ferait redemander à CHAQUE navigation suivante, alors
      // qu'il n'est déjà plus sur l'écran — c'est exactement ce qui rend un
      // avertissement insupportable, puis ignoré.
      store.relacherVariante()
    }
  }
  return true
})

export default router
