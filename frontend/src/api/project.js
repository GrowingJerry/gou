import request from './request'

export const getProjects = (params) =>
  request.get('/ui/projects/', { params })

export const createProject = (data) =>
  request.post('/ui/projects/', data)

export const updateProject = (id, data) =>
  request.put(`/ui/projects/${id}/`, data)

export const transferProjectOwner = (id, username) =>
  request.put(`/ui/projects/${id}/owner/`, { username })

export const deleteProject = (id) =>
  request.delete(`/ui/projects/${id}/`)

export const getProjectDetail = (id, config = {}) =>
  request.get(`/ui/projects/${id}/`, config)

// US-NAV-01：切换器数据源（成员可见项目集，行内无 env_vars；keyword/page/page_size 透传）
export const getAccessibleProjects = (params = {}, config = {}) =>
  request.get('/ui/projects/', { ...config, params: { scope: 'accessible', ...params } })

// US-NAV-01：项目壳元数据（成员安全字段；壳自行分流 403/404，不弹全局 toast）
export const getProjectMeta = (id, config = {}) =>
  request.get(`/ui/projects/${id}/meta/`, { silent: true, skipAuthRedirect: true, ...config })

// US-NAV-01：项目级健康快照（失败由概览页灰态消化，不弹全局 toast）
export const getProjectOverview = (id, config = {}) =>
  request.get(`/ui/projects/${id}/overview/`, { silent: true, ...config })

// 项目成员：主管维护普通用户与项目的参与关系（成员关系不含项目内角色）
export const getProjectMembers = (id, config = {}) =>
  request.get(`/ui/projects/${id}/members/`, config)

export const addProjectMembers = (id, userIds) =>
  request.post(`/ui/projects/${id}/members/`, { user_ids: userIds })

export const removeProjectMember = (id, userId) =>
  request.delete(`/ui/projects/${id}/members/${userId}/`)

// US-NAV-02 B2：跨项目汇总大屏（keyword 只过滤 projects 数组，KPI 恒全量；失败由大屏降级条消化）
export const getGlobalOverview = (keyword, config = {}) =>
  request.get('/ui/overview/', {
    silent: true,
    ...config,
    params: keyword ? { keyword } : {},
  })
