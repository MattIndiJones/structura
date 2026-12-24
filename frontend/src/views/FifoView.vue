<template>
  <div class="flex-1 flex flex-col min-h-0 text-slate-100">

    <div class="page-header px-6 pt-6 pb-0 mb-0">
      <div class="flex items-center gap-3">
        <BackLink :fallback="{ path: '/', query: { category: 'studies' } }" />
        <h1 class="page-title">Carnet d'ordres — FIFO</h1>
      </div>
      <div class="page-actions">
        <span v-if="result && !demo.enabled" class="text-xs" style="color: var(--muted);">{{ result.meta.order_count }} ordres · {{ result.meta.isin_count }} instruments · {{ formatDate(result.meta.as_of) }}</span>
      </div>
    </div>

    <div class="flex flex-1 flex-col sm:flex-row min-h-0 overflow-auto">

      <!-- Sidebar config -->
      <aside v-if="!demo.enabled" class="sm:w-72 border-r border-slate-800 flex flex-col gap-4 p-4 shrink-0 overflow-y-auto">

        <div class="text-xs font-semibold text-slate-400 uppercase tracking-widest">Configuration</div>

        <!-- Folder -->
        <div class="flex flex-col gap-1.5">
          <label class="text-xs text-slate-400">Dossier carnet</label>
          <input v-model="folder" aria-label="Dossier carnet" placeholder="Chemin absolu…" :disabled="busy"
            class="input text-xs font-mono" @keydown.enter="detect" />
          <button class="btn-secondary text-xs" @click="detect" :disabled="!folder.trim() || busy">
            {{ detecting ? 'Scan…' : 'Scanner' }}
          </button>
          <div v-if="detection" class="text-xs text-slate-500 mt-1">
            <p role="status">Détecté : {{ quantityLabels[detection.suggested_mode] }} · {{ detection.order_count }} ordres</p>
            <p v-if="!detection.files.length">Aucun carnet détecté.</p>
            <ul v-else>
              <li v-for="file in detection.files" :key="file" class="break-all">{{ file }}</li>
            </ul>
          </div>
        </div>

        <!-- Mode -->
        <div class="flex flex-col gap-1.5">
          <label class="text-xs text-slate-400">Mode quantités</label>
          <select v-model="qtyMode" aria-label="Mode quantités" :disabled="busy" class="input text-xs">
            <option value="auto">Auto après scan</option>
            <option value="shares">Actions réelles (shares)</option>
            <option value="cert_units">Unités de compte (cert-units)</option>
          </select>
          <small v-if="qtyMode === 'auto' && !detection">Actions réelles si le dossier n’a pas été scanné.</small>
        </div>

        <div class="flex flex-col gap-1.5">
          <label class="text-xs text-slate-400">Mode reconstruction</label>
          <select v-model="reconMode" aria-label="Mode reconstruction" :disabled="busy" class="input text-xs">
            <option value="strict">Strict</option>
            <option value="t0_synthetic">Avec injections synthétiques</option>
          </select>
        </div>

        <div class="flex flex-col gap-1.5">
          <label class="text-xs text-slate-400">Devise du produit</label>
          <select v-model="prodCcy" aria-label="Devise du produit" :disabled="busy" class="input text-xs">
            <option>USD</option><option>EUR</option><option>CHF</option>
            <option>GBP</option><option>JPY</option>
          </select>
        </div>

        <button class="btn-primary text-sm mt-2" @click="run"
          :disabled="!folder.trim() || busy">
          {{ loading ? 'Calcul…' : 'Lancer le FIFO' }}
        </button>

        <div v-if="error" role="alert" class="text-xs text-red-400 bg-red-950/30 rounded p-2">{{ error }}</div>

        <!-- Mini summary -->
        <div v-if="result" class="flex flex-col gap-2 border-t border-slate-800 pt-4">
          <h2 class="text-xs font-semibold text-slate-400 uppercase tracking-widest">Résultat FIFO</h2>
          <div class="flex flex-col gap-1 text-xs">
            <div class="flex justify-between">
              <span class="text-slate-400">Mode appliqué</span>
              <span class="text-cyan-300">{{ result.meta.recon_mode === 'strict' ? 'Strict' : 'Avec injections synthétiques' }} · {{ quantityLabels[result.meta.qty_mode] }} · {{ result.meta.prod_ccy }}</span>
            </div>
            <div v-if="result.meta.initial_orders > 0">Lots d’ouverture issus de la documentation : {{ result.meta.initial_orders }}</div>
            <div class="flex justify-between">
              <span class="text-slate-400">P&L réalisé</span>
              <span :class="result.summary.total_realized >= 0 ? 'text-green-400' : 'text-red-400'" class="font-mono">
                {{ fmt(result.summary.total_realized) }}
              </span>
            </div>
            <div class="flex justify-between">
              <span class="text-slate-400">P&L latent</span>
              <span :class="(result.summary.total_latent ?? 0) >= 0 ? 'text-green-400' : 'text-red-400'" class="font-mono">
                {{ result.summary.total_latent != null ? fmt(result.summary.total_latent) : 'N/A' }}
              </span>
            </div>
            <div class="flex justify-between border-t border-slate-700 pt-1 mt-1">
              <span class="text-slate-300 font-semibold">{{ incomplete ? 'P&L total partiel' : 'P&L total' }}</span>
              <span :class="(result.summary.total_pnl ?? 0) >= 0 ? 'text-green-300' : 'text-red-300'" class="font-mono font-bold">
                {{ result.summary.total_pnl != null ? fmt(result.summary.total_pnl) : 'N/A' }}
              </span>
            </div>
            <div class="flex justify-between text-slate-500 mt-1">
              <span>Positions ouvertes</span><span>{{ result.summary.open_position_count }}</span>
            </div>
            <div class="flex justify-between text-slate-500">
              <span>Appariements</span><span>{{ result.summary.round_trip_count }}</span>
            </div>
            <div class="flex justify-between text-slate-500">
              <span>Injections</span><span>{{ injected }}</span>
            </div>
          </div>
        </div>

      </aside>

      <!-- Main panel -->
      <main class="flex-1 overflow-auto p-4 flex flex-col gap-4">

        <!-- Placeholder -->
        <p v-if="demo.enabled" role="status">Données masquées en mode Démo</p>
        <div v-else-if="!result && !loading" class="flex-1 flex items-center justify-center text-slate-600 text-sm">
          Entrez un chemin de dossier et lancez le FIFO
        </div>

        <!-- Loading -->
        <div v-else-if="loading" class="flex-1 flex items-center justify-center text-slate-500 text-sm">
          <div class="flex flex-col items-center gap-3">
            <div class="w-6 h-6 border-2 border-cyan-600 border-t-transparent rounded-full animate-spin"></div>
            Reconstruction FIFO en cours…
          </div>
        </div>

        <template v-else-if="result">
          <p v-if="incomplete" role="status" class="text-sm">
            Reconstitution partielle.
            <span v-if="unmatched">{{ unmatched }} instrument(s) avec ventes non appariées.</span>
            <span v-if="refused">{{ refused }} injection(s) sans prix.</span>
            <span v-if="unpriced">{{ unpriced }} position(s) sans cours.</span>
          </p>
          <p v-if="injected" class="text-sm">Le P&amp;L comprend {{ injected }} injection(s) synthétique(s).</p>

          <!-- Tabs -->
          <div role="tablist" aria-label="Détail FIFO" class="flex flex-wrap gap-1 border-b border-slate-800 shrink-0">
            <button v-for="t in tabs" :key="t.key" @click="tab = t.key"
              class="px-4 py-2 text-xs font-medium transition-colors"
              role="tab" :aria-selected="tab === t.key"
              :class="tab === t.key ? 'text-cyan-300 border-b-2 border-cyan-500' : 'text-slate-500 hover:text-slate-300'">
              {{ t.label }} ({{ t.count }})
            </button>
          </div>

          <!-- Open Positions -->
          <div v-if="tab === 'open'" class="overflow-auto table-shell" tabindex="0" role="region">
            <p v-if="!sortedOpen.length">Aucune position ouverte.</p>
            <table v-else aria-label="Positions ouvertes" class="w-full text-xs text-left border-collapse">
              <thead>
                <tr class="text-slate-500 border-b border-slate-800">
                  <th class="py-2 pr-4 font-medium">Instrument</th>
                  <th class="py-2 pr-4 font-medium text-right num">Qté ouverte</th>
                  <th class="py-2 pr-4 font-medium text-right num">Coût moy.</th>
                  <th class="py-2 pr-4 font-medium text-right num">Mark</th>
                  <th class="py-2 pr-4 font-medium text-right num">Coût total</th>
                  <th class="py-2 font-medium text-right num">Latent</th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="p in sortedOpen" :key="p.isin"
                  class="border-b border-slate-800/50 hover:bg-slate-800/30 transition-colors">
                  <td class="py-1.5 pr-4">
                    <div class="font-medium text-slate-200">{{ p.name }}</div>
                    <div class="text-slate-600 font-mono text-[10px]">{{ p.isin }}</div>
                  </td>
                  <td class="py-1.5 pr-4 text-right font-mono text-slate-300">{{ fmtQty(p.open_qty) }}</td>
                  <td class="py-1.5 pr-4 text-right font-mono text-slate-300">{{ fmtPx(p.avg_cost_prod) }}</td>
                  <td class="py-1.5 pr-4 text-right font-mono" :class="p.mark_prod ? 'text-slate-300' : 'text-slate-600'">
                    {{ p.mark_prod != null ? fmtPx(p.mark_prod) : '—' }}
                  </td>
                  <td class="py-1.5 pr-4 text-right font-mono text-slate-400">{{ fmt(p.cost_prod) }}</td>
                  <td class="py-1.5 text-right font-mono font-semibold"
                    :class="(p.unreal_pnl_prod ?? 0) >= 0 ? 'text-green-400' : 'text-red-400'">
                    {{ p.unreal_pnl_prod != null ? fmt(p.unreal_pnl_prod) : '—' }}
                  </td>
                </tr>
              </tbody>
            </table>
          </div>

          <!-- Round Trips -->
          <div v-if="tab === 'trips'" class="overflow-auto table-shell" tabindex="0" role="region">
            <p v-if="!result.round_trips.length">Aucun ordre apparié.</p>
            <table v-else aria-label="Appariements FIFO" class="w-full text-xs text-left border-collapse">
              <thead>
                <tr class="text-slate-500 border-b border-slate-800">
                  <th class="py-2 pr-4 font-medium">Instrument</th>
                  <th class="py-2 pr-4 font-medium">Achat</th>
                  <th class="py-2 pr-4 font-medium">Vente</th>
                  <th class="py-2 pr-4 font-medium text-right num">Qté</th>
                  <th class="py-2 pr-4 font-medium text-right num">Px achat</th>
                  <th class="py-2 pr-4 font-medium text-right num">Px vente</th>
                  <th class="py-2 font-medium text-right num">P&L réalisé</th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="(rt, i) in result.round_trips" :key="i"
                  class="border-b border-slate-800/50 hover:bg-slate-800/30 transition-colors">
                  <td class="py-1.5 pr-4">
                    <div class="font-medium text-slate-200">{{ rt.name }}</div>
                    <div v-if="rt.buy_source === 'synthetic_t0'" class="text-[10px] text-amber-500">Achat synthétique</div>
                  </td>
                  <td class="py-1.5 pr-4 font-mono text-slate-500">{{ formatDate(rt.buy_date) }}</td>
                  <td class="py-1.5 pr-4 font-mono text-slate-500">{{ formatDate(rt.sell_date) }}</td>
                  <td class="py-1.5 pr-4 text-right font-mono text-slate-300">{{ fmtQty(rt.qty) }}</td>
                  <td class="py-1.5 pr-4 text-right font-mono text-slate-400">{{ fmtPx(rt.buy_price_prod) }}</td>
                  <td class="py-1.5 pr-4 text-right font-mono text-slate-400">{{ fmtPx(rt.sell_price_prod) }}</td>
                  <td class="py-1.5 text-right font-mono font-semibold"
                    :class="rt.pnl_prod >= 0 ? 'text-green-400' : 'text-red-400'">
                    {{ fmt(rt.pnl_prod) }}
                  </td>
                </tr>
              </tbody>
            </table>
          </div>

          <!-- Synthetics -->
          <div v-if="tab === 'synth'" class="overflow-auto table-shell" tabindex="0" role="region">
            <p v-if="!result.synthetic_report.length">Aucune injection synthétique.</p>
            <table v-else aria-label="Injections synthétiques" class="w-full text-xs text-left border-collapse">
              <thead>
                <tr class="text-slate-500 border-b border-slate-800">
                  <th class="py-2 pr-4 font-medium">Instrument</th>
                  <th class="py-2 pr-4 font-medium text-right num">Excès vente</th>
                  <th class="py-2 pr-4 font-medium">Date du manque</th>
                  <th class="py-2 pr-4 font-medium text-right num">Prix utilisé</th>
                  <th class="py-2 font-medium text-center">État</th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="(s, i) in result.synthetic_report" :key="i"
                  class="border-b border-slate-800/50 hover:bg-slate-800/30 transition-colors">
                  <td class="py-1.5 pr-4 font-medium text-slate-200">{{ s.name }}</td>
                  <td class="py-1.5 pr-4 text-right font-mono text-slate-300">{{ fmtQty(s.excess_qty) }}</td>
                  <td class="py-1.5 pr-4 font-mono text-slate-500">{{ formatDate(s.t0_date) }}</td>
                  <td class="py-1.5 pr-4 text-right font-mono text-slate-400">{{ s.injected ? fmtPx(s.price_prod) : '—' }}</td>
                  <td class="py-1.5 text-center">
                    <span v-if="s.injected" class="text-green-400">Injectée</span>
                    <span v-else class="text-red-500">Prix indisponible</span>
                  </td>
                </tr>
              </tbody>
            </table>
          </div>

        </template>
      </main>
    </div>
  </div>
