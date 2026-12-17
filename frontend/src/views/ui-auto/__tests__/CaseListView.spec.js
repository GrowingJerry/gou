import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { createRouter, createWebHistory } from 'vue-router'
import ElementPlus, { ElMessage, ElMessageBox } from 'element-plus'

import CaseListView from '../CaseListView.vue'
import AIStepsDialog from '@/components/ui-auto/AIStepsDialog.vue'
import { createCase, createRecordSession, deleteCase, getAIProviders, getCases, getRecordSession, getRecordSteps, getRunStatus, rerecordCase, runCase, stopRecordSession, updateCase, ackPreCaseStale } from '@/api/uiAuto'
import { listAgents } from '@/api/agent'
import { getProjectMeta } from '@/api/project'
import { getListPref } from '@/utils/listPrefs'
import { useShellStore } from '@/stores/shell'
import { useUserStore } from '@/stores/user'

// Mock API 层（不触网）
vi.mock('@/api/uiAuto', () => ({
  getCases: vi.fn().mockResolvedValue({ data: { results: [], total: 0 } }),
  createCase: vi.fn().mockResolvedValue({ data: { id: 1 } }),
  updateCase: vi.fn().mockResolvedValue({ data: {} }),
  deleteCase: vi.fn().mockResolvedValue({ data: {} }),
  ackPreCaseStale: vi.fn().mockResolvedValue({ data: { id: 7, pre_case_stale: false } }),
  uploadScript: vi.fn().mockResolvedValue({ data: {} }),
  runCase: vi.fn().mockResolvedValue({ data: { run_id: 42 } }),
  runBatch: vi.fn().mockResolvedValue({ data: { run_ids: [42, 43] } }),
  getRunStatus: vi.fn().mockResolvedValue({ data: { status: 'running', case: 7 } }),
  createRecordSession: vi.fn().mockResolvedValue({ data: { id: 123 } }),
  rerecordCase: vi.fn().mockResolvedValue({ data: { id: 456, mode: 'manual' } }),
  stopRecordSession: vi.fn().mockResolvedValue({ data: {} }),  // #128 D1 批二：离页补偿停止
  getRecordSession: vi.fn().mockResolvedValue({ data: { id: 106, host: 'https://last-record.example.com' } }),
  getRecordSteps: vi.fn().mockResolvedValue({ data: { results: [], total: 0 } }),
  getAIProviders: vi.fn().mockResolvedValue({
    data: {
      providers: [{ name: 'ollama', available: true, reason: '' }],
      current: { current_provider: 'ollama', model: 'qwen3:28b' },
    },
  }),
  // US-AI-01：AIStepsDialog 依赖（接线测试不触网调用）
  submitAIStepsTask: vi.fn().mockResolvedValue({ data: { task_id: 77, status: 'queued' } }),
  getAITask: vi.fn().mockResolvedValue({ data: { status: 'running' } }),
  confirmAISteps: vi.fn().mockResolvedValue({
    data: { session_id: 555, session_name: 'AI 会话', step_count: 1, matched: 1, unmatched: 0, warnings: [] },
  }),
}))

vi.mock('@/api/project', () => ({
  // US-NAV-01：环境地址/HTTPS 放行取项目壳元数据（成员安全九字段），不再拉项目详情
  getProjectMeta: vi.fn().mockResolvedValue({ data: { environments: ['https://dev.example.com'], ignore_https_errors: true } }),
}))

// US-AGENT-03：录制对话框执行设备候选（无在线 Agent 时的默认口径）
vi.mock('@/api/agent', () => ({
  listAgents: vi.fn().mockResolvedValue({ data: { results: [], count: 0 } }),
}))

// 测试路由：提供 projectId 参数 + 录制会话占位路由（1.7.1 跳转目标）
const testRouter = createRouter({
  history: createWebHistory(),
  routes: [
    { path: '/ui-auto/projects/:projectId/cases', component: CaseListView },
    { path: '/ui-auto/projects/:projectId/record-sessions/:sessionId', component: { template: '<div>record</div>' } },
    { path: '/settings/ai-provider', component: { template: '<div>ai-settings</div>' } },  // #73 跳转目标
    { path: '/login', component: { template: '<div>login</div>' } },
  ],
})

const mountView = async () => {
  testRouter.push('/ui-auto/projects/1/cases')
  await testRouter.isReady()
  return mount(CaseListView, { global: { plugins: [testRouter, ElementPlus] } })
}

// US-ENTRY-01 BR-7：「新建用例」已降级至「高级 ▾」下拉（菜单 teleport 到 body）
const openCreateViaAdvanced = async (wrapper) => {
  const advBtn = wrapper.findAll('button').find((b) => b.text().trim() === '高级')
  await advBtn.trigger('click')
  await flushPromises()
  // 取最后一个匹配项：此前用例残留的 teleport 菜单也在 body 里，最新渲染的在末尾
  const items = Array.from(document.body.querySelectorAll('.el-dropdown-menu__item'))
    .filter((el) => el.textContent.includes('新建用例'))
  items[items.length - 1].click()
  await flushPromises()
}

// #64：本环境 jsdom 的 localStorage getter 实测返回 undefined，偏好测试以内存 stub 顶替真实实现
// （listPrefs 读写均带 try/catch：无 stub 时组件静默降级为不持久，既有用例不受影响）
const _origWinLS = Object.getOwnPropertyDescriptor(window, 'localStorage')
const _origGlobLS = Object.getOwnPropertyDescriptor(globalThis, 'localStorage')
const installLocalStorageStub = () => {
  let store = {}
  const stub = {
    getItem: (k) => (Object.prototype.hasOwnProperty.call(store, k) ? store[k] : null),
    setItem: (k, v) => { store[k] = String(v) },
    removeItem: (k) => { delete store[k] },
    clear: () => { store = {} },
  }
  // window 与 globalThis 都装：vitest jsdom 在环境初始化时拷贝全局，后挂 window 不同步
  Object.defineProperty(window, 'localStorage', { configurable: true, value: stub })
  Object.defineProperty(globalThis, 'localStorage', { configurable: true, value: stub })
  return stub
}
const restoreLocalStorage = () => {
  for (const [obj, desc] of [[window, _origWinLS], [globalThis, _origGlobLS]]) {
    if (desc) Object.defineProperty(obj, 'localStorage', desc)
    else delete obj.localStorage
  }
}

describe('CaseListView', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
  })

  it('渲染工具栏与列表卡片', async () => {
    const wrapper = await mountView()
    expect(wrapper.find('.toolbar-card').exists()).toBe(true)
    expect(wrapper.find('.list-card').exists()).toBe(true)
    expect(wrapper.find('input[placeholder="搜索用例名称"]').exists()).toBe(true)
  })

  it('点击新建用例弹出对话框（高级 ▾ 下拉入口，BR-7）', async () => {
    const wrapper = await mountView()
    await openCreateViaAdvanced(wrapper)
    // el-dialog 在 VTU 中渲染于 wrapper 内；aria-label 在 .el-overlay-dialog 上
    const overlay = wrapper.find('.el-overlay-dialog')
    expect(overlay.exists()).toBe(true)
    expect(overlay.attributes('aria-label')).toBe('新建用例')
    // 前置用例表单项与该提示必须渲染；提示中的 {{chain.名}} 是字面文案（v-pre），
    // 漏写 v-pre 会被 Vue 当表达式解析并抛错，整段表单子树随之丢失
    expect(overlay.text()).toContain('前置用例')
    expect(overlay.text()).toContain('{{chain.名}}')
  })

  it('明确不注入策略随用例保存，且不携带登录态档案', async () => {
    createCase.mockClear()
    const wrapper = await mountView()
    await openCreateViaAdvanced(wrapper)
    const overlay = wrapper.find('.el-overlay-dialog')
    const modeItem = overlay.findAll('.el-form-item').find((f) => f.text().includes('登录态策略'))
    await modeItem.findComponent({ name: 'ElSelect' }).vm.$emit('update:modelValue', 'anonymous')
    await flushPromises()
    expect(overlay.text()).toContain('适用于登录、注册用例')
    expect(overlay.findAll('.el-form-item').some((f) => f.text().includes('登录态档案'))).toBe(false)
    await overlay.find('input[placeholder="请输入用例名称"]').setValue('匿名登录用例')
    await overlay.find('.el-dialog__footer .el-button--primary').trigger('click')
    await flushPromises()
    expect(createCase).toHaveBeenCalledWith(1, expect.objectContaining({
      auth_mode: 'anonymous', auth_profile: null,
    }))
    wrapper.unmount()
  })

  it('用例名称字段挂载了必填校验规则', async () => {
    // 注：jsdom 中 EP 的 validate() 行为与浏览器不一致（浏览器 E2E 已覆盖真实校验流程，
    // 空表单提交会显示"请输入用例名称"）。此处做结构性断言：必填标记渲染。
    const wrapper = await mountView()
    await openCreateViaAdvanced(wrapper)
    const nameItem = wrapper.find('.el-dialog .el-form-item.is-required')
    expect(nameItem.exists()).toBe(true)
    expect(wrapper.find('.el-dialog input[placeholder="请输入用例名称"]').exists()).toBe(true)
  })

  it('点击上传脚本弹出上传对话框，显示用例名与当前脚本', async () => {
    // mock 列表返回一条用例，使操作列按钮存在
    getCases.mockResolvedValueOnce({
      data: {
        results: [{
          id: 7, name: '登录流程用例', script_name: 'login.py', retry_counts: 1,
          join_concurrency: true, join_monitor: false, created_at: '2026-09-03T14:00:00',
        }],
        total: 1,
      },
    })
    const wrapper = await mountView()
    await flushPromises()
    const uploadBtn = wrapper.find('.el-button--success')
    expect(uploadBtn.exists()).toBe(true)
    await uploadBtn.trigger('click')
    await flushPromises()
    // VTU teleport 桩会让两个对话框都在 wrapper 内，按 aria-label 精确定位上传对话框
    const overlays = wrapper.findAll('.el-overlay-dialog')
    const uploadDialog = overlays.find((o) => o.attributes('aria-label') === '上传脚本')
    expect(uploadDialog).toBeTruthy()
    expect(wrapper.text()).toContain('登录流程用例')
    expect(wrapper.text()).toContain('login.py')
  })

  it('未选择文件时点击上传给出警告提示', async () => {
    getCases.mockResolvedValueOnce({
      data: {
        results: [{
          id: 7, name: '登录流程用例', script_name: '', retry_counts: 1,
          join_concurrency: false, join_monitor: false, created_at: '2026-09-03T14:00:00',
        }],
        total: 1,
      },
    })
    const warnSpy = vi.spyOn(ElMessage, 'warning')
    const wrapper = await mountView()
    await flushPromises()
    // 限定表格行内按钮（工具栏新增「人工录制」也是 success 类型，防误点）
    await wrapper.find('.el-table__row .el-button--success').trigger('click')
    await flushPromises()
    // 精确定位上传对话框，点其底部"确认上传"（未选文件；对话框内还有"选择文件"主按钮，需用 footer 限定）
    const overlays = wrapper.findAll('.el-overlay-dialog')
    const uploadOverlay = overlays.find((o) => o.attributes('aria-label') === '上传脚本')
    await uploadOverlay.find('.el-dialog__footer .el-button--primary').trigger('click')
    await flushPromises()
    expect(warnSpy).toHaveBeenCalledWith('请选择文件')
  })

  it('复用上传对话框时清空上一用例的文件列表', async () => {
    const rows = [7, 8].map((id) => ({
      id, name: `用例${id}`, script_name: '', retry_counts: 1,
      join_concurrency: false, join_monitor: false, created_at: '2026-09-03T14:00:00',
    }))
    getCases.mockResolvedValueOnce({ data: { results: rows, total: rows.length } })
    const wrapper = await mountView()
    await flushPromises()
    const openUpload = async (row) => {
      await row.find('.el-button--success').trigger('click')
      await flushPromises()
      return wrapper.findAll('.el-overlay-dialog')
        .find((o) => o.attributes('aria-label') === '上传脚本')
    }
    let dialog = await openUpload(wrapper.findAll('.el-table__row')[0])
    dialog.findComponent({ name: 'ElUpload' }).vm.$emit('update:file-list',
      [{ name: 'a.py', status: 'ready' }])
    await flushPromises()
    expect(dialog.findAll('.el-upload-list__item')).toHaveLength(1)
    await dialog.find('.el-dialog__footer button').trigger('click')  // 取消
    await flushPromises()
    // 换一个用例再打开：不得残留上一个用例的文件（否则会把别的脚本传进来）
    dialog = await openUpload(wrapper.findAll('.el-table__row')[1])
    expect(dialog.findAll('.el-upload-list__item')).toHaveLength(0)
  })

  it('填写名称后提交创建，以正确 payload 调用 API', async () => {
    const wrapper = await mountView()
    await openCreateViaAdvanced(wrapper)
    await wrapper.find('.el-dialog input[placeholder="请输入用例名称"]').setValue('新用例A')
    await wrapper.find('.el-dialog .el-button--primary').trigger('click')
    await flushPromises()
    expect(createCase).toHaveBeenCalledWith(1, expect.objectContaining({
      name: '新用例A',
      retry_counts: 1,
      join_concurrency: false,
      join_monitor: false,
    }))
  })

  // ---- P4-H4 执行场景 ----

  it('点击执行按钮弹出环境选择对话框', async () => {
    getCases.mockResolvedValueOnce({
      data: {
        results: [{
          id: 7, name: '登录流程用例', script_name: '', retry_counts: 1,
          join_concurrency: false, join_monitor: false, created_at: '2026-09-03T14:00:00',
        }],
        total: 1,
      },
    })
    const wrapper = await mountView()
    await flushPromises()
    await wrapper.find('.el-table__row .el-button--warning').trigger('click')  // 执行按钮
    await flushPromises()
    const overlays = wrapper.findAll('.el-overlay-dialog')
    const runOverlay = overlays.find((o) => (o.attributes('aria-label') || '').includes('执行用例'))
    expect(runOverlay).toBeTruthy()
  })

  it('确认执行后调用 runCase 并启动轮询，状态标签显示', async () => {
    vi.useFakeTimers()
    getCases.mockResolvedValueOnce({
      data: {
        results: [{
          id: 7, name: '登录流程用例', script_name: '', retry_counts: 1,
          join_concurrency: false, join_monitor: false, created_at: '2026-09-03T14:00:00',
        }],
        total: 1,
      },
    })
    const wrapper = await mountView()
    await flushPromises()
    await wrapper.find('.el-table__row .el-button--warning').trigger('click')
    await flushPromises()
    const overlays = wrapper.findAll('.el-overlay-dialog')
    const runOverlay = overlays.find((o) => (o.attributes('aria-label') || '').includes('执行用例'))
    await runOverlay.find('.el-dialog__footer .el-button--warning').trigger('click')
    await flushPromises()
    // 调用 runCase（case_id=7，默认环境=项目第一个环境）
    expect(runCase).toHaveBeenCalledWith(7, 'https://dev.example.com')
    // 轮询已启动（定时器注册）
    vi.advanceTimersByTime(2100)
    await flushPromises()
    expect(getRunStatus).toHaveBeenCalled()
    vi.useRealTimers()
  })

  it('畸形环境地址时「确认执行」禁用（BUG-023）', async () => {
    getCases.mockResolvedValueOnce({
      data: {
        results: [{
          id: 7, name: '登录流程用例', script_name: '', retry_counts: 1,
          join_concurrency: false, join_monitor: false, created_at: '2026-09-03T14:00:00',
        }],
        total: 1,
      },
    })
    const wrapper = await mountView()
    await flushPromises()
    await wrapper.find('.el-table__row .el-button--warning').trigger('click')
    await flushPromises()
    const overlays = wrapper.findAll('.el-overlay-dialog')
    const runOverlay = overlays.find((o) => (o.attributes('aria-label') || '').includes('执行用例'))
    const confirmBtn = () => runOverlay.find('.el-dialog__footer .el-button--warning')
    // 默认填入项目第一环境（合法）→ 可点
    expect(confirmBtn().attributes('disabled')).toBeUndefined()
    // 经 ElSelect 公开接口提交值（等价用户选中创建项；jsdom 中 allow-create 交互不可靠，
    // 测的是本组件的校验逻辑而非 EP 内部机制）
    const sel = runOverlay.findComponent({ name: 'ElSelect' })
    await sel.vm.$emit('update:modelValue', 'https://.com')
    await flushPromises()
    expect(confirmBtn().attributes('disabled')).toBeDefined()
    // 改回合法地址 → 恢复可点
    await sel.vm.$emit('update:modelValue', 'https://example.com')
    await flushPromises()
    expect(confirmBtn().attributes('disabled')).toBeUndefined()
  })

  it('卸载组件时清理轮询定时器', async () => {
    vi.useFakeTimers()
    getCases.mockResolvedValueOnce({
      data: {
        results: [{
          id: 7, name: '登录流程用例', script_name: '', retry_counts: 1,
          join_concurrency: false, join_monitor: false, created_at: '2026-09-03T14:00:00',
        }],
        total: 1,
      },
    })
    const wrapper = await mountView()
    await flushPromises()
    await wrapper.find('.el-table__row .el-button--warning').trigger('click')
    await flushPromises()
    const overlays = wrapper.findAll('.el-overlay-dialog')
    const runOverlay = overlays.find((o) => (o.attributes('aria-label') || '').includes('执行用例'))
    await runOverlay.find('.el-dialog__footer .el-button--warning').trigger('click')
    await flushPromises()
    const callsBefore = getRunStatus.mock.calls.length
    wrapper.unmount()
    vi.advanceTimersByTime(5000)
    await flushPromises()
    // 卸载后定时器不再触发
    expect(getRunStatus.mock.calls.length).toBe(callsBefore)
    vi.useRealTimers()
  })
})

