import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { DOMWrapper, enableAutoUnmount, flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { createRouter, createWebHistory } from 'vue-router'
import ElementPlus, { ElMessage, ElMessageBox, ElTable, ElTooltip } from 'element-plus'

import SessionWorkbench from '../SessionWorkbench.vue'
import StepCardFlow from '@/components/ui-auto/StepCardFlow.vue'
import HitDetailDrawer from '@/components/ui-auto/HitDetailDrawer.vue'

// 用例结束自动卸载：既有部分用例 mount 录制中会话后未 unmount，2s 轮询定时器泄漏
// 会跨用例触发 matchRecordElements 轮询调用（「停录后固化」断言被污染的历史 flake 根因）
enableAutoUnmount(afterEach)

// US-VIEW-01：本环境 jsdom 的 localStorage 被 Node 内建不可用实现遮蔽（sessionStorage 正常），
// 组件已做缺席降级；此处按浏览器语义补内存版 stub 供视图记忆用例断言
vi.stubGlobal('localStorage', (() => {
  let s = {}
  return {
    getItem: (k) => (k in s ? s[k] : null),
    setItem: (k, v) => { s[k] = String(v) },
    removeItem: (k) => { delete s[k] },
    clear: () => { s = {} },
  }
})())

// US-AGENT-03 PBI-05：WS 封装替身（不触网），用例内手工驱动 onOpen/onMessage/onClose
const wsMock = vi.hoisted(() => {
  const clients = []
  const createWsClient = vi.fn((options) => {
    const client = { options, connect: vi.fn(), close: vi.fn(), send: vi.fn() }
    clients.push(client)
    return client
  })
  return { clients, createWsClient }
})

vi.mock('@/utils/wsClient', () => ({
  createWsClient: wsMock.createWsClient,
  WS_FAIL_THRESHOLD: 3,
  WS_CLOSE_FORBIDDEN: 4403,
}))

vi.mock('@/api/agent', () => ({
  listAgents: vi.fn().mockResolvedValue({ data: { results: [], count: 0 } }),
}))

// 跨用例清理 WS 替身实例（describe 级 clearAllMocks 只清调用记录，不清本数组）
beforeEach(() => {
  wsMock.clients.length = 0
})
import {
  abandonRerecord, applyScript, cancelRepick, confirmRepick, createDebugSession, createRecordStep, debugPause, debugPickAt, debugPickShot, debugRestart, debugResumeFrom, debugRerunStep,
  debugRun, debugStep, debugStop, deleteRecordStep, downloadArtifact, dryRunSession, extractAuth, generateScript, getAITask, getAITaskBySession, getActiveDebug, getAuthExtractionStatus, getDebugStatus, getDryRunStatus, getElements, getLatestDryRun, getRecordSession, getRecordSteps, getRepickStatus, getSessionFileArtifacts,
  matchRecordElements, probeLocator, refreshAuthProfile, repickStep, rerecordRecordSession, saveAsCase, saveStepAsElement, stopRecordSession, submitAITask, updateRecordStep,
} from '@/api/uiAuto'
import { listAgents } from '@/api/agent'

const mocks = vi.hoisted(() => {
  const mockSessionRecording = {
    id: 1, name: '登录流程录制', host: 'https://example.com',
    status: 'recording', project: 1, step_count: 2,
  }
  return {
    mockSessionRecording,
    mockSessionStopped: { ...mockSessionRecording, status: 'stopped' },
    mockSteps: {
      data: {
        results: [
          { id: 1, seq: 1, action: 'open', method: '', value: 'https://example.com', input_value: '', element: null, element_name: '' },
          { id: 2, seq: 2, action: 'click', method: 'css selector', value: '#submit', input_value: '', element: 5, element_name: 'submit_btn' },
        ],
        total: 2,
      },
    },
  }
})

vi.mock('@/api/uiAuto', () => ({
  getRecordSession: vi.fn().mockResolvedValue({ data: structuredClone(mocks.mockSessionRecording) }),
  getRecordSteps: vi.fn().mockResolvedValue(structuredClone(mocks.mockSteps)),
  createRecordStep: vi.fn().mockResolvedValue({ data: { id: 10, seq: 3, action: 'assert_text' } }),
  getElements: vi.fn().mockResolvedValue({
    data: { results: [{ id: 5, name: 'submit_btn', method: 'css selector', value: '#submit' }], total: 1 },
  }),
  stopRecordSession: vi.fn().mockResolvedValue({ data: { status: 'stopped' } }),
  updateRecordStep: vi.fn().mockResolvedValue({ data: {} }),
  deleteRecordStep: vi.fn().mockResolvedValue({ data: {} }),
  matchRecordElements: vi.fn().mockResolvedValue({
    data: {
      total: 2, exact_matched: 0, has_suggestions: 1, unmatched: 1,
      details: [
        { step_id: 1, matched: false, suggestions: [] },
        { step_id: 2, matched: false, suggestions: [
          { element_id: 5, element_name: 'login_btn', method: 'css selector', value: '#login', similarity: 0.85 },
        ] },
      ],
    },
  }),
  probeLocator: vi.fn().mockResolvedValue({
    data: { step_id: 2, hit_count: 1, elem_index: 0, page_url: 'https://example.com' },
  }),
  createDebugSession: vi.fn().mockResolvedValue({ data: { debug_id: 7 } }),
  getActiveDebug: vi.fn().mockResolvedValue({ data: { debug_id: null } }),
  extractAuth: vi.fn().mockResolvedValue({ data: { extraction_id: 9 } }),
  getAuthExtractionStatus: vi.fn().mockResolvedValue({ data: { status: 'success', error: '' } }),
  refreshAuthProfile: vi.fn().mockResolvedValue({
    message: '一键重放刷新已启动', data: { mode: 'replay', extraction_id: 21 },
  }),
  getDebugStatus: vi.fn().mockResolvedValue({
    data: {
      debug_id: 7, status: 'ready', cursor: 0, running_continuous: false,
      paused: true, page_url: 'https://example.com/login', created_at: '2026-01-01T00:00:00',
      results: [],
    },
  }),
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
  generateScript: vi.fn().mockResolvedValue({
    data: {
      script: '"""\n录制生成脚本\n"""\ndef run(page, client=None):\n    page.goto("https://example.com")\n    return True\n',
      step_count: 2, element_linked: 1, unique_fields: [], warnings: ['步骤 2（click）未匹配元素库，使用内联定位符'],
    },
  }),
  applyScript: vi.fn().mockResolvedValue({
    data: { case_id: 42, case_name: '登录流程', script_name: 'recorded_1_42.py', script_size: 128 },
  }),
  saveAsCase: vi.fn().mockResolvedValue({
    data: { case_id: 42, case_name: '登录流程', script_name: 'recorded_1_42.py', script_size: 128 },
  }),
  getCases: vi.fn().mockResolvedValue({
    data: { results: [{ id: 42, name: '登录流程', script_name: '' }], total: 1 },
  }),
  getCase: vi.fn().mockResolvedValue({
    data: { id: 42, name: '登录流程', pre_cases: [], pre_case_items: [] },
  }),
  submitAITask: vi.fn().mockResolvedValue({ data: { task_id: 999, status: 'queued' } }),
  getAITask: vi.fn().mockResolvedValue({
    data: { id: 999, status: 'success', output_script: 'def run(page):\n    return True\n', error: '' },
  }),
  getAITaskBySession: vi.fn().mockResolvedValue({ data: null }),
  dryRunSession: vi.fn().mockResolvedValue({ data: { run_id: 555 } }),
  getLatestDryRun: vi.fn().mockResolvedValue({ data: null }),
  debugPickShot: vi.fn().mockResolvedValue({ data: { screenshot: 'data:image/jpeg;base64,cGlja3Nob3Q=' } }),
  debugPickAt: vi.fn().mockResolvedValue({ data: { clicked: true } }),
  getDryRunStatus: vi.fn().mockResolvedValue({
    data: { run_id: 555, status: 'success', total: 1, passed: 1, failed: 0,
            steps: [{ seq: 1, action: 'open', action_label: '打开页面 https://example.com', target: 'https://example.com', result: '成功', ok: true, screenshot: '', time: '10:00:00' }],
            error: '', failure_screenshot: '' },
  }),
  // US-REPAIR-02：点选式重新拾取（默认 waiting，各用例按需覆盖为 picked/timeout）
  repickStep: vi.fn().mockResolvedValue({ data: { repick_id: 88 } }),
  rerecordRecordSession: vi.fn().mockResolvedValue({ data: { id: 88 } }),
  getRepickStatus: vi.fn().mockResolvedValue({ data: { status: 'waiting' } }),
  confirmRepick: vi.fn().mockResolvedValue({ message: '步骤定位已回填', data: {} }),
  cancelRepick: vi.fn().mockResolvedValue({ data: { status: 'cancelled' } }),
  // #33：放弃重录（解绑 + 清残留）
  abandonRerecord: vi.fn().mockResolvedValue({ data: { bound_case: null } }),
  // PR-3：会话文件产物（upload=上传记录 / download=下载产物）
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

const mountView = async () => {
  testRouter.push('/ui-auto/projects/1/record-sessions/1')
  await testRouter.isReady()
  const wrapper = mount(SessionWorkbench, { global: { plugins: [testRouter, ElementPlus] } })
  await flushPromises()
  return wrapper
}

describe('SessionWorkbench（1.7.2）', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
    getRecordSession.mockResolvedValue({ data: structuredClone(mocks.mockSessionRecording) })
    getRecordSteps.mockResolvedValue(structuredClone(mocks.mockSteps))
  })

  it('会话信息卡渲染：名称/状态/环境/步骤数', async () => {
    const wrapper = await mountView()
    const text = wrapper.text()
    expect(text).toContain('登录流程录制')
    expect(text).toContain('录制中')
    expect(text).toContain('https://example.com')
    expect(text).toContain('步骤数：2')
  })

  it('会话信息卡透出分辨率：viewport 为 null/缺省时显示默认 1280×720（US-ENV-02）', async () => {
    const wrapper = await mountView()
    expect(wrapper.text()).toContain('分辨率：1280×720')
  })

  it('会话信息卡透出分辨率：按 session.viewport 显示实际值（US-ENV-02）', async () => {
    getRecordSession.mockResolvedValue({
      data: { ...structuredClone(mocks.mockSessionRecording), viewport: { width: 1920, height: 1080 } },
    })
    const wrapper = await mountView()
    expect(wrapper.text()).toContain('分辨率：1920×1080')
  })

  it('步骤列表渲染：action 文案/定位值/匹配状态（命中绿标；无定位动作不挂角标）', async () => {
    const wrapper = await mountView()
    const text = wrapper.text()
    expect(text).toContain('打开')
    expect(text).toContain('点击')
    expect(text).toContain('#submit')
    expect(text).toContain('css selector')
    // 匹配状态（US-RECORDUX-01）：step2 命中显示元素名（绿）；step1 open 无定位语义不挂角标
    expect(text).toContain('submit_btn')
    expect(wrapper.findAll('.badge-na').length).toBe(1)  // open 行
  })

  it('recording 显示「停止录制」；stopped 不显示且显示「返回用例」', async () => {
    const wrapper = await mountView()
    expect(wrapper.findAll('button').some((b) => b.text().includes('停止录制'))).toBe(true)
    wrapper.unmount()

    getRecordSession.mockResolvedValue({ data: structuredClone(mocks.mockSessionStopped) })
    const wrapper2 = await mountView()
    expect(wrapper2.findAll('button').some((b) => b.text().includes('停止录制'))).toBe(false)
    expect(wrapper2.findAll('button').some((b) => b.text().includes('返回用例'))).toBe(true)
  })

  it('行内点击「编辑」弹出编辑步骤对话框并回填数据', async () => {
    const wrapper = await mountView()
    // 取第二行（click 步骤）的编辑按钮
    const editBtns = wrapper.findAll('button').filter((b) => b.text() === '编辑')
    await editBtns[1].trigger('click')
    await flushPromises()
    const overlay = wrapper.findAll('.el-overlay-dialog')
      .find((o) => o.attributes('aria-label') === '编辑步骤')
    expect(overlay).toBeTruthy()
    const valueInput = overlay.find('input[placeholder*="login-btn"]')
    expect(valueInput.element.value).toBe('#submit')
  })

  it('#114 步骤编辑提示包含 env 引用口径', async () => {
    getRecordSteps.mockResolvedValue({
      data: {
        results: [
          { id: 2, seq: 1, action: 'input', method: 'css selector', value: '#u',
            input_value: 'admin', element: null, element_name: '', extra: {} },
        ],
        total: 1,
      },
    })
    const wrapper = await mountView()
    const editBtn = wrapper.findAll('button').filter((b) => b.text() === '编辑')[0]
    await editBtn.trigger('click')
    await flushPromises()
    const overlay = wrapper.findAll('.el-overlay-dialog')
      .find((o) => o.attributes('aria-label') === '编辑步骤')
    expect(overlay.find('input[placeholder*="env.名"]').exists()).toBe(true)
  })

  it('密码输入在列表中遮挡，编辑时默认密文并保留显隐入口', async () => {
    getRecordSteps.mockResolvedValue({
      data: {
        results: [
          { id: 8, seq: 1, action: 'input', method: 'css selector',
            value: 'input[placeholder="请输入密码"]', input_value: 'Secret@123',
            element: null, element_name: '', extra: {} },
        ],
        total: 1,
      },
    })
    const wrapper = await mountView()
    expect(wrapper.text()).not.toContain('Secret@123')
    expect(wrapper.find('.input-value-cell').text()).toContain('••••••••')

    await wrapper.findAll('button').find((b) => b.text() === '编辑').trigger('click')
    await flushPromises()
    const overlay = wrapper.findAll('.el-overlay-dialog')
      .find((o) => o.attributes('aria-label') === '编辑步骤')
    const input = overlay.find('input[placeholder*="env.名"]')
    expect(input.attributes('type')).toBe('password')
    expect(input.element.value).toBe('Secret@123')
    expect(overlay.find('.el-input__suffix').exists()).toBe(true)
    wrapper.unmount()
  })

  it('#109 select_option 步骤可编辑选中项（input_value）', async () => {
    getRecordSteps.mockResolvedValue({
      data: {
        results: [
          {
            id: 9, seq: 1, action: 'select_option', method: 'css selector',
            value: '#city', input_value: '北京', element: null, element_name: '',
            extra: { option_value: 'bj' },
          },
        ],
        total: 1,
      },
    })
    const wrapper = await mountView()
    const editBtn = wrapper.findAll('button').find((b) => b.text() === '编辑')
    await editBtn.trigger('click')
    await flushPromises()
    const overlay = wrapper.findAll('.el-overlay-dialog')
      .find((o) => o.attributes('aria-label') === '编辑步骤')
    expect(overlay.text()).toContain('选中项')
    const valueInput = overlay.find('input[placeholder*="option 文本"]')
    expect(valueInput.element.value).toBe('北京')
    wrapper.unmount()
  })

  it('删除步骤：确认后调用 deleteRecordStep 并刷新列表', async () => {
    vi.spyOn(ElMessageBox, 'confirm').mockResolvedValue(true)
    const wrapper = await mountView()
    const callsBefore = getRecordSteps.mock.calls.length
    const delBtn = wrapper.findAll('button').find((b) => b.text() === '删除')
    await delBtn.trigger('click')
    await flushPromises()
    expect(deleteRecordStep).toHaveBeenCalledWith(1)  // 第一行的删除按钮（seq=1 的行 id=1）
    expect(getRecordSteps.mock.calls.length).toBeGreaterThan(callsBefore)
  })

  it('停止录制：确认后调用 stopRecordSession 并刷新', async () => {
    vi.spyOn(ElMessageBox, 'confirm').mockResolvedValue(true)
    const wrapper = await mountView()
    const stopBtn = wrapper.findAll('button').find((b) => b.text().includes('停止录制'))
    await stopBtn.trigger('click')
    await flushPromises()
    expect(stopRecordSession).toHaveBeenCalledWith(1)
  })

  it('录制中每 2 秒轮询刷新步骤；卸载后定时器清理', async () => {
    vi.useFakeTimers()
    const wrapper = await mountView()
    const callsBefore = getRecordSteps.mock.calls.length  // onMounted 已调一次
    vi.advanceTimersByTime(2100)
    await flushPromises()
    expect(getRecordSteps.mock.calls.length).toBeGreaterThan(callsBefore)
    wrapper.unmount()
    const callsAfter = getRecordSteps.mock.calls.length
    vi.advanceTimersByTime(4000)
    await flushPromises()
    expect(getRecordSteps.mock.calls.length).toBe(callsAfter)  // 卸载后不再轮询
    vi.useRealTimers()
  })
})

describe('SessionWorkbench 拖拽与匹配（1.7.3）', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
    // 用 stopped 会话（录制中入库等写操作禁用）；数据含未匹配行（入库按钮可见）
    getRecordSession.mockResolvedValue({
      data: structuredClone({ ...mocks.mockSessionRecording, status: 'stopped' }),
    })
    getRecordSteps.mockResolvedValue({
      data: {
        results: [
          { id: 1, seq: 1, action: 'open', method: '', value: 'https://example.com', input_value: '', element: null, element_name: '' },
          { id: 2, seq: 2, action: 'click', method: 'css selector', value: '#submit', input_value: '', element: 5, element_name: 'submit_btn' },
          { id: 3, seq: 3, action: 'click', method: 'css selector', value: '#unknown_btn', input_value: '', element: null, element_name: '' },
        ],
        total: 3,
      },
    })
    matchRecordElements.mockResolvedValue({
      data: {
        total: 3, exact_matched: 0, has_suggestions: 1, unmatched: 2,
        details: [
          { step_id: 3, matched: false, suggestions: [
            { element_id: 5, element_name: 'login_btn', method: 'css selector', value: '#login', similarity: 0.85 },
          ] },
        ],
      },
    })
  })

  it('拖拽手柄列渲染（每行一个 drag-handle）', async () => {
    const wrapper = await mountView()
    expect(wrapper.findAll('.drag-handle').length).toBe(3)
  })

  it('入库提交后自动触发批量匹配（内部链）：matchRecordElements(1, true)', async () => {
    // PBI-05-FE：工具栏「批量匹配元素」按钮消亡，批量匹配仅保留为入库后的内部联动
    const wrapper = await mountView()
    const saveBtn = wrapper.findAll('button').find((b) => b.text() === '入库')
    await saveBtn.trigger('click')
    await flushPromises()
    const overlay = wrapper.findAll('.el-overlay-dialog')
      .find((o) => o.attributes('aria-label') === '步骤入库为新元素')
    await overlay.find('.el-dialog__footer .el-button--primary').trigger('click')
    await flushPromises()
    expect(matchRecordElements).toHaveBeenCalledWith(1, true)
  })

  it('入库后批量匹配：有建议的步骤显示黄色建议标', async () => {
    const wrapper = await mountView()
    const saveBtn = wrapper.findAll('button').find((b) => b.text() === '入库')
    await saveBtn.trigger('click')
    await flushPromises()
    const overlay = wrapper.findAll('.el-overlay-dialog')
      .find((o) => o.attributes('aria-label') === '步骤入库为新元素')
    await overlay.find('.el-dialog__footer .el-button--primary').trigger('click')
    await flushPromises()
    expect(wrapper.text()).toContain('有 1 个建议')
  })

  it('未匹配行显示「入库」按钮，点击打开入库对话框并回填', async () => {
    const wrapper = await mountView()
    const saveBtn = wrapper.findAll('button').find((b) => b.text() === '入库')
    expect(saveBtn).toBeTruthy()
    await saveBtn.trigger('click')
    await flushPromises()
    const overlay = wrapper.findAll('.el-overlay-dialog')
      .find((o) => o.attributes('aria-label') === '步骤入库为新元素')
    expect(overlay).toBeTruthy()
    // 默认回填：name=click_3、page=recorded
    expect(overlay.find('input[placeholder="如：login_submit"]').element.value).toBe('click_3')
    expect(overlay.find('input[placeholder="如：login"]').element.value).toBe('recorded')
  })

  it('入库提交：DOM 填表后调用 saveStepAsElement 正确 payload', async () => {
    const wrapper = await mountView()
    const saveBtn = wrapper.findAll('button').find((b) => b.text() === '入库')
    await saveBtn.trigger('click')
    await flushPromises()
    const overlay = wrapper.findAll('.el-overlay-dialog')
      .find((o) => o.attributes('aria-label') === '步骤入库为新元素')
    await overlay.find('input[placeholder="如：login_submit"]').setValue('test_btn')
    await overlay.find('input[placeholder="如：login"]').setValue('home')
    await overlay.find('.el-dialog__footer .el-button--primary').trigger('click')
    await flushPromises()
    expect(saveStepAsElement).toHaveBeenCalledWith(3, { name: 'test_btn', page: 'home' })
  })
})

