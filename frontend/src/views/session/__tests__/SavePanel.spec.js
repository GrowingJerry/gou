import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { enableAutoUnmount, flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { createRouter, createWebHistory } from 'vue-router'
import ElementPlus, { ElMessageBox } from 'element-plus'

import SessionWorkbench from '../SessionWorkbench.vue'

// US-SESSION-01 PBI-05-FE：保存面板（试跑状态条三态 / 三模式保存 / 前置用例 / 敏感值 /
// 脚本源码折叠区双向联动 / 400 行内透出 / 消亡项断言）。
// 整壳挂载：跨 Tab 共享试跑状态与消亡入口断言必须走壳；脚手架同 VerifyPanel.spec。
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
  applyScript, dryRunSession, generateScript, getCase, getCases, getDryRunStatus,
  getLatestDryRun, getRecordSession, getRecordSteps, saveAsCase, updateRecordStep,
} from '@/api/uiAuto'

const mocks = vi.hoisted(() => ({
  mockSessionStopped: {
    id: 1, name: '登录流程录制', host: 'https://example.com',
    status: 'stopped', project: 1, step_count: 2,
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
  // 带 step_map 的生成结果：step1→行 2，step2→行 3（1-based，含头注释偏移由后端口径保证，此处只保证映射形状）
  mockGenerated: {
    data: {
      script: '# 录制生成脚本\ndef run(page):\n    page.goto("https://example.com")\n    page.click("#submit")\n    return True\n',
      step_count: 2, element_linked: 1, unique_fields: [], warnings: [],
      step_map: [
        { step_id: 1, seq: 1, start_line: 3, end_line: 3 },
        { step_id: 2, seq: 2, start_line: 4, end_line: 4 },
      ],
    },
  },
}))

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
  generateScript: vi.fn().mockResolvedValue(structuredClone(mocks.mockGenerated)),
  applyScript: vi.fn().mockResolvedValue({
    data: { case_id: 42, case_name: '登录流程', script_name: 'recorded_1_42.py', script_size: 128 },
  }),
  saveAsCase: vi.fn().mockResolvedValue({
    data: { case_id: 42, case_name: '登录流程', script_name: 'recorded_1_42.py', script_size: 128 },
  }),
  getCases: vi.fn().mockResolvedValue({
    data: { results: [{ id: 42, name: '登录流程', script_name: '' }, { id: 7, name: '前置A', script_name: 'a.py' }], total: 2 },
  }),
  getCase: vi.fn().mockResolvedValue({
    data: { id: 42, name: '登录流程', pre_cases: [7], pre_case_items: [{ id: 7, name: '前置A' }] },
  }),
  submitAITask: vi.fn().mockResolvedValue({ data: { task_id: 999, status: 'queued' } }),
  getAITask: vi.fn().mockResolvedValue({ data: { id: 999, status: 'success', output_script: 'def run(page):\n    return True\n', error: '' } }),
  getAITaskBySession: vi.fn().mockResolvedValue({ data: null }),
  dryRunSession: vi.fn().mockResolvedValue({ data: { run_id: 555 } }),
  getLatestDryRun: vi.fn().mockResolvedValue({ data: null }),
  getDryRunStatus: vi.fn().mockResolvedValue({
    data: { run_id: 555, status: 'success', total: 2, passed: 2, failed: 0,
            steps: [
              { seq: 1, action: 'open', action_label: '打开页面', target: 'https://example.com', result: '成功', ok: true, screenshot: '', time: '10:00:00' },
              { seq: 2, action: 'click', action_label: '点击', target: '#submit', result: '成功', ok: true, screenshot: '', time: '10:00:01' },
            ],
            error: '', failure_screenshot: '' },
  }),
  repickStep: vi.fn().mockResolvedValue({ data: { repick_id: 88 } }),
  getRepickStatus: vi.fn().mockResolvedValue({ data: { status: 'waiting' } }),
  confirmRepick: vi.fn().mockResolvedValue({ message: '步骤定位已回填', data: {} }),
  cancelRepick: vi.fn().mockResolvedValue({ data: { status: 'cancelled' } }),
  abandonRerecord: vi.fn().mockResolvedValue({ data: { bound_case: null } }),
  getSessionFileArtifacts: vi.fn().mockResolvedValue({ data: { results: [], count: 0 } }),
  getArtifactUrl: (projectId, artifactRef) => `/api/v1/ui/projects/${projectId}/artifacts/${artifactRef}/`,
  downloadArtifact: vi.fn().mockResolvedValue(new Blob(['artifact'])),
}))

const defaultDryRunSuccess = () => ({
  data: { run_id: 555, status: 'success', total: 2, passed: 2, failed: 0,
          steps: [
            { seq: 1, action: 'open', action_label: '打开页面', target: 'https://example.com', result: '成功', ok: true, screenshot: '', time: '10:00:00' },
            { seq: 2, action: 'click', action_label: '点击', target: '#submit', result: '成功', ok: true, screenshot: '', time: '10:00:01' },
          ],
          error: '', failure_screenshot: '' },
})

