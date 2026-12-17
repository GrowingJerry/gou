import request from './request'
const url = (project, key) => `/mgmt/${project}/${key}/`

export const getConfigHealth = (config = {}) =>
  request.get('/core/health/config/', { silent: true, ...config }).then((r) => r.data)

export const list = (project, key, params) =>
  request.get(url(project, key), { params }).then((r) => r.data)
export const getRecord = (project, key, id, params) =>
  request.get(`${url(project, key)}${id}/`, { params, silent: true }).then((r) => r.data)
export const save = (project, key, id, body) =>
  id
    ? request.patch(`${url(project, key)}${id}/`, body)
    : request.post(url(project, key), body)
export const remove = (project, key, id) =>
  request.delete(`${url(project, key)}${id}/`)

export const getNotificationPreferences = () =>
  request.get('/mgmt/notification-preferences/', { silent: true }).then((r) => r.data)
export const saveNotificationPreferences = (mode) =>
  request.patch('/mgmt/notification-preferences/', { mode }, { silent: true }).then((r) => r.data)

export const workspace = (params) =>
  request.get('/mgmt/workspace/', { params, silent: true }).then((r) => r.data)
export const workLog = (project, id) => getRecord(project, 'work-logs', id)
export const taskWorkLogs = (project, id, page = 1) =>
  request.get(url(project, `todos/${id}/work-logs`), { params: { page }, silent: true }).then((r) => r.data)
export const createWorkLog = (project, body, key) =>
  request.post(url(project, 'work-logs'), body, {
    headers: { 'Idempotency-Key': key }, silent: true,
  }).then((r) => r.data)
export const updateWorkLog = (project, id, body) =>
  request.patch(url(project, `work-logs/${id}`), body, { silent: true }).then((r) => r.data)
const awaiting = new Map()
function storeKey(signature, value) {
  if (value) awaiting.set(signature, value)
  else awaiting.delete(signature)
  try {
    if (value) sessionStorage.setItem(`quality-action:${signature}`, value)
    else sessionStorage.removeItem(`quality-action:${signature}`)
  } catch {}
}

function existingKey(signature) {
  try {
    return awaiting.get(signature) || sessionStorage.getItem(`quality-action:${signature}`)
  } catch {
    return awaiting.get(signature)
  }
}

export function newRequestKey() {
  const bytes = globalThis.crypto.getRandomValues(new Uint8Array(16))
  bytes[6] = (bytes[6] & 15) | 64
  bytes[8] = (bytes[8] & 63) | 128
  const hex = Array.from(bytes, value => value.toString(16).padStart(2, '0')).join('')
  return [hex.slice(0, 8), hex.slice(8, 12), hex.slice(12, 16), hex.slice(16, 20), hex.slice(20)].join('-')
}
const linkedRequests = new Map()
export function run(project, action, body) {
  if (action === 'complete') return request.post(url(project, `actions/${action}`), body, { silent: true })
  const signature = JSON.stringify([project, action, body])
  const linked = action === 'perf' && !!body.upstream
  if (linked && linkedRequests.has(signature)) return linkedRequests.get(signature)
  const send = async () => {
    const key = existingKey(signature) || newRequestKey()
    storeKey(signature, key)
    try {
      const result = await request.post(url(project, `actions/${action}`), body, {
        headers: { 'Idempotency-Key': key }, silent: true,
      })
      // 联动重开时核对同一份回执；独立操作仍可重新执行。
      if (!linked) storeKey(signature, null)
      return result
    } catch (e) {
      const status = e.response?.status
      if ((status && status < 500 && !e.response?.data?.data?.state) || (!linked && e.response?.data?.code === 502))
        storeKey(signature, null)
      throw e
    }
  }
  if (!linked) return send()
  const pending = send().finally(() => linkedRequests.delete(signature))
  linkedRequests.set(signature, pending)
  return pending
}
export const assistanceStatus = (project, signal) =>
  request.get(url(project, 'assistance'), { signal, silent: true, timeout: 5000 }).then(r => r.data)
export const analyzeCases = (project, body, signal) =>
  request.post(url(project, 'assistance'), body, { signal, silent: true, timeout: 55000 }).then(r => r.data)
export const decideSuggestion = (project, body) =>
  request.post(url(project, 'assistance/decisions'), body, { silent: true, timeout: 10000 }).then(r => r.data)

export const documentRevision = (project, id, revision) =>
  request
    .get(url(project, `documents/${id}/revision`), { params: { revision }, silent: true })
    .then((r) => r.data)

export async function optionsAll(project, kind) {
  const first = await list(project, kind, { page: 1 })
  const all = [...first.results]
  for (let n = 2; all.length < first.total; n++) {
    const next = await list(project, kind, { page: n })
    if (!next.results.length) break
    all.push(...next.results)
  }
  return all
}

export const documentIntegrationEntry = (signal) =>
  request.get('/mgmt/integrations/tdsp/entry/', { signal, silent: true, timeout: 5000 }).then(r => r.data)
export const integrationList = (project, source, params, signal) =>
  request.get(url(project, `integrations/${source}`), { params, signal, silent: true, timeout: 10000 }).then(r => r.data)
export const zentaoCase = (project, id, page) =>
  request.get(url(project, `integrations/zentao/${id}/case`), { params: { page }, silent: true, timeout: 16000 }).then(r => r.data)
export const integrationRevision = (project, id, revision, signal) =>
  request.get(url(project, `integrations/tdsp/${id}/revision`), { params: { revision }, signal, silent: true, timeout: 10000 }).then(r => r.data)

export function importKnowledge(project, action, file, category, token, options) {
  const form = new FormData()
  form.append('file', file)
  form.append('category', category || '')
  if (token) form.append('token', token)
  return request.post(url(project, `knowledge/import/${action}`), form, { ...options, silent: true }).then(r => r.data)
}
