import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { enableAutoUnmount, flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { createRouter, createWebHistory } from 'vue-router'
import ElementPlus, { ElMessageBox } from 'element-plus'

import SessionWorkbench from '../SessionWorkbench.vue'

// US-SESSION-01 PBI-04-FE：验证面板（三模式 / 连续跑 dry-run / 失败卡片闭环 / 逐步跑控制组 / 体检详情 / picking 冻结）
// 脚手架同 SessionWorkbenchShell.spec（自动卸载 + localStorage stub + WS/api 替身）
enableAutoUnmount(afterEach)

vi.stubGlobal('localStorage', (() => {
  let s = {}
  return {
    getItem: (k) => (k in s ? s[k] : null),
    setItem: (k, v) => { s[k] = String(v) },
    removeItem: (k) => { delete s[k] },
    clear: () => { s = {} },
  }
})())

vi.mock('@/utils/wsClient', () => ({
  createWsClient: vi.fn(() => ({ connect: vi.fn(), close: vi.fn(), send: vi.fn() })),
  WS_FAIL_THRESHOLD: 3,
}))

vi.mock('@/api/agent', () => ({
  listAgents: vi.fn().mockResolvedValue({ data: { results: [], count: 0 } }),
}))

import {
  createDebugSession, debugCancelPick, debugEnterPick, debugPickAt, debugPickShot,
  debugResumeFrom, debugRerunStep,
  dryRunSession, getDebugStatus, getDryRunStatus, getLatestDryRun, getRecordSession,
  getRecordSteps, probeLocator,
} from '@/api/uiAuto'

const mocks = vi.hoisted(() => ({
  mockSessionStopped: {
    id: 1, name: '登录流程录制', host: 'https://example.com',
    status: 'stopped', project: 1, step_count: 2,
  },
  // 无掩码步：startDebug 直建不弹敏感值窗
  mockSteps: {
    data: {
      results: [
        { id: 1, seq: 1, action: 'open', method: '', value: 'https://example.com', input_value: '', element: null, element_name: '' },
        { id: 2, seq: 2, action: 'click', method: 'css selector', value: '#submit', input_value: '', element: 5, element_name: 'submit_btn' },
      ],
      total: 2,
    },
  },
  readySnap: (over = {}) => ({
    debug_id: 7, status: 'ready', cursor: 0, running_continuous: false,
    paused: true, page_url: 'https://example.com/login', created_at: '2026-01-01T00:00:00',
    results: [],
    ...over,
  }),
}))

const readySnap = mocks.readySnap

vi.mock('@/api/uiAuto', () => ({
  getRecordSession: vi.fn().mockResolvedValue({ data: structuredClone(mocks.mockSessionStopped) }),
  getRecordSteps: vi.fn().mockResolvedValue(structuredClone(mocks.mockSteps)),
  createRecordStep: vi.fn().mockResolvedValue({ data: { id: 10, seq: 3, action: 'assert_text' } }),
  getElements: vi.fn().mockResolvedValue({ data: { results: [], total: 0 } }),
  stopRecordSession: vi.fn().mockResolvedValue({ data: { status: 'stopped' } }),
  updateRecordStep: vi.fn().mockResolvedValue({ data: {} }),
  deleteRecordStep: vi.fn().mockResolvedValue({ data: {} }),
  matchRecordElements: vi.fn().mockResolvedValue({ data: { total: 2, exact_matched: 0, has_suggestions: 0, unmatched: 2, details: [] } }),
  probeLocator: vi.fn().mockResolvedValue({ data: { step_id: 2, hit_count: 1, elem_index: 0, page_url: 'https://example.com' } }),
  createDebugSession: vi.fn().mockResolvedValue({ data: { debug_id: 7 } }),
  getActiveDebug: vi.fn().mockResolvedValue({ data: { debug_id: null } }),
  extractAuth: vi.fn().mockResolvedValue({ data: { extraction_id: 9 } }),
  getAuthExtractionStatus: vi.fn().mockResolvedValue({ data: { status: 'success', error: '' } }),
  refreshAuthProfile: vi.fn().mockResolvedValue({ message: '一键重放刷新已启动', data: { mode: 'replay', extraction_id: 21 } }),
  getDebugStatus: vi.fn().mockResolvedValue({ data: mocks.readySnap() }),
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
  getLatestDryRun: vi.fn().mockResolvedValue({ data: null }),
  debugPickShot: vi.fn().mockResolvedValue({ data: { screenshot: 'data:image/jpeg;base64,cGlja3Nob3Q=' } }),
  debugPickAt: vi.fn().mockResolvedValue({ data: { clicked: true } }),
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
  ],
})

const mountView = async () => {
  testRouter.push('/ui-auto/projects/1/record-sessions/1')
  await testRouter.isReady()
  const wrapper = mount(SessionWorkbench, { global: { plugins: [testRouter, ElementPlus] } })
  await flushPromises()
  return wrapper
}

// 模式切换：直发 ElRadioGroup change（同旧 spec 的 $emit 范式）； pristine 模式无确认
const switchVerifyMode = async (wrapper, value) => {
  wrapper.findAllComponents({ name: 'ElRadioGroup' })
    .find((g) => g.classes().includes('verify-mode-group')).vm.$emit('change', value)
  await flushPromises()
}

// 面板逐步跑入口：开启 debug（无掩码步直建）并等快照回流
const startDebugFromPanel = async (wrapper) => {
  await switchVerifyMode(wrapper, 'stepwise')
  await wrapper.find('.stepwise-start-btn').trigger('click')
  await flushPromises()
  await flushPromises()
}

// 连续跑：以指定 dry-run 终态快照跑一轮
const runContinuousWith = async (wrapper, statusPayload) => {
  getDryRunStatus.mockResolvedValue({ data: statusPayload })
  await wrapper.find('.run-start-btn').trigger('click')
  await flushPromises()
}

describe('VerifyPanel F6：三模式互斥与切换确认', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
    localStorage.clear()
    getRecordSession.mockResolvedValue({ data: structuredClone(mocks.mockSessionStopped) })
    getRecordSteps.mockResolvedValue(structuredClone(mocks.mockSteps))
  })

  it('默认连续跑：三模式单选齐全，仅连续跑区可见', async () => {
    const wrapper = await mountView()
    const group = wrapper.find('.verify-mode-group')
    expect(group.exists()).toBe(true)
    expect(group.findAll('.el-radio').length).toBe(3)
    expect(group.text()).toContain('连续跑')
    expect(group.text()).toContain('只探测')
    expect(group.text()).toContain('逐步跑')
    expect(wrapper.find('.verify-section-continuous').attributes('style') || '').not.toContain('display: none')
    expect(wrapper.find('.verify-section-probe').attributes('style')).toContain('display: none')
    expect(wrapper.find('.verify-section-stepwise').attributes('style')).toContain('display: none')
    wrapper.unmount()
  })

  it(' pristine 切换直切不弹确认（只探测区可见，连续跑区隐藏）', async () => {
    const confirmSpy = vi.spyOn(ElMessageBox, 'confirm')
    const wrapper = await mountView()
    await switchVerifyMode(wrapper, 'probe')
    expect(confirmSpy).not.toHaveBeenCalled()
    expect(wrapper.find('.verify-section-probe').attributes('style') || '').not.toContain('display: none')
    expect(wrapper.find('.verify-section-continuous').attributes('style')).toContain('display: none')
    confirmSpy.mockRestore()
    wrapper.unmount()
  })

  it('连续跑有结果态时切走弹确认：取消保持原模式，放行才切换', async () => {
    getDryRunStatus.mockResolvedValue({
      data: { run_id: 555, status: 'success', total: 1, passed: 1, failed: 0, steps: [], error: '', failure_screenshot: '' },
    })
    const wrapper = await mountView()
    await wrapper.find('.run-start-btn').trigger('click')
    await flushPromises()
    expect(wrapper.find('.verify-run-result').exists()).toBe(true)
    // 取消分支
    const confirmSpy = vi.spyOn(ElMessageBox, 'confirm').mockRejectedValue(new Error('cancel'))
    await switchVerifyMode(wrapper, 'probe')
    expect(confirmSpy).toHaveBeenCalled()
    expect(wrapper.find('.verify-section-continuous').attributes('style') || '').not.toContain('display: none')
    // 放行分支
    confirmSpy.mockResolvedValue(true)
    await switchVerifyMode(wrapper, 'probe')
    expect(wrapper.find('.verify-section-probe').attributes('style') || '').not.toContain('display: none')
    confirmSpy.mockRestore()
    wrapper.unmount()
  })
})

