import request from './request'

const root = project => `/mgmt/${encodeURIComponent(project)}/factory/`
const get = (project, path, page) => request.get(root(project) + path, {
  silent: true, params: page ? { page } : undefined,
}).then(response => response.data)
const post = (project, path, body, timeout = 12000) => request.post(root(project) + path, body, {
  silent: true, timeout,
}).then(response => response.data)

export const listTemplates = (project, page = 1) => get(project, 'templates/', page)
export const listVersions = (project, id, page = 1) => get(project, `templates/${id}/versions/`, page)
export const getVersion = (project, id) => get(project, `versions/${id}/`)
export const generateSamples = (project, body) => post(project, 'generate/', body)
export const saveTemplate = (project, id, body) => post(project, id ? `templates/${id}/versions/` : 'templates/', body)
export const listRecipes = (project, page = 1) => get(project, 'recipes/', page)
export const listPresets = project => get(project, 'presets/')
export const getRecipe = (project, id) => get(project, `recipes/${id}/`)
export const saveRecipe = (project, body) => post(project, 'recipes/', body)
export const previewInputs = (project, selection) => post(project, 'preview/', selection)
export const listRuns = (project, page = 1) => get(project, 'runs/', page)
export const getRun = (project, id) => get(project, `runs/${id}/`)
export const createRun = (project, body) => post(project, 'runs/', body, 100000)
export const changeRun = (project, id, action, body = {}) => post(project, `runs/${id}/${action}/`, body, 100000)
