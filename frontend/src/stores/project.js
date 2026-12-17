import { defineStore } from 'pinia'

const STORAGE_KEY = 'uitest_last_project_id'
// 用 sessionStorage（与 request.js 的 CSRF 缓存同惯例；vitest 环境无 localStorage）
// 隐私模式下取值会抛错，模块级直接拿 sessionStorage 会让 store 初始化失败，故逐次安全访问。
const storage = {
  get() {
    try {
      return sessionStorage.getItem(STORAGE_KEY)
    } catch {
      return null
    }
  },
  set(value) {
    try {
      sessionStorage.setItem(STORAGE_KEY, value)
    } catch {
      // 存储不可用：仅内存生效
    }
  },
  remove() {
    try {
      sessionStorage.removeItem(STORAGE_KEY)
    } catch {
      // 同上
    }
  },
}

/**
 * 项目上下文 store：记录最近进入的项目 ID（sessionStorage 持久化，随标签页会话存续）。
 * 用途：无项目上下文的页面（如项目列表页）侧栏菜单可指向最近项目，
 * 避免链接到不存在的路由（/ui-auto/cases 等无 projectId 路径会命中 catch-all 回门户）。
 */
export const useProjectStore = defineStore('project', {
  state: () => ({
    lastProjectId: Number(storage.get()) || null,
  }),
  actions: {
    setLastProject(id) {
      this.lastProjectId = id
      storage.set(String(id))
    },
    clearLastProject() {
      this.lastProjectId = null
      storage.remove()
    },
  },
})
