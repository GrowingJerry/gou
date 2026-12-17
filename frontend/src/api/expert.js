import request from './request'
import { newRequestKey } from './platform'

const url = (project, path) => `/mgmt/${project}/expert/${path}/`
const get = (project, path, params, signal) =>
  request.get(url(project, path), { params, signal, silent: true }).then(response => response.data)
const unconfirmed = new Map()

async function post(project, path, data) {
  const signature = JSON.stringify([project, path, data])
  const previous = unconfirmed.get(signature)
  const key = previous || newRequestKey()
  const readReceipt = () => get(project, `receipts/${key}`, {})
  if (previous && (await readReceipt()).confirmed) {
    unconfirmed.delete(signature)
    return { already_saved: true }
  }
  unconfirmed.set(signature, key)
  try {
    const response = await request.post(url(project, path), data, { silent: true, headers: { 'Idempotency-Key': key } })
    unconfirmed.delete(signature)
    return response.data
  } catch (error) {
    if (error.response && error.response.status < 500) {
      unconfirmed.delete(signature)
      throw error
    }
    if ((await readReceipt().catch(() => null))?.confirmed) {
      unconfirmed.delete(signature)
      return { already_saved: true }
    }
    throw new Error('提交结果尚未确认。请保留填写内容并重试，系统会先核对原回执。')
  }
}

export const listOpinions = (project, signal) => get(project, 'opinions', {}, signal)
export const listMaterials = (project, params, signal) => get(project, 'materials', params, signal)
export const getReviewEligibility = (project, params, signal) => get(project, 'review-eligibility', params, signal)
export const getOpinion = (project, id, revision, signal) => get(project, `opinions/${id}`, { revision }, signal)
export const createOpinion = (project, data) => post(project, 'opinions', data)
export const reviseOpinion = (project, id, data) => post(project, `opinions/${id}/revisions`, data)
export const reviewOpinion = (project, id, data) => post(project, `opinions/${id}/reviews`, data)
export const linkAction = (project, id, data) => post(project, `opinions/${id}/links`, data)
export const groupOpinions = (project, data) => post(project, 'conflicts', data)
export const listSources = (project, signal) => get(project, 'sources', {}, signal)
export const listTargets = (project, kind, signal) => get(project, 'targets', { kind }, signal)
export const listAssets = (project, params, signal) => get(project, 'assets', params, signal)
export const getAsset = (project, id, revision, signal) => get(project, `assets/${id}`, { revision }, signal)
export const createAsset = (project, data) => post(project, 'assets', data)
export const reviseAsset = (project, id, data) => post(project, `assets/${id}/versions`, data)
export const getRecommendations = (project, context, params = {}, signal) =>
  get(project, 'recommendations', { ...params, context }, signal)
export const listImpacts = (project, signal) => get(project, 'impacts', {}, signal)
export const resolveImpact = (project, id, data) => post(project, `impacts/${id}/resolve`, data)
