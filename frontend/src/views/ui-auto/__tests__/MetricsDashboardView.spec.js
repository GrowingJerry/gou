import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { createRouter, createWebHistory } from 'vue-router'
import ElementPlus from 'element-plus'

import MetricsDashboardView from '../MetricsDashboardView.vue'
import {
  aggregateMetrics, getMetricsDashboard, getMetricsHealth, getMetricsMatrix,
  getMetricsStability, getMetricsTrend,
} from '@/api/uiAuto'

vi.mock('@/api/uiAuto', () => ({
  getMetricsDashboard: vi.fn(),
  getMetricsTrend: vi.fn(),
  getMetricsMatrix: vi.fn(),
  getMetricsHealth: vi.fn(),
  getMetricsStability: vi.fn(),
  aggregateMetrics: vi.fn(),
}))

vi.mock('@/utils/wsClient', () => ({
  createWsClient: vi.fn(() => ({ connect: vi.fn(), close: vi.fn(), send: vi.fn() })),
  WS_FAIL_THRESHOLD: 3,
}))

const storage = {}
vi.stubGlobal('localStorage', {
  getItem: (key) => (key in storage ? storage[key] : null),
  setItem: (key, value) => { storage[key] = String(value) },
  removeItem: (key) => { delete storage[key] },
  clear: () => { Object.keys(storage).forEach((key) => delete storage[key]) },
})

const dayText = (offset) => {
  const base = new Date(Date.UTC(2026, 8, 30))
  base.setUTCDate(base.getUTCDate() - offset)
  return base.toISOString().slice(0, 10)
}

const buildTrend = (days) => Array.from({ length: days }, (_, index) => ({
  date: dayText(days - 1 - index),
  pass: index % 10,
  total: 10,
}))

const buildDashboard = (overrides = {}) => ({
  days: 30,
  has_data: true,
  cards: {
    pass_rate: 0.876, exec_count_7d: 42, avg_duration_ms: 1832,
    block_rate: 0.04, element_fail_count: 3,
  },
  trend: buildTrend(30),
  trend_suites: [{ suite_id: 1, suite_name: '冒烟集' }],
  matrix: [
    { suite_id: 1, suite_name: '冒烟集', pass_rate: 0.92, run_count: 3, pass: 11, fail: 1, blocked: 0 },
    { suite_id: 2, suite_name: '空集', pass_rate: null, run_count: 0, pass: 0, fail: 0, blocked: 0 },
  ],
  health: [
    { element_id: 7, element_name: '提交按钮', fail_count: 5, suggest_fix: true },
    { element_id: 8, element_name: '帮助链接', fail_count: 2, suggest_fix: false },
  ],
  stability: {
    stable_top3: [{ case_id: 3, case_name: '登录-正常', pass_rate: 1.0, sample_count: 21 }],
    unstable_top3: [{ case_id: 9, case_name: '导出报表', pass_rate: 0.4, sample_count: 15 }],
  },
  meta: {
    min_samples_ok: true, min_days_ok: true,
    first_report_at: '2026-08-30T10:00:00Z',
    last_aggregated_at: '2026-10-20T00:10:00Z',
  },
  ...overrides,
})

const testRouter = createRouter({
  history: createWebHistory(),
  routes: [
    { path: '/ui-auto/projects/:projectId/metrics', component: MetricsDashboardView },
    { path: '/ui-auto/projects/:projectId/elements', component: { template: '<div>elements</div>' } },
    { path: '/ui-auto/projects/:projectId/suites/:suiteId', component: { template: '<div>suite</div>' } },
  ],
})

const mountView = async (path = '/ui-auto/projects/1/metrics?days=30') => {
  await testRouter.push(path)
  await testRouter.isReady()
  const wrapper = mount(MetricsDashboardView, {
    global: { plugins: [testRouter, ElementPlus] },
  })
  await flushPromises()
  return wrapper
}

const findButton = (wrapper, text) =>
  wrapper.findAll('button').find((button) => button.text().includes(text))

