import { afterEach, expect, it, vi } from 'vitest'
import { createRenderer, nextTick, ssrContextKey } from 'vue'
import { createPinia, setActivePinia } from 'pinia'
import DocumentationView from './DocumentationView.vue'

const renderer = createRenderer({createComment: () => ({}), insert(){}, remove(){}, parentNode(){}, nextSibling(){}})
const reply = data => ({ok: true, json: async () => data, blob: async () => new Blob(['%PDF'])})

let app
afterEach(() => {
  app?.unmount()
  vi.unstubAllGlobals()
})

it('archive le Term Sheet du booking sélectionné puis télécharge les octets conservés', async () => {
  const deal = {id: 4, reference: 'TÉMOIN-TS', contract_version: 2, product_terms_version: 3}
  const archived = {id: 23, filename: 'term-sheet.pdf', title: 'TÉMOIN-TS v2', doc_type: 'termsheet_final'}
  const click = vi.fn()
  setActivePinia(createPinia())
  localStorage.clear()
  vi.stubGlobal('window', {addEventListener(){}, removeEventListener(){}})
  vi.stubGlobal('document', {createElement: () => ({click, remove(){}}), body: {appendChild(){}}})
  vi.stubGlobal('URL', class extends URL {
    static createObjectURL() { return 'blob:term-sheet' }
    static revokeObjectURL() { }
  })
  vi.stubGlobal('fetch', vi.fn(async url => {
    if (url === '/api/deals') return reply([deal])
    if (url === '/api/documents/final-terms') return reply(archived)
    return reply([])
  }))
  let state
  app = renderer.createApp({setup(props, context) {
    state = DocumentationView.setup(props, context)
    return () => null
  }})
  app.provide(ssrContextKey, {modules: new Set()})
  app.mount({})
  for (let frame = 0; frame < 20; frame += 1) await nextTick()
  state.selectedDealForTs.value = deal.id
  state.activeSection.value = 'generator'
  await state.generateFinalTerms()

  expect(fetch).toHaveBeenCalledWith('/api/documents/final-terms', expect.objectContaining({
    method: 'POST', body: JSON.stringify({deal_id: 4, expected_contract_version: 2, expected_product_terms_version: 3}),
  }))
  expect(state.activeSection.value).toBe('library')
  expect(state.filteredDocs.value).toEqual([archived])
  expect(click).toHaveBeenCalledTimes(1)
  await state.openStoredDocument(archived)
  expect(fetch.mock.calls.filter(([url]) => url === '/api/documents/23/download')).toHaveLength(2)
  expect(click).toHaveBeenCalledTimes(2)
})