describe('SessionWorkbench AI 模式（2.5.1）', () => {
  const mountViewAI = async () => {
    testRouter.push({ path: '/ui-auto/projects/1/record-sessions/1', query: { mode: 'ai' } })
    await testRouter.isReady()
    const wrapper = mount(SessionWorkbench, { global: { plugins: [testRouter, ElementPlus] } })
    await flushPromises()
    return wrapper
  }

  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
    getRecordSession.mockResolvedValue({ data: structuredClone(mocks.mockSessionRecording) })
    getRecordSteps.mockResolvedValue(structuredClone(mocks.mockSteps))
    submitAITask.mockResolvedValue({ data: { task_id: 999, status: 'queued' } })
    getAITask.mockResolvedValue({
      data: { id: 999, status: 'success', output_script: 'def run(page):\n    return True\n', error: '' },
    })
  })

  it('mode=ai 时显示 AI 状态卡片', async () => {
    const wrapper = await mountViewAI()
    expect(wrapper.find('.ai-status-card').exists()).toBe(true)
    expect(wrapper.text()).toContain('AI 录制模式')
  })

  it('BUG-032：重进会话页按会话恢复 AI 任务卡与「查看 AI 生成结果」入口', async () => {
    getAITaskBySession.mockResolvedValueOnce({
      data: { id: 777, status: 'success', output_script: 'def run(page):\n    return True\n', error: '' },
    })
    const wrapper = await mountViewAI()
    await flushPromises()
    expect(getAITaskBySession).toHaveBeenCalledWith(1)
    expect(wrapper.text()).toContain('AI 生成完成（任务 #777）')
    const btn = wrapper.findAll('button').find((b) => b.text().includes('查看 AI 生成结果'))
    expect(btn).toBeTruthy()
    // 入口可用：打开 diff 对话框（generated-script 来自恢复的任务）
    await btn.trigger('click')
    await flushPromises()
    expect(wrapper.text()).toContain('AI 生成脚本预览')
  })

  it('无 mode 参数（人工模式）不显示 AI 卡片', async () => {
    const wrapper = await mountView()
    expect(wrapper.find('.ai-status-card').exists()).toBe(false)
  })

  it('AI 模式停止录制后自动提交 AI 任务（steps 映射正确）并轮询至成功', async () => {
    // 真实定时器：fake timers 下 flushPromises 在 advance 之前有挂起风险，本用例链路长，用真钟
    vi.spyOn(ElMessageBox, 'confirm').mockResolvedValue(true)
    const wrapper = await mountViewAI()
    const stopBtn = wrapper.findAll('button').find((b) => b.text().includes('停止录制'))
    await stopBtn.trigger('click')
    await flushPromises()
    // 停止 → 刷新 → 自动提交 AI 任务
    expect(stopRecordSession).toHaveBeenCalledWith(1)
    expect(submitAITask).toHaveBeenCalledTimes(1)
    const [pid, payload] = submitAITask.mock.calls[0]
    expect(pid).toBe(1)
    expect(payload.input_payload.session_id).toBe(1)  // BUG-032 配套：session_id 落 payload 供 by-session 回查
    expect(payload.input_payload.steps).toHaveLength(2)
    expect(payload.input_payload.steps[0]).toMatchObject({
      seq: 1, action: 'open', value: 'https://example.com', element_id: null,
    })
    expect(payload.input_payload.steps[1]).toMatchObject({
      seq: 2, action: 'click', element_id: 5,
    })
    // 卡片进入排队状态
    expect(wrapper.text()).toContain('AI 任务已提交')
    // 等待 2s 轮询真实触发：getAITask 返回 success → 终态停轮询
    await new Promise((r) => setTimeout(r, 2300))
    await flushPromises()
    expect(getAITask).toHaveBeenCalledWith(999)
    expect(wrapper.text()).toContain('AI 生成完成')
    // 终态后不再轮询
    const callsBefore = getAITask.mock.calls.length
    await new Promise((r) => setTimeout(r, 2300))
    expect(getAITask.mock.calls.length).toBe(callsBefore)
    wrapper.unmount()
  })

  it('人工模式停止录制不提交 AI 任务', async () => {
    vi.spyOn(ElMessageBox, 'confirm').mockResolvedValue(true)
    const wrapper = await mountView()  // 无 query → manual
    const stopBtn = wrapper.findAll('button').find((b) => b.text().includes('停止录制'))
    await stopBtn.trigger('click')
    await flushPromises()
    expect(stopRecordSession).toHaveBeenCalledWith(1)
    expect(submitAITask).not.toHaveBeenCalled()
  })
})

describe('SessionWorkbench AI 模式（2.5.2 diff 预览）', () => {
  const mountViewAI = async () => {
    testRouter.push({ path: '/ui-auto/projects/1/record-sessions/1', query: { mode: 'ai' } })
    await testRouter.isReady()
    const wrapper = mount(SessionWorkbench, { global: { plugins: [testRouter, ElementPlus] } })
    await flushPromises()
    return wrapper
  }

  const findDiffOverlay = (wrapper) =>
    wrapper.findAll('.el-overlay-dialog').find((o) => o.attributes('aria-label') === 'AI 生成脚本预览')

  // 驱动：停止录制 → AI 提交 → 真实 2s 轮询 → 终态
  const driveStopToTerminal = async (wrapper) => {
    vi.spyOn(ElMessageBox, 'confirm').mockResolvedValue(true)
    const stopBtn = wrapper.findAll('button').find((b) => b.text().includes('停止录制'))
    await stopBtn.trigger('click')
    await flushPromises()
    expect(submitAITask).toHaveBeenCalledTimes(1)
    await new Promise((r) => setTimeout(r, 2300))
    await flushPromises()
  }

  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
    getRecordSession.mockResolvedValue({ data: structuredClone(mocks.mockSessionRecording) })
    getRecordSteps.mockResolvedValue(structuredClone(mocks.mockSteps))
    submitAITask.mockResolvedValue({ data: { task_id: 999, status: 'queued' } })
    getAITask.mockResolvedValue({
      data: { id: 999, status: 'success', output_script: 'def run(page):\n    return True\n', error: '' },
    })
  })

  it('AI 任务成功后自动打开 diff 对话框（双面板齐全）', async () => {
    const wrapper = await mountViewAI()
    await driveStopToTerminal(wrapper)
    const overlay = findDiffOverlay(wrapper)
    expect(overlay).toBeTruthy()
    expect(overlay.isVisible()).toBe(true)
    expect(overlay.text()).toContain('原始录制步骤')
    expect(overlay.text()).toContain('AI 生成脚本')
    // 右侧脚本内容 = AI 生成内容
    expect(overlay.find('.diff-textarea.editable textarea').element.value).toContain('def run(page)')
    wrapper.unmount()
  })

  it('「稍后处理」关闭后可经「查看 AI 生成结果」重新打开', async () => {
    const wrapper = await mountViewAI()
    await driveStopToTerminal(wrapper)
    // 关闭
    const overlay = findDiffOverlay(wrapper)
    await overlay.findAll('button').find((b) => b.text().includes('稍后处理')).trigger('click')
    await flushPromises()
    await new Promise((r) => setTimeout(r, 300))  // EP 关闭动画（jsdom 无 transitionend）
    expect(findDiffOverlay(wrapper).isVisible()).toBe(false)
    // 重新打开
    const viewBtn = wrapper.findAll('button').find((b) => b.text().includes('查看 AI 生成结果'))
    expect(viewBtn).toBeTruthy()
    await viewBtn.trigger('click')
    await flushPromises()
    expect(findDiffOverlay(wrapper).isVisible()).toBe(true)
    wrapper.unmount()
  })

  it('AI 任务失败时状态卡显示错误 + 「重试」按钮', async () => {
    getAITask.mockResolvedValue({
      data: { id: 999, status: 'failed', error: '脚本校验失败：禁止 import 模块：os' },
    })
    const wrapper = await mountViewAI()
    await driveStopToTerminal(wrapper)
    expect(wrapper.text()).toContain('AI 生成失败')
    expect(wrapper.text()).toContain('脚本校验失败')
    expect(wrapper.findAll('button').some((b) => b.text() === '重试')).toBe(true)
    // diff 对话框未打开
    const overlay = findDiffOverlay(wrapper)
    expect(!overlay || overlay.isVisible()).toBe(false)
    wrapper.unmount()
  })
})

describe('SessionWorkbench 实时匹配角标（US-RECORDUX-01）', () => {
  const badgeSteps = {
    data: {
      results: [
        { id: 1, seq: 1, action: 'open', method: '', value: 'https://example.com', input_value: '', element: null, element_name: '' },
        { id: 2, seq: 2, action: 'click', method: 'css selector', value: '#submit', input_value: '', element: 5, element_name: 'submit_btn' },
        { id: 3, seq: 3, action: 'click', method: 'css selector', value: '#unknown', input_value: '', element: null, element_name: '' },
      ],
      total: 3,
    },
  }

  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
    getRecordSession.mockResolvedValue({ data: structuredClone(mocks.mockSessionRecording) })
    getRecordSteps.mockResolvedValue(structuredClone(badgeSteps))
    matchRecordElements.mockResolvedValue({
      data: {
        total: 3, exact_matched: 0, has_suggestions: 1, unmatched: 2,
        details: [
          // 已确认步骤（element=5）也返回建议——轮询合并应跳过（BR-6）
          { step_id: 2, matched: false, suggestions: [
            { element_id: 9, element_name: 'other_btn', method: 'css selector', value: '#other', similarity: 0.6 },
          ] },
          { step_id: 3, matched: false, suggestions: [
            { element_id: 5, element_name: 'login_btn', method: 'css selector', value: '#login', similarity: 0.85 },
          ] },
        ],
      },
    })
  })

  it('录制中：未确认可匹配步骤挂「待定」，open 不挂角标，已确认保持绿', async () => {
    const wrapper = await mountView()
    const text = wrapper.text()
    expect(text).toContain('待定')                        // step3 录制中待定（BR-4）
    expect(text).toContain('submit_btn')                  // step2 绿
    expect(wrapper.findAll('.badge-na').length).toBe(1)   // step1 open 不挂角标（BR-9）
    wrapper.unmount()
  })

  it('录制中轮询增量匹配：auto_apply=false + since_seq 水位推进（BR-5/BR-7）', async () => {
    vi.useFakeTimers()
    const wrapper = await mountView()
    await vi.advanceTimersByTimeAsync(2100)
    await flushPromises()
    expect(matchRecordElements).toHaveBeenCalledWith(1, false, 0)
    // 水位推进到已返回步骤的最大 seq（step 2/3 → 3），下一轮增量
    await vi.advanceTimersByTimeAsync(2100)
    await flushPromises()
    expect(matchRecordElements).toHaveBeenLastCalledWith(1, false, 3)
    vi.useRealTimers()
    wrapper.unmount()
  })

  it('停录后固化：已确认绿 / 有建议黄 / 无命中灰 / open 不挂（BR-4/BR-8）', async () => {
    getRecordSession.mockResolvedValue({ data: structuredClone(mocks.mockSessionStopped) })
    const wrapper = await mountView()
    // 停录不自动匹配（BR-8）：无轮询无自动调用；PBI-05 后手动批量入口消亡，
    // 驱动改为「入库提交后内部联动批量匹配」（matchRecordElements(1, true)）
    expect(matchRecordElements).not.toHaveBeenCalled()
    const saveBtn = wrapper.findAll('button').find((b) => b.text() === '入库')
    await saveBtn.trigger('click')
    await flushPromises()
    const overlay = wrapper.findAll('.el-overlay-dialog')
      .find((o) => o.attributes('aria-label') === '步骤入库为新元素')
    await overlay.find('.el-dialog__footer .el-button--primary').trigger('click')
    await flushPromises()
    expect(matchRecordElements).toHaveBeenCalledWith(1, true)
    const text = wrapper.text()
    expect(text).toContain('submit_btn')                  // 绿（BR-6：黄建议不覆盖绿）
    expect(text).toContain('有 1 个建议')                  // step3 黄
    expect(wrapper.findAll('.badge-na').length).toBe(1)   // open 不挂
    expect(text).not.toContain('待定')                     // 停录待定态消失
    wrapper.unmount()
  })

  it('PATCH 编辑保存后触发该步角标重算（BR-10：since_seq=seq-1 只读）', async () => {
    getRecordSession.mockResolvedValue({ data: structuredClone(mocks.mockSessionStopped) })
    const wrapper = await mountView()
    const editBtns = wrapper.findAll('button').filter((b) => b.text() === '编辑')
    await editBtns[2].trigger('click')                    // step3（seq=3）
    await flushPromises()
    const overlay = wrapper.findAll('.el-overlay-dialog')
      .find((o) => o.attributes('aria-label') === '编辑步骤')
    matchRecordElements.mockClear()
    await overlay.findAll('.el-dialog__footer button').find((b) => b.text() === '保存').trigger('click')
    await flushPromises()
    expect(matchRecordElements).toHaveBeenCalledWith(1, false, 2)
    wrapper.unmount()
  })
})

describe('SessionWorkbench 定位体检（US-VERIFY-02）', () => {
  const probeSteps = {
    data: {
      results: [
        { id: 1, seq: 1, action: 'open', method: '', value: 'https://example.com', input_value: '', element: null, element_name: '' },
        { id: 2, seq: 2, action: 'click', method: 'css selector', value: '#submit', input_value: '', element: null, element_name: '', elem_index: 0 },
        { id: 3, seq: 3, action: 'input', method: 'css selector', value: '#u', input_value: 'x', element: null, element_name: '', elem_index: 1 },
        { id: 4, seq: 4, action: 'click', method: 'css selector', value: '#gone', input_value: '', element: null, element_name: '', elem_index: 0 },
      ],
      total: 4,
    },
  }

  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
    getRecordSession.mockResolvedValue({ data: structuredClone(mocks.mockSessionStopped) })
    getRecordSteps.mockResolvedValue(structuredClone(probeSteps))
  })

  it('带定位动作显示「试定位」按钮，open 等无定位动作不显示', async () => {
    const wrapper = await mountView()
    const rows = wrapper.findAll('.el-table__row')
    expect(rows[0].text()).not.toContain('试定位')   // open
    expect(rows[1].text()).toContain('试定位')       // click
    wrapper.unmount()
  })

  it('逐步试定位三态染色：唯一命中绿 / 定位失效红 / 多命中黄带序号', async () => {
    const wrapper = await mountView()
    const probeBtnOf = (idx) => wrapper.findAll('.el-table__row')[idx]
      .findAll('button').find((b) => b.text() === '试定位')

    // 绿：hit_count=1
    probeLocator.mockResolvedValueOnce({ data: { step_id: 2, hit_count: 1, elem_index: 0, page_url: 'https://example.com' } })
    await probeBtnOf(1).trigger('click')
    await flushPromises()
    expect(wrapper.text()).toContain('唯一命中')

    // 红：hit_count=0
    probeLocator.mockResolvedValueOnce({ data: { step_id: 4, hit_count: 0, elem_index: 0, page_url: 'https://example.com' } })
    await probeBtnOf(3).trigger('click')
    await flushPromises()
    expect(wrapper.text()).toContain('定位失效')

    // 黄：hit_count=2，elem_index=1 → "取第 2 个"
    probeLocator.mockResolvedValueOnce({ data: { step_id: 3, hit_count: 2, elem_index: 1, page_url: 'https://example.com' } })
    await probeBtnOf(2).trigger('click')
    await flushPromises()
    expect(wrapper.text()).toContain('命中 2 个（取第 2 个）')
    wrapper.unmount()
  })

  it('全部体检：逐条循环调用（每步一次）并合并全部结果（#60）', async () => {
    probeLocator.mockImplementation((sid, stepId) => Promise.resolve({
      data: {
        2: { step_id: 2, hit_count: 1, elem_index: 0, page_url: 'https://example.com' },
        3: { step_id: 3, hit_count: 3, elem_index: 1, page_url: 'https://example.com' },
        4: { step_id: 4, hit_count: 0, elem_index: 0, page_url: 'https://example.com' },
      }[stepId],
    }))
    const wrapper = await mountView()
    await wrapper.findAll('button').find((b) => b.text().includes('全部体检')).trigger('click')
    await flushPromises()
    // 3 个带定位动作（click/input/click）各调一次；open 步不体检
    expect(probeLocator).toHaveBeenCalledTimes(3)
    expect(probeLocator).toHaveBeenCalledWith(1, 2)
    expect(probeLocator).toHaveBeenCalledWith(1, 3)
    expect(probeLocator).toHaveBeenCalledWith(1, 4)
    const text = wrapper.text()
    expect(text).toContain('唯一命中')
    expect(text).toContain('命中 3 个（取第 2 个）')
    expect(text).toContain('定位失效')
    wrapper.unmount()
  })

  it('试定位失败（环境不可达等）不产生染色标签', async () => {
    probeLocator.mockRejectedValueOnce(new Error('目标环境不可达'))
    const wrapper = await mountView()
    const btn = wrapper.findAll('.el-table__row')[1].findAll('button')
      .find((b) => b.text() === '试定位')
    await btn.trigger('click')
    await flushPromises()
    expect(wrapper.text()).not.toContain('唯一命中')
    expect(wrapper.text()).not.toContain('定位失效')
    wrapper.unmount()
  })
})

describe('SessionWorkbench 命中详情抽屉（US-VIEW-03）', () => {
  const probeSteps = {
    data: {
      results: [
        { id: 1, seq: 1, action: 'open', method: '', value: 'https://example.com', input_value: '', element: null, element_name: '' },
        { id: 2, seq: 2, action: 'click', method: 'css selector', value: '#submit', input_value: '', element: null, element_name: '', elem_index: 0 },
        { id: 3, seq: 3, action: 'input', method: 'css selector', value: '#u', input_value: 'x', element: null, element_name: '', elem_index: 1 },
        { id: 4, seq: 4, action: 'click', method: 'css selector', value: '#gone', input_value: '', element: null, element_name: '', elem_index: 0 },
      ],
      total: 4,
    },
  }
  // detail 契约：{hits:[{tag,id,classes,role,text,attrs,ancestors}], total, truncated}
  const hitOf = (over) => ({
    tag: 'button', id: 'del-btn', classes: ['danger'], role: '', text: '删除记录',
    attrs: { type: 'button', 'data-testid': 'del-btn' },
    ancestors: [{ tag: 'div', id: 'app', classes: ['page'], role: '', stable_kind: 'id' }],
    ...over,
  })
  const detailOf = (hits, over = {}) => ({ hits, total: hits.length, truncated: false, ...over })

  const probeBtnOf = (wrapper, idx) => wrapper.findAll('.el-table__row')[idx]
    .findAll('button').find((b) => b.text() === '试定位')
  const detailBtnOf = (wrapper, idx) => wrapper.findAll('.el-table__row')[idx]
    .findAll('button').find((b) => b.text() === '详情')

  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
    localStorage.clear()
    getRecordSession.mockResolvedValue({ data: structuredClone(mocks.mockSessionStopped) })
    getRecordSteps.mockResolvedValue(structuredClone(probeSteps))
  })

  // 卡片视图用例会写回 ui-auto.stepViewMode——清掉避免泄漏污染后续 describe
  afterEach(() => localStorage.clear())

  it('绿/黄态行显示「详情」入口，红态不显示', async () => {
    const wrapper = await mountView()
    probeLocator.mockResolvedValueOnce({
      data: { step_id: 2, hit_count: 1, elem_index: 0, page_url: 'https://example.com', detail: detailOf([hitOf({})]) },
    })
    await probeBtnOf(wrapper, 1).trigger('click')
    await flushPromises()
    probeLocator.mockResolvedValueOnce({
      data: { step_id: 4, hit_count: 0, elem_index: 0, page_url: 'https://example.com', detail: null },
    })
    await probeBtnOf(wrapper, 3).trigger('click')
    await flushPromises()
    expect(detailBtnOf(wrapper, 1)).toBeTruthy()   // 绿：显示
    expect(detailBtnOf(wrapper, 3)).toBeFalsy()    // 红：不显示
    wrapper.unmount()
  })

  it('点击「详情」打开抽屉并传入该步骤行与 probeMap 项（含 detail），属性树呈现', async () => {
    const wrapper = await mountView()
    const detail = detailOf([hitOf({})])
    probeLocator.mockResolvedValueOnce({
      data: { step_id: 2, hit_count: 1, elem_index: 0, page_url: 'https://example.com', detail },
    })
    await probeBtnOf(wrapper, 1).trigger('click')
    await flushPromises()
    await detailBtnOf(wrapper, 1).trigger('click')
    await flushPromises()
    const drawer = wrapper.findComponent(HitDetailDrawer)
    expect(drawer.props('visible')).toBe(true)
    expect(drawer.props('step').id).toBe(2)
    expect(drawer.props('probe').hit_count).toBe(1)
    expect(drawer.props('probe').detail).toEqual(detail)
    // 抽屉正文：步骤定位 + 属性树 + 祖先链稳定标注
    const text = wrapper.find('.hit-detail').text()
    expect(text).toContain('css selector=#submit')
    expect(text).toContain('唯一命中')
    expect(text).toContain('删除记录')
    expect(text).toContain('稳定 id')
    expect(text).toContain('详情为体检时刻快照，页面刷新后需重新体检')
    wrapper.unmount()
  })

  it('detail 为 null 也可点「详情」：抽屉呈现失效提示', async () => {
    const wrapper = await mountView()
    probeLocator.mockResolvedValueOnce({
      data: { step_id: 2, hit_count: 1, elem_index: 0, page_url: 'https://example.com', detail: null },
    })
    await probeBtnOf(wrapper, 1).trigger('click')
    await flushPromises()
    await detailBtnOf(wrapper, 1).trigger('click')
    await flushPromises()
    expect(wrapper.find('.hit-detail-empty').text()).toContain('命中已失效或详情获取失败，请重新体检')
    wrapper.unmount()
  })

  it('全部体检：逐步 detail 落 probeMap，黄态行抽屉呈现多命中列表', async () => {
    const detail3 = detailOf(
      [hitOf({}), hitOf({ tag: 'a', id: '', classes: ['link'], text: '删除' })],
      { total: 2 },
    )
    probeLocator.mockImplementation((sid, stepId) => Promise.resolve({
      data: {
        2: { step_id: 2, hit_count: 1, elem_index: 0, page_url: 'https://example.com', detail: detailOf([hitOf({})]) },
        3: { step_id: 3, hit_count: 2, elem_index: 1, page_url: 'https://example.com', detail: detail3 },
        4: { step_id: 4, hit_count: 0, elem_index: 0, page_url: 'https://example.com', detail: null },
      }[stepId],
    }))
    const wrapper = await mountView()
    await wrapper.findAll('button').find((b) => b.text().includes('全部体检')).trigger('click')
    await flushPromises()
    // 黄态行（step 3，行 idx 2）出现「详情」入口，红态行（idx 3）没有
    expect(detailBtnOf(wrapper, 2)).toBeTruthy()
    expect(detailBtnOf(wrapper, 3)).toBeFalsy()
    await detailBtnOf(wrapper, 2).trigger('click')
    await flushPromises()
    const drawer = wrapper.findComponent(HitDetailDrawer)
    expect(drawer.props('probe').detail).toEqual(detail3)   // detail 已落 probeMap
    expect(wrapper.findAll('.hit-list-item').length).toBe(2)
    // elem_index=1 → 第二项标注「回放取这个」
    expect(wrapper.findAll('.hit-list-item')[1].text()).toContain('回放取这个')
    wrapper.unmount()
  })

  it('卡片视图同款入口：StepCardFlow emit show-detail 后打开同一抽屉', async () => {
    const wrapper = await mountView()
    const detail = detailOf([hitOf({})])
    probeLocator.mockResolvedValueOnce({
      data: { step_id: 2, hit_count: 1, elem_index: 0, page_url: 'https://example.com', detail },
    })
    await probeBtnOf(wrapper, 1).trigger('click')
    await flushPromises()
    // 切到卡片视图（probeMap 随 prop 同步）
    wrapper.findAllComponents({ name: 'ElRadioGroup' })
      .find((g) => g.classes().includes('view-mode-switch')).vm.$emit('update:modelValue', 'card')
    await flushPromises()
    const flow = wrapper.findComponent(StepCardFlow)
    const link = flow.findAll('button').find((b) => b.text() === '详情')
    expect(link).toBeTruthy()
    await link.trigger('click')
    await flushPromises()
    const drawer = wrapper.findComponent(HitDetailDrawer)
    expect(drawer.props('visible')).toBe(true)
    expect(drawer.props('step').id).toBe(2)
    expect(drawer.props('probe').detail).toEqual(detail)
    wrapper.unmount()
  })
})

