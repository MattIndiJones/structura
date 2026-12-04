<template>
  <div class="flex-1 flex flex-col min-h-0">

    <main class="flex-1 p-6 max-w-5xl w-full mx-auto flex flex-col gap-5">

      <!-- Top bar -->
      <div class="page-header">
        <div>
          <h1 class="page-title">Données de marché</h1>
          <p class="page-subtitle">
            Tous les titres du référentiel — historique maximal Yahoo, cours bruts et ajustés conservés localement.
            <span v-if="!loading" class="ml-2" style="color: var(--subtle);">
              {{ okCount }}/{{ items.length }} séries OK
            </span>
          </p>
        </div>
        <div class="page-actions">
          <RouterLink to="/admin" class="btn-ghost btn-sm">← Administration</RouterLink>
          <button class="btn-secondary text-xs px-3 py-1.5" :disabled="running || loading || periodBusy" @click="doLoadAll">
            Charger tout
          </button>
          <button class="btn-primary text-xs px-3 py-1.5" :disabled="running || loading || periodBusy || missingCount === 0" @click="doRefreshMissing">
            Rafraîchir manquants
            <span v-if="!loading && missingCount > 0" class="ml-1 opacity-70">({{ missingCount }})</span>
          </button>
        </div>
      </div>

      <!-- Error -->
      <AlertMessage v-if="error" kind="error">{{ error }}</AlertMessage>

      <section v-if="periodOptions" class="card">
        <h2 class="mb-3 text-sm font-semibold">Rafraîchir des clôtures</h2>
        <form class="flex flex-col gap-3" @submit.prevent="refreshPeriod">
          <div class="grid gap-3 md:grid-cols-3">
            <label class="block text-xs">
              Sous-jacent <HelpTip text="La demande utilise la source déclarée pour ce ticker." />
              <select v-model="periodTicker" required :disabled="periodBusy" class="select mt-1 w-full">
                <option value="">Choisir un sous-jacent</option>
                <option v-for="item in periodOptions.items" :key="item.ticker" :value="item.ticker">{{ item.label }} · {{ item.ticker }}</option>
              </select>
            </label>
            <label class="block text-xs">
              Date ou début <HelpTip text="Première date de clôture à redemander, incluse." />
              <input v-model="periodStart" required type="date" :disabled="periodBusy" :max="periodEnd || periodOptions.latest_date" class="input mt-1 w-full">
            </label>
            <label class="block text-xs">
              Fin (facultative) <HelpTip text="Dernière date incluse. Vide pour rafraîchir uniquement la première date." />
              <input v-model="periodEnd" type="date" :disabled="periodBusy" :min="periodStart || undefined" :max="periodOptions.latest_date" class="input mt-1 w-full">
            </label>
          </div>
          <div><button type="submit" class="btn-primary btn-sm" :disabled="periodBusy || running || !periodTicker || !periodStart">
            {{ periodBusy ? 'Rafraîchissement en cours…' : 'Rafraîchir' }}
          </button></div>
          <AlertMessage v-if="periodError" kind="error">{{ periodError }}</AlertMessage>
          <div v-if="periodResult" class="text-xs" role="status">
            <p><strong>{{ periodResult.ticker }}</strong> · {{ periodResult.start }}<span v-if="periodResult.end !== periodResult.start"> → {{ periodResult.end }}</span> · {{ periodResult.provider }}</p>
            <p>{{ periodResult.received }} reçue(s), {{ periodResult.added }} ajoutée(s), {{ periodResult.corrected }} corrigée(s).</p>
            <p v-if="periodResult.retained_dates.length">{{ periodResult.retained_dates.length }} clôture(s) existante(s) conservée(s) faute de nouvelle observation.</p>
            <p v-if="periodResult.adjusted_history_reloaded">Historique ajusté relu pour vérifier sa cohérence.</p>
            <AlertMessage v-if="periodResult.sync_error" kind="error">{{ periodResult.sync_error }}</AlertMessage>
          </div>
        </form>
      </section>

      <section v-if="fictionalSets.length" class="card">
        <h2 class="mb-3 text-sm font-semibold">Marchés fictifs taux et crédit</h2>
        <div class="grid gap-3 md:grid-cols-2">
          <label class="block text-xs">
            Jeu fictif <HelpTip text="Le libellé indique le produit, le scénario et la période de simulation." />
            <select v-model="fictionalId" @change="selectFictional" class="select mt-1 w-full">
              <option value="">Choisir un jeu fictif</option>
              <option v-for="item in fictionalSets" :key="item.id" :value="item.id">{{ item.label }}</option>
            </select>
          </label>
          <label v-if="fictionalFields" class="block text-xs">
            Séance à consulter <HelpTip text="Les taux fictifs sont affichés en pourcentage à cette date de simulation." />
            <input v-model="fictionalDay" @change="loadFictionalDay" type="date" :min="fictional.start" :max="fictional.end" class="input mt-1 w-full">
          </label>
        </div>
        <p v-if="fictional" class="mt-3 text-xs"><strong>Marché fictif</strong> · {{ fictional.sessions }} séances · {{ fictional.model }} · {{ fictional.version.slice(0,12) }}</p>
        <AlertMessage v-if="fictionalError" kind="error">{{ fictionalError }}</AlertMessage>
        <div v-if="fictionalValues" class="mt-2 grid gap-2 text-xs md:grid-cols-2">
          <span v-for="(observation, key) in fictionalValues" :key="key">{{ key.replace(/^SYNTH\.[^.]+\.[^.]+\./, '') }} · {{ marketPercent.format(observation.value) }}</span>
          <span v-if="!Object.keys(fictionalValues).length">Aucune observation fictive sur cette date.</span>
        </div>
      </section>

      <!-- Progress -->
      <div v-if="running" class="card py-3 flex flex-col gap-2">
        <div class="flex items-center justify-between text-xs">
          <span class="text-slate-300 truncate max-w-xs">{{ progress.current }}</span>
          <span class="text-slate-500 flex-shrink-0 ml-4">{{ progress.done }} / {{ progress.total }}</span>
        </div>
        <div class="progress-track">
          <div class="progress-fill" :style="{ width: `${progress.total ? (progress.done / progress.total) * 100 : 0}%` }"></div>
        </div>
      </div>

      <!-- Loading skeleton -->
      <LoadingSpinner v-if="loading" label="Chargement du catalogue…" class="py-10" />

      <!-- Catalog by category -->
      <template v-else>
        <div v-for="cat in byCategory" :key="cat.name" class="card">
          <div class="flex items-center gap-2 mb-3">
            <span class="text-xs font-bold text-slate-300">{{ cat.name }}</span>
            <span class="text-xs text-slate-600">
              {{ cat.items.filter(i => i.cache_status === 'ok').length }}/{{ cat.items.length }} OK
            </span>
          </div>
          <div class="overflow-x-auto overflow-y-auto max-h-64">
            <table class="w-full text-xs">
              <thead class="sticky top-0 z-10 bg-slate-900">
                <tr class="text-left text-slate-500 border-b border-slate-800">
                  <th class="py-1.5 pr-4 font-medium">Sous-jacent</th>
                  <th class="py-1.5 pr-4 font-medium">Ticker</th>
                  <th class="py-1.5 pr-4 font-medium">Statut</th>
                  <th class="py-1.5 pr-4 font-medium">Dernière date</th>
                  <th class="py-1.5 pr-4 font-medium">Devise</th>
                  <th class="py-1.5 pr-3 font-medium text-right">Points</th>
                  <th class="py-1.5 font-medium"></th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="item in cat.items" :key="item.key"
                    class="border-b border-slate-800/40 last:border-0 hover:bg-slate-900/40 transition-colors">
                  <td class="py-2 pr-4 text-slate-200 font-medium whitespace-nowrap">{{ item.label }}</td>
                  <td class="py-2 pr-4 font-mono text-slate-400 whitespace-nowrap">{{ item.ticker }}</td>
                  <td class="py-2 pr-4">
                    <span v-if="item.loading" class="text-slate-500 animate-pulse">chargement…</span>
                    <span v-else-if="item.cache_status === 'ok'"
                          class="inline-block px-2 py-0.5 rounded-full text-[10px] font-semibold bg-green-900/50 text-green-400">OK</span>
                    <span v-else-if="item.cache_status === 'unqualified' || item.cache_status === 'stale'"
                          class="inline-block px-2 py-0.5 rounded-full text-[10px] font-semibold bg-amber-900/50 text-amber-400">Non qualifié</span>
                    <span v-else-if="item.cache_status === 'error'"
                          class="inline-block px-2 py-0.5 rounded-full text-[10px] font-semibold bg-red-900/50 text-red-400 cursor-help"
                          :title="item.error">Erreur</span>
                    <span v-else
                          class="inline-block px-2 py-0.5 rounded-full text-[10px] font-semibold bg-slate-800 text-slate-500">Manquant</span>
                    <div v-if="item.bases" class="mt-1 text-[10px] text-slate-500">
                      <div v-for="(basis, key) in item.bases" :key="key">
                        {{ key === 'adjusted' ? 'Ajusté' : 'Brut' }} : {{ basis.status }}
                        <span v-if="basis.freshness?.age_days != null"> · {{ basis.freshness.age_days }} j</span>
                        <span v-if="basis.long_gaps"> · {{ basis.long_gaps }} lacune(s)</span>
                        <div>{{ basis.date_min || '—' }} → {{ basis.date_max || '—' }} · {{ basis.rows || 0 }} cours</div>
                        <div>{{ basis.source?.history_scope === 'MAX_AVAILABLE_REQUESTED' ? 'Historique maximal demandé' : 'Cache partiel : maximum Yahoo non vérifié' }}</div>
                      </div>
                    </div>
                  </td>
                  <td class="py-2 pr-4 font-mono text-slate-400 whitespace-nowrap">{{ item.date_max || '—' }}</td>
                  <td class="py-2 pr-4 text-slate-500 whitespace-nowrap">{{ item.currency || '—' }}</td>
                  <td class="py-2 pr-3 text-slate-500 text-right whitespace-nowrap">
                    {{ item.rows > 0 ? item.rows.toLocaleString('fr-FR') : '—' }}
                  </td>
                  <td class="py-2">
                    <button class="btn-secondary text-[10px] px-2 py-1 whitespace-nowrap"
                            :disabled="item.loading || running || periodBusy"
                            @click="fetchOne(item)">↓ Fetch</button>
                  </td>
                </tr>
              </tbody>
            </table>
          </div>
        </div>
      </template>

    </main>
  </div>
