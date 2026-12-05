<template>
  <main class="hedge-workspace">
    <header class="hedge-page-head">
      <div>
        <RouterLink class="hedge-back" :to="{ path: '/', query: { category: 'studies' } }">← Études</RouterLink>
        <h1>Backtest de couverture</h1>
        <p>Valorisez l’émission, rejouez les couvertures et comparez leur P&amp;L net.</p>
      </div>
      <button v-if="!demo.enabled" type="button" class="hedge-secondary" :disabled="submitting" @click="newStudy">Nouvelle étude</button>
    </header>

    <p v-if="demo.enabled" class="hedge-panel" role="status">Données de couverture masquées en mode Démo.</p>
    <div v-else class="hedge-layout">
      <aside class="hedge-panel hedge-history" aria-labelledby="hedge-history-title">
        <header><h2 id="hedge-history-title">Études sauvegardées</h2><p>{{ runs.length }} étude(s)</p></header>
        <p v-if="!runs.length" class="hedge-caption">Les calculs lancés apparaîtront ici.</p>
        <button v-for="run in runs" :key="run.id" type="button" class="hedge-history-item"
          :aria-current="current?.id === run.id ? 'true' : null" @click="open(run.id)">
          <strong>{{ run.label }}</strong>
          <span>{{ statusLabel(run.status) }} · {{ localTime(run.created_at) }}</span>
        </button>
      </aside>

      <div class="hedge-main">
        <p v-if="error" class="hedge-error" role="alert">{{ error }}</p>
        <section v-if="current" class="hedge-runbar" :class="{ 'hedge-run-active': active }" aria-live="polite">
          <div><strong>{{ statusLabel(current.status) }}</strong><span v-if="current.status !== 'completed'"> · {{ current.progress }}</span></div>
          <button v-if="active" type="button" class="hedge-secondary" :disabled="stopping" @click="cancel">Annuler le calcul</button>
          <template v-else>
            <button type="button" class="hedge-secondary" @click="resume">Dupliquer et modifier</button>
            <button v-if="current.request && current.status === 'completed'" type="button" class="hedge-secondary" :disabled="submitting" @click="replay">Rejouer à l’identique</button>
          </template>
        </section>

        <form v-if="editing" ref="studyForm" class="hedge-form" @submit.prevent="launch('backtest')">
          <section class="hedge-panel">
            <header class="hedge-panel-head">
              <div><h2>Émission</h2><p v-if="parentId">Variante de l’étude nº {{ parentId }}</p></div>
              <button type="button" class="hedge-secondary" :disabled="submitting || active" @click="launch('launch')">Calculer le prix de lancement</button>
            </header>
            <div class="hedge-fields">
              <label class="hedge-wide">Nom de l’étude<input v-model.trim="form.label" class="hedge-input" maxlength="100" required></label>
              <label>Ajouter un sous-jacent EUR
                <select v-model="symbolToAdd" class="hedge-input" @change="addSymbol">
                  <option value="">Choisir dans le catalogue</option>
                  <option v-for="item in catalogue" :key="item.ticker" :value="item.ticker">{{ item.label }} · {{ item.ticker }}</option>
                </select>
              </label>
              <div class="hedge-field">
                <span>Sous-jacents retenus</span>
                <div class="hedge-chips">
                  <button v-for="ticker in form.tickers" :key="ticker" type="button" class="hedge-chip" :aria-label="'Retirer ' + ticker" @click="form.tickers = form.tickers.filter(item => item !== ticker)">{{ ticker }} <span aria-hidden="true">×</span></button>
                  <span v-if="!form.tickers.length" class="hedge-caption">Aucun sous-jacent</span>
                </div>
              </div>
              <label>Première date de départ<input v-model="form.firstDate" class="hedge-input" type="date" :max="yesterday" required></label>
              <label>Date d’arrêté<input v-model="form.endDate" class="hedge-input" type="date" :max="yesterday" required></label>
              <label>Nombre de dates de départ<input v-model.number="form.launchCount" class="hedge-input" type="number" min="1" max="36" required></label>
              <label v-if="form.launchCount > 1">Espacement en mois<input v-model.number="form.launchGap" class="hedge-input" type="number" min="1" max="36" required></label>
              <label v-if="form.launchCount > 1 || form.tickers.length > 1" class="hedge-inline" title="Rejoue aussi les émissions ensemble : une couverture par sous-jacent sur le delta et le vega nets, P&amp;L, VaR et drawdown du book, chocs de fin de mois. Backtest uniquement."><input v-model="form.book" type="checkbox"> Book netté des émissions</label>
              <label>Produit<select v-model="form.terms.family" class="hedge-input"><option value="autocall_athena">Athena européen</option><option value="phoenix">Phoenix</option><option value="phoenix_memoire">Phoenix mémoire</option></select></label>
              <label>Nominal (€)<input v-model.number="form.terms.nominal" class="hedge-input" type="number" min="1" required></label>
              <label>Durée (mois)<input v-model.number="form.terms.months" class="hedge-input" type="number" min="3" max="60" required></label>
              <label>Observation<select v-model.number="form.terms.observation_months" class="hedge-input"><option :value="1">Mensuelle</option><option :value="3">Trimestrielle</option><option :value="6">Semestrielle</option><option :value="12">Annuelle</option></select></label>
              <label>Coupon par période (%)<input v-model.number="form.terms.coupon" class="hedge-input" type="number" min="0" max="100" step="any" required></label>
              <label>Niveau de rappel (% du strike)<input v-model.number="form.terms.autocall" class="hedge-input" type="number" min=".01" max="300" step="any" required></label>
              <label>Barrière de protection (% du strike)<input v-model.number="form.terms.protection" class="hedge-input" type="number" min=".01" max="100" step="any" required></label>
              <label v-if="form.terms.family !== 'autocall_athena'">Barrière de coupon (%)<input v-model.number="form.terms.coupon_barrier" class="hedge-input" type="number" min=".01" max="300" step="any" required></label>
              <label>Délai de paiement (jours ouvrés)<input v-model.number="form.terms.settlement_days" class="hedge-input" type="number" min="0" max="15" required></label>
              <label>Économie d’émission<select v-model="form.priceMode" class="hedge-input"><option value="client_price">Prix client</option><option value="target_margin">Marge cible</option></select></label>
              <label>{{ form.priceMode === 'client_price' ? 'Prix client (% du nominal)' : 'Marge cible (% du nominal)' }}<input v-model.number="form.terms[form.priceMode]" class="hedge-input" type="number" :min="form.priceMode === 'client_price' ? '.01' : '0'" max="300" step="any" required></label>
              <label>Distribution (% du nominal)<input v-model.number="form.terms.distribution_fee" class="hedge-input" type="number" min="0" max="100" step="any" required></label>
            </div>
          </section>

          <section class="hedge-panel">
            <header class="hedge-panel-head"><div><h2>Marché et valorisation</h2><p>Hypothèses de pricing appliquées à chaque arrêté historique.</p></div></header>
            <div class="hedge-fields">
              <label>Modèle de volatilité<select v-model="form.market.model" class="hedge-input"><option value="constant">GBM · Vol constante</option><option value="heston">Heston · Paramètres saisis</option><option value="localvol">Dupire · Surface SSVI</option></select></label>
              <label>{{ form.market.model === 'heston' ? 'Vol initiale Heston' : 'Vol ATM' }} (%)<input v-model.number="form.market.volatility" class="hedge-input" type="number" min="2" max="150" step="any" required></label>
              <label>Moteur des vanilles<select v-model="form.vanilla_engine" class="hedge-input"><option value="bs">Black-Scholes sur forward</option><option value="mc">Monte Carlo</option></select></label>
              <label>Exécution des options<select v-model="form.option_execution" class="hedge-input"><option value="synthetic">Synthétique avec frais</option><option value="quotes">Bid/ask historique importé</option></select></label>
              <label>Exécution du hedge initial et du débouclage<select v-model="form.fixing_execution" class="hedge-input"><option :value="true">Dans la clôture du fixing</option><option :value="false">À la séance suivante</option></select></label>
              <label>Taux<select v-model="form.rates_source" class="hedge-input"><option value="ecb">Courbe AAA BCE datée · €STR</option><option value="manual">Taux saisi</option></select></label>
              <label v-if="form.rates_source === 'manual'">Taux plat (%)<input v-model.number="form.market.rate" class="hedge-input" type="number" min="-20" max="50" step="any" required></label>
              <label>Funding de la note<select v-model="form.funding_convention" class="hedge-input"><option value="ftp">FTP · €STR + spread émetteur sur le passif</option><option value="ois">€STR seul sur le cash</option></select></label>
              <label>Rendement du dividende<select v-model="form.dividend_yield_source" class="hedge-input"><option value="trailing">Glissant 12 mois daté (Yahoo)</option><option value="manual">Saisi</option></select></label>
              <label v-if="form.dividend_yield_source === 'manual'">Dividendes encaissés par le hedge<select v-model="form.cash_dividend_source" class="hedge-input"><option value="yahoo">Détachements Yahoo et import</option><option value="manual">Import seul</option></select></label>
              <label>Couverture des indices<select v-model="form.index_hedge" class="hedge-input"><option value="synthetic_future">Future synthétique (q de pricing)</option><option value="spot">Comptant et détachements</option></select></label>
              <label>{{ form.dividend_yield_source === 'trailing' ? 'Dividende des indices (%)' : 'Dividende initial (%)' }}<input v-model.number="form.market.dividend" class="hedge-input" type="number" min="0" max="25" step="any" required></label>
              <label>Décroissance du dividende (% par an)<input v-model.number="form.market.dividend_decay" class="hedge-input" type="number" min="0" max="100" step="any" required></label>
              <label>Spread émetteur (pb)<input v-model.number="form.market.issuer_spread" class="hedge-input" type="number" min="0" step="any" required></label>
            </div>
            <details class="hedge-details" :open="form.market.model !== 'constant' || form.option_execution === 'quotes' || undefined">
              <summary>Courbes, données et paramètres avancés</summary>
              <div class="hedge-fields">
                <template v-if="form.market.model === 'heston'">
                  <label>Vol long terme (%)<input v-model.number="form.market.heston_long_vol" class="hedge-input" type="number" min="2" max="150" step="any" required></label>
                  <label>Vol de vol<input v-model.number="form.market.heston_xi" class="hedge-input" type="number" min="0" max="2" step="any" required></label>
                  <label>Retour à la moyenne κ<input v-model.number="form.market.heston_kappa" class="hedge-input" type="number" min=".001" max="10" step="any" required></label>
                  <label>Corrélation spot / variance<input v-model.number="form.market.heston_rho" class="hedge-input" type="number" min="-.99" max=".99" step="any" required></label>
                </template>
                <template v-if="form.market.model === 'localvol'">
                  <label>Asymétrie SSVI ρ<input v-model.number="form.market.smile_rho" class="hedge-input" type="number" min="-.99" max=".99" step="any" required></label>
                  <label>Intensité SSVI η<input v-model.number="form.market.smile_eta" class="hedge-input" type="number" min="0" max="2" step="any" required></label>
                </template>
                <label v-for="ticker in form.tickers" :key="'q-' + ticker">Dividende de {{ ticker }} (%)
                  <input v-model.number="form.tickerDividends[ticker]" class="hedge-input" type="number" min="0" max="25" step="any" placeholder="Hypothèse générale">
                </label>
                <label v-if="form.rates_source === 'manual'">Courbe de taux (année, %) <input v-model="form.rateCurve" class="hedge-input" placeholder="[[1, 2.5], [5, 3.0]]"></label>
                <label>Courbe funding (année, pb) <input v-model="form.fundingCurve" class="hedge-input" placeholder="[[1, 60], [5, 90]]"></label>
                <label>Vol des taux Hull–White (%)<input v-model.number="form.market.rate_volatility" class="hedge-input" type="number" min="0" max="20" step="any" required></label>
                <label>Retour à la moyenne des taux<input v-model.number="form.market.rate_mean_reversion" class="hedge-input" type="number" min=".001" max="5" step="any" required></label>
                <label v-if="form.market.rate_volatility">Corrélation spot / taux<input v-model.number="form.market.rate_spot_correlation" class="hedge-input" type="number" min="-.99" max=".99" step="any" required></label>
                <label>Spread de trésorerie débitrice (pb)<input v-model.number="form.market.cash_spread" class="hedge-input" type="number" min="0" step="any" required></label>
                <label>Coût d’emprunt des titres (pb)<input v-model.number="form.market.borrow_rate" class="hedge-input" type="number" min="0" step="any" required></label>
                <label>Paires Monte Carlo<input v-model.number="form.paths" class="hedge-input" type="number" min="1024" max="32768" required></label>
                <label>Pas de diffusion par an<select v-model.number="form.grid" class="hedge-input"><option :value="52">52</option><option :value="104">104</option><option :value="208">208</option></select></label>
                <label class="hedge-inline"><input v-model="form.compute_dv01" type="checkbox"> Calculer le DV01</label>
                <label v-if="parentId" class="hedge-inline"><input v-model="form.reuse_market" type="checkbox"> Reprendre les cours figés de l’étude source</label>
                <label v-if="form.option_execution === 'quotes'">Chaîne d’options JSON ({{ form.option_quotes.length }} lignes)
                  <input class="hedge-input" type="file" accept=".json,application/json" @change="importRows($event, 'option_quotes')">
                  <small>ticker, date, expiry, strike, kind (put/call), bid, ask, multiplier.</small>
                </label>
                <label>Dividendes cash JSON ({{ form.cash_dividends.length }} lignes)
                  <input class="hedge-input" type="file" accept=".json,application/json" @change="importRows($event, 'cash_dividends')">
                  <small>ticker, ex_date, payment_date, amount par titre.</small>
                </label>
                <label>Surfaces datées JSON ({{ form.dated_volatility.length }} lignes)
                  <input class="hedge-input" type="file" accept=".json,application/json" @change="importRows($event, 'dated_volatility')">
                  <small>ticker, date, level en décimal. Pour Dupire, atm_nodes et paramètres SSVI facultatifs.</small>
                </label>
              </div>
            </details>
          </section>

          <section class="hedge-panel">
            <header class="hedge-panel-head">
              <div><h2>Règles de couverture</h2><p>Les signaux utilisent la clôture. Les ordres visent la séance suivante.</p></div>
              <button type="button" class="hedge-secondary" :disabled="form.rules.length >= 10" @click="addRule">Ajouter une règle</button>
            </header>
            <div class="hedge-rule-list">
              <details v-for="(rule, index) in form.rules" :key="index" class="hedge-rule">
                <summary><strong>{{ rule.name || 'Règle sans nom' }}</strong><span>{{ rule.delta_days ? 'Delta · ' + rule.delta_days + ' séance(s)' : 'Delta inactif' }} · {{ rule.vega_days ? 'Vega · ' + rule.vega_days + ' séance(s)' : 'Vega inactif' }}</span></summary>
                <div class="hedge-fields">
                  <label>Nom<input v-model.trim="rule.name" class="hedge-input" maxlength="80" required></label>
                  <label>Fréquence delta (0 pour désactiver)<input v-model.number="rule.delta_days" class="hedge-input" type="number" min="0" max="60" required></label>
                  <label>Seuil delta (pb du nominal pour 1 % spot)<input v-model.number="rule.delta_band_bp" class="hedge-input" type="number" min="0" step="any" required></label>
                  <label>Fréquence vega (0 pour désactiver)<input v-model.number="rule.vega_days" class="hedge-input" type="number" min="0" max="60" required></label>
                  <template v-if="rule.vega_days">
                    <label>Seuil vega (pb du nominal par point)<input v-model.number="rule.vega_band_bp" class="hedge-input" type="number" min="0" step="any" required></label>
                    <label>Vanille<select v-model="rule.option_kind" class="hedge-input"><option value="put">Put</option><option value="call">Call</option></select></label>
                    <label>Strike cible (% du forward)<input v-model.number="rule.option_moneyness" class="hedge-input" type="number" min="40" max="160" step="any" required></label>
                    <label>Maturité cible (mois)<input v-model.number="rule.option_months" class="hedge-input" type="number" min="1" max="24" required></label>
                    <label>Roll avant échéance (jours)<input v-model.number="rule.roll_days" class="hedge-input" type="number" min="1" max="60" required></label>
                  </template>
                </div>
                <button type="button" class="hedge-text-button hedge-loss" :disabled="form.rules.length <= 1" @click="form.rules.splice(index, 1)">Retirer la règle</button>
              </details>
            </div>
            <details class="hedge-details">
              <summary>Frais, lots et limites</summary>
              <div class="hedge-fields">
                <label>Demi-spread spot (pb)<input v-model.number="form.costs.spot_half_spread_bp" class="hedge-input" type="number" min="0" step="any" required></label>
                <label>Demi-spread option synthétique (% prime)<input v-model.number="form.costs.option_half_spread_pct" class="hedge-input" type="number" min="0" max="50" step="any" required></label>
                <label>Slippage option additionnel (% prime)<input v-model.number="form.costs.option_slippage_pct" class="hedge-input" type="number" min="0" max="50" step="any" required></label>
                <label>Frais par ordre (€)<input v-model.number="form.costs.order_fee" class="hedge-input" type="number" min="0" step="any" required></label>
                <label>Taille du lot spot<input v-model.number="form.costs.spot_lot" class="hedge-input" type="number" min=".001" step="any" required></label>
                <label>Multiplicateur option synthétique<input v-model.number="form.costs.synthetic_option_multiplier" class="hedge-input" type="number" min=".001" step="any" required></label>
                <label>Position option maximum (contrats)<input v-model.number="form.costs.max_option_contracts" class="hedge-input" type="number" min="1" max="1000000" required></label>
              </div>
            </details>
            <details class="hedge-details">
              <summary>Paramètres du solveur</summary>
              <div class="hedge-fields">
                <label>Budget moyen (pb du nominal)<input v-model.number="form.search.budget_bp" class="hedge-input" type="number" min=".01" step="any" required></label>
                <label>Part des pires émissions (%)<input v-model.number="form.search.tail_fraction" class="hedge-input" type="number" min="1" max="50" step="any" required></label>
                <label>Émissions closes minimum pour le réglage<input v-model.number="form.search.train_min" class="hedge-input" type="number" min="3" max="24" required></label>
                <fieldset><legend>Sous-jacents réservés à la validation</legend><label v-for="ticker in form.tickers" :key="ticker" class="hedge-inline"><input v-model="form.search.holdout_tickers" type="checkbox" :value="ticker">{{ ticker }}</label></fieldset>
              </div>
            </details>
            <footer class="hedge-actions">
              <button type="button" class="hedge-secondary" :disabled="submitting || active" @click="launch('solve')">Lancer le solveur</button>
              <button type="submit" class="hedge-primary" :disabled="submitting || active">Lancer le backtest</button>
            </footer>
          </section>
        </form>

        <HedgeStudyResults v-if="current?.result" :key="current.id" :run="current" />
        <section v-if="current?.result?.cases.some(item => item.strategies.length)" class="hedge-panel">
          <header class="hedge-panel-head"><div><h2>Comparer deux calculs</h2><p>Émissions et règles de même nom.</p></div>
            <select v-model="comparisonId" class="hedge-input" aria-label="Étude de comparaison" @change="loadComparison">
              <option value="">Choisir un calcul</option>
              <option v-for="run in runs.filter(item => item.id !== current.id && item.status === 'completed')" :key="run.id" :value="run.id">{{ run.label }} · {{ localTime(run.created_at) }}</option>
            </select>
          </header>
          <p v-if="comparison && !comparisonRows.length" class="hedge-caption">Aucune émission ni règle commune.</p>
          <div v-if="comparisonRows.length" class="hedge-table-scroll"><table class="hedge-table">
            <thead><tr><th>Émission</th><th>Règle</th><th>Écart de P&amp;L (pb)</th><th>Écart de coûts (pb)</th></tr></thead>
            <tbody><tr v-for="row in comparisonRows" :key="row.id + row.name"><td>{{ row.id }}</td><th>{{ row.name }}</th><td>{{ row.pnl.toFixed(2) }}</td><td>{{ row.cost.toFixed(2) }}</td></tr></tbody>
          </table></div>
        </section>
      </div>
    </div>
  </main>