describe('SessionWorkbench 提取登录态（US-AUTH-01 备选路径）', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
    getRecordSession.mockResolvedValue({ data: structuredClone(mocks.mockSessionStopped) })
    getRecordSteps.mockResolvedValue(structuredClone(mocks.mockSteps))
  })

  it('停录会话工具栏显示「提取登录态」，弹窗提交后轮询结果', async () => {
    getAuthExtractionStatus.mockResolvedValue({
      data: { status: 'success', error: '',
              profile: { id: 1, name: 'admin', host: 'https://example.com' } },
    })
    const wrapper = await mountView()
    const btn = wrapper.findAll('button').find((b) => b.text() === '提取登录态')
    expect(btn).toBeTruthy()
    await btn.trigger('click')
    await flushPromises()
    const overlay = wrapper.findAll('.el-overlay-dialog')
      .find((o) => o.attributes('aria-label') === '提取登录态')
    expect(overlay).toBeTruthy()
    // 会话无 bound_case → 一次性密码输入框存在
    expect(overlay.find('input[type="password"]').exists()).toBe(true)
    await overlay.find('input[type="password"]').setValue('OneTime@123')
    await overlay.findAll('button').find((b) => b.text() === '开始提取').trigger('click')
    await flushPromises()
    expect(extractAuth).toHaveBeenCalledWith(1, { name: '登录流程录制', password: 'OneTime@123' })
    // 轮询到成功
    await new Promise((r) => setTimeout(r, 2100))
    await flushPromises()
    expect(wrapper.text()).toContain('提取成功')
    wrapper.unmount()
  })
})

describe('SessionWorkbench 刷新登录态（US-AUTH-02）', () => {
  const invalidSession = { ...mocks.mockSessionStopped, auth_profile: 3, auth_status: 'invalid' }

  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
    getRecordSession.mockResolvedValue({ data: structuredClone(invalidSession) })
    getRecordSteps.mockResolvedValue(structuredClone(mocks.mockSteps))
    refreshAuthProfile.mockResolvedValue({
      message: '一键重放刷新已启动', data: { mode: 'replay', extraction_id: 21 },
    })
    getAuthExtractionStatus.mockResolvedValue({ data: { status: 'success', error: '' } })
  })

  const findRefreshOverlay = (wrapper) =>
    wrapper.findAll('.el-overlay-dialog').find((o) => o.attributes('aria-label') === '刷新登录态')

  it('auth_status=invalid 时渲染失效提示条与「刷新登录态」按钮；normal 不渲染', async () => {
    const wrapper = await mountView()
    expect(wrapper.find('.auth-invalid-card').exists()).toBe(true)
    expect(wrapper.text()).toContain('登录态已失效')
    expect(wrapper.findAll('button').some((b) => b.text() === '刷新登录态')).toBe(true)
    wrapper.unmount()

    getRecordSession.mockResolvedValue({
      data: structuredClone({ ...invalidSession, auth_status: 'normal' }),
    })
    const wrapper2 = await mountView()
    expect(wrapper2.find('.auth-invalid-card').exists()).toBe(false)
    wrapper2.unmount()
  })

  it('点击「刷新登录态」调用 refreshAuthProfile，mode=replay 时轮询至成功并复位提示条', async () => {
    const wrapper = await mountView()
    await wrapper.findAll('button').find((b) => b.text() === '刷新登录态').trigger('click')
    await flushPromises()
    expect(refreshAuthProfile).toHaveBeenCalledWith(3)
    const overlay = findRefreshOverlay(wrapper)
    expect(overlay).toBeTruthy()
    expect(overlay.text()).toContain('一键重放刷新进行中')
    // 真实 2s 轮询至成功：提示刷新生效、auth_status 复位 normal、失效提示条消失
    await new Promise((r) => setTimeout(r, 2100))
    await flushPromises()
    expect(getAuthExtractionStatus).toHaveBeenCalledWith(21)
    expect(overlay.text()).toContain('登录态已刷新，重新开录即可生效')
    expect(wrapper.find('.auth-invalid-card').exists()).toBe(false)
    const rerecordBtn = overlay.findAll('button').find((b) => b.text() === '重新录制')
    expect(rerecordBtn).toBeTruthy()
    await rerecordBtn.trigger('click')
    await flushPromises()
    expect(rerecordRecordSession).toHaveBeenCalledWith(1, { operation_id: expect.any(String) })
    expect(testRouter.currentRoute.value.path).toBe('/ui-auto/projects/1/record-sessions/88')
    wrapper.unmount()
  })

  it('mode=manual 时展示引导文案，「前往登录态管理」跳转管理页', async () => {
    refreshAuthProfile.mockResolvedValue({
      message: '该登录态无来源会话，请经半自动捕获手工刷新',
      data: { mode: 'manual', profile: { id: 3 } },
    })
    const pushSpy = vi.spyOn(testRouter, 'push')
    const wrapper = await mountView()
    await wrapper.findAll('button').find((b) => b.text() === '刷新登录态').trigger('click')
    await flushPromises()
    const overlay = findRefreshOverlay(wrapper)
    expect(overlay.text()).toContain('该登录态无来源会话，请前往登录态管理重新捕获')
    expect(overlay.text()).toContain('请经半自动捕获手工刷新')  // 后端 message 透传
    await overlay.findAll('button').find((b) => b.text() === '前往登录态管理').trigger('click')
    await flushPromises()
    expect(pushSpy).toHaveBeenCalledWith('/ui-auto/projects/1/auth-profiles')
    wrapper.unmount()
  })
})

describe('SessionWorkbench 单步 debug（US-VERIFY-03）', () => {
  const debugSteps = {
    data: {
      results: [
        { id: 1, seq: 1, action: 'open', method: '', value: 'https://example.com', input_value: '', element: null, element_name: '' },
        { id: 2, seq: 2, action: 'input', method: 'css selector', value: '#u', input_value: 'admin', element: null, element_name: '' },
        { id: 3, seq: 3, action: 'input', method: 'css selector', value: '#p', input_value: '***', element: null, element_name: '', extra: { sensitive: true } },
        { id: 4, seq: 4, action: 'click', method: 'css selector', value: '#login', input_value: '', element: null, element_name: '' },
      ],
      total: 4,
    },
  }

  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
    getRecordSession.mockResolvedValue({ data: structuredClone(mocks.mockSessionStopped) })
    getRecordSteps.mockResolvedValue(structuredClone(debugSteps))
    createDebugSession.mockResolvedValue({ data: { debug_id: 7 } })  // 防跨用例 mock 实现泄漏
    getActiveDebug.mockResolvedValue({ data: { debug_id: null } })
    getDebugStatus.mockResolvedValue({
      data: {
        debug_id: 7, status: 'ready', cursor: 1, running_continuous: false,
        paused: true, page_url: 'https://example.com/login', created_at: '2026-01-01T00:00:00',
        results: [],
      },
    })
  })

  const findDebugBtn = (wrapper) =>
    wrapper.findAll('button').find((b) => b.text().includes('单步 debug'))

  // 有掩码步骤的 fixture：点「单步 debug」会先弹敏感值窗——统一戳穿进入创建
  const confirmSecretDialog = async (wrapper) => {
    const overlay = wrapper.findAll('.el-overlay-dialog')
      .find((o) => o.attributes('aria-label') === 'debug 敏感值')
    if (overlay) {
      await overlay.findAll('button').find((b) => b.text() === '开始 debug').trigger('click')
      await flushPromises()
    }
  }

  it('PBI-04-FE 消亡：工具栏不再有「单步 debug」；验证面板逐步跑区提供开启入口且停录可用', async () => {
    const wrapper = await mountView()
    const toolbar = wrapper.find('.toolbar-actions')
    expect(toolbar.findAll('button').some((b) => b.text().includes('单步 debug'))).toBe(false)
    expect(findDebugBtn(wrapper)).toBeTruthy()
    expect(findDebugBtn(wrapper).attributes('disabled')).toBeUndefined()
    wrapper.unmount()
  })

  it('有掩码步骤时创建：先弹敏感值窗，确认后带 secrets 创建并显示控制条', async () => {
    const wrapper = await mountView()
    await findDebugBtn(wrapper).trigger('click')
    await flushPromises()
    const overlay = wrapper.findAll('.el-overlay-dialog')
      .find((o) => o.attributes('aria-label') === 'debug 敏感值')
    expect(overlay).toBeTruthy()
    await overlay.find('input[type="password"]').setValue('Real@123')
    await overlay.findAll('button').find((b) => b.text() === '开始 debug').trigger('click')
    await flushPromises()
    expect(createDebugSession).toHaveBeenCalledWith(1, { 登录密码: 'Real@123' })
    expect(wrapper.text()).toContain('DEBUG')
    expect(wrapper.text()).toContain('单步前进')
    expect(wrapper.text()).toContain('从头重跑')
    wrapper.unmount()
  })

  it('行状态渲染：成功绿勾 / 失败红叉+重跑与继续按钮 / stale 标签；游标步高亮类', async () => {
    createDebugSession.mockResolvedValue({ data: { debug_id: 7 } })
    getDebugStatus.mockResolvedValue({
      data: {
        debug_id: 7, status: 'ready', cursor: 3, running_continuous: false,
        paused: true, page_url: 'https://example.com/login', created_at: '2026-01-01T00:00:00',
        results: [
          { step_id: 2, ok: true, stale: true },
          { step_id: 3, ok: false, error: '定位超时', screenshot: 'data:image/jpeg;base64,x' },
        ],
      },
    })
    const wrapper = await mountView()
    await findDebugBtn(wrapper).trigger('click')
    await flushPromises()
    await confirmSecretDialog(wrapper)
    // 等待一次轮询数据回流
    await flushPromises()
    const text = wrapper.text()
    expect(text).toContain('已修改未重跑')   // stale（step 2 ok 但已修改）
    expect(text).toContain('重跑该步')
    expect(text).toContain('从该步继续')
    const rows = wrapper.findAll('.el-table__row')
    expect(rows[1].classes()).toContain('debug-ok-row')     // step 2 成功
    expect(rows[2].classes()).toContain('debug-fail-row')   // step 3 失败
    expect(rows[3].classes()).toContain('debug-cursor-row') // 游标=3（step 4）
    // 点失败行的「重跑该步」
    await rows[2].findAll('button').find((b) => b.text() === '重跑该步').trigger('click')
    await flushPromises()
    expect(debugRerunStep).toHaveBeenCalledWith(7, 3)
    wrapper.unmount()
  })

  it('到末尾后显示完成进度，连续执行给出重跑提示且不发送空跑命令', async () => {
    getDebugStatus.mockResolvedValue({
      data: {
        debug_id: 7, status: 'ready', cursor: 4, running_continuous: false,
        paused: true, page_url: 'https://example.com/login', created_at: '2026-01-01T00:00:00',
        results: [],
      },
    })
    const infoSpy = vi.spyOn(ElMessage, 'info').mockImplementation(() => {})
    const wrapper = await mountView()
    await findDebugBtn(wrapper).trigger('click')
    await flushPromises()
    await confirmSecretDialog(wrapper)
    expect(wrapper.text()).toContain('已到最后一步：4/4')
    expect(wrapper.text()).not.toContain('5/4')

    await wrapper.findAll('button').find((b) => b.text() === '连续执行').trigger('click')
    await flushPromises()
    expect(infoSpy).toHaveBeenCalledWith('已执行到最后一步，请点击“从头重跑”后再执行')
    expect(debugRun).not.toHaveBeenCalled()
    wrapper.unmount()
  })

  it('创建遇 409：接管进行中 debug（debug_id 复用，不重开）', async () => {
    createDebugSession.mockRejectedValue(Object.assign(new Error('已有进行中'), {
      __handled: true,
      response: { status: 409, data: { code: 409, data: { debug_id: 42 } } },
    }))
    const wrapper = await mountView()
    await findDebugBtn(wrapper).trigger('click')
    await flushPromises()
    await confirmSecretDialog(wrapper)
    expect(wrapper.text()).toContain('DEBUG')
    expect(getDebugStatus).toHaveBeenCalledWith(42)
    wrapper.unmount()
  })

  it('结束 debug：调 stop 并清空控制条', async () => {
    const wrapper = await mountView()
    await findDebugBtn(wrapper).trigger('click')
    await flushPromises()
    await confirmSecretDialog(wrapper)
    await wrapper.findAll('button').find((b) => b.text() === '结束 debug').trigger('click')
    await flushPromises()
    expect(debugStop).toHaveBeenCalledWith(7)
    expect(wrapper.text()).not.toContain('单步前进')
    wrapper.unmount()
  })
})

describe('SessionWorkbench 容器识别标识（US-SELECTOR-01）', () => {
  const mountWithSteps = async (steps) => {
    getRecordSteps.mockResolvedValueOnce({ data: { results: steps, total: steps.length } })
    testRouter.push('/ui-auto/projects/1/record-sessions/1')
    await testRouter.isReady()
    const wrapper = mount(SessionWorkbench, { global: { plugins: [testRouter, ElementPlus] } })
    await flushPromises()
    return wrapper
  }

  it('method=text 步骤显示「文本定位」tag；xpath 兜底与全页面文本显示黄 tag', async () => {
    const wrapper = await mountWithSteps([
      { id: 1, seq: 1, action: 'click', method: 'css selector', value: '.el-select', input_value: '', element: null, element_name: '', extra: { container_name: 'el-select' } },
      { id: 2, seq: 2, action: 'click', method: 'text', value: '全部', input_value: '', element: null, element_name: '', elem_index: 2, extra: { container: '.el-select-dropdown' } },
      { id: 3, seq: 3, action: 'click', method: 'xpath', value: '/html/body/ul/li[1]', input_value: '', element: null, element_name: '', extra: { fallback: 'xpath' } },
      { id: 4, seq: 4, action: 'click', method: 'text', value: '孤立项', input_value: '', element: null, element_name: '', extra: { fallback: 'page-text' } },
    ])
    const text = wrapper.text()
    expect(text).toContain('文本定位')
    expect(text).toContain('xpath 兜底')
    expect(text).toContain('全页面文本')
    // 普通 css 步骤不显示文本定位 tag
    const tags = wrapper.findAll('.el-tag')
    expect(tags.filter((t) => t.text() === '文本定位')).toHaveLength(1)
    wrapper.unmount()
  })
})

describe('SessionWorkbench frame 内步骤标识（US-SELECTOR-03 BR-8）', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
    getRecordSession.mockResolvedValue({ data: structuredClone(mocks.mockSessionStopped) })
    getRecordSteps.mockResolvedValue({
      data: {
        results: [
          { id: 1, seq: 1, action: 'open', method: '', value: 'https://e.com', input_value: '', element: null, element_name: '', extra: {} },
          { id: 2, seq: 2, action: 'click', method: 'css selector', value: '#inner-btn', input_value: '', element: null, element_name: '', extra: { frame_chain: ['iframe#main'] } },
        ],
        total: 2,
      },
    })
  })

  it('带 frame_chain 的步骤行渲染「iframe 内」标识，主文档步骤无标识', async () => {
    const wrapper = await mountView()
    await flushPromises()
    const tags = wrapper.findAll('.el-table__row .frame-tag')
    expect(tags.length).toBe(1)  // 仅 seq 2 一步
    expect(tags[0].text()).toBe('iframe 内')
  })
})

describe('SessionWorkbench 多 tab 步骤标识（US-RECORD-01）', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
    getRecordSession.mockResolvedValue({ data: structuredClone(mocks.mockSessionStopped) })
    getRecordSteps.mockResolvedValue({
      data: {
        results: [
          { id: 1, seq: 1, action: 'open', method: '', value: 'https://e.com', input_value: '', element: null, element_name: '', extra: { tab_id: 'tab_1' } },
          { id: 2, seq: 2, action: 'switch_tab', method: '', value: '', input_value: '', element: null, element_name: '', extra: { tab_id: 'tab_2' } },
          { id: 3, seq: 3, action: 'click', method: 'css selector', value: '#btn', input_value: '', element: null, element_name: '', extra: { tab_id: 'tab_2' } },
        ],
        total: 3,
      },
    })
  })

  it('switch_tab 渲染中文标签「切换标签页」且非 tab_1 步骤带 tab 标识', async () => {
    const wrapper = await mountView()
    await flushPromises()
    expect(wrapper.text()).toContain('切换标签页')
    const tabTags = wrapper.findAll('.el-table__row .tab-tag')
    // switch_tab 行（tab_2）+ click 行（tab_2）= 2 个标识；tab_1 行不显示
    expect(tabTags.length).toBe(2)
    expect(tabTags[0].text()).toBe('tab_2')
  })
})

describe('SessionWorkbench 富交互动作标签（US-RECORD-02）', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
    getRecordSession.mockResolvedValue({ data: structuredClone(mocks.mockSessionStopped) })
    getRecordSteps.mockResolvedValue({
      data: {
        results: [
          { id: 1, seq: 1, action: 'contextmenu', method: 'css selector', value: '#a', input_value: '', element: null, element_name: '', extra: {} },
          { id: 2, seq: 2, action: 'scroll', method: 'css selector', value: '#b', input_value: '', element: null, element_name: '', extra: { delta_y: 300 } },
          { id: 3, seq: 3, action: 'drag', method: 'css selector', value: '#c', input_value: '', element: null, element_name: '', extra: { target_method: 'css selector', target_value: '#d' } },
        ],
        total: 3,
      },
    })
  })

  it('三类新动作渲染中文标签', async () => {
    const wrapper = await mountView()
    await flushPromises()
    expect(wrapper.text()).toContain('右键')
    expect(wrapper.text()).toContain('滚动')
    expect(wrapper.text()).toContain('拖拽')
  })
})

describe('SessionWorkbench 文件动作标签（US-RECORD-03）', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
    getRecordSession.mockResolvedValue({ data: structuredClone(mocks.mockSessionStopped) })
    getRecordSteps.mockResolvedValue({
      data: {
        results: [
          { id: 1, seq: 1, action: 'upload', method: 'css selector', value: '#f', input_value: 'a.txt, b.txt', element: null, element_name: '', extra: { filenames: ['a.txt', 'b.txt'] } },
          { id: 2, seq: 2, action: 'download', method: 'css selector', value: '#dl', input_value: 'report.txt', element: null, element_name: '', extra: { filename: 'report.txt', size: 100 } },
        ],
        total: 2,
      },
    })
  })

  it('upload/download 渲染中文标签', async () => {
    const wrapper = await mountView()
    await flushPromises()
    expect(wrapper.text()).toContain('上传')
    expect(wrapper.text()).toContain('下载断言')
  })
})