</template>

<script setup>
import { ref, computed, onMounted } from 'vue'
import { RouterLink } from 'vue-router'
import { apiFetch } from '../utils/api.js'
import LoadingSpinner from '../components/ui/LoadingSpinner.vue'
import AlertMessage from '../components/ui/AlertMessage.vue'
import HelpTip from '../components/HelpTip.vue'

const items    = ref([])
const loading  = ref(true)
const running  = ref(false)
const error    = ref('')
const progress = ref({ done: 0, total: 0, current: '' })

const periodOptions = ref(null)
const periodTicker = ref('')
const periodStart = ref('')
const periodEnd = ref('')
const periodBusy = ref(false)
const periodError = ref('')
const periodResult = ref(null)

const fictionalSets = ref([])
const fictionalId = ref('')
const fictionalDay = ref('')
const fictionalValues = ref(null)
const fictionalError = ref('')
const fictional = computed(() => fictionalSets.value.find(item => item.id === fictionalId.value))
const fictionalFields = computed(() => fictional.value && Object.keys(fictional.value.series_versions).length)
const marketPercent = new Intl.NumberFormat('fr-FR', { style: 'percent', maximumFractionDigits: 4 })
const CATEGORY_ORDER = ['Indices US', 'Indices EU', 'Indices Asie', 'Actions US', 'Actions EU', 'Actions CH', 'Matières premières', 'Crypto']

