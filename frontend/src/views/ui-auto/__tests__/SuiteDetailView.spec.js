import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { createRouter, createWebHistory } from 'vue-router'
import ElementPlus, { ElMessage, ElMessageBox } from 'element-plus'

import SuiteDetailView from '../SuiteDetailView.vue'
import {
  addSuiteCases, getAuthProfiles, getCases, getSuite, getSuiteEstimate, getSuiteRuns,
  removeSuiteCase, runSuite,
} from '@/api/uiAuto'
import { getProjectMeta } from '@/api/project'
import { useShellStore } from '@/stores/shell'

// US-SUITE-01：API 层整体替身，不触网
vi.mock('@/api/uiAuto', () => ({
  getSuite: vi.fn(),
  getSuiteRuns: vi.fn(),
  getCases: vi.fn(),
  addSuiteCases: vi.fn(),
  removeSuiteCase: vi.fn(),
  runSuite: vi.fn(),
  getAuthProfiles: vi.fn(),
  getSuiteEstimate: vi.fn(),
}))

// US-NAV-01：去壳后项目上下文改取九字段 meta（无 env_vars/case_count）
vi.mock('@/api/project', () => ({
  getProjectMeta: vi.fn(),
}))

const SUITE = {
  id: 5, project: 1, name: '登录冒烟集', purpose_tag: 'smoke', purpose_tag_display: '冒烟',
  environment: 'https://dev.example.com', auth_profile: 3, auth_profile_name: 'admin',
  case_count: 2, last_run_status: 'running', last_run_id: 30,
  last_run_at: '2026-09-20T10:00:00',
  cases: [
    { id: 101, name: '登录成功', auth_profile: null, auth_profile_name: '' },
    { id: 102, name: '登录失败', auth_profile: 3, auth_profile_name: 'admin' },
  ],
}

const RUNS = [
  {
    id: 30, suite: 5, run_no: 3, status: 'running', status_display: '执行中', total: 2,
    trigger_source: 'single', trigger_source_display: '单次运行',
    pass_count: 1, fail_count: 0, blocked_count: 0, pass_rate: 50, duration: 0,
    started_at: '2026-09-20T10:00:00', finished_at: null,
    diff: { new_fail: 2, fixed: 1, persist_fail: 1 },  // running 行即使有 diff 也不展示角标
  },
  {
    id: 29, suite: 5, run_no: 2, status: 'partial', status_display: '部分通过', total: 2,
    trigger_source: 'single', trigger_source_display: '单次运行',
    pass_count: 1, fail_count: 1, blocked_count: 0, pass_rate: 50, duration: 42,
    started_at: '2026-09-19T10:00:00', finished_at: '2026-09-19T10:00:42',
    diff: { new_fail: 1, fixed: 2, persist_fail: 3 },
  },
  {
    id: 28, suite: 5, run_no: 1, status: 'success', status_display: '全部通过', total: 2,
    trigger_source: 'single', trigger_source_display: '单次运行',
    pass_count: 2, fail_count: 0, blocked_count: 1, pass_rate: 100, duration: 125,
    started_at: '2026-09-18T10:00:00', finished_at: '2026-09-18T10:02:05',
    diff: null,  // 首轮无上一轮可比
  },
]

const testRouter = createRouter({
  history: createWebHistory(),
  routes: [
    { path: '/ui-auto/projects/:projectId/suites', component: { template: '<div>suite-list</div>' } },
    { path: '/ui-auto/projects/:projectId/suites/:suiteId', component: SuiteDetailView },
    // US-SUITE-02：运行历史「报告」入口目标（用桩组件承接，仅校验导航）
    {
      path: '/ui-auto/projects/:projectId/suites/:suiteId/runs/:suiteRunId',
      component: { template: '<div>suite-report</div>' },
    },
  ],
})

const mountView = async (path = '/ui-auto/projects/1/suites/5') => {
  await testRouter.push(path)
  await testRouter.isReady()
  const wrapper = mount(SuiteDetailView, { global: { plugins: [testRouter, ElementPlus] } })
  await flushPromises()
  return wrapper
}

const findButton = (wrapper, text) => wrapper.findAll('button').find((b) => b.text().includes(text))
const findRow = (wrapper, text) =>
  wrapper.findAll('.el-table__row').find((r) => r.text().includes(text))
const overlayByTitle = (wrapper, title) =>
  wrapper.findAll('.el-overlay-dialog').find((o) => o.attributes('aria-label') === title)

