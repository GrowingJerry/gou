import request from './request'

// US-AGENT-03：Agent 端点挂在 /api/agent/（不经共享实例的 /api/v1 前缀），故逐请求覆盖 baseURL
const AGENT_BASE = '/api/agent'
const NO_PREFIX = { baseURL: '' }

// 项目内 Agent 列表（分页）；params 可带 page/page_size/user_id
export const listAgents = (projectId, params = {}, config = {}) =>
  request.get(`${AGENT_BASE}/`, {
    ...NO_PREFIX,
    ...config,
    params: { project_id: projectId, ...params },
  })

export const getAgent = (agentId) =>
  request.get(`${AGENT_BASE}/${agentId}/`, NO_PREFIX)

// 生成一次性绑定码（30 分钟有效）；name_hint 可选，platform 决定启动器
export const createBindCode = (projectId, nameHint, platform = 'windows-x64') =>
  request.post(`${AGENT_BASE}/bind-code/`, {
    project_id: projectId,
    platform,
    ...(nameHint ? { name_hint: nameHint } : {}),
  }, NO_PREFIX)

// 吊销：清令牌 + 置 offline + 断开活跃 WS（跨项目 404、非成员 403 由后端统一给出）
export const revokeAgent = (agentId) =>
  request.post(`${AGENT_BASE}/${agentId}/revoke/`, null, NO_PREFIX)