</template>

<script setup>
import BackLink from '../components/ui/BackLink.vue'
import { ref, computed, onUnmounted, watch } from 'vue'
import { apiErrorMessage, apiFetch } from '../utils/api.js'
import { formatDate, formatMoney } from '../utils/format.js'
import { useDemoModeStore } from '../stores/demoMode.js'

const demo = useDemoModeStore()
const lifetime = new AbortController()
onUnmounted(() => lifetime.abort())
const folder     = ref('')
const qtyMode    = ref('auto')
const reconMode  = ref('strict')
const prodCcy    = ref('USD')
const loading    = ref(false)
const detecting  = ref(false)
const error      = ref('')
const result     = ref(null)
const detection = ref(null)
const tab        = ref('open')

const quantityLabels = { shares: 'Actions réelles', cert_units: 'Unités de compte' }
const busy = computed(() => loading.value || detecting.value)
const injected = computed(() => result.value?.summary.injected_count ??
  result.value?.synthetic_report.filter(row => row.injected).length ?? 0)
const refused = computed(() => (result.value?.summary.synthetic_count ?? 0) - injected.value)
const unmatched = computed(() => result.value?.summary.unmatched_position_count ??
  result.value?.open_positions.filter(row => row.lots.some(lot => lot.qty < 0)).length ?? 0)
