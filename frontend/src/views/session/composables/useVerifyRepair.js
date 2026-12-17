// US-SESSION-01 PBI-04-FE：失败修复闭环编排（F1）——失败卡片类型分类 + 就地修复/重跑编排
// + picking/pick_result 卡片态。面板 own props/events：本 composable 只读 props、经 emit 出事件，
// debug 会话生命周期仍由壳内 ctx 持有（不重复造状态）。
import { computed, ref, watch } from 'vue'
import { ElMessage } from 'element-plus'

export const FAILURE_TYPES = {
  locator: { label: '定位失败', tagType: 'danger' },
  assert: { label: '断言失败', tagType: 'warning' },
  timeout: { label: '执行超时', tagType: 'warning' },
}

// 失败类型化（F1）：断言按动作族/文案；定位类失败（含「定位超时」等待元素场景）优先于
// 裸超时判定——定位超时的正确修复路径是就地修复换定位，而非简单重跑
export const classifyFailure = ({ action = '', text = '' } = {}) => {
  const t = String(text || '')
  if (String(action).startsWith('assert') || t.includes('断言')) return 'assert'
  if (/定位|元素|未找到|locator|waiting for/i.test(t)) return 'locator'
  if (/timeout|超时/i.test(t)) return 'timeout'
  return 'locator'
}

export function useVerifyRepair({ props, emit }) {
  const repairing = ref(false)        // 编排进行中（保证/推进到失败步）
  const repairStepId = ref(null)      // 最近一次就地修复目标步（pick_result 的 element 分支无 step_id，重跑用）
  let pending = null                  // { stepId, intent: 'pick' | 'rerun', stage: 'ensure' | 'advance', since }

  const debugEnded = computed(() =>
    !props.debugActive || ['ended', 'recycled'].includes(props.debugSnap?.status))
  const picking = computed(() => props.debugActive && props.debugSnap?.status === 'picking')
  const pickingStep = computed(() => props.debugSnap?.picking_step ?? null)
  // pick_result 仅在 ready 态呈现（picking/ended 不残留半态，E2）；本地消化键支持「知道了」关闭
  const dismissedPickKey = ref('')
  const pickResult = computed(() => {
    if (!props.debugActive || props.debugSnap?.status !== 'ready') return null
    const r = props.debugSnap?.pick_result
    if (!r) return null
    return dismissedPickKey.value === JSON.stringify(r) ? null : r
  })
  const dismissPickResult = () => {
    const r = props.debugSnap?.pick_result
    if (r) dismissedPickKey.value = JSON.stringify(r)
  }

  // 编排驱动：快照每次轮询回流时评估一次（创建/重开 debug → 推进到失败步 → enter_pick）
  const drive = () => {
    if (!pending) return
    // 滞留兜底（敏感值窗取消等场景 pending 永不被驱动）：超 90s 丢弃，
    // 防止后续任意 debug ready 捡起旧编排
    if (Date.now() - (pending.since || 0) > 90 * 1000) {
      pending = null
      repairing.value = false
      return
    }
    if (!props.debugActive) return    // 创建中（掩码步在敏感值弹窗等待，创建后 watch 接力）
    const snap = props.debugSnap
    if (!snap) return
    if (['ended', 'recycled'].includes(snap.status)) {
      pending = null                  // 会话被收：清编排不留半态，引导重开由面板按钮承担
      repairing.value = false
      return
    }
    if (snap.status === 'picking') {
      if (pending.intent === 'pick') pending = null
      repairing.value = false
      return
    }
    if (snap.status !== 'ready' || snap.running_continuous) return
    if (pending.intent === 'rerun') {
      const { stepId } = pending
      pending = null
      repairing.value = false
      emit('debug-rerun', stepId)     // 既有 rerun 语义：当前页面状态上重跑指定步
      return
    }
    const idx = props.stepList.findIndex((s) => s.id === pending.stepId)
    const last = (snap.results || []).find((r) => r.step_id === pending.stepId)
    if (idx >= 0 && snap.cursor === idx && last && last.ok === false) {
      const { stepId } = pending
      pending = null
      repairing.value = false
      emit('enter-pick', stepId)      // 游标停在失败步：进入拾取（BR-3 失败闭环入口）
      return
    }
    if (pending.stage === 'ensure') {
      pending.stage = 'advance'
      emit('debug-run')               // 连续执行至失败/结束（后端失败即停，游标落在失败步）
      return
    }
    // 推进后停在目标步之外（更早的步骤先失败）：结束编排并提示，不残留半态
    pending = null
    repairing.value = false
    ElMessage.info('连续执行在目标步之前停止，请先处理当前失败步')
  }

  watch(() => [props.debugActive, props.debugSnap], drive)

  // 定位失败 → 就地修复：调用方负责先切到逐步跑（force），这里编排 debug 保证 + enter_pick
  const startRepair = (row) => {
    if (!row) return
    repairStepId.value = row.id
    dismissedPickKey.value = ''
    repairing.value = true
    pending = { stepId: row.id, intent: 'pick', stage: 'ensure', since: Date.now() }
    if (debugEnded.value) emit('start-debug')   // 不存在/ended：先创建/重开（壳转 ctx.startDebug）
    else drive()                                // 已激活：立即评估（正停失败步则直接进拾取）
  }

  // 超时 → 再跑一次该步（既有 rerun 语义；debug 不存在/ended 时先创建/重开）
  const startRerun = (row) => {
    if (!row) return
    repairing.value = true
    pending = { stepId: row.id, intent: 'rerun', stage: 'ensure', since: Date.now() }
    if (debugEnded.value) emit('start-debug')
    else drive()
  }

  // 拾取回写后「重跑该步」：step 分支自带 step_id；element 分支用编排时记住的目标步
  const rerunPickedStep = () => {
    const stepId = pickResult.value?.step_id ?? repairStepId.value
    if (stepId) emit('debug-rerun', stepId)
  }

  return {
    repairing, repairStepId, debugEnded, picking, pickingStep, pickResult,
    dismissPickResult, startRepair, startRerun, rerunPickedStep,
  }
}
