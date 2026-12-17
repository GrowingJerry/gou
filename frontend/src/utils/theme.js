// US-VIEW-05 三态主题（light/dark/system），首次访问默认 light。
// 偏好键 uitest_theme 走 localStorage 偏好族先例（见 listPrefs.js）；
// localStorage 不可用（无痕等）时静默降级为会话内生效。
// DOM 标记 html.dark = EP 官方暗色方案挂载点（element-plus/theme-chalk/dark/css-vars.css）。
// 纯视觉层：不触碰录制/执行/轮询任何逻辑。
import { ref } from 'vue'

// 共享解析态（'light'|'dark'）：applyTheme 同源更新；报告 iframe 等需随主题联动的
// 非 CSS 场景消费它（纯 class 场景直接用 html.dark 选择器即可，无需读它）
export const resolvedTheme = ref('light')

const STORAGE_KEY = 'uitest_theme'
const MODES = ['light', 'dark', 'system']

const getMedia = () => {
  try {
    return window.matchMedia('(prefers-color-scheme: dark)')
  } catch {
    return null
  }
}

// 读取持久化偏好；首次访问使用浅色，保留已有主题及异常回退策略
export const getThemeMode = () => {
  try {
    const v = localStorage.getItem(STORAGE_KEY)
    if (v == null) return 'light'
    return MODES.includes(v) ? v : 'system'
  } catch {
    return 'system'
  }
}

// system → 跟随系统外观；light/dark 原样返回
export const resolveMode = (mode) => {
  if (mode === 'dark' || mode === 'light') return mode
  return getMedia()?.matches ? 'dark' : 'light'
}

// 解析后翻 html.dark class（EP 暗色 css-vars 随之生效）
export const applyTheme = (mode) => {
  const resolved = resolveMode(mode)
  resolvedTheme.value = resolved  // 共享解析态：报告 iframe 等非 CSS 场景同源消费
  document.documentElement.classList.toggle('dark', resolved === 'dark')
}

// 写键 + 立即生效；写失败仅本次会话内生效
export const setThemeMode = (mode) => {
  const m = MODES.includes(mode) ? mode : 'system'
  try {
    localStorage.setItem(STORAGE_KEY, m)
  } catch {
    // 静默降级：不持久，仅 apply
  }
  applyTheme(m)
}

// 应用启动时调用一次：apply 当前偏好；mode==='system' 时监听系统外观变化实时跟随。
// 返回清理函数备卸载用。
export const initTheme = () => {
  applyTheme(getThemeMode())
  const media = getMedia()
  if (!media) return () => {}
  const onChange = () => {
    if (getThemeMode() === 'system') applyTheme('system')
  }
  if (media.addEventListener) media.addEventListener('change', onChange)
  else media.addListener?.(onChange)
  return () => {
    if (media.removeEventListener) media.removeEventListener('change', onChange)
    else media.removeListener?.(onChange)
  }
}