describe('CaseListView 录制入口（1.7.1）', () => {
  const findRecordButton = (wrapper) =>
    wrapper.findAll('button').find((b) => b.text().includes('人工录制'))

  it('工具栏渲染「人工录制」按钮（success 类型）', async () => {
    const wrapper = await mountView()
    const btn = findRecordButton(wrapper)
    expect(btn).toBeTruthy()
    expect(btn.classes()).toContain('el-button--primary')
  })

  it('点击「人工录制」弹出对话框（含名称/环境两个必填项与默认第一环境）', async () => {
    const wrapper = await mountView()
    await findRecordButton(wrapper).trigger('click')
    await flushPromises()
    // 对话框按 aria-label 精确匹配（页面常驻多个 dialog 标记，首个不一定是目标）
    const overlay = wrapper.findAll('.el-overlay-dialog')
      .find((o) => o.attributes('aria-label') === '开始人工录制')
    expect(overlay).toBeTruthy()
    // 结构断言：两个必填 form-item（jsdom 中 EP validate() 行为不可靠，同既有口径）
    expect(overlay.findAll('.el-form-item.is-required').length).toBe(2)
    // 默认填入项目第一个环境（mock 的 environments[0]）
    expect(overlay.find('.el-select').text()).toContain('https://dev.example.com')
  })

  it('提交成功后调用 createRecordSession 并跳转到录制会话占位页', async () => {
    const wrapper = await mountView()
    await findRecordButton(wrapper).trigger('click')
    await flushPromises()
    // DOM 驱动填表：输入会话名称（环境已默认填好）
    await wrapper.find('.el-dialog input[placeholder="如：登录流程录制"]').setValue('登录流程录制')
    await wrapper.find('.el-dialog__footer .el-button--primary').trigger('click')
    await flushPromises()
    expect(createRecordSession).toHaveBeenCalledWith(1, {
      operation_id: expect.any(String),  // #128 D1 批二：创建编排幂等/指纹
      name: '登录流程录制', host: 'https://dev.example.com', mode: 'manual',
      screenshot_all: true, retry_count: 1, auth_mode: 'anonymous',  // US-ENTRY-01 录制要素随提交透传
      ignore_https_errors: true,  // US-ENV-01 会话级开关（mock 项目级=true 预填）
      viewport: { width: 1280, height: 720 },  // US-ENV-02 默认分辨率随提交透传
      pre_cases: [],  // US-RECORD-05：默认无前置，显式空数组直接开录
    })
    expect(testRouter.currentRoute.value.path).toBe('/ui-auto/projects/1/record-sessions/123')
  })

  it('创建失败时不跳转（停留当前页）', async () => {
    createRecordSession.mockRejectedValueOnce(Object.assign(new Error('启动失败'), { response: { status: 500 } }))
    const wrapper = await mountView()
    await findRecordButton(wrapper).trigger('click')
    await flushPromises()
    await wrapper.find('.el-dialog input[placeholder="如：登录流程录制"]').setValue('X')
    await wrapper.find('.el-dialog__footer .el-button--primary').trigger('click')
    await flushPromises()
    expect(testRouter.currentRoute.value.path).toBe('/ui-auto/projects/1/cases')
  })
})

// US-AGENT-03：录制对话框「执行设备」选择（默认服务器本地，仅在线 Agent 可选）
describe('CaseListView 录制执行设备（US-AGENT-03）', () => {
  const openRecordDialog = async (wrapper) => {
    await wrapper.findAll('button').find((b) => b.text().includes('人工录制')).trigger('click')
    await flushPromises()
    return wrapper.findAll('.el-overlay-dialog')
      .find((o) => o.attributes('aria-label') === '开始人工录制')
  }
  const deviceItem = (overlay) =>
    overlay.findAll('.el-form-item').find((f) => f.text().includes('执行设备'))

  it('拉取在线 Agent；选择后提交 payload 带 agent', async () => {
    listAgents.mockResolvedValueOnce({
      data: {
        results: [
          { id: 9, name: '副机', status: 'online', host_info: { device_name: 'WIN-02' } },
          { id: 10, name: '离线机', status: 'offline', host_info: {} },
        ],
        count: 2,
      },
    })
    createRecordSession.mockClear()
    const wrapper = await mountView()
    const overlay = await openRecordDialog(wrapper)
    expect(listAgents).toHaveBeenCalledWith(1, { page_size: 100 }, { silent: true })
    const item = deviceItem(overlay)
    expect(item.text()).toContain('默认使用服务器本地浏览器')
    await item.findComponent({ name: 'ElSelect' }).vm.$emit('update:modelValue', 9)
    await flushPromises()
    expect(item.text()).toContain('浏览器将在所选设备上打开')
    await overlay.find('input[placeholder="如：登录流程录制"]').setValue('副机录制')
    await overlay.find('.el-dialog__footer .el-button--primary').trigger('click')
    await flushPromises()
    expect(createRecordSession).toHaveBeenCalledWith(1, expect.objectContaining({ agent: 9 }))
  })

  it('无在线 Agent 时提示并禁用选择，仍可本地录制（payload 不带 agent）', async () => {
    listAgents.mockResolvedValueOnce({
      data: { results: [{ id: 10, name: '离线机', status: 'offline', host_info: {} }], count: 1 },
    })
    createRecordSession.mockClear()
    const wrapper = await mountView()
    const overlay = await openRecordDialog(wrapper)
    const item = deviceItem(overlay)
    expect(item.text()).toContain('暂无在线 Agent，仍可使用服务器本地录制')
    expect(item.findComponent({ name: 'ElSelect' }).props('disabled')).toBe(true)
    await overlay.find('input[placeholder="如：登录流程录制"]').setValue('本地录制')
    await overlay.find('.el-dialog__footer .el-button--primary').trigger('click')
    await flushPromises()
    expect(createRecordSession.mock.calls.at(-1)[1]).not.toHaveProperty('agent')
  })
})

describe('CaseListView AI 录制入口（2.5.1）', () => {
  const findAIButton = (wrapper) =>
    wrapper.findAll('button').find((b) => b.text().includes('AI 录制'))

  it('工具栏渲染「AI 录制」按钮（与人工录制并列）', async () => {
    const wrapper = await mountView()
    expect(findAIButton(wrapper)).toBeTruthy()
    expect(wrapper.findAll('button').some((b) => b.text().includes('人工录制'))).toBe(true)
  })

  it('Provider 不可用时按钮禁用', async () => {
    getAIProviders.mockResolvedValueOnce({
      data: {
        providers: [{ name: 'ollama', available: false, reason: '服务不可达' }],
        current: { current_provider: 'ollama', model: '' },
      },
    })
    const wrapper = await mountView()
    await flushPromises()
    expect(findAIButton(wrapper).attributes('disabled')).toBeDefined()
  })

  it('Provider 可用且模型已配置时按钮可用', async () => {
    const wrapper = await mountView()
    await flushPromises()
    expect(findAIButton(wrapper).attributes('disabled')).toBeUndefined()
  })

  it('点击「AI 录制」弹出对话框（标题为开始 AI 录制，提示含 AI 生成）', async () => {
    const wrapper = await mountView()
    await flushPromises()  // 等 checkAIProvider 落地（按钮 enabled）
    await findAIButton(wrapper).trigger('click')
    await flushPromises()
    const overlay = wrapper.findAll('.el-overlay-dialog')
      .find((o) => o.attributes('aria-label') === '开始 AI 录制')
    expect(overlay).toBeTruthy()
    expect(overlay.text()).toContain('自动调用 AI 生成脚本')
  })

  it('提交成功后跳转录制会话页且带 ?mode=ai', async () => {
    const wrapper = await mountView()
    await flushPromises()
    await findAIButton(wrapper).trigger('click')
    await flushPromises()
    await wrapper.find('.el-dialog input[placeholder="如：登录流程录制"]').setValue('AI 登录录制')
    await wrapper.find('.el-dialog__footer .el-button--primary').trigger('click')
    await flushPromises()
    expect(createRecordSession).toHaveBeenCalledWith(1, {
      operation_id: expect.any(String),  // #128 D1 批二：创建编排幂等/指纹
      name: 'AI 登录录制', host: 'https://dev.example.com', mode: 'ai',
      screenshot_all: true, retry_count: 1, auth_mode: 'anonymous',  // US-ENTRY-01 录制要素随提交透传
      ignore_https_errors: true,  // US-ENV-01 会话级开关（mock 项目级=true 预填）
      viewport: { width: 1280, height: 720 },  // US-ENV-02 默认分辨率随提交透传
      pre_cases: [],  // US-RECORD-05：AI 录制同一对话框同口径
    })
    expect(testRouter.currentRoute.value.path).toBe('/ui-auto/projects/1/record-sessions/123')
    expect(testRouter.currentRoute.value.query.mode).toBe('ai')
  })
})

describe('CaseListView AI 生成步骤入口（US-AI-01）', () => {
  const findAIStepsButton = (wrapper) =>
    wrapper.findAll('button').find((b) => b.text().includes('AI 生成步骤'))

  it('工具栏渲染「AI 生成步骤」按钮（紧邻 AI 录制，语义可区分）', async () => {
    const wrapper = await mountView()
    expect(findAIStepsButton(wrapper)).toBeTruthy()
  })

  it('Provider 不可用时按钮禁用', async () => {
    getAIProviders.mockResolvedValueOnce({
      data: {
        providers: [{ name: 'ollama', available: false, reason: '服务不可达' }],
        current: { current_provider: 'ollama', model: '' },
      },
    })
    const wrapper = await mountView()
    await flushPromises()
    expect(findAIStepsButton(wrapper).attributes('disabled')).toBeDefined()
  })

  it('点击打开「AI 生成步骤」对话框（输入态：意图/目标环境）', async () => {
    const wrapper = await mountView()
    await flushPromises()
    await findAIStepsButton(wrapper).trigger('click')
    await flushPromises()
    const overlay = wrapper.findAll('.el-overlay-dialog')
      .find((o) => o.attributes('aria-label') === 'AI 生成步骤')
    expect(overlay).toBeTruthy()
    expect(overlay.text()).toContain('意图')
    expect(overlay.text()).toContain('目标环境')
  })

  it('confirmed 事件跳转会话页（不带 ?mode=ai）', async () => {
    const wrapper = await mountView()
    await flushPromises()
    await findAIStepsButton(wrapper).trigger('click')
    await flushPromises()
    wrapper.findComponent(AIStepsDialog).vm.$emit('confirmed', 555)
    await flushPromises()
    expect(testRouter.currentRoute.value.path).toBe('/ui-auto/projects/1/record-sessions/555')
    expect(testRouter.currentRoute.value.query.mode).toBeUndefined()
  })
})