describe('SessionWorkbench 事件面动作标签（US-RECORD-04）', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
    getRecordSession.mockResolvedValue({ data: structuredClone(mocks.mockSessionStopped) })
    getRecordSteps.mockResolvedValue({
      data: {
        results: [
          { id: 1, seq: 1, action: 'dialog', method: '', value: '', input_value: '', element: null, element_name: '', extra: { type: 'confirm', message: '确定吗', action: 'accept' } },
          { id: 2, seq: 2, action: 'key_press', method: 'css selector', value: '#fm-pass', input_value: '', element: null, element_name: '', extra: { key: 'Enter' } },
          { id: 3, seq: 3, action: 'dblclick', method: 'css selector', value: '#tree', input_value: '', element: null, element_name: '', extra: {} },
        ],
        total: 3,
      },
    })
  })

  it('dialog/key_press/dblclick 渲染中文标签', async () => {
    const wrapper = await mountView()
    await flushPromises()
    expect(wrapper.text()).toContain('对话框')
    expect(wrapper.text()).toContain('按键')
    expect(wrapper.text()).toContain('双击')
  })
})

describe('SessionWorkbench 添加断言（US-ASSERT-02）', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
    getRecordSession.mockResolvedValue({ data: structuredClone(mocks.mockSessionStopped) })
    getRecordSteps.mockResolvedValue(structuredClone(mocks.mockSteps))
    getElements.mockResolvedValue({
      data: { results: [{ id: 5, name: 'submit_btn', method: 'css selector', value: '#submit' }], total: 1 },
    })
    getDryRunStatus.mockResolvedValue({
      data: { run_id: 555, status: 'success', total: 1, passed: 1, failed: 0,
              steps: [{ seq: 1, action: 'open', target: 'https://example.com', result: '成功', ok: true, screenshot: '', time: '10:00:00' }],
              error: '', failure_screenshot: '' },
    })
  })

  const findAssertBtn = (wrapper) => wrapper.find('.assert-row-btn')
  const findAssertOverlay = (wrapper) =>
    wrapper.findAll('.el-overlay-dialog').find((o) => o.attributes('aria-label') === '添加断言')
  const openAssertDialog = async (wrapper, index = 0) => {
    await wrapper.findAll('.assert-row-btn')[index].trigger('click')
    await flushPromises()
    return findAssertOverlay(wrapper)
  }
  const findSubmitBtn = (overlay) =>
    overlay.findAll('.el-dialog__footer button').find((b) => b.text() === '添加')
  // EP 2.14 select 在 jsdom 中直接 emit 选中（同 selectCaseByEmit 手法）
  // 断言对话框内 ElSelect 顺序：0=断言类型 1=关联元素库 2=定位方式
  const emitSelect = async (overlay, idx, val) => {
    overlay.findAllComponents({ name: 'ElSelect' })[idx].vm.$emit('update:modelValue', val)
    await flushPromises()
  }

  it('停录态「添加断言」可用并打开对话框（加载项目元素）；录制中禁用', async () => {
    const wrapper = await mountView()  // 外层 beforeEach 默认 stopped mock
    expect(findAssertBtn(wrapper).attributes('disabled')).toBeUndefined()
    const overlay = await openAssertDialog(wrapper)
    expect(overlay).toBeTruthy()
    expect(getElements).toHaveBeenCalledWith(1, { page: 1, page_size: 200 })
    expect(overlay.text()).toContain('断言类型')
    expect(overlay.text()).toContain('关联元素库')
    expect(overlay.text()).toContain('定位方式')
    expect(overlay.text()).toContain('期望文本')
    expect(overlay.text()).toContain('追加到末尾')
    expect(overlay.text()).toContain('插到第 N 步之后')
    wrapper.unmount()

    getRecordSession.mockResolvedValue({ data: structuredClone(mocks.mockSessionRecording) })
    const wrapper2 = await mountView()
    expect(findAssertBtn(wrapper2).attributes('disabled')).toBeDefined()
    wrapper2.unmount()
  })

  it('缺定位提交被拦截：不调 createRecordStep', async () => {
    const wrapper = await mountView()
    const overlay = await openAssertDialog(wrapper)
    // 仅填期望文本，定位方式/定位值留空
    await overlay.find('input[placeholder*="期望包含"]').setValue('欢迎')
    await findSubmitBtn(overlay).trigger('click')
    await flushPromises()
    expect(createRecordStep).not.toHaveBeenCalled()
    wrapper.unmount()
  })

  it('计数断言期望数量为负被拦截；0 允许（#112 等待消失场景）', async () => {
    const wrapper = await mountView()
    const overlay = await openAssertDialog(wrapper)
    await emitSelect(overlay, 0, 'assert_count')
    await emitSelect(overlay, 2, 'css selector')
    await overlay.find('input[placeholder*="login-btn"]').setValue('.item')
    // ElInputNumber 顺序：0=容器内序号 1=期望数量
    const countInput = overlay.findAllComponents({ name: 'ElInputNumber' })[1]
    countInput.vm.$emit('update:modelValue', -1)
    await findSubmitBtn(overlay).trigger('click')
    await flushPromises()
    expect(createRecordStep).not.toHaveBeenCalled()
    wrapper.unmount()
  })

  it('合法提交（行尾加号插到第 1 步之后）：调 createRecordStep 并刷新步骤列表', async () => {
    const wrapper = await mountView()
    const callsBefore = getRecordSteps.mock.calls.length
    const overlay = await openAssertDialog(wrapper)
    await emitSelect(overlay, 2, 'css selector')
    await overlay.find('input[placeholder*="login-btn"]').setValue('#msg')
    await overlay.find('input[placeholder*="期望包含"]').setValue('欢迎')
    await findSubmitBtn(overlay).trigger('click')
    await flushPromises()
    expect(createRecordStep).toHaveBeenCalledWith(1, {
      action: 'assert_text', method: 'css selector', value: '#msg',
      elem_index: 0, input_value: '欢迎', element: null, after_seq: 1,
    })
    expect(getRecordSteps.mock.calls.length).toBeGreaterThan(callsBefore)
    wrapper.unmount()
  })

  it('断言步骤沿用会话最近一步的页面标题（page_title 随 payload 提交）', async () => {
    getRecordSteps.mockResolvedValueOnce({
      data: {
        results: [
          { id: 1, seq: 1, action: 'open', method: '', value: 'https://example.com',
            input_value: '', element: null, element_name: '', extra: { page_title: '登录页' } },
          { id: 2, seq: 2, action: 'click', method: 'css selector', value: '#submit',
            input_value: '', element: 5, element_name: 'submit_btn', extra: {} },
        ],
        total: 2,
      },
    })
    const wrapper = await mountView()
    const overlay = await openAssertDialog(wrapper)
    await emitSelect(overlay, 2, 'css selector')
    await overlay.find('input[placeholder*="login-btn"]').setValue('#msg')
    await overlay.find('input[placeholder*="期望包含"]').setValue('欢迎')
    await findSubmitBtn(overlay).trigger('click')
    await flushPromises()
    expect(createRecordStep).toHaveBeenCalledWith(1, {
      action: 'assert_text', method: 'css selector', value: '#msg',
      elem_index: 0, input_value: '欢迎', element: null, after_seq: 1,
      page_title: '登录页',
    })
    wrapper.unmount()
  })

  it('关联元素库 + 插到第 N 步之后：element=id、after_seq 随 payload 提交', async () => {
    const wrapper = await mountView()
    const overlay = await openAssertDialog(wrapper, 1)
    await emitSelect(overlay, 1, 5)  // 关联元素库 → 回填 method/value（submit_btn: css selector #submit）
    await overlay.find('input[placeholder*="期望包含"]').setValue('欢迎')
    // 插入位置切到「插到第 N 步之后」（默认 after_seq=当前步骤数=2）
    overlay.findComponent({ name: 'ElRadioGroup' }).vm.$emit('update:modelValue', 'after')
    await flushPromises()
    await findSubmitBtn(overlay).trigger('click')
    await flushPromises()
    expect(createRecordStep).toHaveBeenCalledWith(1, {
      action: 'assert_text', method: 'css selector', value: '#submit',
      elem_index: 0, input_value: '欢迎', element: 5, after_seq: 2,
    })
    wrapper.unmount()
  })

})

describe('SessionWorkbench 步骤卡片流双视图（US-VIEW-01）', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
    localStorage.clear()
    getRecordSession.mockResolvedValue({ data: structuredClone(mocks.mockSessionStopped) })
    getRecordSteps.mockResolvedValue(structuredClone(mocks.mockSteps))
  })

  // 页面唯一 el-radio-group = 视图切换（断言对话框未打开时）；按 class 精确取
  const viewModeGroup = (wrapper) =>
    wrapper.findAllComponents({ name: 'ElRadioGroup' })
      .find((g) => g.classes().includes('view-mode-switch'))

  it('默认表格视图：el-table 渲染，StepCardFlow 不渲染', async () => {
    const wrapper = await mountView()
    expect(wrapper.find('.el-table').exists()).toBe(true)
    expect(wrapper.findComponent(StepCardFlow).exists()).toBe(false)
    expect(viewModeGroup(wrapper)).toBeTruthy()
    wrapper.unmount()
  })

  it('切换卡片视图：渲染 StepCardFlow 替换表格，并写回 localStorage', async () => {
    const wrapper = await mountView()
    viewModeGroup(wrapper).vm.$emit('update:modelValue', 'card')
    await flushPromises()
    expect(wrapper.find('.el-table').exists()).toBe(false)
    expect(wrapper.findComponent(StepCardFlow).exists()).toBe(true)
    // 卡片内容 = 步骤摘要/动作名（与表格同文案）
    expect(wrapper.text()).toContain('打开')
    expect(wrapper.text()).toContain('#submit')
    expect(localStorage.getItem('ui-auto.stepViewMode')).toBe('card')
    wrapper.unmount()
  })

  it('localStorage 记忆：预写 card 后挂载直接进卡片视图', async () => {
    localStorage.setItem('ui-auto.stepViewMode', 'card')
    const wrapper = await mountView()
    expect(wrapper.findComponent(StepCardFlow).exists()).toBe(true)
    expect(wrapper.find('.el-table').exists()).toBe(false)
    wrapper.unmount()
  })

  it('去处理：切回表格视图且目标行带 goto-highlight class', async () => {
    localStorage.setItem('ui-auto.stepViewMode', 'card')
    const wrapper = await mountView()
    const flow = wrapper.findComponent(StepCardFlow)
    const gotoBtns = flow.findAll('button').filter((b) => b.text() === '去处理')
    expect(gotoBtns.length).toBe(2)
    await gotoBtns[1].trigger('click')   // step 2（click #submit）
    await flushPromises()
    // 切回表格 + 记忆写回 table
    expect(wrapper.find('.el-table').exists()).toBe(true)
    expect(wrapper.findComponent(StepCardFlow).exists()).toBe(false)
    expect(localStorage.getItem('ui-auto.stepViewMode')).toBe('table')
    // 目标行高亮（其余行不带）
    const rows = wrapper.findAll('.el-table__row')
    expect(rows[1].classes()).toContain('goto-highlight')
    expect(rows[0].classes()).not.toContain('goto-highlight')
    wrapper.unmount()
  })

  it('连续定位时，第二次选中的步骤保留完整的高亮时间', async () => {
    localStorage.setItem('ui-auto.stepViewMode', 'card')
    const wrapper = await mountView()
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
    try {
      const locate = async (index) => {
        const buttons = wrapper.findComponent(StepCardFlow).findAll('button').filter(b => b.text() === '去处理')
        await buttons[index].trigger('click')
        await flushPromises()
      }
      await locate(0)
      await vi.advanceTimersByTimeAsync(2000)
      viewModeGroup(wrapper).vm.$emit('update:modelValue', 'card')
      await flushPromises()
      await locate(1)
      await vi.advanceTimersByTimeAsync(1250)
      expect(wrapper.findAll('.el-table__row')[1].classes()).toContain('goto-highlight')
      await vi.advanceTimersByTimeAsync(2000)
      expect(wrapper.findAll('.el-table__row')[1].classes()).not.toContain('goto-highlight')
    } finally {
      wrapper.unmount()
      vi.useRealTimers()
    }
  })

  it('#77 P3：goto_step 消费后清除查询参数（防刷新重复触发）', async () => {
    testRouter.push('/ui-auto/projects/1/record-sessions/1?goto_step=2')
    await testRouter.isReady()
    const wrapper = mount(SessionWorkbench, { global: { plugins: [testRouter, ElementPlus] } })
    await flushPromises()
    expect(testRouter.currentRoute.value.query.goto_step).toBeUndefined()
    wrapper.unmount()
  })

  it('#77 P3：goto_step 目标步骤不存在时给出提示（不静默）', async () => {
    const infoSpy = vi.spyOn(ElMessage, 'info').mockImplementation(() => {})
    testRouter.push('/ui-auto/projects/1/record-sessions/1?goto_step=99')
    await testRouter.isReady()
    const wrapper = mount(SessionWorkbench, { global: { plugins: [testRouter, ElementPlus] } })
    await flushPromises()
    expect(infoSpy).toHaveBeenCalledWith(expect.stringContaining('未找到第 99 步'))
    wrapper.unmount()
  })

  it('#77：goto_step 查询参数直达步骤（报告失败行「去修链」落点）', async () => {
    testRouter.push('/ui-auto/projects/1/record-sessions/1?goto_step=2')
    await testRouter.isReady()
    const wrapper = mount(SessionWorkbench, { global: { plugins: [testRouter, ElementPlus] } })
    await flushPromises()
    const rows = wrapper.findAll('.el-table__row')
    expect(rows.length).toBe(2)
    expect(rows[1].classes()).toContain('goto-highlight')   // seq=2 步骤被定位高亮
    expect(rows[0].classes()).not.toContain('goto-highlight')
    wrapper.unmount()
  })
})

describe('SessionWorkbench 点选式重新拾取（US-REPAIR-02）', () => {
  const repickSteps = {
    data: {
      results: [
        { id: 1, seq: 1, action: 'open', method: '', value: 'https://example.com', input_value: '', element: null, element_name: '' },
        { id: 2, seq: 2, action: 'click', method: 'css selector', value: '#submit', input_value: '', element: null, element_name: '' },
      ],
      total: 2,
    },
  }
  const pickedPayload = {
    method: 'css selector', value: '#login-submit', elem_index: 0,
    locators: [
      { method: 'id', value: 'login-submit' },
      { method: 'css selector', value: '#login-submit' },
      { method: 'xpath', value: '//*[@id="login-submit"]' },
    ],
    tag_html: '<button id="login-submit">登录</button>',
    text: '登录', frame_chain: [], page_url: 'https://example.com/login',
  }

  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
    getRecordSession.mockResolvedValue({ data: structuredClone(mocks.mockSessionStopped) })
    getRecordSteps.mockResolvedValue(structuredClone(repickSteps))
    repickStep.mockResolvedValue({ data: { repick_id: 88 } })
    getRepickStatus.mockResolvedValue({ data: { status: 'waiting' } })
    confirmRepick.mockResolvedValue({ message: '步骤定位已回填', data: {} })
    cancelRepick.mockResolvedValue({ data: { status: 'cancelled' } })
  })

  const findRepickBtns = (wrapper) =>
    wrapper.findAll('button').filter((b) => b.text() === '重新拾取')
  const findRepickOverlay = (wrapper) =>
    wrapper.findAll('.el-overlay-dialog').find((o) => o.attributes('aria-label') === '重新拾取元素定位')
  // 选择态「开始拾取」：发起 repickStep 并进入等待态
  const startFromChoose = async (wrapper) => {
    const overlay = findRepickOverlay(wrapper)
    expect(overlay).toBeTruthy()
    await overlay.findAll('.el-dialog__footer button').find((b) => b.text() === '开始拾取').trigger('click')
    await flushPromises()
    return overlay
  }
  // 发起拾取并等待真实 2s 轮询推到 picked（与既有轮询用例同手法：真钟，勿用 fake timers）
  const driveToPicked = async (wrapper) => {
    await findRepickBtns(wrapper)[0].trigger('click')
    await flushPromises()
    await startFromChoose(wrapper)
    expect(repickStep).toHaveBeenCalledWith(2, {})
    getRepickStatus.mockResolvedValue({ data: { status: 'picked', picked: structuredClone(pickedPayload) } })
    await new Promise((r) => setTimeout(r, 2100))
    await flushPromises()
    return findRepickOverlay(wrapper)
  }

  it('入口显隐：停录会话定位动作行显示「重新拾取」（open 行不显示）；录制中整列隐藏', async () => {
    const wrapper = await mountView()
    expect(findRepickBtns(wrapper).length).toBe(1)      // 仅 click 行
    const rows = wrapper.findAll('.el-table__row')
    expect(rows[0].text()).not.toContain('重新拾取')     // open 无定位语义
    expect(rows[1].text()).toContain('重新拾取')         // click
    wrapper.unmount()

    getRecordSession.mockResolvedValue({ data: structuredClone(mocks.mockSessionRecording) })
    const wrapper2 = await mountView()
    expect(findRepickBtns(wrapper2).length).toBe(0)      // 录制中不显示
    wrapper2.unmount()
  })

  it('发起拾取：选择态选设备 → 等待态提示 + 轮询到 picked 显示定位预览（新定位/候选链/文本/页面 URL）', async () => {
    const wrapper = await mountView()
    await findRepickBtns(wrapper)[0].trigger('click')
    await flushPromises()
    // 选择态：未发起前不调 repickStep
    expect(repickStep).not.toHaveBeenCalled()
    const overlay = await startFromChoose(wrapper)
    expect(repickStep).toHaveBeenCalledWith(2, {})
    expect(overlay.text()).toContain('请在弹出的浏览器中点击目标元素')
    // 下一趟轮询回 picked
    getRepickStatus.mockResolvedValue({ data: { status: 'picked', picked: structuredClone(pickedPayload) } })
    await new Promise((r) => setTimeout(r, 2100))
    await flushPromises()
    expect(getRepickStatus).toHaveBeenCalledWith(88)
    expect(overlay.text()).toContain('已捕获新元素')
    expect(overlay.text()).toContain('css selector=#login-submit')   // 新定位 method=value
    expect(overlay.text()).toContain('登录')                          // 元素文本摘要
    expect(overlay.text()).toContain('https://example.com/login')    // 所在页 URL
    expect(overlay.text()).toContain('xpath')                        // 候选定位链
    const footerBtns = overlay.findAll('.el-dialog__footer button')
    expect(footerBtns.some((b) => b.text() === '确认回填')).toBe(true)
    expect(footerBtns.some((b) => b.text() === '重新拾取')).toBe(true)
    expect(footerBtns.some((b) => b.text() === '取消')).toBe(true)
    wrapper.unmount()
  })

  it('确认回填：调 confirmRepick、ElMessage 显示改库影响摘要并刷新步骤列表（已确认不兜底 cancel）', async () => {
    const successSpy = vi.spyOn(ElMessage, 'success')
    const wrapper = await mountView()
    const overlay = await driveToPicked(wrapper)
    confirmRepick.mockResolvedValue({ message: '元素定位已改库，该元素被 3 个步骤引用', data: { affected_steps: 3 } })
    const callsBefore = getRecordSteps.mock.calls.length
    await overlay.findAll('.el-dialog__footer button').find((b) => b.text() === '确认回填').trigger('click')
    await flushPromises()
    expect(confirmRepick).toHaveBeenCalledWith(88)
    expect(successSpy).toHaveBeenCalledWith(expect.stringContaining('该元素被 3 个步骤引用'))
    expect(getRecordSteps.mock.calls.length).toBeGreaterThan(callsBefore)  // fetchSteps 刷新
    // 已确认属终态：程序化关窗不触发 before-close，无兜底 cancel
    expect(cancelRepick).not.toHaveBeenCalled()
    wrapper.unmount()
  })

  it('重新拾取后再次连续跑：源码区收起也重新生成，不提交拾取前脚本', async () => {
    generateScript.mockResolvedValueOnce({ data: { script: '# 拾取前脚本' } })
      .mockResolvedValueOnce({ data: { script: '# 拾取后脚本' } })
    const wrapper = await mountView()
    await wrapper.find('.run-start-btn').trigger('click')
    await flushPromises()
    expect(dryRunSession).toHaveBeenLastCalledWith(1, { script: '# 拾取前脚本' })

    const overlay = await driveToPicked(wrapper)
    await overlay.findAll('.el-dialog__footer button').find((b) => b.text() === '确认回填').trigger('click')
    await flushPromises()
    await wrapper.find('.run-start-btn').trigger('click')
    await flushPromises()

    expect(generateScript).toHaveBeenCalledTimes(2)
    expect(dryRunSession).toHaveBeenLastCalledWith(1, { script: '# 拾取后脚本' })
    wrapper.unmount()
  })

  it('等待态点「取消」：调 cancelRepick 收口', async () => {
    const wrapper = await mountView()
    await findRepickBtns(wrapper)[0].trigger('click')
    await flushPromises()
    const overlay = await startFromChoose(wrapper)
    await overlay.findAll('.el-dialog__footer button').find((b) => b.text() === '取消').trigger('click')
    await flushPromises()
    expect(cancelRepick).toHaveBeenCalledWith(88)
    wrapper.unmount()
  })

  it('picked 预览态未确认直接关窗（右上角 X）：兜底自动 cancelRepick 防孤儿浏览器', async () => {
    const wrapper = await mountView()
    const overlay = await driveToPicked(wrapper)
    // 右上角 X：before-close 同步钩子兜底（jsdom 无过渡动画，@close 事件不可达，勿依赖）
    await overlay.find('.el-dialog__headerbtn').trigger('click')
    await flushPromises()
    expect(confirmRepick).not.toHaveBeenCalled()
    expect(cancelRepick).toHaveBeenCalledWith(88)
    wrapper.unmount()
  })

  it('picked 预览「重新拾取」：回等待态并恢复轮询', async () => {
    const wrapper = await mountView()
    const overlay = await driveToPicked(wrapper)
    expect(overlay.text()).toContain('已捕获新元素')
    getRepickStatus.mockClear()
    await overlay.findAll('.el-dialog__footer button').find((b) => b.text() === '重新拾取').trigger('click')
    await flushPromises()
    expect(overlay.text()).toContain('请在弹出的浏览器中点击目标元素')
    await new Promise((r) => setTimeout(r, 2100))  // 轮询恢复
    expect(getRepickStatus).toHaveBeenCalledWith(88)
    wrapper.unmount()
  })

  it('轮询到 timeout：关窗提示，服务端已收口不兜底 cancel', async () => {
    const warnSpy = vi.spyOn(ElMessage, 'warning')
    const wrapper = await mountView()
    await findRepickBtns(wrapper)[0].trigger('click')
    await flushPromises()
    await startFromChoose(wrapper)
    getRepickStatus.mockResolvedValue({ data: { status: 'timeout' } })
    await new Promise((r) => setTimeout(r, 2100))
    await flushPromises()
    expect(warnSpy).toHaveBeenCalledWith(expect.stringContaining('超时'))
    // 终态关窗为程序化路径：不触发 before-close，无兜底 cancel（服务端已收口）
    expect(cancelRepick).not.toHaveBeenCalled()
    wrapper.unmount()
  })

  it('选择态：拉取在线 Agent；选择后发起 payload 带 agent', async () => {
    listAgents.mockResolvedValueOnce({
      data: {
        results: [
          { id: 9, name: '副机', status: 'online', host_info: { device_name: 'WIN-02' } },
          { id: 10, name: '离线机', status: 'offline', host_info: {} },
        ],
        count: 2,
      },
    })
    const wrapper = await mountView()
    await findRepickBtns(wrapper)[0].trigger('click')
    await flushPromises()
    expect(listAgents).toHaveBeenCalledWith(1, { page_size: 100 }, { silent: true })
    const overlay = findRepickOverlay(wrapper)
    const item = overlay.findAll('.el-form-item').find((f) => f.text().includes('执行设备'))
    expect(item.text()).toContain('默认使用服务器本地浏览器')
    await item.findComponent({ name: 'ElSelect' }).vm.$emit('update:modelValue', 9)
    await flushPromises()
    expect(item.text()).toContain('浏览器将在所选设备上打开')
    await overlay.findAll('.el-dialog__footer button').find((b) => b.text() === '开始拾取').trigger('click')
    await flushPromises()
    expect(repickStep).toHaveBeenCalledWith(2, { agent: 9 })
    wrapper.unmount()
  })

  it('选择态：无在线 Agent 时禁用选择并提示，仍可本地发起（payload 不带 agent）', async () => {
    listAgents.mockResolvedValueOnce({
      data: { results: [{ id: 10, name: '离线机', status: 'offline', host_info: {} }], count: 1 },
    })
    const wrapper = await mountView()
    await findRepickBtns(wrapper)[0].trigger('click')
    await flushPromises()
    const overlay = findRepickOverlay(wrapper)
    const item = overlay.findAll('.el-form-item').find((f) => f.text().includes('执行设备'))
    expect(item.text()).toContain('暂无在线 Agent，将使用服务器本地浏览器')
    expect(item.findComponent({ name: 'ElSelect' }).props('disabled')).toBe(true)
    await overlay.findAll('.el-dialog__footer button').find((b) => b.text() === '开始拾取').trigger('click')
    await flushPromises()
    expect(repickStep).toHaveBeenCalledWith(2, {})
    expect(repickStep.mock.calls.at(-1)[1]).not.toHaveProperty('agent')
    wrapper.unmount()
  })

  it('选择态点「取消」：不发起拾取也不兜底 cancel', async () => {
    const wrapper = await mountView()
    await findRepickBtns(wrapper)[0].trigger('click')
    await flushPromises()
    const overlay = findRepickOverlay(wrapper)
    await overlay.findAll('.el-dialog__footer button').find((b) => b.text() === '取消').trigger('click')
    await flushPromises()
    expect(repickStep).not.toHaveBeenCalled()
    expect(cancelRepick).not.toHaveBeenCalled()
    wrapper.unmount()
  })

  it('等待态直接卸载页面：兜底 cancelRepick 一次防孤儿浏览器', async () => {
    const wrapper = await mountView()
    await findRepickBtns(wrapper)[0].trigger('click')
    await flushPromises()
    await startFromChoose(wrapper)
    expect(cancelRepick).not.toHaveBeenCalled()
    wrapper.unmount()
    await flushPromises()
    expect(cancelRepick).toHaveBeenCalledTimes(1)
    expect(cancelRepick).toHaveBeenCalledWith(88)
  })

  it('创建响应晚于卸载：按返回 repick_id 补发 cancelRepick 一次，不再写状态也不起轮询', async () => {
    let resolveStart
    repickStep.mockImplementationOnce(() => new Promise((r) => { resolveStart = r }))
    const wrapper = await mountView()
    await findRepickBtns(wrapper)[0].trigger('click')
    await flushPromises()
    const overlay = findRepickOverlay(wrapper)
    await overlay.findAll('.el-dialog__footer button').find((b) => b.text() === '开始拾取').trigger('click')
    await flushPromises()
    expect(repickStep).toHaveBeenCalledWith(2, {})
    expect(cancelRepick).not.toHaveBeenCalled()

    wrapper.unmount()
    await flushPromises()
    // 卸载时 repickId 仍为空：本地无从取消，收口只能等响应里的 id
    expect(cancelRepick).not.toHaveBeenCalled()

    resolveStart({ data: { repick_id: 88 } })
    await flushPromises()
    expect(cancelRepick).toHaveBeenCalledTimes(1)
    expect(cancelRepick).toHaveBeenCalledWith(88)
    // 未进入 waiting 即未起 2s 轮询：等过一个轮询周期也不应打出状态请求
    await new Promise((r) => setTimeout(r, 2100))
    expect(getRepickStatus).not.toHaveBeenCalled()
  })
})

