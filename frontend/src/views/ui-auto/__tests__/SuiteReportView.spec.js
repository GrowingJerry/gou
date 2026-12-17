import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { createRouter, createWebHistory } from 'vue-router'
import ElementPlus from 'element-plus'

import SuiteReportView from '../SuiteReportView.vue'
import { getSuiteReport } from '@/api/uiAuto'

// US-SUITE-02：报告聚合接口整体替身，不触网
vi.mock('@/api/uiAuto', () => ({
  getSuiteReport: vi.fn(),
  // #116：缩略图 URL 生成（与真实实现同形，便于断言 src）
  getReportScreenshotUrl: (reportId, name) =>
    `/api/v1/ui/reports/${reportId}/screenshot/${name}/`,
}))

// F1：页内挂载的两个修复弹窗用桩隔离——弹窗自身的请求/轮询由各自 spec 覆盖
vi.mock('@/components/ui-auto/ElementRepairDialog.vue', () => ({
  default: {
    name: 'ElementRepairDialog',
    props: ['modelValue', 'elementId', 'elementName', 'runId', 'host'],
    emits: ['update:modelValue', 'applied', 'merge-requested'],
    template: '<div class="stub-element-repair" />',
  },
}))

vi.mock('@/components/ui-auto/ElementMergeDialog.vue', () => ({
  default: {
    name: 'ElementMergeDialog',
    props: ['visible', 'projectId', 'source', 'target'],
    emits: ['update:visible', 'merged'],
    template: '<div class="stub-element-merge" />',
  },
}))

vi.mock('@/components/ui-auto/BatchPickDialog.vue', () => ({
  default: {
    name: 'BatchPickDialog',
    props: ['modelValue', 'projectId', 'suiteId', 'suiteRunId', 'items', 'host'],
    emits: ['update:modelValue', 'done'],
    template: '<div class="stub-batch-pick" />',
  },
}))

const LOCATOR_CASES = [
  { run_id: 501, case_id: 101, case_name: '登录成功', message: '无法定位元素 #login-btn',
    failed_step: { action: 'click', target: '登录按钮' } },
  { run_id: 504, case_id: 104, case_name: '退出登录', message: '元素未找到 #logout',
    failed_step: null },
]

const zeroGroups = () => ([
  { reason: 'locator', label: '定位失效', count: 0, cases: [] },
  { reason: 'assert', label: '断言失败', count: 0, cases: [] },
  { reason: 'timeout', label: '超时', count: 0, cases: [] },
  { reason: 'blocked', label: '前置阻断', count: 0, cases: [] },
  { reason: 'other', label: '其它', count: 0, cases: [] },
])

const buildReport = (overrides = {}) => ({
  suite_run: {
    id: 30, suite_id: 5, suite_name: '登录冒烟集', run_no: 2,
    status: 'partial', status_display: '部分通过',
    trigger_source: 'single', trigger_source_display: '单次运行', triggered_by: 'admin',
    started_at: '2026-09-20T10:00:00', finished_at: '2026-09-20T10:01:05',
  },
  incomplete: false,
  summary: { total: 3, pass: 1, fail: 2, blocked: 0, pass_rate: 33.33, duration: 65 },
  matrix: {
    results: [
      {
        run_id: 501, case_id: 101, case_name: '登录成功', status: 'failed', duration_ms: 1234,
        reason: 'locator', reason_label: '定位失效', message: '无法定位元素 #login-btn',
        missing: false,
      },
      {
        run_id: 502, case_id: 102, case_name: '下单成功', status: 'success', duration_ms: 850,
        reason: null, reason_label: null, message: '', missing: false,
      },
      {
        run_id: 503, case_id: 103, case_name: '退款流程', status: 'blocked', duration_ms: 0,
        reason: 'blocked', reason_label: '前置阻断', message: '前置用例未通过', missing: false,
      },
    ],
    total: 3, page: 1, page_size: 20, missing_count: 0,
  },
  failures: {
    groups: [
      {
        reason: 'locator', label: '定位失效', count: 2, cases: LOCATOR_CASES,
        elements: [
          { element_id: 7, element_name: '登录按钮', count: 1, cases: [LOCATOR_CASES[0]] },
          { element_id: null, element_name: '未绑定元素', count: 1, cases: [LOCATOR_CASES[1]] },
        ],
      },
      { reason: 'assert', label: '断言失败', count: 0, cases: [] },
      { reason: 'timeout', label: '超时', count: 0, cases: [] },
      { reason: 'blocked', label: '前置阻断', count: 0, cases: [] },
      { reason: 'other', label: '其它', count: 0, cases: [] },
    ],
  },
  ...overrides,
})

