<template>
  <div class="hedge-chart" :style="{ height }">
    <canvas ref="canvas" role="img" :aria-label="label"></canvas>
  </div>
</template>

<script setup>
import { onBeforeUnmount, onMounted, ref, watch } from 'vue'
import {
  Chart, LineController, ScatterController, LineElement, PointElement, LinearScale,
  CategoryScale, Legend, Tooltip,
} from 'chart.js'
import { applyChartTheme } from '../charts/theme.js'

Chart.register(LineController, ScatterController, LineElement, PointElement, LinearScale, CategoryScale, Legend, Tooltip)
applyChartTheme(Chart)

const props = defineProps({
  label: { type: String, required: true },
  height: { type: String, default: '280px' },
  type: { type: String, default: 'line' },
  labels: { type: Array, default: () => [] },
  datasets: { type: Array, required: true },
  xLabel: { type: String, default: '' },
  yLabel: { type: String, default: '' },
})
const emit = defineEmits(['select'])
const canvas = ref()
let chart

function render() {
  chart?.destroy()
  const scatter = props.type === 'scatter'
  chart = new Chart(canvas.value, {
    type: props.type,
    data: {
      labels: [...props.labels],
      datasets: props.datasets.map(dataset => ({ ...dataset, data: dataset.data.map(value =>
        value && typeof value === 'object' ? { ...value } : value) })),
    },
    options: {
      responsive: true, maintainAspectRatio: false, animation: false,
      interaction: { intersect: scatter, mode: scatter ? 'nearest' : 'index' },
      normalized: !scatter,
      onClick: (_event, elements) => {
        if (!scatter && elements.length) emit('select', props.labels[elements[0].index])
      },
      plugins: {
        legend: { display: props.datasets.length > 1, position: 'bottom', labels: { usePointStyle: true, boxWidth: 7 } },
        tooltip: { callbacks: { label: context => {
          if (scatter) return `${context.raw.name} · coût ${context.parsed.x.toFixed(1)} pb · risque ${context.parsed.y.toFixed(1)} pb`
          const value = context.parsed.y
          return `${context.dataset.label} · ${value == null ? '—' : new Intl.NumberFormat('fr-FR', { maximumFractionDigits: 2 }).format(value)}`
        } } },
      },
      scales: {
        x: { grid: { display: false }, title: { display: !!props.xLabel, text: props.xLabel }, ticks: { maxTicksLimit: 7, maxRotation: 0 } },
        y: { title: { display: !!props.yLabel, text: props.yLabel }, ticks: { maxTicksLimit: 6 } },
      },
    },
  })
}

onMounted(render)
watch(() => [props.type, props.labels, props.datasets, props.xLabel, props.yLabel], render, { flush: 'post' })
onBeforeUnmount(() => chart?.destroy())
</script>

<style scoped>
.hedge-chart { position: relative; min-width: 0; width: 100%; }
</style>