describe('CaseListView 执行状态持久化（BUG-017）', () => {
  // 行内还有 参与并发/监控/截图 等开关标签，按状态文案精确定位执行状态标签
  const STATUS_LABELS = ['排队中', '执行中', '成功', '失败', '超时']
  const statusTag = (wrapper) =>
    wrapper.findAll('.el-table__row .el-tag').find((t) => STATUS_LABELS.includes(t.text()))

  it('列表带 last_run_status 时直接渲染状态标签（刷新后不丢）', async () => {
    getCases.mockResolvedValueOnce({
      data: {
        results: [{
          id: 7, name: '登录流程用例', script_name: 'login.py', retry_counts: 1,
          join_concurrency: false, join_monitor: false, created_at: '2026-09-03T14:00:00',
          last_run_status: 'success', last_run_id: 99, last_run_at: '2026-09-19T22:00:00',
        }],
        total: 1,
      },
    })
    const wrapper = await mountView()
    await flushPromises()
    expect(statusTag(wrapper)).toBeTruthy()
    expect(statusTag(wrapper).text()).toBe('成功')
  })

  it('活动 run（running）刷新后续上轮询', async () => {
    vi.useFakeTimers()
    getCases.mockResolvedValueOnce({
      data: {
        results: [{
          id: 7, name: '登录流程用例', script_name: '', retry_counts: 1,
          join_concurrency: false, join_monitor: false, created_at: '2026-09-03T14:00:00',
          last_run_status: 'running', last_run_id: 99, last_run_at: null,
        }],
        total: 1,
      },
    })
    const wrapper = await mountView()
    await flushPromises()
    expect(statusTag(wrapper)?.text()).toBe('执行中')
    vi.advanceTimersByTime(2100)
    await flushPromises()
    expect(getRunStatus).toHaveBeenCalledWith(99, { silent: true })
    wrapper.unmount()  // 触发 onUnmounted 清理定时器
    vi.useRealTimers()
  })

  it('无执行记录的用例状态列显示 -', async () => {
    getCases.mockResolvedValueOnce({
      data: {
        results: [{
          id: 8, name: '新用例', script_name: '', retry_counts: 1,
          join_concurrency: false, join_monitor: false, created_at: '2026-09-03T14:00:00',
          last_run_status: null, last_run_id: null, last_run_at: null,
        }],
        total: 1,
      },
    })
    const wrapper = await mountView()
    await flushPromises()
    expect(statusTag(wrapper)).toBeUndefined()
    expect(wrapper.find('.el-table__row').text()).toContain('-')
  })
})

describe('CaseListView 轮询容错（issue #69 WS-A）', () => {
  const STATUS_LABELS = ['排队中', '执行中', '成功', '失败', '超时']
  const statusTag = (wrapper) =>
    wrapper.findAll('.el-table__row .el-tag').find((t) => STATUS_LABELS.includes(t.text()))
  const runningRowPayload = () => ({
    data: {
      results: [{
        id: 7, name: '登录流程用例', script_name: '', retry_counts: 1,
        join_concurrency: false, join_monitor: false, created_at: '2026-09-03T14:00:00',
        last_run_status: 'running', last_run_id: 99, last_run_at: null,
      }],
      total: 1,
    },
  })
  const tick = async (ms = 2100) => {
    vi.advanceTimersByTime(ms)
    await flushPromises()
  }

  it('连续失败 3 次才停轮询：对账刷新列表 + 提示，不本地误标失败', async () => {
    vi.useFakeTimers()
    const errSpy = vi.spyOn(ElMessage, 'error').mockImplementation(() => {})
    getCases.mockResolvedValueOnce(runningRowPayload())
    const wrapper = await mountView()
    await flushPromises()
    getRunStatus.mockClear()
    getCases.mockClear()
    getRunStatus.mockRejectedValueOnce(new Error('502 Bad Gateway'))
      .mockRejectedValueOnce(new Error('502 Bad Gateway'))
      .mockRejectedValueOnce(new Error('502 Bad Gateway'))
    // 前两次失败：轮询继续，无提示、无对账、状态仍是执行中
    await tick()
    await tick()
    expect(getRunStatus).toHaveBeenCalledTimes(2)
    expect(errSpy).not.toHaveBeenCalled()
    expect(getCases).not.toHaveBeenCalled()
    expect(statusTag(wrapper)?.text()).toBe('执行中')
    // 第三次连续失败：停轮询 + fetchCases 对账（默认 mock 空列表）+ 提示；不本地标 failed
    await tick()
    expect(getRunStatus).toHaveBeenCalledTimes(3)
    expect(getCases).toHaveBeenCalledTimes(1)
    expect(errSpy).toHaveBeenCalledWith('状态追踪中断，已为您刷新列表')
    expect(statusTag(wrapper)?.text()).not.toBe('失败')
    // 已停表：再推进时间不再有新调用
    await tick(6500)
    expect(getRunStatus).toHaveBeenCalledTimes(3)
    errSpy.mockRestore()
    wrapper.unmount()
    vi.useRealTimers()
  })

  it('失败 1-2 次后成功一次即清零计数（后续需重新累计 3 次才停）', async () => {
    vi.useFakeTimers()
    const errSpy = vi.spyOn(ElMessage, 'error').mockImplementation(() => {})
    getCases.mockResolvedValueOnce(runningRowPayload())
    const wrapper = await mountView()
    await flushPromises()
    getRunStatus.mockClear()
    // 先连续失败 2 次（不停表）
    getRunStatus.mockRejectedValueOnce(new Error('network'))
      .mockRejectedValueOnce(new Error('network'))
    await tick()
    await tick()
    expect(errSpy).not.toHaveBeenCalled()
    // 第三次成功（默认 mock 返回 running）：计数清零，轮询继续
    await tick()
    expect(getRunStatus).toHaveBeenCalledTimes(3)
    expect(statusTag(wrapper)?.text()).toBe('执行中')
    // 再失败 2 次：因计数已清零，仍不停表、无提示
    getRunStatus.mockRejectedValueOnce(new Error('network'))
      .mockRejectedValueOnce(new Error('network'))
    await tick()
    await tick()
    expect(getRunStatus).toHaveBeenCalledTimes(5)
    expect(errSpy).not.toHaveBeenCalled()
    // 第 3 次连续失败才停轮询：提示 + fetchCases 对账，不本地误标失败
    getRunStatus.mockRejectedValueOnce(new Error('network'))
    await tick()
    expect(getRunStatus).toHaveBeenCalledTimes(6)
    expect(errSpy).toHaveBeenCalledWith('状态追踪中断，已为您刷新列表')
    expect(statusTag(wrapper)?.text()).not.toBe('失败')
    errSpy.mockRestore()
    wrapper.unmount()
    vi.useRealTimers()
  })

  it('轮询 404（run 已删/不存在）：立即停表 + fetchCases 对账，不计失败、不弹错', async () => {
    vi.useFakeTimers()
    const errSpy = vi.spyOn(ElMessage, 'error').mockImplementation(() => {})
    getCases.mockResolvedValueOnce(runningRowPayload())
    const wrapper = await mountView()
    await flushPromises()
    getRunStatus.mockClear()
    getCases.mockClear()
    const notFound = Object.assign(new Error('Not Found'), { response: { status: 404 } })
    getRunStatus.mockRejectedValueOnce(notFound)
    // 单次 404 即停表对账（区别于其它错误需连续 3 次）
    await tick()
    expect(getRunStatus).toHaveBeenCalledTimes(1)
    expect(getCases).toHaveBeenCalledTimes(1)
    expect(errSpy).not.toHaveBeenCalled()
    // 已停表：再推进时间不再有新调用
    await tick(6500)
    expect(getRunStatus).toHaveBeenCalledTimes(1)
    expect(getCases).toHaveBeenCalledTimes(1)
    errSpy.mockRestore()
    wrapper.unmount()
    vi.useRealTimers()
  })

  it('轮询请求携带 { silent: true } 配置（抖动失败不弹全局 toast）', async () => {
    vi.useFakeTimers()
    const errSpy = vi.spyOn(ElMessage, 'error').mockImplementation(() => {})
    getCases.mockResolvedValueOnce(runningRowPayload())
    const wrapper = await mountView()
    await flushPromises()
    getRunStatus.mockClear()
    getRunStatus.mockRejectedValueOnce(new Error('network'))
    await tick()
    expect(getRunStatus).toHaveBeenCalledWith(99, { silent: true })
    expect(errSpy).not.toHaveBeenCalled()
    errSpy.mockRestore()
    wrapper.unmount()
    vi.useRealTimers()
  })

  it('列表无进行中 run 时不启动轮询', async () => {
    vi.useFakeTimers()
    getCases.mockResolvedValueOnce({
      data: {
        results: [{
          id: 8, name: '已完成用例', script_name: '', retry_counts: 1,
          join_concurrency: false, join_monitor: false, created_at: '2026-09-03T14:00:00',
          last_run_status: 'success', last_run_id: 88, last_run_at: '2026-09-19T22:00:00',
        }],
        total: 1,
      },
    })
    const wrapper = await mountView()
    await flushPromises()
    getRunStatus.mockClear()
    await tick(6500)
    expect(getRunStatus).not.toHaveBeenCalled()
    wrapper.unmount()
    vi.useRealTimers()
  })
})

describe('CaseListView 逐步截图开关（平台级）', () => {
  const openCreate = async (wrapper) => {
    await openCreateViaAdvanced(wrapper)  // BR-7：经「高级 ▾」下拉打开
    return wrapper.findAll('.el-overlay-dialog')
      .find((o) => o.attributes('aria-label') === '新建用例')
  }
  const findShotSwitch = (overlay) => {
    const item = overlay.findAll('.el-form-item')
      .find((f) => f.text().includes('逐步截图'))
    return item?.find('.el-switch')
  }

  it('新建对话框含「逐步截图」开关（默认关）', async () => {
    const wrapper = await mountView()
    const overlay = await openCreate(wrapper)
    const sw = findShotSwitch(overlay)
    expect(sw).toBeTruthy()
    expect(sw.classes()).not.toContain('is-checked')
  })

  it('开启开关后创建用例 payload 含 screenshot_all=true', async () => {
    const wrapper = await mountView()
    const overlay = await openCreate(wrapper)
    await overlay.find('input[placeholder="请输入用例名称"]').setValue('截图用例')
    await findShotSwitch(overlay).trigger('click')
    await overlay.find('.el-dialog__footer .el-button--primary').trigger('click')
    await flushPromises()
    expect(createCase).toHaveBeenCalledWith(1, expect.objectContaining({
      name: '截图用例', screenshot_all: true,
    }))
  })

  it('编辑回填：已开启用例的开关显示开', async () => {
    getCases.mockResolvedValueOnce({
      data: {
        results: [{
          id: 7, name: '截图用例', script_name: '', retry_counts: 1,
          join_concurrency: false, join_monitor: false, screenshot_all: true,
          created_at: '2026-09-03T14:00:00',
        }],
        total: 1,
      },
    })
    const wrapper = await mountView()
    await flushPromises()
    await wrapper.findAll('.el-table__row button').find((b) => b.text() === '编辑').trigger('click')
    await flushPromises()
    const overlay = wrapper.findAll('.el-overlay-dialog')
      .find((o) => o.attributes('aria-label') === '编辑用例')
    expect(findShotSwitch(overlay).classes()).toContain('is-checked')
  })
})

describe('CaseListView 重新录制入口（US-ENTRY-02）', () => {
  const CASE_ROW = {
    id: 7, name: '登录流程', script_name: 'recorded_1_7.py', retry_counts: 4,
    join_concurrency: false, join_monitor: false, screenshot_all: false,
    created_at: '2026-09-03T14:00:00',
  }
  const mountWithCase = async () => {
    getCases.mockResolvedValueOnce({ data: { results: [CASE_ROW], total: 1 } })
    const wrapper = await mountView()
    await flushPromises()
    return wrapper
  }
  const openDialog = async (wrapper) => {
    await wrapper.findAll('.el-table__row button').find((b) => b.text() === '重新录制').trigger('click')
    await flushPromises()
    return wrapper.findAll('.el-overlay-dialog')
      .find((o) => o.attributes('aria-label') === `重新录制：${CASE_ROW.name}`)
  }

  it('操作列渲染「重新录制」按钮', async () => {
    const wrapper = await mountWithCase()
    expect(wrapper.findAll('.el-table__row button').find((b) => b.text() === '重新录制')).toBeTruthy()
  })

  it('点击弹出对话框：标题含用例名 + 继承属性文案 + 默认第一环境', async () => {
    const wrapper = await mountWithCase()
    const overlay = await openDialog(wrapper)
    expect(overlay).toBeTruthy()
    // BR-2 继承文案：逐步截图/重试次数取CASE_ROW现值
    expect(overlay.text()).toContain('逐步截图（关闭）')
    expect(overlay.text()).toContain('重试次数（4）')
    expect(overlay.find('.el-select').text()).toContain('https://dev.example.com')
  })

  it('确认后调用 rerecordCase 并跳转新会话页', async () => {
    const wrapper = await mountWithCase()
    const overlay = await openDialog(wrapper)
    await overlay.find('.el-dialog__footer .el-button--primary').trigger('click')
    await flushPromises()
    expect(rerecordCase).toHaveBeenCalledWith(7, {
      operation_id: expect.any(String),  // #128 D1 批二：创建编排幂等/指纹
      host: 'https://dev.example.com', ignore_https_errors: true, auth_mode: 'anonymous',
    })
    expect(testRouter.currentRoute.value.path).toBe('/ui-auto/projects/1/record-sessions/456')
  })

  it('US-ENV-02 审核：重录默认不带 viewport（继承用例）；勾选覆盖后带新值', async () => {
    const wrapper = await mountWithCase()
    const overlay = await openDialog(wrapper)
    // 默认继承：提示文案含用例视口/默认口径，payload 不带 viewport
    expect(overlay.text()).toContain('默认继承用例录制分辨率')
    // 勾选「本次修改分辨率」→ 输入框出现（el-checkbox 点 input 本体才驱动 v-model）
    await overlay.find('.el-checkbox input[type="checkbox"]').setValue(true)
    await flushPromises()
    const nums = overlay.findAll('.el-input-number input')
    expect(nums.length).toBe(2)
    await nums[0].setValue(1920)
    await nums[1].setValue(1080)
    await overlay.find('.el-dialog__footer .el-button--primary').trigger('click')
    await flushPromises()
    expect(rerecordCase).toHaveBeenCalledWith(7, {
      operation_id: expect.any(String),  // #128 D1 批二：创建编排幂等/指纹
      host: 'https://dev.example.com', ignore_https_errors: true, auth_mode: 'anonymous',
      viewport: { width: 1920, height: 1080 },
    })
  })

  it('畸形环境地址时「开始录制」禁用（BUG-023 同口径）', async () => {
    const wrapper = await mountWithCase()
    const overlay = await openDialog(wrapper)
    const footerBtn = overlay.find('.el-dialog__footer .el-button--primary')
    const sel = overlay.findComponent({ name: 'ElSelect' })
    await sel.vm.$emit('update:modelValue', 'https://.com')
    await flushPromises()
    expect(footerBtn.attributes('disabled')).toBeDefined()
  })

  it('用例带来源会话时环境预填该会话 host（BR-2 环境继承）', async () => {
    getCases.mockResolvedValueOnce({
      data: { results: [{ ...CASE_ROW, source_session_id: 106 }], total: 1 },
    })
    const wrapper = await mountView()
    await flushPromises()
    const overlay = await openDialog(wrapper)
    expect(getRecordSession).toHaveBeenCalledWith(106)
    expect(overlay.find('.el-select').text()).toContain('https://last-record.example.com')
  })
})

