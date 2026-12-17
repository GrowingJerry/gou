import { computed, reactive, watch } from 'vue'

import { listAgents } from '@/api/agent'
import { getCases, getSuiteRuns, getSuites } from '@/api/uiAuto'

// US-GUIDE-01 BR-3/BR-6：四步判定全部由前端消费既有列表端点派生，不打勾回退、不落库。
// 判定口径（拍板 #35 + solution S-1~S-3）：
//   ① 当前用户名下存在曾连接的 Agent（last_heartbeat_at 非空）
//   ② 当前用户 created_by 用例数 > 0（试跑临时用例不计）
//   ③ 当前用户 created_by 的 SuiteRun 存在（任意状态）
//   ④ 当前用户存在终态 SuiteRun（success/failed/partial）且计数之和 > 0
const STEP_KEYS = ['agent', 'case', 'suite', 'report']
const TERMINAL_STATUSES = ['success', 'failed', 'partial']
const TERMINAL_QUERY = TERMINAL_STATUSES.join(',')
const SUITE_PAGE_SIZE = 100
const RUN_PAGE_SIZE = 100
// 防御性上限：单项目 1 万个测试集已远超实际，避免接口异常时无限翻页
const MAX_SUITE_PAGES = 100

const freshStep = () => ({ state: 'loading', deviceName: '' })

const positiveId = (value) => {
  const id = Number(value)
  return Number.isFinite(id) && id > 0 ? id : null
}

const hasCounts = (row) =>
  Number(row.pass_count || 0) + Number(row.fail_count || 0) + Number(row.blocked_count || 0) > 0

// ④口径：终态且已产出聚合计数（S-2）
const hasReport = (row) => TERMINAL_STATUSES.includes(row.status) && hasCounts(row)

export function useGuideProgress(projectId) {
  const steps = reactive({
    agent: freshStep(),
    case: freshStep(),
    suite: freshStep(),
    report: freshStep(),
  })
  // 每步独立请求令牌：项目切换/重试只认最后一次响应，避免旧结果回写
  const tokens = { agent: 0, case: 0, suite: 0, report: 0 }

  // 测试集分页取全：/suites/ 的 page_size 上限是 100，只取一页会漏掉第 101 个及之后的集
  const loadSuites = async (pid) => {
    const suites = []
    let page = 1
    for (;;) {
      const res = await getSuites(pid, { page, page_size: SUITE_PAGE_SIZE }, { silent: true })
      const rows = res.data?.results || []
      suites.push(...rows)
      const total = Number(res.data?.total || 0)
      if (!rows.length || suites.length >= total || page >= MAX_SUITE_PAGES) break
      page += 1
    }
    return suites
  }

  // ③④ 共用一次探测：1 次（或分页数次）测试集列表 + 每集 1 次运行探测。
  // 单集失败按 allSettled 隔离：已找到命中即判定完成；未找到且存在失败子请求时置 error，
  // 不把「未知」误判成「未完成」。
  const probeSuiteRuns = async (pid) => {
    const suites = await loadSuites(pid)
    if (!suites.length) {
      return { anyRun: false, anyReport: false, runFailed: 0, reportFailed: 0 }
    }

    const settled = await Promise.allSettled(suites.map((suite) => getSuiteRuns(
      suite.id, { created_by: 'me', page_size: RUN_PAGE_SIZE }, { silent: true })))
    let anyRun = false
    let anyReport = false
    let runFailed = 0
    const deepChecks = []
    settled.forEach((item, index) => {
      if (item.status === 'rejected') {
        runFailed += 1
        return
      }
      const rows = item.value?.data?.results || []
      const total = Number(item.value?.data?.total || 0)
      if (rows.length) anyRun = true
      if (rows.some(hasReport)) anyReport = true
      // 首屏 100 条没命中且还有更早轮次：只对该集做一次服务端状态过滤兜底
      else if (total > rows.length) deepChecks.push(suites[index].id)
    })

    let reportFailed = 0
    if (!anyReport && deepChecks.length) {
      const deep = await Promise.allSettled(deepChecks.map((suiteId) => getSuiteRuns(
        suiteId, { created_by: 'me', status: TERMINAL_QUERY, page_size: 1 }, { silent: true })))
      deep.forEach((item) => {
        if (item.status === 'rejected') {
          reportFailed += 1
          return
        }
        if ((item.value?.data?.results || []).some(hasReport)) anyReport = true
      })
    }
    return { anyRun, anyReport, runFailed, reportFailed }
  }

  // ③④ 共享同一次探测；探测结束即清缓存，重试会重新取数
  let suiteProbePromise = null
  const loadSuiteProbe = (pid) => {
    if (!suiteProbePromise) {
      suiteProbePromise = probeSuiteRuns(pid).finally(() => { suiteProbePromise = null })
    }
    return suiteProbePromise
  }

  // 探测函数只返回结果，不直接改 step（响应过期时由调用方丢弃）
  const probes = {
    async agent(pid) {
      const res = await listAgents(pid, { user_id: 'me', page_size: 1 }, { silent: true })
      const row = (res.data?.results || [])[0]
      const connected = Boolean(row && row.last_heartbeat_at)
      return {
        state: connected ? 'done' : 'todo',
        deviceName: connected ? (row.host_info?.device_name || row.name || '') : '',
      }
    },
    async case(pid) {
      const res = await getCases(pid, { created_by: 'me', page_size: 1 }, { silent: true })
      return { state: (res.data?.total || 0) > 0 ? 'done' : 'todo' }
    },
  }

  const runStep = async (key) => {
    const token = ++tokens[key]
    const step = steps[key]
    const pid = positiveId(projectId.value)
    if (!pid) {
      step.state = 'todo'
      step.deviceName = ''
      return
    }
    if (step.state !== 'done') step.state = 'loading'

    if (key === 'suite' || key === 'report') {
      try {
        const result = await loadSuiteProbe(pid)
        if (token !== tokens[key]) return
        const state = key === 'suite'
          ? (result.anyRun ? 'done' : (result.runFailed ? 'error' : 'todo'))
          : (result.anyReport ? 'done' : ((result.runFailed || result.reportFailed) ? 'error' : 'todo'))
        // 打勾即锁：判定成功过一次后不因后续异常/空结果回退
        if (step.state !== 'done') step.state = state
      } catch {
        if (token !== tokens[key]) return
        if (step.state !== 'done') step.state = 'error'
      }
      return
    }

    try {
      const result = await probes[key](pid)
      if (token !== tokens[key]) return
      if (step.state !== 'done') step.state = result.state
      if (key === 'agent') step.deviceName = step.state === 'done' ? (result.deviceName || '') : ''
    } catch {
      if (token !== tokens[key]) return
      if (step.state !== 'done') step.state = 'error'
    }
  }

  const reload = () => {
    const pid = positiveId(projectId.value)
    if (!pid) {
      STEP_KEYS.forEach((key) => {
        tokens[key] += 1
        steps[key].state = 'todo'
        steps[key].deviceName = ''
      })
      return Promise.resolve()
    }
    return Promise.all(STEP_KEYS.map((key) => runStep(key)))
  }

  // 任一步失败只影响该步（错误态 + 可重试），不阻塞其余步与页面其他区域
  const allDone = computed(() => STEP_KEYS.every((key) => steps[key].state === 'done'))
  const loading = computed(() => STEP_KEYS.some((key) => steps[key].state === 'loading'))

  watch(() => positiveId(projectId.value), () => { reload() }, { immediate: true })

  return {
    steps,
    allDone,
    loading,
    reload,
    retry: runStep,
  }
}