// vi.clearAllMocks 只清调用记录、不清实现：用例内覆盖过实现的 API 必须在每个用例前复位默认实现，
// 否则 bound 会话 / failed 试跑 / 400 拒绝会泄漏进后续用例。
beforeEach(() => {
  getRecordSession.mockResolvedValue({ data: structuredClone(mocks.mockSessionStopped) })
  generateScript.mockResolvedValue(structuredClone(mocks.mockGenerated))
  getDryRunStatus.mockResolvedValue(defaultDryRunSuccess())
  saveAsCase.mockResolvedValue({
    data: { case_id: 42, case_name: '登录流程', script_name: 'recorded_1_42.py', script_size: 128 },
  })
  applyScript.mockResolvedValue({
    data: { case_id: 42, case_name: '登录流程', script_name: 'recorded_1_42.py', script_size: 128 },
  })
  getCases.mockResolvedValue({
    data: { results: [{ id: 42, name: '登录流程', script_name: '' }, { id: 7, name: '前置A', script_name: 'a.py' }], total: 2 },
  })
  getCase.mockResolvedValue({
    data: { id: 42, name: '登录流程', pre_cases: [7], pre_case_items: [{ id: 7, name: '前置A' }] },
  })
})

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

// 切到保存 Tab（Tab 切换本身也是被测接线之一）
const openSaveTab = async (wrapper) => {
  await wrapper.findAll('.panel-tabs .el-tabs__item').find((t) => t.text() === '保存').trigger('click')
  await flushPromises()
}

// 展开源码折叠区（展开即生成一次）
const openSource = async (wrapper) => {
  await wrapper.find('.save-panel .source-toggle').trigger('click')
  await flushPromises()
}

// 连续跑跑一轮到终态（getDryRunStatus 各用例按需覆盖）
const runVerifyOnce = async (wrapper) => {
  await wrapper.find('.run-start-btn').trigger('click')
  await flushPromises()
  await flushPromises()
}

const saveBtn = (wrapper) => wrapper.find('.save-submit-btn')

describe('SavePanel F13：脚本源码折叠区', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
    sessionStorage.clear()
  })

  it('默认收起不生成；展开即调 generateScript 并渲染源码面板（统计/行号槽）', async () => {
    const wrapper = await mountView()
    expect(generateScript).not.toHaveBeenCalled()
    expect(wrapper.find('.save-panel .source-body').exists()).toBe(false)
    await openSaveTab(wrapper)
    await openSource(wrapper)
    expect(generateScript).toHaveBeenCalledWith(1, { unique_input: true, include_header: true })
    const panel = wrapper.find('.save-panel .source-panel')
    expect(panel.exists()).toBe(true)
    expect(panel.text()).toContain('总步骤 2')
    expect(panel.text()).toContain('page.click("#submit")')
    // 收起：面板摘除，内容保留（再展开重新生成）
    await wrapper.find('.save-panel .source-toggle').trigger('click')
    await flushPromises()
    expect(wrapper.find('.save-panel .source-body').exists()).toBe(false)
    wrapper.unmount()
  })

  it('源码行点击定位步骤：表格行挂 source-selected-row；点表格行反向高亮源码区间', async () => {
    const wrapper = await mountView()
    await openSaveTab(wrapper)
    await openSource(wrapper)
    // 源码 → 步骤：点行 4（step_id=2）
    await wrapper.find('.save-panel .source-panel .code-line[data-line="4"]').trigger('click')
    await flushPromises()
    const rows = wrapper.findAll('.list-card .el-table__body-wrapper .el-table__row')
    expect(rows[1].classes()).toContain('source-selected-row')
    expect(rows[0].classes()).not.toContain('source-selected-row')
    // 步骤 → 源码：点第一行（step_id=1）→ 源码行 3 高亮、行 4 取消
    await rows[0].trigger('click')
    await flushPromises()
    expect(wrapper.find('.save-panel .code-line[data-line="3"]').classes()).toContain('is-selected')
    expect(wrapper.find('.save-panel .code-line[data-line="4"]').classes()).not.toContain('is-selected')
    wrapper.unmount()
  })

  it('唯一化开关切换触发重生成（unique_input=false）', async () => {
    const wrapper = await mountView()
    await openSaveTab(wrapper)
    await openSource(wrapper)
    expect(generateScript).toHaveBeenCalledTimes(1)
    await wrapper.find('.save-panel .unique-switch').trigger('click')
    await flushPromises()
    expect(generateScript).toHaveBeenCalledTimes(2)
    expect(generateScript).toHaveBeenLastCalledWith(1, { unique_input: false, include_header: true })
    wrapper.unmount()
  })

  it('编辑态：textarea 直改 scriptContent，保存 payload 取编辑后内容', async () => {
    vi.spyOn(ElMessageBox, 'confirm').mockResolvedValue(true)  // 未验证软提醒确认
    const wrapper = await mountView()
    await openSaveTab(wrapper)
    await openSource(wrapper)
    // 切编辑态
    wrapper.findAllComponents({ name: 'ElRadioGroup' })
      .find((g) => g.classes().includes('source-mode-toggle')).vm.$emit('update:modelValue', 'edit')
    await flushPromises()
    const editor = wrapper.find('.save-panel .source-editor textarea')
    expect(editor.exists()).toBe(true)
    await editor.setValue('def run(page):\n    return "edited"\n')
    await flushPromises()
    await saveBtn(wrapper).trigger('click')
    await flushPromises()
    expect(saveAsCase).toHaveBeenCalledWith(1, expect.objectContaining({
      name: '登录流程录制',
      script: 'def run(page):\n    return "edited"\n',
      pre_cases: [],
    }))
    wrapper.unmount()
  })
})