describe('CaseListView HTTPS 证书放行开关（US-ENV-01）', () => {
  it('录制对话框开关预填项目级取值（mock=true）且提交显式值', async () => {
    const wrapper = await mountView()
    await flushPromises()
    await wrapper.findAll('button').find((b) => b.text().includes('人工录制')).trigger('click')
    await flushPromises()
    const overlay = wrapper.findAll('.el-overlay-dialog')
      .find((o) => o.attributes('aria-label') === '开始人工录制')
    // 预填项目级 ignore_https_errors=true → switch 为开
    const items = overlay.findAll('.el-form-item')
    const httpsItem = items.find((f) => f.text().includes('HTTPS 证书放行'))
    expect(httpsItem).toBeTruthy()
    expect(httpsItem.find('.el-switch').classes()).toContain('is-checked')
    // 提交时 payload 带显式值
    await overlay.find('input[placeholder="如：登录流程录制"]').setValue('X')
    await overlay.find('.el-dialog__footer .el-button--primary').trigger('click')
    await flushPromises()
    expect(createRecordSession).toHaveBeenCalledWith(1, expect.objectContaining({
      ignore_https_errors: true,
    }))
  })

  it('重录对话框带 HTTPS 放行开关（预填项目级取值）', async () => {
    getCases.mockResolvedValueOnce({
      data: {
        results: [{
          id: 7, name: '登录流程', script_name: 'recorded_1_7.py', retry_counts: 1,
          join_concurrency: false, join_monitor: false, screenshot_all: false,
          created_at: '2026-09-03T14:00:00',
        }],
        total: 1,
      },
    })
    const wrapper = await mountView()
    await flushPromises()
    await wrapper.findAll('.el-table__row button').find((b) => b.text() === '重新录制').trigger('click')
    await flushPromises()
    const overlay = wrapper.findAll('.el-overlay-dialog')
      .find((o) => o.attributes('aria-label') === '重新录制：登录流程')
    const httpsItem = overlay.findAll('.el-form-item')
      .find((f) => f.text().includes('HTTPS 证书放行'))
    expect(httpsItem).toBeTruthy()
    expect(httpsItem.find('.el-switch').classes()).toContain('is-checked')
  })
})

describe('CaseListView 分辨率 viewport（US-ENV-02）', () => {
  const openRecord = async (wrapper) => {
    await wrapper.findAll('button').find((b) => b.text().includes('人工录制')).trigger('click')
    await flushPromises()
    const overlay = wrapper.findAll('.el-overlay-dialog')
      .find((o) => o.attributes('aria-label') === '开始人工录制')
    // 展开高级折叠区（分辨率行在折叠面板内）
    await overlay.find('.el-collapse-item__header').trigger('click')
    await flushPromises()
    return overlay
  }
  // 外层 form-item 包裹整个折叠面板（文本同含「分辨率」），须排除含「重试次数」的外层项
  const viewportItem = (overlay) =>
    overlay.findAll('.el-form-item')
      .find((f) => f.text().includes('分辨率') && !f.text().includes('重试次数'))
  const viewportInputs = (overlay) =>
    viewportItem(overlay).findAllComponents({ name: 'ElInputNumber' })

  it('高级折叠区含分辨率宽×高两个数字输入（默认 1280×720 + 不可改提示）', async () => {
    const wrapper = await mountView()
    const overlay = await openRecord(wrapper)
    const inputs = viewportInputs(overlay)
    expect(inputs.length).toBe(2)
    expect(inputs[0].props('modelValue')).toBe(1280)
    expect(inputs[1].props('modelValue')).toBe(720)
    expect(viewportItem(overlay).text()).toContain('创建后不可修改，变更请重录')
  })

  it('修改宽高后提交 payload 带对应 viewport', async () => {
    const wrapper = await mountView()
    const overlay = await openRecord(wrapper)
    const inputs = viewportInputs(overlay)
    // 经 ElInputNumber 公开接口提交值（等价用户输入；jsdom 中键盘交互不可靠，同既有口径）
    await inputs[0].vm.$emit('update:modelValue', 1920)
    await inputs[1].vm.$emit('update:modelValue', 1080)
    await flushPromises()
    await overlay.find('input[placeholder="如：登录流程录制"]').setValue('大屏录制')
    await overlay.find('.el-dialog__footer .el-button--primary').trigger('click')
    await flushPromises()
    expect(createRecordSession).toHaveBeenCalledWith(1, expect.objectContaining({
      name: '大屏录制',
      viewport: { width: 1920, height: 1080 },
    }))
  })

  it('非法宽度即时校验：错误提示 + 提交按钮禁用 + 不调 API', async () => {
    // EP 2.14 的 form-item 错误提示经 refDebounced(100ms) 渲染，需真实定时器等待
    const waitErrorDebounce = async () => {
      await new Promise((r) => setTimeout(r, 150))
      await flushPromises()
    }
    createRecordSession.mockClear()  // 本文件无全局 clearAllMocks，手动清空调用记录
    const wrapper = await mountView()
    const overlay = await openRecord(wrapper)
    const inputs = viewportInputs(overlay)
    // 默认合法 → 无错误、按钮可点
    expect(viewportItem(overlay).find('.el-form-item__error').exists()).toBe(false)
    const submitBtn = () => overlay.find('.el-dialog__footer .el-button--primary')
    expect(submitBtn().attributes('disabled')).toBeUndefined()
    // 宽度低于下限 → 即时错误 + 禁用
    await inputs[0].vm.$emit('update:modelValue', 100)
    await waitErrorDebounce()
    expect(viewportItem(overlay).find('.el-form-item__error').text()).toContain('320~3840')
    expect(submitBtn().attributes('disabled')).toBeDefined()
    await submitBtn().trigger('click')
    await flushPromises()
    expect(createRecordSession).not.toHaveBeenCalled()
    // 高度超出上限 → 同样拦截
    await inputs[0].vm.$emit('update:modelValue', 1280)
    await inputs[1].vm.$emit('update:modelValue', 4000)
    await waitErrorDebounce()
    expect(viewportItem(overlay).find('.el-form-item__error').text()).toContain('240~2160')
    expect(submitBtn().attributes('disabled')).toBeDefined()
  })
})


describe('CaseListView 前置用例绑定（US-REUSE-01）', () => {
  const ROWS = [
    {
      id: 7, name: '主用例', script_name: 'main.py', retry_counts: 1,
      join_concurrency: false, join_monitor: false, screenshot_all: false,
      created_at: '2026-09-03T14:00:00', pre_cases: [8],
    },
    {
      id: 8, name: '公共登录', script_name: 'login.py', retry_counts: 1,
      join_concurrency: false, join_monitor: false, screenshot_all: false,
      created_at: '2026-09-03T14:00:00', pre_cases: [],
    },
    {
      id: 9, name: '公共数据准备', script_name: 'seed.py', retry_counts: 1,
      join_concurrency: false, join_monitor: false, screenshot_all: false,
      created_at: '2026-09-03T14:00:00', pre_cases: [],
    },
  ]
  const mountWithRows = async (rows = ROWS) => {
    // 列表拉取与对话框内前置候选拉取共用 getCases；置为持久实现保证两次调用同数据
    getCases.mockResolvedValue({ data: { results: rows, total: rows.length } })
    const wrapper = await mountView()
    await flushPromises()
    return wrapper
  }
  const openEdit = async (wrapper) => {
    await wrapper.findAll('.el-table__row')[0].findAll('button')
      .find((b) => b.text() === '编辑').trigger('click')
    await flushPromises()
    return wrapper.findAll('.el-overlay-dialog')
      .find((o) => o.attributes('aria-label') === '编辑用例')
  }
  const preFormItem = (overlay) =>
    overlay.findAll('.el-form-item').find((f) => f.text().includes('前置用例'))

  it('编辑回填：已绑前置按序展示在已选列表（名称由同项目用例候选解析）', async () => {
    const wrapper = await mountWithRows()
    const overlay = await openEdit(wrapper)
    const items = preFormItem(overlay).findAll('.pre-case-item')
    expect(items).toHaveLength(1)
    expect(items[0].text()).toContain('公共登录')
  })

  it('选择前置并上下移后保存，PATCH payload 含有序 pre_cases', async () => {
    const wrapper = await mountWithRows()
    const overlay = await openEdit(wrapper)
    // 经 ElSelect 公开接口提交多选值（jsdom 中下拉交互不可靠，同既有口径）
    const sel = preFormItem(overlay).findComponent({ name: 'ElSelect' })
    await sel.vm.$emit('update:modelValue', [8, 9])
    await flushPromises()
    let items = preFormItem(overlay).findAll('.pre-case-item')
    expect(items).toHaveLength(2)
    expect(items[0].text()).toContain('公共登录')
    expect(items[1].text()).toContain('公共数据准备')
    // 第一项「下移」→ 顺序变为 [9, 8]
    await items[0].findAll('button').find((b) => b.text() === '下移').trigger('click')
    await flushPromises()
    items = preFormItem(overlay).findAll('.pre-case-item')
    expect(items[0].text()).toContain('公共数据准备')
    expect(items[1].text()).toContain('公共登录')
    // 保存 → PATCH payload 带保序 pre_cases
    await overlay.find('.el-dialog__footer .el-button--primary').trigger('click')
    await flushPromises()
    expect(updateCase).toHaveBeenCalledWith(7, expect.objectContaining({
      pre_cases: [9, 8],
    }))
  })

  it('删除遇 400 bound_count 时二次确认，确认后带 force=1 重发删除', async () => {
    const wrapper = await mountWithRows([ROWS[0]])
    deleteCase.mockClear()  // 本文件无全局 clearAllMocks，手动清空调用记录
    deleteCase.mockRejectedValueOnce(Object.assign(new Error('该用例被其他用例绑定为前置'), {
      response: { status: 400, data: { code: 400, message: '该用例被其他用例绑定为前置', data: { bound_count: 2 } } },
      __handled: true,
    }))
    const confirmSpy = vi.spyOn(ElMessageBox, 'confirm').mockResolvedValue('confirm')
    await wrapper.findAll('.el-table__row button').find((b) => b.text() === '删除').trigger('click')
    await flushPromises()
    await flushPromises()
    await flushPromises()
    // 两次确认：删除警告 → 绑定提示
    expect(confirmSpy).toHaveBeenCalledTimes(2)
    expect(confirmSpy.mock.calls[1][0]).toBe('该用例被 2 个用例绑定为前置，删除后自动解除绑定')
    // 首次普通删除（400）→ 确认后 force 重发
    expect(deleteCase).toHaveBeenCalledWith(7)
    expect(deleteCase).toHaveBeenCalledWith(7, { force: 1 })
    confirmSpy.mockRestore()
  })

  it('绑定提示中取消则不重发删除（保留用例与绑定）', async () => {
    const wrapper = await mountWithRows([ROWS[0]])
    deleteCase.mockClear()
    deleteCase.mockRejectedValueOnce(Object.assign(new Error('该用例被其他用例绑定为前置'), {
      response: { status: 400, data: { code: 400, message: '该用例被其他用例绑定为前置', data: { bound_count: 1 } } },
      __handled: true,
    }))
    const confirmSpy = vi.spyOn(ElMessageBox, 'confirm')
      .mockResolvedValueOnce('confirm')   // 首次删除警告：确认
      .mockRejectedValueOnce('cancel')    // 绑定提示：取消
    await wrapper.findAll('.el-table__row button').find((b) => b.text() === '删除').trigger('click')
    await flushPromises()
    await flushPromises()
    await flushPromises()
    expect(confirmSpy).toHaveBeenCalledTimes(2)
    expect(deleteCase).toHaveBeenCalledTimes(1)  // 仅首次普通删除，未带 force 重发
    expect(deleteCase).not.toHaveBeenCalledWith(7, { force: 1 })
    confirmSpy.mockRestore()
  })

  it('#85：删除确认框列出受影响用例名单（bound_cases 随 400 透出）', async () => {
    const wrapper = await mountWithRows([ROWS[0]])
    deleteCase.mockClear()
    deleteCase.mockRejectedValueOnce(Object.assign(new Error('x'), {
      response: { status: 400, data: { code: 400, message: 'x', data: { bound_count: 2, bound_cases: [{ id: 8, name: '登录前置' }, { id: 9, name: '下单前置' }] } } },
      __handled: true,
    }))
    const confirmSpy = vi.spyOn(ElMessageBox, 'confirm').mockResolvedValue('confirm')
    await wrapper.findAll('.el-table__row button').find((b) => b.text() === '删除').trigger('click')
    await flushPromises()
    await flushPromises()
    await flushPromises()
    expect(confirmSpy.mock.calls[1][0]).toContain('「登录前置」')
    expect(confirmSpy.mock.calls[1][0]).toContain('「下单前置」')
    confirmSpy.mockRestore()
  })

  it('#85：名单超 5 个折叠为「等 N 个用例」', async () => {
    const wrapper = await mountWithRows([ROWS[0]])
    deleteCase.mockClear()
    const six = Array.from({ length: 6 }, (unused, i) => ({ id: i + 10, name: `前置${i + 1}` }))
    deleteCase.mockRejectedValueOnce(Object.assign(new Error('x'), {
      response: { status: 400, data: { code: 400, message: 'x', data: { bound_count: 6, bound_cases: six } } },
      __handled: true,
    }))
    const confirmSpy = vi.spyOn(ElMessageBox, 'confirm').mockResolvedValue('confirm')
    await wrapper.findAll('.el-table__row button').find((b) => b.text() === '删除').trigger('click')
    await flushPromises()
    await flushPromises()
    await flushPromises()
    const text = confirmSpy.mock.calls[1][0]
    expect(text).toContain('等 6 个用例')
    expect(text).not.toContain('「前置6」')
    confirmSpy.mockRestore()
  })

})