</template>

<script setup>
import { computed, onMounted, onUnmounted, ref } from 'vue'
import HedgeStudyResults from '../components/HedgeStudyResults.vue'
import { useDemoModeStore } from '../stores/demoMode.js'
import { apiErrorMessage, apiFetch } from '../utils/api.js'
import './hedge-study.css'

const endpoint = '/api/hedge-studies'
const demo = useDemoModeStore()
const iso = date => [date.getFullYear(), String(date.getMonth() + 1).padStart(2, '0'), String(date.getDate()).padStart(2, '0')].join('-')
const now = new Date()
const yesterday = iso(new Date(now.getFullYear(), now.getMonth(), now.getDate() - 1))
const optionRule = (name, delta_days, delta_band_bp = 0, vega_days = 0) => ({
  name, delta_days, delta_band_bp, vega_days, vega_band_bp: 1, option_kind: 'put',
  option_moneyness: 90, option_months: 6, roll_days: 15,
})
const defaults = () => ({
  label: 'Étude de couverture', tickers: [], firstDate: iso(new Date(now.getFullYear() - 2, 0, 2)), endDate: yesterday,
  launchCount: 1, launchGap: 6, priceMode: 'client_price', vanilla_engine: 'bs',
  option_execution: 'synthetic', option_quotes: [], cash_dividends: [], dated_volatility: [], compute_dv01: false,
  fixing_execution: true, rates_source: 'ecb', funding_convention: 'ftp', dividend_yield_source: 'trailing',
  cash_dividend_source: 'yahoo', index_hedge: 'synthetic_future', tickerDividends: {}, book: true,
  terms: { family: 'autocall_athena', nominal: 1000000, months: 24, observation_months: 3, coupon: 2,
    autocall: 100, protection: 60, coupon_barrier: 70, settlement_days: 3, client_price: 100, target_margin: 2, distribution_fee: 1 },
  market: { model: 'constant', volatility: 22, rate: 3, dividend: 2, dividend_decay: 0, issuer_spread: 0,
    rate_volatility: 0, rate_mean_reversion: .1, rate_spot_correlation: 0, cash_spread: 0, borrow_rate: 0,
    smile_rho: -.6, smile_eta: .45, heston_long_vol: 24, heston_kappa: 1.5, heston_xi: .35, heston_rho: -.65 },
  rateCurve: '', fundingCurve: '', paths: 2048, grid: 104, seed: 42, reuse_market: true,
  rules: [optionRule('Produit seul', 0), optionRule('Delta quotidien', 1), optionRule('Delta hebdomadaire', 5, 5), optionRule('Delta + vega', 1, 0, 5)],
  costs: { spot_half_spread_bp: 2, option_half_spread_pct: 2, order_fee: 0, option_slippage_pct: 0,
    spot_lot: 1, synthetic_option_multiplier: 1, max_option_contracts: 100000 },
  search: { budget_bp: 100, tail_fraction: 20, train_min: 6, holdout_tickers: [] },
})

