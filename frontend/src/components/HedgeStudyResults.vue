<template>
  <div v-if="activeCase" class="hedge-results">
    <section class="hedge-panel" aria-labelledby="hedge-results-title">
      <header class="hedge-panel-head">
        <div>
          <h2 id="hedge-results-title">Résultats de l’étude</h2>
          <p>{{ run.label }} · {{ modelLabel }} · {{ request.vanilla_engine === 'bs' ? 'Vanilles Black-Scholes' : 'Vanilles Monte Carlo' }}</p>
        </div>
        <select v-if="cases.length > 1" v-model="caseId" class="hedge-input" aria-label="Émission affichée">
          <option v-for="item in cases" :key="item.id" :value="item.id">{{ item.ticker }} · {{ day(item.issue.strike_date) }}</option>
        </select>
      </header>
      <div class="hedge-kpis">
        <div><small>Valeur desk</small><strong>{{ price(issue.desk_price) }}</strong><span>IC 95 % {{ issue.ic95.map(price).join(' – ') }}</span></div>
        <div><small>Prix client</small><strong>{{ price(issue.client_price) }}</strong><span>Frais de distribution {{ euro(issue.distribution) }}</span></div>
        <div><small>Marge à l’émission</small><strong :class="signed(issue.margin)">{{ euro(issue.margin) }}</strong><span>{{ bp(issue.margin * 10000 / request.terms.nominal) }} du nominal</span></div>
        <div><small>{{ launchOnly ? 'Date de strike' : 'Arrêté de l’émission' }}</small><strong>{{ day(launchOnly ? issue.strike_date : activeCase.end) }}</strong><span>{{ launchOnly ? 'Cours initial ' + number(issue.spot) : activeCase.closed ? 'Portefeuille soldé' : 'Portefeuille encore ouvert' }}</span></div>
      </div>
      <div class="hedge-caption">
        Strike {{ day(issue.strike_date) }} · maturité contractuelle {{ day(issue.maturity) }} ·
        paiement final prévu {{ day(issue.payment_date) }}.
        Vol de lancement {{ issue.vol_source === 'dated' ? 'issue de l’import daté' : 'issue du scénario saisi' }}.
        {{ result.option_execution === 'quotes' ? 'Ordres d’options sur bid/ask importés.' : 'Primes et exécutions d’options synthétiques.' }}
        {{ result.cache.reused }} valeurs reprises · {{ result.cache.computed }} nouveaux calculs.
      </div>
      <p class="hedge-caption">Conventions · {{ conventionText }}</p>
      <p v-if="!launchOnly && !request.cash_dividends.length && request.cash_dividend_source !== 'yahoo'" class="hedge-notice">Dividendes cash du hedge spot non importés. Les hypothèses de dividende alimentent le pricing.</p>
      <details v-if="result.exclusions.length" class="hedge-notice">
        <summary>{{ result.exclusions.length }} émission(s) écartée(s)</summary>
        <ul><li v-for="excluded in result.exclusions" :key="excluded.ticker + excluded.launch">{{ excluded.ticker }} · {{ day(excluded.launch) }} · {{ excluded.reason }}</li></ul>
      </details>
    </section>

    <section v-if="book" class="hedge-panel" aria-labelledby="hedge-book-title">
      <header class="hedge-panel-head"><div><h2 id="hedge-book-title">Book netté des émissions</h2>
        <p v-if="!book.error">{{ book.issuances.length }} émissions sur {{ book.underlyings.join(', ') }} · marge cumulée {{ euro(book.strategies[0]?.margin) }}</p></div></header>
      <p v-if="book.error" class="hedge-notice" role="alert">Le book n’a pas pu être rejoué : {{ book.error }} Les émissions restent disponibles.</p>
      <template v-else>
        <div class="hedge-table-scroll">
          <table class="hedge-table" aria-label="Book netté et émissions isolées">
            <thead><tr><th>Règle</th><th>P&amp;L du book</th><th>Émissions isolées</th><th>Écart book − isolés</th><th>Frais book / isolés</th><th>Ordres spot</th><th>Ordres options</th><th>Drawdown</th><th>VaR 99 % 1 j</th><th>ES 97,5 %</th><th>Pire choc mensuel</th></tr></thead>
            <tbody>
              <tr v-for="item in book.strategies" :key="item.name">
                <th scope="row">{{ item.name }}</th>
                <td :class="signed(item.pnl)">{{ euro(item.pnl) }}</td>
                <td>{{ euro(item.isolated?.pnl) }}</td>
                <td :class="item.isolated ? signed(item.pnl - item.isolated.pnl) : ''">{{ item.isolated ? euro(item.pnl - item.isolated.pnl) : '—' }}</td>
                <td>{{ euro(item.cost) }} / {{ euro(item.isolated?.cost) }}</td>
                <td>{{ item.spot_orders }} / {{ item.isolated?.spot_orders ?? '—' }}</td>
                <td>{{ item.option_orders }} / {{ item.isolated?.option_orders ?? '—' }}</td>
                <td>{{ euro(item.drawdown) }}</td><td>{{ euro(item.var99) }}</td><td>{{ euro(item.es975) }}</td>
                <td :class="signed(worstStress(item.name)?.value)">{{ worstStress(item.name) ? euro(worstStress(item.name).value) + ' · ' + worstStress(item.name).label + ' au ' + day(worstStress(item.name).date) : '—' }}</td>
              </tr>
            </tbody>
          </table>
        </div>
        <p class="hedge-caption">Une couverture par sous-jacent et par règle, sur le delta et le vega nets des émissions vivantes ; les bandes, budgets et limites de la règle s’appliquent au nominal vivant. Le P&amp;L isolé additionne les émissions rejouées seules. L’écart mêle le netting des ordres et des frais, le calendrier des revues (compté depuis la première émission dans le book, depuis chaque strike en isolé), la trésorerie, que le book garde jusqu’au dernier règlement, et le plafond en contrats, qui borne la poche du book alors que chaque émission isolée a le sien. Drawdown, VaR historique et ES portent sur le P&amp;L de marché des séances, hors marges d’émission. Chaque fin de mois, toutes les émissions vivantes sont revalorisées sous six chocs (spot −30, −20, −10, +10 %, vol ±5 pts), couverture comprise.</p>
        <p v-if="book.strategies.some(item => item.capped_orders)" class="hedge-notice">Plafond en contrats atteint · {{ book.strategies.filter(item => item.capped_orders).map(item => item.name + ' : ' + item.capped_orders + ' ordre(s)').join(' · ') }}.</p>
      </template>
    </section>

    <section v-if="activeCase.strategies.length" class="hedge-panel">
      <header class="hedge-panel-head"><div><h2>Comparatif des couvertures</h2><p>{{ activeCase.ticker }} · Fixing initial {{ number(issue.spot) }}</p></div></header>
      <div class="hedge-table-scroll">
        <table class="hedge-table">
          <thead><tr><th>Règle</th><th>P&amp;L net</th><th>Coûts</th><th>Pire journée</th><th>Drawdown</th><th>Turnover</th><th>Rééquilibrages</th><th>Ordres spot / options</th></tr></thead>
          <tbody>
            <tr v-for="strategy in activeCase.strategies" :key="strategy.name" :class="{ 'hedge-selected': strategy.name === strategyName }">
              <th scope="row"><button type="button" class="hedge-text-button" @click="strategyName = strategy.name">{{ strategy.name }}</button></th>
              <td :class="signed(strategy.pnl)">{{ euro(strategy.pnl) }}</td>
              <td>{{ euro(strategy.cost) }}</td><td>{{ euro(strategy.worst_day) }}</td><td>{{ euro(strategy.drawdown) }}</td>
              <td>{{ euro(strategy.turnover) }}</td><td>{{ strategy.rebalances }}</td><td>{{ strategy.spot_orders }} / {{ strategy.option_orders }}</td>
            </tr>
          </tbody>
        </table>
      </div>
      <p v-if="selectedStrategy?.rejected || selectedStrategy?.model_marks || selectedStrategy?.capped_orders || selectedStrategy?.skipped_signals" class="hedge-notice">
        {{ selectedStrategy.rejected }} ordre(s) refusé(s) · {{ selectedStrategy.skipped_signals }} signal(aux) sans option admissible · {{ selectedStrategy.model_marks }} valorisation(s) au modèle faute de quote · {{ selectedStrategy.capped_orders }} taille(s) plafonnée(s).
      </p>
      <p v-if="activeCase.previous_close_fills?.length" class="hedge-notice">
        Séances sans clôture publiée par le fournisseur, reprises de la clôture précédente · {{ activeCase.previous_close_fills.map(fill => day(fill.date) + ' ← ' + day(fill.source_date)).join(' · ') }}.
      </p>
    </section>

    <section v-if="chartDays.length" class="hedge-panel">
      <header class="hedge-panel-head">
        <div><h2>Historique du portefeuille</h2><p>Choisissez une date pour consulter le détail.</p></div>
        <label class="hedge-inline">Série
          <select v-model="metric" class="hedge-input"><option value="pnl">P&amp;L net</option><option value="spot">Cours</option><option value="delta">Delta net</option><option value="vega">Vega net</option><option v-if="request.compute_dv01" value="dv01">DV01 net</option></select>
        </label>
      </header>
      <HedgeStudyChart :label="chartTitle" :labels="chartDays" :datasets="timeSeries" :y-label="chartTitle" @select="selectedDay = $event" />
    </section>

    <div v-if="selectedRow" class="hedge-analysis-grid">
      <section class="hedge-panel">
        <header class="hedge-panel-head"><div><h2>Arrêté du {{ day(selectedRow.date) }}</h2><p>{{ selectedStrategy.name }}</p></div>
          <select v-model="selectedDay" class="hedge-input" aria-label="Date du journal">
            <option v-for="row in selectedStrategy.rows" :key="row.date" :value="row.date">{{ day(row.date) }}</option>
          </select>
        </header>
        <dl class="hedge-ledger">
          <template v-for="[key, label] in ledgerLabels" :key="key"><dt>{{ label }}</dt><dd>{{ euro(selectedRow[key]) }}</dd></template>
        </dl>
        <p v-if="selectedRow.option" class="hedge-caption">{{ selectedRow.option.kind === 'put' ? 'Put' : 'Call' }} · Strike {{ number(selectedRow.option.strike) }} · échéance {{ day(selectedRow.option.expiry) }} · {{ selectedRow.options }} contrat(s) · vol implicite {{ price(selectedRow.option_vol) }} · {{ selectedRow.vol_source === 'dated' ? 'Marché importé' : 'Scénario saisi' }}.</p>
        <ul v-if="selectedRow.orders.length" class="hedge-events">
          <li v-for="(order, index) in selectedRow.orders" :key="index">
            <template v-if="order.kind === 'rejected'">{{ order.reason }}</template>
            <template v-else-if="order.kind === 'expiry'">Échéance option · {{ euro(order.cash) }}</template>
            <template v-else>{{ order.kind === 'spot' ? 'Spot' : 'Option' }} · {{ order.quantity > 0 ? 'Achat' : 'Vente' }} {{ number(Math.abs(order.quantity)) }} à {{ number(order.execution) }} · coût {{ euro(order.cost) }}</template>
          </li>
        </ul>
      </section>
      <section v-if="selectedStrategy" class="hedge-panel">
        <header class="hedge-panel-head"><div><h2>De la marge au P&amp;L</h2><p>{{ selectedStrategy.name }} · à l’arrêté final</p></div></header>
        <div v-for="[key, label] in bridgeLabels" :key="key" class="hedge-bridge">
          <span>{{ label }}</span><div><i :class="signed(selectedStrategy.bridge[key])" :style="{ width: bridgeWidth(selectedStrategy.bridge[key]) }"></i></div>
          <strong :class="signed(selectedStrategy.bridge[key])">{{ euro(selectedStrategy.bridge[key]) }}</strong>
        </div>
        <dl class="hedge-ledger hedge-total"><dt>P&amp;L net</dt><dd :class="signed(selectedStrategy.pnl)">{{ euro(selectedStrategy.pnl) }}</dd></dl>
        <button type="button" class="hedge-secondary" @click="exportJournal">Exporter le journal CSV</button>
      </section>
    </div>

    <section v-if="cases.length > 1" class="hedge-panel">
      <header class="hedge-panel-head"><div><h2>Émissions de la campagne</h2><p>{{ cases.filter(item => item.closed).length }} soldée(s) sur {{ cases.length }} valorisée(s)</p></div></header>
      <div class="hedge-table-scroll"><table class="hedge-table">
        <thead><tr><th>Sous-jacent</th><th>Date de strike</th><th>Régime initial</th><th>Vol réalisée</th><th>Valeur desk</th><th>Statut</th></tr></thead>
        <tbody><tr v-for="item in cases" :key="item.id">
          <th><button type="button" class="hedge-text-button" @click="caseId = item.id">{{ item.ticker }}</button></th>
          <td>{{ day(item.issue.strike_date) }}</td><td>{{ regimeLabel(item.regime) }}</td><td>{{ price(item.realized_vol) }}</td>
          <td>{{ price(item.issue.desk_price) }}</td><td>{{ launchOnly ? 'Prix calculé' : item.closed ? 'Soldée' : 'Ouverte' }}</td>
        </tr></tbody>
      </table></div>
      <p v-if="!chartDays.length && !launchOnly" class="hedge-caption">Pour obtenir le journal de cette émission, relancez l’étude avec cette seule date et ce sous-jacent.</p>
    </section>

    <section v-if="solver" class="hedge-panel">
      <header class="hedge-panel-head"><div><h2>Validation du solveur</h2><p>Référence delta quotidien · budget moyen {{ bp(request.search.budget_bp) }} · queue {{ price(request.search.tail_fraction) }}</p></div></header>
      <p v-if="solver.status === 'insufficient'" class="hedge-notice">Échantillon insuffisant pour conclure hors échantillon.</p>
      <template v-if="solver.frontier.length">
        <HedgeStudyChart label="Frontière coût / risque" type="scatter" :datasets="frontier" x-label="Coût moyen (pb)" y-label="Perte moyenne en queue (pb)" />
        <div class="hedge-table-scroll"><table class="hedge-table">
          <thead><tr><th>Règle explorée</th><th>Coût moyen</th><th>Perte en queue</th><th>P&amp;L moyen</th><th>Ordres</th><th>Budget</th></tr></thead>
          <tbody><tr v-for="entry in solver.frontier" :key="entry.name">
            <th>{{ entry.name }}</th><td>{{ bp(entry.cost_bp) }}</td><td>{{ bp(entry.tail_loss_bp) }}</td><td>{{ bp(entry.pnl_bp) }}</td><td>{{ entry.orders }}</td>
            <td>{{ entry.frontier ? 'Frontière' : entry.admissible ? 'Admissible' : 'Dépassé' }}</td>
          </tr></tbody>
        </table></div>
      </template>
      <div v-if="validation.length" class="hedge-table-scroll">
        <table class="hedge-table">
          <thead><tr><th>Validation en dehors du réglage</th><th>Émissions</th><th>Coût moyen</th><th>Gain en queue</th><th>Intervalle à 95 %</th><th>Conclusion</th></tr></thead>
          <tbody><tr v-for="entry in validation" :key="entry.label">
            <th>{{ entry.label }}</th><td>{{ entry.score.n }}</td><td>{{ bp(entry.score.cost_bp) }}</td>
            <td :class="signed(entry.score.tail_gain_bp)">{{ bp(entry.score.tail_gain_bp) }}</td>
            <td>{{ entry.score.tail_gain_interval?.map(bp).join(' à ') ?? '—' }}</td><td>{{ entry.score.conclusive ? 'Gain observé' : 'Non concluant' }}</td>
          </tr></tbody>
        </table>
      </div>
    </section>
  </div>