describe('CaseListView 数据表（US-REUSE-02）', () => {
  const CASE_ROW = {
    id: 7, name: '数据驱动用例', script_name: 'd.py', retry_counts: 1,
    join_concurrency: false, join_monitor: false, screenshot_all: false,
    created_at: '2026-09-03T14:00:00', source_session_id: 106,
    data_sheet: [{ username: 'admin' }],
  }
  // 来源会话步骤：两个 input 步标记了 param_name（username/password），click 步未标记
  const SESSION_STEPS = {
    data: {
      results: [
        { id: 1, seq: 1, action: 'input', method: 'css selector', value: '#u', input_value: '', element: null, extra: { param_name: 'username' } },
        { id: 2, seq: 2, action: 'input', method: 'css selector', value: '#p', input_value: '', element: null, extra: { param_name: 'password' } },
        { id: 3, seq: 3, action: 'click', method: 'css selector', value: '#b', input_value: '', element: null, extra: {} },
      ],
      total: 3,
    },
  }

  beforeEach(() => {
    setActivePinia(createPinia())
    getCases.mockResolvedValue({ data: { results: [CASE_ROW], total: 1 } })
    getRecordSteps.mockClear()
    getRecordSteps.mockResolvedValue(structuredClone(SESSION_STEPS))
    updateCase.mockClear()
    createCase.mockClear()
  })

  const openEdit = async (wrapper) => {
    await wrapper.findAll('.el-table__row button').find((b) => b.text() === '编辑').trigger('click')
    await flushPromises()
    return wrapper.findAll('.el-overlay-dialog')
      .find((o) => o.attributes('aria-label') === '编辑用例')
  }
  const sheetFormItem = (overlay) =>
    overlay.findAll('.el-form-item').find((f) => f.text().includes('数据表'))

  it('编辑对话框「数据表」区：参数列=已存行键 ∪ 来源会话标记的 param_name 集合', async () => {
    const wrapper = await mountView()
    await flushPromises()
    const overlay = await openEdit(wrapper)
    expect(getRecordSteps).toHaveBeenCalledWith(106)
    const item = sheetFormItem(overlay)
    expect(item).toBeTruthy()
    const tags = item.findAll('.data-sheet-col-tag')
    expect(tags.map((t) => t.text())).toEqual(['username', 'password'])
    // 已存数据行回填到表格
    expect(overlay.findAll('.data-sheet-table .el-table__row').length).toBe(1)
  })

  it('数据表行编辑随保存进 PATCH payload（新增行 + 缺列补空串）', async () => {
    const wrapper = await mountView()
    await flushPromises()
    const overlay = await openEdit(wrapper)
    const item = sheetFormItem(overlay)
    await item.findAll('button').find((b) => b.text() === '添加行').trigger('click')
    await flushPromises()
    const rows = overlay.findAll('.data-sheet-table .el-table__row')
    expect(rows.length).toBe(2)
    await rows[1].findAll('input')[0].setValue('bob')  // 第二行 username 列
    await flushPromises()
    await overlay.find('.el-dialog__footer .el-button--primary').trigger('click')
    await flushPromises()
    expect(updateCase).toHaveBeenCalledWith(7, expect.objectContaining({
      data_sheet: [
        { username: 'admin', password: '' },
        { username: 'bob', password: '' },
      ],
    }))
  })

  it('数据表达 50 行上限时拦截添加（按钮禁用 + 行数不增）', async () => {
    const fifty = Array.from({ length: 50 }, (_, i) => ({ username: `u${i}` }))
    getCases.mockResolvedValue({ data: { results: [{ ...CASE_ROW, data_sheet: fifty }], total: 1 } })
    const wrapper = await mountView()
    await flushPromises()
    const overlay = await openEdit(wrapper)
    const item = sheetFormItem(overlay)
    const addBtn = item.findAll('button').find((b) => b.text() === '添加行')
    expect(addBtn.attributes('disabled')).toBeDefined()
    expect(item.text()).toContain('已达 50 行上限')
    await addBtn.trigger('click')
    await flushPromises()
    expect(overlay.findAll('.data-sheet-table .el-table__row').length).toBe(50)
  })

  it('手建用例：无来源会话时手输参数列，行编辑随创建进 POST payload', async () => {
    getCases.mockResolvedValue({ data: { results: [], total: 0 } })
    const wrapper = await mountView()
    await flushPromises()
    await openCreateViaAdvanced(wrapper)
    const overlay = wrapper.findAll('.el-overlay-dialog')
      .find((o) => o.attributes('aria-label') === '新建用例')
    const item = sheetFormItem(overlay)
    expect(item.findAll('.data-sheet-col-tag').length).toBe(0)  // 无来源会话：初始无列
    await item.find('input[placeholder="加参数列名"]').setValue('keyword')
    await item.findAll('button').find((b) => b.text() === '添加列').trigger('click')
    await flushPromises()
    expect(item.findAll('.data-sheet-col-tag').map((t) => t.text())).toEqual(['keyword'])
    await item.findAll('button').find((b) => b.text() === '添加行').trigger('click')
    await flushPromises()
    await overlay.findAll('.data-sheet-table .el-table__row')[0].find('input').setValue('hello')
    await overlay.find('input[placeholder="请输入用例名称"]').setValue('数据用例')
    await overlay.find('.el-dialog__footer .el-button--primary').trigger('click')
    await flushPromises()
    expect(createCase).toHaveBeenCalledWith(1, expect.objectContaining({
      name: '数据用例',
      data_sheet: [{ keyword: 'hello' }],
    }))
  })
})

describe('CaseListView 前置链路可视 + 导出会话开关（#74/#41）', () => {
  const ROWS = [
    {
      id: 7, name: '主用例', script_name: 'main.py', retry_counts: 1,
      join_concurrency: false, join_monitor: false, screenshot_all: false,
      created_at: '2026-09-03T14:00:00', pre_cases: [8, 9, 10],
      pre_case_items: [
        { id: 8, name: '公共登录', last_duration_ms: 90000 },
        { id: 9, name: '公共数据准备', last_duration_ms: 12000 },
        { id: 10, name: '清缓存', last_duration_ms: null },
      ],
      export_session_state: false,
    },
    {
      id: 8, name: '公共登录', script_name: 'login.py', retry_counts: 1,
      join_concurrency: false, join_monitor: false, screenshot_all: false,
      created_at: '2026-09-03T14:00:00', pre_cases: [], pre_case_items: [],
      export_session_state: false,
    },
    {
      id: 9, name: '公共数据准备', script_name: 'seed.py', retry_counts: 1,
      join_concurrency: false, join_monitor: false, screenshot_all: false,
      created_at: '2026-09-03T14:00:00', pre_cases: [], pre_case_items: [],
      export_session_state: false,
    },
    {
      id: 10, name: '清缓存', script_name: 'clean.py', retry_counts: 1,
      join_concurrency: false, join_monitor: false, screenshot_all: false,
      created_at: '2026-09-03T14:00:00', pre_cases: [], pre_case_items: [],
      export_session_state: false,
    },
    {
      id: 11, name: '独立耗时用例', script_name: 'solo.py', retry_counts: 1,
      join_concurrency: false, join_monitor: false, screenshot_all: false,
      created_at: '2026-09-03T14:00:00', pre_cases: [], pre_case_items: [],
      export_session_state: false, last_duration_ms: 45000,
    },
    {
      id: 12, name: '从不成功用例', script_name: 'none.py', retry_counts: 1,
      join_concurrency: false, join_monitor: false, screenshot_all: false,
      created_at: '2026-09-03T14:00:00', pre_cases: [], pre_case_items: [],
      export_session_state: false, last_duration_ms: null,
    },
  ]
  const mountWithRows = async (rows = ROWS) => {
    getCases.mockResolvedValue({ data: { results: rows, total: rows.length } })
    const wrapper = await mountView()
    await flushPromises()
    return wrapper
  }
  const openEdit = async (wrapper) => {
    await wrapper.findAll('.el-table__row')[0].findAll('button')
      .find((b) => b.text() === '编辑').trigger('click')
    await flushPromises()
    return wrapper.findAll('.el-overlay-dialog')
      .find((o) => o.attributes('aria-label') === '编辑用例')
  }
  const preFormItem = (overlay) =>
    overlay.findAll('.el-form-item').find((f) => f.text().includes('前置用例'))
  const exportFormItem = (overlay) =>
    overlay.findAll('.el-form-item').find((f) => f.text().includes('导出会话登录态'))

  it('编辑对话框已选前置名称旁显示耗时小字（约 x.x 分 / 约 xs / 无记录）', async () => {
    const wrapper = await mountWithRows()
    const overlay = await openEdit(wrapper)
    const items = preFormItem(overlay).findAll('.pre-case-item')
    expect(items).toHaveLength(3)
    expect(items[0].text()).toContain('公共登录')
    expect(items[0].find('.pre-case-duration').text()).toBe('约 1.5 分')
    expect(items[1].find('.pre-case-duration').text()).toBe('约 12s')
    expect(items[2].find('.pre-case-duration').text()).toBe('无记录')
  })

  it('前置列表上方汇总执行计划「将依次执行：前置A → 前置B → 前置C → 本用例」', async () => {
    const wrapper = await mountWithRows()
    const overlay = await openEdit(wrapper)
    const plan = preFormItem(overlay).find('.pre-case-plan')
    expect(plan.exists()).toBe(true)
    expect(plan.text()).toBe('将依次执行：公共登录 → 公共数据准备 → 清缓存 → 主用例')
  })

  it('导出会话开关恒可用：清空前置不禁用不复位（#41 语义还原为用例自身属性）', async () => {
    const wrapper = await mountWithRows()
    const overlay = await openEdit(wrapper)
    const sw = () => exportFormItem(overlay).find('.el-switch')
    // 已绑前置 → 开关可用
    expect(sw().attributes('class')).not.toContain('is-disabled')
    // 打开开关 → 清空前置 → 开关保持开、且仍可用（不再有强制复位 watch）
    await sw().trigger('click')
    await flushPromises()
    expect(sw().attributes('class')).toContain('is-checked')
    const sel = preFormItem(overlay).findComponent({ name: 'ElSelect' })
    await sel.vm.$emit('update:modelValue', [])
    await flushPromises()
    expect(sw().attributes('class')).not.toContain('is-disabled')
    expect(sw().attributes('class')).toContain('is-checked')
    expect(preFormItem(overlay).find('.pre-case-plan').exists()).toBe(false)
  })

  it('无前置用例也能开启导出开关，保存进 PATCH payload', async () => {
    const wrapper = await mountWithRows()
    // 第二行（id=8 公共登录）无前置
    await wrapper.findAll('.el-table__row')[1].findAll('button')
      .find((b) => b.text() === '编辑').trigger('click')
    await flushPromises()
    const overlay = wrapper.findAll('.el-overlay-dialog')
      .find((o) => o.attributes('aria-label') === '编辑用例')
    const sw = exportFormItem(overlay).find('.el-switch')
    expect(sw.attributes('class')).not.toContain('is-disabled')
    await sw.trigger('click')
    await flushPromises()
    await overlay.find('.el-dialog__footer .el-button--primary').trigger('click')
    await flushPromises()
    expect(updateCase).toHaveBeenCalledWith(8, expect.objectContaining({
      pre_cases: [],
      export_session_state: true,
    }))
  })

  it('新勾选的前置（不在本行 pre_case_items）取选项行自身 last_duration_ms，均无才显「无记录」', async () => {
    const wrapper = await mountWithRows()
    // 编辑 id=8（无已存前置），新勾选 11（有耗时）/12（无成功记录）——均不在任何 pre_case_items 里
    await wrapper.findAll('.el-table__row')[1].findAll('button')
      .find((b) => b.text() === '编辑').trigger('click')
    await flushPromises()
    const overlay = wrapper.findAll('.el-overlay-dialog')
      .find((o) => o.attributes('aria-label') === '编辑用例')
    const sel = preFormItem(overlay).findComponent({ name: 'ElSelect' })
    await sel.vm.$emit('update:modelValue', [11, 12])
    await flushPromises()
    const items = preFormItem(overlay).findAll('.pre-case-item')
    expect(items).toHaveLength(2)
    expect(items[0].text()).toContain('独立耗时用例')
    expect(items[0].find('.pre-case-duration').text()).toBe('约 45s')
    expect(items[1].text()).toContain('从不成功用例')
    expect(items[1].find('.pre-case-duration').text()).toBe('无记录')
  })

  it('开启导出开关后保存，PATCH payload 含 export_session_state=true', async () => {
    const wrapper = await mountWithRows()
    const overlay = await openEdit(wrapper)
    await exportFormItem(overlay).find('.el-switch').trigger('click')
    await flushPromises()
    await overlay.find('.el-dialog__footer .el-button--primary').trigger('click')
    await flushPromises()
    expect(updateCase).toHaveBeenCalledWith(7, expect.objectContaining({
      pre_cases: [8, 9, 10],
      export_session_state: true,
    }))
  })

  it('执行确认对话框透出执行计划文案（单个执行且绑前置）', async () => {
    const wrapper = await mountWithRows()
    await wrapper.findAll('.el-table__row')[0].findAll('button')
      .find((b) => b.text() === '执行').trigger('click')
    await flushPromises()
    const overlays = wrapper.findAll('.el-overlay-dialog')
    const runOverlay = overlays.find((o) => (o.attributes('aria-label') || '').includes('执行用例'))
    expect(runOverlay.text()).toContain('将依次执行：公共登录 → 公共数据准备 → 清缓存 → 主用例')
  })

  it('未绑前置的用例执行确认不显示执行计划行', async () => {
    const wrapper = await mountWithRows()
    await wrapper.findAll('.el-table__row')[1].findAll('button')
      .find((b) => b.text() === '执行').trigger('click')
    await flushPromises()
    const overlays = wrapper.findAll('.el-overlay-dialog')
    const runOverlay = overlays.find((o) => (o.attributes('aria-label') || '').includes('执行用例'))
    expect(runOverlay.text()).not.toContain('将依次执行')
  })

  // #126：前置删除软失效——列表标记 / 执行提醒 / 编辑打开清标
  const staleRows = () => ROWS.map((r) => (r.id === 7 ? { ...r, pre_case_stale: true } : r))

  it('前置曾失效用例在列表显示标记与 hover 说明', async () => {
    const wrapper = await mountWithRows(staleRows())
    const tag = wrapper.findAll('.el-table__row')[0].find('.pre-stale-tag')
    expect(tag.exists()).toBe(true)
    expect(tag.text()).toContain('前置曾失效')
    expect(wrapper.findAll('.el-table__row')[1].find('.pre-stale-tag').exists()).toBe(false)
  })

  it('单次执行确认框透出前置曾失效提醒', async () => {
    const wrapper = await mountWithRows(staleRows())
    await wrapper.findAll('.el-table__row')[0].findAll('button')
      .find((b) => b.text() === '执行').trigger('click')
    await flushPromises()
    const runOverlay = wrapper.findAll('.el-overlay-dialog')
      .find((o) => (o.attributes('aria-label') || '').includes('执行用例'))
    expect(runOverlay.find('.pre-stale-alert').exists()).toBe(true)
    expect(runOverlay.text()).toContain('执行链可能不完整')
  })

  it('打开编辑对话框（展示前置绑定区）即调 ack 清除软失效标记', async () => {
    ackPreCaseStale.mockClear()
    const wrapper = await mountWithRows(staleRows())
    await openEdit(wrapper)
    expect(ackPreCaseStale).toHaveBeenCalledWith(7)
  })
})