const byCategory = computed(() => {
  const map = {}
  for (const item of items.value) {
    if (!map[item.category]) map[item.category] = []
    map[item.category].push(item)
  }
  return [...new Set([...CATEGORY_ORDER, ...Object.keys(map)])].filter(c => map[c]).map(c => ({ name: c, items: map[c] }))
})

const okCount      = computed(() => items.value.filter(i => i.cache_status === 'ok').length)
const missingCount = computed(() => items.value.filter(i => i.cache_status !== 'ok').length)

async function loadCatalog() {
  loading.value = true
  error.value = ''
  try {
    const res = await apiFetch('/api/admin/market-data')
    if (!res.ok) throw new Error((await res.json().catch(() => ({}))).detail || 'Erreur chargement')
    items.value = (await res.json()).map(i => ({ ...i, loading: false, error: '' }))
  } catch (e) {
    error.value = e.message
  } finally {
    loading.value = false
  }
}
onMounted(() => {
  void loadCatalog()
  void loadPeriodOptions()
  void loadFictionalSets()
})

async function loadFictionalSets() {
  try {
    const response = await apiFetch('/api/admin/market-data/scenarios')
    if (response.ok) fictionalSets.value = (await response.json()).items
  } catch {
    // Older backends can still show the observed market catalogue.
  }
}