</template>

<script setup>
import { computed, ref, watch } from 'vue'
import HedgeStudyChart from './HedgeStudyChart.vue'
import { chartTheme } from '../charts/theme.js'

const props = defineProps({ run: { type: Object, required: true } })
const result = computed(() => props.run.result)
const request = computed(() => props.run.request)
const cases = computed(() => result.value.cases)
const modelLabel = computed(() => ({ constant: 'Vol constante', localvol: 'Dupire', heston: 'Heston' })[request.value.market.model])
const launchOnly = computed(() => request.value.mode === 'launch')
const conventionText = computed(() => {
  const used = result.value.conventions || {}
  return [
    used.fixing_execution ? 'hedge initial et débouclage dans la clôture du fixing' : 'exécution à la séance suivant le signal',
    used.rates_source === 'ecb' ? 'courbe AAA BCE datée, cash à l’€STR' : 'taux saisi',
    used.funding_convention === 'ftp' ? 'funding FTP sur le passif de la note' : 'cash au taux de portage, sans FTP',
    used.dividend_yield_source === 'trailing' ? 'dividende glissant 12 mois' : 'dividende saisi',
    used.index_hedge === 'synthetic_future' ? 'indices en future synthétique' : 'indices au comptant',
  ].join(' · ')
})
const caseId = ref('')
const strategyName = ref('')
const metric = ref('pnl')
const selectedDay = ref('')
const activeCase = computed(() => cases.value.find(item => item.id === caseId.value) || cases.value[0])
const issue = computed(() => activeCase.value?.issue)
const selectedStrategy = computed(() => activeCase.value?.strategies.find(item => item.name === strategyName.value) || activeCase.value?.strategies[0])
const selectedRow = computed(() => selectedStrategy.value?.rows.find(row => row.date === selectedDay.value) || selectedStrategy.value?.rows.at(-1))
const chartDays = computed(() => selectedStrategy.value?.rows.map(row => row.date) || [])
const chartTitle = computed(() => ({ pnl: 'P&L net (€)', spot: 'Cours du sous-jacent', delta: 'Delta net (€ pour +1 % spot)', vega: 'Vega net (€ par point)', dv01: 'DV01 net (€ par pb)' })[metric.value])
const timeSeries = computed(() => {
  const field = metric.value
  const rows = field === 'spot' ? [selectedStrategy.value] : activeCase.value.strategies
  return rows.map((strategy, index) => ({
    label: field === 'spot' ? activeCase.value.ticker : strategy.name,
    data: strategy.rows.map(row => row[field]), borderColor: chartTheme.series[index % chartTheme.series.length],
    backgroundColor: chartTheme.series[index % chartTheme.series.length], pointRadius: 0, borderWidth: 2,
  }))
})
const solver = computed(() => result.value.solver)
const book = computed(() => result.value.book)
const stressLabels = { 'spot_-30': 'spot −30 %', 'spot_-20': 'spot −20 %', 'spot_-10': 'spot −10 %', 'spot_+10': 'spot +10 %', 'vol_-5': 'vol −5 pts', 'vol_+5': 'vol +5 pts' }
const worstStresses = computed(() => {
  const worst = {}
  for (const stress of book.value?.stresses || []) {
    for (const [name, values] of Object.entries(stress.rules)) {
      for (const [key, value] of Object.entries(values)) {
        if (worst[name] === undefined || value < worst[name].value) worst[name] = { value, label: stressLabels[key] || key, date: stress.date }
      }
    }
  }
  return worst
})
const worstStress = name => worstStresses.value[name]
const frontier = computed(() => [true, false].map(selected => ({
  label: selected ? 'Frontière admissible' : 'Autres règles',
  data: solver.value.frontier.filter(row => row.frontier === selected).map(row => ({
    x: row.cost_bp, y: row.tail_loss_bp, name: row.name,
  })),
  backgroundColor: selected ? '#087666' : '#91a5a4', pointRadius: selected ? 6 : 4,
})))
const validation = computed(() => {
  const entries = []
  for (const [label, group] of [['Chronologique', solver.value.chronological], ['Titres réservés', solver.value.held_out]]) {
    if (group?.global) entries.push({ label: label + ' · règle globale', score: group.global })
    if (group?.regime) entries.push({ label: label + ' · règle par régime', score: group.regime })
    if (group?.global_on_regime_sample) entries.push({ label: label + ' · globale sur le même échantillon', score: group.global_on_regime_sample })
  }
  for (const group of solver.value.groups || []) {
    if (group.global) entries.push({ label: group.ticker + ' · ' + regimeLabel(group.regime), score: group.global })
  }
  return entries
})
watch(() => props.run.id, () => { caseId.value = ''; strategyName.value = ''; selectedDay.value = '' })
watch(selectedStrategy, strategy => { selectedDay.value = strategy?.rows.at(-1)?.date || '' })