describe('CaseListView 表单校验提示（#67）', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
  })

  it('新建/编辑表单带 scroll-to-error：校验失败滚动到首个错误项', async () => {
    // jsdom 未实现 scrollIntoView，stub 后断言被调（EP 对首个 .is-error 项调用）
    const scrollSpy = vi.fn()
    const orig = window.HTMLElement.prototype.scrollIntoView
    window.HTMLElement.prototype.scrollIntoView = scrollSpy
    try {
      const wrapper = await mountView()
      await openCreateViaAdvanced(wrapper)
      const overlay = wrapper.findAll('.el-overlay-dialog')
        .find((o) => o.attributes('aria-label') === '新建用例')
      const form = overlay.findComponent({ name: 'ElForm' })
      // 属性存在性
      expect(form.props('scrollToError')).toBe(true)
      // jsdom 中 async-validator 拒绝链异常（form.validate 恒 resolve，见既有口径注释）；
      // 故 stub 字段 validate 拒绝 + 置 error 态（等价浏览器校验失败后的状态），驱动 EP 的 scrollToError 分支
      const nameField = form.vm.fields.find((f) => f.prop === 'name')
      vi.spyOn(nameField, 'validate').mockRejectedValue({ name: [{ message: '请输入用例名称' }] })
      nameField.validateState = 'error'
      await flushPromises()
      expect(overlay.find('.el-form-item.is-error').exists()).toBe(true)
      await expect(form.vm.validate()).rejects.toBeTruthy()
      expect(scrollSpy).toHaveBeenCalled()
      wrapper.unmount()
    } finally {
      window.HTMLElement.prototype.scrollIntoView = orig
    }
  })

  it('录制对话框表单同样带 scroll-to-error', async () => {
    const wrapper = await mountView()
    await wrapper.findAll('button').find((b) => b.text().includes('人工录制')).trigger('click')
    await flushPromises()
    const overlay = wrapper.findAll('.el-overlay-dialog')
      .find((o) => o.attributes('aria-label') === '开始人工录制')
    expect(overlay.findComponent({ name: 'ElForm' }).props('scrollToError')).toBe(true)
    wrapper.unmount()
  })
})

describe('CaseListView AI 不可用引导（#73）', () => {
  beforeEach(() => {
    setActivePinia(createPinia())  // 隔离用户态：staff 测试设置的 user 不泄漏到非管理员分支
  })

  const AI_UNAVAILABLE = {
    data: {
      providers: [{ name: 'ollama', available: false, reason: '服务不可达' }],
      current: { current_provider: 'ollama', model: '' },
    },
  }
  // tooltip 内容为 popper 懒渲染：mouseenter 触发体后从 body 查；
  // EP popper 展开带过渡定时器，需真实定时器等待
  const hoverButtonTooltip = async (wrapper, text) => {
    const span = wrapper.findAll('.toolbar-actions > span').find((s) => s.text().trim() === text)
    await span.trigger('mouseenter')
    await new Promise((r) => setTimeout(r, 300))
    await flushPromises()
  }
  // 历史用例残留的 teleport popper 可能仍在 body，取最后一个匹配项
  const lastPopperWith = (text) => {
    const all = Array.from(document.body.querySelectorAll('.el-popper'))
      .filter((p) => p.textContent.includes(text))
    return all[all.length - 1]
  }

  it('管理员：tooltip 含原因与「前往 AI 设置」，点击跳转 AI Provider 设置页', async () => {
    getAIProviders.mockResolvedValueOnce(AI_UNAVAILABLE)
    useUserStore().user = { username: 'admin', is_staff: true }
    const wrapper = await mountView()
    await flushPromises()
    await hoverButtonTooltip(wrapper, 'AI 录制')
    const popper = lastPopperWith('前往 AI 设置')
    expect(popper).toBeTruthy()
    expect(popper.textContent).toContain('服务不可达')
    popper.querySelector('.ai-settings-link').click()
    await flushPromises()
    expect(testRouter.currentRoute.value.path).toBe('/settings/ai-provider')
    wrapper.unmount()
  })

  it('管理员：「AI 生成步骤」不可用 tooltip 同样含「前往 AI 设置」', async () => {
    getAIProviders.mockResolvedValueOnce(AI_UNAVAILABLE)
    useUserStore().user = { username: 'admin', is_staff: true }
    const wrapper = await mountView()
    await flushPromises()
    await hoverButtonTooltip(wrapper, 'AI 生成步骤')
    expect(lastPopperWith('前往 AI 设置')).toBeTruthy()
    wrapper.unmount()
  })

  it('非管理员：tooltip 显示「需管理员配置」且无跳转链接', async () => {
    getAIProviders.mockResolvedValueOnce(AI_UNAVAILABLE)
    const wrapper = await mountView()  // userStore.user 默认 null = 非管理员
    await flushPromises()
    await hoverButtonTooltip(wrapper, 'AI 录制')
    const popper = lastPopperWith('需管理员配置')
    expect(popper).toBeTruthy()
    expect(popper.textContent).not.toContain('前往 AI 设置')
    expect(popper.querySelector('.ai-settings-link')).toBeNull()
    wrapper.unmount()
  })
})

describe('CaseListView 术语 tooltip（#71）', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
  })

  it('操作列「重新录制」按钮带一句话解释 tooltip', async () => {
    getCases.mockResolvedValueOnce({
      data: {
        results: [{
          id: 7, name: '登录流程', script_name: 'recorded_1_7.py', retry_counts: 1,
          join_concurrency: false, join_monitor: false, created_at: '2026-09-03T14:00:00',
        }],
        total: 1,
      },
    })
    const wrapper = await mountView()
    await flushPromises()
    const tip = wrapper.findAllComponents({ name: 'ElTooltip' })
      .find((t) => (t.props('content') || '').includes('覆盖本用例脚本'))
    expect(tip).toBeTruthy()
    expect(tip.find('button').text()).toBe('重新录制')
    wrapper.unmount()
  })
})