describe('SavePanel F14：前置用例', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
    sessionStorage.clear()
  })

  it('挂载即拉首页候选；远程搜索带 keyword 透传后端', async () => {
    const wrapper = await mountView()
    expect(getCases).toHaveBeenCalledWith(1, { keyword: undefined, page: 1, page_size: 50 })
    await openSaveTab(wrapper)
    await wrapper.find('.save-panel .pre-case-select input').setValue('登录')
    await new Promise((r) => setTimeout(r, 350))  // el-select remote 默认 300ms 防抖
    await flushPromises()
    expect(getCases).toHaveBeenCalledWith(1, { keyword: '登录', page: 1, page_size: 50 })
    wrapper.unmount()
  })

  it('回填模式：会话未声明前置时沿用目标用例现值（与后端 apply「未携带不改现值」同口径）', async () => {
    const wrapper = await mountView()
    await openSaveTab(wrapper)
    // 切回填模式（v-model 监听 update:modelValue）
    wrapper.findAllComponents({ name: 'ElRadioGroup' })
      .find((g) => g.classes().includes('save-mode-group')).vm.$emit('update:modelValue', 'apply')
    await flushPromises()
    // 选中目标用例 42
    const targetSelect = wrapper.findAllComponents({ name: 'ElSelect' })
      .find((s) => s.classes().includes('target-case-select'))
    targetSelect.vm.$emit('update:modelValue', 42)
    await flushPromises()
    expect(getCase).toHaveBeenCalledWith(42)
    expect(wrapper.find('.save-panel .pre-case-plan').text()).toContain('前置A')
    expect(wrapper.find('.save-panel .pre-case-default-hint').text()).toContain('沿用目标用例现值')
    wrapper.unmount()
  })

  // WP5 5.10：三模式默认都取会话 pre_cases；显式修改后不被刷新（会话轮询/切目标/切模式）覆盖
  it('回填模式：会话已声明前置时默认取会话 pre_cases，不再请求目标用例现值', async () => {
    getRecordSession.mockResolvedValue({
      data: {
        ...structuredClone(mocks.mockSessionStopped),
        pre_cases: [7],
        pre_case_items: [{ id: 7, name: '前置A' }],
      },
    })
    const confirmSpy = vi.spyOn(ElMessageBox, 'confirm').mockResolvedValue(true)
    const wrapper = await mountView()
    await openSaveTab(wrapper)
    wrapper.findAllComponents({ name: 'ElRadioGroup' })
      .find((g) => g.classes().includes('save-mode-group')).vm.$emit('update:modelValue', 'apply')
    await flushPromises()
    const targetSelect = wrapper.findAllComponents({ name: 'ElSelect' })
      .find((s) => s.classes().includes('target-case-select'))
    targetSelect.vm.$emit('update:modelValue', 42)
    await flushPromises()
    expect(getCase).not.toHaveBeenCalled()  // 会话已声明：零额外请求
    expect(wrapper.find('.save-panel .pre-case-plan').text()).toContain('前置A')
    expect(wrapper.find('.save-panel .pre-case-default-hint').text()).toContain('默认继承本会话前置')
    await saveBtn(wrapper).trigger('click')
    await flushPromises()
    expect(applyScript).toHaveBeenCalledWith(1, expect.objectContaining({
      case_id: 42,
      pre_cases: [7],
    }))
    confirmSpy.mockRestore()
    wrapper.unmount()
  })

  it('回填模式：显式修改后切目标与保存刷新都不回填，按当前选择提交', async () => {
    getRecordSession.mockResolvedValue({
      data: {
        ...structuredClone(mocks.mockSessionStopped),
        pre_cases: [7],
        pre_case_items: [{ id: 7, name: '前置A' }],
      },
    })
    // 目标 43 的现值为 [9]：显式修改后不得以它作为新基线
    getCase.mockResolvedValue({
      data: { id: 43, name: '目标B', pre_cases: [9], pre_case_items: [{ id: 9, name: '前置B' }] },
    })
    const confirmSpy = vi.spyOn(ElMessageBox, 'confirm').mockResolvedValue(true)
    const wrapper = await mountView()
    await openSaveTab(wrapper)
    wrapper.findAllComponents({ name: 'ElRadioGroup' })
      .find((g) => g.classes().includes('save-mode-group')).vm.$emit('update:modelValue', 'apply')
    await flushPromises()
    wrapper.findAllComponents({ name: 'ElSelect' })
      .find((s) => s.classes().includes('target-case-select')).vm.$emit('update:modelValue', 42)
    await flushPromises()
    const preSelect = wrapper.findAllComponents({ name: 'ElSelect' })
      .find((c) => c.classes().includes('pre-case-select'))
    await preSelect.vm.$emit('update:modelValue', [7, 9])
    await preSelect.vm.$emit('change', [7, 9])
    await flushPromises()
    expect(wrapper.find('.save-panel .pre-case-default-hint').text()).toContain('已显式修改前置')
    // 切换目标：不回填成目标现值，也不再请求用例详情
    wrapper.findAllComponents({ name: 'ElSelect' })
      .find((s) => s.classes().includes('target-case-select')).vm.$emit('update:modelValue', 43)
    await flushPromises()
    expect(getCase).not.toHaveBeenCalled()
    expect(wrapper.find('.save-panel .pre-case-default-hint').text()).toContain('已显式修改前置')
    expect(wrapper.find('.save-panel .pre-case-plan').text()).toContain('前置A')
    // 保存后壳刷新会话：仍按显式选择提交，不被会话默认值回填
    await saveBtn(wrapper).trigger('click')
    await flushPromises()
    expect(applyScript).toHaveBeenCalledWith(1, expect.objectContaining({
      case_id: 43,
      pre_cases: [7, 9],
    }))
    expect(wrapper.find('.save-panel .pre-case-default-hint').text()).toContain('已显式修改前置')
    expect(wrapper.find('.save-panel .pre-case-plan').text()).toContain('前置A')
    confirmSpy.mockRestore()
    wrapper.unmount()
  })

  it('apply→new：会话已声明前置时保持会话基线（不因回填目标/空基线清空）', async () => {
    getRecordSession.mockResolvedValue({
      data: {
        ...structuredClone(mocks.mockSessionStopped),
        pre_cases: [7],
        pre_case_items: [{ id: 7, name: '前置A' }],
      },
    })
    const wrapper = await mountView()
    await openSaveTab(wrapper)
    wrapper.findAllComponents({ name: 'ElRadioGroup' })
      .find((g) => g.classes().includes('save-mode-group')).vm.$emit('update:modelValue', 'apply')
    await flushPromises()
    expect(wrapper.find('.save-panel .pre-case-plan').text()).toContain('前置A')
    wrapper.findAllComponents({ name: 'ElRadioGroup' })
      .find((g) => g.classes().includes('save-mode-group')).vm.$emit('update:modelValue', 'new')
    await flushPromises()
    expect(wrapper.find('.save-panel .pre-case-plan').text()).toContain('前置A')
    expect(wrapper.find('.save-panel .pre-case-default-hint').text()).toContain('默认继承本会话前置')
    wrapper.unmount()
  })

  it('前置候选排除目标自身（回填模式选中 42 后选项不含 42）', async () => {
    const wrapper = await mountView()
    await openSaveTab(wrapper)
    wrapper.findAllComponents({ name: 'ElRadioGroup' })
      .find((g) => g.classes().includes('save-mode-group')).vm.$emit('update:modelValue', 'apply')
    await flushPromises()
    const targetSelect = wrapper.findAllComponents({ name: 'ElSelect' })
      .find((s) => s.classes().includes('target-case-select'))
    targetSelect.vm.$emit('update:modelValue', 42)
    await flushPromises()
    // 打开前置多选下拉：候选含「前置A」不含「登录流程」（目标自身）；只取可见 popper（隐藏 popper 带 display:none）
    await wrapper.find('.save-panel .pre-case-select').trigger('click')
    await flushPromises()
    const visiblePopper = [...document.querySelectorAll('.el-select-dropdown')]
      .find((el) => el.style.display !== 'none')
    const items = [...visiblePopper.querySelectorAll('.el-select-dropdown__item')].map((el) => el.textContent)
    expect(items.some((t) => t.includes('前置A'))).toBe(true)
    expect(items.some((t) => t.includes('登录流程'))).toBe(false)
    wrapper.unmount()
  })

  it('apply→new 切换（会话未声明前置）：目标用例现值清空不残留提交', async () => {
    const wrapper = await mountView()
    await openSaveTab(wrapper)
    wrapper.findAllComponents({ name: 'ElRadioGroup' })
      .find((g) => g.classes().includes('save-mode-group')).vm.$emit('update:modelValue', 'apply')
    await flushPromises()
    const targetSelect = wrapper.findAllComponents({ name: 'ElSelect' })
      .find((s) => s.classes().includes('target-case-select'))
    targetSelect.vm.$emit('update:modelValue', 42)
    await flushPromises()
    expect(wrapper.find('.save-panel .pre-case-plan').text()).toContain('前置A')
    // 切回新建：前置现值清空（执行链消失），保存 payload 不带残留前置
    wrapper.findAllComponents({ name: 'ElRadioGroup' })
      .find((g) => g.classes().includes('save-mode-group')).vm.$emit('update:modelValue', 'new')
    await flushPromises()
    expect(wrapper.find('.save-panel .pre-case-plan').exists()).toBe(false)
    const confirmSpy = vi.spyOn(ElMessageBox, 'confirm').mockResolvedValue(true)
    await saveBtn(wrapper).trigger('click')
    await flushPromises()
    expect(saveAsCase).toHaveBeenCalledWith(1, expect.objectContaining({ pre_cases: [] }))
    confirmSpy.mockRestore()
    wrapper.unmount()
  })

  it('已选前置不在当前搜索结果时名册补项回显（候选仍可取下拉见名，非裸 id）', async () => {
    // 目标 42 带前置 7（前置A），但搜索结果只回 42（不含 7）
    getCases.mockResolvedValue({
      data: { results: [{ id: 42, name: '登录流程', script_name: '' }], total: 1 },
    })
    const wrapper = await mountView()
    await openSaveTab(wrapper)
    wrapper.findAllComponents({ name: 'ElRadioGroup' })
      .find((g) => g.classes().includes('save-mode-group')).vm.$emit('update:modelValue', 'apply')
    await flushPromises()
    const targetSelect = wrapper.findAllComponents({ name: 'ElSelect' })
      .find((s) => s.classes().includes('target-case-select'))
    targetSelect.vm.$emit('update:modelValue', 42)
    await flushPromises()
    await wrapper.find('.save-panel .pre-case-select').trigger('click')
    await flushPromises()
    const visiblePopper = [...document.querySelectorAll('.el-select-dropdown')]
      .find((el) => el.style.display !== 'none')
    const items = [...visiblePopper.querySelectorAll('.el-select-dropdown__item')].map((el) => el.textContent)
    expect(items.some((t) => t.includes('前置A'))).toBe(true)
    wrapper.unmount()
  })
})

