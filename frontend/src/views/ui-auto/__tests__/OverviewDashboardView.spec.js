import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { createRouter, createWebHistory } from 'vue-router'
import ElementPlus from 'element-plus'

import OverviewDashboardView from '../OverviewDashboardView.vue'
import overviewSource from '../OverviewDashboardView.vue?raw'
import { getProjectOverview } from '@/api/project'
import { useHelpStore } from '@/stores/help'

const progressMock = vi.hoisted(() => ({ allDone: false, agentState: 'todo' }))

vi.mock('@/api/project', () => ({
  getProjectOverview: vi.fn(),
}))

vi.mock('@/utils/guideProgress', () => ({
  useGuideProgress: () => ({
    steps: {
      agent: {
        state: progressMock.agentState,
        deviceName: progressMock.agentState === 'done' ? '本机 Agent' : '',
      },
      case: { state: 'todo' },
      suite: { state: 'todo' },
      report: { state: 'todo' },
    },
    allDone: { value: progressMock.allDone },
    loading: { value: false },
    reload: vi.fn(),
    retry: vi.fn(),
  }),
}))

const makeStorage = () => {
  let store = {}
  return {
    getItem: (k) => (k in store ? store[k] : null),
    setItem: (k, v) => { store[k] = String(v) },
    removeItem: (k) => { delete store[k] },
    clear: () => { store = {} },
  }
}

const DATES = [
  '2026-09-24', '2026-09-25', '2026-09-26', '2026-09-27',
  '2026-09-28', '2026-09-29', '2026-09-30',
]

const buildTrend = (rows) => DATES.map((date, index) => ({
  date,
  pass_count: rows[index]?.pass ?? 0,
  total_count: rows[index]?.total ?? 0,
  activity_count: rows[index]?.activity ?? 0,
}))

const DAY_ROWS = [
  { pass: 1, total: 1, activity: 1 },
  { pass: 2, total: 2, activity: 2 },
  { pass: 0, total: 1, activity: 1 },
  { pass: 3, total: 3, activity: 3 },
  { pass: 2, total: 2, activity: 2 },
  { pass: 4, total: 4, activity: 4 },
  { pass: 1, total: 2, activity: 2 },
]

const buildOverview = (overrides = {}) => ({
  pass_count: 13,
  fail_count: 2,
  blocked_count: 0,
  total_count: 15,
  activity_count: 15,
  has_runs: true,
  last_activity_at: '2026-09-30 15:02:11',
  last_activity_status: 'success',
  as_of: '2026-09-30 15:05:00',
  trend: buildTrend(DAY_ROWS),
  ...overrides,
})

const makeRouter = () => createRouter({
  history: createWebHistory(),
  routes: [
    {
      path: '/ui-auto/projects/:projectId/overview',
      name: 'UiAutoProjectOverview',
      component: OverviewDashboardView,
    },
    { path: '/ui-auto/projects/:projectId/cases', name: 'UiAutoCases', component: { template: '<div />' } },
    { path: '/ui-auto/projects/:projectId/suites', name: 'UiAutoSuites', component: { template: '<div />' } },
    { path: '/ui-auto/projects/:projectId/plans', name: 'UiAutoPlans', component: { template: '<div />' } },
    { path: '/ui-auto/projects/:projectId/reports', name: 'UiAutoReports', component: { template: '<div />' } },
    { path: '/ui-auto/projects/:projectId/agents', name: 'UiAutoAgents', component: { template: '<div />' } },
    {
      path: '/ui-auto/projects/:projectId/auth-profiles',
      name: 'UiAutoAuthProfiles',
      component: { template: '<div />' },
    },
  ],
})

const mountPage = async () => {
  const pinia = createPinia()
  setActivePinia(pinia)
  const router = makeRouter()
  router.push('/ui-auto/projects/3/overview')
  await router.isReady()
  const wrapper = mount(OverviewDashboardView, { global: { plugins: [pinia, router, ElementPlus] } })
  await flushPromises()
  return { wrapper, router, help: useHelpStore() }
}

const findButton = (wrapper, text) =>
  wrapper.findAll('button').find((button) => button.text().includes(text))