describe('SessionWorkbench 参数/变量标记（US-REUSE-02）', () => {
  const reuseSteps = {
    data: {
      results: [
        { id: 1, seq: 1, action: 'open', method: '', value: 'https://example.com', input_value: '', element: null, element_name: '', extra: {} },
        { id: 2, seq: 2, action: 'input', method: 'css selector', value: '#u', input_value: 'admin', element: null, element_name: '', extra: {} },
        { id: 3, seq: 3, action: 'input', method: 'css selector', value: '#p', input_value: '***', element: null, element_name: '', extra: { sensitive: true, param_name: 'password' } },
        // 存量已标记的非白名单动作（验收修订前标在 click 上）：仅保留「取消提取」出口
        { id: 4, seq: 4, action: 'click', method: 'css selector', value: '#order', input_value: '', element: null, element_name: '', extra: { extract_var: 'order_no' } },
        // 白名单内纯读取步：「提取为变量」入口开放
        { id: 5, seq: 5, action: 'assert_text', method: 'css selector', value: '#msg', input_value: '提示文本', element: null, element_name: '', extra: {} },
      ],
      total: 5,
    },
  }

  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
    getRecordSession.mockResolvedValue({ data: structuredClone(mocks.mockSessionStopped) })
    getRecordSteps.mockResolvedValue(structuredClone(reuseSteps))
  })

  const rowBtn = (wrapper, rowIdx, text) =>
    wrapper.findAll('.el-table__row')[rowIdx].findAll('button').find((b) => b.text() === text)
  const findMarkOverlay = (wrapper, title) =>
    wrapper.findAll('.el-overlay-dialog').find((o) => o.attributes('aria-label') === title)
  // 打开标记弹窗并填名提交
  const markViaDialog = async (wrapper, rowIdx, btnText, dialogTitle, name) => {
    await rowBtn(wrapper, rowIdx, btnText).trigger('click')
    await flushPromises()
    const overlay = findMarkOverlay(wrapper, dialogTitle)
    expect(overlay).toBeTruthy()
    await overlay.find('input').setValue(name)
    await overlay.findAll('.el-dialog__footer button').find((b) => b.text() === '确定').trigger('click')
    await flushPromises()
    return overlay
  }

  it('入口显隐与 chip：input 行「标记为参数」、assert 行「提取为变量」（白名单）；副作用动作无提取入口，存量已标记行保留「取消提取」出口', async () => {
    const wrapper = await mountView()
    const rows = wrapper.findAll('.el-table__row')
    expect(rows[0].text()).not.toContain('标记为参数')   // open 无定位无输入
    expect(rows[0].text()).not.toContain('提取为变量')
    expect(rowBtn(wrapper, 1, '标记为参数')).toBeTruthy()  // input 未标记
    expect(rowBtn(wrapper, 1, '提取为变量')).toBeFalsy()   // 验收修订：input 等副作用动作不再开放提取标记
    expect(rowBtn(wrapper, 2, '取消参数')).toBeTruthy()    // 已标记参数 → 取消入口
    expect(rowBtn(wrapper, 2, '提取为变量')).toBeFalsy()   // input 同上
    expect(rowBtn(wrapper, 3, '取消提取')).toBeTruthy()    // 存量已标记（click 非白名单）→ 保留取消出口
    expect(rowBtn(wrapper, 4, '提取为变量')).toBeTruthy()  // assert_text 白名单内
    // 输入值列 chip
    expect(wrapper.text()).toContain('参数:password')
    expect(wrapper.text()).toContain('变量:order_no')
    wrapper.unmount()
  })

  it('标记为参数：弹窗输入参数名后 PATCH extra.param_name（合并既有 extra 键）', async () => {
    const wrapper = await mountView()
    await markViaDialog(wrapper, 1, '标记为参数', '标记为参数', 'username')
    expect(updateRecordStep).toHaveBeenCalledWith(2, { extra: { param_name: 'username' } })
    wrapper.unmount()
  })

  it('取消参数：PATCH 移除 extra.param_name，其余键（sensitive）保留', async () => {
    const wrapper = await mountView()
    await rowBtn(wrapper, 2, '取消参数').trigger('click')
    await flushPromises()
    expect(updateRecordStep).toHaveBeenCalledWith(3, { extra: { sensitive: true } })
    wrapper.unmount()
  })

  it('提取为变量：白名单行弹窗输入变量名后 PATCH extra.extract_var；存量标记行取消提取移除该键', async () => {
    const wrapper = await mountView()
    await markViaDialog(wrapper, 4, '提取为变量', '提取为变量', 'uid')
    expect(updateRecordStep).toHaveBeenCalledWith(5, { extra: { extract_var: 'uid' } })
    updateRecordStep.mockClear()
    await rowBtn(wrapper, 3, '取消提取').trigger('click')
    await flushPromises()
    expect(updateRecordStep).toHaveBeenCalledWith(4, { extra: {} })
    wrapper.unmount()
  })

  it('名称为空提交被拦截：不调 updateRecordStep 并提示必填', async () => {
    const warnSpy = vi.spyOn(ElMessage, 'warning')
    const wrapper = await mountView()
    await rowBtn(wrapper, 1, '标记为参数').trigger('click')
    await flushPromises()
    const overlay = findMarkOverlay(wrapper, '标记为参数')
    await overlay.findAll('.el-dialog__footer button').find((b) => b.text() === '确定').trigger('click')
    await flushPromises()
    expect(warnSpy).toHaveBeenCalledWith('参数名必填')
    expect(updateRecordStep).not.toHaveBeenCalled()
    wrapper.unmount()
  })

  it('编辑对话框 input_value 占位提示含 {{param.名}}/{{var.名}} 引用说明', async () => {
    const wrapper = await mountView()
    const editBtns = wrapper.findAll('button').filter((b) => b.text() === '编辑')
    await editBtns[1].trigger('click')  // step2（input）
    await flushPromises()
    const overlay = wrapper.findAll('.el-overlay-dialog')
      .find((o) => o.attributes('aria-label') === '编辑步骤')
    const input = overlay.find('input[placeholder*="支持 {{param.名}}"]')
    expect(input.exists()).toBe(true)
    expect(input.attributes('placeholder')).toContain('{{var.名}}')
    wrapper.unmount()
  })
})


describe('SessionWorkbench 步骤级容错（US-FAULT-01）', () => {
  const faultSteps = {
    data: {
      results: [
        // open：不允许「失败继续」
        { id: 1, seq: 1, action: 'open', method: '', value: 'https://example.com', input_value: '', element: null, element_name: '', extra: {} },
        // click + 既有 extra 键（param_name）：验证提交时读改写合并
        { id: 2, seq: 2, action: 'click', method: 'css selector', value: '#submit', input_value: '', element: 5, element_name: 'submit_btn', extra: { param_name: 'btn_label' } },
        // dialog：不可配置容错
        { id: 3, seq: 3, action: 'dialog', method: '', value: 'accept', input_value: '', element: null, element_name: '', extra: {} },
        // 已配置容错的 click：chip 展示 + 表单回填
        { id: 4, seq: 4, action: 'click', method: 'css selector', value: '#retry-btn', input_value: '', element: null, element_name: '', extra: { fault: { timeout: 10, retry: 2, continue_on_fail: true } } },
      ],
      total: 4,
    },
  }

  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
    getRecordSession.mockResolvedValue({ data: structuredClone(mocks.mockSessionStopped) })
    getRecordSteps.mockResolvedValue(structuredClone(faultSteps))
  })

  const rowBtn = (wrapper, rowIdx, text) =>
    wrapper.findAll('.el-table__row')[rowIdx].findAll('button').find((b) => b.text() === text)
  const findEditOverlay = (wrapper) =>
    wrapper.findAll('.el-overlay-dialog').find((o) => o.attributes('aria-label') === '编辑步骤')
  const openEdit = async (wrapper, rowIdx) => {
    await rowBtn(wrapper, rowIdx, '编辑').trigger('click')
    await flushPromises()
    const overlay = findEditOverlay(wrapper)
    expect(overlay).toBeTruthy()
    return overlay
  }
  const findSaveBtn = (overlay) =>
    overlay.findAll('.el-dialog__footer button').find((b) => b.text() === '保存')
  const timeoutInput = (overlay) => overlay.find('input[placeholder*="默认 30s"]')
  const retryInput = (overlay) => overlay.find('input[placeholder*="不重试"]')

  it('chip：有 fault 的行显示「容错:10s·重试2·继续」，无 fault 行不显示', async () => {
    const wrapper = await mountView()
    const rows = wrapper.findAll('.el-table__row')
    expect(rows[3].text()).toContain('容错:10s·重试2·继续')
    expect(rows[0].text()).not.toContain('容错:')
    expect(rows[1].text()).not.toContain('容错:')
    wrapper.unmount()
  })

  it('编辑对话框容错区：无 fault 行默认空；已配置行回填三参数', async () => {
    const wrapper = await mountView()
    // 无 fault 行（click，仅 param_name）：三参数默认空/停止
    const overlay1 = await openEdit(wrapper, 1)
    expect(timeoutInput(overlay1).element.value).toBe('')
    expect(retryInput(overlay1).element.value).toBe('')
    const radios1 = overlay1.findAll('.el-radio')
    expect(radios1.find((r) => r.text().includes('停止')).classes()).toContain('is-checked')
    expect(radios1.find((r) => r.text().includes('失败继续')).classes()).not.toContain('is-checked')
    // 已配置行（fault 10/2/继续）：回填
    const overlay2 = await openEdit(wrapper, 3)
    expect(timeoutInput(overlay2).element.value).toBe('10')
    expect(retryInput(overlay2).element.value).toBe('2')
    expect(overlay2.findAll('.el-radio').find((r) => r.text().includes('失败继续')).classes())
      .toContain('is-checked')
    wrapper.unmount()
  })

  it('填超时10/重试2/失败继续：提交 payload 的 extra 合并保留既有键（param_name）且 fault 正确', async () => {
    const wrapper = await mountView()
    const overlay = await openEdit(wrapper, 1)
    await timeoutInput(overlay).setValue('10')
    await retryInput(overlay).setValue('2')
    // #51：该行已关联元素库，对话框多一个「元素库关联」radio 组——按 modelValue 类型取容错组（布尔）
    overlay.findAllComponents({ name: 'ElRadioGroup' })
      .find((g) => typeof g.props('modelValue') === 'boolean').vm.$emit('update:modelValue', true)
    await flushPromises()
    await findSaveBtn(overlay).trigger('click')
    await flushPromises()
    expect(updateRecordStep).toHaveBeenCalledWith(2, {
      action: 'click',  // US-ELEM-04：动作下拉可编辑，payload 携带 action（英文存储红线）
      method: 'css selector', value: '#submit', input_value: '',
      extra: { param_name: 'btn_label', fault: { timeout: 10, retry: 2, continue_on_fail: true } },
      // US-ELEM-04 审查修复：定位未实际改动 → 不再携带 sync_element（防误解绑）
    })
    wrapper.unmount()
  })

  it('超时填 0/301：中文提示「超时需在 1~300 秒之间」且不提交', async () => {
    const warnSpy = vi.spyOn(ElMessage, 'warning')
    const wrapper = await mountView()
    const overlay = await openEdit(wrapper, 1)
    await timeoutInput(overlay).setValue('0')
    await findSaveBtn(overlay).trigger('click')
    await flushPromises()
    expect(updateRecordStep).not.toHaveBeenCalled()
    expect(warnSpy).toHaveBeenCalledWith('超时需在 1~300 秒之间')
    await timeoutInput(overlay).setValue('301')
    await findSaveBtn(overlay).trigger('click')
    await flushPromises()
    expect(updateRecordStep).not.toHaveBeenCalled()
    expect(warnSpy).toHaveBeenCalledTimes(2)
    wrapper.unmount()
  })

  it('重试次数填 6/2.5：中文提示「重试次数需在 0~5 之间」且不提交', async () => {
    const warnSpy = vi.spyOn(ElMessage, 'warning')
    const wrapper = await mountView()
    const overlay = await openEdit(wrapper, 1)
    await retryInput(overlay).setValue('6')
    await findSaveBtn(overlay).trigger('click')
    await flushPromises()
    expect(updateRecordStep).not.toHaveBeenCalled()
    expect(warnSpy).toHaveBeenCalledWith('重试次数需在 0~5 之间')
    await retryInput(overlay).setValue('2.5')
    await findSaveBtn(overlay).trigger('click')
    await flushPromises()
    expect(updateRecordStep).not.toHaveBeenCalled()
    expect(warnSpy).toHaveBeenCalledTimes(2)
    wrapper.unmount()
  })

  it('dialog 步隐藏容错表单并提示「对话框步骤不可配置容错」', async () => {
    const wrapper = await mountView()
    const overlay = await openEdit(wrapper, 2)
    expect(overlay.text()).toContain('对话框步骤不可配置容错')
    expect(timeoutInput(overlay).exists()).toBe(false)
    expect(retryInput(overlay).exists()).toBe(false)
    expect(overlay.findComponent({ name: 'ElRadioGroup' }).exists()).toBe(false)
    wrapper.unmount()
  })

  it('open 步「失败继续」radio 禁用（附小字提示）', async () => {
    const wrapper = await mountView()
    const overlay = await openEdit(wrapper, 0)
    const continueRadio = overlay.findAll('.el-radio').find((r) => r.text().includes('失败继续'))
    expect(continueRadio.classes()).toContain('is-disabled')
    expect(overlay.text()).toContain('打开/切换标签页步骤不允许失败继续')
    wrapper.unmount()
  })

  it('清空三参数提交：extra 移除 fault 键（其余键保留）', async () => {
    const wrapper = await mountView()
    const overlay = await openEdit(wrapper, 3)  // 已配置 fault 的行
    await timeoutInput(overlay).setValue('')
    await retryInput(overlay).setValue('')
    overlay.findComponent({ name: 'ElRadioGroup' }).vm.$emit('update:modelValue', false)
    await flushPromises()
    await findSaveBtn(overlay).trigger('click')
    await flushPromises()
    expect(updateRecordStep).toHaveBeenCalledWith(4, {
      action: 'click',  // US-ELEM-04：动作下拉可编辑，payload 携带 action（英文存储红线）
      method: 'css selector', value: '#retry-btn', input_value: '', extra: {},
    })
    wrapper.unmount()
  })

})