describe('SavePanel F15：试跑状态条三态', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
    sessionStorage.clear()
  })

  it('未验证态：提示 + 「去试跑」切验证 Tab 并发起连续跑', async () => {
    const wrapper = await mountView()
    await openSaveTab(wrapper)
    expect(wrapper.find('.save-panel .save-verify-alert').text()).toContain('本会话尚未试跑验证')
    await wrapper.find('.save-panel .goto-verify-btn').trigger('click')
    await flushPromises()
    expect(dryRunSession).toHaveBeenCalledWith(1, { script: mocks.mockGenerated.data.script })
    expect(wrapper.find('.panel-tabs .el-tabs__item.is-active').text()).toBe('验证')
    wrapper.unmount()
  })

  it('非绿态：显示失败数；「查看失败步骤」切验证 Tab 并定位失败行（goto-highlight）', async () => {
    getDryRunStatus.mockResolvedValue({
      data: { run_id: 555, status: 'failed', total: 2, passed: 1, failed: 1,
              steps: [
                { seq: 1, action: 'open', action_label: '打开页面', target: '', result: '成功', ok: true, screenshot: '', time: '10:00:00' },
                { seq: 2, action: 'click', action_label: '点击', target: '#submit', result: '失败：元素不可见', ok: false, screenshot: '', time: '10:00:01' },
              ],
              error: '', failure_screenshot: '' },
    })
    const wrapper = await mountView()
    await runVerifyOnce(wrapper)
    await openSaveTab(wrapper)
    expect(wrapper.find('.save-panel .save-verify-alert').text()).toContain('上次试跑有 1 步失败')
    await wrapper.find('.save-panel .goto-failed-btn').trigger('click')
    await flushPromises()
    expect(wrapper.find('.panel-tabs .el-tabs__item.is-active').text()).toBe('验证')
    const rows = wrapper.findAll('.list-card .el-table__body-wrapper .el-table__row')
    expect(rows[1].classes()).toContain('goto-highlight')
    wrapper.unmount()
  })

  it('绿态：提示可放心保存', async () => {
    const wrapper = await mountView()
    await runVerifyOnce(wrapper)
    await openSaveTab(wrapper)
    expect(wrapper.find('.save-panel .save-verify-alert').text()).toContain('试跑验证通过')
    wrapper.unmount()
  })
})