const unpriced = computed(() => result.value?.summary.unpriced_position_count ??
  result.value?.open_positions.filter(row => row.unreal_pnl_prod == null).length ?? 0)
const incomplete = computed(() => unmatched.value > 0 || refused.value > 0 || unpriced.value > 0)
const tabs = computed(() => [
  { key: 'open',  label: 'Positions ouvertes', count: result.value?.summary.open_position_count },
  { key: 'trips', label: 'Appariements', count: result.value?.summary.round_trip_count },
  { key: 'synth', label: 'Injections', count: injected.value },
])

watch([folder, prodCcy], () => { detection.value = null })
watch([folder, prodCcy, qtyMode, reconMode], () => {
  result.value = null
  error.value = ''
})

const sortedOpen = computed(() => {
  if (!result.value) return []
  return [...result.value.open_positions].sort(
    (a, b) => Math.abs(b.unreal_pnl_prod ?? 0) - Math.abs(a.unreal_pnl_prod ?? 0)
  )
})

async function postFifo(action, body) {
  const response = await apiFetch(`/api/fifo/${action}`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
    signal: lifetime.signal,
  })
  const data = await response.json().catch(() => null)
  if (!response.ok) throw new Error(apiErrorMessage(data, 'La demande FIFO a échoué.'))
  if (!data) throw new Error('La réponse FIFO est illisible.')
  return data
}

