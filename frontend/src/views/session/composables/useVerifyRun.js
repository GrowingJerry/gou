// US-SESSION-01 PBI-04-FE：连续跑（F2）——一键 dry-run + 2s 轮询 A2 + 状态签持久恢复。
// getPayload（壳装配，可选）：提交前取 {script, secrets?}——含掩码密码步时敏感值随脚本
// 一次传输（BR-6/O10①），SavePanel 改过的源码也随行（试跑结论与保存脚本一致）；
// 返回 null = 用户取消敏感值窗，不发起试跑。缺省 {} 保持面板独立可用。
// restore()：按会话查最近一次试跑（data=null → 保持「尚未试跑」），进行中则挂轮询续跑。
import { computed, onBeforeUnmount, ref } from 'vue'
import { ElMessage } from 'element-plus'

import { dryRunSession, getDryRunStatus, getLatestDryRun } from '@/api/uiAuto'

export function useVerifyRun({ sessionId, getPayload }) {
  const runId = ref(0)
  const status = ref('')
  const steps = ref([])
  const error = ref('')
  const shot = ref('')
  let timer = null
  let pollFailCount = 0

  const running = computed(() => ['queued', 'running'].includes(status.value))
  const started = computed(() => runId.value > 0)
  const failedSteps = computed(() => steps.value.filter((s) => s && s.ok === false))
  const statusText = computed(() =>
    ({ queued: '排队中', running: '执行中', success: '验证通过', failed: '验证失败',
       timeout: '验证超时', blocked: '前置阻断' }[status.value] || '待启动'))
  const tagType = computed(() =>
    ({ queued: 'info', running: 'warning', success: 'success', failed: 'danger',
       timeout: 'danger', blocked: 'warning' }[status.value] || 'info'))

  const applyStatus = (d) => {
    status.value = d.status
    steps.value = d.steps || []
    error.value = d.error || ''
    shot.value = d.failure_screenshot || ''
  }

  const stopPolling = () => {
    if (timer) {
      clearInterval(timer)
      timer = null
    }
  }

  const pollOnce = async () => {
    try {
      const res = await getDryRunStatus(runId.value)
      pollFailCount = 0
      applyStatus(res.data)
      if (['success', 'failed', 'timeout', 'blocked'].includes(res.data.status)) stopPolling()
    } catch (e) {
      pollFailCount += 1
      if (pollFailCount < 3) return
      stopPolling()
      status.value = 'failed'
      error.value = '验证状态获取失败，网络异常或服务无响应'
      if (!e?.__handled) ElMessage.error(error.value)
    }
  }

  const startPolling = () => {
    stopPolling()
    pollFailCount = 0
    pollOnce()
    timer = setInterval(pollOnce, 2000)
  }

  const start = async () => {
    if (running.value) return
    const payload = getPayload ? await getPayload() : {}
    if (payload === null) return  // 敏感值窗取消：不发起试跑
    status.value = ''
    steps.value = []
    error.value = ''
    shot.value = ''
    try {
      const res = await dryRunSession(sessionId.value, payload)
      runId.value = res.data.run_id
      startPolling()
    } catch (e) {
      // 409：挂到进行中的试跑（刷新恢复口径同 US-VERIFY-01 AC-4）；其余错误拦截器已提示
      const activeId = e?.response?.data?.data?.run_id
      if (e?.response?.status === 409 && activeId) {
        runId.value = activeId
        startPolling()
      }
    }
  }

  const restore = async () => {
    // 状态签持久口径：本会话最近一次 dry-run（刷新/重进后不再退回「尚未试跑」）
    try {
      const res = await getLatestDryRun(sessionId.value)
      const d = res.data
      if (!d || !d.run_id) return
      runId.value = d.run_id
      applyStatus(d)
      if (['queued', 'running'].includes(d.status)) startPolling()
    } catch (e) {
      // 恢复失败不阻断页面，状态签回退「尚未试跑」
    }
  }

  onBeforeUnmount(stopPolling)

  return { runId, status, steps, error, shot, running, started, failedSteps,
           statusText, tagType, start, restore }
}
