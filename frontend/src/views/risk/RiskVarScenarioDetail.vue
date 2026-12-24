<template>
  <div class="grid grid-cols-1 lg:grid-cols-2 gap-3 items-start">
    <div v-if="hasFx" class="table-shell p-2 text-xs">
      <strong>Chocs de change</strong>
      <ul>
        <li v-for="(pct, currency) in scenario.fx_pct" :key="currency">
          {{ currency }}/EUR <SensitiveValue>{{ signed(pct) }} %</SensitiveValue>
        </li>
      </ul>
      <SensitiveValue v-if="scenario.start_date">{{ scenario.start_date }} → {{ scenario.end_date }}</SensitiveValue>
    </div>
    <div class="overflow-x-auto table-shell">
      <table v-if="scenario.shocks?.length" class="w-full text-xs">
        <caption class="text-left py-1 font-semibold">Chocs par sous-jacent</caption>
        <thead><tr><th>Sous-jacent</th><th>Spot (%)</th><th>Vol (pts)</th></tr></thead>
        <tbody>
          <tr v-for="(shock, index) in scenario.shocks" :key="shock.ticker">
            <td><SensitiveValue :placeholder="`Sous-jacent ${index + 1}`">{{ shock.name }} ({{ shock.ticker }})</SensitiveValue></td>
            <td class="font-mono" :class="tone(shock.spot_pct)"><SensitiveValue>{{ signed(shock.spot_pct) }}</SensitiveValue></td>
            <td class="font-mono" :class="tone(shock.vol_pts)"><SensitiveValue>{{ signed(shock.vol_pts) }}</SensitiveValue></td>
          </tr>
        </tbody>
      </table>
      <p v-else class="p-2 text-slate-400">{{ scenario.shocks ? 'Aucun sous-jacent dans le périmètre.' : 'Chocs par sous-jacent indisponibles dans cette archive.' }}</p>
    </div>
    <div class="overflow-x-auto table-shell">
      <table class="w-full text-xs">
        <caption class="text-left py-1 font-semibold">Pertes par deal</caption>
        <thead><tr><th>Deal</th><th>ΔMtM (EUR)</th><th v-if="hasFx">Dont change (EUR)
          <HelpTip text="Écart de change appliqué à la valeur sous choc." /></th></tr></thead>
        <tbody>
          <tr v-for="(deal, index) in scenario.deal_impacts" :key="deal.deal_id">
            <td class="break-all"><SensitiveValue :placeholder="`Deal ${index + 1}`">
              <DealReferenceLink :deal-id="deal.deal_id" :reference="deal.reference" />
            </SensitiveValue></td>
            <td class="font-mono whitespace-nowrap" :class="tone(deal.delta_eur)"><SensitiveValue>{{ signed(deal.delta_eur) }}</SensitiveValue></td>
            <td v-if="hasFx" class="font-mono whitespace-nowrap" :class="tone(deal.fx_delta_eur)">
              <SensitiveValue>{{ signed(deal.fx_delta_eur) }}</SensitiveValue>
            </td>
          </tr>
        </tbody>
      </table>
    </div>
  </div>
</template>

<script setup>
import DealReferenceLink from '../../components/DealReferenceLink.vue'
import HelpTip from '../../components/HelpTip.vue'
import SensitiveValue from '../../components/SensitiveValue.vue'
import { computed } from 'vue'
import { formatNumber } from '../../utils/format.js'
import { useDemoModeStore } from '../../stores/demoMode.js'

const props = defineProps({ scenario: { type: Object, required: true } })
const hasFx = computed(() => Object.keys(props.scenario.fx_pct ?? {}).length > 0)

const demo = useDemoModeStore()

function tone(value) {
  if (demo.enabled) return ''
  return value < 0 ? 'text-red-500' : value > 0 ? 'text-emerald-500' : ''
}

function signed(value) {
  return `${value > 0 ? '+' : ''}${formatNumber(value)}`
}
</script>