const ratesPct = ['volatility', 'rate', 'dividend', 'dividend_decay', 'rate_volatility', 'heston_long_vol']
const ratesBp = ['issuer_spread', 'cash_spread', 'borrow_rate']
const termPct = ['coupon', 'autocall', 'protection', 'coupon_barrier', 'distribution_fee', 'client_price', 'target_margin']
const form = ref(defaults())
const current = ref(null)
const runs = ref([])
const catalogue = ref([])
const editing = ref(true)
const parentId = ref(null)
const symbolToAdd = ref('')
const error = ref('')
const submitting = ref(false)
const stopping = ref(false)
const studyForm = ref()
const comparisonId = ref('')
const comparison = ref(null)
let timer
let openVersion = 0
let storedDates = []
let storedPattern = ''
const active = computed(() => ['queued', 'running'].includes(current.value?.status))
const comparisonRows = computed(() => {
  const past = comparison.value?.result?.cases || []
  return (current.value?.result?.cases || []).flatMap(item => {
    const previous = past.find(other => other.id === item.id && other.end === item.end && other.closed === item.closed)
    if (!previous) return []
    return item.strategies.flatMap(rule => {
      const old = previous.strategies.find(other => other.name === rule.name)
      return old ? [{ id: item.id, name: rule.name, pnl: rule.pnl_bp - old.pnl_bp, cost: rule.cost_bp - old.cost_bp }] : []
    })
  })
})