describe('SavePanel F16/F17：软提醒与保存成功', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
    sessionStorage.clear()
  })

  it('绿态直存不弹软提醒；payload 恒带 pre_cases；成功后头部出现「已保存为用例」链接并跳转用例页（F17）', async () => {
    const confirmSpy = vi.spyOn(ElMessageBox, 'confirm').mockResolvedValue(true)
    // 保存成功后 fetchSession 拉回绑定态
    getRecordSession
      .mockResolvedValueOnce({ data: structuredClone(mocks.mockSessionStopped) })
      .mockResolvedValue({
        data: { ...structuredClone(mocks.mockSessionStopped), bound_case: 42, bound_case_name: '登录流程' },
      })
    const wrapper = await mountView()
    await runVerifyOnce(wrapper)  // 绿
    await openSaveTab(wrapper)
    await saveBtn(wrapper).trigger('click')
    await flushPromises()
    // 绿直存：软提醒未触发（confirm 只在后续 chips 链接等交互才可能用到，这里断言未带软提醒文案调用）
    expect(confirmSpy.mock.calls.some((c) => String(c[0]).includes('仍要保存吗'))).toBe(false)
    expect(saveAsCase).toHaveBeenCalledWith(1, expect.objectContaining({
      name: '登录流程录制',
      pre_cases: [],
      secrets: {},
    }))
    await flushPromises()
    const link = wrapper.find('.bound-case-link')
    expect(link.exists()).toBe(true)
    expect(link.text()).toContain('已保存为用例「登录流程」')
    await link.trigger('click')
    await flushPromises()
    expect(testRouter.currentRoute.value.path).toBe('/ui-auto/projects/1/cases')
    confirmSpy.mockRestore()
    wrapper.unmount()
  })

  it('非绿软提醒：文案含失败数；取消不提交，确认后保存', async () => {
    getDryRunStatus.mockResolvedValue({
      data: { run_id: 555, status: 'failed', total: 2, passed: 1, failed: 1,
              steps: [
                { seq: 1, action: 'open', action_label: '打开页面', target: '', result: '成功', ok: true, screenshot: '', time: '10:00:00' },
                { seq: 2, action: 'click', action_label: '点击', target: '#submit', result: '失败：元素不可见', ok: false, screenshot: '', time: '10:00:01' },
              ],
              error: '', failure_screenshot: '' },
    })
    const confirmSpy = vi.spyOn(ElMessageBox, 'confirm').mockRejectedValue(new Error('cancel'))
    const wrapper = await mountView()
    await runVerifyOnce(wrapper)
    await openSaveTab(wrapper)
    await saveBtn(wrapper).trigger('click')
    await flushPromises()
    expect(confirmSpy).toHaveBeenCalledWith(
      expect.stringContaining('上次试跑有 1 步失败，仍要保存吗？'), '保存确认', expect.anything())
    expect(saveAsCase).not.toHaveBeenCalled()
    // 确认后保存
    confirmSpy.mockResolvedValue(true)
    await saveBtn(wrapper).trigger('click')
    await flushPromises()
    expect(saveAsCase).toHaveBeenCalledTimes(1)
    confirmSpy.mockRestore()
    wrapper.unmount()
  })

  it('未验证软提醒：「本会话尚未试跑验证，仍要保存吗？」确认即存', async () => {
    const confirmSpy = vi.spyOn(ElMessageBox, 'confirm').mockResolvedValue(true)
    const wrapper = await mountView()
    await openSaveTab(wrapper)
    await saveBtn(wrapper).trigger('click')
    await flushPromises()
    expect(confirmSpy).toHaveBeenCalledWith(
      '本会话尚未试跑验证，仍要保存吗？', '保存确认', expect.anything())
    expect(saveAsCase).toHaveBeenCalledTimes(1)
    confirmSpy.mockRestore()
    wrapper.unmount()
  })

  it('试跑进行中软提醒：「试跑仍在进行中」专属文案（不再误报「未通过」）', async () => {
    getDryRunStatus.mockResolvedValue({
      data: { run_id: 555, status: 'running', total: 2, passed: 1, failed: 0,
              steps: [], error: '', failure_screenshot: '' },
    })
    const confirmSpy = vi.spyOn(ElMessageBox, 'confirm').mockResolvedValue(true)
    const wrapper = await mountView()
    await runVerifyOnce(wrapper)  // 发起后轮询保持 running
    await openSaveTab(wrapper)
    await saveBtn(wrapper).trigger('click')
    await flushPromises()
    expect(confirmSpy).toHaveBeenCalledWith(
      expect.stringContaining('试跑仍在进行中'), '保存确认', expect.anything())
    expect(saveAsCase).toHaveBeenCalledTimes(1)
    confirmSpy.mockRestore()
    wrapper.unmount()
  })
})