describe('VerifyPanel F7/F8：连续跑结果流与失败卡片分类', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
    localStorage.clear()
    getRecordSession.mockResolvedValue({ data: structuredClone(mocks.mockSessionStopped) })
    getRecordSteps.mockResolvedValue(structuredClone(mocks.mockSteps))
  })

  it('F7：失败终态呈现步骤状态流（失败行标红）+ 错误信息 + 失败截图 + 失败卡片', async () => {
    const wrapper = await mountView()
    await runContinuousWith(wrapper, {
      run_id: 555, status: 'failed', total: 2, passed: 1, failed: 1,
      steps: [
        { seq: 1, action: 'open', action_label: '打开页面', result: '成功', ok: true },
        { seq: 2, action: 'click', action_label: '点击', result: 'locator: waiting for #submit', ok: false },
      ],
      error: '第 2 步失败', failure_screenshot: 'data:image/jpeg;base64,x',
    })
    // 壳装配 getPayload：试跑载荷随脚本（O10①）；本会话无掩码步故无 secrets
    expect(dryRunSession).toHaveBeenCalledWith(1, { script: 'def run(page):\n    return True\n' })
    const result = wrapper.find('.verify-run-result')
    expect(result.exists()).toBe(true)
    expect(result.text()).toContain('验证失败')
    const rows = result.findAll('.verify-run-step')
    expect(rows.length).toBe(2)
    expect(rows[1].classes()).toContain('failed')
    expect(result.text()).toContain('第 2 步失败')
    expect(wrapper.find('.verify-shot-img').exists()).toBe(true)
    // 失败卡片（定位类 → 就地修复）
    expect(wrapper.find('.fail-card').exists()).toBe(true)
    expect(wrapper.find('.fail-repair-btn').exists()).toBe(true)
    wrapper.unmount()
  })

  it('F7：blocked 终态呈现前置阻断留痕 alert', async () => {
    const wrapper = await mountView()
    await runContinuousWith(wrapper, {
      run_id: 555, status: 'blocked', total: 0, passed: 0, failed: 0,
      steps: [], error: '前置用例未通过', failure_screenshot: '',
    })
    expect(wrapper.find('.verify-blocked-alert').exists()).toBe(true)
    expect(wrapper.find('.verify-blocked-alert').text()).toContain('前置用例未通过')
    wrapper.unmount()
  })

  it('F8：断言失败 → 去改期望值；超时 → 再跑一次该步', async () => {
    const wrapper = await mountView()
    // 断言失败（action 前缀 assert 判 assert 类）
    await runContinuousWith(wrapper, {
      run_id: 555, status: 'failed', total: 1, passed: 0, failed: 1,
      steps: [{ seq: 2, action: 'assert_text', action_label: '断言文本', result: '断言失败：期望包含「欢迎」', ok: false }],
      error: '', failure_screenshot: '',
    })
    expect(wrapper.find('.fail-edit-btn').exists()).toBe(true)
    expect(wrapper.find('.fail-repair-btn').exists()).toBe(false)
    // 再次连续跑：超时失败（无定位/断言关键词 → timeout 类）
    await runContinuousWith(wrapper, {
      run_id: 555, status: 'failed', total: 1, passed: 0, failed: 1,
      steps: [{ seq: 2, action: 'click', action_label: '点击', result: 'Timeout 30000ms exceeded', ok: false }],
      error: '', failure_screenshot: '',
    })
    expect(wrapper.find('.fail-rerun-btn').exists()).toBe(true)
    expect(wrapper.find('.fail-repair-btn').exists()).toBe(false)
    wrapper.unmount()
  })
})

