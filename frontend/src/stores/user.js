import { defineStore } from 'pinia'
import { ElMessage } from 'element-plus'

import { AUTH_STATE } from '../api/request'
import { getCsrfToken, getCurrentUser, login as apiLogin, logout as apiLogout } from '../api/auth'

export const useUserStore = defineStore('user', {
  state: () => ({
    user: null,
    isLoggedIn: false,
  }),
  getters: {
    canManageUsers: (state) => state.isLoggedIn && state.user?.can_manage_users === true,
  },
  actions: {
    async fetchCurrentUser(options) {
      try {
        const res = await getCurrentUser(options)
        this.user = res.data
        this.isLoggedIn = true
      } catch (e) {
        const status = e?.response?.status
        // 只有明确未登录（401/403）才清空用户态；网络错误/5xx/超时无法判定，
        // 保留已有 user，避免把已登录用户误踢回登录页，由调用方按错误态重试
        const anonymous = status === 401 || status === 403
        if (anonymous) {
          this.user = null
          this.isLoggedIn = false
        }
        if (e && typeof e === 'object') {
          e.__authState = anonymous ? AUTH_STATE.anonymous : AUTH_STATE.unknown
        }
        throw e
      }
    },
    async login(username, password) {
      const options = { silent: true, skipAuthRedirect: true }
      await getCsrfToken(options)
      await apiLogin(username, password)
      await getCsrfToken(options)  // 登录后刷新轮换的 CSRF token
      await this.fetchCurrentUser(options)
      ElMessage.success('登录成功')
    },
    async logout() {
      try {
        await getCsrfToken()  // 登出前刷新 masked token（缓存失效会导致 POST 403、会话未注销）
        await apiLogout()
      } catch (e) {
        if (!e?.__handled) ElMessage.error('退出未确认，请重试')
        return false
      }
      this.user = null
      this.isLoggedIn = false
      ElMessage.success('已退出')
      return true
    },
  },
})