const money = new Intl.NumberFormat('fr-FR', { style: 'currency', currency: 'EUR', maximumFractionDigits: 0 })
const decimal = new Intl.NumberFormat('fr-FR', { maximumFractionDigits: 2 })
const number = value => value == null ? '—' : decimal.format(value)
const euro = value => value == null ? '—' : money.format(value)
const price = value => value == null ? '—' : number(value * 100) + ' %'
const bp = value => value == null ? '—' : number(value) + ' pb'
const day = value => value ? value.split('-').reverse().join('/') : '—'
const signed = value => value < 0 ? 'hedge-loss' : value > 0 ? 'hedge-gain' : ''
const regimeLabel = value => ({ low: 'Basse', mid: 'Moyenne', high: 'Haute', unknown: 'Indéterminé' })[value] || '—'
const ledgerLabels = [['change', 'P&L du jour'], ['cash', 'Cash'], ['note', 'MtM du produit'], ['pending_note', 'Flux du produit à régler'],
  ['spot_hedge', 'Valeur de la position spot'], ['option_hedge', 'Valeur des options'], ['pending_dividend', 'Dividendes à régler'],
  ['delta', 'Delta net pour +1 % spot'], ['vega', 'Vega net par point'], ['dv01', 'DV01 net par pb']]
const bridgeLabels = [['margin', 'Marge initiale'], ['note', 'Produit'], ['spot', 'Hedge spot'], ['option', 'Hedge options'], ['cost', 'Exécution et frais'], ['funding', 'Financement net']]
function bridgeWidth(value) {
  const max = Math.max(1, ...Object.values(selectedStrategy.value.bridge).map(Math.abs))
  return `${100 * Math.abs(value) / max}%`
}
function exportJournal() {
  const columns = ['date', 'spot', 'pnl', 'change', 'cash', 'note', 'pending_note', 'spot_hedge', 'option_hedge', 'pending_dividend', 'delta', 'vega', 'dv01']
  const lines = selectedStrategy.value.rows.map(row => columns.map(key => row[key] ?? '').join(';'))
  const href = URL.createObjectURL(new Blob(['\ufeff', [columns.join(';'), ...lines].join('\n')], { type: 'text/csv;charset=utf-8' }))
  const link = document.createElement('a')
  link.href = href
  link.download = `journal-couverture-${activeCase.value.ticker}-${issue.value.strike_date}.csv`
  link.click()
  setTimeout(() => URL.revokeObjectURL(href), 1000)
}
</script>
