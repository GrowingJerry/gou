import { defineStore } from 'pinia'

import { RETURN_TARGET } from '../router/nav'

/**
 * US-NAV-01 导航壳状态：项目 meta 缓存、切换代次、返回目标与不可用标记。
 * 代次在切换项目时 +1：子页可据此丢弃上一项目的在途响应，壳按 key 强制重挂载。
 */
export const useShellStore = defineStore('shell', {
  state: () => ({
    metaCache: {},
    unavailable: {},
    generation: 0,
    returnTarget: RETURN_TARGET,
  }),
  getters: {
    metaOf: (state) => (projectId) => state.metaCache[String(projectId)] || null,
    unavailableReasonOf: (state) => (projectId) => state.unavailable[String(projectId)] || null,
    isProjectUnavailable: (state) => (projectId) => Boolean(state.unavailable[String(projectId)]),
  },
  actions: {
    setMeta(projectId, meta) {
      const key = String(projectId)
      this.metaCache[key] = meta
      delete this.unavailable[key]
    },
    markUnavailable(projectId, reason) {
      const key = String(projectId)
      this.unavailable[key] = reason
      delete this.metaCache[key]
    },
    clearProject(projectId) {
      const key = String(projectId)
      delete this.metaCache[key]
      delete this.unavailable[key]
    },
    clearAll() {
      this.metaCache = {}
      this.unavailable = {}
    },
    bumpGeneration() {
      this.generation += 1
    },
  },
})