describe('SessionWorkbench 已关联元素库步骤编辑（#51）', () => {
  const syncSteps = {
    data: {
      results: [
        { id: 1, seq: 1, action: 'click', method: 'css selector', value: '#submit', input_value: '', element: 5, element_name: 'submit_btn', extra: {} },
        { id: 2, seq: 2, action: 'click', method: 'css selector', value: '#plain', input_value: '', element: null, element_name: '', extra: {} },
      ],
      total: 2,
    },
  }

  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
    getRecordSession.mockResolvedValue({ data: structuredClone(mocks.mockSessionStopped) })
    getRecordSteps.mockResolvedValue(structuredClone(syncSteps))
  })

  const openEditByRow = async (wrapper, rowIdx) => {
    const editBtns = wrapper.findAll('button').filter((b) => b.text() === '编辑')
    await editBtns[rowIdx].trigger('click')
    await flushPromises()
    return wrapper.findAll('.el-overlay-dialog')
      .find((o) => o.attributes('aria-label') === '编辑步骤')
  }
  const saveEdit = async (overlay) => {
    await overlay.findAll('.el-dialog__footer button').find((b) => b.text() === '保存').trigger('click')
    await flushPromises()
  }
  // 「元素库关联」radio 组（modelValue 为 'step'/'library' 字符串；容错组为布尔）
  const syncRadioGroup = (overlay) => overlay.findAllComponents({ name: 'ElRadioGroup' })
    .find((g) => typeof g.props('modelValue') === 'string')

  it('已关联行显示「该步已关联元素库」二选一且默认仅改本步；未关联行不显示', async () => {
    const wrapper = await mountView()
    const overlay = await openEditByRow(wrapper, 0)
    expect(overlay.text()).toContain('该步已关联元素库「submit_btn」')
    const radios = overlay.findAll('.el-radio')
    expect(radios.find((r) => r.text().includes('仅改本步')).classes()).toContain('is-checked')
    expect(radios.find((r) => r.text().includes('同步改库'))).toBeTruthy()
    // 关掉再开未关联行：无二选一块
    await overlay.findAll('.el-dialog__footer button').find((b) => b.text() === '取消').trigger('click')
    await flushPromises()
    const overlay2 = await openEditByRow(wrapper, 1)
    expect(overlay2.text()).not.toContain('该步已关联元素库')
    expect(syncRadioGroup(overlay2)).toBeUndefined()
    wrapper.unmount()
  })

  it('仅改本步：提交 payload 带 sync_element=step，提示已解除关联', async () => {
    const successSpy = vi.spyOn(ElMessage, 'success')
    const wrapper = await mountView()
    const overlay = await openEditByRow(wrapper, 0)
    await overlay.find('input[placeholder*="login-btn"]').setValue('#new-submit')
    await saveEdit(overlay)
    expect(updateRecordStep).toHaveBeenCalledWith(1, {
      action: 'click',  // US-ELEM-04：动作下拉可编辑，payload 携带 action（英文存储红线）
      method: 'css selector', value: '#new-submit', input_value: '', extra: {},
      sync_element: 'step',
    })
    expect(successSpy).toHaveBeenCalledWith('步骤已更新，已解除与元素库的关联')
    wrapper.unmount()
  })

  it('同步改库：提交 payload 带 sync_element=library，提示元素库已同步', async () => {
    const successSpy = vi.spyOn(ElMessage, 'success')
    const wrapper = await mountView()
    const overlay = await openEditByRow(wrapper, 0)
    syncRadioGroup(overlay).vm.$emit('update:modelValue', 'library')
    await flushPromises()
    await overlay.find('input[placeholder*="login-btn"]').setValue('#new-submit')
    await saveEdit(overlay)
    expect(updateRecordStep).toHaveBeenCalledWith(1, {
      action: 'click',  // US-ELEM-04：动作下拉可编辑，payload 携带 action（英文存储红线）
      method: 'css selector', value: '#new-submit', input_value: '', extra: {},
      sync_element: 'library',
    })
    expect(successSpy).toHaveBeenCalledWith('步骤已更新，元素库定位已同步')
    wrapper.unmount()
  })

  it('审查修复：已关联行定位未实际改动——payload 不带 sync_element，提示「步骤已更新」', async () => {
    const successSpy = vi.spyOn(ElMessage, 'success')
    const wrapper = await mountView()
    const overlay = await openEditByRow(wrapper, 0)
    // 不触定位直接保存（前端真实载荷恒带 method/value；旧口径会再带 sync_element 致误解绑）
    await saveEdit(overlay)
    expect(updateRecordStep).toHaveBeenCalledWith(1, {
      action: 'click',
      method: 'css selector', value: '#submit', input_value: '', extra: {},
    })
    expect(successSpy).toHaveBeenCalledWith('步骤已更新')
    wrapper.unmount()
  })

  it('未关联行提交：payload 不含 sync_element（行为不变）', async () => {
    const wrapper = await mountView()
    const overlay = await openEditByRow(wrapper, 1)
    await overlay.find('input[placeholder*="login-btn"]').setValue('#new-plain')
    await saveEdit(overlay)
    expect(updateRecordStep).toHaveBeenCalledWith(2, {
      action: 'click',  // US-ELEM-04：动作下拉可编辑，payload 携带 action（英文存储红线）
      method: 'css selector', value: '#new-plain', input_value: '', extra: {},
    })
    wrapper.unmount()
  })
})

describe('SessionWorkbench 放弃重录（#33）', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
    getRecordSteps.mockResolvedValue(structuredClone(mocks.mockSteps))
    getRecordSession.mockResolvedValue({
      data: structuredClone({ ...mocks.mockSessionStopped, bound_case: 42, bound_case_name: '登录流程' }),
    })
  })

  const findAbandonBtn = (wrapper) =>
    wrapper.findAll('button').find((b) => b.text() === '放弃重录')

  it('绑定用例的会话显示「放弃重录」，确认后调端点解绑并刷新会话', async () => {
    vi.spyOn(ElMessageBox, 'confirm').mockResolvedValue(true)
    const wrapper = await mountView()
    const btn = findAbandonBtn(wrapper)
    expect(btn).toBeTruthy()
    const callsBefore = getRecordSession.mock.calls.length
    await btn.trigger('click')
    await flushPromises()
    expect(abandonRerecord).toHaveBeenCalledWith(1)
    expect(getRecordSession.mock.calls.length).toBeGreaterThan(callsBefore)  // 解绑后刷新会话卡
    wrapper.unmount()
  })

  it('未绑定用例的会话不显示「放弃重录」', async () => {
    getRecordSession.mockResolvedValue({ data: structuredClone(mocks.mockSessionStopped) })
    const wrapper = await mountView()
    expect(findAbandonBtn(wrapper)).toBeUndefined()
    wrapper.unmount()
  })

  it('取消确认不调端点（会话绑定保持现状）', async () => {
    vi.spyOn(ElMessageBox, 'confirm').mockRejectedValue(new Error('cancel'))
    const wrapper = await mountView()
    await findAbandonBtn(wrapper).trigger('click')
    await flushPromises()
    expect(abandonRerecord).not.toHaveBeenCalled()
    wrapper.unmount()
  })
})

describe('SessionWorkbench debug 离页收口（#34）', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
    getRecordSession.mockResolvedValue({ data: structuredClone(mocks.mockSessionStopped) })
    getRecordSteps.mockResolvedValue(structuredClone(mocks.mockSteps))  // 无掩码步：直建 debug
    createDebugSession.mockResolvedValue({ data: { debug_id: 7 } })
    getActiveDebug.mockResolvedValue({ data: { debug_id: null } })
    getDebugStatus.mockResolvedValue({
      data: {
        debug_id: 7, status: 'ready', cursor: 0, running_continuous: false,
        paused: true, page_url: 'https://example.com/login', created_at: '2026-01-01T00:00:00',
        results: [],
      },
    })
  })

  const startDebug = async (wrapper) => {
    await wrapper.findAll('button').find((b) => b.text().includes('单步 debug')).trigger('click')
    await flushPromises()
    expect(wrapper.text()).toContain('DEBUG')  // 控制条已出（debug 激活）
  }

  // 组件内守卫仅对经 router-view 渲染的组件注册（直挂注入不到 matched route），守卫用例走路由出口挂载
  const mountViaRouter = async () => {
    testRouter.push('/ui-auto/projects/1/record-sessions/1')
    await testRouter.isReady()
    const wrapper = mount({ template: '<router-view />' }, { global: { plugins: [testRouter, ElementPlus] } })
    await flushPromises()
    return wrapper
  }

  it('debug 激活时路由离开：确认后停 debug 并放行（守卫+卸载不重复停）', async () => {
    vi.spyOn(ElMessageBox, 'confirm').mockResolvedValue(true)
    const wrapper = await mountViaRouter()
    await startDebug(wrapper)
    await testRouter.push('/ui-auto/projects/1/cases')
    await flushPromises()
    expect(debugStop).toHaveBeenCalledWith(7)
    expect(debugStop).toHaveBeenCalledTimes(1)  // 守卫停过后 onBeforeUnmount 兜底幂等
    expect(testRouter.currentRoute.value.path).toBe('/ui-auto/projects/1/cases')
    wrapper.unmount()
  })

  it('debug 激活时路由离开：取消则留在本页且不停 debug', async () => {
    vi.spyOn(ElMessageBox, 'confirm').mockRejectedValue(new Error('cancel'))
    const wrapper = await mountViaRouter()
    await startDebug(wrapper)
    await testRouter.push('/ui-auto/projects/1/cases')
    await flushPromises()
    expect(debugStop).not.toHaveBeenCalled()
    expect(testRouter.currentRoute.value.path).toBe('/ui-auto/projects/1/record-sessions/1')
    expect(wrapper.text()).toContain('DEBUG')  // 控制条仍在
    wrapper.unmount()
  })

  it('组件卸载兜底：debug 激活时 unmount 直接触发 debugStop（无守卫路径）', async () => {
    const wrapper = await mountView()
    await startDebug(wrapper)
    wrapper.unmount()
    await flushPromises()
    expect(debugStop).toHaveBeenCalledWith(7)
  })

  it('无 debug 时路由离开不弹确认直接放行', async () => {
    const confirmSpy = vi.spyOn(ElMessageBox, 'confirm').mockResolvedValue(true)
    const wrapper = await mountViaRouter()
    await testRouter.push('/ui-auto/projects/1/cases')
    await flushPromises()
    expect(confirmSpy).not.toHaveBeenCalled()
    expect(testRouter.currentRoute.value.path).toBe('/ui-auto/projects/1/cases')
    expect(debugStop).not.toHaveBeenCalled()
    wrapper.unmount()
  })
})


describe('SessionWorkbench #59 工具栏窄屏收折', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
    getRecordSession.mockResolvedValue({ data: structuredClone(mocks.mockSessionStopped) })
    getRecordSteps.mockResolvedValue(structuredClone(mocks.mockSteps))
  })

  it('次要操作直出：提取登录态/文件产物在；顶栏断言消亡并迁入步骤行尾', async () => {
    const wrapper = await mountView()
    // PBI-05-FE：「更多」下拉与窄屏收折整体消亡，次要操作恒定直出
    const secondary = wrapper.find('.toolbar-secondary')
    expect(secondary.exists()).toBe(true)
    for (const label of ['提取登录态', '文件产物']) {
      expect(secondary.findAll('button').some((b) => b.text().includes(label))).toBe(true)
    }
    expect(secondary.findAll('button').some((b) => b.text().includes('添加断言'))).toBe(false)
    expect(wrapper.findAll('.assert-row-btn')).toHaveLength(2)
    const actions = wrapper.find('.toolbar-actions')
    for (const label of ['批量匹配元素', '生成脚本', '源码对照', '手动刷新', '全部体检', '单步 debug']) {
      expect(actions.findAll('button').some((b) => b.text().includes(label))).toBe(false)
    }
    expect(wrapper.find('.toolbar-more').exists()).toBe(false)
    wrapper.unmount()
  })
})

describe('SessionWorkbench #63 会话页信息密度', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
    getRecordSession.mockResolvedValue({ data: structuredClone(mocks.mockSessionRecording) })
    getRecordSteps.mockResolvedValue(structuredClone(mocks.mockSteps))
  })

  it('会话信息合并为一行 chips（名称/状态/环境/步骤数/分辨率 + 操作按钮）', async () => {
    const wrapper = await mountView()
    const chips = wrapper.find('.session-chips')
    expect(chips.exists()).toBe(true)
    expect(wrapper.findAll('.session-chip').length).toBeGreaterThanOrEqual(5)
    const text = chips.text()
    expect(text).toContain('名称：登录流程录制')
    expect(text).toContain('录制中')
    expect(text).toContain('环境：https://example.com')
    expect(text).toContain('步骤数：2')
    expect(text).toContain('分辨率：1280×720')
    // 行右侧操作仍在（停止录制）
    expect(chips.findAll('button').some((b) => b.text().includes('停止录制'))).toBe(true)
    wrapper.unmount()
  })

  it('提示条默认收起为一行摘要，点「展开」还原完整 alert，再点收起', async () => {
    const wrapper = await mountView()
    const tip = wrapper.find('.tip-collapse')
    expect(tip.exists()).toBe(true)
    // 默认收起：无 alert，仅一行摘要
    expect(wrapper.find('.toolbar-card .el-alert').exists()).toBe(false)
    expect(tip.find('.tip-summary').text()).toContain('录制中')
    // 展开 → 完整 alert 还原（原文案不变）
    await tip.find('.tip-toggle').trigger('click')
    await flushPromises()
    const alert = wrapper.find('.toolbar-card .el-alert')
    expect(alert.exists()).toBe(true)
    expect(alert.text()).toContain('录制中：请在服务端浏览器窗口中操作被测系统')
    // 再收起
    await tip.find('.tip-toggle').trigger('click')
    await flushPromises()
    expect(wrapper.find('.toolbar-card .el-alert').exists()).toBe(false)
    wrapper.unmount()
  })
})

describe('SessionWorkbench #76 调试信息分层', () => {
  const detailSteps = {
    data: {
      results: [
        {
          id: 1, seq: 1, action: 'click', method: 'css selector', value: '#submit',
          input_value: '', element: 5, element_name: 'submit_btn',
          extra: { tab_id: 'tab_2', frame_chain: ['frameA', 'frameB'], param_name: 'x' },
          locators: [{ method: 'xpath', value: '//button[1]' }],
        },
        {
          id: 2, seq: 2, action: 'input', method: 'css selector', value: '#u',
          input_value: 'hello', element: null, element_name: '', extra: {},
        },
      ],
      total: 2,
    },
  }

  const openDetail = async (wrapper, rowIdx = 0) => {
    await wrapper.findAll('.el-table__row')[rowIdx].find('.step-detail-btn').trigger('click')
    await flushPromises()
    return wrapper.findAll('.el-overlay-dialog').find((o) => o.attributes('aria-label') === '步骤详情')
  }

  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
    getRecordSession.mockResolvedValue({ data: structuredClone(mocks.mockSessionStopped) })
    getRecordSteps.mockResolvedValue(structuredClone(detailSteps))
  })

  it('步骤详情默认简洁视图：动作/定位/输入值/元素名直出，技术字段默认折叠', async () => {
    const wrapper = await mountView()
    const overlay = await openDetail(wrapper)
    expect(overlay).toBeTruthy()
    const text = overlay.text()
    expect(text).toContain('点击')         // 动作（actionText）
    expect(text).toContain('css selector') // 定位方式
    expect(text).toContain('#submit')      // 定位值
    expect(text).toContain('submit_btn')   // 元素名
    expect(text).toContain('技术细节')
    // 技术字段默认收起（el-collapse-item 内容 v-show 隐藏）
    const wrap = overlay.find('.el-collapse-item__wrap')
    expect(wrap.exists()).toBe(true)
    expect(wrap.attributes('style')).toContain('display: none')
    wrapper.unmount()
  })

  it('展开「技术细节」后 frame 链/tab_id/locators 候选/extra 可见', async () => {
    const wrapper = await mountView()
    const overlay = await openDetail(wrapper)
    await overlay.find('.el-collapse-item__header').trigger('click')
    await flushPromises()
    const wrap = overlay.find('.el-collapse-item__wrap')
    expect(wrap.attributes('style') || '').not.toContain('display: none')
    const text = overlay.text()
    expect(text).toContain('tab_2')
    expect(text).toContain('frameA → frameB')
    expect(text).toContain('xpath=//button[1]')
    expect(text).toContain('param_name: x')
    wrapper.unmount()
  })

  it('无技术字段的步骤：折叠区展示占位「-」，不报错', async () => {
    const wrapper = await mountView()
    const overlay = await openDetail(wrapper, 1)  // input 行：extra={}、无 locators
    expect(overlay.text()).toContain('hello')     // 输入值在简洁区
    await overlay.find('.el-collapse-item__header').trigger('click')
    await flushPromises()
    expect(overlay.find('.el-collapse-item__wrap').text()).toContain('-')
    wrapper.unmount()
  })
})

describe('SessionWorkbench #60 批量进度反馈', () => {
  const probeSteps = {
    data: {
      results: [
        { id: 1, seq: 1, action: 'open', method: '', value: 'https://example.com', input_value: '', element: null, element_name: '' },
        { id: 2, seq: 2, action: 'click', method: 'css selector', value: '#submit', input_value: '', element: null, element_name: '', elem_index: 0 },
        { id: 3, seq: 3, action: 'input', method: 'css selector', value: '#u', input_value: 'x', element: null, element_name: '', elem_index: 1 },
        { id: 4, seq: 4, action: 'click', method: 'css selector', value: '#gone', input_value: '', element: null, element_name: '', elem_index: 0 },
      ],
      total: 4,
    },
  }

  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
    getRecordSession.mockResolvedValue({ data: structuredClone(mocks.mockSessionStopped) })
    getRecordSteps.mockResolvedValue(structuredClone(probeSteps))
  })

  it('P2-1：组件卸载即取消在途体检循环（剩余请求不再发）', async () => {
    let resolveFirst
    probeLocator.mockImplementation(() => new Promise((r) => { resolveFirst = r }))
    const wrapper = await mountView()
    const probeBtn = wrapper.findAll('button').find((b) => b.text() === '全部体检')
    await probeBtn.trigger('click')
    await flushPromises()
    expect(probeLocator).toHaveBeenCalledTimes(1)  // 仅第一步在途
    wrapper.unmount()  // 卸载置取消旗标
    resolveFirst({ data: { step_id: 2, hit_count: 1, elem_index: 0, page_url: '', detail: null } })
    await flushPromises()
    expect(probeLocator).toHaveBeenCalledTimes(1)  // 后续步骤未再发出
  })
  it('全部体检：进度浮层出现（已处理/总数+百分比），完成后消失并给出汇总文案', async () => {
    let resolveFirst
    probeLocator.mockImplementation((sid, stepId) => {
      if (stepId === 2) return new Promise((r) => { resolveFirst = r })
      return Promise.resolve({ data: { step_id: stepId, hit_count: 1, elem_index: 0, page_url: 'https://example.com' } })
    })
    const successSpy = vi.spyOn(ElMessage, 'success').mockImplementation(() => {})
    const wrapper = await mountView()
    await wrapper.findAll('button').find((b) => b.text().includes('全部体检')).trigger('click')
    await flushPromises()
    // 浮层出现：第一步在途，已处理 0/3
    const overlay = () => wrapper.find('.batch-progress-overlay')
    expect(overlay().exists()).toBe(true)
    expect(overlay().text()).toContain('全部体检')
    expect(overlay().text()).toContain('已处理 0/3（0%）')
    // 第一步完成后循环继续，全部结束浮层消失
    resolveFirst({ data: { step_id: 2, hit_count: 1, elem_index: 0, page_url: 'https://example.com' } })
    await flushPromises()
    expect(overlay().exists()).toBe(false)
    expect(probeLocator).toHaveBeenCalledTimes(3)
    expect(successSpy.mock.calls.some((c) => /体检完成：成功 3\/失败 0，耗时 .+s/.test(String(c[0])))).toBe(true)
    successSpy.mockRestore()
    wrapper.unmount()
  })

  it('取消中断剩余循环：未发出的请求不再发，提示取消汇总', async () => {
    let resolveFirst
    probeLocator.mockImplementation(() => new Promise((r) => { resolveFirst = r }))
    const infoSpy = vi.spyOn(ElMessage, 'info').mockImplementation(() => {})
    const wrapper = await mountView()
    await wrapper.findAll('button').find((b) => b.text().includes('全部体检')).trigger('click')
    await flushPromises()
    expect(probeLocator).toHaveBeenCalledTimes(1)  // 仅第一步在途
    const cancelBtn = wrapper.find('.batch-cancel-btn')
    expect(cancelBtn.exists()).toBe(true)
    await cancelBtn.trigger('click')
    // 在途的第一步返回后：取消旗标生效，第 2/3 步请求未发出
    resolveFirst({ data: { step_id: 2, hit_count: 1, elem_index: 0, page_url: 'https://example.com' } })
    await flushPromises()
    expect(probeLocator).toHaveBeenCalledTimes(1)
    expect(wrapper.find('.batch-progress-overlay').exists()).toBe(false)
    expect(infoSpy.mock.calls.some((c) => /体检已取消：成功 1\/失败 0，耗时 .+s/.test(String(c[0])))).toBe(true)
    infoSpy.mockRestore()
    wrapper.unmount()
  })
})