describe('CaseListView 数据表批量操作（#75）', () => {
  const CASE_ROW = {
    id: 7, name: '数据驱动用例', script_name: 'd.py', retry_counts: 1,
    join_concurrency: false, join_monitor: false, screenshot_all: false,
    created_at: '2026-09-03T14:00:00', source_session_id: 106,
    data_sheet: [],
  }
  // 来源会话步骤标记 username/password → 参数列 [username, password]
  const SESSION_STEPS = {
    data: {
      results: [
        { id: 1, seq: 1, action: 'input', method: 'css selector', value: '#u', input_value: '', element: null, extra: { param_name: 'username' } },
        { id: 2, seq: 2, action: 'input', method: 'css selector', value: '#p', input_value: '', element: null, extra: { param_name: 'password' } },
      ],
      total: 2,
    },
  }

  beforeEach(() => {
    setActivePinia(createPinia())
    getCases.mockResolvedValue({ data: { results: [{ ...CASE_ROW }], total: 1 } })
    getRecordSteps.mockClear()
    getRecordSteps.mockResolvedValue(structuredClone(SESSION_STEPS))
    updateCase.mockClear()
  })

  const openEdit = async (wrapper) => {
    await wrapper.findAll('.el-table__row button').find((b) => b.text() === '编辑').trigger('click')
    await flushPromises()
    return wrapper.findAll('.el-overlay-dialog')
      .find((o) => o.attributes('aria-label') === '编辑用例')
  }
  const sheetFormItem = (overlay) =>
    overlay.findAll('.el-form-item').find((f) => f.text().includes('数据表'))
  const sheetRows = (overlay) => overlay.findAll('.data-sheet-table .el-table__row')
  // 打开「粘贴多行」对话框并填入 TSV
  const openPaste = async (wrapper, overlay, tsv) => {
    await sheetFormItem(overlay).findAll('button').find((b) => b.text() === '粘贴多行').trigger('click')
    await flushPromises()
    const pasteOverlay = wrapper.findAll('.el-overlay-dialog')
      .find((o) => o.attributes('aria-label') === '粘贴多行')
    expect(pasteOverlay).toBeTruthy()
    if (tsv !== null) await pasteOverlay.find('textarea').setValue(tsv)
    await flushPromises()
    return pasteOverlay
  }
  const clickImport = async (pasteOverlay) => {
    await pasteOverlay.find('.el-dialog__footer .el-button--primary').trigger('click')
    await flushPromises()
  }

  it('粘贴 TSV 带表头（列同名、顺序不同）→ 按表头映射导入', async () => {
    const successSpy = vi.spyOn(ElMessage, 'success')
    const wrapper = await mountView()
    await flushPromises()
    const overlay = await openEdit(wrapper)
    const pasteOverlay = await openPaste(wrapper, overlay, 'password\tusername\np1\tu1\np2\tu2')
    await clickImport(pasteOverlay)
    expect(successSpy).toHaveBeenCalledWith('已导入 2 行')
    expect(sheetRows(overlay).length).toBe(2)
    // 保存后 payload 按参数列对齐，表头映射正确（password 列值不进 username）
    await overlay.find('.el-dialog__footer .el-button--primary').trigger('click')
    await flushPromises()
    expect(updateCase).toHaveBeenCalledWith(7, expect.objectContaining({
      data_sheet: [
        { username: 'u1', password: 'p1' },
        { username: 'u2', password: 'p2' },
      ],
    }))
    successSpy.mockRestore()
    wrapper.unmount()
  })

  it('粘贴 TSV 无表头 → 全部行当数据、按列顺序映射', async () => {
    const wrapper = await mountView()
    await flushPromises()
    const overlay = await openEdit(wrapper)
    const pasteOverlay = await openPaste(wrapper, overlay, 'a\tb\nc\td')
    await clickImport(pasteOverlay)
    expect(sheetRows(overlay).length).toBe(2)
    await overlay.find('.el-dialog__footer .el-button--primary').trigger('click')
    await flushPromises()
    expect(updateCase).toHaveBeenCalledWith(7, expect.objectContaining({
      data_sheet: [
        { username: 'a', password: 'b' },
        { username: 'c', password: 'd' },
      ],
    }))
    wrapper.unmount()
  })

  it('粘贴 TSV 列数超出参数列 → 超出部分丢弃并提示「已忽略 N 列」', async () => {
    const successSpy = vi.spyOn(ElMessage, 'success')
    const wrapper = await mountView()
    await flushPromises()
    const overlay = await openEdit(wrapper)
    const pasteOverlay = await openPaste(wrapper, overlay, 'a\tb\textra1\nc\td\textra2')
    await clickImport(pasteOverlay)
    expect(successSpy).toHaveBeenCalledWith('已导入 2 行，已忽略 1 列')
    await overlay.find('.el-dialog__footer .el-button--primary').trigger('click')
    await flushPromises()
    expect(updateCase).toHaveBeenCalledWith(7, expect.objectContaining({
      data_sheet: [
        { username: 'a', password: 'b' },
        { username: 'c', password: 'd' },
      ],
    }))
    successSpy.mockRestore()
    wrapper.unmount()
  })

  it('粘贴行数触碰 50 行上限 → 截断并提示（45 行存量 + 10 行粘贴 = 50 行）', async () => {
    const fortyFive = Array.from({ length: 45 }, (_, i) => ({ username: `u${i}` }))
    getCases.mockResolvedValue({ data: { results: [{ ...CASE_ROW, data_sheet: fortyFive }], total: 1 } })
    const warnSpy = vi.spyOn(ElMessage, 'warning')
    const wrapper = await mountView()
    await flushPromises()
    const overlay = await openEdit(wrapper)
    const tsv = Array.from({ length: 10 }, (_, i) => `v${i + 1}`).join('\n')
    const pasteOverlay = await openPaste(wrapper, overlay, tsv)
    await clickImport(pasteOverlay)
    expect(warnSpy).toHaveBeenCalledWith('已导入 5 行，已达 50 行上限，截断 5 行')
    expect(sheetRows(overlay).length).toBe(50)
    // 触顶后「粘贴多行」「添加行」均禁用
    const item = sheetFormItem(overlay)
    expect(item.findAll('button').find((b) => b.text() === '粘贴多行').attributes('disabled')).toBeDefined()
    expect(item.findAll('button').find((b) => b.text() === '添加行').attributes('disabled')).toBeDefined()
    warnSpy.mockRestore()
    wrapper.unmount()
  })

  it('空数据表时「导出 CSV」禁用', async () => {
    const wrapper = await mountView()
    await flushPromises()
    const overlay = await openEdit(wrapper)
    const exportBtn = sheetFormItem(overlay).findAll('button').find((b) => b.text() === '导出 CSV')
    expect(exportBtn).toBeTruthy()
    expect(exportBtn.attributes('disabled')).toBeDefined()
    wrapper.unmount()
  })

  it('导出 CSV：Blob 带 BOM 且按 RFC4180 转义，文件名为 数据表_用例名.csv', async () => {
    getCases.mockResolvedValue({
      data: {
        results: [{
          ...CASE_ROW,
          data_sheet: [
            { username: 'a,b', password: 'x"y' },
            { username: 'line1\nline2', password: 'plain' },
          ],
        }],
        total: 1,
      },
    })
    // 捕获 Blob 构造参数（jsdom Blob 内容读取兼容性不一，直接断构造入参）
    const RealBlob = window.Blob
    let captured = null
    const blobSpy = vi.spyOn(window, 'Blob').mockImplementation(function (parts, options) {
      captured = { parts, options }
      return new RealBlob(parts, options)
    })
    const origCreate = window.URL.createObjectURL
    const origRevoke = window.URL.revokeObjectURL
    const createUrl = vi.fn().mockReturnValue('blob:mock-url')
    const revokeUrl = vi.fn()
    window.URL.createObjectURL = createUrl
    window.URL.revokeObjectURL = revokeUrl
    let anchor = null
    const clickSpy = vi.spyOn(HTMLAnchorElement.prototype, 'click')
      .mockImplementation(function () { anchor = this })
    try {
      const wrapper = await mountView()
      await flushPromises()
      const overlay = await openEdit(wrapper)
      const exportBtn = sheetFormItem(overlay).findAll('button').find((b) => b.text() === '导出 CSV')
      await exportBtn.trigger('click')
      expect(createUrl).toHaveBeenCalledTimes(1)
      expect(captured.options).toEqual({ type: 'text/csv;charset=utf-8' })
      // BOM + 表头 + 转义：逗号/引号/换行的值加双引号，内部引号双写，行尾 \r\n
      expect(captured.parts[0]).toBe(
        '\ufeff' + 'username,password\r\n"a,b","x""y"\r\n"line1\nline2",plain',
      )
      expect(anchor.download).toBe('数据表_数据驱动用例.csv')
      expect(revokeUrl).toHaveBeenCalledWith('blob:mock-url')
      wrapper.unmount()
    } finally {
      blobSpy.mockRestore()
      clickSpy.mockRestore()
      window.URL.createObjectURL = origCreate
      window.URL.revokeObjectURL = origRevoke
    }
  })

  it('Excel 引号包裹单元格（内嵌 Tab/换行/双引号）原样解析导入（#75 P3）', async () => {
    const wrapper = await mountView()
    await flushPromises()
    const overlay = await openEdit(wrapper)
    const TAB = String.fromCharCode(9)
    const LF = String.fromCharCode(10)
    const tsv = `"a${TAB}b"${TAB}"x""y"${LF}"c1${LF}c2"${TAB}plain`
    const pasteOverlay = await openPaste(wrapper, overlay, tsv)
    await clickImport(pasteOverlay)
    // 保存后经 PATCH payload 断言真实值（单行 input 元素会吞换行，不能以输入框显示值断言）
    await overlay.find('.el-dialog__footer .el-button--primary').trigger('click')
    await flushPromises()
    expect(updateCase).toHaveBeenCalledWith(7, expect.objectContaining({
      data_sheet: [
        { username: `a${TAB}b`, password: 'x"y' },   // 内嵌 Tab 保留 + 双引号转义还原
        { username: `c1${LF}c2`, password: 'plain' },  // 内嵌换行保留
      ],
    }))
    wrapper.unmount()
  })


  it('#80：删参数列有数据时弹确认，确认后列与各行值清除', async () => {
    const confirmSpy = vi.spyOn(ElMessageBox, 'confirm').mockResolvedValue('confirm')
    const wrapper = await mountView()
    await flushPromises()
    const overlay = await openEdit(wrapper)
    const item = sheetFormItem(overlay)
    // 造一行有数据（username 列非空）
    await item.findAll('button').find((b) => b.text() === '添加行').trigger('click')
    await flushPromises()
    await overlay.findAll('.data-sheet-table .el-table__row')[0].find('input').setValue('hello')
    const tag = item.findAll('.data-sheet-col-tag').find((t) => t.text().includes('username'))
    await tag.find('.el-tag__close').trigger('click')
    await flushPromises()
    expect(confirmSpy).toHaveBeenCalledTimes(1)
    expect(confirmSpy.mock.calls[0][0]).toContain('username')
    expect(confirmSpy.mock.calls[0][0]).toContain('1 行')
    expect(item.findAll('.data-sheet-col-tag').map((t) => t.text())).not.toContain('username')
    confirmSpy.mockRestore()
    wrapper.unmount()
  })

  it('#80：删列确认取消则列与数据保留', async () => {
    const confirmSpy = vi.spyOn(ElMessageBox, 'confirm').mockRejectedValue('cancel')
    const wrapper = await mountView()
    await flushPromises()
    const overlay = await openEdit(wrapper)
    const item = sheetFormItem(overlay)
    await item.findAll('button').find((b) => b.text() === '添加行').trigger('click')
    await flushPromises()
    await overlay.findAll('.data-sheet-table .el-table__row')[0].find('input').setValue('hello')
    const tag = item.findAll('.data-sheet-col-tag').find((t) => t.text().includes('username'))
    await tag.find('.el-tag__close').trigger('click')
    await flushPromises()
    expect(item.findAll('.data-sheet-col-tag').map((t) => t.text())).toContain('username')
    confirmSpy.mockRestore()
    wrapper.unmount()
  })

  it('#80：列全空直删不弹确认', async () => {
    const confirmSpy = vi.spyOn(ElMessageBox, 'confirm')
    const wrapper = await mountView()
    await flushPromises()
    const overlay = await openEdit(wrapper)
    const item = sheetFormItem(overlay)
    const tag = item.findAll('.data-sheet-col-tag').find((t) => t.text().includes('password'))
    await tag.find('.el-tag__close').trigger('click')
    await flushPromises()
    expect(confirmSpy).not.toHaveBeenCalled()
    expect(item.findAll('.data-sheet-col-tag').map((t) => t.text())).not.toContain('password')
    confirmSpy.mockRestore()
    wrapper.unmount()
  })

  it('#87：列名非法（模板括号/空白）前端拦截不进列；中文列名放行（放宽口径）', async () => {
    const errorSpy = vi.spyOn(ElMessage, 'error').mockImplementation(() => {})
    const wrapper = await mountView()
    await flushPromises()
    const overlay = await openEdit(wrapper)
    const item = sheetFormItem(overlay)
    const input = item.find('input[placeholder="加参数列名"]')
    for (const bad of ['{{user}}', 'user name', 'user}x']) {
      await input.setValue(bad)
      await item.findAll('button').find((b) => b.text() === '添加列').trigger('click')
      await flushPromises()
    }
    expect(errorSpy).toHaveBeenCalledTimes(3)
    // 合法列名不受影响（含中文——与执行端 [^}]+ 占位口径一致）
    for (const good of ['good_col', '账号']) {
      await input.setValue(good)
      await item.findAll('button').find((b) => b.text() === '添加列').trigger('click')
      await flushPromises()
    }
    const tags = item.findAll('.data-sheet-col-tag').map((t) => t.text())
    expect(tags).toContain('good_col')
    expect(tags).toContain('账号')
    errorSpy.mockRestore()
    wrapper.unmount()
  })

})

describe('CaseListView 本页偏好持久化（#64）', () => {
  let ls  // 内存 localStorage stub（本环境 jsdom localStorage 不可用，见顶部 helper 注释）
  beforeEach(() => {
    setActivePinia(createPinia())
    ls = installLocalStorageStub()  // 每例全新空 store，等效 clear
    getCases.mockClear()
    getCases.mockResolvedValue({ data: { results: [], total: 0 } })
  })
  afterEach(() => {
    restoreLocalStorage()  // 还原环境原状，不泄漏 stub
  })

  it('pageSize 初始值从偏好恢复：挂载请求带偏好 page_size', async () => {
    ls.setItem('uitest_list_prefs', JSON.stringify({ cases: { pageSize: 50 } }))
    const wrapper = await mountView()
    await flushPromises()
    expect(getCases).toHaveBeenCalledWith(
      1, expect.objectContaining({ page_size: 50 }),
      expect.objectContaining({ signal: expect.any(AbortSignal) }))
    wrapper.unmount()
  })

  it('切换每页条数写回偏好并刷新列表', async () => {
    const wrapper = await mountView()
    await flushPromises()
    const pager = wrapper.findComponent({ name: 'ElPagination' })
    pager.vm.$emit('update:page-size', 20)
    pager.vm.$emit('size-change', 20)
    await flushPromises()
    expect(getCases).toHaveBeenCalledWith(
      1, expect.objectContaining({ page_size: 20 }),
      expect.objectContaining({ signal: expect.any(AbortSignal) }))
    expect(getListPref('cases', 'pageSize', 10)).toBe(20)
    wrapper.unmount()
  })

  it('搜索词初始值从偏好恢复：输入框回填且挂载请求带 keyword', async () => {
    ls.setItem('uitest_list_prefs', JSON.stringify({ cases: { 'keyword:1': '登录' } }))
    const wrapper = await mountView()
    await flushPromises()
    expect(wrapper.find('input[placeholder="搜索用例名称"]').element.value).toBe('登录')
    expect(getCases).toHaveBeenCalledWith(
      1, expect.objectContaining({ keyword: '登录' }),
      expect.objectContaining({ signal: expect.any(AbortSignal) }))
    wrapper.unmount()
  })

  it('搜索词变化写回偏好', async () => {
    const wrapper = await mountView()
    await flushPromises()
    await wrapper.find('input[placeholder="搜索用例名称"]').setValue('登录')
    await flushPromises()
    expect(getListPref('cases', 'keyword:1', '')).toBe('登录')
    wrapper.unmount()
  })
})

describe('CaseListView 键盘可达性（#66）', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    getCases.mockClear()
    getCases.mockResolvedValue({ data: { results: [], total: 0 } })
  })

  it('编辑用例对话框首个输入框（用例名称）带 autofocus', async () => {
    getCases.mockResolvedValueOnce({
      data: {
        results: [{
          id: 7, name: '登录流程', script_name: '', retry_counts: 1,
          join_concurrency: false, join_monitor: false,
          created_at: '2026-09-03T14:00:00',
        }],
        total: 1,
      },
    })
    const wrapper = await mountView()
    await flushPromises()
    await wrapper.findAll('.el-table__row button').find((b) => b.text() === '编辑').trigger('click')
    await flushPromises()
    const overlay = wrapper.findAll('.el-overlay-dialog')
      .find((o) => o.attributes('aria-label') === '编辑用例')
    const nameInput = overlay.find('input[placeholder="请输入用例名称"]')
    expect(nameInput.exists()).toBe(true)
    expect(nameInput.attributes('autofocus')).toBeDefined()
    wrapper.unmount()
  })

  it('来源列录制溯源链接可聚焦（tabindex=0）且 Enter 触发跳转', async () => {
    getCases.mockResolvedValueOnce({
      data: {
        results: [{
          id: 7, name: '登录流程', script_name: '', retry_counts: 1,
          join_concurrency: false, join_monitor: false, source_session_id: 106,
          created_at: '2026-09-03T14:00:00',
        }],
        total: 1,
      },
    })
    const wrapper = await mountView()
    await flushPromises()
    const link = wrapper.findAll('.el-link').find((l) => l.text().includes('录制 #106'))
    expect(link).toBeTruthy()
    expect(link.attributes('tabindex')).toBe('0')
    await link.trigger('keydown.enter')
    await flushPromises()
    expect(testRouter.currentRoute.value.path).toBe('/ui-auto/projects/1/record-sessions/106')
    wrapper.unmount()
  })
})