describe('VerifyPanel 步骤流四要素（定位值列/断言标签/continued/#91-C 折叠平移回归）', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
    localStorage.clear()
    getRecordSession.mockResolvedValue({ data: structuredClone(mocks.mockSessionStopped) })
    getRecordSteps.mockResolvedValue(structuredClone(mocks.mockSteps))
  })

  it('断言步骤带标签、定位值列透出、失败-已继续标 continued、同画面组折叠/展开、失败行永不折叠', async () => {
    const wrapper = await mountView()
    await runContinuousWith(wrapper, {
      run_id: 555, status: 'failed', total: 5, passed: 4, failed: 1,
      steps: [
        { seq: 1, action: 'open', action_label: '打开页面', target: 'https://example.com', result: '成功', ok: true },
        { seq: 2, action: 'assert_text', action_label: '断言文本', target: '#msg', result: '成功', ok: true, group: { head: true, size: 2, start: 2, end: 3 } },
        { seq: 3, action: 'click', action_label: '点击', target: '#ok', result: '成功', ok: true, group: { head: false, size: 2, start: 2, end: 3 } },
        { seq: 4, action: 'click', action_label: '点击', target: '#retry', result: '失败-已继续：重试后成功', ok: true },
        { seq: 5, action: 'click', action_label: '点击', target: '#boom', result: '失败：元素不可见', ok: false, group: { head: false, size: 2, start: 5, end: 6 } },
      ],
      error: '', failure_screenshot: '',
    })
    const rows = wrapper.findAll('.verify-run-step')
    expect(rows.length).toBe(5)
    // 断言标签 + 定位值列（行内首个 el-tag 是组头角标，断言标签在其后）
    expect(rows[1].findAll('.el-tag').some((t) => t.text() === '断言')).toBe(true)
    expect(rows[1].text()).toContain('#msg')
    // #91-C：组头角标；组内非首行折叠为「同上 ⤴」（内容不渲染）
    expect(rows[1].text()).toContain('同画面 ×2')
    expect(rows[2].text()).toContain('同上 ⤴')
    expect(rows[2].text()).not.toContain('#ok')
    // 失败行永不折叠（带 group 也完整渲染）
    expect(rows[4].classes()).toContain('failed')
    expect(rows[4].text()).toContain('#boom')
    expect(rows[4].text()).not.toContain('同上')
    // continued 标识（失败-已继续）
    expect(rows[3].classes()).toContain('continued')
    // 点击「同上 ⤴」展开该步
    await rows[2].find('.same-tag').trigger('click')
    await flushPromises()
    expect(wrapper.findAll('.verify-run-step')[2].text()).toContain('#ok')
    wrapper.unmount()
  })
})