describe('SavePanel E3/E4：400 行内透出', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
    sessionStorage.clear()
    vi.spyOn(ElMessageBox, 'confirm').mockResolvedValue(true)
  })

  it('E3：脚本语法错误 400 行内透出（不静默、不重复提交）', async () => {
    saveAsCase.mockRejectedValue({ response: { status: 400, data: { message: '脚本语法错误：invalid syntax (line 3)' } } })
    const wrapper = await mountView()
    await openSaveTab(wrapper)
    await saveBtn(wrapper).trigger('click')
    await flushPromises()
    const alert = wrapper.find('.save-panel .save-error-alert')
    expect(alert.exists()).toBe(true)
    expect(alert.text()).toContain('脚本语法错误：invalid syntax (line 3)')
    wrapper.unmount()
  })

  it('E4：前置校验族文案原样透出（含已删/越权用例）', async () => {
    saveAsCase.mockRejectedValue({ response: { status: 400, data: { message: '前置用例 7 不存在或不属于本项目' } } })
    const wrapper = await mountView()
    await openSaveTab(wrapper)
    await saveBtn(wrapper).trigger('click')
    await flushPromises()
    expect(wrapper.find('.save-panel .save-error-alert').text()).toContain('前置用例 7 不存在或不属于本项目')
    wrapper.unmount()
  })
})

