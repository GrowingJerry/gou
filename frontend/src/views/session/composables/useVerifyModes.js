// US-SESSION-01 PBI-04-FE：验证面板三模式（互斥单选 + 副标题）。
// 连续跑=默认；有进行中任务/结果态的模式被切走时弹确认防误触；
// 修复闭环的自动切换（就地修复→逐步跑）走 force 不经确认。
import { ref } from 'vue'
import { ElMessageBox } from 'element-plus'

export const VERIFY_MODES = [
  { value: 'continuous', label: '连续跑', subtitle: '完整执行脚本（后台无窗口）' },
  { value: 'probe', label: '只探测', subtitle: '只查定位命中，不执行动作' },
  { value: 'stepwise', label: '逐步跑', subtitle: '看着跑·随时修' },
]

export function useVerifyModes({ hasActivity } = {}) {
  const mode = ref('continuous')

  // 返回是否实际切换；用户取消确认时保持原模式（radio 由 :model-value 回弹）
  const requestMode = async (next, { force = false } = {}) => {
    if (!VERIFY_MODES.some((m) => m.value === next) || next === mode.value) return false
    if (!force && hasActivity?.(mode.value)) {
      try {
        await ElMessageBox.confirm(
          '当前模式有进行中任务或结果，切换不会终止后台任务。确定切换吗？',
          '切换验证方式',
          { confirmButtonText: '切换', cancelButtonText: '取消', type: 'warning' },
        )
      } catch {
        return false
      }
    }
    mode.value = next
    return true
  }

  return { mode, requestMode }
}