describe('OverviewDashboardView（US-NAV-01 项目概览）', () => {
  beforeEach(() => {
    progressMock.allDone = false
    progressMock.agentState = 'todo'
    vi.clearAllMocks()
    vi.stubGlobal('localStorage', makeStorage())
    getProjectOverview.mockResolvedValue({ data: buildOverview() })
  })

  it('概览内容使用项目壳可用全宽，不再限制为 980px', () => {
    expect(overviewSource).toContain('width: 100%')
    expect(overviewSource).not.toContain('max-width: 980px')
  })

  it('健康快照正常态：通过率环 + 活动数 + 最近活动 + sparkline', async () => {
    const { wrapper } = await mountPage()

    expect(getProjectOverview).toHaveBeenCalledWith(3)
    const ring = wrapper.find('svg.pass-rate-ring')
    expect(ring.exists()).toBe(true)
    expect(ring.classes()).toContain('is-ready')
    expect(ring.find('title').text()).toContain('通过率 87%')
    expect(ring.find('title').text()).toContain('13/15')
    expect(wrapper.text()).toContain('近 7 天活动')
    expect(wrapper.text()).toContain('数据截至 2026-09-30 15:05')
    expect(wrapper.find('.last-activity').text()).toContain('成功')
    expect(wrapper.find('.last-activity').text()).toContain('09-30 15:02')
    expect(wrapper.find('svg.trend-sparkline').exists()).toBe(true)
    expect(wrapper.text()).not.toContain('工作台')
  })

  it('has_runs=false：灰环「暂无运行」+ 无最近活动', async () => {
    getProjectOverview.mockResolvedValue({
      data: buildOverview({
        pass_count: 0,
        fail_count: 0,
        blocked_count: 0,
        total_count: 0,
        activity_count: 0,
        has_runs: false,
        last_activity_at: null,
        last_activity_status: '',
        trend: buildTrend([]),
      }),
    })
    const { wrapper } = await mountPage()

    const ring = wrapper.find('svg.pass-rate-ring')
    expect(ring.classes()).toContain('is-empty')
    expect(ring.find('title').text()).toBe('近 7 天暂无运行')
    expect(wrapper.find('.last-activity').text()).toContain('暂无活动')
    expect(wrapper.find('svg.trend-sparkline title').text()).toBe('近 7 天暂无执行')
  })

  it('仅排队/执行中（无终态）：环显示「运行中」+ 最近活动状态标签', async () => {
    getProjectOverview.mockResolvedValue({
      data: buildOverview({
        pass_count: 0,
        fail_count: 0,
        blocked_count: 0,
        total_count: 0,
        activity_count: 2,
        has_runs: false,
        last_activity_at: '2026-09-30 15:10:00',
        last_activity_status: 'running',
        trend: buildTrend([...Array(6).fill({}), { activity: 2 }]),
      }),
    })
    const { wrapper } = await mountPage()

    const ring = wrapper.find('svg.pass-rate-ring')
    expect(ring.classes()).toContain('is-running')
    expect(ring.find('title').text()).toContain('运行中 2 次')
    expect(wrapper.find('.last-activity').text()).toContain('执行中')
    expect(wrapper.find('.last-activity').text()).toContain('09-30 15:10')
  })

  it('接口失败：快照区灰态 + 重试，引导与快捷操作不受影响', async () => {
    getProjectOverview.mockRejectedValueOnce(new Error('502'))
    const { wrapper } = await mountPage()

    expect(wrapper.find('.snapshot-card').classes()).toContain('is-failed')
    expect(wrapper.find('.snapshot-failure').exists()).toBe(true)
    expect(wrapper.find('.guide-card').exists()).toBe(true)
    expect(wrapper.findAll('.quick-tile')).toHaveLength(4)

    await wrapper.find('.snapshot-failure button').trigger('click')
    await flushPromises()

    expect(getProjectOverview).toHaveBeenCalledTimes(2)
    expect(wrapper.find('.snapshot-failure').exists()).toBe(false)
    expect(wrapper.find('.snapshot-card').classes()).not.toContain('is-failed')
    expect(wrapper.find('svg.pass-rate-ring').exists()).toBe(true)
  })

  it('引导迁移等价：未收起且四步未完成时显示四步引导', async () => {
    const { wrapper } = await mountPage()

    expect(wrapper.find('.guide-card').exists()).toBe(true)
    expect(wrapper.findAll('.guide-step')).toHaveLength(4)
    expect(wrapper.text()).toContain('下载并启动 Agent')
    expect(wrapper.text()).toContain('录制你的第一个用例')
    expect(wrapper.text()).toContain('创建测试集并跑一轮')
    expect(wrapper.text()).toContain('查看报告与大报表')
    expect(wrapper.find('.help-entry').exists()).toBe(false)
  })

  it('引导迁移等价：四步全完成自动消退为「查看帮助」入口', async () => {
    progressMock.allDone = true
    const { wrapper, help } = await mountPage()

    expect(wrapper.find('.guide-card').exists()).toBe(false)
    expect(wrapper.find('.help-entry').exists()).toBe(true)

    await findButton(wrapper, '查看帮助').trigger('click')
    expect(help.visible).toBe(true)
  })

  it('引导迁移等价：手动收起写 localStorage 并原地保留帮助入口', async () => {
    const { wrapper } = await mountPage()

    await wrapper.find('.guide-dismiss').trigger('click')
    await flushPromises()

    expect(localStorage.getItem('uitest_guide_dismissed')).toBe('1')
    expect(wrapper.find('.guide-card').exists()).toBe(false)
    expect(wrapper.find('.help-entry').exists()).toBe(true)
  })

  it('引导迁移等价：已收起时直接显示帮助入口', async () => {
    localStorage.setItem('uitest_guide_dismissed', '1')
    const { wrapper } = await mountPage()

    expect(wrapper.find('.guide-card').exists()).toBe(false)
    expect(wrapper.find('.help-entry').exists()).toBe(true)
  })

  it('引导①「复制启动命令」携带一次性 add=1 参数', async () => {
    progressMock.agentState = 'done'
    const { wrapper, router } = await mountPage()

    await findButton(wrapper, '复制启动命令').trigger('click')
    await flushPromises()

    expect(router.currentRoute.value.name).toBe('UiAutoAgents')
    expect(router.currentRoute.value.query).toEqual({ add: '1' })
  })

  it('快捷操作只做导航，零 API 调用', async () => {
    const { wrapper, router } = await mountPage()
    const pushSpy = vi.spyOn(router, 'push')
    const callsBefore = getProjectOverview.mock.calls.length
    const actions = wrapper.findAll('[data-action]')

    expect(actions).toHaveLength(9)
    for (const action of actions) {
      await action.trigger('click')
      await flushPromises()
    }

    expect(pushSpy).toHaveBeenCalledTimes(9)
    expect(pushSpy.mock.calls.map(([location]) => location.name)).toEqual([
      'UiAutoCases', 'UiAutoSuites', 'UiAutoPlans', 'UiAutoReports',
      'UiAutoProjectOverview', 'UiAutoCases', 'UiAutoSuites', 'UiAutoReports', 'UiAutoAuthProfiles',
    ])
    expect(getProjectOverview.mock.calls.length).toBe(callsBefore)
  })

  it('环与 sparkline 的 SVG 文本等价（title 与 aria-label 一致）', async () => {
    const { wrapper } = await mountPage()

    const ring = wrapper.find('svg.pass-rate-ring')
    expect(ring.attributes('role')).toBe('img')
    expect(ring.find('title').text()).toBe(ring.attributes('aria-label'))
    expect(ring.find('title').text()).toContain('13/15')

    const spark = wrapper.find('svg.trend-sparkline')
    expect(spark.attributes('role')).toBe('img')
    expect(spark.find('title').text()).toBe(spark.attributes('aria-label'))
    expect(spark.find('title').text()).toBe('近 7 天执行 15 次，通过率 87%')

    const dayTitles = spark.findAll('g.spark-day').map((group) => group.find('title').text())
    expect(dayTitles).toHaveLength(7)
    expect(dayTitles[0]).toBe('2026-09-24 执行 1 次，通过 1/1')
    expect(dayTitles[6]).toBe('2026-09-30 执行 2 次，通过 1/2')
    expect(spark.findAll('rect.spark-bar')).toHaveLength(7)
    expect(spark.findAll('circle.spark-dot')).toHaveLength(7)
    expect(spark.findAll('polyline.spark-line')).toHaveLength(1)
    expect(spark.find('polyline.spark-line').attributes('points').split(' ')).toHaveLength(7)
  })
})
