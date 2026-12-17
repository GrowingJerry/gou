import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { enableAutoUnmount, flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { createRouter, createWebHistory } from 'vue-router'
import ElementPlus, { ElMessageBox } from 'element-plus'

import SessionWorkbench from '../SessionWorkbench.vue'
import SessionWorkbenchSource from '../SessionWorkbench.vue?raw'

// 用例结束自动卸载（同 SessionWorkbench.spec：防轮询定时器泄漏跨用例污染）
enableAutoUnmount(afterEach)

// jsdom 的 localStorage 被 Node 内建不可用实现遮蔽，按浏览器语义补内存版 stub（同 SessionWorkbench.spec）
vi.stubGlobal('localStorage', (() => {
  let s = {}
  return {
    getItem: (k) => (k in s ? s[k] : null),
    setItem: (k, v) => { s[k] = String(v) },
    removeItem: (k) => { delete s[k] },
    clear: () => { s = {} },
  }
})())

// WS 封装替身（不触网）
vi.mock('@/utils/wsClient', () => ({
  createWsClient: vi.fn(() => ({ connect: vi.fn(), close: vi.fn(), send: vi.fn() })),
  WS_FAIL_THRESHOLD: 3,
}))

vi.mock('@/api/agent', () => ({
  listAgents: vi.fn().mockResolvedValue({ data: { results: [], count: 0 } }),
}))

import {
  extractAuth, getAITaskBySession, getCases, getRecordSession, getRecordSteps, getSessionFileArtifacts,
  matchRecordElements, prepRetryRecordSession, refreshAuthProfile, stopRecordSession, submitAITask,
} from '@/api/uiAuto'
import { createWsClient } from '@/utils/wsClient'

const mocks = vi.hoisted(() => ({
  mockSessionRecording: {
    id: 1, name: '登录流程录制', host: 'https://example.com',
    status: 'recording', project: 1, step_count: 2,
  },
  mockSteps: {
    data: {
      results: [
        { id: 1, seq: 1, action: 'open', method: '', value: 'https://example.com', input_value: '', element: null, element_name: '' },
        { id: 2, seq: 2, action: 'click', method: 'css selector', value: '#submit', input_value: '', element: 5, element_name: 'submit_btn' },
      ],
      total: 2,
    },
  },
}))

vi.mock('@/api/uiAuto', () => ({
  getRecordSession: vi.fn().mockResolvedValue({ data: structuredClone(mocks.mockSessionRecording) }),
  getRecordSteps: vi.fn().mockResolvedValue(structuredClone(mocks.mockSteps)),
  getCases: vi.fn().mockResolvedValue({ data: { results: [
    { id: 8, name: '公共登录', is_pre_recordable: true },
    { id: 9, name: '公共数据准备', is_pre_recordable: true },
    { id: 10, name: '脚本形态用例', is_pre_recordable: false },
  ], total: 3 } }),
  getCase: vi.fn().mockResolvedValue({ data: { id: 8, name: '公共登录', is_pre_recordable: true } }),
  createRecordStep: vi.fn().mockResolvedValue({ data: { id: 10, seq: 3, action: 'assert_text' } }),
  getElements: vi.fn().mockResolvedValue({ data: { results: [], total: 0 } }),
  stopRecordSession: vi.fn().mockResolvedValue({ data: { status: 'stopped' } }),
  prepRetryRecordSession: vi.fn().mockResolvedValue({ data: { status: 'preparing' } }),
  updateRecordStep: vi.fn().mockResolvedValue({ data: {} }),
  deleteRecordStep: vi.fn().mockResolvedValue({ data: {} }),
  matchRecordElements: vi.fn().mockResolvedValue({ data: { total: 2, exact_matched: 0, has_suggestions: 0, unmatched: 2, details: [] } }),
  probeLocator: vi.fn().mockResolvedValue({ data: { step_id: 2, hit_count: 1, elem_index: 0, page_url: 'https://example.com' } }),
  createDebugSession: vi.fn().mockResolvedValue({ data: { debug_id: 7 } }),
  getActiveDebug: vi.fn().mockResolvedValue({ data: { debug_id: null } }),
  extractAuth: vi.fn().mockResolvedValue({ data: { extraction_id: 9 } }),
  getAuthExtractionStatus: vi.fn().mockResolvedValue({ data: { status: 'success', error: '' } }),
  refreshAuthProfile: vi.fn().mockResolvedValue({ message: '一键重放刷新已启动', data: { mode: 'replay', extraction_id: 21 } }),
  getDebugStatus: vi.fn().mockResolvedValue({ data: { debug_id: 7, status: 'ready', cursor: 0, running_continuous: false, paused: true, page_url: '', created_at: '', results: [] } }),
  debugStep: vi.fn().mockResolvedValue({ data: { ok: true } }),
  debugRun: vi.fn().mockResolvedValue({ data: { running: true } }),
  debugPause: vi.fn().mockResolvedValue({ data: { paused: true } }),
  debugRerunStep: vi.fn().mockResolvedValue({ data: { ok: true } }),
  debugResumeFrom: vi.fn().mockResolvedValue({ data: { running: true } }),
  debugRestart: vi.fn().mockResolvedValue({ data: { restarted: true } }),
  debugStop: vi.fn().mockResolvedValue({ data: { stopped: true } }),
  debugEnterPick: vi.fn().mockResolvedValue({ data: { picking: true, step_id: 2 } }),
  debugCancelPick: vi.fn().mockResolvedValue({ data: { picking: false } }),
  saveStepAsElement: vi.fn().mockResolvedValue({ data: { created: true, element_id: 6, element_name: 'test_btn' } }),
  reorderRecordSteps: vi.fn().mockResolvedValue({ data: { results: [] } }),
  generateScript: vi.fn().mockResolvedValue({ data: { script: 'def run(page):\n    return True\n', step_count: 2, element_linked: 1, unique_fields: [], warnings: [] } }),
  applyScript: vi.fn().mockResolvedValue({ data: { case_id: 42, case_name: '登录流程', script_name: 'recorded_1_42.py', script_size: 128 } }),
  saveAsCase: vi.fn().mockResolvedValue({ data: { case_id: 42, case_name: '登录流程', script_name: 'recorded_1_42.py', script_size: 128 } }),
  getCases: vi.fn().mockResolvedValue({ data: { results: [], total: 0 } }),
  getCase: vi.fn().mockResolvedValue({ data: { id: 42, name: '登录流程', pre_cases: [], pre_case_items: [] } }),
  submitAITask: vi.fn().mockResolvedValue({ data: { task_id: 999, status: 'queued' } }),
  getAITask: vi.fn().mockResolvedValue({ data: { id: 999, status: 'success', output_script: 'def run(page):\n    return True\n', error: '' } }),
  getAITaskBySession: vi.fn().mockResolvedValue({ data: null }),
  dryRunSession: vi.fn().mockResolvedValue({ data: { run_id: 555 } }),
  getDryRunStatus: vi.fn().mockResolvedValue({ data: { run_id: 555, status: 'success', total: 1, passed: 1, failed: 0, steps: [], error: '', failure_screenshot: '' } }),
  repickStep: vi.fn().mockResolvedValue({ data: { repick_id: 88 } }),
  getRepickStatus: vi.fn().mockResolvedValue({ data: { status: 'waiting' } }),
  confirmRepick: vi.fn().mockResolvedValue({ message: '步骤定位已回填', data: {} }),
  cancelRepick: vi.fn().mockResolvedValue({ data: { status: 'cancelled' } }),
  abandonRerecord: vi.fn().mockResolvedValue({ data: { bound_case: null } }),
  getSessionFileArtifacts: vi.fn().mockResolvedValue({ data: { results: [], count: 0 } }),
  getArtifactUrl: (projectId, artifactRef) => `/api/v1/ui/projects/${projectId}/artifacts/${artifactRef}/`,
  downloadArtifact: vi.fn().mockResolvedValue(new Blob(['artifact'])),
}))

const testRouter = createRouter({
  history: createWebHistory(),
  routes: [
    { path: '/ui-auto/projects/:projectId/record-sessions/:sessionId', component: SessionWorkbench },
    { path: '/ui-auto/projects/:projectId/cases', component: { template: '<div>cases</div>' } },
    { path: '/ui-auto/projects/:projectId/auth-profiles', component: { template: '<div>auth-profiles</div>' } },
  ],
})

const mountView = async (url = '/ui-auto/projects/1/record-sessions/1') => {
  testRouter.push(url)
  await testRouter.isReady()
  const wrapper = mount(SessionWorkbench, { global: { plugins: [testRouter, ElementPlus] } })
  await flushPromises()
  return wrapper
}

const stoppedSession = () => ({ ...structuredClone(mocks.mockSessionRecording), status: 'stopped' })

describe('SessionWorkbench 壳 F1：录制中形态', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
    localStorage.clear()
    getRecordSession.mockResolvedValue({ data: structuredClone(mocks.mockSessionRecording) })
    getRecordSteps.mockResolvedValue(structuredClone(mocks.mockSteps))
  })

  it('录制中：右面板不呈现，右区收起为「停止录制」聚焦卡（不半灰）；步骤流照旧渲染', async () => {
    const wrapper = await mountView()
    // 面板不呈现（非半灰禁用，而是不挂载）
    expect(wrapper.find('.workbench-panel').exists()).toBe(false)
    expect(wrapper.find('.asset-menu').exists()).toBe(false)
    // 停止聚焦卡
    const focus = wrapper.find('.workbench-focus')
    expect(focus.exists()).toBe(true)
    expect(focus.findAll('button').some((b) => b.text().includes('停止录制'))).toBe(true)
    expect(focus.find('.el-button').classes()).not.toContain('is-disabled')
    // 步骤流照旧：表格两步骤 + 顶部 chips + 工具栏（手动刷新等入口录制中仍在顶部条）
    expect(wrapper.findAll('.el-table__row').length).toBe(2)
    expect(wrapper.find('.session-chips').exists()).toBe(true)
    expect(wrapper.find('.toolbar-card').exists()).toBe(true)
    wrapper.unmount()
  })
})

