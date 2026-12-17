import request, { setCsrfToken } from './request'

// 获取并缓存 CSRF token（masked 64 位，供后续请求头使用）
export const getCsrfToken = async (options) => {
  const res = await request.get('/auth/csrf/', options)
  setCsrfToken(res.data.csrfToken)
  return res
}

export const login = (username, password) =>
  request.post('/auth/login/', { username, password }, { silent: true, skipAuthRedirect: true })

export const logout = () => request.post('/auth/logout/')

// 探测型请求：未登录时返回 403 属正常，跳过全局跳登录（由调用方处理）
export const getCurrentUser = (options) => request.get('/auth/me/', { ...options, skipAuthRedirect: true })

export const register = (username, password, email = '') =>
  request.post('/auth/register/', { username, password, email })

const usersPath = '/auth/users/'

export const listUsers = (includeInactive = false) =>
  request.get(usersPath, { silent: true, params: includeInactive ? { include_inactive: '1' } : {} })

export const createUser = ({ username, password, role, email = '' }) =>
  request.post(usersPath, { username, password, role, email }, { silent: true })

export const updateUser = (id, data) =>
  request.patch(`${usersPath}${id}/`, data, { silent: true })

export const deleteUser = (id) => request.delete(`${usersPath}${id}/`, { silent: true })

export const resetUserPassword = (id) =>
  request.post(`${usersPath}${id}/reset-password/`, {}, { silent: true })

export const toggleUserActive = (id, isActive) =>
  request.post(`${usersPath}${id}/toggle-active/`, { is_active: isActive }, { silent: true })

export const changePassword = (oldPassword, newPassword) =>
  request.post('/auth/change-password/', { old_password: oldPassword, new_password: newPassword }, { silent: true })
