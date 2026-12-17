// #64 列表页偏好持久化（按页键 localStorage；偏好族统一走 localStorage 先例——
// uitest_project_view_mode / ui-auto.stepViewMode，不上服务端用户配置）
// 用法：pageSize/搜索词初始化时 getListPref 读，变化时 setListPref 写。
const NS = 'uitest_list_prefs'

const readAll = () => {
  try {
    return JSON.parse(localStorage.getItem(NS) || '{}') || {}
  } catch {
    return {}
  }
}

export const getListPref = (page, key, fallback) => {
  const v = readAll()[page]?.[key]
  return v === undefined || v === null ? fallback : v
}

export const setListPref = (page, key, value) => {
  try {
    const all = readAll()
    all[page] = { ...(all[page] || {}), [key]: value }
    localStorage.setItem(NS, JSON.stringify(all))
  } catch {
    // localStorage 不可用（无痕等）时静默降级为不持久
  }
}

export const cleanupLegacyProjectPrefs = () => {
  try {
    const all = readAll()
    if (all && typeof all === 'object' && !Array.isArray(all) && 'projects' in all) {
      delete all.projects
      localStorage.setItem(NS, JSON.stringify(all))
    }
    localStorage.removeItem('uitest_project_view_mode')
  } catch {
    // 存储不可用时不影响启动
  }
}