function selectFictional() {
  fictionalDay.value = fictional.value?.start || ''
  void loadFictionalDay()
}

async function loadFictionalDay() {
  fictionalValues.value = null
  fictionalError.value = ''
  if (!fictionalFields.value || !fictionalDay.value) return
  const selection = fictional.value
  const day = fictionalDay.value
  const query = new URLSearchParams({ scenario_id: selection.id, version: selection.version, day })
  try {
    const response = await apiFetch('/api/admin/market-data/scenarios/observations?' + query)
    const result = await response.json()
    if (!response.ok) throw new Error(result.detail || 'Observations indisponibles')
    if (fictional.value?.id === selection.id && fictionalDay.value === day) fictionalValues.value = result.values
  } catch (failure) {
    if (fictional.value?.id === selection.id && fictionalDay.value === day) fictionalError.value = failure.message
  }
}

async function loadPeriodOptions() {
  try {
    const response = await apiFetch('/api/admin/market-data/refresh-period')
    if (response.ok) periodOptions.value = await response.json()
  } catch {
    // The historical catalogue remains available on backends without this profile.
  }
}

async function refreshPeriod() {
  if (periodBusy.value || running.value) return
  periodBusy.value = true
  periodError.value = ''
  periodResult.value = null
  try {
    const response = await apiFetch('/api/admin/market-data/refresh-period', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ ticker: periodTicker.value, start_date: periodStart.value, end_date: periodEnd.value || null }),
    })
    const result = await response.json()
    if (!response.ok) throw new Error(typeof result.detail === 'string' ? result.detail : 'Vérifie les dates choisies.')
    periodResult.value = result
    await loadCatalog()
  } catch (failure) {
    periodError.value = failure.message
  } finally {
    periodBusy.value = false
  }
}

async function fetchOne(item) {
  item.loading = true
  item.error = ''
  try {
    const res = await apiFetch('/api/admin/market-data/fetch', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ key: item.key, ticker: item.ticker }),
    })
    const data = await res.json().catch(() => ({}))
    if (!res.ok) {
      item.error = data.detail || 'Erreur'
      item.cache_status = 'error'
    } else {
      Object.assign(item, data)
      item.cache_status = data.consumer_available ? 'ok' : (data.cache_status || 'unqualified')
    }
  } catch (e) {
    item.error = e.message
    item.cache_status = 'error'
  } finally {
    item.loading = false
  }
}

async function batchFetch(targets) {
  if (!targets.length) return
  running.value = true
  progress.value = { done: 0, total: targets.length, current: '' }
  for (const item of targets) {
    progress.value.current = `${item.label} (${item.ticker})`
    await fetchOne(item)
    progress.value.done++
    if (progress.value.done < progress.value.total) {
      await new Promise(r => setTimeout(r, 400))
    }
  }
  running.value = false
}

function doLoadAll()        { batchFetch([...items.value]) }
function doRefreshMissing() { batchFetch(items.value.filter(i => i.cache_status !== 'ok')) }
</script>
