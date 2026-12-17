import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { createRouter, createWebHistory } from 'vue-router'
import ElementPlus from 'element-plus'

import PlanRunDetailView from '../PlanRunDetailView.vue'
import {
  abortPlanRun, continueConditionalPlanRun, continuePlanRun, getPlanRun, retryFailedPlanRun,
} from '@/api/uiAuto'

// US-PLAN-02/03：进度快照、门禁放行与门禁动作接口整体替身，不触网
vi.mock('@/api/uiAuto', () => ({
  getPlanRun: vi.fn(),
  continuePlanRun: vi.fn(),
  retryFailedPlanRun: vi.fn(),
  continueConditionalPlanRun: vi.fn(),
  abortPlanRun: vi.fn(),
}))

const STAGES = [
  {
    stage_no: 1, name: '登录冒烟', suite: 5, suite_name: '登录冒烟集',
    gate_rule: 'strict', gate_rule_display: '严格阻断', status: 'passed',
    suite_run_id: 31, total: 2, pass_count: 2, fail_count: 0, blocked_count: 0,
    pass_rate: 100, duration: 30, retry_rounds: 0, known_issue_count: 0,
    started_at: '2026-09-22T10:00:00', finished_at: '2026-09-22T10:00:30',
  },
  {
    stage_no: 2, name: '下单回归', suite: 6, suite_name: '下单回归集',
    gate_rule: 'manual', gate_rule_display: '人工确认', status: 'running',
    suite_run_id: 32, total: 3, pass_count: 1, fail_count: 1, blocked_count: 1,
    pass_rate: 33.33, duration: 35, retry_rounds: 0, known_issue_count: 0,
    started_at: '2026-09-22T10:00:35', finished_at: null,
  },
  {
    stage_no: 3, name: '支付校验', suite: 7, suite_name: '支付校验集',
    gate_rule: 'auto', gate_rule_display: '自动放行', status: 'pending',
    suite_run_id: null, total: 0, pass_count: 0, fail_count: 0, blocked_count: 0,
    // 未派发阶段：后端按 SuiteRun 缺省给 0/0.0
    pass_rate: 0, duration: 0, retry_rounds: 0, known_issue_count: 0,
    started_at: null, finished_at: null,
  },
]

const FAILED_CASES = [
  { case_id: 201, case_name: '下单失败重试', status: 'failed', status_display: '失败' },
  // blocked 缺 status_display：前端按本地状态映射兜底成「阻断」
  { case_id: 202, case_name: '优惠券校验', status: 'blocked' },
]

// 当前阶段有一轮 retry 在跑：gate 卡动作应全部置灰，轮询继续
const RETRY_ACTIVE = {
  suite_run_id: 40, status: 'running', status_display: '执行中', run_no: 1,
  total: 2, pass_count: 1, fail_count: 0, blocked_count: 1, trigger_source_display: '人工重跑',
}

const buildPayload = (overrides = {}) => ({
  plan_run: {
    id: 9, plan: 7, run_no: 1, status: 'running', status_display: '执行中',
    current_stage_no: 2, trigger_by_name: 'admin',
    started_at: '2026-09-22T10:00:00', finished_at: null,
    duration_seconds: 65, error: '',
  },
  plan: { id: 7, name: '夜间回归计划', status: 'active', status_display: '进行中', stage_count: 3 },
  stages: structuredClone(STAGES),
  gate_pending: null,
  retry_active: null,
  known_issues_total: 0,
  ...overrides,
})

const runningPayload = () => buildPayload()

const passedPayload = () => buildPayload({
  plan_run: {
    ...buildPayload().plan_run,
    status: 'passed', status_display: '已通过', current_stage_no: null,
    finished_at: '2026-09-22T10:02:00', duration_seconds: 120,
  },
  stages: [
    { ...structuredClone(STAGES[0]), status: 'passed' },
    { ...structuredClone(STAGES[1]), status: 'passed', pass_rate: 100, pass_count: 3, fail_count: 0, blocked_count: 0 },
    { ...structuredClone(STAGES[2]), status: 'passed', suite_run_id: 33, total: 1, pass_count: 1, pass_rate: 100 },
  ],
})

