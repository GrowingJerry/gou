import request from './request'

const root = project => `/mgmt/${encodeURIComponent(project)}/contracts/`
const data = call => call.then(response => response.data)
const query = submission => submission ? { submission } : undefined
const get = (project, path, submission) => data(request.get(root(project) + path, { params: query(submission), silent: true }))
const post = (project, path, body, timeout = 12000, headers) => data(request.post(root(project) + path, body, { timeout, headers, silent: true }))

export const catalog = (project, submission) => get(project, '', submission)
export const listImports = (project, submission) => get(project, 'imports/', submission)
export const getImport = (project, id) => get(project, `imports/${id}/`)
export const previewImport = (project, body) => post(project, 'imports/', body, 65000)
export const applyImport = (project, id, body) => post(project, `imports/${id}/apply/`, body)
export const operationSamples = (project, id, submission) => get(project, `operations/${id}/samples/`, submission)
export const listScenarios = project => get(project, 'scenarios/')
export const saveScenario = (project, id, body) => id
  ? data(request.patch(`${root(project)}scenarios/${id}/`, body, { silent: true }))
  : post(project, 'scenarios/', body)
export const previewRun = (project, id, body) => post(project, `scenarios/${id}/runs/preview/`, body)
export const executeRun = (project, id, body, key) => post(project, `scenarios/${id}/runs/`, body, 140000, { 'Idempotency-Key': key })
export const listRuns = (project, submission) => get(project, 'runs/', submission)
export const getRun = (project, id) => get(project, `runs/${id}/`)