describe('SessionWorkbench #71 术语 tooltip', () => {
  const locatorSteps = {
    data: {
      results: [
        { id: 1, seq: 1, action: 'click', method: 'css selector', value: '#submit', input_value: '', element: null, element_name: '', elem_index: 0 },
      ],
      total: 1,
    },
  }

  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
    getRecordSession.mockResolvedValue({ data: structuredClone(mocks.mockSessionStopped) })
    getRecordSteps.mockResolvedValue(structuredClone(locatorSteps))
  })

  const tipContents = (wrapper) =>
    wrapper.findAllComponents(ElTooltip).map((t) => t.props('content')).filter(Boolean)

  it('入库带一句话口语化术语提示；批量匹配/试跑/体检提示随消亡入口移除（PBI-05-FE）', async () => {
    const wrapper = await mountView()
    expect(tipContents(wrapper).some((c) => c.includes('入库='))).toBe(true)
    // 「批量匹配=」「试跑=」随工具栏按钮/脚本弹窗消亡；「体检=」此前已归入验证面板常驻文案
    expect(tipContents(wrapper).some((c) => c.includes('批量匹配='))).toBe(false)
    expect(tipContents(wrapper).some((c) => c.includes('试跑='))).toBe(false)
    expect(tipContents(wrapper).some((c) => c.includes('体检='))).toBe(false)
    expect(wrapper.find('.verify-section-probe').text()).toContain('逐条试定位')
    wrapper.unmount()
  })
})

describe('SessionWorkbench #24 提取登录态引导', () => {
  const HINT = '未在本会话步骤中检测到登录流程'

  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
    localStorage.clear()
    getRecordSession.mockResolvedValue({ data: structuredClone(mocks.mockSessionStopped) })
    // 默认步骤：open example.com + click #submit —— 无登录特征
    getRecordSteps.mockResolvedValue(structuredClone(mocks.mockSteps))
  })

  const openExtract = async (wrapper) => {
    await wrapper.findAll('button').find((b) => b.text() === '提取登录态').trigger('click')
    await flushPromises()
    return wrapper.findAll('.el-overlay-dialog').find((o) => o.attributes('aria-label') === '提取登录态')
  }

  it('无登录特征：form 区顶部出现非阻断 warning 引导（仍可提交）', async () => {
    const wrapper = await mountView()
    const overlay = await openExtract(wrapper)
    expect(overlay.find('.extract-login-hint').exists()).toBe(true)
    expect(overlay.text()).toContain(HINT)
    expect(overlay.text()).toContain('新建捕获')
    // 非阻断：表单与提交按钮照常可用
    expect(overlay.findAll('button').some((b) => b.text() === '开始提取')).toBe(true)
    wrapper.unmount()
  })

  it('有登录特征（登录页 URL 步 / 密码输入步）：不出现引导', async () => {
    // 登录页 URL 步：open 路径段命中 auth/login
    getRecordSteps.mockResolvedValue({
      data: { results: [
        { id: 1, seq: 1, action: 'open', method: '', value: 'https://example.com/auth/login', input_value: '', element: null, element_name: '' },
        { id: 2, seq: 2, action: 'input', method: 'css selector', value: '#account', input_value: 'admin', element: null, element_name: '' },
      ], total: 2 },
    })
    const wrapper = await mountView()
    const overlay = await openExtract(wrapper)
    expect(overlay.text()).not.toContain(HINT)
    wrapper.unmount()

    // 密码输入步：value 含 password
    getRecordSteps.mockResolvedValue({
      data: { results: [
        { id: 1, seq: 1, action: 'open', method: '', value: 'https://example.com', input_value: '', element: null, element_name: '' },
        { id: 2, seq: 2, action: 'input', method: 'css selector', value: 'input[type="password"]', input_value: '***', element: null, element_name: '' },
      ], total: 2 },
    })
    const wrapper2 = await mountView()
    const overlay2 = await openExtract(wrapper2)
    expect(overlay2.text()).not.toContain(HINT)
    wrapper2.unmount()
  })

  it('路径段口径与 #29 一致：域名含 auth / 段含 sso 子串不算命中，signin.html 去扩展名命中', async () => {
    getRecordSteps.mockResolvedValue({
      data: { results: [
        // 域名 auth.x.com 不参与；/sso-success 段等值比对不命中
        { id: 1, seq: 1, action: 'open', method: '', value: 'https://auth.example.com/sso-success/page', input_value: '', element: null, element_name: '' },
      ], total: 1 },
    })
    const wrapper = await mountView()
    const overlay = await openExtract(wrapper)
    expect(overlay.text()).toContain(HINT)
    wrapper.unmount()

    getRecordSteps.mockResolvedValue({
      data: { results: [
        { id: 1, seq: 1, action: 'open', method: '', value: 'https://example.com/signin.html', input_value: '', element: null, element_name: '' },
      ], total: 1 },
    })
    const wrapper2 = await mountView()
    const overlay2 = await openExtract(wrapper2)
    expect(overlay2.text()).not.toContain(HINT)   // signin.html 去扩展名 = signin 命中
    wrapper2.unmount()
  })

  it('失败包装：固定引导标题 + 原始错误降级为小字原因行', async () => {
    getAuthExtractionStatus.mockResolvedValue({ data: { status: 'failed', error: 'replay timeout at step 3' } })
    const wrapper = await mountView()
    const overlay = await openExtract(wrapper)
    await overlay.findAll('button').find((b) => b.text() === '开始提取').trigger('click')
    await flushPromises()
    expect(extractAuth).toHaveBeenCalled()
    // 真实 2s 轮询到 failed（与既有提取用例同口径）
    await new Promise((r) => setTimeout(r, 2100))
    await flushPromises()
    expect(overlay.text()).toContain('提取需完整重放会话，中途失败 = 步骤已漂移，建议先「试跑」验证会话可用后再提取')
    expect(overlay.text()).not.toContain('提取失败：replay timeout')
    const reason = overlay.find('.extract-error-reason')
    expect(reason.exists()).toBe(true)
    expect(reason.text()).toContain('replay timeout at step 3')
    wrapper.unmount()
  })
})

describe('SessionWorkbench #65 步骤表懒渲染', () => {
  const bigSteps = (n) => ({
    data: {
      results: Array.from({ length: n }, (_, i) => ({
        id: i + 1, seq: i + 1, action: 'click', method: 'css selector',
        value: `#btn-${i + 1}`, input_value: '', element: null, element_name: '',
      })),
      total: n,
    },
  })

  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
    localStorage.clear()
    getRecordSession.mockResolvedValue({ data: structuredClone(mocks.mockSessionStopped) })
    getRecordSteps.mockResolvedValue(bigSteps(130))
  })

  it('>120 步：初始渲染 80 行，「加载更多」每次追加 40 行，显完条形隐', async () => {
    const wrapper = await mountView()
    const rows = () => wrapper.findAll('.el-table__row')
    const bar = () => wrapper.find('.lazy-load-bar')
    expect(rows().length).toBe(80)
    expect(bar().exists()).toBe(true)
    expect(bar().text()).toContain('已显 80/130')
    await bar().trigger('click')
    expect(rows().length).toBe(120)
    expect(bar().text()).toContain('已显 120/130')
    await bar().trigger('click')
    expect(rows().length).toBe(130)
    expect(bar().exists()).toBe(false)
    wrapper.unmount()
  })

  it('≤120 步：不启用懒渲染（全量渲染，无加载条）', async () => {
    getRecordSteps.mockResolvedValue(bigSteps(120))
    const wrapper = await mountView()
    expect(wrapper.findAll('.el-table__row').length).toBe(120)
    expect(wrapper.find('.lazy-load-bar').exists()).toBe(false)
    wrapper.unmount()
  })

  it('goto_step 目标行在懒渲染窗口外：强制全渲染后定位成功（#77 链路不破）', async () => {
    testRouter.push('/ui-auto/projects/1/record-sessions/1?goto_step=125')
    await testRouter.isReady()
    const wrapper = mount(SessionWorkbench, { global: { plugins: [testRouter, ElementPlus] } })
    await flushPromises()
    const rows = wrapper.findAll('.el-table__row')
    expect(rows.length).toBe(130)                            // 定位前已强制全渲染
    expect(rows[124].classes()).toContain('goto-highlight')  // seq=125 → 下标 124 行命中高亮
    expect(wrapper.find('.lazy-load-bar').exists()).toBe(false)
    wrapper.unmount()
  })

  it('录制中不启用懒渲染（#65 P2）：130 步全量渲染，最新步骤始终可见', async () => {
    getRecordSession.mockResolvedValue({ data: structuredClone(mocks.mockSessionRecording) })
    const wrapper = await mountView()
    expect(wrapper.findAll('.el-table__row').length).toBe(130)
    expect(wrapper.find('.lazy-load-bar').exists()).toBe(false)
    wrapper.unmount()
  })

  it('去处理链路（卡片视图）共享强制全渲染守卫：130 步时窗口外步骤定位成功', async () => {
    localStorage.setItem('ui-auto.stepViewMode', 'card')
    const wrapper = await mountView()
    const flow = wrapper.findComponent(StepCardFlow)
    const gotoBtns = flow.findAll('button').filter((b) => b.text() === '去处理')
    expect(gotoBtns.length).toBe(130)
    await gotoBtns[124].trigger('click')   // seq=125，懒渲染窗口外
    await flushPromises()
    const rows = wrapper.findAll('.el-table__row')
    expect(rows.length).toBe(130)
    expect(rows[124].classes()).toContain('goto-highlight')
    wrapper.unmount()
  })

})

describe('SessionWorkbench #72 轮询防抖', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
    localStorage.clear()
    getRecordSession.mockResolvedValue({ data: structuredClone(mocks.mockSessionRecording) })
    getRecordSteps.mockResolvedValue(structuredClone(mocks.mockSteps))
  })

  it('录制中轮询应用新步骤数据经 300ms trailing 防抖：窗口内不替换，落窗后合并应用', async () => {
    vi.useFakeTimers()
    const wrapper = await mountView()
    const tableData = () => wrapper.findComponent(ElTable).props('data')
    const dataAfterMount = tableData()
    expect(dataAfterMount.length).toBe(2)
    // 下一轮轮询返回 3 步（录制只追加）
    getRecordSteps.mockResolvedValue({
      data: { results: [
        ...structuredClone(mocks.mockSteps.data.results),
        { id: 3, seq: 3, action: 'click', method: 'css selector', value: '#ok', input_value: '', element: null, element_name: '' },
      ], total: 3 },
    })
    await vi.advanceTimersByTimeAsync(2100)   // 2s 轮询已取回新数据；300ms 防抖窗口未落
    expect(tableData()).toBe(dataAfterMount)  // 引用相等：尚未替换
    expect(wrapper.text()).toContain('步骤数：2')  // chips 步骤数同走防抖口径
    await vi.advanceTimersByTimeAsync(400)    // 落窗（t≈2300）trailing 应用
    expect(tableData()).not.toBe(dataAfterMount)
    expect(tableData().length).toBe(3)
    expect(wrapper.text()).toContain('步骤数：3')
    wrapper.unmount()
    vi.useRealTimers()
  })

  it('签名相同（步数与末步 id 不变）则不替换 stepList：引用相等 + 零重渲染', async () => {
    vi.useFakeTimers()
    const wrapper = await mountView()
    const tableData = () => wrapper.findComponent(ElTable).props('data')
    const dataAfterMount = tableData()
    // 同签名新数组：2 步、末步 id=2，但首步 value 已漂移（若被替换 DOM 必然变更）
    getRecordSteps.mockResolvedValue({
      data: { results: [
        { id: 1, seq: 1, action: 'open', method: '', value: 'https://DRIFTED.example.com', input_value: '', element: null, element_name: '' },
        { id: 2, seq: 2, action: 'click', method: 'css selector', value: '#submit', input_value: '', element: 5, element_name: 'submit_btn' },
      ], total: 2 },
    })
    await vi.advanceTimersByTimeAsync(2100)   // 取回新数组
    await vi.advanceTimersByTimeAsync(400)    // 落窗 trailing 边比对签名 → 跳过
    expect(tableData()).toBe(dataAfterMount)  // 引用相等：零重渲染
    expect(wrapper.text()).not.toContain('DRIFTED')
    wrapper.unmount()
    vi.useRealTimers()
  })

  it('非轮询路径（删除步骤后刷新）保持立即应用，不经防抖', async () => {
    // PBI-05-FE：手动刷新按钮消亡，非轮询路径改由「删除步骤 → fetchSteps」驱动验证同一防抖旁路语义
    vi.useFakeTimers()
    vi.spyOn(ElMessageBox, 'confirm').mockResolvedValue(true)
    const wrapper = await mountView()
    const tableData = () => wrapper.findComponent(ElTable).props('data')
    const dataAfterMount = tableData()
    getRecordSteps.mockResolvedValue({
      data: { results: [
        { id: 2, seq: 2, action: 'click', method: 'css selector', value: '#submit', input_value: '', element: 5, element_name: 'submit_btn' },
      ], total: 1 },
    })
    const delBtn = wrapper.findAll('button').find((b) => b.text() === '删除')
    await delBtn.trigger('click')
    await flushPromises()
    expect(deleteRecordStep).toHaveBeenCalledWith(1)
    expect(tableData()).not.toBe(dataAfterMount)   // 立即替换，无 300ms 等待
    expect(tableData().length).toBe(1)
    wrapper.unmount()
    vi.useRealTimers()
  })
})

describe('SessionWorkbench 键盘可达性（#66）', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
    localStorage.clear()
    getRecordSession.mockResolvedValue({ data: structuredClone(mocks.mockSessionStopped) })
    getRecordSteps.mockResolvedValue(structuredClone(mocks.mockSteps))
  })

  it('已保存用例溯源链接可聚焦（tabindex=0）且 Enter 跳转用例页', async () => {
    getRecordSession.mockResolvedValue({
      data: { ...structuredClone(mocks.mockSessionStopped), bound_case: 42, bound_case_name: '登录流程' },
    })
    const wrapper = await mountView()
    const link = wrapper.find('.bound-case-link')
    expect(link.exists()).toBe(true)
    expect(link.attributes('tabindex')).toBe('0')
    await link.trigger('keydown.enter')
    await flushPromises()
    expect(testRouter.currentRoute.value.path).toBe('/ui-auto/projects/1/cases')
    wrapper.unmount()
  })

  it('「加载更多」条可聚焦（tabindex=0）且 Enter 等效点击追加 40 行', async () => {
    getRecordSteps.mockResolvedValue({
      data: {
        results: Array.from({ length: 130 }, (_, i) => ({
          id: i + 1, seq: i + 1, action: 'click', method: 'css selector',
          value: `#btn-${i + 1}`, input_value: '', element: null, element_name: '',
        })),
        total: 130,
      },
    })
    const wrapper = await mountView()
    const bar = () => wrapper.find('.lazy-load-bar')
    expect(wrapper.findAll('.el-table__row').length).toBe(80)
    expect(bar().attributes('tabindex')).toBe('0')
    await bar().trigger('keydown.enter')
    expect(wrapper.findAll('.el-table__row').length).toBe(120)
    wrapper.unmount()
  })

})

// US-AGENT-03 PBI-05：WS 优先推送 + 连续失败降级既有轮询
describe('SessionWorkbench WS 推送', () => {
  const wsSteps = {
    data: {
      results: [
        { id: 1, seq: 1, action: 'open', method: '', value: 'https://example.com', input_value: '', element: null, element_name: '' },
        { id: 2, seq: 2, action: 'click', method: 'css selector', value: '#submit', input_value: '', element: 5, element_name: 'submit_btn' },
      ],
      total: 2,
    },
  }

  const wsClientOf = (prefix) => [...wsMock.clients].reverse()
    .find((client) => String(client.options.path).startsWith(prefix))

  const seqTexts = (wrapper) => wrapper
    .findAll('.list-card .el-table__body-wrapper .el-table__row')
    .map((row) => row.find('.seq-cell').text().trim())

  const stepPayload = (seq, value) => ({
    type: 'session_step',
    payload: { session_id: 1, seq, action: 'click', locator: { method: 'css selector', value }, value: '' },
  })

  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
    // 本组只验证 Agent 会话：服务端仅对 Agent 步骤做 WS 广播。
    getRecordSession.mockResolvedValue({
      data: structuredClone({ ...mocks.mockSessionRecording, agent: 9, agent_name: 'Agent-9' }),
    })
    getRecordSteps.mockResolvedValue(structuredClone(wsSteps))
    getActiveDebug.mockResolvedValue({ data: { debug_id: null } })
  })

  it('recording 时订阅 /ws/record/{sid}/，停录后断开', async () => {
    vi.spyOn(ElMessageBox, 'confirm').mockResolvedValue(true)
    const wrapper = await mountView()
    const recordClients = wsMock.clients.filter((c) => String(c.options.path).startsWith('/ws/record/'))
    expect(recordClients).toHaveLength(1)   // 挂载 + 状态 watcher 不重复建连
    const client = wsClientOf('/ws/record/')
    expect(client.options.path).toBe('/ws/record/1/')
    expect(client.connect).toHaveBeenCalledTimes(1)

    getRecordSession.mockResolvedValue({ data: structuredClone(mocks.mockSessionStopped) })
    await wrapper.findAll('button').find((b) => b.text().includes('停止录制')).trigger('click')
    await flushPromises()
    expect(client.close).toHaveBeenCalled()
    wrapper.unmount()
  })

  it('平台本地录制不订阅 /ws/record/，继续使用轮询', async () => {
    getRecordSession.mockResolvedValue({ data: structuredClone(mocks.mockSessionRecording) })
    const wrapper = await mountView()
    await flushPromises()

    expect(wsMock.clients.filter(
      (c) => String(c.options.path).startsWith('/ws/record/'))).toHaveLength(0)
    // 本地会话没有服务端 session_step 广播，轮询必须保留。
    expect(getRecordSteps).toHaveBeenCalled()
    wrapper.unmount()
  })

  it('session_step 按 seq 追加并按 seq 防重', async () => {
    const wrapper = await mountView()
    const client = wsClientOf('/ws/record/')
    expect(wrapper.text()).toContain('步骤数：2')

    client.options.onMessage(stepPayload(3, '#ok'))
    await flushPromises()
    expect(wrapper.text()).toContain('#ok')
    expect(wrapper.text()).toContain('步骤数：3')

    client.options.onMessage(stepPayload(3, '#ok'))
    await flushPromises()
    expect(wrapper.text()).toContain('步骤数：3')
    expect(wrapper.findAll('.list-card .el-table__body-wrapper .el-table__row')).toHaveLength(3)
    wrapper.unmount()
  })

  it('乱序到达按 seq 重排（重排后行序与快照一致，不丢不重）', async () => {
    const wrapper = await mountView()
    const client = wsClientOf('/ws/record/')

    client.options.onMessage(stepPayload(4, '#four'))
    client.options.onMessage(stepPayload(3, '#three'))
    await flushPromises()

    expect(seqTexts(wrapper)).toEqual(['1', '2', '3', '4'])
    expect(wrapper.text()).toContain('#four')

    // 重连回切：服务端快照已含 WS 追加步骤，对齐后不重复
    client.options.onOpen()
    await flushPromises()
    expect(seqTexts(wrapper)).toEqual(['1', '2', '3', '4'])
    wrapper.unmount()
  })

  it('WS 成功即停轮询；连续失败 3 次降级 2s 轮询，恢复后回切', async () => {
    vi.useFakeTimers()
    const wrapper = await mountView()
    const client = wsClientOf('/ws/record/')

    client.options.onOpen()
    await flushPromises()
    const afterOpen = getRecordSteps.mock.calls.length
    vi.advanceTimersByTime(2100)
    await flushPromises()
    expect(getRecordSteps.mock.calls.length).toBe(afterOpen)   // WS 正常：无轮询

    client.options.onClose({ code: 1006, failCount: 1 })
    client.options.onClose({ code: 1006, failCount: 2 })
    await flushPromises()
    expect(getRecordSteps.mock.calls.length).toBe(afterOpen)   // 未达阈值不降级

    client.options.onClose({ code: 1006, failCount: 3 })
    await flushPromises()
    const degraded = getRecordSteps.mock.calls.length
    vi.advanceTimersByTime(2100)
    await flushPromises()
    expect(getRecordSteps.mock.calls.length).toBeGreaterThan(degraded)  // 降级轮询接管

    client.options.onOpen()
    await flushPromises()
    const recovered = getRecordSteps.mock.calls.length
    vi.advanceTimersByTime(2100)
    await flushPromises()
    expect(getRecordSteps.mock.calls.length).toBe(recovered)   // 回切后停轮询

    vi.useRealTimers()
    wrapper.unmount()
  })

  it('WS 4403 鉴权拒绝：不降级成 2s 轮询（含已有失败计数场景）', async () => {
    vi.useFakeTimers()
    const wrapper = await mountView()
    const client = wsClientOf('/ws/record/')

    client.options.onClose({ code: 1006, failCount: 1 })
    client.options.onClose({ code: 1006, failCount: 2 })
    await flushPromises()

    const before = getRecordSteps.mock.calls.length
    client.options.onClose({ code: 4403, failCount: 3 })
    await flushPromises()
    vi.advanceTimersByTime(6200)
    await flushPromises()

    expect(getRecordSteps.mock.calls.length).toBe(before)  // 4403 后不再轮询
    vi.useRealTimers()
    wrapper.unmount()
  })

  it('session_closed 触发 fetchSession/fetchSteps 并断开 WS', async () => {
    const wrapper = await mountView()
    const client = wsClientOf('/ws/record/')
    const sessionCalls = getRecordSession.mock.calls.length
    const stepCalls = getRecordSteps.mock.calls.length
    getRecordSession.mockResolvedValue({ data: structuredClone(mocks.mockSessionStopped) })

    client.options.onMessage({ type: 'session_closed', payload: { session_id: 1 } })
    await flushPromises()

    expect(getRecordSession.mock.calls.length).toBeGreaterThan(sessionCalls)
    expect(getRecordSteps.mock.calls.length).toBeGreaterThan(stepCalls)
    expect(client.close).toHaveBeenCalled()
    expect(wrapper.text()).toContain('已停止')
    wrapper.unmount()
  })

  it('session_error 提示异常并刷新会话与步骤', async () => {
    const errorSpy = vi.spyOn(ElMessage, 'error')
    const wrapper = await mountView()
    const client = wsClientOf('/ws/record/')

    client.options.onMessage({ type: 'session_error', payload: { message: '会话缓冲溢出' } })
    await flushPromises()

    expect(errorSpy).toHaveBeenCalledWith('会话缓冲溢出')
    expect(client.close).toHaveBeenCalled()
    wrapper.unmount()
  })

  it('debug 订阅 /ws/debug/{sid}/：step_highlight 高亮并滚动当前步骤行', async () => {
    getRecordSession.mockResolvedValue({ data: structuredClone(mocks.mockSessionStopped) })
    getDebugStatus.mockResolvedValue({
      data: {
        debug_id: 7, status: 'ready', cursor: 0, running_continuous: false,
        paused: true, page_url: 'https://example.com/login', created_at: '2026-01-01T00:00:00',
        results: [],
      },
    })
    const wrapper = await mountView()
    await wrapper.findAll('button').find((b) => b.text().includes('单步 debug')).trigger('click')
    await flushPromises()

    const debugClient = wsClientOf('/ws/debug/')
    expect(debugClient).toBeTruthy()
    expect(debugClient.options.path).toBe('/ws/debug/1/')

    debugClient.options.onMessage({ type: 'step_highlight', payload: { session_id: 1, step_seq: 2, status: 'running' } })
    await flushPromises()

    const highlighted = wrapper.findAll('.ws-highlight-row')
    expect(highlighted).toHaveLength(1)
    expect(highlighted[0].find('.seq-cell').text().trim()).toBe('2')
    wrapper.unmount()
  })

  it('卸载时关闭录制 WS', async () => {
    const wrapper = await mountView()
    const client = wsClientOf('/ws/record/')
    wrapper.unmount()
    expect(client.close).toHaveBeenCalled()
  })
})

