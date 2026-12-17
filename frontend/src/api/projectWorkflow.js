import request from './request'

const base = '/mgmt/pm/'
const config = { silent: true }
const jsonConfig = { ...config, headers: { 'Content-Type': 'application/json' } }
async function data(call) {
  try { return (await call).data }
  catch (err) {
    if (err.response?.data?.message) err.message = err.response.data.message
    throw err
  }
}
export const loadWorkflow = () => data(request.get(base, config))
export function sendWorkflow(command, files = []) {
  // Serialize the business field `prototype` before Axios merges request options.
  const json = JSON.stringify(command)
  if (files.length) {
    const body = new FormData()
    body.append('command', json)
    body.append('attachment', files[0])
    return data(request.post(`${base}commands/`, body, config))
  }
  return data(request.post(`${base}commands/`, json, jsonConfig))
}
export const backupWorkflow = () => data(request.get(`${base}backup/`, config))
export const restoreWorkflow = (backup, model) => data(request.post(`${base}restore/`, JSON.stringify({
  backup, expectedRevisions: Object.fromEntries(model.projects.map(p => [p.id, p.revision])),
}), jsonConfig))
export async function workflowFile(id, project) {
  const response = await fetch(`/api/v1${base}${encodeURIComponent(project)}/attachments/${encodeURIComponent(id)}/`, { credentials: 'same-origin' })
  if (!response.ok) throw new Error((await response.json().catch(() => ({}))).message || '附件读取失败，请重试。')
  const header = response.headers.get('content-disposition') || ''
  const encoded = /filename\*=utf-8''([^;]+)/i.exec(header)?.[1]
  return { blob: await response.blob(), name: encoded ? decodeURIComponent(encoded) : /filename="([^"]+)"/.exec(header)?.[1] || '证据附件' }
}
