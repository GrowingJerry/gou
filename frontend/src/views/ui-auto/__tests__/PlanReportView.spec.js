import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { createRouter, createWebHistory } from 'vue-router'
import ElementPlus from 'element-plus'

import PlanReportView from '../PlanReportView.vue'
import { exportPlanReport, getPlanReport } from '@/api/uiAuto'

// US-PLAN-03：验收报告与导出接口整体替身，不触网
vi.mock('@/api/uiAuto', () => ({
  getPlanReport: vi.fn(),
  exportPlanReport: vi.fn(),
  // #116：缩略图 URL 生成（与真实实现同形，便于断言 src）
  getReportScreenshotUrl: (reportId, name) =>
    `/api/v1/ui/reports/${reportId}/screenshot/${name}/`,
}))

const buildReport = (overrides = {}) => ({
  plan_run: {
    id: 9, plan: 7, run_no: 2, status: 'conditional', status_display: '有条件通过',
    trigger_by_name: 'admin', started_at: '2026-09-22T10:00:00', finished_at: '2026-09-22T10:02:05',
    duration_seconds: 125,
  },
  plan: { id: 7, name: '夜间回归计划', status: 'active', status_display: '进行中' },
  stages: [
    {
      stage_no: 1, name: '登录冒烟', suite: 5, suite_name: '登录冒烟集',
      gate_rule: 'strict', gate_rule_display: '严格阻断', status: 'passed',
      total: 2, pass_count: 2, fail_count: 0, blocked_count: 0, pass_rate: 100,
      retry_rounds: 1, known_issue_count: 0, last_suite_run_id: 31,
    },
    {
      stage_no: 2, name: '下单回归', suite: 6, suite_name: '下单回归集',
      gate_rule: 'manual', gate_rule_display: '人工确认', status: 'partial',
      total: 3, pass_count: 2, fail_count: 1, blocked_count: 0, pass_rate: 66.67,
      retry_rounds: 1, known_issue_count: 1, last_suite_run_id: 41,
    },
  ],
  known_issues: [
    {
      stage_no: 2, case_id: 202, case_name: '优惠券校验', status: 'failed',
      marked_by: 'admin', marked_at: '2026-09-22T10:01:30',
    },
  ],
  cases: {
    results: [
      {
        stage_no: 2, case_id: 202, case_name: '优惠券校验', status: 'failed',
        status_display: '失败', last_suite_run_id: 41, trigger_source: 'retry',
        trigger_source_display: '重跑', known_issue: { status: 'failed' },
        duration_ms: 1234, error_message: '断言失败：优惠券金额不符',
        // #116：用例报告直达 + 失败首图文件名（新客户端回传）
        report_id: 501, fail_screenshot: 'fail_001.png',
      },
      {
        stage_no: 1, case_id: 101, case_name: '登录成功', status: 'success',
        status_display: '通过', last_suite_run_id: 31, trigger_source: 'plan',
        trigger_source_display: '计划执行', known_issue: null,
        duration_ms: 850, error_message: '',
        report_id: 500, fail_screenshot: '',
      },
    ],
    total: 25, page: 1, page_size: 20,
  },
  incomplete: false,
  ...overrides,
})

const testRouter = createRouter({
  history: createWebHistory(),
  routes: [
    // 「返回进度页」「报告」的跳转目标（桩组件仅校验导航）
    { path: '/ui-auto/projects/:projectId/plans/:planId/runs/:planRunId', component: { template: '<div>plan-run</div>' } },
    { path: '/ui-auto/projects/:projectId/suites/:suiteId/runs/:suiteRunId', component: { template: '<div>suite-report</div>' } },
    // #116：用例报告明细直达
    { path: '/ui-auto/projects/:projectId/reports/:reportId/detail', component: { template: '<div>case-report</div>' } },
    {
      path: '/ui-auto/projects/:projectId/plans/:planId/runs/:planRunId/report',
      component: PlanReportView,
    },
  ],
})

const mountView = async () => {
  await testRouter.push('/ui-auto/projects/1/plans/7/runs/9/report')
  await testRouter.isReady()
  const wrapper = mount(PlanReportView, { global: { plugins: [testRouter, ElementPlus] } })
  await flushPromises()
  return wrapper
}