describe('SuiteDetailView（US-SUITE-01 测试集详情）', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
    getSuite.mockResolvedValue({ data: structuredClone(SUITE) })
    getSuiteRuns.mockResolvedValue({ data: { results: structuredClone(RUNS), total: RUNS.length } })
    getCases.mockResolvedValue({ data: { results: [], total: 0 } })
    addSuiteCases.mockResolvedValue({ message: '已添加', data: { added: 1, skipped: 0 } })
    removeSuiteCase.mockResolvedValue({ message: '已移除' })
    runSuite.mockResolvedValue({
      message: '任务已提交',
      data: { suite_run_id: 31, run_ids: [301, 302], run_no: 4, total: 2 },
    })
    getAuthProfiles.mockResolvedValue({ data: { results: [{ id: 3, name: 'admin' }] } })
    getProjectMeta.mockResolvedValue({ data: { environments: ['https://dev.example.com'] } })
    getSuiteEstimate.mockResolvedValue({
      data: { total: 2, sampled: 2, estimated_seconds: 42 },
    })
  })

  it('头部渲染名称/标签/环境/登录态/用例数，成员用例表格就绪', async () => {
    const wrapper = await mountView('/ui-auto/projects/1/suites/5?tab=cases')
    // US-NAV-01：挂载拉取带 AbortController 的 signal，路由离开即取消
    expect(getSuite).toHaveBeenCalledWith(5, expect.objectContaining({ signal: expect.any(AbortSignal) }))

    expect(wrapper.text()).toContain('登录冒烟集')
    expect(wrapper.text()).toContain('冒烟')
    expect(wrapper.text()).toContain('https://dev.example.com')
    expect(wrapper.text()).toContain('admin')
    expect(wrapper.text()).toContain('用例数：2')

    const rows = wrapper.findAll('.el-table__row')
    expect(rows.length).toBeGreaterThanOrEqual(2)
    const member = findRow(wrapper, '登录成功')
    expect(member.text()).toContain('按环境默认')
    expect(findRow(wrapper, '登录失败').text()).toContain('admin')
    wrapper.unmount()
  })

  it('壳已缓存项目 meta 时环境候选直接复用，不再发 meta 请求', async () => {
    useShellStore().setMeta(1, { environments: ['https://shell.example.com'] })
    const wrapper = await mountView('/ui-auto/projects/1/suites/5?tab=cases')
    expect(getProjectMeta).not.toHaveBeenCalled()
    expect(wrapper.vm.$.setupState.projectEnvs).toEqual(['https://shell.example.com'])
    wrapper.unmount()
  })

  it('US-SUITE-02 AC1：默认 Tab 为运行历史，?tab=cases 才切到用例成员', async () => {
    const wrapper = await mountView()
    expect(wrapper.find('.el-tabs__item.is-active').text()).toContain('运行历史')
    expect(getSuiteRuns).toHaveBeenCalledWith(
      5,
      { page: 1, page_size: 20 },
      expect.objectContaining({ signal: expect.any(AbortSignal) }),
    )
    wrapper.unmount()

    const casesWrapper = await mountView('/ui-auto/projects/1/suites/5?tab=cases')
    expect(casesWrapper.find('.el-tabs__item.is-active').text()).toContain('用例')
    casesWrapper.unmount()
  })

  it('空集：顶部「运行」置灰且点击不发起运行', async () => {
    getSuite.mockResolvedValue({ data: { ...structuredClone(SUITE), cases: [] } })
    const wrapper = await mountView()

    const runBtn = findButton(wrapper, '运行')
    expect(runBtn.attributes('disabled')).toBeDefined()
    await runBtn.trigger('click')
    await flushPromises()
    expect(runSuite).not.toHaveBeenCalled()
    wrapper.unmount()
  })

  it('添加用例弹窗：过滤已加入与试跑临时用例，确认后批量加入并刷新详情', async () => {
    getCases.mockResolvedValue({
      data: {
        results: [
          { id: 101, name: '登录成功' },             // 已在集中
          { id: 103, name: '下单成功' },
          { id: 104, name: '试跑临时', is_temp: true },
        ],
        total: 3,
      },
    })
    const wrapper = await mountView()

    await findButton(wrapper, '添加用例').trigger('click')
    await flushPromises()

    expect(getCases).toHaveBeenCalledWith(1, { page: 1, page_size: 100, keyword: undefined })
    const overlay = overlayByTitle(wrapper, '添加用例')
    const rows = overlay.findAll('.el-table__row')
    expect(rows.length).toBe(1)
    expect(rows[0].text()).toContain('下单成功')

    await rows[0].find('.el-checkbox input[type="checkbox"]').setValue(true)
    await flushPromises()
    await findButton(overlay, '添加选中').trigger('click')
    await flushPromises()

    expect(addSuiteCases).toHaveBeenCalledWith(5, [103])
    expect(getSuite).toHaveBeenCalledTimes(2)
    wrapper.unmount()
  })

  it('移除成员需确认，确认后按 (suiteId, caseId) 调接口并刷新', async () => {
    vi.spyOn(ElMessageBox, 'confirm').mockResolvedValue('confirm')
    const wrapper = await mountView()

    const member = findRow(wrapper, '登录成功')
    await member.findAll('button').find((b) => b.text() === '移除').trigger('click')
    await flushPromises()

    expect(removeSuiteCase).toHaveBeenCalledWith(5, 101)
    expect(getSuite).toHaveBeenCalledTimes(2)
    wrapper.unmount()
  })

  it('集已设置环境：运行确认文案含「N 条用例，将并发执行（受项目并发上限约束）」并切到运行历史', async () => {
    const confirmSpy = vi.spyOn(ElMessageBox, 'confirm').mockResolvedValue('confirm')
    const wrapper = await mountView()

    await findButton(wrapper, '运行').trigger('click')
    await flushPromises()

    expect(confirmSpy).toHaveBeenCalledWith(
      expect.stringContaining('2 条用例，将并发执行（受项目并发上限约束）'),
      '运行测试集：登录冒烟集',
      expect.objectContaining({ confirmButtonText: '确认运行' }),
    )
    expect(runSuite).toHaveBeenCalledWith(5, '')
    // 运行后切到运行历史并重新拉取（初始 1 次 + 运行后 1 次）
    expect(wrapper.find('.el-tabs__item.is-active').text()).toContain('运行历史')
    expect(getSuiteRuns.mock.calls.length).toBeGreaterThanOrEqual(2)
    wrapper.unmount()
  })

  it('运行历史状态映射：执行中/部分通过/全部通过 + 通过率/计数/耗时', async () => {
    const wrapper = await mountView()

    const running = findRow(wrapper, '第 3 轮')
    expect(running.text()).toContain('执行中')
    expect(running.text()).toContain('进行中')

    const partial = findRow(wrapper, '第 2 轮')
    expect(partial.text()).toContain('部分通过')
    expect(partial.text()).toContain('50%')
    expect(partial.text()).toContain('1 / 1 / 0')
    expect(partial.text()).toContain('42 秒')

    const success = findRow(wrapper, '第 1 轮')
    expect(success.text()).toContain('全部通过')
    expect(success.text()).toContain('100%')
    expect(success.text()).toContain('2 分 5 秒')
    wrapper.unmount()
  })

  it('US-SUITE-02 AC1：运行历史含「触发来源」列', async () => {
    const wrapper = await mountView()
    expect(wrapper.text()).toContain('触发来源')
    expect(findRow(wrapper, '第 2 轮').text()).toContain('单次运行')
    wrapper.unmount()
  })

  it('US-SUITE-02 diff 角标：↑新增 / ↓修复 / =持续，0 与 running/首轮隐藏', async () => {
    const wrapper = await mountView()

    const partial = findRow(wrapper, '第 2 轮')
    expect(partial.find('.diff-badge--up').text()).toBe('↑1')
    expect(partial.find('.diff-badge--down').text()).toBe('↓2')
    expect(partial.find('.diff-badge--same').text()).toBe('=3')

    // running 行不展示（数据仍在变化），首轮 diff=null 也不展示
    expect(findRow(wrapper, '第 3 轮').find('.diff-badge').exists()).toBe(false)
    expect(findRow(wrapper, '第 1 轮').find('.diff-badge').exists()).toBe(false)
    wrapper.unmount()
  })

  it('diff 计数为 0 的维度不渲染角标', async () => {
    getSuiteRuns.mockResolvedValue({
      data: {
        results: [{
          id: 29, suite: 5, run_no: 2, status: 'success', status_display: '全部通过',
          total: 2, pass_count: 2, fail_count: 0, blocked_count: 0, pass_rate: 100,
          duration: 30, started_at: '2026-09-19T10:00:00', finished_at: '2026-09-19T10:00:30',
          diff: { new_fail: 0, fixed: 0, persist_fail: 0 },
        }],
        total: 1,
      },
    })
    const wrapper = await mountView()
    expect(findRow(wrapper, '第 2 轮').find('.diff-badge').exists()).toBe(false)
    wrapper.unmount()
  })

  it('US-SUITE-02 运行历史「报告」入口跳该轮集报告页', async () => {
    const wrapper = await mountView()

    const row = findRow(wrapper, '第 3 轮')
    await row.findAll('button').find((b) => b.text() === '报告').trigger('click')
    await flushPromises()

    expect(testRouter.currentRoute.value.path)
      .toBe('/ui-auto/projects/1/suites/5/runs/30')
    wrapper.unmount()
  })

  it('存在 queued/running 时 3 秒轮询；卸载后定时器清理', async () => {
    vi.useFakeTimers()
    const wrapper = await mountView()
    const callsAfterMount = getSuiteRuns.mock.calls.length

    await vi.advanceTimersByTimeAsync(3100)
    await flushPromises()
    expect(getSuiteRuns.mock.calls.length).toBe(callsAfterMount + 1)
    // 轮询请求静默（不弹全局 toast，失败由页面容错）
    expect(getSuiteRuns).toHaveBeenLastCalledWith(5, { page: 1, page_size: 20 }, { silent: true })

    wrapper.unmount()
    const callsAfterUnmount = getSuiteRuns.mock.calls.length
    await vi.advanceTimersByTimeAsync(10000)
    await flushPromises()
    expect(getSuiteRuns.mock.calls.length).toBe(callsAfterUnmount)
    vi.useRealTimers()
  })

  it('US-NAV-01 卸载即取消在途挂载请求（AbortController abort）', async () => {
    // 详情请求悬挂：断言 signal 在卸载时被 abort，而不是等响应回来再丢弃
    getSuite.mockImplementation(() => new Promise(() => {}))
    const wrapper = await mountView()
    const { signal } = getSuite.mock.calls[0][1]
    expect(signal.aborted).toBe(false)

    wrapper.unmount()
    expect(signal.aborted).toBe(true)
  })

  it('轮询静默失败达 3 次后停轮询并提示', async () => {
    getSuiteRuns
      .mockResolvedValueOnce({ data: { results: structuredClone(RUNS), total: RUNS.length } })
      .mockRejectedValue(new Error('boom'))
    const warnSpy = vi.spyOn(ElMessage, 'warning')
    vi.useFakeTimers()
    const wrapper = await mountView()

    for (let i = 0; i < 3; i += 1) {
      await vi.advanceTimersByTimeAsync(3100)
      await flushPromises()
    }
    expect(warnSpy).toHaveBeenCalledWith('运行状态查询失败，已停止自动刷新')

    const callsAfterStop = getSuiteRuns.mock.calls.length
    await vi.advanceTimersByTimeAsync(10000)
    await flushPromises()
    expect(getSuiteRuns.mock.calls.length).toBe(callsAfterStop)
    wrapper.unmount()
    vi.useRealTimers()
  })

  it('AC3 预计耗时：确认文案带历史预估（仅参考）', async () => {
    const confirmSpy = vi.spyOn(ElMessageBox, 'confirm').mockResolvedValue('confirm')
    const wrapper = await mountView()

    await findButton(wrapper, '运行').trigger('click')
    await flushPromises()

    expect(getSuiteEstimate).toHaveBeenCalledWith(5)
    expect(confirmSpy.mock.calls[0][0]).toContain('2 条用例，将并发执行')
    expect(confirmSpy.mock.calls[0][0]).toContain('预计耗时约 42 秒')
    expect(confirmSpy.mock.calls[0][0]).toContain('基于 2/2 条用例历史')
    wrapper.unmount()
  })

  it('全部 blocked 显示「全部阻断」，0 秒显示「不足 1 秒」', async () => {
    getSuiteRuns.mockResolvedValue({
      data: {
        results: [{
          id: 40, suite: 5, run_no: 4, status: 'failed', status_display: '全部失败',
          total: 2, pass_count: 0, fail_count: 0, blocked_count: 2, pass_rate: 0,
          duration: 0, started_at: '2026-09-21T10:00:00',
          finished_at: '2026-09-21T10:00:00',
        }],
        total: 1,
      },
    })
    const wrapper = await mountView()
    const row = findRow(wrapper, '第 4 轮')

    expect(row.text()).toContain('全部阻断')
    expect(row.text()).not.toContain('全部失败')
    expect(row.text()).toContain('不足 1 秒')
    wrapper.unmount()
  })
})
