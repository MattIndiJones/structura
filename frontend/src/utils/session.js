// Browser sessions belong to a tab. Never import the former shared token.
export function sessionToken() { return sessionStorage.getItem('auth_token') }
/** Expiry of a token, in ms since the epoch, read from its own claims. */
export function tokenExpiry(token) {
  try {
    const claims = JSON.parse(atob(String(token).split('.')[1].replace(/-/g, '+').replace(/_/g, '/')))
    return Number.isFinite(claims.exp) ? claims.exp * 1000 : null
  } catch { return null }
}
/** A renewed token for the same session: the requests in flight stay. */
export function replaceSessionToken(token) { sessionStorage.setItem('auth_token', token) }
export function sessionInstallation() {
  try { return JSON.parse(sessionStorage.getItem('auth_installation') || 'null') } catch { return null }
}
const LOOPBACK_HOSTS = new Set(['127.0.0.1', 'localhost', '[::1]'])
/** The page comes from this PC. Published through the Cloudflare tunnel, it
 * comes from a public address instead (no location at all: not a browser). */
export function servedLocally(hostname = globalThis.location?.hostname) {
  return hostname === undefined || LOOPBACK_HOSTS.has(hostname)
}
export function installationUrl(installation) {
  if (!installation) return ''
  if (!/^http:\/\/127\.0\.0\.1:\d{4,5}$/.test(installation.url || '')) throw new Error('Adresse d’installation invalide.')
  // 127.0.0.1 is this PC only. A published page reaches nothing but the
  // installation that served it, at its own origin; the server checks that
  // the session belongs to it (token issuer and audience).
  return servedLocally() ? installation.url : ''
}
export function sessionUrl(path) { return installationUrl(sessionInstallation()) + path }
export function portalFetch(path, options = {}) {
  if (!String(path).startsWith('/api/platform/')) throw new Error('Chemin du portail invalide.')
  return fetch(path, options)
}
let epoch = 0
const pending = new Set()
export function cancelSessionRequests() {
  epoch++
  for (const controller of pending) controller.abort()
  pending.clear()
}
export async function sessionFetch(path, options = {}) {
  if (!String(path).startsWith('/api/') && path !== '/health') throw new Error('Chemin API invalide.')
  const version = epoch, controller = new AbortController()
  pending.add(controller)
  const abort = () => controller.abort()
  options.signal?.addEventListener('abort', abort, { once: true })
  if (options.signal?.aborted) controller.abort()
  try {
    const response = await fetch(sessionUrl(path), { ...options, signal: controller.signal })
    if (version !== epoch) throw new DOMException('Le contexte a changé.', 'AbortError')
    return response
  } finally {
    pending.delete(controller)
    options.signal?.removeEventListener('abort', abort)
  }
}
export function saveSession(token, installation) {
  cancelSessionRequests()
  sessionStorage.setItem('auth_token', token)
  if (installation) sessionStorage.setItem('auth_installation', JSON.stringify(installation))
  else sessionStorage.removeItem('auth_installation')
  localStorage.removeItem('auth_token')
}
export function clearSession() {
  cancelSessionRequests()
  sessionStorage.removeItem('auth_token')
  sessionStorage.removeItem('auth_installation')
  sessionStorage.removeItem('development_admin_token')
  localStorage.removeItem('auth_token')
}