// jsdom 无 createObjectURL/revokeObjectURL，导出用例需桩
const stubObjectUrl = () => {
  const createUrlSpy = vi.fn().mockReturnValue('blob:mock-url')
  const revokeSpy = vi.fn()
  global.URL.createObjectURL = createUrlSpy
  global.URL.revokeObjectURL = revokeSpy
  return { createUrlSpy, revokeSpy }
}

describe('PlanReportView（US-PLAN-03 验收报告）', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
    getPlanReport.mockResolvedValue({ data: buildReport() })
    exportPlanReport.mockResolvedValue(new Blob(['export-content']))
  })

  it('头部与阶段概览：计划名/轮次/终态/耗时/已知问题数 + 合并计数/通过率/重跑轮次', async () => {
    const wrapper = await mountView()

    expect(getPlanReport).toHaveBeenCalledWith(9, { page: 1, page_size: 20 })
    expect(wrapper.text()).toContain('夜间回归计划')
    expect(wrapper.text()).toContain('第 2 轮')
    expect(wrapper.text()).toContain('有条件通过')
    expect(wrapper.text()).toContain('耗时：2 分 5 秒')
    expect(wrapper.text()).toContain('已知问题：1 条')
    expect(wrapper.text()).toContain('触发者：admin')

    const cards = wrapper.findAll('.stage-card')
    expect(cards.length).toBe(2)
    expect(cards[0].find('.stage-no').text()).toBe('1')
    expect(cards[0].text()).toContain('登录冒烟集')
    expect(cards[0].text()).toContain('严格阻断')
    expect(cards[0].find('.stage-status').text()).toBe('已通过')
    expect(cards[0].text()).toContain('通过率：100%')
    expect(cards[0].text()).toContain('用例数：2')
    expect(cards[0].text()).toContain('重跑轮次：1')
    expect(cards[0].text()).toContain('已知问题：0')

    expect(cards[1].text()).toContain('部分通过')
    expect(cards[1].text()).toContain('人工确认')
    expect(cards[1].text()).toContain('失败 1')
    expect(cards[1].text()).toContain('重跑轮次：1')
    expect(cards[1].text()).toContain('已知问题：1')
    wrapper.unmount()
  })

  it('用例明细：状态/触发来源/耗时/已知问题标记/失败原因逐条可见', async () => {
    const wrapper = await mountView()

    const rows = wrapper.findAll('.el-table__row')
    expect(rows.length).toBe(2)
    expect(wrapper.find('.cases-card').text()).toContain('共 25 条用例结果')

    const failedRow = rows[0]
    expect(failedRow.text()).toContain('优惠券校验')
    expect(failedRow.text()).toContain('失败')
    expect(failedRow.text()).toContain('重跑')
    expect(failedRow.text()).toContain('1.2 秒')
    expect(failedRow.text()).toContain('已知问题')
    expect(failedRow.text()).toContain('断言失败：优惠券金额不符')

    // 未标记的通过用例不显示已知问题标签
    const passedRow = rows[1]
    expect(passedRow.text()).toContain('登录成功')
    expect(passedRow.text()).toContain('计划执行')
    expect(passedRow.text()).not.toContain('已知问题')
    wrapper.unmount()
  })

  it('用例明细「报告」按阶段集与最近一轮 id 跳转单条报告', async () => {
    const wrapper = await mountView()

    const link = wrapper.find('.el-table__row .case-report-link')
    expect(link.exists()).toBe(true)
    await link.trigger('click')
    await flushPromises()

    expect(testRouter.currentRoute.value.path).toBe('/ui-auto/projects/1/suites/6/runs/41')
    wrapper.unmount()
  })

  it('用例明细：阶段测试集已删除时不提供报告跳转', async () => {
    const report = buildReport()
    report.stages[1].suite = null
    getPlanReport.mockResolvedValue({ data: report })
    const wrapper = await mountView()

    expect(wrapper.findAll('.case-report-link').length).toBe(1)
    // 阶段 1 的集仍在，链接可跳；阶段 2 的集已删，该行为空
    expect(wrapper.findAll('.el-table__row')[0].find('.case-report-link').exists()).toBe(false)
    wrapper.unmount()
  })

  it('#116 用例行「查看报告」按 report_id 直达明细，无 report_id 不显示', async () => {
    const report = buildReport()
    // 老数据无 report_id：该行不提供直达
    report.cases.results[1].report_id = null
    getPlanReport.mockResolvedValue({ data: report })
    const wrapper = await mountView()

    const rows = wrapper.findAll('.el-table__row')
    const directBtns = rows[0].findAll('button').filter((b) => b.text() === '查看报告')
    expect(directBtns.length).toBe(1)
    expect(rows[1].findAll('button').filter((b) => b.text() === '查看报告').length).toBe(0)

    await directBtns[0].trigger('click')
    await flushPromises()
    expect(testRouter.currentRoute.value.path).toBe('/ui-auto/projects/1/reports/501/detail')
    wrapper.unmount()
  })

  it('#116 失败行内联缩略图：有 fail_screenshot 显示并点击跳详情，通过行无图', async () => {
    const wrapper = await mountView()

    const rows = wrapper.findAll('.el-table__row')
    const thumb = rows[0].find('img.fail-thumb')
    expect(thumb.exists()).toBe(true)
    expect(thumb.attributes('src')).toBe('/api/v1/ui/reports/501/screenshot/fail_001.png/')
    // 通过行无图（fail_screenshot 空）
    expect(rows[1].find('img.fail-thumb').exists()).toBe(false)

    await thumb.trigger('click')
    await flushPromises()
    expect(testRouter.currentRoute.value.path).toBe('/ui-auto/projects/1/reports/501/detail')
    wrapper.unmount()
  })

  it('分页：翻页按新的 page 重新拉取报告', async () => {
    const wrapper = await mountView()

    await wrapper.find('.el-pagination .btn-next').trigger('click')
    await flushPromises()

    expect(getPlanReport).toHaveBeenLastCalledWith(9, { page: 2, page_size: 20 })
    wrapper.unmount()
  })

  it('非终态：提示「执行中，非最终结论」并禁用两个导出按钮', async () => {
    const report = buildReport({
      plan_run: { ...buildReport().plan_run, status: 'running', status_display: '执行中' },
      incomplete: true,
    })
    getPlanReport.mockResolvedValue({ data: report })
    const wrapper = await mountView()

    expect(wrapper.find('.incomplete-alert').text()).toContain('执行中，非最终结论')
    const wordBtn = wrapper.find('.export-word')
    const pdfBtn = wrapper.find('.export-pdf')
    expect(wordBtn.attributes('disabled')).toBeDefined()
    expect(pdfBtn.attributes('disabled')).toBeDefined()

    await wordBtn.trigger('click')
    await flushPromises()
    expect(exportPlanReport).not.toHaveBeenCalled()
    wrapper.unmount()
  })

  it('导出 Word：调接口并触发 blob 下载', async () => {
    const { createUrlSpy, revokeSpy } = stubObjectUrl()
    const wrapper = await mountView()

    await wrapper.find('.export-word').trigger('click')
    await flushPromises()

    expect(exportPlanReport).toHaveBeenCalledWith(9, 'word')
    expect(createUrlSpy).toHaveBeenCalled()
    expect(revokeSpy).toHaveBeenCalledWith('blob:mock-url')
    wrapper.unmount()
  })

  it('导出 PDF：调接口并触发 blob 下载', async () => {
    const { createUrlSpy, revokeSpy } = stubObjectUrl()
    const wrapper = await mountView()

    await wrapper.find('.export-pdf').trigger('click')
    await flushPromises()

    expect(exportPlanReport).toHaveBeenCalledWith(9, 'pdf')
    expect(createUrlSpy).toHaveBeenCalled()
    expect(revokeSpy).toHaveBeenCalledWith('blob:mock-url')
    wrapper.unmount()
  })

  it('导出中防重入：请求未返回时重复点击不再发起导出', async () => {
    stubObjectUrl()
    let resolveExport
    exportPlanReport.mockImplementation(() => new Promise((resolve) => { resolveExport = resolve }))
    const wrapper = await mountView()

    await wrapper.find('.export-word').trigger('click')
    await flushPromises()
    await wrapper.find('.export-word').trigger('click')
    await flushPromises()

    expect(exportPlanReport).toHaveBeenCalledTimes(1)

    resolveExport(new Blob(['export-content']))
    await flushPromises()
    wrapper.unmount()
  })

  it('「返回进度页」跳回本轮进度页', async () => {
    const wrapper = await mountView()

    const btn = wrapper.findAll('button').find((b) => b.text().includes('返回进度页'))
    await btn.trigger('click')
    await flushPromises()

    expect(testRouter.currentRoute.value.path).toBe('/ui-auto/projects/1/plans/7/runs/9')
    wrapper.unmount()
  })
})