const testRouter = createRouter({
  history: createWebHistory(),
  routes: [
    // 「返回运行历史」与矩阵「报告」的两个跳转目标（桩组件仅校验导航）
    { path: '/ui-auto/projects/:projectId/suites/:suiteId', component: { template: '<div>suite</div>' } },
    // #116：报告详情直达带 /detail 段
    { path: '/ui-auto/projects/:projectId/reports/:runId/detail', component: { template: '<div>run-report</div>' } },
    {
      path: '/ui-auto/projects/:projectId/suites/:suiteId/runs/:suiteRunId',
      component: SuiteReportView,
    },
  ],
})

const mountView = async () => {
  await testRouter.push('/ui-auto/projects/1/suites/5/runs/30')
  await testRouter.isReady()
  const wrapper = mount(SuiteReportView, { global: { plugins: [testRouter, ElementPlus] } })
  await flushPromises()
  return wrapper
}

const findButton = (wrapper, text) => wrapper.findAll('button').find((b) => b.text().includes(text))
const findRow = (wrapper, text) =>
  wrapper.findAll('.el-table__row').find((r) => r.text().includes(text))
const findGroupHeader = (wrapper, text) =>
  wrapper.findAll('.el-collapse-item__header').find((h) => h.text().includes(text))

describe('SuiteReportView（US-SUITE-02 集报告）', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
    getSuiteReport.mockResolvedValue({ data: buildReport() })
  })

  it('头部渲染集名/轮次/状态/通过率/耗时/触发来源/触发者/开始时间', async () => {
    const wrapper = await mountView()

    // US-NAV-01：首屏拉取带 AbortController 的 signal（路由离开即取消）
    expect(getSuiteReport).toHaveBeenCalledWith(
      30,
      { page: 1, page_size: 20 },
      expect.objectContaining({ signal: expect.any(AbortSignal) }),
    )
    expect(wrapper.text()).toContain('登录冒烟集')
    expect(wrapper.text()).toContain('第 2 轮')
    expect(wrapper.text()).toContain('部分通过')
    expect(wrapper.text()).toContain('通过率：33%')
    expect(wrapper.text()).toContain('耗时：1 分 5 秒')
    expect(wrapper.text()).toContain('触发来源：单次运行')
    expect(wrapper.text()).toContain('触发者：admin')
    expect(wrapper.text()).toContain('开始时间：2026-09-20 10:00:00')
    wrapper.unmount()
  })

  it('「返回运行历史」回到详情页运行历史 Tab', async () => {
    const wrapper = await mountView()

    await findButton(wrapper, '返回运行历史').trigger('click')
    await flushPromises()

    expect(testRouter.currentRoute.value.fullPath)
      .toBe('/ui-auto/projects/1/suites/5?tab=runs')
    wrapper.unmount()
  })

  it('用例矩阵：状态/耗时/失败原因渲染，[报告] 跳该条报告详情', async () => {
    const wrapper = await mountView()

    const failed = findRow(wrapper, '登录成功')
    expect(failed.text()).toContain('失败')
    expect(failed.text()).toContain('1.2 秒')
    expect(failed.text()).toContain('定位失效')
    expect(failed.text()).toContain('无法定位元素 #login-btn')

    // 成功行无失败原因，亚秒耗时不足 1 秒时按毫秒展示
    const passed = findRow(wrapper, '下单成功')
    expect(passed.text()).toContain('通过')
    expect(passed.text()).toContain('850 毫秒')
    expect(passed.text()).not.toContain('定位失效')

    await failed.findAll('button').find((b) => b.text() === '报告').trigger('click')
    await flushPromises()
    expect(testRouter.currentRoute.value.path).toBe('/ui-auto/projects/1/reports/501/detail')
    wrapper.unmount()
  })

  it('#116 失败行内联缩略图：有 fail_screenshot 显示并点击跳详情，通过行/老客户端无图', async () => {
    const report = buildReport()
    // 新客户端：失败行带首图文件名；老客户端（下单成功上一条 503 无字段）不显示
    report.matrix.results[0].fail_screenshot = 'fail_001.png'
    getSuiteReport.mockResolvedValue({ data: report })
    const wrapper = await mountView()

    const failed = findRow(wrapper, '登录成功')
    const thumb = failed.find('img.fail-thumb')
    expect(thumb.exists()).toBe(true)
    expect(thumb.attributes('src')).toBe('/api/v1/ui/reports/501/screenshot/fail_001.png/')

    // 通过行与无 fail_screenshot 的失败行（老客户端报告）均无图不报错
    expect(findRow(wrapper, '下单成功').find('img.fail-thumb').exists()).toBe(false)
    expect(findRow(wrapper, '退款流程').find('img.fail-thumb').exists()).toBe(false)

    await thumb.trigger('click')
    await flushPromises()
    expect(testRouter.currentRoute.value.path).toBe('/ui-auto/projects/1/reports/501/detail')
    wrapper.unmount()
  })

  it('矩阵分页：切页按新页码重新拉取', async () => {
    getSuiteReport.mockImplementation((id, params) => Promise.resolve({
      data: buildReport({ matrix: { ...buildReport().matrix, total: 40, page: params.page } }),
    }))
    const wrapper = await mountView()

    await wrapper.find('.el-pagination .btn-next').trigger('click')
    await flushPromises()

    expect(getSuiteReport).toHaveBeenLastCalledWith(
      30,
      { page: 2, page_size: 20 },
      expect.objectContaining({ signal: expect.any(AbortSignal) }),
    )
    wrapper.unmount()
  })

  it('US-NAV-01 卸载即取消在途请求，且迟到的响应不写页面状态', async () => {
    let resolveReport
    getSuiteReport.mockImplementation(() => new Promise((resolve) => { resolveReport = resolve }))
    const wrapper = await mountView()
    const { signal } = getSuiteReport.mock.calls[0][2]
    expect(signal.aborted).toBe(false)

    wrapper.unmount()
    expect(signal.aborted).toBe(true)

    // 响应在卸载后才返回：不得再写 report / 触发轮询
    resolveReport({ data: buildReport({ incomplete: true }) })
    await flushPromises()
    expect(getSuiteReport).toHaveBeenCalledTimes(1)
  })

  it('missing 行整行灰字且无操作按钮', async () => {
    const report = buildReport()
    report.matrix = {
      ...report.matrix,
      results: [
        ...report.matrix.results,
        {
          run_id: null, case_id: null, case_name: '数据缺失（2 条报告已删除）', status: 'missing',
          duration_ms: null, reason: null, reason_label: null, message: '', missing: true,
        },
      ],
      missing_count: 2,
    }
    getSuiteReport.mockResolvedValue({ data: report })
    const wrapper = await mountView()

    const row = findRow(wrapper, '数据缺失')
    expect(row.classes()).toContain('row-missing')
    expect(row.findAll('button').length).toBe(0)
    // 正常行仍保留报告入口
    expect(findRow(wrapper, '登录成功').findAll('button').length).toBe(1)
    wrapper.unmount()
  })

  it('失败聚合：5 组计数徽标，有失败的组默认展开，0 计数组折叠', async () => {
    const wrapper = await mountView()

    const counts = wrapper.findAll('.group-count').map((n) => n.text())
    expect(counts).toEqual(['2', '0', '0', '0', '0'])

    expect(findGroupHeader(wrapper, '定位失效').classes()).toContain('is-active')
    expect(findGroupHeader(wrapper, '断言失败').classes()).not.toContain('is-active')

    // 展开空组：面板可展开但显式说明本组无失败
    await findGroupHeader(wrapper, '断言失败').trigger('click')
    await flushPromises()
    expect(findGroupHeader(wrapper, '断言失败').classes()).toContain('is-active')
    wrapper.unmount()
  })

  it('AC4 用例-步骤清单：组内展示失败步骤（action · target），缺省不渲染', async () => {
    const wrapper = await mountView()

    const steps = wrapper.findAll('.group-case-step').map((n) => n.text())
    expect(steps).toContain('click · 登录按钮')
    // 第二条失败用例没有 failed_step → 不产生空步骤标签
    expect(steps.length).toBe(1)
    wrapper.unmount()
  })

  it('locator 组内按元素聚类：影响用例数 + 用例名，「未绑定元素」弱化', async () => {
    const wrapper = await mountView()

    const clusters = wrapper.findAll('.element-cluster')
    expect(clusters.length).toBe(2)

    const bound = clusters.find((c) => c.text().includes('登录按钮'))
    expect(bound.text()).toContain('影响 1 条用例')
    expect(bound.text()).toContain('登录成功')

    const unbound = clusters.find((c) => c.text().includes('未绑定元素'))
    expect(unbound.classes()).toContain('element-cluster--unbound')
    expect(unbound.text()).toContain('退出登录')
    wrapper.unmount()
  })

  it('全部通过：显示空态「本轮全部通过」，0 秒耗时显示「不足 1 秒」', async () => {
    getSuiteReport.mockResolvedValue({
      data: buildReport({
        suite_run: {
          id: 31, suite_id: 5, suite_name: '登录冒烟集', run_no: 3,
          status: 'success', status_display: '全部通过',
          trigger_source: 'single', trigger_source_display: '单次运行', triggered_by: 'admin',
          started_at: '2026-09-21T10:00:00', finished_at: '2026-09-21T10:00:00',
        },
        summary: { total: 3, pass: 3, fail: 0, blocked: 0, pass_rate: 100, duration: 0 },
        failures: { groups: zeroGroups() },
      }),
    })
    const wrapper = await mountView()

    expect(wrapper.text()).toContain('本轮全部通过')
    expect(wrapper.text()).toContain('耗时：不足 1 秒')
    expect(wrapper.find('.failure-collapse').exists()).toBe(false)
    wrapper.unmount()
  })

  it('incomplete 轮询：提示「执行中，暂不完整」并按 3 秒静默刷新，卸载后清理定时器', async () => {
    getSuiteReport.mockResolvedValue({
      data: buildReport({
        suite_run: {
          ...buildReport().suite_run,
          status: 'running', status_display: '执行中', run_no: 3, finished_at: null,
        },
        incomplete: true,
        summary: { total: 3, pass: 1, fail: 0, blocked: 0, pass_rate: 33, duration: 0 },
        failures: { groups: zeroGroups() },
      }),
    })
    vi.useFakeTimers()
    const wrapper = await mountView()

    expect(wrapper.text()).toContain('执行中，暂不完整')
    // 执行中不下「全部通过」结论
    expect(wrapper.text()).not.toContain('本轮全部通过')

    const callsAfterMount = getSuiteReport.mock.calls.length
    await vi.advanceTimersByTimeAsync(3100)
    await flushPromises()
    expect(getSuiteReport.mock.calls.length).toBe(callsAfterMount + 1)
    expect(getSuiteReport).toHaveBeenLastCalledWith(
      30, { page: 1, page_size: 20 }, expect.objectContaining({ silent: true }))

    wrapper.unmount()
    const callsAfterUnmount = getSuiteReport.mock.calls.length
    await vi.advanceTimersByTimeAsync(10000)
    await flushPromises()
    expect(getSuiteReport.mock.calls.length).toBe(callsAfterUnmount)
    vi.useRealTimers()
  })

  it('静默轮询连续失败 3 次后停止并在页内提示', async () => {
    getSuiteReport
      .mockResolvedValueOnce({
        data: buildReport({
          suite_run: { ...buildReport().suite_run, status: 'running', status_display: '执行中' },
          incomplete: true,
        }),
      })
      .mockRejectedValue(new Error('boom'))
    vi.useFakeTimers()
    const wrapper = await mountView()

    for (let i = 0; i < 3; i += 1) {
      await vi.advanceTimersByTimeAsync(3100)
      await flushPromises()
    }
    expect(wrapper.text()).toContain('自动刷新已停止')

    const callsAfterStop = getSuiteReport.mock.calls.length
    await vi.advanceTimersByTimeAsync(10000)
    await flushPromises()
    expect(getSuiteReport.mock.calls.length).toBe(callsAfterStop)
    wrapper.unmount()
    vi.useRealTimers()
  })

  it('已绑定元素簇：显示「一键改库」，点击打开弹窗并带元素/首条 run_id/host', async () => {
    const wrapper = await mountView()

    const clusters = wrapper.findAll('.element-cluster')
    const bound = clusters.find((c) => c.text().includes('登录按钮'))
    const unbound = clusters.find((c) => c.text().includes('未绑定元素'))
    expect(bound.text()).toContain('一键改库')
    expect(unbound.text()).not.toContain('一键改库')

    const dialog = wrapper.findComponent({ name: 'ElementRepairDialog' })
    expect(dialog.props('modelValue')).toBe(false)

    await bound.findAll('button').find((b) => b.text().includes('一键改库')).trigger('click')
    await flushPromises()

    expect(dialog.props('modelValue')).toBe(true)
    expect(dialog.props('elementId')).toBe(7)
    expect(dialog.props('elementName')).toBe('登录按钮')
    expect(dialog.props('runId')).toBe(501)
    expect(dialog.props('host')).toBe('')
    wrapper.unmount()
  })

  it('定位重复明确合并：关闭修复弹窗并带源/冲突目标打开合并弹窗', async () => {
    const wrapper = await mountView()
    const repair = wrapper.findComponent({ name: 'ElementRepairDialog' })
    const merge = wrapper.findComponent({ name: 'ElementMergeDialog' })
    const source = { id: 7, name: '登录按钮' }
    const target = { id: 8, name: '既有按钮', method: 'css', value: '#login' }

    await repair.vm.$emit('merge-requested', { source, target })
    await flushPromises()

    expect(repair.props('modelValue')).toBe(false)
    expect(merge.props('visible')).toBe(true)
    expect(merge.props('projectId')).toBe(1)
    expect(merge.props('source')).toEqual(source)
    expect(merge.props('target')).toEqual(target)
    wrapper.unmount()
  })

  it('未绑定元素簇：勾选失败用例后「批量拾取（N）」可用，打开弹窗带勾选 items', async () => {
    const report = buildReport()
    const locatorGroup = report.failures.groups.find((g) => g.reason === 'locator')
    locatorGroup.elements = [
      { element_id: 7, element_name: '登录按钮', count: 1, cases: [LOCATOR_CASES[0]] },
      {
        element_id: null,
        element_name: '未绑定元素',
        count: 2,
        cases: [
          { ...LOCATOR_CASES[1], failed_step: { action: 'click', target: '退出按钮' } },
          {
            run_id: 505, case_id: 105, case_name: '新增用户', message: '元素未找到 #add',
            failed_step: { action: 'click', target: '新增按钮' },
          },
        ],
      },
    ]
    getSuiteReport.mockResolvedValue({ data: report })
    const wrapper = await mountView()

    const unbound = wrapper.findAll('.element-cluster').find((c) => c.text().includes('未绑定元素'))
    const pickBtn = () => unbound.findAll('button').find((b) => b.text().includes('批量拾取'))
    const checkboxes = unbound.findAll('.el-checkbox')
    expect(checkboxes.length).toBe(2)
    expect(pickBtn().text()).toContain('批量拾取（0）')
    expect(pickBtn().attributes('disabled')).toBeDefined()

    await checkboxes[0].find('input').setValue(true)
    await checkboxes[1].find('input').setValue(true)
    await flushPromises()

    expect(pickBtn().text()).toContain('批量拾取（2）')
    expect(pickBtn().attributes('disabled')).toBeUndefined()

    await pickBtn().trigger('click')
    await flushPromises()

    const dialog = wrapper.findComponent({ name: 'BatchPickDialog' })
    expect(dialog.props('modelValue')).toBe(true)
    expect(dialog.props('suiteRunId')).toBe(30)
    expect(dialog.props('items')).toEqual([
      { run_id: 504, case_id: 104, action: 'click', target: '退出按钮',
        auth_profile_id: null, auth_profile_name: '无登录态' },
      { run_id: 505, case_id: 105, action: 'click', target: '新增按钮',
        auth_profile_id: null, auth_profile_name: '无登录态' },
    ])
    wrapper.unmount()
  })

  it('US-NAV-01：suiteRunId 变化重拉报告，旧报告不残留', async () => {
    const wrapper = await mountView()
    expect(wrapper.text()).toContain('登录冒烟集')

    // 新轮次响应未回来前，旧报告必须已清空，不能继续展示上一轮数据
    let resolveNext
    getSuiteReport.mockImplementationOnce(() => new Promise((resolve) => { resolveNext = resolve }))
    await testRouter.push('/ui-auto/projects/1/suites/5/runs/31')
    await flushPromises()

    expect(getSuiteReport).toHaveBeenLastCalledWith(
      31,
      { page: 1, page_size: 20 },
      expect.objectContaining({ signal: expect.any(AbortSignal) }),
    )
    expect(wrapper.text()).not.toContain('登录冒烟集')

    resolveNext({
      data: buildReport({
        suite_run: { ...buildReport().suite_run, id: 31, run_no: 3, suite_name: '支付冒烟集' },
      }),
    })
    await flushPromises()

    expect(wrapper.text()).toContain('支付冒烟集')
    expect(wrapper.text()).not.toContain('登录冒烟集')
    wrapper.unmount()
  })
})