const pausedPayload = ({ failedCases = [], retryActive = null } = {}) => buildPayload({
  plan_run: {
    ...buildPayload().plan_run,
    status: 'paused', status_display: '已暂停', duration_seconds: null, finished_at: null,
  },
  stages: [
    { ...structuredClone(STAGES[0]), status: 'passed' },
    {
      ...structuredClone(STAGES[1]),
      status: 'failed',
      retry_rounds: retryActive ? 1 : 0,
    },
    { ...structuredClone(STAGES[2]), status: 'pending' },
  ],
  gate_pending: {
    stage_no: 2, name: '下单回归', suite_run_id: 32,
    passed: false, total: 3, pass_count: 1, fail_count: 1, blocked_count: 1,
    failed_cases: failedCases,
  },
  retry_active: retryActive,
})

const abortedPayload = () => buildPayload({
  plan_run: {
    ...buildPayload().plan_run,
    status: 'aborted', status_display: '已终止', current_stage_no: 2,
    finished_at: '2026-09-22T10:01:30', duration_seconds: 90,
  },
  stages: [
    { ...structuredClone(STAGES[0]), status: 'passed' },
    { ...structuredClone(STAGES[1]), status: 'failed' },
    { ...structuredClone(STAGES[2]), status: 'skipped' },
  ],
  gate_pending: null,
})

const failedPayload = () => buildPayload({
  plan_run: {
    ...buildPayload().plan_run,
    status: 'failed', status_display: '未通过', current_stage_no: 2,
    finished_at: '2026-09-22T10:01:00', duration_seconds: 60,
    error: '阶段 2 未通过（严格阻断）',
  },
  stages: [
    { ...structuredClone(STAGES[0]), status: 'passed' },
    { ...structuredClone(STAGES[1]), status: 'failed' },
    { ...structuredClone(STAGES[2]), status: 'skipped' },
  ],
})

const testRouter = createRouter({
  history: createWebHistory(),
  routes: [
    // 「返回计划」「查看完整报告」「验收报告」的跳转目标（桩组件仅校验导航）
    { path: '/ui-auto/projects/:projectId/plans/:planId', component: { template: '<div>plan</div>' } },
    { path: '/ui-auto/projects/:projectId/suites/:suiteId/runs/:suiteRunId', component: { template: '<div>report</div>' } },
    {
      path: '/ui-auto/projects/:projectId/plans/:planId/runs/:planRunId/report',
      component: { template: '<div>plan-report</div>' },
    },
    {
      path: '/ui-auto/projects/:projectId/plans/:planId/runs/:planRunId',
      component: PlanRunDetailView,
    },
  ],
})

const mountView = async (path = '/ui-auto/projects/1/plans/7/runs/9') => {
  await testRouter.push(path)
  await testRouter.isReady()
  const wrapper = mount(PlanRunDetailView, { global: { plugins: [testRouter, ElementPlus] } })
  await flushPromises()
  return wrapper
}

const findButton = (wrapper, text) => wrapper.findAll('button').find((b) => b.text().includes(text))
const gateButton = (wrapper, text) => wrapper.find('.gate-actions').findAll('button')
  .find((b) => b.text().includes(text))
const dialogByTitle = (wrapper, title) => wrapper.find(`.el-overlay-dialog[aria-label="${title}"]`)
// 弹窗关闭后内容因过渡仍留在 DOM，用组件的 modelValue 断言开关状态
const dialogModelValue = (wrapper, title) => wrapper.findAllComponents({ name: 'ElDialog' })
  .find((dialog) => dialog.props('title') === title)
  ?.props('modelValue')