async function detect() {
  if (!folder.value.trim() || busy.value || demo.enabled) return
  detecting.value = true
  error.value = ''
  detection.value = null
  try {
    const data = await postFifo('detect', { folder: folder.value.trim(), prod_ccy: prodCcy.value })
    if (!Array.isArray(data.files) || !(data.suggested_mode in quantityLabels)) throw new Error('Le scan FIFO est illisible.')
    if (!demo.enabled && !lifetime.signal.aborted) detection.value = data
  } catch (e) {
    if (!demo.enabled && !lifetime.signal.aborted) error.value = e.message || 'Erreur scan'
  } finally {
    detecting.value = false
  }
}

async function run() {
  if (!folder.value.trim() || busy.value || demo.enabled) return
  loading.value = true
  error.value   = ''
  result.value  = null
  tab.value     = 'open'
  try {
    const effectiveMode = qtyMode.value === 'auto' ? detection.value?.suggested_mode ?? 'shares' : qtyMode.value
    const data = await postFifo('run', {
      folder: folder.value.trim(), qty_mode: effectiveMode, recon_mode: reconMode.value, prod_ccy: prodCcy.value,
    })
    if (!data.meta || !data.summary || !Array.isArray(data.open_positions) ||
        !Array.isArray(data.round_trips) || !Array.isArray(data.synthetic_report)) {
      throw new Error('La reconstruction FIFO est illisible.')
    }
    if (!demo.enabled && !lifetime.signal.aborted) result.value = data
  } catch (e) {
    if (!demo.enabled && !lifetime.signal.aborted) error.value = e.message || 'Erreur FIFO'
  } finally {
    loading.value = false
  }
}

function fmt(v) {
  return formatMoney(v, result.value?.meta.prod_ccy)
}
function fmtPx(v) {
  return formatMoney(v, result.value?.meta.prod_ccy)
}
const quantityFormatter = new Intl.NumberFormat('fr-FR', { maximumFractionDigits: 8 })
function fmtQty(v) {
  return quantityFormatter.format(v)
}
</script>
