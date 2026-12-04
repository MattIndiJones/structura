<template>
  <div v-if="comparison" class="overflow-x-auto table-shell" tabindex="0" role="region" aria-label="Comparaison des contributions à l’ES">
    <table class="w-full text-xs">
      <caption class="text-left py-2 font-semibold">
        <div class="flex flex-wrap items-center justify-between gap-2">
          <span>Comparaison des contributions à l’ES
            <HelpTip text="L’écart est la contribution paramétrique moins la contribution historique. La part rapporte cet écart à celui de l’ES du portefeuille. Elle peut être négative si le deal compense l’écart total." />
          </span>
          <RiskVarEsExport v-if="!demo.enabled" :batch-id="batchId" />
        </div>
      </caption>
      <thead><tr>
        <th scope="col">Deal</th>
        <th scope="col">Historique (EUR)</th>
        <th scope="col">Paramétrique (EUR)</th>
        <th scope="col">Écart (EUR)</th>
        <th scope="col">Part de l’écart (%)</th>
      </tr></thead>
      <tbody>
        <template v-for="(row, index) in comparison.rows" :key="row.deal_id">
        <tr class="cursor-pointer" @click="toggleDeal(row.deal_id)">
          <th scope="row" class="font-normal">
            <button type="button" class="text-blue-400 hover:underline" :aria-expanded="openDeal === row.deal_id"
              @click.stop="toggleDeal(row.deal_id)">
              <span aria-hidden="true">{{ openDeal === row.deal_id ? '▾' : '▸' }}</span>
              <SensitiveValue :placeholder="`Deal ${index + 1}`">{{ row.reference }}</SensitiveValue>
            </button>
          </th>
          <td><SensitiveValue>{{ formatNumber(row.historical / 100) }}</SensitiveValue></td>
          <td><SensitiveValue>{{ formatNumber(row.parametric / 100) }}</SensitiveValue></td>
          <td><SensitiveValue><span :class="tone(row.delta)">{{ signed(row.delta / 100) }}</span></SensitiveValue></td>
          <td><SensitiveValue>{{ formatNumber(share(row.delta)) }}</SensitiveValue></td>
        </tr>
        <tr v-if="openDeal === row.deal_id">
          <td colspan="5" class="es-details"><RiskVarEsScenarios :batch-id="batchId" :deal="row" /></td>
        </tr>
        </template>
      </tbody>
      <tfoot>
        <tr v-if="comparison.rounding.historical || comparison.rounding.parametric" class="text-slate-500">
          <th scope="row" class="font-normal">Arrondi des contributions</th>
          <td><SensitiveValue>{{ formatNumber(comparison.rounding.historical / 100) }}</SensitiveValue></td>
          <td><SensitiveValue>{{ formatNumber(comparison.rounding.parametric / 100) }}</SensitiveValue></td>
          <td><SensitiveValue>{{ signed(comparison.rounding.delta / 100) }}</SensitiveValue></td>
          <td><SensitiveValue>{{ formatNumber(share(comparison.rounding.delta)) }}</SensitiveValue></td>
        </tr>
        <tr class="font-semibold">
          <th scope="row">Total portefeuille</th>
          <td><SensitiveValue>{{ formatNumber(comparison.total.historical / 100) }}</SensitiveValue></td>
          <td><SensitiveValue>{{ formatNumber(comparison.total.parametric / 100) }}</SensitiveValue></td>
          <td><SensitiveValue><span :class="tone(comparison.total.delta)">{{ signed(comparison.total.delta / 100) }}</span></SensitiveValue></td>
          <td><SensitiveValue>{{ formatNumber(share(comparison.total.delta)) }}</SensitiveValue></td>
        </tr>
      </tfoot>
    </table>
  </div>
</template>

<script setup>
import { computed, ref } from 'vue'
import HelpTip from '../../components/HelpTip.vue'
import SensitiveValue from '../../components/SensitiveValue.vue'
import { useDemoModeStore } from '../../stores/demoMode.js'
import { formatNumber } from '../../utils/format.js'
import RiskVarEsExport from './RiskVarEsExport.vue'
import RiskVarEsScenarios from './RiskVarEsScenarios.vue'

const props = defineProps({ batchId: [Number, String], historical: Object, parametric: Object })
const openDeal = ref(null)
const demo = useDemoModeStore()

function toggleDeal(id) {
  openDeal.value = openDeal.value === id ? null : id
}

const cents = value => Math.round(value * 100)
const spread = (historical, parametric) => ({ historical, parametric, delta: parametric - historical })

const comparison = computed(() => {
  const { historical, parametric } = props
  if (!Number.isFinite(historical?.es_eur) || !Number.isFinite(parametric?.es_eur)) return null
  const historicalRows = historical.es_contributions
  if (!historicalRows?.length || historicalRows.length !== parametric.es_contributions?.length) return null
  const parametricLoss = new Map(parametric.es_contributions.map(row => [row.deal_id, row.loss_eur]))
  if (parametricLoss.size !== historicalRows.length || new Set(historicalRows.map(row => row.deal_id)).size !== historicalRows.length
    || !historicalRows.every(row => Number.isFinite(row.loss_eur) && Number.isFinite(parametricLoss.get(row.deal_id)))) return null

  const total = spread(cents(historical.es_eur), cents(parametric.es_eur))
  const rows = historicalRows.map(row => ({ ...row, ...spread(cents(row.loss_eur), cents(parametricLoss.get(row.deal_id))) }))
    .sort((a, b) => Math.abs(b.delta) - Math.abs(a.delta))
  const rounding = spread(total.historical - rows.reduce((sum, row) => sum + row.historical, 0),
    total.parametric - rows.reduce((sum, row) => sum + row.parametric, 0))
  return { rows, total, rounding }
})

function share(value) {
  const total = comparison.value.total.delta
  return total ? 100 * value / total : null
}

const tone = value => value < 0 ? 'text-red-500' : value > 0 ? 'text-emerald-500' : ''
const signed = value => `${value > 0 ? '+' : ''}${formatNumber(value)}`
</script>

<style scoped>
th, td { padding: .4rem .6rem; text-align: end; }
th:first-child { text-align: start; }
td { white-space: nowrap; font-variant-numeric: tabular-nums; }
td.es-details { text-align: start; white-space: normal; }
thead, tfoot { border-block: 1px solid var(--border); }
</style>