describe('VerifyPanel F9：定位失败就地修复闭环编排', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
    localStorage.clear()
    getRecordSession.mockResolvedValue({ data: structuredClone(mocks.mockSessionStopped) })
    getRecordSteps.mockResolvedValue(structuredClone(mocks.mockSteps))
    createDebugSession.mockResolvedValue({ data: { debug_id: 7 } })
    // debug 建好后游标即停在失败步（step id=2 为 cursor=1），无需推进
    getDebugStatus.mockResolvedValue({
      data: readySnap({ cursor: 1, results: [{ step_id: 2, ok: false, error: 'locator: waiting for #submit' }] }),
    })
  })

  it('连续跑定位失败 → 就地修复：自动切逐步跑，先建 debug 再 enter_pick 目标步', async () => {
    const wrapper = await mountView()
    await runContinuousWith(wrapper, {
      run_id: 555, status: 'failed', total: 2, passed: 1, failed: 1,
      steps: [
        { seq: 1, action: 'open', action_label: '打开页面', result: '成功', ok: true },
        { seq: 2, action: 'click', action_label: '点击', result: 'locator: waiting for #submit', ok: false },
      ],
      error: '', failure_screenshot: '',
    })
    await wrapper.find('.fail-repair-btn').trigger('click')
    await flushPromises()
    await flushPromises()
    // 自动切到逐步跑（force 无确认）
    expect(wrapper.find('.verify-section-stepwise').attributes('style') || '').not.toContain('display: none')
    expect(createDebugSession).toHaveBeenCalled()
    expect(debugEnterPick).toHaveBeenCalledWith(7, 2)
    // 创建先于拾取
    expect(createDebugSession.mock.invocationCallOrder[0])
      .toBeLessThan(debugEnterPick.mock.invocationCallOrder[0])
    wrapper.unmount()
  })
})