describe('SessionWorkbench 文件产物（PR-3）', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
    getRecordSession.mockResolvedValue({ data: structuredClone(mocks.mockSessionStopped) })
    getRecordSteps.mockResolvedValue(structuredClone(mocks.mockSteps))
    downloadArtifact.mockResolvedValue(new Blob(['artifact']))
    getSessionFileArtifacts.mockResolvedValue({
      data: {
        results: [
          {
            id: 1, name: 'uploaded_data.csv', action: 'upload', size: 0,
            sha256: '', ref: '', created_at: '2026-10-01T10:00:00',
            skipped: false, reason: '',
          },
          {
            id: 2, name: 'export_report.pdf', action: 'download', size: 1048576,
            sha256: 'b'.repeat(64), ref: 'downloads/1/export_report.pdf',
            created_at: '2026-10-01T10:05:00', skipped: false, reason: '',
          },
          {
            id: 3, name: 'big.iso', action: 'download', size: 0,
            sha256: '', ref: '', created_at: '2026-10-01T10:06:00',
            skipped: true, reason: '超出留存上限，仅记录不落盘',
          },
        ],
        count: 3,
      },
    })
  })

  const openDrawer = async () => {
    const wrapper = await mountView()
    const btn = wrapper.findAll('button').find((b) => b.text().includes('文件产物'))
    expect(btn).toBeTruthy()
    await btn.trigger('click')
    await flushPromises()
    return wrapper
  }

  it('「文件产物」按钮打开抽屉：upload 显示文件名、download 显示绝对路径下载链接', async () => {
    const wrapper = await openDrawer()
    expect(getSessionFileArtifacts).toHaveBeenCalledWith(1)

    const text = wrapper.text()
    expect(text).toContain('uploaded_data.csv')
    expect(text).toContain('export_report.pdf')
    expect(text).toContain('未留存')

    const link = wrapper.find('a.artifact-link')
    expect(link.exists()).toBe(true)
    expect(link.attributes('href')).toBe('/api/v1/ui/projects/1/artifacts/downloads/1/export_report.pdf/')
    expect(link.text()).toBe('下载')
    wrapper.unmount()
  })

  it('点击下载链接：410 提示「产物已过期清理」', async () => {
    const errorSpy = vi.spyOn(ElMessage, 'error').mockImplementation(() => {})
    downloadArtifact.mockRejectedValue(Object.assign(new Error('410'), {
      response: { status: 410, data: { message: '产物已过期清理' } },
    }))
    const wrapper = await openDrawer()

    await wrapper.find('a.artifact-link').trigger('click')
    await flushPromises()

    expect(downloadArtifact).toHaveBeenCalledWith(1, 'downloads/1/export_report.pdf')
    expect(errorSpy).toHaveBeenCalledWith('产物已过期清理')
    wrapper.unmount()
  })
})

describe('SessionWorkbench 步骤编辑器中文化（US-ELEM-04）', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
  })

  const clickRow = {
    id: 3, seq: 1, action: 'click', method: 'css selector', value: '#submit',
    input_value: '', label: '', element: null, element_name: '', locator_desc: 'ID「submit」',
    locators: [{ method: 'css selector', value: '#submit' }], extra: {},
  }

  const openEditOverlay = async (wrapper) => {
    const editBtn = wrapper.findAll('button').find((b) => b.text() === '编辑')
    await editBtn.trigger('click')
    await flushPromises()
    return wrapper.findAll('.el-overlay-dialog')
      .find((o) => o.attributes('aria-label') === '编辑步骤')
  }

  it('F1/V1：动作从只读文本改为中文下拉，切换后保存载荷携带英文 action（存储红线）', async () => {
    getRecordSteps.mockResolvedValue({ data: { results: [structuredClone(clickRow)], total: 1 } })
    const wrapper = await mountView()
    const overlay = await openEditOverlay(wrapper)
    const actionSelect = overlay.findAllComponents({ name: 'ElSelect' })[0]
    expect(actionSelect.classes()).toContain('edit-action-select')
    actionSelect.vm.$emit('update:modelValue', 'dblclick')
    await flushPromises()
    const saveBtn = overlay.findAll('button').find((b) => b.text() === '保存')
    await saveBtn.trigger('click')
    await flushPromises()
    expect(updateRecordStep).toHaveBeenCalledWith(3, expect.objectContaining({ action: 'dblclick' }))
  })

  it('F2 绑定态：显示元素名 tag + 换绑入口，不显示「绑定到元素库」', async () => {
    getRecordSteps.mockResolvedValue({
      data: {
        results: [{ ...structuredClone(clickRow), element: 5, element_name: 'submit_btn', locator_desc: 'submit_btn' }],
        total: 1,
      },
    })
    const wrapper = await mountView()
    const overlay = await openEditOverlay(wrapper)
    const tag = overlay.find('.locator-bound-tag')
    expect(tag.exists()).toBe(true)
    expect(tag.text()).toContain('submit_btn')
    expect(overlay.find('.rebind-btn').exists()).toBe(true)
    expect(overlay.find('.bind-element-btn').exists()).toBe(false)
  })

  it('F2 未绑定态：显示 locator_desc 人话描述 + 「绑定到元素库」按钮', async () => {
    getRecordSteps.mockResolvedValue({ data: { results: [structuredClone(clickRow)], total: 1 } })
    const wrapper = await mountView()
    const overlay = await openEditOverlay(wrapper)
    expect(overlay.find('.locator-desc').text()).toBe('ID「submit」')
    expect(overlay.find('.bind-element-btn').exists()).toBe(true)
    expect(overlay.find('.locator-bound-tag').exists()).toBe(false)
  })

  it('F2/N2：「绑定到元素库」唯一命中——A5 单步模式携带 step_id，绑定成功转绑定态', async () => {
    getRecordSteps.mockResolvedValue({ data: { results: [structuredClone(clickRow)], total: 1 } })
    matchRecordElements.mockResolvedValue({
      data: {
        step_id: 3, bound: true,
        exact: [{ id: 9, name: '保存按钮', method: 'css selector', value: '#save', disabled: false }],
        suggestions: [],
      },
    })
    const wrapper = await mountView()
    const overlay = await openEditOverlay(wrapper)
    await overlay.find('.bind-element-btn').trigger('click')
    await flushPromises()
    expect(matchRecordElements).toHaveBeenCalledWith(1, true, null, 3)
    expect(overlay.find('.locator-bound-tag').text()).toContain('保存按钮')
  })

  it('F2/E3：零精确命中展开相似建议列表，disabled 项置灰「已停用」不可选', async () => {
    getRecordSteps.mockResolvedValue({ data: { results: [structuredClone(clickRow)], total: 1 } })
    matchRecordElements.mockResolvedValue({
      data: {
        step_id: 3, bound: false, exact: [],
        suggestions: [
          { element_id: 7, element_name: '保存按钮', method: 'css selector', value: '#save', disabled: false, similarity: 0.82 },
          { element_id: 8, element_name: '旧保存钮', method: 'css selector', value: '#save-old', disabled: true, similarity: 0.61 },
        ],
      },
    })
    const wrapper = await mountView()
    const overlay = await openEditOverlay(wrapper)
    await overlay.find('.bind-element-btn').trigger('click')
    await flushPromises()
    const items = overlay.findAll('.bind-candidates .suggest-item')
    expect(items).toHaveLength(2)
    expect(items[0].text()).toContain('保存按钮')
    expect(items[1].classes()).toContain('is-disabled')
    expect(items[1].text()).toContain('已停用')
    // disabled 项点击不落绑
    await items[1].trigger('click')
    await flushPromises()
    expect(updateRecordStep).not.toHaveBeenCalled()
    // 正常项点击走既有 A2 PATCH element
    await items[0].trigger('click')
    await flushPromises()
    expect(updateRecordStep).toHaveBeenCalledWith(3, { element: 7 })
  })

  it('F3/V3：高级展开默认折叠，技术定位值（method/value/候选链）在折叠区内透出', async () => {
    getRecordSteps.mockResolvedValue({ data: { results: [structuredClone(clickRow)], total: 1 } })
    const wrapper = await mountView()
    const overlay = await openEditOverlay(wrapper)
    const advanced = overlay.find('.edit-advanced')
    expect(advanced.exists()).toBe(true)
    const wrap = overlay.find('.edit-advanced .el-collapse-item__wrap')
    expect(wrap.attributes('style')).toContain('display: none')
    const valueInput = overlay.find('.edit-advanced input[placeholder*="login-btn"]')
    expect(valueInput.element.value).toBe('#submit')
    expect(overlay.find('.edit-advanced .locators-raw').exists()).toBe(true)
  })

  it('F4/V4：换绑选择器 A6 搜索列表渲染，disabled 元素置灰「已停用」不可选，正常项点击换绑', async () => {
    getRecordSteps.mockResolvedValue({
      data: {
        results: [{ ...structuredClone(clickRow), element: 5, element_name: 'submit_btn', locator_desc: 'submit_btn' }],
        total: 1,
      },
    })
    getElements.mockResolvedValue({
      data: {
        results: [
          { id: 5, name: 'submit_btn', method: 'css selector', value: '#submit', disabled: false },
          { id: 6, name: 'legacy_btn', method: 'css selector', value: '#legacy', disabled: true },
        ],
        total: 2,
      },
    })
    const wrapper = await mountView()
    const overlay = await openEditOverlay(wrapper)
    await overlay.find('.rebind-btn').trigger('click')
    await flushPromises()
    // 换绑对话框 append-to-body teleport 到 document.body（嵌套对话框层级正确性），
    // wrapper 树内查不到——经 document 取原生节点再包 DOMWrapper
    const rebindEl = [...document.querySelectorAll('.el-overlay-dialog')]
      .find((o) => o.getAttribute('aria-label') === '换绑元素')
    expect(rebindEl).toBeTruthy()
    const rebind = new DOMWrapper(rebindEl)
    const items = rebind.findAll('.suggest-item')
    expect(items).toHaveLength(2)
    expect(items[1].classes()).toContain('is-disabled')
    expect(items[1].text()).toContain('已停用')
    // disabled 项点击不换绑
    await items[1].trigger('click')
    await flushPromises()
    expect(updateRecordStep).not.toHaveBeenCalled()
    // 正常项点击走 A2 PATCH element 换绑
    await items[0].trigger('click')
    await flushPromises()
    expect(updateRecordStep).toHaveBeenCalledWith(3, { element: 5 })
  })

  it('审查修复：dialog 系统动作保存——载荷不携带 action（后端 choices 不收 dialog，防 400 回归）', async () => {
    const dialogRow = {
      id: 4, seq: 1, action: 'dialog', method: '', value: 'accept',
      input_value: '', label: '', element: null, element_name: '', locator_desc: '',
      locators: [], extra: { type: 'confirm', message: '确定吗', action: 'accept' },
    }
    getRecordSteps.mockResolvedValue({ data: { results: [dialogRow], total: 1 } })
    const wrapper = await mountView()
    const overlay = await openEditOverlay(wrapper)
    await overlay.findAll('button').find((b) => b.text() === '保存').trigger('click')
    await flushPromises()
    expect(updateRecordStep).toHaveBeenCalled()
    expect(updateRecordStep.mock.calls[0][1]).not.toHaveProperty('action')
    wrapper.unmount()
  })

  it('审查修复：高级展开透出 frame 链（extra.frame_chain 只读，method/value/locators/frame_chain 补齐）', async () => {
    getRecordSteps.mockResolvedValue({
      data: {
        results: [{ ...structuredClone(clickRow), extra: { frame_chain: ['iframe#editor', 'iframe.inner'] } }],
        total: 1,
      },
    })
    const wrapper = await mountView()
    const overlay = await openEditOverlay(wrapper)
    expect(overlay.find('.edit-advanced').text()).toContain('iframe#editor → iframe.inner')
    wrapper.unmount()
  })

  it('审查修复：保存面板源码区展开时「绑定到元素库」成功触发防抖重生成', async () => {
    getRecordSession.mockResolvedValue({ data: structuredClone(mocks.mockSessionStopped) })
    getRecordSteps.mockResolvedValue({ data: { results: [structuredClone(clickRow)], total: 1 } })
    generateScript.mockResolvedValue({
      data: { script: 'def run(page):\n    pass', step_count: 1, element_linked: 0, warnings: [], step_map: [] },
    })
    matchRecordElements.mockResolvedValue({
      data: {
        step_id: 3, bound: true,
        exact: [{ id: 9, name: '保存按钮', method: 'css selector', value: '#save', disabled: false }],
        suggestions: [],
      },
    })
    const wrapper = await mountView()
    // PBI-05-FE：源码区收进保存面板折叠区——切保存 Tab 并展开（展开即生成一次）
    await wrapper.findAll('.panel-tabs .el-tabs__item').find((t) => t.text() === '保存').trigger('click')
    await flushPromises()
    await wrapper.find('.save-panel .source-toggle').trigger('click')
    await flushPromises()
    expect(generateScript).toHaveBeenCalledTimes(1)
    const overlay = await openEditOverlay(wrapper)
    await overlay.find('.bind-element-btn').trigger('click')
    await flushPromises()
    // 防抖 500ms 窗口内不立即重生成
    expect(generateScript).toHaveBeenCalledTimes(1)
    await new Promise((r) => setTimeout(r, 600))
    await flushPromises()
    expect(generateScript).toHaveBeenCalledTimes(2)
    wrapper.unmount()
  })
})

describe('SessionWorkbench 试跑载荷与状态签恢复（US-SESSION-01 修复回归）', () => {
  const passwordScript = "def run(page):\n    page.locator('#pwd').fill('{{SECRET:登录密码}}')\n"
  const maskedStep = { id: 2, seq: 2, action: 'input', method: 'css selector', value: '#pwd', input_value: '***', element: null, element_name: '' }
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
    sessionStorage.clear()
    getRecordSession.mockResolvedValue({ data: structuredClone(mocks.mockSessionStopped) })
    getRecordSteps.mockResolvedValue(structuredClone(mocks.mockSteps))
    getLatestDryRun.mockResolvedValue({ data: null })
    generateScript.mockResolvedValue({
      data: {
        script: '"""\n录制生成脚本\n"""\ndef run(page, client=None):\n    page.goto("https://example.com")\n    return True\n',
        step_count: 2, element_linked: 1, unique_fields: [], warnings: [],
      },
    })
    dryRunSession.mockResolvedValue({ data: { run_id: 555 } })
  })

  it('连续跑提交带脚本（保存面板改过的源码参与试跑）；无掩码步不带 secrets', async () => {
    const wrapper = await mountView()
    await wrapper.find('.run-start-btn').trigger('click')
    await flushPromises()
    expect(dryRunSession).toHaveBeenCalledWith(1, {
      script: expect.stringContaining('def run(page, client=None)'),
    })
    wrapper.unmount()
  })

  it('掩码步：敏感值窗确认后 secrets 随脚本一次传输并暂存本机（BR-6/O10①）', async () => {
    generateScript.mockResolvedValue({ data: { script: passwordScript } })
    getRecordSteps.mockResolvedValue({
      data: {
        results: [
          { id: 1, seq: 1, action: 'open', method: '', value: 'https://example.com', input_value: '', element: null, element_name: '' },
          { id: 2, seq: 2, action: 'input', method: 'css selector', value: '#pwd', input_value: '***', element: null, element_name: '' },
        ],
        total: 2,
      },
    })
    const promptSpy = vi.spyOn(ElMessageBox, 'prompt').mockResolvedValue({ value: 'pw123' })
    const wrapper = await mountView()
    await wrapper.find('.run-start-btn').trigger('click')
    await flushPromises()
    expect(promptSpy).toHaveBeenCalled()
    expect(dryRunSession).toHaveBeenCalledWith(1, {
      script: expect.any(String),
      secrets: { 登录密码: 'pw123' },
    })
    expect(sessionStorage.getItem('case_secret_1')).toBe('pw123')
    promptSpy.mockRestore()
    wrapper.unmount()
  })

  it('掩码步：取消敏感值窗不发起试跑', async () => {
    generateScript.mockResolvedValue({ data: { script: passwordScript } })
    getRecordSteps.mockResolvedValue({
      data: {
        results: [
          { id: 1, seq: 1, action: 'open', method: '', value: 'https://example.com', input_value: '', element: null, element_name: '' },
          { id: 2, seq: 2, action: 'input', method: 'css selector', value: '#pwd', input_value: '***', element: null, element_name: '' },
        ],
        total: 2,
      },
    })
    const promptSpy = vi.spyOn(ElMessageBox, 'prompt').mockRejectedValue(new Error('cancel'))
    const wrapper = await mountView()
    await wrapper.find('.run-start-btn').trigger('click')
    await flushPromises()
    expect(promptSpy).toHaveBeenCalled()
    expect(dryRunSession).not.toHaveBeenCalled()
    promptSpy.mockRestore()
    wrapper.unmount()
  })

  it('录制步仍有掩码但当前脚本已移除密码行时，试跑不发送旧暂存值', async () => {
    getRecordSteps.mockResolvedValue({ data: { results: [maskedStep], total: 1 } })
    sessionStorage.setItem('case_secret_1', 'fixture-only-previous-run')
    const promptSpy = vi.spyOn(ElMessageBox, 'prompt')
    const wrapper = await mountView()
    await wrapper.get('.run-start-btn').trigger('click')
    await flushPromises()
    expect(dryRunSession).toHaveBeenCalledWith(1, { script: expect.stringContaining('page.goto') })
    expect(promptSpy).not.toHaveBeenCalled()
    promptSpy.mockRestore()
    wrapper.unmount()
  })

  it('状态签持久口径：重进页面按会话恢复最近一次试跑结论（无需再点）', async () => {
    getLatestDryRun.mockResolvedValue({
      data: { run_id: 556, status: 'success', total: 2, passed: 2, failed: 0,
              steps: [], error: '', failure_screenshot: '' },
    })
    const wrapper = await mountView()
    await flushPromises()
    expect(wrapper.find('.verify-run-result').exists()).toBe(true)
    expect(wrapper.find('.verify-run-result').text()).toContain('验证通过')
    expect(wrapper.find('.verify-run-result').text()).toContain('试跑 #556')
    expect(dryRunSession).not.toHaveBeenCalled()
    wrapper.unmount()
  })
})