describe('MetricsDashboardView（US-METRICS-02 大报表页）', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
    localStorage.clear()
    getMetricsDashboard.mockResolvedValue({ data: buildDashboard() })
    getMetricsTrend.mockResolvedValue({ data: { days: 30, suite_id: 1, trend: buildTrend(30) } })
    getMetricsMatrix.mockResolvedValue({
      data: { days: 30, matrix: buildDashboard().matrix, trend_suites: [] },
    })
    getMetricsHealth.mockResolvedValue({ data: { days: 30, health: buildDashboard().health } })
    getMetricsStability.mockResolvedValue({
      data: { days: 30, stability: buildDashboard().stability },
    })
    aggregateMetrics.mockResolvedValue({ message: 'ok', data: { recomputed: true } })
  })

  it('默认 30 天档，首屏单请求拉五区块', async () => {
    const wrapper = await mountView('/ui-auto/projects/1/metrics')
    expect(getMetricsDashboard).toHaveBeenCalledTimes(1)
    expect(getMetricsDashboard).toHaveBeenCalledWith(1, 30)
    expect(wrapper.text()).toContain('通过率')
    expect(wrapper.text()).toContain('近 7 天执行次数')
    expect(wrapper.text()).toContain('通过率趋势')
    expect(wrapper.text()).toContain('测试集通过率矩阵')
    expect(wrapper.text()).toContain('元素健康榜 Top10')
    expect(wrapper.text()).toContain('稳定性榜')
  })

  it('切档联动 + localStorage 记忆', async () => {
    const wrapper = await mountView()
    const radios = wrapper.findAll('.el-radio-button__original-radio')
    await radios[0].setValue(true)
    await flushPromises()
    expect(getMetricsDashboard).toHaveBeenLastCalledWith(1, 7)
    expect(localStorage.getItem('uitest_metrics_days')).toBe('7')
  })

  it('非法档位归一 30（URL ?days=99 / localStorage=14）', async () => {
    localStorage.setItem('uitest_metrics_days', '14')
    await mountView('/ui-auto/projects/1/metrics?days=99')
    expect(getMetricsDashboard).toHaveBeenCalledWith(1, 30)
  })

  it('has_data=false → 整页空态（不是积累期）', async () => {
    getMetricsDashboard.mockResolvedValue({
      data: buildDashboard({
        has_data: false,
        cards: {
          pass_rate: null, exec_count_7d: 0, avg_duration_ms: null,
          block_rate: null, element_fail_count: 2,
        },
        trend: buildTrend(30).map((point) => ({ ...point, pass: 0, total: 0 })),
      }),
    })
    const wrapper = await mountView()
    expect(wrapper.text()).toContain('该时间范围内暂无执行记录')
    expect(wrapper.find('.metrics-trend-chart').exists()).toBe(false)
    // 跨窗口快照不因整页空态被吞掉（element_fail_count 非零时提示）
    expect(wrapper.text()).toContain('当前项目存在 2 个失效元素')
  })

  it('有数据但样本不足 → 指标卡上方「数据积累期」标注', async () => {
    getMetricsDashboard.mockResolvedValue({
      data: buildDashboard({ meta: { ...buildDashboard().meta, min_samples_ok: false } }),
    })
    const wrapper = await mountView()
    expect(wrapper.text()).toContain('数据积累期')
    expect(wrapper.text()).not.toContain('该时间范围内暂无执行记录')
  })

  it('A-2 失败 → 区块失败占位，重试走分区端点', async () => {
    getMetricsDashboard.mockRejectedValueOnce(new Error('502'))
    const wrapper = await mountView()
    const failures = wrapper.findAll('.block-failure')
    expect(failures.length).toBeGreaterThanOrEqual(4)
    const trendFailure = failures.find((node) => node.text().includes('趋势'))
    await trendFailure.find('button').trigger('click')
    await flushPromises()
    expect(getMetricsTrend).toHaveBeenCalledWith(1, 30, null)
    expect(wrapper.find('svg.trend-svg').exists()).toBe(true)
  })

  it('指标卡数值格式（%/ms→s/整数）', async () => {
    const wrapper = await mountView()
    const values = wrapper.findAll('.metric-value').map((node) => node.text())
    expect(values[0]).toBe('87.6%')
    expect(values[1]).toBe('42')
    expect(values[2]).toBe('1.8 s')
    expect(values[3]).toBe('4.0%')
    expect(values[4]).toBe('3')
  })

  it('SVG 趋势按档位点数渲染，hover 出现日期 tooltip', async () => {
    const wrapper = await mountView()
    const svg = wrapper.find('svg.trend-svg')
    expect(svg.exists()).toBe(true)
    expect(svg.findAll('circle').length).toBe(30)
    const path = svg.find('path.trend-line').attributes('d')
    expect(path.split('L').length).toBe(30)
    svg.element.getBoundingClientRect = () => ({
      left: 0, top: 0, width: 720, height: 240, right: 720, bottom: 240, x: 0, y: 0,
    })
    await svg.trigger('mousemove', { clientX: 300 })
    expect(wrapper.find('.trend-tooltip').exists()).toBe(true)
    expect(wrapper.find('.tooltip-value').text()).toMatch(/\/ 10/)
  })

  it('测试集叠加只刷新趋势', async () => {
    const wrapper = await mountView()
    const select = wrapper.findComponent({ name: 'ElSelect' })
    expect(select.exists()).toBe(true)
    select.vm.$emit('update:modelValue', 1)
    select.vm.$emit('change', 1)
    await flushPromises()
    expect(getMetricsDashboard).toHaveBeenCalledTimes(1)
    expect(getMetricsTrend).toHaveBeenLastCalledWith(1, 30, 1)
  })

  it('矩阵 pass_rate=null 显示「—」并按色阶标记', async () => {
    const wrapper = await mountView()
    const rows = wrapper.findAll('.matrix-table .el-table__row')
    expect(rows.length).toBe(2)
    expect(rows[0].text()).toContain('92.0%')
    expect(rows[0].find('.rate-good').exists()).toBe(true)
    const naRow = rows[1]
    expect(naRow.text()).toContain('—')
    expect(naRow.text()).not.toContain('0.0%')
  })

  it('矩阵行点击跳转测试集详情', async () => {
    const wrapper = await mountView()
    const rows = wrapper.findAll('.matrix-table .el-table__row')
    await rows[0].trigger('click')
    await flushPromises()
    expect(testRouter.currentRoute.value.path).toBe('/ui-auto/projects/1/suites/1')
  })

  it('健康榜 suggest_fix 行 [修复] 跳元素库失效 Tab 并带元素定位', async () => {
    const wrapper = await mountView()
    const rows = wrapper.findAll('.health-row')
    expect(rows.length).toBe(2)
    expect(rows[0].find('.fix-link').exists()).toBe(true)
    expect(rows[1].find('.fix-link').exists()).toBe(false)
    await rows[0].find('.fix-link').trigger('click')
    await flushPromises()
    expect(testRouter.currentRoute.value.path).toBe('/ui-auto/projects/1/elements')
    expect(testRouter.currentRoute.value.query).toMatchObject({ tab: 'stale', element: '7' })
  })

  it('稳定性榜样本不足显示「数据积累期」标注', async () => {
    getMetricsDashboard.mockResolvedValue({
      data: buildDashboard({ meta: { ...buildDashboard().meta, min_samples_ok: false } }),
    })
    const wrapper = await mountView()
    expect(wrapper.find('.accumulate-alert').exists()).toBe(true)
    expect(wrapper.text()).toContain('数据积累期')
  })

  it('刷新指标 → A-1 重算后重拉当前档', async () => {
    const wrapper = await mountView()
    await findButton(wrapper, '刷新指标').trigger('click')
    await flushPromises()
    expect(aggregateMetrics).toHaveBeenCalledWith(1)
    expect(getMetricsDashboard).toHaveBeenCalledTimes(2)
    expect(getMetricsDashboard).toHaveBeenLastCalledWith(1, 30)
  })
})