describe('VerifyPanel F10：pick_result 三态卡片', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
    localStorage.clear()
    getRecordSession.mockResolvedValue({ data: structuredClone(mocks.mockSessionStopped) })
    getRecordSteps.mockResolvedValue(structuredClone(mocks.mockSteps))
    createDebugSession.mockResolvedValue({ data: { debug_id: 7 } })
  })

  it('改库成功：呈现「影响 N 步」', async () => {
    getDebugStatus.mockResolvedValue({
      data: readySnap({ cursor: 1, pick_result: { updated: 'element', affected_steps: [2, 5, 9] } }),
    })
    const wrapper = await mountView()
    await startDebugFromPanel(wrapper)
    const card = wrapper.find('.pick-element')
    expect(card.exists()).toBe(true)
    expect(card.text()).toContain('影响 3 步')
    wrapper.unmount()
  })

  it('未绑元素库：回填该步并标注未绑定', async () => {
    getDebugStatus.mockResolvedValue({
      data: readySnap({ cursor: 1, pick_result: { updated: 'step', bound: false, step_id: 2 } }),
    })
    const wrapper = await mountView()
    await startDebugFromPanel(wrapper)
    const card = wrapper.find('.pick-step')
    expect(card.exists()).toBe(true)
    expect(card.text()).toContain('未绑定元素库')
    wrapper.unmount()
  })

  it('409 冲突：呈现最新定位快照对比文案', async () => {
    getDebugStatus.mockResolvedValue({
      data: readySnap({
        cursor: 1,
        pick_result: { conflict: true, locator: { method: 'css selector', value: '#new-submit' } },
      }),
    })
    const wrapper = await mountView()
    await startDebugFromPanel(wrapper)
    const card = wrapper.find('.pick-conflict')
    expect(card.exists()).toBe(true)
    expect(card.text()).toContain('409')
    expect(card.text()).toContain('#new-submit')
    wrapper.unmount()
  })

  it('回写失败：error 分支透出失败原因（已退出拾取）', async () => {
    getDebugStatus.mockResolvedValue({
      data: readySnap({
        cursor: 1,
        pick_result: { updated: null, conflict: false, error: '目标步骤不存在或已删除' },
      }),
    })
    const wrapper = await mountView()
    await startDebugFromPanel(wrapper)
    const card = wrapper.find('.pick-error')
    expect(card.exists()).toBe(true)
    expect(card.text()).toContain('拾取回写失败')
    expect(card.text()).toContain('目标步骤不存在或已删除')
    wrapper.unmount()
  })
})

describe('VerifyPanel F11：逐步跑控制组（主按钮 + 折叠更多）', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
    localStorage.clear()
    getRecordSession.mockResolvedValue({ data: structuredClone(mocks.mockSessionStopped) })
    getRecordSteps.mockResolvedValue(structuredClone(mocks.mockSteps))
    createDebugSession.mockResolvedValue({ data: { debug_id: 7 } })
    getDebugStatus.mockResolvedValue({ data: readySnap({ cursor: 1 }) })
  })

  it('主按钮组直出；更多控制默认收起，展开后重跑该步/从该步继续按游标步调用', async () => {
    const wrapper = await mountView()
    await startDebugFromPanel(wrapper)
    const main = wrapper.find('.stepwise-main')
    expect(main.exists()).toBe(true)
    expect(main.text()).toContain('单步前进')
    expect(main.text()).toContain('连续执行')
    expect(main.text()).toContain('结束 debug')
    // 默认收起
    expect(wrapper.find('.stepwise-more').exists()).toBe(false)
    await wrapper.find('.stepwise-more-toggle').trigger('click')
    await flushPromises()
    const more = wrapper.find('.stepwise-more')
    expect(more.exists()).toBe(true)
    // 游标 cursor=1 → step id=2
    await more.findAll('button').find((b) => b.text() === '重跑该步').trigger('click')
    await flushPromises()
    expect(debugRerunStep).toHaveBeenCalledWith(7, 2)
    await more.findAll('button').find((b) => b.text() === '从该步继续').trigger('click')
    await flushPromises()
    expect(debugResumeFrom).toHaveBeenCalledWith(7, 2)
    wrapper.unmount()
  })
})