const stageCards = (wrapper) => wrapper.findAll('.stage-card')
const metricValues = (wrapper) => wrapper.findAll('.metric-value').map((n) => n.text())

describe('PlanRunDetailView（US-PLAN-02 计划进度与人工门禁）', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
    getPlanRun.mockResolvedValue({ data: runningPayload() })
    continuePlanRun.mockResolvedValue({ data: runningPayload() })
  })

  it('头部与阶段卡：轮次/状态/阶段进度/耗时/触发者 + 门禁/状态/通过率/用例数，当前阶段高亮', async () => {
    const wrapper = await mountView()

    expect(getPlanRun).toHaveBeenCalledWith(9, expect.objectContaining({ signal: expect.any(AbortSignal) }))
    expect(wrapper.text()).toContain('夜间回归计划')
    expect(wrapper.text()).toContain('第 1 轮')
    expect(wrapper.text()).toContain('执行中')
    expect(wrapper.text()).toContain('阶段：2 / 3')
    expect(wrapper.text()).toContain('耗时：1 分 5 秒')
    expect(wrapper.text()).toContain('触发者：admin')

    const cards = stageCards(wrapper)
    expect(cards.length).toBe(3)
    expect(cards[0].find('.stage-no').text()).toBe('1')
    expect(cards[0].text()).toContain('登录冒烟')
    expect(cards[0].find('.stage-status').text()).toBe('已通过')
    expect(cards[0].find('.stage-gate').text()).toBe('严格阻断')
    expect(cards[0].text()).toContain('登录冒烟集')
    expect(cards[0].text()).toContain('通过率：100%')
    expect(cards[0].text()).toContain('用例数：2')
    expect(cards[0].text()).toContain('耗时：30 秒')

    // 当前阶段（第 2 阶段）主色高亮；其余阶段无当前态
    expect(cards[1].classes()).toContain('stage-card--current')
    expect(cards[1].text()).toContain('执行中')
    expect(cards[1].text()).toContain('人工确认')
    expect(cards[1].text()).toContain('通过率：33%')
    expect(cards[1].text()).toContain('用例数：3')
    expect(cards[0].classes()).not.toContain('stage-card--current')
    expect(cards[2].classes()).not.toContain('stage-card--current')
    expect(cards[2].text()).toContain('待执行')
    // 未派发阶段不把后端 0 默认值显示成「0 秒 / 0%」
    expect(cards[2].text()).toContain('通过率：-')
    expect(cards[2].text()).toContain('耗时：-')

    // 当前阶段计数：总/通过/失败/阻断/通过率/耗时（无重跑时不额外显示轮次）
    expect(wrapper.find('.current-card').text()).toContain('当前阶段：下单回归')
    expect(metricValues(wrapper)).toEqual(['3', '1', '1', '1', '33%', '35 秒'])
    expect(wrapper.find('.current-card').text()).not.toContain('重跑轮次')
    wrapper.unmount()
  })

  it('当前阶段「查看完整报告」进入该阶段集报告页', async () => {
    const wrapper = await mountView()

    await findButton(wrapper, '查看完整报告').trigger('click')
    await flushPromises()

    expect(testRouter.currentRoute.value.path).toBe('/ui-auto/projects/1/suites/6/runs/32')
    wrapper.unmount()
  })

  it('paused：显示门禁待办卡，点「继续」调 continuePlanRun 并刷新到最新进度', async () => {
    let calls = 0
    getPlanRun.mockImplementation(() => {
      calls += 1
      return Promise.resolve({ data: calls === 1 ? pausedPayload() : runningPayload() })
    })
    const wrapper = await mountView()

    expect(wrapper.find('.gate-card').exists()).toBe(true)
    const gateCard = wrapper.find('.gate-card')
    expect(gateCard.text()).toContain('阶段 2 已完成')
    expect(gateCard.text()).toContain('阶段「下单回归」本轮结果：通过')
    expect(gateCard.text()).toContain('1 / 3 条用例')
    expect(gateCard.text()).toContain('未全部通过')
    expect(gateCard.text()).toContain('进入下一阶段')
    // 暂停不轮询：只有挂载那一次请求
    expect(getPlanRun).toHaveBeenCalledTimes(1)

    await findButton(wrapper, '继续').trigger('click')
    await flushPromises()

    expect(continuePlanRun).toHaveBeenCalledWith(9)
    expect(getPlanRun).toHaveBeenCalledTimes(2)
    // 放行后进入下一阶段：门禁卡消失、状态回到执行中
    expect(wrapper.find('.gate-card').exists()).toBe(false)
    expect(wrapper.text()).toContain('执行中')
    wrapper.unmount()
  })

  it('US-NAV-01 纯 paused 不启动轮询：等待超过轮询周期也不再发请求', async () => {
    getPlanRun.mockResolvedValue({ data: pausedPayload() })
    vi.useFakeTimers()
    const wrapper = await mountView()
    const callsAfterMount = getPlanRun.mock.calls.length

    await vi.advanceTimersByTimeAsync(10000)
    await flushPromises()

    expect(getPlanRun.mock.calls.length).toBe(callsAfterMount)
    wrapper.unmount()
    vi.useRealTimers()
  })

  it('US-NAV-01 卸载即取消在途请求，迟到的响应不写状态', async () => {
    let resolveRun
    getPlanRun.mockImplementation(() => new Promise((resolve) => { resolveRun = resolve }))
    const wrapper = await mountView()
    const { signal } = getPlanRun.mock.calls[0][1]
    expect(signal.aborted).toBe(false)

    wrapper.unmount()
    expect(signal.aborted).toBe(true)

    resolveRun({ data: runningPayload() })
    await flushPromises()
    // 卸载后迟到的 running 快照不得触发轮询
    expect(getPlanRun).toHaveBeenCalledTimes(1)
  })

  it('running 按 3 秒静默轮询，进入终态后自动停止', async () => {
    let calls = 0
    getPlanRun.mockImplementation(() => {
      calls += 1
      return Promise.resolve({ data: calls === 1 ? runningPayload() : passedPayload() })
    })
    vi.useFakeTimers()
    const wrapper = await mountView()

    const callsAfterMount = getPlanRun.mock.calls.length
    await vi.advanceTimersByTimeAsync(3100)
    await flushPromises()

    expect(getPlanRun.mock.calls.length).toBe(callsAfterMount + 1)
    expect(getPlanRun).toHaveBeenLastCalledWith(9, expect.objectContaining({ silent: true }))
    // 终态后不再轮询
    expect(wrapper.text()).toContain('已通过')
    await vi.advanceTimersByTimeAsync(10000)
    await flushPromises()
    expect(getPlanRun.mock.calls.length).toBe(callsAfterMount + 1)

    wrapper.unmount()
    vi.useRealTimers()
  })

  it('轮询卸载即清理：卸载后不再发起请求', async () => {
    vi.useFakeTimers()
    const wrapper = await mountView()
    const callsAfterMount = getPlanRun.mock.calls.length

    wrapper.unmount()
    await vi.advanceTimersByTimeAsync(10000)
    await flushPromises()

    expect(getPlanRun.mock.calls.length).toBe(callsAfterMount)
    vi.useRealTimers()
  })

  it('failed 且带 error：页内展示失败原因且不再轮询', async () => {
    getPlanRun.mockResolvedValue({ data: failedPayload() })
    vi.useFakeTimers()
    const wrapper = await mountView()

    expect(wrapper.text()).toContain('未通过')
    expect(wrapper.text()).toContain('本轮执行未通过')
    expect(wrapper.text()).toContain('阶段 2 未通过（严格阻断）')
    // 终态不轮询
    const callsAfterMount = getPlanRun.mock.calls.length
    await vi.advanceTimersByTimeAsync(10000)
    await flushPromises()
    expect(getPlanRun.mock.calls.length).toBe(callsAfterMount)
    wrapper.unmount()
    vi.useRealTimers()
  })

  it('静默轮询连续失败 3 次后停止并在页内提示', async () => {
    let calls = 0
    getPlanRun.mockImplementation(() => {
      calls += 1
      if (calls === 1) return Promise.resolve({ data: runningPayload() })
      return Promise.reject(new Error('boom'))
    })
    vi.useFakeTimers()
    const wrapper = await mountView()

    for (let i = 0; i < 3; i += 1) {
      await vi.advanceTimersByTimeAsync(3100)
      await flushPromises()
    }
    expect(wrapper.text()).toContain('自动刷新已停止')

    const callsAfterStop = getPlanRun.mock.calls.length
    await vi.advanceTimersByTimeAsync(10000)
    await flushPromises()
    expect(getPlanRun.mock.calls.length).toBe(callsAfterStop)
    wrapper.unmount()
    vi.useRealTimers()
  })
})