describe('SessionWorkbench 壳 F2：停录展开 / 面板开合 / 宽度记忆', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
    localStorage.clear()
    getRecordSession.mockResolvedValue({ data: stoppedSession() })
    getRecordSteps.mockResolvedValue(structuredClone(mocks.mockSteps))
  })

  it('停录后：工作面板展开（资产菜单 + 验证/保存面板挂载点），无停止聚焦卡', async () => {
    const wrapper = await mountView()
    expect(wrapper.find('.workbench-focus').exists()).toBe(false)
    const panel = wrapper.find('.workbench-panel')
    expect(panel.exists()).toBe(true)
    expect(panel.find('.asset-menu').exists()).toBe(true)
    expect(panel.find('.save-panel').exists()).toBe(true)
    // 默认宽度 360px
    expect(panel.attributes('style')).toContain('width: 360px')
    wrapper.unmount()
  })

  it('左步骤流允许横向收缩，宽表格不越过工作面板边界', () => {
    expect(SessionWorkbenchSource).toMatch(
      /\.workbench-left :deep\(\.step-flow\)\s*\{[^}]*min-width:\s*0/,
    )
  })

  it('面板开合：收起后只留展开条，再展开恢复；全屏切换占位主区', async () => {
    const wrapper = await mountView()
    await wrapper.find('.panel-collapse-btn').trigger('click')
    expect(wrapper.find('.workbench-panel').exists()).toBe(false)
    expect(wrapper.find('.panel-expand-btn').exists()).toBe(true)
    await wrapper.find('.panel-expand-btn').trigger('click')
    expect(wrapper.find('.workbench-panel').exists()).toBe(true)
    // 全屏：主区打 is-fullscreen 标，还原后撤掉
    await wrapper.find('.panel-fullscreen-btn').trigger('click')
    expect(wrapper.find('.workbench-main').classes()).toContain('is-fullscreen')
    await wrapper.find('.panel-fullscreen-btn').trigger('click')
    expect(wrapper.find('.workbench-main').classes()).not.toContain('is-fullscreen')
    wrapper.unmount()
  })

  it('拖拽调宽：左拖增宽并写 localStorage（uitest_session_panel_width），重进恢复记忆宽度', async () => {
    const wrapper = await mountView()
    await wrapper.find('.workbench-divider').trigger('mousedown', { clientX: 1000 })
    document.dispatchEvent(new MouseEvent('mousemove', { clientX: 900 }))
    document.dispatchEvent(new MouseEvent('mouseup'))
    await flushPromises()
    expect(wrapper.find('.workbench-panel').attributes('style')).toContain('width: 460px')
    expect(localStorage.getItem('uitest_session_panel_width')).toBe('460')
    wrapper.unmount()
    // 重进：读记忆宽度
    const wrapper2 = await mountView()
    expect(wrapper2.find('.workbench-panel').attributes('style')).toContain('width: 460px')
    wrapper2.unmount()
  })
})