describe('VerifyPanel F12：体检详情抽屉默认收起', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
    localStorage.clear()
    getRecordSession.mockResolvedValue({ data: structuredClone(mocks.mockSessionStopped) })
    getRecordSteps.mockResolvedValue(structuredClone(mocks.mockSteps))
    probeLocator.mockResolvedValue({
      data: {
        step_id: 2, hit_count: 1, elem_index: 0, page_url: 'https://example.com',
        detail: { hits: [{ tag: 'button', id: 'del-btn', classes: [], role: '', text: '删除记录', attrs: {}, ancestors: [] }], total: 1, truncated: false },
      },
    })
  })

  it('详情默认收起；展开后呈现命中列表（回放取这个标注）', async () => {
    const wrapper = await mountView()
    await switchVerifyMode(wrapper, 'probe')
    expect(wrapper.find('.probe-detail-body').exists()).toBe(false)
    // 单步体检落 probeMap
    await wrapper.find('.probe-step-btn').trigger('click')
    await flushPromises()
    expect(probeLocator).toHaveBeenCalledWith(1, 2)
    expect(wrapper.find('.probe-detail-body').exists()).toBe(false)  // 有结果仍保持收起
    await wrapper.find('.probe-detail-toggle').trigger('click')
    await flushPromises()
    const body = wrapper.find('.probe-detail-body')
    expect(body.exists()).toBe(true)
    expect(body.text()).toContain('删除记录')
    expect(body.text()).toContain('回放取这个')
    wrapper.unmount()
  })
})

describe('VerifyPanel E1/E2：picking 冻结与 ended 重开', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
    localStorage.clear()
    getRecordSession.mockResolvedValue({ data: structuredClone(mocks.mockSessionStopped) })
    getRecordSteps.mockResolvedValue(structuredClone(mocks.mockSteps))
    createDebugSession.mockResolvedValue({ data: { debug_id: 7 } })
  })

  it('E1：picking 态步骤流只读冻结（编辑禁用 + 拖拽手柄冻结类），面板呈现拾取中卡片', async () => {
    getDebugStatus.mockResolvedValue({ data: readySnap({ status: 'picking', picking_step: 2 }) })
    const wrapper = await mountView()
    await startDebugFromPanel(wrapper)
    // 面板拾取中卡片
    expect(wrapper.find('.picking-card').exists()).toBe(true)
    expect(wrapper.find('.picking-card').text()).toContain('拾取中')
    // 步骤流冻结：编辑按钮禁用、拖拽手柄冻结类
    const row = wrapper.findAll('.el-table__row')[1]
    const editBtn = row.findAll('button').find((b) => b.text() === '编辑')
    expect(editBtn.attributes('disabled')).toBeDefined()
    expect(wrapper.find('.drag-handle').classes()).toContain('picking-frozen')
    // 取消拾取链路
    await wrapper.find('.cancel-pick-btn').trigger('click')
    await flushPromises()
    expect(debugCancelPick).toHaveBeenCalledWith(7)
    wrapper.unmount()
  })

  it('E1 补：picking 卡片实时画面（pick_shot 轮询喂入）+ 画面点选坐标换算回传 pick_at', async () => {
    getDebugStatus.mockResolvedValue({ data: readySnap({ status: 'picking', picking_step: 2 }) })
    const wrapper = await mountView()
    await startDebugFromPanel(wrapper)
    // 实时画面：pollDebug 在 picking 态调 pick_shot 喂入截图
    expect(debugPickShot).toHaveBeenCalledWith(7)
    const img = wrapper.find('.pick-shot-img')
    expect(img.exists()).toBe(true)
    // 坐标换算：显示 100x50 ← 原始 1280x720，点 (50,25) → (640,360)
    vi.spyOn(img.element, 'getBoundingClientRect')
      .mockReturnValue({ left: 0, top: 0, width: 100, height: 50 })
    Object.defineProperty(img.element, 'naturalWidth', { value: 1280, configurable: true })
    Object.defineProperty(img.element, 'naturalHeight', { value: 720, configurable: true })
    await img.trigger('click', { clientX: 50, clientY: 25 })
    await flushPromises()
    expect(debugPickAt).toHaveBeenCalledWith(7, 640, 360)
    wrapper.unmount()
  })

  it('debug 停驻态展示实时画面与当前页 URL', async () => {
    getDebugStatus.mockResolvedValue({ data: readySnap() })
    const wrapper = await mountView()
    await startDebugFromPanel(wrapper)
    expect(debugPickShot).toHaveBeenCalledWith(7)
    expect(wrapper.find('.debug-status-text').text()).toContain('https://example.com/login')
    const shot = wrapper.find('.debug-live-shot')
    expect(shot.exists()).toBe(true)
    expect(shot.find('.debug-live-img').exists()).toBe(true)
    expect(wrapper.find('.pick-shot-img').exists()).toBe(false)
    wrapper.unmount()
  })

  it('#125：「⛶ 浮窗」打开悬浮实时画面，关闭后回内嵌并记忆偏好', async () => {
    getDebugStatus.mockResolvedValue({ data: readySnap() })
    const wrapper = await mountView()
    await startDebugFromPanel(wrapper)
    expect(document.querySelector('.live-float')).toBeNull()
    await wrapper.find('.live-float-toggle').trigger('click')
    await flushPromises()
    expect(document.querySelector('.live-float')).toBeTruthy()
    expect(wrapper.find('.live-float-toggle').text()).toContain('收起浮窗')
    expect(localStorage.getItem('ui-auto.liveFloatEnabled')).toBe('1')
    document.querySelector('.lf-close').click()
    await flushPromises()
    expect(document.querySelector('.live-float')).toBeNull()
    expect(localStorage.getItem('ui-auto.liveFloatEnabled')).toBe('0')
    wrapper.unmount()
  })

  it('连续执行中复用状态快照逐帧刷新，不额外排队取帧', async () => {
    getDebugStatus.mockResolvedValue({
      data: readySnap({
        running_continuous: true,
        paused: false,
        live_shot: 'data:image/jpeg;base64,bGl2ZQ==',
      }),
    })
    const wrapper = await mountView()
    await startDebugFromPanel(wrapper)
    expect(debugPickShot).not.toHaveBeenCalled()
    const shot = wrapper.find('.debug-live-shot')
    expect(shot.exists()).toBe(true)
    expect(shot.text()).toContain('每步完成后刷新')
    expect(shot.find('.debug-live-img img').attributes('src')).toBe('data:image/jpeg;base64,bGl2ZQ==')
    wrapper.unmount()
  })

  it('E2：快照转 ended 后呈现「重新开启单步 debug」且无 picking/pick 卡片残留，点击重开', async () => {
    getDebugStatus.mockResolvedValue({ data: readySnap() })
    const wrapper = await mountView()
    await startDebugFromPanel(wrapper)
    expect(wrapper.text()).toContain('DEBUG')
    // 快照转 ended（下一轮 2s 轮询回流）
    getDebugStatus.mockResolvedValue({ data: readySnap({ status: 'ended' }) })
    await new Promise((r) => setTimeout(r, 2100))
    await flushPromises()
    const btn = wrapper.find('.stepwise-start-btn')
    expect(btn.exists()).toBe(true)
    expect(btn.text()).toContain('重新开启单步 debug')
    expect(wrapper.find('.picking-card').exists()).toBe(false)
    expect(wrapper.find('.pick-result-card').exists()).toBe(false)
    expect(wrapper.find('.debug-live-shot').exists()).toBe(false)
    // 重开：再次创建 debug
    getDebugStatus.mockResolvedValue({ data: readySnap() })
    await btn.trigger('click')
    await flushPromises()
    expect(createDebugSession).toHaveBeenCalledTimes(2)
    wrapper.unmount()
  })
})