describe('MetricsDashboardView 去壳（US-NAV-01 B1）', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
    localStorage.clear()
    getMetricsDashboard.mockResolvedValue({ data: buildDashboard() })
  })

  it('可独立挂载：不渲染 旧壳 壳（无左菜单/顶栏），根节点为页面容器', async () => {
    const wrapper = await mountView()
    expect(wrapper.find('.subsystem-layout').exists()).toBe(false)
    expect(wrapper.findAll('.el-menu-item')).toHaveLength(0)
    expect(wrapper.find('.metrics-page').exists()).toBe(true)
    expect(wrapper.text()).toContain('通过率')
  })

  it('7/30/90 快速切换：先发的旧档位响应迟到后不覆盖新档位数据', async () => {
    let resolveStale
    getMetricsDashboard
      .mockImplementationOnce(() => new Promise((resolve) => { resolveStale = resolve }))
      .mockResolvedValueOnce({
        data: buildDashboard({ cards: { ...buildDashboard().cards, pass_rate: 0.5 } }),
      })
    const wrapper = await mountView('/ui-auto/projects/1/metrics?days=30')
    // 首屏 30 天请求仍挂起；切 7 天（第二次请求直接返回 50%）
    await wrapper.findAll('.el-radio-button__original-radio')[0].setValue(true)
    await flushPromises()
    expect(getMetricsDashboard).toHaveBeenLastCalledWith(1, 7)
    expect(wrapper.findAll('.metric-value')[0].text()).toBe('50.0%')
    // 旧 30 天响应迟到：代次已过期，不得覆盖 7 天结果
    resolveStale({ data: buildDashboard() })
    await flushPromises()
    expect(wrapper.findAll('.metric-value')[0].text()).toBe('50.0%')
    wrapper.unmount()
  })
})
