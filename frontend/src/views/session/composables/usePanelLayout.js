// US-SESSION-01 PBI-03-FE：工作台右侧面板布局（开合 / 拖拽调宽 / 全屏）与宽度记忆。
// 宽度持久化沿用 localStorage uitest_* 偏好族先例（theme.js / listPrefs.js）；
// localStorage 不可用时（无痕、部分测试环境）静默降级为不持久，不影响功能。
import { ref } from 'vue'

const WIDTH_KEY = 'uitest_session_panel_width'
// 宽度下限/上限：下限保证极窄时布局不破（E5），上限给步骤流留主区
export const PANEL_MIN_WIDTH = 240
export const PANEL_MAX_WIDTH = 720
const PANEL_DEFAULT_WIDTH = 360

const clampWidth = (w) => Math.min(PANEL_MAX_WIDTH, Math.max(PANEL_MIN_WIDTH, w))

const readWidth = () => {
  try {
    const w = parseInt(localStorage.getItem(WIDTH_KEY), 10)
    return Number.isFinite(w) ? clampWidth(w) : PANEL_DEFAULT_WIDTH
  } catch {
    return PANEL_DEFAULT_WIDTH
  }
}

export function usePanelLayout() {
  const panelOpen = ref(true)
  const panelFullscreen = ref(false)
  const panelWidth = ref(readWidth())

  const togglePanel = () => { panelOpen.value = !panelOpen.value }
  const toggleFullscreen = () => { panelFullscreen.value = !panelFullscreen.value }

  const persistWidth = () => {
    try {
      localStorage.setItem(WIDTH_KEY, String(panelWidth.value))
    } catch {
      // 静默降级为不持久
    }
  }

  // 面板在右侧：向左拖增宽、向右拖收窄；松手才落盘（拖拽途中不写存储）
  const startResize = (e) => {
    if (panelFullscreen.value) return
    const startX = e.clientX
    const startWidth = panelWidth.value
    const onMove = (ev) => {
      panelWidth.value = clampWidth(startWidth + (startX - ev.clientX))
    }
    const onUp = () => {
      document.removeEventListener('mousemove', onMove)
      document.removeEventListener('mouseup', onUp)
      persistWidth()
    }
    document.addEventListener('mousemove', onMove)
    document.addEventListener('mouseup', onUp)
    e.preventDefault?.()
  }

  return { panelOpen, panelFullscreen, panelWidth, togglePanel, toggleFullscreen, startResize }
}