describe('VerifyPanel 消亡项：工具栏 debug/体检入口移除', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
    localStorage.clear()
    getRecordSession.mockResolvedValue({ data: structuredClone(mocks.mockSessionStopped) })
    getRecordSteps.mockResolvedValue(structuredClone(mocks.mockSteps))
  })

  it('工具栏不再有「单步 debug」「全部体检」按钮；「更多」下拉整体消亡（PBI-05-FE）', async () => {
    const wrapper = await mountView()
    const toolbar = wrapper.find('.toolbar-actions')
    expect(toolbar.findAll('button').some((b) => b.text().includes('单步 debug'))).toBe(false)
    expect(toolbar.findAll('button').some((b) => b.text().includes('全部体检'))).toBe(false)
    // 「更多」下拉随 PBI-05 消亡，次要操作直出
    expect(wrapper.find('.toolbar-more').exists()).toBe(false)
    wrapper.unmount()
  })

  it('面板只探测模式提供「全部体检」入口并逐条调用 probeLocator', async () => {
    const wrapper = await mountView()
    await switchVerifyMode(wrapper, 'probe')
    const btn = wrapper.find('.probe-all-btn')
    expect(btn.exists()).toBe(true)
    expect(btn.text()).toBe('全部体检')
    await btn.trigger('click')
    await flushPromises()
    // mockSteps 仅 id=2（click）为可体检动作
    expect(probeLocator).toHaveBeenCalledWith(1, 2)
    expect(probeLocator).toHaveBeenCalledTimes(1)
    wrapper.unmount()
  })
})
