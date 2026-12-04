<template>
  <div class="flex flex-wrap items-center gap-2">
    <button class="btn-secondary btn-sm" type="button" :disabled="busy" @click="download">
      {{ busy ? 'Préparation du classeur…' : 'Exporter en Excel' }}
    </button>
    <span v-if="error" class="text-red-500 font-normal" role="alert">{{ error }}</span>
  </div>
</template>

<script setup>
import { onUnmounted, ref } from 'vue'
import { apiErrorMessage, apiFetch } from '../../utils/api.js'

const props = defineProps({ batchId: [Number, String] })
const busy = ref(false)
const error = ref('')
let request

async function download() {
  request = new AbortController()
  busy.value = true
  error.value = ''
  const unavailable = 'L’export Excel n’a pas pu être préparé.'
  try {
    const response = await apiFetch(`/api/portfolios/var/${props.batchId}/es-export`, { signal: request.signal })
    if (!response.ok) throw new Error(apiErrorMessage(await response.json().catch(() => null), unavailable))
    const blob = await response.blob()
    if (request.signal.aborted) return
    const url = URL.createObjectURL(blob)
    const link = document.createElement('a')
    link.href = url
    link.download = response.headers.get('Content-Disposition')?.match(/filename="([A-Za-z0-9.-]+\.xlsx)"/i)?.[1]
      || `VaR-ES-${props.batchId}.xlsx`
    link.click()
    URL.revokeObjectURL(url)
  } catch (failure) {
    if (!request.signal.aborted) error.value = failure.message || unavailable
  } finally { busy.value = false }
}

onUnmounted(() => request?.abort())
</script>