// US-RECORD-05：录制前先跑前置用例（三入口之一：新建录制 / AI 录制共用对话框）
describe('CaseListView 录制前置用例（US-RECORD-05）', () => {
  const PRE_ROWS = [
    {
      id: 8, name: '公共登录', script_name: 'login.py', is_pre_recordable: true,
      last_duration_ms: 90000, pre_case_items: [],
    },
    {
      id: 9, name: '无来源用例', script_name: '', is_pre_recordable: false,
    },
    {
      id: 10, name: '公共数据准备', script_name: 'seed.py', is_pre_recordable: true,
      last_duration_ms: null, pre_case_items: [],
    },
  ]

  const openRecord = async (wrapper, mode = 'manual') => {
    const label = mode === 'ai' ? 'AI 录制' : '人工录制'
    await wrapper.findAll('button').find((b) => b.text().includes(label)).trigger('click')
    await flushPromises()
    return wrapper.findAll('.el-overlay-dialog')
      .find((o) => o.attributes('aria-label') === (mode === 'ai' ? '开始 AI 录制' : '开始人工录制'))
  }
  const preFormItem = (overlay) =>
    overlay.findAll('.el-form-item').find((f) => f.text().includes('前置用例'))
  const preSelect = (overlay) => preFormItem(overlay).findComponent({ name: 'ElSelect' })
  const submitBtn = (overlay) => overlay.find('.el-dialog__footer .el-button--primary')

  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
    createRecordSession.mockResolvedValue({ data: { id: 123 } })
    // 列表与录制候选共用 getCases：置持久实现保证两次调用同数据
    getCases.mockResolvedValue({ data: { results: PRE_ROWS, total: PRE_ROWS.length } })
  })

  it('候选只取 is_pre_recordable（无来源会话/无步骤的用例不可选）', async () => {
    const wrapper = await mountView()
    await flushPromises()
    const overlay = await openRecord(wrapper)
    await preFormItem(overlay).find('.el-select').trigger('click')
    await flushPromises()
    // 本页常驻分页/环境下拉的 popper 也在 body：按候选文案定位前置下拉
    const popper = [...document.querySelectorAll('.el-select-dropdown')]
      .find((el) => el.textContent.includes('公共登录'))
    const items = [...popper.querySelectorAll('.el-select-dropdown__item')].map((el) => el.textContent)
    expect(items.some((t) => t.includes('公共登录'))).toBe(true)
    expect(items.some((t) => t.includes('公共数据准备'))).toBe(true)
    expect(items.some((t) => t.includes('无来源用例'))).toBe(false)
    wrapper.unmount()
  })

  it('有序多选：单项耗时 + 合计预估耗时（含无记录项标注）', async () => {
    const wrapper = await mountView()
    await flushPromises()
    const overlay = await openRecord(wrapper)
    await preSelect(overlay).vm.$emit('update:modelValue', [8, 10])
    await flushPromises()
    const items = preFormItem(overlay).findAll('.pre-case-item')
    expect(items).toHaveLength(2)
    expect(items[0].text()).toContain('公共登录')
    expect(items[0].text()).toContain('约 1.5 分')
    expect(items[1].text()).toContain('公共数据准备')
    expect(items[1].text()).toContain('无记录')
    expect(preFormItem(overlay).find('.pre-case-total').text())
      .toContain('合计预计耗时：约 1.5 分（1 项无记录）')
    // 上移/下移保序
    await items[1].findAll('button').find((b) => b.text() === '上移').trigger('click')
    await flushPromises()
    expect(preFormItem(overlay).findAll('.pre-case-item')[0].text()).toContain('公共数据准备')
    wrapper.unmount()
  })

  it('录制 payload 带有序 pre_cases（人工 / AI 同口径）', async () => {
    const wrapper = await mountView()
    await flushPromises()
    const overlay = await openRecord(wrapper)
    await preSelect(overlay).vm.$emit('update:modelValue', [8, 10])
    await flushPromises()
    await overlay.find('input[placeholder="如：登录流程录制"]').setValue('带前置录制')
    await submitBtn(overlay).trigger('click')
    await flushPromises()
    expect(createRecordSession).toHaveBeenCalledWith(1, expect.objectContaining({
      mode: 'manual',
      pre_cases: [8, 10],
    }))
    wrapper.unmount()
  })

  it('同时选前置与登录态：显示优先级提示（前置终点态优先）', async () => {
    const wrapper = await mountView()
    await flushPromises()
    const overlay = await openRecord(wrapper)
    const authItem = overlay.findAll('.el-form-item').find((f) => f.text().includes('启动登录态'))
    await authItem.findComponent({ name: 'ElSelect' }).vm.$emit('update:modelValue', 5)
    await preSelect(overlay).vm.$emit('update:modelValue', [8])
    await flushPromises()
    expect(preFormItem(overlay).text())
      .toContain('前置终点态优先，登录态仅当前置未改变登录状态时保留')
    wrapper.unmount()
  })

  it('Agent 设备与前置同时选择：互斥提示并禁用提交（门禁关闭，WP6 验收通过后放开）', async () => {
    listAgents.mockResolvedValueOnce({
      data: {
        results: [{ id: 9, name: '副机', status: 'online', host_info: { device_name: 'WIN-02' } }],
        count: 1,
      },
    })
    const wrapper = await mountView()
    await flushPromises()
    const overlay = await openRecord(wrapper)
    const deviceItem = overlay.findAll('.el-form-item').find((f) => f.text().includes('执行设备'))
    await deviceItem.findComponent({ name: 'ElSelect' }).vm.$emit('update:modelValue', 9)
    await preSelect(overlay).vm.$emit('update:modelValue', [8])
    await flushPromises()
    // 门禁关闭：出现互斥提示，提交按钮禁用，提交被拦（与后端 400 同口径）
    expect(preFormItem(overlay).text()).toContain('暂不支持前置链')
    expect(submitBtn(overlay).attributes('disabled')).toBeDefined()
    await overlay.find('input[placeholder="如：登录流程录制"]').setValue('Agent 前置录制')
    await submitBtn(overlay).trigger('click')
    await flushPromises()
    expect(createRecordSession).not.toHaveBeenCalled()
    wrapper.unmount()
  })

  it('WP6：AI 录制与人工共用执行设备/前置声明，门禁关闭时同样互斥拦截', async () => {
    listAgents.mockResolvedValueOnce({
      data: {
        results: [{ id: 9, name: '副机', status: 'online', host_info: { device_name: 'WIN-02' } }],
        count: 1,
      },
    })
    const wrapper = await mountView()
    await flushPromises()
    const overlay = await openRecord(wrapper, 'ai')
    // 同一份声明：AI 对话框同样有执行设备与前置用例
    expect(overlay.findAll('.el-form-item').some((f) => f.text().includes('执行设备'))).toBe(true)
    expect(preFormItem(overlay).text()).toContain('前置用例')
    const deviceItem = overlay.findAll('.el-form-item').find((f) => f.text().includes('执行设备'))
    await deviceItem.findComponent({ name: 'ElSelect' }).vm.$emit('update:modelValue', 9)
    await preSelect(overlay).vm.$emit('update:modelValue', [8])
    await flushPromises()
    expect(preFormItem(overlay).text()).toContain('暂不支持前置链')
    expect(submitBtn(overlay).attributes('disabled')).toBeDefined()
    await overlay.find('input[placeholder="如：登录流程录制"]').setValue('AI 前置录制')
    await submitBtn(overlay).trigger('click')
    await flushPromises()
    expect(createRecordSession).not.toHaveBeenCalled()
    wrapper.unmount()
  })

  it('重新录制：只读展示并预填目标用例 pre_cases，提交后端继承（不重复传）', async () => {
    const row = {
      id: 7, name: '登录流程', script_name: 'recorded_1_7.py', retry_counts: 4,
      join_concurrency: false, join_monitor: false, screenshot_all: false,
      created_at: '2026-09-03T14:00:00',
      pre_cases: [8], pre_case_items: [{ id: 8, name: '公共登录' }],
    }
    getCases.mockResolvedValue({ data: { results: [row], total: 1 } })
    const wrapper = await mountView()
    await flushPromises()
    await wrapper.findAll('.el-table__row button').find((b) => b.text() === '重新录制').trigger('click')
    await flushPromises()
    const overlay = wrapper.findAll('.el-overlay-dialog')
      .find((o) => o.attributes('aria-label') === '重新录制：登录流程')
    const item = preFormItem(overlay)
    expect(item.text()).toContain('将依次执行：公共登录 → 登录流程')
    expect(item.text()).toContain('重录会话自动继承该用例前置绑定')
    // 只读：对话框内无第二个多选可改前置
    expect(item.findComponent({ name: 'ElSelect' }).exists()).toBe(false)
    await submitBtn(overlay).trigger('click')
    await flushPromises()
    expect(rerecordCase).toHaveBeenCalledWith(7, {
      operation_id: expect.any(String),  // #128 D1 批二：创建编排幂等/指纹
      host: 'https://dev.example.com', ignore_https_errors: true, auth_mode: 'anonymous',
    })
    wrapper.unmount()
  })
})

// US-NAV-01 E8：项目元数据改走壳接口；列表分页/卸载后回包不得写状态
describe('CaseListView 页面生命周期', () => {
  const caseRow = (id, name) => ({
    id, name, script_name: `recorded_1_${id}.py`, retry_counts: 1,
    join_concurrency: false, join_monitor: false, screenshot_all: false,
    created_at: '2026-09-03T14:00:00', pre_cases: [], pre_case_items: [],
  })
  const openManualRecord = async (wrapper) => {
    await wrapper.findAll('button').find((b) => b.text().includes('人工录制')).trigger('click')
    await flushPromises()
    return wrapper.findAll('.el-overlay-dialog')
      .find((o) => o.attributes('aria-label') === '开始人工录制')
  }
  const submitBtn = (overlay) => overlay.find('.el-dialog__footer .el-button--primary')

  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
    getCases.mockResolvedValue({ data: { results: [], total: 0 } })
    createRecordSession.mockResolvedValue({ data: { id: 123 } })
  })

  it('环境与 HTTPS 预填取 getProjectMeta（不再拉项目详情）', async () => {
    getProjectMeta.mockResolvedValue({
      data: { environments: ['https://meta.example.com'], ignore_https_errors: true, role: 'owner' },
    })
    const wrapper = await mountView()
    await flushPromises()
    expect(getProjectMeta).toHaveBeenCalledWith(1)

    const overlay = await openManualRecord(wrapper)
    const hostItem = overlay.findAll('.el-form-item').find((f) => f.text().includes('目标环境'))
    await hostItem.findComponent({ name: 'ElSelect' }).vm.$emit('update:modelValue', 'https://meta.example.com')
    await overlay.find('input[placeholder="如：登录流程录制"]').setValue('元数据录制')
    await submitBtn(overlay).trigger('click')
    await flushPromises()
    expect(createRecordSession).toHaveBeenCalledWith(
      1, expect.objectContaining({ host: 'https://meta.example.com' }))
    wrapper.unmount()
  })

  it('分页请求乱序返回：旧响应不覆盖新结果（代次）', async () => {
    const pending = []
    getCases.mockImplementation(() => new Promise((resolve) => { pending.push(resolve) }))
    const wrapper = await mountView()
    expect(pending.length).toBe(1)

    wrapper.findComponent({ name: 'ElPagination' }).vm.$emit('size-change', 20)
    expect(pending.length).toBe(2)

    pending[1]({ data: { results: [caseRow(2, '新用例')], total: 1 } })
    await flushPromises()
    expect(wrapper.text()).toContain('新用例')

    pending[0]({ data: { results: [caseRow(1, '旧用例')], total: 1 } })
    await flushPromises()
    expect(wrapper.text()).toContain('新用例')
    expect(wrapper.text()).not.toContain('旧用例')
  })

  it('卸载后迟到的列表响应不写状态（代次）', async () => {
    let resolveReq
    getCases.mockImplementation(() => new Promise((r) => { resolveReq = r }))
    const wrapper = await mountView()
    const setupState = wrapper.vm.$.setupState

    wrapper.unmount()
    resolveReq({ data: { results: [caseRow(3, '迟到用例')], total: 1 } })
    await flushPromises()
    expect(setupState.caseList).toEqual([])
  })

  it('卸载即 abort 在途列表请求（request 层 signal 支持）', async () => {
    let config = null
    getCases.mockImplementation((id, params, cfg) => {
      config = cfg
      return new Promise(() => {})
    })
    const wrapper = await mountView()
    await flushPromises()
    expect(config?.signal).toBeInstanceOf(AbortSignal)
    expect(config.signal.aborted).toBe(false)
    wrapper.unmount()
    expect(config.signal.aborted).toBe(true)
  })

  it('壳已缓存项目 meta 时环境与 HTTPS 预填直接复用，不再发 meta 请求', async () => {
    useShellStore().setMeta(1, {
      environments: ['https://shell.example.com'], ignore_https_errors: true,
    })
    const wrapper = await mountView()
    await flushPromises()
    expect(getProjectMeta).not.toHaveBeenCalled()
    expect(wrapper.vm.$.setupState.projectEnvs).toEqual(['https://shell.example.com'])
    expect(wrapper.vm.$.setupState.projectIgnoreHttpsErrors).toBe(true)
    wrapper.unmount()
  })
})

// #128 D1 批二：录制创建编排（operation_id / 离页补偿 / 迟到响应禁导航）
describe('CaseListView 录制创建编排（#128 D1 批二）', () => {
  const findRecordButton = (wrapper) =>
    wrapper.findAll('button').find((b) => b.text().includes('人工录制'))

  it('离页后迟到的 201 只更新内存：不路由跳转；未回包离页不盲发补偿', async () => {
    let resolveCreate
    createRecordSession.mockImplementationOnce(
      () => new Promise((resolve) => { resolveCreate = resolve }))
    const pushSpy = vi.spyOn(testRouter, 'push')
    const wrapper = await mountView()
    await findRecordButton(wrapper).trigger('click')
    await flushPromises()
    await wrapper.find('.el-dialog input[placeholder="如：登录流程录制"]').setValue('离页录制')
    await wrapper.find('.el-dialog__footer .el-button--primary').trigger('click')
    await flushPromises()  // 创建请求在途（keep-alive 不 abort）
    const pushesBefore = pushSpy.mock.calls.length
    wrapper.unmount()  // 离页：pageLeft=true；未回包 → 不盲发补偿（无 id 可发语义已回包判断）
    resolveCreate({ data: { id: 999, mode: 'manual' } })
    await flushPromises()
    expect(pushSpy.mock.calls.length).toBe(pushesBefore)  // 禁路由跳转
    expect(stopRecordSession).not.toHaveBeenCalled()  // 未回包离页不盲发（交截止扫描）
    pushSpy.mockRestore()
  })

  it('创建成功跳转会话页属于正常交接：不补偿停止新会话', async () => {
    const pushSpy = vi.spyOn(testRouter, 'push')
    const wrapper = await mountView()
    await findRecordButton(wrapper).trigger('click')
    await flushPromises()
    await wrapper.find('.el-dialog input[placeholder="如：登录流程录制"]').setValue('正常进入录制')
    await wrapper.find('.el-dialog__footer .el-button--primary').trigger('click')
    await flushPromises()  // 201 已回包（session 123，默认 local）
    expect(pushSpy.mock.calls.length).toBeGreaterThan(0)
    wrapper.unmount()  // 正常交接后的卸载不视为放弃创建
    await flushPromises()
    expect(stopRecordSession).not.toHaveBeenCalled()
    pushSpy.mockRestore()
  })

  it('同 id 异参数 409：前端自动换新 operation_id 重交（用户无感成功）', async () => {
    const ids = []
    createRecordSession.mockImplementationOnce((_pid, payload) => {
      ids.push(payload.operation_id)
      return Promise.reject(Object.assign(new Error('conflict'), {
        response: { status: 409, data: { code: 409, data: { reason: 'fingerprint' } } },
      }))
    }).mockImplementationOnce((_pid, payload) => {
      ids.push(payload.operation_id)
      return Promise.resolve({ data: { id: 321, mode: 'manual' } })
    })
    const wrapper = await mountView()
    await findRecordButton(wrapper).trigger('click')
    await flushPromises()
    await wrapper.find('.el-dialog input[placeholder="如：登录流程录制"]').setValue('换 id 重交')
    await wrapper.find('.el-dialog__footer .el-button--primary').trigger('click')
    await flushPromises()
    expect(ids.length).toBe(2)
    expect(ids[0]).not.toBe(ids[1])  // 换新 id 重交
    expect(testRouter.currentRoute.value.path).toBe('/ui-auto/projects/1/record-sessions/321')
    wrapper.unmount()
  })
})
