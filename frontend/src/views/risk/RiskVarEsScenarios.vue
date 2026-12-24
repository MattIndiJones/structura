<template>
  <section aria-label="Scénarios expliquant l’écart d’ES" class="es-scenarios">
    <div class="flex flex-wrap items-center justify-between gap-2">
      <strong>Scénarios expliquant l’écart d’ES</strong>
      <SensitiveValue placeholder=""><DealReferenceLink :deal-id="deal.deal_id" :reference="'Ouvrir dans Booking'" /></SensitiveValue>
    </div>
    <p v-if="loading" role="status">Lecture des scénarios archivés…</p>
    <p v-else-if="error" role="alert">{{ error }}</p>
    <template v-else-if="result">
      <p class="text-slate-500">L’effet est la perte du deal multipliée par son poids dans l’ES. L’historique est soustrait et le paramétrique est ajouté.</p>
      <label>Méthode
        <select v-model="filter" class="select ml-2">
          <option value="all">Les deux ({{ rows.length }})</option>
          <option value="historical">Historique ({{ result.historical.scenarios.length }})</option>
          <option value="parametric">Paramétrique ({{ result.parametric.scenarios.length }})</option>
        </select>
      </label>
      <div class="es-scenarios-scroll table-shell" tabindex="0" role="region" aria-label="Contributions des scénarios">
        <table class="w-full text-xs">
          <thead><tr>
            <th scope="col">Scénario</th><th scope="col">Méthode</th>
            <th scope="col">Poids ES (%)</th><th scope="col">Perte du deal (EUR)</th>
            <th scope="col">Effet sur l’écart (EUR)</th><th scope="col">Chocs du deal (spot %, vol pts)</th>
          </tr></thead>
          <tbody>
            <tr v-for="(row, index) in visibleRows" :key="`${row.method}:${row.scenario_key}`">
              <th scope="row"><SensitiveValue :placeholder="`Scénario ${index + 1}`">{{ row.scenario_key }}</SensitiveValue></th>
              <td>{{ row.method === 'historical' ? 'Historique' : 'Paramétrique' }}</td>
              <td class="number"><SensitiveValue>{{ formatNumber(100 * row.weight) }}</SensitiveValue></td>
              <td class="number"><SensitiveValue>{{ signed(row.deal_loss_eur) }}</SensitiveValue></td>
              <td class="number"><SensitiveValue><span :class="tone(row.gap_impact_eur)">{{ signed(row.gap_impact_eur) }}</span></SensitiveValue></td>
              <td>
                <ul v-if="row.shocks?.length" class="chocs">
                  <li v-for="(shock, shockIndex) in row.shocks" :key="shock.ticker">
                    <SensitiveValue :placeholder="`Sous-jacent ${shockIndex + 1}`">{{ shock.name }}</SensitiveValue>
                    <SensitiveValue><span :class="tone(shock.spot_pct)">{{ signed(shock.spot_pct) }} %</span></SensitiveValue>
                    <SensitiveValue><span :class="tone(shock.vol_pts)">{{ signed(shock.vol_pts) }} pts</span></SensitiveValue>
                  </li>
                </ul>
                <span v-else>{{ row.shocks ? 'Aucun choc spot ou vol' : 'Chocs indisponibles' }}</span>
                <div v-for="(pct, currency) in row.fx_pct" :key="currency">
                  {{ currency }}/EUR <SensitiveValue>{{ formatNumber(pct) }} %</SensitiveValue>
                  · P&amp;L change <SensitiveValue>{{ formatNumber(row.fx_delta_eur) }} EUR</SensitiveValue>
                </div>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
    </template>
  </section>
</template>

<script setup>
import { computed, onMounted, onUnmounted, ref } from 'vue'
import DealReferenceLink from '../../components/DealReferenceLink.vue'
import SensitiveValue from '../../components/SensitiveValue.vue'
import { apiErrorMessage, apiFetch } from '../../utils/api.js'
import { formatNumber } from '../../utils/format.js'

const props = defineProps({ batchId: [Number, String], deal: { type: Object, required: true } })
const request = new AbortController()
const result = ref(null)
const loading = ref(true)
const error = ref('')
const filter = ref('all')
const rows = computed(() => ['historical', 'parametric'].flatMap(method =>
  (result.value?.[method]?.scenarios ?? []).map(row => ({ ...row, method })))
  .sort((a, b) => Math.abs(b.gap_impact_eur) - Math.abs(a.gap_impact_eur)))
const visibleRows = computed(() => filter.value === 'all' ? rows.value : rows.value.filter(row => row.method === filter.value))

onMounted(async () => {
  const unavailable = 'Scénarios d’ES indisponibles pour cette étude.'
  try {
    const response = await apiFetch(`/api/portfolios/var/${props.batchId}/deals/${props.deal.deal_id}/es-scenarios`, { signal: request.signal })
    const data = await response.json()
    if (!response.ok) throw new Error(apiErrorMessage(data, unavailable))
    result.value = data
  } catch (failure) {
    if (!request.signal.aborted) error.value = failure.message || unavailable
  } finally { loading.value = false }
})
onUnmounted(() => request.abort())

const signed = value => `${value > 0 ? '+' : ''}${formatNumber(value)}`
const tone = value => value < 0 ? 'text-red-500' : value > 0 ? 'text-emerald-500' : ''
</script>

<style scoped>
.es-scenarios { display: grid; gap: .55rem; min-width: 0; }
.es-scenarios-scroll { overflow: auto; max-height: 27rem; }
th, td { padding: .35rem .5rem; border-bottom: 1px solid var(--border); text-align: start; }
th[scope='row'] { font-weight: normal; }
thead { position: sticky; top: 0; background: var(--surface-soft); }
.number { text-align: end; white-space: nowrap; font-variant-numeric: tabular-nums; }
.chocs { display: grid; gap: .15rem; min-width: 14rem; }
.chocs li { display: grid; grid-template-columns: minmax(5rem, 1fr) repeat(2, minmax(4rem, auto)); gap: .35rem; }
</style>