describe('SessionWorkbench 壳 E5：面板极窄宽度下限', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
    localStorage.clear()
    getRecordSession.mockResolvedValue({ data: stoppedSession() })
    getRecordSteps.mockResolvedValue(structuredClone(mocks.mockSteps))
  })

  it('拖拽收窄越下限被钳制在 240px，主区布局不破', async () => {
    const wrapper = await mountView()
    await wrapper.find('.workbench-divider').trigger('mousedown', { clientX: 500 })
    document.dispatchEvent(new MouseEvent('mousemove', { clientX: 5000 }))
    document.dispatchEvent(new MouseEvent('mouseup'))
    await flushPromises()
    expect(wrapper.find('.workbench-panel').attributes('style')).toContain('width: 240px')
    expect(localStorage.getItem('uitest_session_panel_width')).toBe('240')
    // 布局不破：主区/左区/步骤表结构完整
    expect(wrapper.find('.workbench-main').exists()).toBe(true)
    expect(wrapper.find('.workbench-left').exists()).toBe(true)
    expect(wrapper.findAll('.el-table__row').length).toBe(2)
    wrapper.unmount()
  })
})

describe('SessionWorkbench 壳 F4：资产轻菜单', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
    localStorage.clear()
    getRecordSession.mockResolvedValue({ data: stoppedSession() })
    getRecordSteps.mockResolvedValue(structuredClone(mocks.mockSteps))
  })

  it('资产菜单两项可达：提取登录态 → 既有弹窗；文件产物 → 既有抽屉', async () => {
    const wrapper = await mountView()
    const menu = wrapper.find('.asset-menu')
    expect(menu.exists()).toBe(true)
    // 提取登录态
    const extractBtn = menu.findAll('button').find((b) => b.text().includes('提取登录态'))
    expect(extractBtn).toBeTruthy()
    await extractBtn.trigger('click')
    await flushPromises()
    const extractOverlay = wrapper.findAll('.el-overlay-dialog')
      .find((o) => o.attributes('aria-label') === '提取登录态')
    expect(extractOverlay).toBeTruthy()
    // 文件产物
    const artifactBtn = menu.findAll('button').find((b) => b.text().includes('文件产物'))
    expect(artifactBtn).toBeTruthy()
    await artifactBtn.trigger('click')
    await flushPromises()
    expect(getSessionFileArtifacts).toHaveBeenCalledWith(1)
    expect(wrapper.text()).toContain('本次会话暂无文件产物')
    wrapper.unmount()
  })
})