describe('SavePanel 覆盖模式与敏感值（US-ENTRY-02/US-SECRET-01 语义迁入）', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
    sessionStorage.clear()
  })

  it('绑定会话：覆盖警告 + 覆盖确认（仅一次确认，不叠软提醒）；applyScript 携带 bound_case 与前置现值', async () => {
    getRecordSession.mockResolvedValue({
      data: { ...structuredClone(mocks.mockSessionStopped), bound_case: 42, bound_case_name: '登录流程' },
    })
    const confirmSpy = vi.spyOn(ElMessageBox, 'confirm').mockResolvedValue(true)
    const wrapper = await mountView()
    await flushPromises()
    expect(getCase).toHaveBeenCalledWith(42)  // 覆盖模式初始化前置现值
    await openSaveTab(wrapper)
    expect(wrapper.find('.save-panel .save-mode-alert').text()).toContain('保存将覆盖该用例脚本')
    const btn = saveBtn(wrapper)
    expect(btn.text()).toContain('保存并覆盖用例「登录流程」脚本')
    await btn.trigger('click')
    await flushPromises()
    // 仅覆盖确认一次，无 F16 软提醒
    expect(confirmSpy).toHaveBeenCalledTimes(1)
    expect(confirmSpy).toHaveBeenCalledWith(
      expect.stringContaining('保存将覆盖用例「登录流程」脚本'), '覆盖确认', expect.anything())
    expect(applyScript).toHaveBeenCalledWith(1, expect.objectContaining({
      case_id: 42,
      pre_cases: [7],  // 绑定用例详情初始化的前置现值
    }))
    expect(saveAsCase).not.toHaveBeenCalled()
    confirmSpy.mockRestore()
    wrapper.unmount()
  })

  it('检测到密码行展示敏感值区；填写后 payload 带 secrets，成功即弃暂存', async () => {
    generateScript.mockResolvedValue({
      data: {
        ...structuredClone(mocks.mockGenerated.data),
        script: 'def run(page):\n    page.fill("#pw", "请手工填入真实密码")\n    return True\n',
      },
    })
    vi.spyOn(ElMessageBox, 'confirm').mockResolvedValue(true)
    const wrapper = await mountView()
    await openSaveTab(wrapper)
    await openSource(wrapper)  // 生成含密码行脚本
    expect(wrapper.find('.save-panel .secret-section').exists()).toBe(true)
    const hint = wrapper.get('.save-panel .secret-hint').text()
    expect(hint).toContain('1 处密码输入行')
    expect(hint).toContain('本机')
    expect(hint).toContain('提交到平台用例')
    expect(hint).toContain('占位符')
    await wrapper.find('.save-panel .secret-input input').setValue('p@ss')
    expect(sessionStorage.getItem('case_secret_1')).toBe('p@ss')
    await saveBtn(wrapper).trigger('click')
    await flushPromises()
    expect(saveAsCase).toHaveBeenCalledWith(1, expect.objectContaining({
      secrets: { 登录密码: 'p@ss' },
    }))
    expect(sessionStorage.getItem('case_secret_1')).toBeNull()  // 成功即弃
    wrapper.unmount()
  })

  it('本机暂存恢复：sessionStorage 既有值回填密码框（BR-1）', async () => {
    sessionStorage.setItem('case_secret_1', 'saved-pw')
    generateScript.mockResolvedValue({
      data: {
        ...structuredClone(mocks.mockGenerated.data),
        script: 'def run(page):\n    page.fill("#pw", "请手工填入真实密码")\n    return True\n',
      },
    })
    const wrapper = await mountView()
    await openSaveTab(wrapper)
    await openSource(wrapper)
    expect(wrapper.find('.save-panel .secret-input input').element.value).toBe('saved-pw')
    wrapper.unmount()
  })

  it('普通脚本保存时丢弃同会话之前暂存的密码', async () => {
    sessionStorage.setItem('case_secret_1', 'fixture-only-from-a-previous-script')
    generateScript.mockResolvedValue(structuredClone(mocks.mockGenerated))
    vi.spyOn(ElMessageBox, 'confirm').mockResolvedValue(true)
    const wrapper = await mountView()
    await openSaveTab(wrapper)
    await saveBtn(wrapper).trigger('click')
    await flushPromises()
    expect(saveAsCase).toHaveBeenCalledWith(1, expect.objectContaining({
      script: mocks.mockGenerated.data.script, secrets: {},
    }))
    expect(sessionStorage.getItem('case_secret_1')).toBeNull()
    wrapper.unmount()
  })
})

describe('SavePanel F3/E7：消亡项总览', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
    sessionStorage.clear()
  })

  it('批量匹配/生成脚本/源码对照/手动刷新/更多下拉/工具栏体检与单步 debug 入口全不存在', async () => {
    const wrapper = await mountView()
    const toolbar = wrapper.find('.toolbar-actions')
    expect(toolbar.exists()).toBe(true)
    for (const label of ['批量匹配元素', '生成脚本', '源码对照', '手动刷新', '全部体检', '单步 debug']) {
      expect(toolbar.findAll('button').some((b) => b.text().includes(label))).toBe(false)
    }
    expect(wrapper.find('.toolbar-more').exists()).toBe(false)
    // 脚本预览弹窗消亡：打开保存面板不出现旧 dialog
    await openSaveTab(wrapper)
    expect(wrapper.findAll('.el-overlay-dialog')
      .some((o) => o.attributes('aria-label') === '生成脚本预览')).toBe(false)
    wrapper.unmount()
  })
})