describe('PlanRunDetailView（US-PLAN-03 人工门禁动作）', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
    getPlanRun.mockResolvedValue({ data: pausedPayload() })
  })

  it('动作组显隐：无失败项只留「继续」「终止」，有失败项才出现带条件继续与重跑', async () => {
    const wrapper = await mountView()

    expect(gateButton(wrapper, '继续')).toBeTruthy()
    expect(gateButton(wrapper, '终止')).toBeTruthy()
    expect(gateButton(wrapper, '带条件继续')).toBeUndefined()
    expect(gateButton(wrapper, '重跑失败项')).toBeUndefined()
    wrapper.unmount()

    getPlanRun.mockResolvedValue({ data: pausedPayload({ failedCases: FAILED_CASES }) })
    const failedWrapper = await mountView()

    expect(gateButton(failedWrapper, '带条件继续')).toBeTruthy()
    expect(gateButton(failedWrapper, '重跑失败项')).toBeTruthy()
    // 门禁卡直接列出未通过用例，重跑/带条件的依据可见
    const gateCard = failedWrapper.find('.gate-card')
    expect(gateCard.text()).toContain('未通过用例（2）')
    expect(gateCard.text()).toContain('下单失败重试')
    expect(gateCard.text()).toContain('优惠券校验')
    // 后端未给 status_display 时按本地映射兜底，不把 blocked 原样露出
    expect(gateCard.find('.gate-failures').text()).toContain('阻断')
    failedWrapper.unmount()
  })

  it('retry_active：三个门禁动作全部置灰并提示重跑进行中，当前阶段卡展示重跑轮次与进度', async () => {
    getPlanRun.mockResolvedValue({
      data: pausedPayload({ failedCases: FAILED_CASES, retryActive: RETRY_ACTIVE }),
    })
    const wrapper = await mountView()

    expect(gateButton(wrapper, '继续').attributes('disabled')).toBeDefined()
    expect(gateButton(wrapper, '带条件继续').attributes('disabled')).toBeDefined()
    expect(gateButton(wrapper, '重跑失败项').attributes('disabled')).toBeDefined()
    // 终止不随重跑置灰（随时可终止）
    expect(gateButton(wrapper, '终止').attributes('disabled')).toBeUndefined()
    expect(wrapper.find('.gate-actions').text()).toContain('重跑进行中')

    const currentCard = wrapper.find('.current-card')
    expect(currentCard.text()).toContain('重跑轮次')
    const progress = currentCard.find('.retry-progress')
    expect(progress.exists()).toBe(true)
    expect(progress.text()).toContain('执行中')
    expect(progress.text()).toContain('通过 1 / 2')
    expect(progress.text()).toContain('阻断 1')
    expect(metricValues(wrapper)).toEqual(['3', '1', '1', '1', '33%', '35 秒', '1'])
    wrapper.unmount()
  })

  it('paused + retry_active 仍按 3 秒轮询，重跑结束后（无 retry_active）自动停止', async () => {
    let calls = 0
    getPlanRun.mockImplementation(() => {
      calls += 1
      return Promise.resolve({
        data: calls === 1
          ? pausedPayload({ failedCases: FAILED_CASES, retryActive: RETRY_ACTIVE })
          : pausedPayload({ failedCases: [] }),
      })
    })
    vi.useFakeTimers()
    const wrapper = await mountView()

    const callsAfterMount = getPlanRun.mock.calls.length
    await vi.advanceTimersByTimeAsync(3100)
    await flushPromises()
    expect(getPlanRun.mock.calls.length).toBe(callsAfterMount + 1)
    expect(getPlanRun).toHaveBeenLastCalledWith(9, expect.objectContaining({ silent: true }))
    // 重跑结束后回到纯 paused：停止轮询
    expect(wrapper.find('.gate-card').exists()).toBe(true)
    await vi.advanceTimersByTimeAsync(10000)
    await flushPromises()
    expect(getPlanRun.mock.calls.length).toBe(callsAfterMount + 1)

    wrapper.unmount()
    vi.useRealTimers()
  })

  it('重跑失败项：弹窗列出失败用例，确认后调 retryFailedPlanRun 并刷新到重跑进度', async () => {
    getPlanRun.mockImplementation(() => Promise.resolve({
      data: pausedPayload({ failedCases: FAILED_CASES }),
    }))
    retryFailedPlanRun.mockResolvedValue({ data: { suite_run_id: 40, run_no: 1, total: 2 } })
    const wrapper = await mountView()

    await gateButton(wrapper, '重跑失败项').trigger('click')
    await flushPromises()

    const dialog = dialogByTitle(wrapper, '重跑失败项')
    expect(dialog.exists()).toBe(true)
    expect(dialog.text()).toContain('下单失败重试')
    expect(dialog.text()).toContain('优惠券校验')
    expect(dialog.text()).toContain('需再次确认放行')

    await dialog.find('.el-dialog__footer .el-button--primary').trigger('click')
    await flushPromises()

    expect(retryFailedPlanRun).toHaveBeenCalledWith(9)
    expect(getPlanRun).toHaveBeenCalledTimes(2)
    expect(dialogModelValue(wrapper, '重跑失败项')).toBe(false)
    wrapper.unmount()
  })

  it('带条件继续：逐条勾选「已知问题」，未全勾禁用提交，全勾后按 case_ids 提交并刷新', async () => {
    getPlanRun.mockImplementation(() => Promise.resolve({
      data: pausedPayload({ failedCases: FAILED_CASES }),
    }))
    continueConditionalPlanRun.mockResolvedValue({ data: runningPayload() })
    const wrapper = await mountView()

    await gateButton(wrapper, '带条件继续').trigger('click')
    await flushPromises()

    const dialog = dialogByTitle(wrapper, '带条件继续')
    const submit = () => dialog.find('.el-dialog__footer .el-button--primary')
    const boxes = dialog.findAll('.el-checkbox')
    expect(boxes.length).toBe(2)
    expect(dialog.text()).toContain('已知问题')
    expect(submit().attributes('disabled')).toBeDefined()
    expect(dialog.text()).toContain('需逐条勾选全部失败用例后才能提交')

    await boxes[0].find('input').setValue(true)
    await flushPromises()
    // 只勾一条：仍不可提交
    expect(submit().attributes('disabled')).toBeDefined()

    await boxes[1].find('input').setValue(true)
    await flushPromises()
    expect(submit().attributes('disabled')).toBeUndefined()

    await submit().trigger('click')
    await flushPromises()

    expect(continueConditionalPlanRun).toHaveBeenCalledWith(9, [201, 202])
    expect(getPlanRun).toHaveBeenCalledTimes(2)
    expect(dialogModelValue(wrapper, '带条件继续')).toBe(false)
    wrapper.unmount()
  })

  it('已删除用例失败项：带条件禁用并提示，重跑弹窗只列可操作用例；全为删除项时两个动作隐藏', async () => {
    const deleted = [
      { case_id: 201, case_name: '下单失败重试', status: 'failed', status_display: '失败' },
      { case_id: null, case_name: '用例已删除', status: 'failed', status_display: '失败' },
    ]
    getPlanRun.mockResolvedValue({ data: pausedPayload({ failedCases: deleted }) })
    const wrapper = await mountView()

    expect(wrapper.text()).toContain('存在已删除用例的失败项，无法登记已知问题')
    expect(gateButton(wrapper, '带条件继续').attributes('disabled')).toBeDefined()

    await gateButton(wrapper, '重跑失败项').trigger('click')
    await flushPromises()
    const retryDialog = dialogByTitle(wrapper, '重跑失败项')
    expect(retryDialog.findAll('.dialog-case-item').length).toBe(1)
    expect(retryDialog.text()).toContain('已删除用例的失败项无法重跑')
    wrapper.unmount()

    getPlanRun.mockResolvedValue({ data: pausedPayload({ failedCases: [deleted[1]] }) })
    const onlyDeleted = await mountView()
    expect(gateButton(onlyDeleted, '带条件继续')).toBeUndefined()
    expect(gateButton(onlyDeleted, '重跑失败项')).toBeUndefined()
    expect(onlyDeleted.text()).toContain('存在已删除用例的失败项')
    onlyDeleted.unmount()
  })

  it('终止：确认弹窗说明「≠失败」「在跑用例仅留历史」，确认后调 abortPlanRun 并刷新为已终止', async () => {
    let calls = 0
    getPlanRun.mockImplementation(() => {
      calls += 1
      return Promise.resolve({ data: calls === 1 ? pausedPayload({ failedCases: FAILED_CASES }) : abortedPayload() })
    })
    abortPlanRun.mockResolvedValue({ data: abortedPayload() })
    const wrapper = await mountView()

    await gateButton(wrapper, '终止').trigger('click')
    await flushPromises()

    const dialog = dialogByTitle(wrapper, '终止本轮执行')
    expect(dialog.exists()).toBe(true)
    expect(dialog.text()).toContain('与「未通过」的结算口径不同')
    expect(dialog.text()).toContain('仅作为历史留存')

    await dialog.find('.el-dialog__footer .el-button--danger').trigger('click')
    await flushPromises()

    expect(abortPlanRun).toHaveBeenCalledWith(9)
    expect(getPlanRun).toHaveBeenCalledTimes(2)
    expect(wrapper.find('.gate-card').exists()).toBe(false)
    expect(wrapper.text()).toContain('已终止')
    wrapper.unmount()
  })

  it('头部：执行中显示「终止」不显示验收报告；终态显示「验收报告」并跳转报告页', async () => {
    const wrapper = await mountView()
    const headerButtons = () => wrapper.find('.header-actions').findAll('button').map((b) => b.text())
    expect(headerButtons().some((text) => text.includes('终止'))).toBe(true)
    expect(headerButtons().some((text) => text.includes('验收报告'))).toBe(false)
    wrapper.unmount()

    getPlanRun.mockResolvedValue({ data: failedPayload() })
    const terminalWrapper = await mountView()
    const terminalButtons = () => terminalWrapper.find('.header-actions').findAll('button').map((b) => b.text())
    expect(terminalButtons().some((text) => text.includes('验收报告'))).toBe(true)
    expect(terminalButtons().some((text) => text.includes('终止'))).toBe(false)

    await findButton(terminalWrapper, '验收报告').trigger('click')
    await flushPromises()
    expect(testRouter.currentRoute.value.path).toBe('/ui-auto/projects/1/plans/7/runs/9/report')
    terminalWrapper.unmount()
  })
})