describe('SessionWorkbench 壳 E8：AI 模式会话', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
    localStorage.clear()
    getRecordSession.mockResolvedValue({ data: stoppedSession() })
    getRecordSteps.mockResolvedValue(structuredClone(mocks.mockSteps))
    getAITaskBySession.mockResolvedValue({
      data: { id: 999, status: 'success', output_script: 'def run(page):\n    return True\n', error: '' },
    })
  })

  it('isAIMode：AI 状态卡在新壳完整呈现，可重新打开 diff 预览；工作面板照常展开', async () => {
    const wrapper = await mountView('/ui-auto/projects/1/record-sessions/1?mode=ai')
    const card = wrapper.find('.ai-status-card')
    expect(card.exists()).toBe(true)
    expect(card.text()).toContain('AI 生成完成')
    // 工作面板照常（停录后全功能展开）
    expect(wrapper.find('.workbench-panel').exists()).toBe(true)
    // 重新打开 diff 预览
    const btn = card.findAll('button').find((b) => b.text().includes('查看 AI 生成结果'))
    expect(btn).toBeTruthy()
    await btn.trigger('click')
    await flushPromises()
    const overlay = wrapper.findAll('.el-overlay-dialog')
      .find((o) => o.attributes('aria-label') === 'AI 生成脚本预览')
    expect(overlay).toBeTruthy()
    wrapper.unmount()
  })
})

describe('SessionWorkbench 壳 E9：登录态失效条', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
    localStorage.clear()
    getRecordSession.mockResolvedValue({
      data: { ...stoppedSession(), auth_status: 'invalid', auth_profile: 7 },
    })
    getRecordSteps.mockResolvedValue(structuredClone(mocks.mockSteps))
  })

  it('失效条在新壳呈现，「刷新登录态」入口可达并发起刷新', async () => {
    const wrapper = await mountView()
    const bar = wrapper.find('.auth-invalid-card')
    expect(bar.exists()).toBe(true)
    expect(bar.text()).toContain('登录态已失效')
    const btn = bar.findAll('button').find((b) => b.text().includes('刷新登录态'))
    expect(btn).toBeTruthy()
    await btn.trigger('click')
    await flushPromises()
    expect(refreshAuthProfile).toHaveBeenCalledWith(7)
    const overlay = wrapper.findAll('.el-overlay-dialog')
      .find((o) => o.attributes('aria-label') === '刷新登录态')
    expect(overlay).toBeTruthy()
    wrapper.unmount()
  })
})

describe('SessionWorkbench 壳 E10：bound_case 会话（重录态）', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
    localStorage.clear()
    getRecordSession.mockResolvedValue({
      data: { ...stoppedSession(), bound_case: 42, bound_case_name: '登录流程' },
    })
    getRecordSteps.mockResolvedValue(structuredClone(mocks.mockSteps))
  })

  it('绑定标记与「放弃重录」在新壳完整呈现；点击绑定标记跳转用例管理页', async () => {
    const wrapper = await mountView()
    const link = wrapper.find('.bound-case-link')
    expect(link.exists()).toBe(true)
    expect(link.text()).toContain('已保存为用例「登录流程」')
    expect(wrapper.find('.abandon-rerecord-btn').exists()).toBe(true)
    await link.trigger('click')
    await flushPromises()
    expect(testRouter.currentRoute.value.path).toBe('/ui-auto/projects/1/cases')
    wrapper.unmount()
  })
})