// US-RECORD-05：前置默认取会话 pre_cases（不重复请求）+ pre_chain_vars 一键转占位符
describe('SavePanel 前置链路（US-RECORD-05）', () => {
  const chainSteps = () => ({
    data: {
      results: [
        { id: 1, seq: 1, action: 'input', method: 'css selector', value: '#user', input_value: 'auto_user_1', element: null, element_name: '', extra: {} },
        { id: 2, seq: 2, action: 'input', method: 'css selector', value: '#pw', input_value: 'secret_1', element: null, element_name: '', extra: { sensitive: true } },
        { id: 3, seq: 3, action: 'input', method: 'css selector', value: '#user2', input_value: 'auto_user_1', element: null, element_name: '', extra: {} },
      ],
      total: 3,
    },
  })

  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
    sessionStorage.clear()
  })

  it('前置默认取会话 pre_cases（新建模式不再请求用例详情），保存 payload 携带', async () => {
    getRecordSession.mockResolvedValue({
      data: {
        ...structuredClone(mocks.mockSessionStopped),
        pre_cases: [7],
        pre_case_items: [{ id: 7, name: '前置A' }],
      },
    })
    const confirmSpy = vi.spyOn(ElMessageBox, 'confirm').mockResolvedValue(true)
    const wrapper = await mountView()
    await openSaveTab(wrapper)
    expect(getCase).not.toHaveBeenCalled()  // 会话详情已带前置，零额外请求
    expect(wrapper.find('.save-panel .pre-case-plan').text()).toContain('前置A')
    // WP5 5.10：默认继承会话前置，且主脚本边界有明确说明
    expect(wrapper.find('.save-panel .pre-case-default-hint').text()).toContain('默认继承本会话前置')
    expect(wrapper.find('.save-panel .pre-main-script-hint').text()).toContain('前置步骤不写入主脚本')
    await saveBtn(wrapper).trigger('click')
    await flushPromises()
    expect(saveAsCase).toHaveBeenCalledWith(1, expect.objectContaining({ pre_cases: [7] }))
    confirmSpy.mockRestore()
    wrapper.unmount()
  })

  it('绑定会话且会话已带前置：直接取用会话 pre_cases，不再取用例详情', async () => {
    getRecordSession.mockResolvedValue({
      data: {
        ...structuredClone(mocks.mockSessionStopped),
        bound_case: 42,
        bound_case_name: '登录流程',
        pre_cases: [7],
        pre_case_items: [{ id: 7, name: '前置A' }],
      },
    })
    const confirmSpy = vi.spyOn(ElMessageBox, 'confirm').mockResolvedValue(true)
    const wrapper = await mountView()
    await openSaveTab(wrapper)
    expect(getCase).not.toHaveBeenCalled()
    await saveBtn(wrapper).trigger('click')
    await flushPromises()
    expect(applyScript).toHaveBeenCalledWith(1, expect.objectContaining({
      case_id: 42,
      pre_cases: [7],
    }))
    confirmSpy.mockRestore()
    wrapper.unmount()
  })

  it('绑定会话但会话 pre_cases 为空：回落到目标用例现值，不误清空', async () => {
    getRecordSession.mockResolvedValue({
      data: {
        ...structuredClone(mocks.mockSessionStopped),
        bound_case: 42,
        bound_case_name: '登录流程',
        pre_cases: [],
        pre_case_items: [],
      },
    })
    const confirmSpy = vi.spyOn(ElMessageBox, 'confirm').mockResolvedValue(true)
    const wrapper = await mountView()
    await openSaveTab(wrapper)
    expect(getCase).toHaveBeenCalledWith(42)
    expect(wrapper.find('.save-panel .pre-case-plan').text()).toContain('前置A')
    await saveBtn(wrapper).trigger('click')
    await flushPromises()
    expect(applyScript).toHaveBeenCalledWith(1, expect.objectContaining({
      case_id: 42,
      pre_cases: [7],
    }))
    confirmSpy.mockRestore()
    wrapper.unmount()
  })

  it('WP5：显式修改/清空会话继承的前置，保存按当前选择且刷新会话不回填', async () => {
    getRecordSession.mockResolvedValue({
      data: {
        ...structuredClone(mocks.mockSessionStopped),
        pre_cases: [7],
        pre_case_items: [{ id: 7, name: '前置A' }],
      },
    })
    const confirmSpy = vi.spyOn(ElMessageBox, 'confirm').mockResolvedValue(true)
    const wrapper = await mountView()
    await openSaveTab(wrapper)
    expect(wrapper.find('.save-panel .pre-case-plan').text()).toContain('前置A')
    const select = wrapper.findAllComponents({ name: 'ElSelect' })
      .find((c) => c.classes().includes('pre-case-select'))
    await select.vm.$emit('update:modelValue', [])
    await select.vm.$emit('change', [])
    await flushPromises()
    expect(wrapper.find('.save-panel .pre-case-default-hint').text()).toContain('已显式修改前置')
    await saveBtn(wrapper).trigger('click')
    await flushPromises()
    expect(saveAsCase).toHaveBeenCalledWith(1, expect.objectContaining({ pre_cases: [] }))
    // 保存后壳刷新会话（fetchSession）：显式修改不被会话默认值覆盖
    expect(wrapper.find('.save-panel .pre-case-default-hint').text()).toContain('已显式修改前置')
    expect(wrapper.find('.save-panel .pre-case-plan').exists()).toBe(false)
    confirmSpy.mockRestore()
    wrapper.unmount()
  })

  it('pre_chain_vars：同值输入步一键转 {{chain.key}}；敏感输入不参与匹配', async () => {
    getRecordSession.mockResolvedValue({
      data: {
        ...structuredClone(mocks.mockSessionStopped),
        pre_cases: [7],
        pre_case_items: [{ id: 7, name: '前置A' }],
        pre_chain_vars: { user: 'auto_user_1', pw: 'secret_1' },
      },
    })
    getRecordSteps.mockResolvedValue(chainSteps())
    const wrapper = await mountView()
    await openSaveTab(wrapper)
    const section = wrapper.find('.save-panel .chain-section')
    expect(section.exists()).toBe(true)
    const items = section.findAll('.chain-item')
    expect(items).toHaveLength(2)
    // 值来自前置生成 + 命中数
    expect(items[0].text()).toContain('该值来自前置生成')
    expect(items[0].text()).toContain('命中 2 个步骤的输入值')
    expect(items[0].find('.chain-var').text()).toBe('{{chain.user}}')
    // 敏感步等值也不匹配：按钮禁用并说明
    expect(items[1].text()).toContain('该值来自前置生成')
    expect(items[1].text()).toContain('敏感输入，不参与替换')
    expect(items[1].find('.chain-apply-btn').attributes('disabled')).toBeDefined()
    // 一键替换：只改命中步骤（1、3），敏感步 2 不触碰
    await items[0].find('.chain-apply-btn').trigger('click')
    await flushPromises()
    const calls = updateRecordStep.mock.calls
    expect(calls).toContainEqual([1, { input_value: '{{chain.user}}' }])
    expect(calls).toContainEqual([3, { input_value: '{{chain.user}}' }])
    expect(calls.some(([id]) => id === 2)).toBe(false)
    // WP5：占位符原样写入，不追加唯一化后缀
    expect(calls.some(([, body]) => body.input_value === '{{chain.user}}_1')).toBe(false)
    wrapper.unmount()
  })
})