async function request(path, options) {
  const response = await apiFetch(path, options)
  const data = await response.json().catch(() => null)
  if (!response.ok) throw new Error(apiErrorMessage(data, 'Le calcul n’a pas pu être traité.'))
  return data
}
const statusLabel = status => ({ queued: 'En attente', running: 'En calcul', completed: 'Terminé', cancelled: 'Annulé', interrupted: 'Interrompu', failed: 'Échec' })[status] || status
const localTime = value => new Date(value.endsWith('Z') ? value : value + 'Z').toLocaleString('fr-FR', { dateStyle: 'short', timeStyle: 'short' })
const refreshRuns = async () => { runs.value = await request(endpoint) }
const datePattern = () => [form.value.firstDate, form.value.launchCount, form.value.launchGap].join('/')
function dateList() {
  if (storedDates.length && storedPattern === datePattern()) return storedDates
  const [year, month, day] = form.value.firstDate.split('-').map(Number)
  return Array.from({ length: form.value.launchCount }, (_, index) => {
    const first = new Date(year, month - 1 + index * form.value.launchGap, 1)
    const last = new Date(first.getFullYear(), first.getMonth() + 1, 0).getDate()
    first.setDate(Math.min(last, day))
    return iso(first)
  })
}
function scale(obj, fields, factor) {
  for (const key of fields) if (obj[key] != null) obj[key] *= factor
  return obj
}
function curve(text, factor, label) {
  if (!text.trim()) return []
  const rows = JSON.parse(text)
  if (!Array.isArray(rows) || rows.some(row => !Array.isArray(row) || row.length !== 2 || row.some(value => typeof value !== 'number'))) {
    throw new Error(label + ' · saisir des paires année / niveau.')
  }
  return rows.map(([time, value]) => [time, value * factor])
}
function payload(mode) {
  const src = form.value
  if (!src.tickers.length) throw new Error('Choisissez au moins un sous-jacent.')
  const launches = dateList()
  if (launches.at(-1) > src.endDate) throw new Error('La dernière date de départ dépasse la date d’arrêté.')
  if (mode === 'solve' && launches.length * src.tickers.length <= src.search.train_min) throw new Error('Ajoutez des dates de départ pour dépasser le minimum d’émissions de réglage.')
  const terms = scale({ ...src.terms }, termPct, .01)
  terms[src.priceMode === 'client_price' ? 'target_margin' : 'client_price'] = null
  const market = scale(scale({ ...src.market }, ratesPct, .01), ratesBp, .0001)
  market.yield_curve = src.rates_source === 'ecb' ? [] : curve(src.rateCurve, .01, 'Courbe de taux')
  market.funding_curve = curve(src.fundingCurve, .0001, 'Courbe de funding')
  return {
    label: src.label, tickers: src.tickers, launches, end_date: src.endDate, terms, market, mode,
    costs: src.costs, rules: src.rules.map(rule => scale({ ...rule }, ['option_moneyness'], .01)),
    paths: src.paths, grid: src.grid, seed: src.seed, compute_dv01: src.compute_dv01,
    vanilla_engine: src.vanilla_engine, option_execution: src.option_execution,
    option_quotes: src.option_execution === 'quotes' ? src.option_quotes : [],
    cash_dividends: src.cash_dividends, dated_volatility: src.dated_volatility,
    fixing_execution: src.fixing_execution, rates_source: src.rates_source, funding_convention: src.funding_convention,
    dividend_yield_source: src.dividend_yield_source, index_hedge: src.index_hedge, book: src.book,
    cash_dividend_source: src.dividend_yield_source === 'trailing' ? 'yahoo' : src.cash_dividend_source,
    ticker_dividends: src.tickers.filter(ticker => typeof src.tickerDividends[ticker] === 'number')
      .map(ticker => ({ ticker, dividend: src.tickerDividends[ticker] / 100 })),
    parent_id: parentId.value, reuse_market: src.reuse_market,
    search: { ...src.search, tail_fraction: src.search.tail_fraction / 100,
      holdout_tickers: src.search.holdout_tickers.filter(ticker => src.tickers.includes(ticker)) },
  }
}
function addSymbol() {
  const ticker = symbolToAdd.value
  if (ticker && !form.value.tickers.includes(ticker) && form.value.tickers.length < 6) form.value.tickers.push(ticker)
  symbolToAdd.value = ''
}
function addRule() { form.value.rules.push(optionRule('Règle ' + (form.value.rules.length + 1), 1)) }
async function importRows(event, field) {
  error.value = ''
  try {
    const file = event.target.files[0]
    if (!file) return
    if (file.size > 18 * 1024 * 1024) throw new Error('Le fichier dépasse 18 Mo.')
    const rows = JSON.parse(await file.text())
    if (!Array.isArray(rows)) throw new Error('Le fichier doit contenir un tableau JSON.')
    form.value[field] = rows
  } catch (problem) { error.value = problem.message }
}
function newStudy() {
  clearTimeout(timer)
  openVersion += 1
  current.value = null
  parentId.value = null
  storedDates = []
  editing.value = true
  error.value = ''
  form.value = defaults()
}
async function open(id, keepForm = false) {
  clearTimeout(timer)
  comparisonId.value = ''
  comparison.value = null
  const version = ++openVersion
  error.value = ''
  const refresh = async (initial = false) => {
    try {
      let run = await request(endpoint + '/' + id + (initial ? '' : '?detail=false'))
      if (!initial && !['queued', 'running'].includes(run.status)) run = await request(endpoint + '/' + id)
      if (version !== openVersion) return
      current.value = run
      if (active.value) {
        timer = setTimeout(refresh, 1200)
      } else {
        stopping.value = false
        if (keepForm && run.request?.mode === 'launch') parentId.value = run.id
        await refreshRuns()
      }
    } catch (problem) { if (version === openVersion) { error.value = problem.message; stopping.value = false } }
  }
  editing.value = keepForm
  await refresh(true)
}
async function submit(body, keepForm = false) {
  submitting.value = true
  error.value = ''
  try {
    const run = await request(endpoint, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) })
    runs.value = [run, ...runs.value]
    await open(run.id, keepForm)
  } catch (problem) { error.value = problem.message }
  finally { submitting.value = false }
}
async function launch(mode) {
  if (submitting.value || active.value || !studyForm.value?.reportValidity()) return
  try { await submit(payload(mode), mode === 'launch') }
  catch (problem) { error.value = problem instanceof SyntaxError ? 'Vérifiez le format JSON des courbes.' : problem.message }
}
function resume() {
  if (!current.value?.request) return
  const src = JSON.parse(JSON.stringify(current.value.request))
  const dst = defaults()
  Object.assign(dst, { ...src, label: src.label.slice(0, 89) + ' · variante', firstDate: src.launches[0],
    endDate: src.end_date, launchCount: src.launches.length })
  dst.priceMode = src.terms.client_price === null ? 'target_margin' : 'client_price'
  dst.terms = { ...defaults().terms, ...scale({ ...src.terms }, termPct, 100) }
  dst.terms.client_price ??= 100
  dst.terms.target_margin ??= 2
  dst.market = scale(scale({ ...src.market }, ratesPct, 100), ratesBp, 10000)
  dst.rateCurve = src.market.yield_curve.length ? JSON.stringify(src.market.yield_curve.map(([time, value]) => [time, value * 100])) : ''
  dst.fundingCurve = src.market.funding_curve.length ? JSON.stringify(src.market.funding_curve.map(([time, value]) => [time, value * 10000])) : ''
  dst.rules = src.rules.map(rule => scale({ ...rule }, ['option_moneyness'], 100))
  dst.search = { ...src.search, tail_fraction: src.search.tail_fraction * 100 }
  // A study saved before the desk conventions replays its own: absent fields mean the archived behaviour.
  Object.assign(dst, {
    fixing_execution: src.fixing_execution ?? false, rates_source: src.rates_source ?? 'manual',
    funding_convention: src.funding_convention ?? 'ois', dividend_yield_source: src.dividend_yield_source ?? 'manual',
    cash_dividend_source: src.cash_dividend_source ?? 'manual', index_hedge: src.index_hedge ?? 'spot',
    book: src.book ?? false,
    tickerDividends: Object.fromEntries((src.ticker_dividends || []).map(row => [row.ticker, row.dividend * 100])),
  })
  delete dst.ticker_dividends
  dst.reuse_market = true
  form.value = dst
  storedDates = [...src.launches]
  storedPattern = datePattern()
  parentId.value = current.value.id
  editing.value = true
  window.scrollTo({ top: 0 })
}
function replay() {
  return submit({ ...current.value.request, parent_id: current.value.id, reuse_market: true })
}
async function cancel() {
  stopping.value = true
  try { await request(endpoint + '/' + current.value.id + '/cancel', { method: 'POST' }) }
  catch (problem) { error.value = problem.message; stopping.value = false }
}
async function loadComparison() {
  const id = comparisonId.value
  comparison.value = null
  if (!id) return
  try {
    const run = await request(endpoint + '/' + id)
    if (comparisonId.value === id) comparison.value = run
  } catch (problem) { error.value = problem.message }
}
onMounted(async () => {
  const tasks = await Promise.allSettled([refreshRuns(), request('/api/finance/underlyings')])
  if (tasks[0].status === 'rejected') error.value = tasks[0].reason.message
  if (tasks[1].status === 'fulfilled') {
    const entries = tasks[1].value.flatMap(group => group.items).filter(item => item.ccy === 'EUR')
    catalogue.value = [...new Map(entries.map(item => [item.ticker, item])).values()]
      .sort((left, right) => left.label.localeCompare(right.label, 'fr'))
  } else error.value = tasks[1].reason.message
})
onUnmounted(() => { openVersion += 1; clearTimeout(timer) })
</script>