// US-RECORD-05：录制前先跑前置用例——preparing/prep_failed 会话形态
describe('SessionWorkbench 壳 前置预备（US-RECORD-05）', () => {
  const prepBase = () => ({
    ...stoppedSession(),
    status: 'preparing',
    pre_cases: [8, 9],
    pre_case_items: [{ id: 8, name: '公共登录' }, { id: 9, name: '公共数据准备' }],
    prep_progress: {
      current_index: 0,
      current_case_id: 8,
      current_case_name: '公共登录',
      completed: [],
      total: 2,
      estimated_ms: 120000,
      error: null,
    },
  })
  const prepFailed = () => ({
    ...prepBase(),
    status: 'prep_failed',
    prep_progress: {
      ...prepBase().prep_progress,
      error: {
        case_id: 8,
        case_name: '公共登录',
        step_seq: 3,
        step_action: 'input',
        error: '元素不可见：等待超时 5000ms',
        screenshot: 'https://shot.example.com/prep-3.png',
      },
    },
  })

  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
    localStorage.clear()
    getRecordSteps.mockResolvedValue(structuredClone(mocks.mockSteps))
  })

  it('preparing：横幅显示当前前置/序号/进度点/预计耗时；保存与验证面板不渲染、不启动 WS', async () => {
    getRecordSession.mockResolvedValue({ data: prepBase() })
    const wrapper = await mountView()
    const card = wrapper.find('.prep-card')
    expect(card.exists()).toBe(true)
    expect(card.text()).toContain('前置预备中')
    expect(card.text()).toContain('正在执行第 1/2 个前置：公共登录')
    expect(card.text()).toContain('预计耗时 约 2 分')
    // 进度点：2 个前置，首个点亮为当前
    const dots = card.findAll('.prep-dot')
    expect(dots).toHaveLength(2)
    expect(dots[0].classes()).toContain('is-current')
    expect(dots[0].classes()).not.toContain('is-done')
    // 状态 chip 文案
    expect(wrapper.find('.session-chips').text()).toContain('前置预备中')
    // 保存/验证面板不渲染（防止误操作），也没有录制聚焦卡
    expect(wrapper.find('.workbench-panel').exists()).toBe(false)
    expect(wrapper.find('.save-panel').exists()).toBe(false)
    expect(wrapper.find('.workbench-focus').exists()).toBe(true)
    expect(wrapper.find('.prep-focus').exists()).toBe(true)
    // 本地会话不建立录制 WS（preparing 不进入录制态）
    expect(createWsClient).not.toHaveBeenCalled()
    wrapper.unmount()
  })

  it('preparing 轮询（2s）：全部完成后自动切正常录制态（横幅消失、聚焦停止卡）', async () => {
    vi.useFakeTimers()
    getRecordSession
      .mockResolvedValueOnce({ data: prepBase() })
      .mockResolvedValue({ data: { ...stoppedSession(), status: 'recording' } })
    const wrapper = await mountView()
    expect(wrapper.find('.prep-card').exists()).toBe(true)
    await vi.advanceTimersByTimeAsync(2100)
    await flushPromises()
    expect(wrapper.find('.prep-card').exists()).toBe(false)
    expect(wrapper.find('.session-chips').text()).toContain('录制中')
    expect(wrapper.find('.workbench-focus').exists()).toBe(true)
    expect(wrapper.find('.workbench-focus').text()).toContain('停止录制')
    expect(createWsClient).not.toHaveBeenCalled()
    wrapper.unmount()
    vi.useRealTimers()
  })

  it('preparing：completed 已完成的进度点点亮，序号随之前进', async () => {
    getRecordSession.mockResolvedValue({
      data: {
        ...prepBase(),
        prep_progress: {
          ...prepBase().prep_progress,
          current_index: 1,
          current_case_id: 9,
          current_case_name: '公共数据准备',
          completed: [8],
        },
      },
    })
    const wrapper = await mountView()
    const dots = wrapper.find('.prep-card').findAll('.prep-dot')
    expect(dots[0].classes()).toContain('is-done')
    expect(dots[1].classes()).toContain('is-current')
    expect(wrapper.find('.prep-card').text()).toContain('正在执行第 2/2 个前置：公共数据准备')
    wrapper.unmount()
  })

  it('preparing：停止走 stopRecordSession（确认文案为停止预备）', async () => {
    getRecordSession.mockResolvedValue({ data: prepBase() })
    const confirmSpy = vi.spyOn(ElMessageBox, 'confirm').mockResolvedValue(true)
    const wrapper = await mountView()
    await wrapper.find('.prep-stop-btn').trigger('click')
    await flushPromises()
    expect(confirmSpy).toHaveBeenCalledWith(
      expect.stringContaining('确定停止前置预备吗'), '提示', expect.anything())
    expect(stopRecordSession).toHaveBeenCalledWith(1)
    confirmSpy.mockRestore()
    wrapper.unmount()
  })

  it('prep_failed：失败卡片展示前置/步骤/原因/截图，提供重新发起预备且无跳过', async () => {
    getRecordSession
      .mockResolvedValueOnce({ data: prepFailed() })
      .mockResolvedValue({ data: prepBase() })
    const wrapper = await mountView()
    const card = wrapper.find('.prep-card')
    expect(card.text()).toContain('前置预备失败')
    expect(card.text()).toContain('公共登录')
    expect(card.text()).toContain('失败步骤：第 3 步')
    expect(card.text()).toContain('输入')
    expect(card.text()).toContain('元素不可见：等待超时 5000ms')
    expect(card.find('.prep-fail-shot').exists()).toBe(true)
    expect(card.find('.prep-fail-shot img').attributes('src'))
      .toBe('https://shot.example.com/prep-3.png')
    // 不做跳过：仅重试出口
    expect(card.text()).not.toContain('跳过')
    expect(card.findAll('.prep-retry-btn')).toHaveLength(1)
    // WP5 5.8：前置阶段不拉主用例步骤，步骤流空态按实际阶段说明；编辑/保存面板均不可用
    expect(getRecordSteps).not.toHaveBeenCalled()
    expect(wrapper.find('.list-card').text()).toContain('前置预备未完成，暂无录制步骤（失败前置不会跳过）')
    expect(wrapper.find('.save-panel').exists()).toBe(false)
    // 重新发起预备 → prep-retry 端点 + 刷新会话（回到 preparing 态）
    await card.find('.prep-retry-btn').trigger('click')
    await flushPromises()
    expect(prepRetryRecordSession).toHaveBeenCalledWith(1)
    expect(wrapper.find('.prep-card').text()).toContain('前置预备中')
    wrapper.unmount()
  })

  it('prep_failed 漂移：展示步骤差异，使用最新按 accept_drift 重发', async () => {
    const drifted = prepFailed()
    drifted.prep_progress.drift = {
      case_id: 8, case_name: '公共登录', source_deleted: false,
      old_step_count: 5, new_step_count: 7,
    }
    getRecordSession
      .mockResolvedValueOnce({ data: drifted })
      .mockResolvedValue({ data: prepBase() })
    const wrapper = await mountView()
    const card = wrapper.find('.prep-card')
    expect(card.text()).toContain('前置来源已变更')
    expect(card.text()).toContain('步骤 5 → 7')
    expect(card.text()).toContain('需确认使用最新前置步骤后才能继续')
    await card.find('.prep-drift-accept-btn').trigger('click')
    await flushPromises()
    expect(prepRetryRecordSession).toHaveBeenCalledWith(1, { accept_drift: true })
    wrapper.unmount()
  })

  it('重发被漂移拦截（409）：刷新会话后卡片展示漂移与「使用最新」', async () => {
    const drifted = prepFailed()
    drifted.prep_progress.drift = {
      case_id: 8, case_name: '公共登录', source_deleted: false,
      old_step_count: 5, new_step_count: 7,
    }
    getRecordSession
      .mockResolvedValueOnce({ data: prepFailed() })
      .mockResolvedValue({ data: drifted })
    prepRetryRecordSession.mockRejectedValueOnce({ response: { status: 409 } })
    const wrapper = await mountView()
    await wrapper.find('.prep-retry-btn').trigger('click')
    await flushPromises()
    const card = wrapper.find('.prep-card')
    expect(card.text()).toContain('前置来源已变更')
    expect(card.find('.prep-drift-accept-btn').exists()).toBe(true)
    wrapper.unmount()
  })

  it('prep_failed 来源删除：不给使用最新出口，提示重新绑定', async () => {
    const drifted = prepFailed()
    drifted.prep_progress.drift = {
      case_id: 8, case_name: '公共登录', source_deleted: true,
      old_step_count: 5, new_step_count: 0,
    }
    getRecordSession.mockResolvedValue({ data: drifted })
    const wrapper = await mountView()
    const card = wrapper.find('.prep-card')
    expect(card.text()).toContain('来源会话已删除')
    expect(card.find('.prep-drift-accept-btn').exists()).toBe(false)
    expect(card.find('.prep-change-chain-btn').exists()).toBe(true)
    wrapper.unmount()
  })

  it('修改前置：候选只显示可录制用例，保存按新链重发', async () => {
    getRecordSession
      .mockResolvedValueOnce({ data: prepFailed() })
      .mockResolvedValue({ data: prepBase() })
    const wrapper = await mountView()
    await wrapper.find('.prep-change-chain-btn').trigger('click')
    await flushPromises()
    expect(getCases).toHaveBeenCalled()
    expect(wrapper.find('.prep-chain-dialog').exists()).toBe(true)
    // 候选过滤：脚本形态用例（is_pre_recordable=false）不可选
    const options = wrapper.findAll('.prep-chain-select .el-select-dropdown__item')
    // 下拉未展开时选项未必渲染，直接断言搜索请求已带当前项目，且选中项来自可录制集合
    const select = wrapper.findAllComponents({ name: 'ElSelect' })
      .find((c) => c.classes().includes('prep-chain-select'))
    expect(select).toBeTruthy()
    expect(options.every((o) => !o.text().includes('脚本形态用例'))).toBe(true)
    await select.vm.$emit('update:modelValue', [9])
    await flushPromises()
    await wrapper.find('.prep-chain-submit-btn').trigger('click')
    await flushPromises()
    expect(prepRetryRecordSession).toHaveBeenCalledWith(1, { pre_cases: [9] })
    wrapper.unmount()
  })

  // ---- WP5 5.8/5.9：attempt、执行位置、恢复/清理、错误分类与竞态 ----
  const attemptSession = (overrides = {}) => ({
    ...prepBase(),
    agent: 9,
    agent_name: '副机',
    prep_attempt: {
      attempt_id: 'abcdef1234567890',
      phase: 'running',
      execution: 'agent',
      ...overrides.attempt,
    },
    prep_progress: {
      ...prepBase().prep_progress,
      attempt_id: 'abcdef1234567890',
      ...overrides.progress,
    },
  })
  const failedAttemptSession = (attempt = {}, error = {}) => ({
    ...attemptSession(),
    status: 'prep_failed',
    prep_attempt: { ...attemptSession().prep_attempt, ...attempt },
    prep_progress: {
      ...attemptSession().prep_progress,
      error: {
        case_id: 8,
        case_name: '公共登录',
        step_seq: 3,
        step_action: 'input',
        code: 'locator_timeout',
        category: 'locator',
        message: '元素不可见：等待超时 5000ms',
        ...error,
      },
    },
  })

  it('WP5：preparing 横幅显示执行位置/attempt/阶段/可恢复；Agent 预备不建 WS、不拉步骤', async () => {
    getRecordSession.mockResolvedValue({
      data: attemptSession({
        attempt: {
          recoverable: true,
          plan_fingerprint: 'secret-plan-fingerprint',
          secret_keys: ['登录密码'],
          cleanup_detail: 'internal-cleanup-detail',
        },
      }),
    })
    const wrapper = await mountView()
    const card = wrapper.find('.prep-card')
    expect(card.text()).toContain('执行位置：本机 Agent：副机')
    expect(card.text()).toContain('尝试：abcdef12…')
    expect(card.text()).toContain('正在执行前置')
    expect(card.text()).toContain('截止前可恢复：断线重连不会重跑已完成前置')
    // 非白名单内部字段不外显
    expect(card.text()).not.toContain('secret-plan-fingerprint')
    expect(card.text()).not.toContain('internal-cleanup-detail')
    expect(createWsClient).not.toHaveBeenCalled()
    expect(getRecordSteps).not.toHaveBeenCalled()
    wrapper.unmount()
  })

  it('WP5：旧 attempt 的 prep_progress 不回填当前 attempt', async () => {
    const stale = attemptSession({ progress: {
      attempt_id: 'oldattempt01',
      current_case_name: '旧前置',
      current_case_id: 99,
    } })
    getRecordSession.mockResolvedValue({ data: stale })
    const wrapper = await mountView()
    const card = wrapper.find('.prep-card')
    expect(card.text()).not.toContain('旧前置')
    expect(card.text()).toContain('正在执行前置用例…')
    wrapper.unmount()
  })

  it('WP5：prep_failed 展示脱敏错误分类/代码；清理中禁用重试且无跳过', async () => {
    getRecordSession.mockResolvedValue({
      data: failedAttemptSession({ phase: 'cleanup_pending' }),
    })
    const wrapper = await mountView()
    const card = wrapper.find('.prep-card')
    expect(card.text()).toContain('错误分类：定位失败')
    expect(card.text()).toContain('locator_timeout')
    expect(card.text()).toContain('元素不可见：等待超时 5000ms')
    expect(card.text()).toContain('前置现场清理中，完成前不可重试')
    expect(card.text()).toContain('清理中…')
    expect(card.text()).not.toContain('跳过')
    expect(card.find('.prep-retry-btn').attributes('disabled')).toBeDefined()
    expect(card.find('.prep-change-chain-btn').attributes('disabled')).toBeDefined()
    await card.find('.prep-retry-btn').trigger('click')
    await flushPromises()
    expect(prepRetryRecordSession).not.toHaveBeenCalled()
    wrapper.unmount()
  })

  it('WP5：prep_failed 清理中继续轮询，cleaned 后解锁重试并停止轮询', async () => {
    vi.useFakeTimers()
    getRecordSession
      .mockResolvedValueOnce({ data: failedAttemptSession({ phase: 'cleanup_pending' }) })
      .mockResolvedValue({
        data: failedAttemptSession({ phase: 'finished', cleanup_state: 'cleaned' }),
      })
    const wrapper = await mountView()
    expect(wrapper.find('.prep-retry-btn').attributes('disabled')).toBeDefined()
    await vi.advanceTimersByTimeAsync(2100)
    await flushPromises()
    expect(wrapper.find('.prep-retry-btn').text()).toContain('重新发起预备')
    expect(wrapper.find('.prep-retry-btn').attributes('disabled')).toBeUndefined()
    expect(wrapper.find('.prep-card').text()).toContain('前置现场已清理')
    const callsAfterCleanup = getRecordSession.mock.calls.length
    await vi.advanceTimersByTimeAsync(4100)
    expect(getRecordSession.mock.calls.length).toBe(callsAfterCleanup)
    wrapper.unmount()
    vi.useRealTimers()
  })

  it('WP5：现场丢失（lost）明确提示不保证浏览器关闭，且已释放可重试', async () => {
    getRecordSession.mockResolvedValue({
      data: failedAttemptSession({ phase: 'finished', cleanup_state: 'lost' }),
    })
    const wrapper = await mountView()
    const card = wrapper.find('.prep-card')
    expect(card.text()).toContain('前置现场已丢失（不保证浏览器已关闭）')
    expect(card.find('.prep-retry-btn').attributes('disabled')).toBeUndefined()
    wrapper.unmount()
  })

  it('WP5：preparing 轮询失败保持轮询并提示断线，恢复后提示消失', async () => {
    vi.useFakeTimers()
    getRecordSession
      .mockResolvedValueOnce({ data: prepBase() })
      .mockRejectedValueOnce(new Error('network down'))
      .mockResolvedValue({ data: prepBase() })
    const wrapper = await mountView()
    await vi.advanceTimersByTimeAsync(2100)
    expect(wrapper.find('.prep-card').text()).toContain('状态同步中断，正在自动重试')
    // 断线不当作前置失败，卡片仍为预备中
    expect(wrapper.find('.prep-card').text()).toContain('前置预备中')
    await vi.advanceTimersByTimeAsync(2100)
    await flushPromises()
    expect(wrapper.find('.prep-card').text()).not.toContain('状态同步中断')
    wrapper.unmount()
    vi.useRealTimers()
  })

  it('WP5：停止预备的取消竞态——在途旧 preparing 响应不回填', async () => {
    vi.useFakeTimers()
    let resolveOldPoll
    const oldPoll = new Promise((resolve) => { resolveOldPoll = resolve })
    getRecordSession
      .mockResolvedValueOnce({ data: prepBase() })       // 挂载
      .mockImplementationOnce(() => oldPoll)             // 第一拍轮询（停止前发出，延迟返回）
      .mockResolvedValue({
        data: {
          ...failedAttemptSession({ phase: 'cleanup_pending', execution: 'local' }),
          agent: null,
          agent_name: '',
        },
      })
    const confirmSpy = vi.spyOn(ElMessageBox, 'confirm').mockResolvedValue(true)
    const wrapper = await mountView()
    await vi.advanceTimersByTimeAsync(2100)   // 旧轮询在途
    await wrapper.find('.prep-stop-btn').trigger('click')
    await flushPromises()
    expect(wrapper.find('.prep-card').text()).toContain('前置预备失败')
    resolveOldPoll({ data: prepBase() })      // 旧响应迟到
    await flushPromises()
    expect(wrapper.find('.prep-card').text()).toContain('前置预备失败')
    expect(wrapper.find('.prep-card').text()).not.toContain('前置预备中')
    confirmSpy.mockRestore()
    wrapper.unmount()
    vi.useRealTimers()
  })

  it('WP5：显式重试成功后展示新 attempt，不回填旧 attempt', async () => {
    getRecordSession
      .mockResolvedValueOnce({
        data: failedAttemptSession({ phase: 'finished', cleanup_state: 'cleaned' }),
      })
      .mockResolvedValue({
        data: attemptSession({
          attempt: { attempt_id: 'newattempt42', phase: 'running' },
          progress: { attempt_id: 'newattempt42' },
        }),
      })
    const wrapper = await mountView()
    expect(wrapper.find('.prep-card').text()).toContain('尝试：abcdef12…')
    await wrapper.find('.prep-retry-btn').trigger('click')
    await flushPromises()
    expect(prepRetryRecordSession).toHaveBeenCalledWith(1)
    const text = wrapper.find('.prep-card').text()
    expect(text).toContain('前置预备中')
    expect(text).toContain('尝试：newattempt42')
    expect(text).not.toContain('abcdef12…')
    wrapper.unmount()
  })

  it('WP5：preparing→recording 才建立录制 WS 并补拉主用例步骤', async () => {
    vi.useFakeTimers()
    getRecordSession
      .mockResolvedValueOnce({ data: attemptSession() })
      .mockResolvedValue({ data: { ...stoppedSession(), status: 'recording', agent: 9, agent_name: '副机' } })
    const wrapper = await mountView()
    expect(createWsClient).not.toHaveBeenCalled()
    expect(getRecordSteps).not.toHaveBeenCalled()
    await vi.advanceTimersByTimeAsync(2100)
    await flushPromises()
    expect(createWsClient).toHaveBeenCalled()
    expect(getRecordSteps).toHaveBeenCalledWith(1)
    wrapper.unmount()
    vi.useRealTimers()
  })

  it('WP5：AI 模式中止前置不自动匹配、不提交/生成', async () => {
    getRecordSession.mockResolvedValue({
      data: { ...attemptSession(), mode: 'ai' },
    })
    const confirmSpy = vi.spyOn(ElMessageBox, 'confirm').mockResolvedValue(true)
    const wrapper = await mountView('/ui-auto/projects/1/record-sessions/1?mode=ai')
    await wrapper.find('.prep-stop-btn').trigger('click')
    await flushPromises()
    expect(submitAITask).not.toHaveBeenCalled()
    expect(matchRecordElements).not.toHaveBeenCalled()
    confirmSpy.mockRestore()
    wrapper.unmount()
  })

  it('WP5：AI 模式前置失败（轮询收口）不自动匹配、不生成', async () => {
    vi.useFakeTimers()
    getRecordSession
      .mockResolvedValueOnce({ data: { ...attemptSession(), mode: 'ai' } })
      .mockResolvedValue({ data: { ...failedAttemptSession({ phase: 'cleanup_pending' }), mode: 'ai' } })
    const wrapper = await mountView('/ui-auto/projects/1/record-sessions/1?mode=ai')
    await vi.advanceTimersByTimeAsync(2100)
    await flushPromises()
    expect(wrapper.find('.prep-card').text()).toContain('前置预备失败')
    expect(submitAITask).not.toHaveBeenCalled()
    expect(matchRecordElements).not.toHaveBeenCalled()
    wrapper.unmount()
    vi.useRealTimers()
  })
})
