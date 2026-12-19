import { createApp } from 'vue'
import { createPinia } from 'pinia'
import 'element-plus/dist/index.css'
import 'element-plus/theme-chalk/dark/css-vars.css'  // EP 官方暗色变量，挂载点 html.dark（US-VIEW-05）

import './style.css'  // 全局 reset：归零 body 默认 margin（1080p 页面级滚动条修复）
import './styles/glass.css'  // 蓝白毛玻璃设计系统（tokens + 工具类，新页面约定复用）
import './styles/orbit-tokens.css'  // 登录页粒子光环
import './styles/workspace.css'
import './styles/productivity.css'
import './styles/controls.css'
import './styles/orbital.css'
import './styles/modules.css'
import App from './App.vue'
import router from './router'
import { initTheme } from './utils/theme'
import { cleanupLegacyProjectPrefs } from './utils/listPrefs'
import { hasCsrfToken } from './api/request'
import { getCsrfToken } from './api/auth'

initTheme()  // 三态主题：apply 持久化偏好 + system 模式跟随系统外观（mount 前完成）
cleanupLegacyProjectPrefs()

// 已有会话新开标签页时 sessionStorage 无 masked CSRF token：先拉一次，
// 否则改库/批量拾取等 POST 会 403 并跳登录（登录流程本身也会拉取，失败静默）
if (!hasCsrfToken()) {
  getCsrfToken().catch(() => {})
}

const app = createApp(App)
app.use(createPinia())
app.use(router)
app.mount('#app')
