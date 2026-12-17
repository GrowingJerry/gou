import request from './request'

const root = project => `/mgmt/${encodeURIComponent(project)}/delivery/`
const submission = (project, id) => `${root(project)}submissions/${encodeURIComponent(id)}/`
const config = { silent: true }
const data = call => call.then(response => response.data)

export const loadDelivery = (project, page = 1) => data(request.get(root(project), { ...config, params: { page } }))
export const getSubmission = (project, id) => data(request.get(submission(project, id), config))
export const saveRepository = (project, body) => data(request.post(`${root(project)}repositories/`, body, config))
export const saveEnvironment = (project, body) => data(request.post(`${root(project)}environments/`, body, config))
export const createSubmission = (project, body) => data(request.post(`${root(project)}submissions/`, body, config))
export const actOnSubmission = (project, id, action, body) => data(request.post(`${submission(project, id)}${encodeURIComponent(action)}/`, body, config))
export const repositoryWebhook = (project, id) => `${window.location.origin}/api/v1${root(project)}repositories/${encodeURIComponent(id)}/webhook/`
export const repositoryCallback = (project, id) => `${window.location.origin}/api/v1${root(project)}repositories/${encodeURIComponent(id)}/callback/`
