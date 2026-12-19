import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { createRouter, createWebHistory } from 'vue-router'
import ElementPlus, { ElMessage, ElMessageBox } from 'element-plus'

import ElementListView from '../ElementListView.vue'
import ChangeLogDrawer from '@/components/ui-auto/ChangeLogDrawer.vue'
import ElementMergeDialog from '@/components/ui-auto/ElementMergeDialog.vue'
import ElementOrphanDialog from '@/components/ui-auto/ElementOrphanDialog.vue'
import ElementRepairDialog from '@/components/ui-auto/ElementRepairDialog.vue'
import ElementScanDialog from '@/components/ui-auto/ElementScanDialog.vue'
import {
  cleanupOrphans, createElement, deleteElement, getElements, getElementChangeLogs,
  getMergePreview, getOrphanPreview, getStaleElementGroups, scanDuplicateElements,
  startElementScan, getElementScan,
} from '@/api/uiAuto'
import { getProjectMeta } from '@/api/project'
import { useShellStore } from '@/stores/shell'

// #64：本环境 jsdom 的 localStorage 被 Node 内建不可用实现遮蔽（sessionStorage 正常），
// listPrefs 已做缺席降级；此处按浏览器语义补内存版 stub 供偏好持久化用例断言（同 RecordSessionView.spec）
vi.stubGlobal('localStorage', (() => {
  let s = {}
  return {
    getItem: (k) => (k in s ? s[k] : null),
    setItem: (k, v) => { s[k] = String(v) },
    removeItem: (k) => { delete s[k] },
    clear: () => { s = {} },
  }
})())

// #64 偏好命名空间（@/utils/listPrefs）与页键
const PREFS_KEY = 'uitest_list_prefs'
const PREF_PAGE = 'elements'

// Mock API 层（不触网）
vi.mock('@/api/uiAuto', () => ({
  getElements: vi.fn().mockResolvedValue({ data: { results: [], total: 0 } }),
  createElement: vi.fn().mockResolvedValue({ data: { id: 1 } }),
  updateElement: vi.fn().mockResolvedValue({ data: {} }),
  deleteElement: vi.fn().mockResolvedValue({ data: {} }),
  getElementImpact: vi.fn().mockResolvedValue({ data: { total_cases: 0, total_steps: 0, cases: [] } }),
  getElementCandidates: vi.fn().mockResolvedValue({
    data: { source: 'none', candidates: [], screenshots: { new: null, old: null } },
  }),
  repickElement: vi.fn(),
  getRepickStatus: vi.fn(),
  confirmRepick: vi.fn(),
  cancelRepick: vi.fn(),
  // US-ELEM-02：元素库治理
  getStaleElementGroups: vi.fn().mockResolvedValue({ data: { total: 0, groups: [] } }),
  scanDuplicateElements: vi.fn().mockResolvedValue({ data: { total: 0, truncated: false, pairs: [] } }),
  getMergePreview: vi.fn().mockResolvedValue({
    data: {
      source: {}, target: {},
      impact: { total_cases: 0, total_steps: 0, cases: [], script_refs: [] },
      unbound_steps: 0, blocked: false, block_reason: '',
    },
  }),
  mergeElements: vi.fn().mockResolvedValue({ data: { rebound_steps: 0, target_id: null, log_id: null } }),
  getOrphanPreview: vi.fn().mockResolvedValue({ data: { total: 0, results: [] } }),
  cleanupOrphans: vi.fn().mockResolvedValue({ data: { deleted: 0, skipped: 0, ids: [] } }),
  getElementChangeLogs: vi.fn().mockResolvedValue({ data: { total: 0, results: [] } }),
  // US-ELEM-03：扫描建库（弹窗内自取登录态与扫描状态）
  getAuthProfiles: vi.fn().mockResolvedValue({ data: { results: [], total: 0 } }),
  startElementScan: vi.fn(),
  getElementScan: vi.fn(),
  updateElementScan: vi.fn().mockResolvedValue({ data: {} }),
  confirmElementScan: vi.fn(),
  cancelElementScan: vi.fn().mockResolvedValue({ data: { cancelled: true } }),
}))

vi.mock('@/api/project', () => ({
  // US-NAV-01：环境地址取项目壳元数据（成员安全九字段），不再拉项目详情
  getProjectMeta: vi.fn().mockResolvedValue({
    data: { environments: ['https://env.example.com'], role: 'owner' },
  }),
}))

// 测试路由：提供 projectId 参数
const testRouter = createRouter({
  history: createWebHistory(),
  routes: [
    { path: '/ui-auto/projects/:projectId/elements', component: ElementListView },
    { path: '/login', component: { template: '<div>login</div>' } },
  ],
})

const mountView = async () => {
  testRouter.push('/ui-auto/projects/1/elements')
  await testRouter.isReady()
  return mount(ElementListView, { global: { plugins: [testRouter, ElementPlus] } })
}

describe('ElementListView', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
    localStorage.clear()  // 复位 #64 偏好，防用例串扰
  })

  it('渲染工具栏与列表卡片', async () => {
    const wrapper = await mountView()
    expect(wrapper.find('.toolbar-card').exists()).toBe(true)
    expect(wrapper.find('.list-card').exists()).toBe(true)
    expect(wrapper.find('input[placeholder="按页面名称搜索"]').exists()).toBe(true)
    expect(wrapper.find('input[placeholder="按元素名称搜索"]').exists()).toBe(true)
  })

  it('名称搜索框输入后以 keyword 参数请求（BUG-019，300ms 防抖）', async () => {
    vi.useFakeTimers()
    const wrapper = await mountView()
    await flushPromises()
    await wrapper.find('input[placeholder="按元素名称搜索"]').setValue('登录')
    vi.advanceTimersByTime(350)
    await flushPromises()
    expect(getElements).toHaveBeenCalledWith(
      1, expect.objectContaining({ keyword: '登录' }),
      expect.objectContaining({ signal: expect.any(AbortSignal) }))
    vi.useRealTimers()
  })

  it('点击新建元素弹出对话框', async () => {
    const wrapper = await mountView()
    await wrapper.find('button.el-button--primary').trigger('click')
    await flushPromises()
    const overlay = wrapper.find('.el-overlay-dialog')
    expect(overlay.exists()).toBe(true)
    expect(overlay.attributes('aria-label')).toBe('新建元素')
  })

  it('对话框挂载必填校验（名称/页面/定位方式/定位值）', async () => {
    const wrapper = await mountView()
    await wrapper.find('button.el-button--primary').trigger('click')
    await flushPromises()
    // 4 个必填项应带 is-required 标记（浏览器 E2E 覆盖真实校验提示）
    expect(wrapper.findAll('.el-dialog .el-form-item.is-required').length).toBe(4)
    expect(wrapper.find('.el-dialog input[placeholder="如：登录按钮"]').exists()).toBe(true)
  })

  it('填写表单后提交创建，以正确 payload 调用 API', async () => {
    const wrapper = await mountView()
    await wrapper.find('button.el-button--primary').trigger('click')
    await flushPromises()
    await wrapper.find('.el-dialog input[placeholder="如：登录按钮"]').setValue('登录按钮')
    await wrapper.find('.el-dialog input[placeholder="如：登录页"]').setValue('登录页')
    await wrapper.find('.el-dialog input[placeholder="如：//button[@id=\'login\']"]').setValue('//button[@id="login"]')
    // 选择定位方式（el-select 在 jsdom 中直接写 model 更稳，这里模拟选项点击）
    await wrapper.find('.el-dialog .el-select').trigger('click')
    await flushPromises()
    const option = document.body.querySelector('.el-select-dropdown__item')
    option.click()
    await flushPromises()
    await wrapper.find('.el-dialog .el-dialog__footer .el-button--primary').trigger('click')
    await flushPromises()
    expect(createElement).toHaveBeenCalledWith(1, expect.objectContaining({
      name: '登录按钮',
      page: '登录页',
      value: '//button[@id="login"]',
    }))
  })

  it('空态：空列表渲染引导文案与「新建元素」按钮，点击打开新建对话框', async () => {
    getElements.mockResolvedValue({ data: { results: [], total: 0 } })
    const wrapper = await mountView()
    await flushPromises()
    const empty = wrapper.find('.el-empty')
    expect(empty.exists()).toBe(true)
    expect(wrapper.text()).toContain('元素库统一管理页面元素的定位方式')
    const createBtn = empty.findAll('button').find((b) => b.text().includes('新建元素'))
    expect(createBtn).toBeTruthy()
    await createBtn.trigger('click')
    await flushPromises()
    expect(wrapper.find('.el-overlay-dialog').attributes('aria-label')).toBe('新建元素')
  })

  it('空态：loading 期间不显示，请求返回空列表后才显示', async () => {
    let resolveReq
    getElements.mockImplementation(() => new Promise((r) => { resolveReq = r }))
    const wrapper = await mountView()
    await flushPromises()
    // loading 中：空态不渲染（不闪空态）
    expect(wrapper.find('.el-empty').exists()).toBe(false)
    resolveReq({ data: { results: [], total: 0 } })
    await flushPromises()
    expect(wrapper.find('.el-empty').exists()).toBe(true)
  })

  it('空态：有数据时不显示', async () => {
    getElements.mockResolvedValue({
      data: {
        results: [{ id: 7, name: '登录按钮', page: '登录页', method: 'xpath', value: '//button', elem_index: 0 }],
        total: 1,
      },
    })
    const wrapper = await mountView()
    await flushPromises()
    expect(wrapper.find('.el-empty').exists()).toBe(false)
    expect(wrapper.text()).toContain('登录按钮')
  })

  it('#68 删除元素二次确认：弹确认框，取消不删，确认才调 API', async () => {
    getElements.mockResolvedValue({
      data: {
        results: [{ id: 7, name: '登录按钮', page: '登录页', method: 'xpath', value: '//button', elem_index: 0 }],
        total: 1,
      },
    })
    const confirmSpy = vi.spyOn(ElMessageBox, 'confirm')
    const wrapper = await mountView()
    await flushPromises()
    const deleteBtn = wrapper.find('.el-table__row').findAll('button')
      .find((b) => b.text() === '删除')
    // 取消：不调删除 API
    confirmSpy.mockRejectedValue('cancel')
    await deleteBtn.trigger('click')
    await flushPromises()
    expect(confirmSpy).toHaveBeenCalledWith(
      expect.stringContaining('「登录按钮」'), '删除元素', expect.objectContaining({ confirmButtonText:'确定删除' }))
    expect(deleteElement).not.toHaveBeenCalled()
    // 确认：才调删除 API
    confirmSpy.mockResolvedValue('confirm')
    await deleteBtn.trigger('click')
    await flushPromises()
    expect(deleteElement).toHaveBeenCalledWith(7)
  })
})

describe('ElementListView #64 列表偏好持久化', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
    localStorage.clear()
    getElements.mockResolvedValue({ data: { results: [], total: 0 } })
  })

  const readPrefs = () => JSON.parse(localStorage.getItem(PREFS_KEY) || '{}')[PREF_PAGE] || {}

  it('pageSize 初始读取：预写偏好后挂载按 50 请求', async () => {
    localStorage.setItem(PREFS_KEY, JSON.stringify({ [PREF_PAGE]: { pageSize: 50 } }))
    await mountView()
    await flushPromises()
    expect(getElements).toHaveBeenCalledWith(
      1, expect.objectContaining({ page_size: 50 }),
      expect.objectContaining({ signal: expect.any(AbortSignal) }))
  })

  it('pageSize 切换写回：偏好更新并按新大小拉取', async () => {
    const wrapper = await mountView()
    await flushPromises()
    wrapper.findComponent({ name: 'ElPagination' }).vm.$emit('size-change', 20)
    await flushPromises()
    expect(readPrefs().pageSize).toBe(20)
    expect(getElements).toHaveBeenLastCalledWith(
      1, expect.objectContaining({ page_size: 20 }),
      expect.objectContaining({ signal: expect.any(AbortSignal) }))
  })

  it('双搜索词初始读取恢复：预写偏好回填两个搜索框并携带请求', async () => {
    localStorage.setItem(PREFS_KEY, JSON.stringify({ [PREF_PAGE]: { 'keyword:1': '登录', 'pageKeyword:1': '首页' } }))
    const wrapper = await mountView()
    await flushPromises()
    expect(wrapper.find('input[placeholder="按元素名称搜索"]').element.value).toBe('登录')
    expect(wrapper.find('input[placeholder="按页面名称搜索"]').element.value).toBe('首页')
    expect(getElements).toHaveBeenCalledWith(
      1, expect.objectContaining({ keyword: '登录', page_keyword: '首页' }),
      expect.objectContaining({ signal: expect.any(AbortSignal) }))
  })

  it('双搜索词变化写回：防抖后 keyword/pageKeyword 两键更新并携带请求', async () => {
    const wrapper = await mountView()
    await flushPromises()
    await wrapper.find('input[placeholder="按元素名称搜索"]').setValue('登录')
    await wrapper.find('input[placeholder="按页面名称搜索"]').setValue('首页')
    await new Promise((r) => setTimeout(r, 350))  // 防抖 300ms
    await flushPromises()
    expect(readPrefs()['keyword:1']).toBe('登录')
    expect(readPrefs()['pageKeyword:1']).toBe('首页')
    expect(getElements).toHaveBeenLastCalledWith(
      1, expect.objectContaining({ keyword: '登录', page_keyword: '首页' }),
      expect.objectContaining({ signal: expect.any(AbortSignal) }))
  })

  it('改库：打开元素修复弹窗并带入元素与环境地址（无 run 上下文走实时候选）', async () => {
    getElements.mockResolvedValueOnce({
      data: {
        results: [{ id: 9, name: '登录按钮', page: 'login',
                   method: 'css selector', value: '#login', elem_index: 0 }],
        total: 1,
      },
    })
    const wrapper = await mountView()
    await flushPromises()
    expect(getProjectMeta).toHaveBeenCalledWith(1)  // 环境地址来自壳元数据（不再拉项目详情）
    const row = wrapper.findAll('.el-table__row').find(item => item.text().includes('登录按钮'))
    const button = row.findAll('button').find((item) => item.text() === '改库')
    expect(button).toBeTruthy()
    await button.trigger('click')
    const dialog = wrapper.findComponent(ElementRepairDialog)
    expect(dialog.props('modelValue')).toBe(true)
    expect(dialog.props('elementId')).toBe(9)
    expect(dialog.props('runId')).toBe(null)
    expect(dialog.props('host')).toBe('https://env.example.com')
  })

  it('改库定位冲突明确合并：预填当前源与冲突目标', async () => {
    const wrapper = await mountView()
    const repair = wrapper.findComponent(ElementRepairDialog)
    const merge = wrapper.findComponent(ElementMergeDialog)
    const source = { id: 7, name: '登录按钮' }
    const target = { id: 8, name: '既有按钮', method: 'css', value: '#login' }

    await repair.vm.$emit('merge-requested', { source, target })
    await flushPromises()

    expect(repair.props('modelValue')).toBe(false)
    expect(merge.props('visible')).toBe(true)
    expect(merge.props('source')).toMatchObject(source)
    expect(merge.props('target')).toEqual(target)
  })
})

describe('ElementListView US-ELEM-01 来源列', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
    localStorage.clear()
  })

  const baseRow = (id, name, extra = {}) => ({
    id, name, page: '登录页', method: 'xpath', value: `//button[@id='b${id}']`, elem_index: 0, ...extra,
  })

  const mockRows = (rows) => getElements.mockResolvedValue({ data: { results: rows, total: rows.length } })

  it('来源列位于页面列之后：record→录制 / scan→扫描 / manual→手动 / 缺省→手动', async () => {
    mockRows([
      baseRow(1, '录制元素', { source: 'record', source_display: '录制', auto_created: true }),
      baseRow(2, '扫描元素', { source: 'scan', source_display: '扫描', auto_created: true }),
      baseRow(3, '手动元素', { source: 'manual', source_display: '手动', auto_created: false }),
      baseRow(4, '兜底元素', { source: 'record' }),
      baseRow(5, '存量元素'),
    ])
    const wrapper = await mountView()
    await flushPromises()

    const headers = wrapper.findAll('.el-table__header th').map((th) => th.text())
    expect(headers.indexOf('来源')).toBe(headers.indexOf('页面') + 1)

    const rows = wrapper.findAll('.el-table__row')
    expect(rows.length).toBe(5)
    // transition-stub 下 type 类落在内层 span.el-tag
    const sourceTag = (row) => row.find('.source-tag .el-tag')
    expect(sourceTag(rows[0]).text()).toBe('录制')
    expect(sourceTag(rows[0]).classes()).toContain('el-tag--primary')
    expect(sourceTag(rows[1]).text()).toBe('扫描')
    expect(sourceTag(rows[1]).classes()).toContain('el-tag--warning')
    expect(sourceTag(rows[2]).text()).toBe('手动')
    expect(sourceTag(rows[2]).classes()).toContain('el-tag--info')
    // 服务端未给 source_display 时按 source 枚举兜底
    expect(sourceTag(rows[3]).text()).toBe('录制')
    expect(sourceTag(rows[4]).text()).toBe('手动')
    expect(sourceTag(rows[4]).classes()).toContain('el-tag--info')
  })

  it('auto_created=true 在元素名称旁显示「自动」标记与来源说明 tooltip，false/缺省不显示', async () => {
    mockRows([
      baseRow(1, '录制元素', { source: 'record', auto_created: true }),
      baseRow(2, '扫描元素', { source: 'scan', auto_created: true }),
      baseRow(3, '手动元素', { source: 'manual', auto_created: false }),
      baseRow(4, '存量元素'),
    ])
    const wrapper = await mountView()
    await flushPromises()

    const rows = wrapper.findAll('.el-table__row')
    expect(rows[0].find('.name-cell .auto-tag').text()).toBe('自动')
    expect(rows[0].findComponent({ name: 'ElTooltip' }).props('content')).toBe('录制自动建库')
    expect(rows[1].find('.name-cell .auto-tag').text()).toBe('自动')
    expect(rows[1].findComponent({ name: 'ElTooltip' }).props('content')).toBe('扫描自动建库')
    expect(rows[2].find('.auto-tag').exists()).toBe(false)
    expect(rows[3].find('.auto-tag').exists()).toBe(false)
  })
})

describe('ElementListView US-ELEM-02 三 Tab 与元素库治理', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
    localStorage.clear()
    getElements.mockResolvedValue({ data: { results: [], total: 0 } })
    getStaleElementGroups.mockResolvedValue({ data: { total: 0, groups: [] } })
    scanDuplicateElements.mockResolvedValue({ data: { total: 0, truncated: false, pairs: [] } })
    getOrphanPreview.mockResolvedValue({ data: { total: 0, results: [] } })
    cleanupOrphans.mockResolvedValue({ data: { deleted: 0, skipped: 0, ids: [] } })
  })

  const baseRow = (id, name, extra = {}) => ({
    id, name, page: '登录页', method: 'xpath', value: `//button[@id='b${id}']`, elem_index: 0, ...extra,
  })
  const mockRows = (rows) => getElements.mockResolvedValue({ data: { results: rows, total: rows.length } })
  const findTab = (wrapper, text) => wrapper.findAll('.el-tabs__item').find((t) => t.text().includes(text))
  const findButton = (wrapper, text) => wrapper.findAll('button').find((b) => b.text() === text)

  const stalePayload = () => ({
    total: 3,
    groups: [
      {
        case_id: 11,
        case_name: '登录成功',
        elements: [
          {
            element_id: 7, element_name: '登录按钮', page: '登录页',
            old_method: 'xpath', old_value: "//button[@id='login']",
            candidates_count: 3, confidence: 0.92, run_id: 501, created_at: '2026-09-01T10:00:00Z',
          },
        ],
      },
      {
        case_id: null,
        case_name: '未绑定用例',
        elements: [
          {
            element_id: 8, element_name: '提交按钮', page: '下单页',
            old_method: 'css selector', old_value: '#submit',
            candidates_count: 1, confidence: 0.7, run_id: null, created_at: '',
          },
          {
            element_id: 9, element_name: '取消按钮', page: '下单页',
            old_method: 'css selector', old_value: '#cancel',
            candidates_count: 2, confidence: 0.85, run_id: 502, created_at: '',
          },
        ],
      },
    ],
  })

  it('三 Tab：默认停留全部元素；切换失效待处理后首次拉取并按用例分组渲染，角标显示去重元素数', async () => {
    getStaleElementGroups.mockResolvedValue({ data: stalePayload() })
    const wrapper = await mountView()
    await flushPromises()

    const tabs = wrapper.findAll('.el-tabs__item').map((t) => t.text())
    expect(tabs.length).toBe(3)
    expect(tabs[0]).toContain('全部元素')
    expect(tabs[1]).toContain('失效待处理')
    expect(tabs[2]).toContain('疑似重复')
    expect(wrapper.find('.el-tabs__item.is-active').text()).toContain('全部元素')
    // 未进入不拉取
    expect(getStaleElementGroups).not.toHaveBeenCalled()

    await findTab(wrapper, '失效待处理').trigger('click')
    await flushPromises()
    expect(getStaleElementGroups).toHaveBeenCalledWith(1)

    const groups = wrapper.findAll('.stale-group')
    expect(groups.length).toBe(2)
    expect(groups[0].find('.stale-case').text()).toBe('登录成功')
    expect(groups[1].find('.stale-case').text()).toBe('未绑定用例')
    const rows = groups[0].findAll('.el-table__row')
    expect(rows.length).toBe(1)
    const text = rows[0].text()
    expect(text).toContain('登录按钮')
    expect(text).toContain('登录页')
    expect(text).toContain("xpath=//button[@id='login']")
    expect(text).toContain('92%')
    expect(rows[0].findAll('button').map((b) => b.text())).toEqual(['改库'])

    // 角标 N = total
    expect(findTab(wrapper, '失效待处理').find('.tab-badge').text()).toBe('3')

    // 已拉取过：切走再回来不重复请求
    await findTab(wrapper, '全部元素').trigger('click')
    await flushPromises()
    await findTab(wrapper, '失效待处理').trigger('click')
    await flushPromises()
    expect(getStaleElementGroups).toHaveBeenCalledTimes(1)
  })

  it('失效待处理空态：切换后显示「暂无失效待处理元素」且无角标', async () => {
    getStaleElementGroups.mockResolvedValue({ data: { total: 0, groups: [] } })
    const wrapper = await mountView()
    await flushPromises()

    await findTab(wrapper, '失效待处理').trigger('click')
    await flushPromises()
    expect(wrapper.find('.stale-pane').text()).toContain('暂无失效待处理元素')
    expect(wrapper.find('.tab-badge').exists()).toBe(false)
  })

  it('失效待处理行内改库：打开 ElementRepairDialog 并带元素与 run_id', async () => {
    getStaleElementGroups.mockResolvedValue({ data: stalePayload() })
    const wrapper = await mountView()
    await flushPromises()

    await findTab(wrapper, '失效待处理').trigger('click')
    await flushPromises()
    await wrapper.findAll('.stale-group')[0].findAll('button')[0].trigger('click')
    await flushPromises()

    const dialog = wrapper.findComponent(ElementRepairDialog)
    expect(dialog.props('modelValue')).toBe(true)
    expect(dialog.props('elementId')).toBe(7)
    expect(dialog.props('elementName')).toBe('登录按钮')
    expect(dialog.props('runId')).toBe(501)
  })

  it('全部元素：新增绑定用例数/绑定步骤数/状态列，行内含改库/合并/删除操作', async () => {
    mockRows([
      baseRow(1, '登录按钮', {
        bound_case_count: 12, bound_step_count: 57, status: 'stale', status_display: '待处理',
      }),
      baseRow(2, '提交按钮', {
        bound_case_count: 0, bound_step_count: 0, status: 'normal', status_display: '正常',
      }),
    ])
    const wrapper = await mountView()
    await flushPromises()

    const headers = wrapper.findAll('.el-table__header th').map((th) => th.text())
    expect(headers.indexOf('绑定用例数')).toBe(headers.indexOf('序号') + 1)
    expect(headers.indexOf('绑定步骤数')).toBe(headers.indexOf('绑定用例数') + 1)
    expect(headers.indexOf('状态')).toBe(headers.indexOf('绑定步骤数') + 1)
    expect(headers.indexOf('操作')).toBe(headers.indexOf('状态') + 1)

    const rows = wrapper.findAll('.el-table__row')
    const cells = rows[0].findAll('td').map((td) => td.text())
    expect(cells).toContain('12')
    expect(cells).toContain('57')
    expect(rows[0].find('.status-tag .el-tag').text()).toBe('待处理')
    expect(rows[0].find('.status-tag .el-tag').classes()).toContain('el-tag--warning')
    expect(rows[1].find('.status-tag .el-tag').text()).toBe('正常')
    expect(rows[1].find('.status-tag .el-tag').classes()).toContain('el-tag--success')

    const ops = rows[0].findAll('button').map((b) => b.text())
    expect(ops).toEqual(expect.arrayContaining(['改库', '合并', '删除']))
  })

  it('全部元素：行内「合并」打开合并弹窗，源元素为该行且未预填目标', async () => {
    mockRows([baseRow(1, '登录按钮')])
    const wrapper = await mountView()
    await flushPromises()

    await wrapper.findAll('.el-table__row')[0].findAll('button')
      .find((b) => b.text() === '合并').trigger('click')
    await flushPromises()

    const dialog = wrapper.findComponent(ElementMergeDialog)
    expect(dialog.props('visible')).toBe(true)
    expect(dialog.props('source').id).toBe(1)
    expect(dialog.props('target')).toBe(null)
  })

  it('删除阻断：400 + 用例清单时提示受影响用例，不提示通用失败', async () => {
    mockRows([baseRow(7, '登录按钮')])
    const confirmSpy = vi.spyOn(ElMessageBox, 'confirm').mockResolvedValue('confirm')
    const alertSpy = vi.spyOn(ElMessageBox, 'alert').mockResolvedValue('ok')
    const errorSpy = vi.spyOn(ElMessage, 'error').mockImplementation(() => {})
    deleteElement.mockRejectedValueOnce(Object.assign(new Error('元素被用例引用'), {
      __handled: true,
      response: {
        status: 400,
        data: { code: 400, message: '元素被用例引用', data: { cases: ['登录成功', '退出登录'] } },
      },
    }))
    const wrapper = await mountView()
    await flushPromises()

    await wrapper.findAll('.el-table__row')[0].findAll('button')
      .find((b) => b.text() === '删除').trigger('click')
    await flushPromises()

    expect(confirmSpy).toHaveBeenCalled()
    expect(deleteElement).toHaveBeenCalledWith(7)
    expect(alertSpy).toHaveBeenCalledWith(
      expect.stringContaining('「登录成功」、「退出登录」'),
      '无法删除元素',
      expect.any(Object),
    )
    // 引用阻断只走详情弹窗，不能再叠一条 toast（删除请求已静默全局提示）
    expect(errorSpy).not.toHaveBeenCalled()
  })

  it('删除失败：非引用阻断由页面兜底提示后端 message', async () => {
    mockRows([baseRow(8, '普通按钮')])
    vi.spyOn(ElMessageBox, 'confirm').mockResolvedValue('confirm')
    const errorSpy = vi.spyOn(ElMessage, 'error').mockImplementation(() => {})
    deleteElement.mockRejectedValueOnce({
      response: { status: 500, data: { message: '删除失败：服务内部错误' } },
    })
    const wrapper = await mountView()
    await flushPromises()

    await wrapper.findAll('.el-table__row')[0].findAll('button')
      .find((b) => b.text() === '删除').trigger('click')
    await flushPromises()

    expect(errorSpy).toHaveBeenCalledTimes(1)
    expect(errorSpy).toHaveBeenCalledWith('删除失败：服务内部错误')
  })

  it('孤儿清理：打开拉预览渲染候选，确认后调清理接口、展示删除数并刷新列表', async () => {
    getOrphanPreview.mockResolvedValue({
      data: {
        total: 2,
        results: [
          { id: 21, name: '废弃按钮', page: '登录页', source: 'record', updated_at: '2026-08-20T10:00:00Z' },
          { id: 22, name: '旧输入框', page: '登录页', source: 'scan', updated_at: '2026-08-21T11:00:00Z' },
        ],
      },
    })
    cleanupOrphans.mockResolvedValue({ data: { deleted: 2, skipped: 0, ids: [21, 22] } })
    const confirmSpy = vi.spyOn(ElMessageBox, 'confirm').mockResolvedValue('confirm')
    const okSpy = vi.spyOn(ElMessage, 'success').mockImplementation(() => {})
    const wrapper = await mountView()
    await flushPromises()

    await findButton(wrapper, '孤儿清理').trigger('click')
    await flushPromises()
    expect(getOrphanPreview).toHaveBeenCalledWith(1)

    const dialog = wrapper.findComponent(ElementOrphanDialog)
    expect(dialog.props('visible')).toBe(true)
    const rows = dialog.findAll('.el-table__row')
    expect(rows.length).toBe(2)
    expect(rows[0].text()).toContain('废弃按钮')
    expect(rows[0].text()).toContain('录制')
    expect(rows[1].text()).toContain('旧输入框')
    expect(rows[1].text()).toContain('扫描')

    const callsBefore = getElements.mock.calls.length
    await dialog.findAll('button').find((b) => b.text().includes('清理')).trigger('click')
    await flushPromises()
    expect(confirmSpy).toHaveBeenCalled()
    expect(cleanupOrphans).toHaveBeenCalledWith(1)
    expect(okSpy).toHaveBeenCalledWith('已清理 2 个孤儿元素')
    expect(dialog.emitted('cleaned')[0][0]).toEqual({ deleted: 2, skipped: 0, ids: [21, 22] })
    expect(dialog.props('visible')).toBe(false)
    expect(getElements.mock.calls.length).toBeGreaterThan(callsBefore)
  })

  it('孤儿清理空态：预览为空时提示「没有符合条件的孤儿元素」且清理按钮禁用', async () => {
    getOrphanPreview.mockResolvedValue({ data: { total: 0, results: [] } })
    const wrapper = await mountView()
    await flushPromises()

    await findButton(wrapper, '孤儿清理').trigger('click')
    await flushPromises()
    const dialog = wrapper.findComponent(ElementOrphanDialog)
    expect(dialog.text()).toContain('没有符合条件的孤儿元素')
    const btn = dialog.findAll('button').find((b) => b.text().includes('清理'))
    expect(btn.attributes('disabled')).toBeDefined()
  })

  it('疑似重复：仅点击扫描才请求；扫描中按钮 loading，结果表渲染源/目标/相似度与去合并预填', async () => {
    let resolveScan
    scanDuplicateElements.mockImplementation(() => new Promise((r) => { resolveScan = r }))
    const wrapper = await mountView()
    await flushPromises()

    await findTab(wrapper, '疑似重复').trigger('click')
    await flushPromises()
    expect(scanDuplicateElements).not.toHaveBeenCalled()

    const scanBtn = wrapper.findAll('.pane-toolbar button').find((b) => b.text() === '扫描')
    await scanBtn.trigger('click')
    await flushPromises()
    expect(scanBtn.classes()).toContain('is-loading')

    resolveScan({
      data: {
        total: 1,
        truncated: true,
        pairs: [{
          source: { id: 1, name: '登录按钮', page: '登录页' },
          target: { id: 2, name: '登录框', page: '登录页' },
          similarity: 0.93,
        }],
      },
    })
    await flushPromises()
    expect(scanDuplicateElements).toHaveBeenCalledWith(1)
    expect(wrapper.text()).toContain('结果已达扫描上限')

    const rows = wrapper.findAll('.el-table__row')
    expect(rows.length).toBe(1)
    expect(rows[0].text()).toContain('登录按钮')
    expect(rows[0].text()).toContain('登录框')
    expect(rows[0].text()).toContain('93%')

    await rows[0].findAll('button').find((b) => b.text() === '去合并').trigger('click')
    await flushPromises()
    const dialog = wrapper.findComponent(ElementMergeDialog)
    expect(dialog.props('source').id).toBe(1)
    expect(dialog.props('target').id).toBe(2)
    // 预填即拉预览
    expect(getMergePreview).toHaveBeenCalledWith(1, 2)

    // 合并成功：刷新列表
    const callsBefore = getElements.mock.calls.length
    dialog.vm.$emit('merged', { rebound_steps: 1, target_id: 2, log_id: 3 })
    await flushPromises()
    expect(getElements.mock.calls.length).toBeGreaterThan(callsBefore)
  })

  it('疑似重复空态：扫描后无配对时提示「未发现疑似重复」', async () => {
    scanDuplicateElements.mockResolvedValue({ data: { total: 0, truncated: false, pairs: [] } })
    const wrapper = await mountView()
    await flushPromises()

    await findTab(wrapper, '疑似重复').trigger('click')
    await flushPromises()
    await wrapper.findAll('.pane-toolbar button').find((b) => b.text() === '扫描').trigger('click')
    await flushPromises()

    expect(wrapper.text()).toContain('未发现疑似重复')
    expect(wrapper.text()).not.toContain('结果已达扫描上限')
  })

  it('扫描建库入口：按钮可用，点击打开扫描建库弹窗', async () => {
    const wrapper = await mountView()
    await flushPromises()

    const btn = findButton(wrapper, '扫描建库')
    expect(btn).toBeTruthy()
    expect(btn.attributes('disabled')).toBeUndefined()
    await btn.trigger('click')
    await flushPromises()

    const dialog = wrapper.findComponent(ElementScanDialog)
    expect(dialog.props('modelValue')).toBe(true)
    expect(dialog.props('projectId')).toBe(1)
  })

  it('扫描建库确认入库后刷新元素列表并失效失效待处理缓存', async () => {
    mockRows([baseRow(1, '登录按钮')])
    const wrapper = await mountView()
    await flushPromises()

    await findTab(wrapper, '失效待处理').trigger('click')
    await flushPromises()
    expect(getStaleElementGroups).toHaveBeenCalledTimes(1)

    const dialog = wrapper.findComponent(ElementScanDialog)
    const elementCalls = getElements.mock.calls.length
    dialog.vm.$emit('confirmed', { created: [{ id: 1 }], skipped: [], failed: [] })
    await flushPromises()

    expect(getElements.mock.calls.length).toBeGreaterThan(elementCalls)
    expect(getStaleElementGroups).toHaveBeenCalledTimes(2)
  })
  it('扫描结果「在元素库查看」按名称定位元素列表', async () => {
    const wrapper = await mountView()
    await flushPromises()

    const dialog = wrapper.findComponent(ElementScanDialog)
    dialog.vm.$emit('locate', { id: 9, name: '登录按钮' })
    await flushPromises()

    expect(dialog.props('modelValue')).toBe(false)
    const input = wrapper.find('input[placeholder="按元素名称搜索"]')
    expect(input.element.value).toBe('登录按钮')
    expect(getElements).toHaveBeenLastCalledWith(
      1, expect.objectContaining({ keyword: '登录按钮' }),
      expect.objectContaining({ signal: expect.any(AbortSignal) }))
  })
})

describe('ElementListView #94 变更留痕入口', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
    localStorage.clear()
    getElementChangeLogs.mockResolvedValue({ data: { total: 0, results: [] } })
  })

  const baseRow = (id, name, extra = {}) => ({
    id, name, page: '登录页', method: 'xpath', value: `//button[@id='b${id}']`, elem_index: 0, ...extra,
  })

  it('头部「变更留痕」打开项目级抽屉（不带 element_id）', async () => {
    getElements.mockResolvedValue({ data: { results: [baseRow(7, '登录按钮')], total: 1 } })
    const wrapper = await mountView()
    await flushPromises()

    const btn = wrapper.findAll('button').find((b) => b.text() === '变更留痕')
    expect(btn).toBeTruthy()
    await btn.trigger('click')
    await flushPromises()

    const drawer = wrapper.findComponent(ChangeLogDrawer)
    expect(drawer.props('visible')).toBe(true)
    expect(drawer.props('elementId')).toBe(null)
    expect(getElementChangeLogs).toHaveBeenCalledWith(1, { page: 1, page_size: 10 })
  })

  it('窄屏操作菜单打开当前行留痕，恢复宽屏后取消监听', async () => {
    const media = { matches:true, addEventListener:vi.fn(), removeEventListener:vi.fn() }
    const previous = Object.getOwnPropertyDescriptor(window, 'matchMedia')
    Object.defineProperty(window, 'matchMedia', {
      configurable:true,
      value:query => query === '(max-width: 760px)' ? media : { matches:false, addEventListener() {}, removeEventListener() {} },
    })
    try {
      getElements.mockResolvedValue({ data: { results: [baseRow(7, '登录按钮')], total: 1 } })
      const wrapper = await mountView()
      await flushPromises()
      const row = wrapper.find('.el-table__row')
      row.findComponent({ name:'ElDropdown' }).vm.$emit('command','logs')
      await flushPromises()
      expect(wrapper.findComponent(ChangeLogDrawer).props('elementId')).toBe(7)
      const resize = media.addEventListener.mock.calls.find(([event]) => event === 'change')[1]
      resize({matches:false})
      await flushPromises()
      expect(wrapper.find('.el-table__row').text()).toContain('查看留痕')
      wrapper.unmount()
      expect(media.removeEventListener).toHaveBeenCalledWith('change',resize)
    } finally {
      if (previous) Object.defineProperty(window, 'matchMedia', previous)
      else delete window.matchMedia
    }
  })

  it('行内「查看留痕」直接带 element_id 与元素名打开', async () => {
    getElements.mockResolvedValue({ data: { results: [baseRow(7, '登录按钮')], total: 1 } })
    const wrapper = await mountView()
    await flushPromises()

    const row = wrapper.findAll('.el-table__row')[0]
    await row.findAll('button').find(b => b.text() === '查看留痕').trigger('click')
    await flushPromises()

    const drawer = wrapper.findComponent(ChangeLogDrawer)
    expect(drawer.props('visible')).toBe(true)
    expect(drawer.props('elementId')).toBe(7)
    expect(drawer.props('elementName')).toBe('登录按钮')
    expect(getElementChangeLogs).toHaveBeenCalledWith(
      1, { page: 1, page_size: 10, element_id: 7 })
  })

  // US-METRICS-02：健康榜 [修复] 跳转承接（tab=stale&element=<id>）
  it('[修复] 跳转定位失效 Tab 并高亮目标元素', async () => {
    getStaleElementGroups.mockResolvedValue({
      data: {
        total: 1,
        groups: [{
          case_id: 3,
          case_name: '登录用例',
          elements: [{
            element_id: 7, element_name: '提交按钮', page: '登录页',
            old_method: 'xpath', old_value: '//*[@id="submit"]',
            candidates_count: 2, confidence: 0.86,
          }],
        }],
      },
    })
    await testRouter.push('/ui-auto/projects/1/elements?tab=stale&element=7')
    await testRouter.isReady()
    const wrapper = mount(ElementListView, { global: { plugins: [testRouter, ElementPlus] } })
    await flushPromises()

    expect(getStaleElementGroups).toHaveBeenCalledWith(1)
    expect(wrapper.find('.stale-group.is-focused').exists()).toBe(true)
    expect(wrapper.find('.focused-row').exists()).toBe(true)
  })

  it('[修复] 目标元素无待处理留痕 → 提示且不白屏', async () => {
    const info = vi.spyOn(ElMessage, 'info').mockImplementation(() => {})
    getStaleElementGroups.mockResolvedValue({ data: { total: 0, groups: [] } })
    await testRouter.push('/ui-auto/projects/1/elements?tab=stale&element=99')
    await testRouter.isReady()
    mount(ElementListView, { global: { plugins: [testRouter, ElementPlus] } })
    await flushPromises()

    expect(info).toHaveBeenCalledWith('该元素暂无待处理留痕（可能已改库、合并或删除）')
    info.mockRestore()
  })
})

// US-NAV-01 E8：页面离开后不得再有回包写状态 / 轮询越界
describe('ElementListView 页面生命周期', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
    vi.useRealTimers()
    localStorage.clear()
    getElements.mockResolvedValue({ data: { results: [], total: 0 } })
    getStaleElementGroups.mockResolvedValue({ data: { total: 0, groups: [] } })
  })

  it('列表请求乱序返回：旧响应不覆盖新结果（代次）', async () => {
    const pending = []
    getElements.mockImplementation(() => new Promise((resolve) => { pending.push(resolve) }))
    const wrapper = await mountView()
    expect(pending.length).toBe(1)

    wrapper.findComponent({ name: 'ElPagination' }).vm.$emit('size-change', 20)
    expect(pending.length).toBe(2)

    pending[1]({ data: { results: [{ id: 2, name: '新元素', page: '登录页', method: 'xpath', value: '//a', elem_index: 0 }], total: 1 } })
    await flushPromises()
    expect(wrapper.text()).toContain('新元素')

    pending[0]({ data: { results: [{ id: 1, name: '旧元素', page: '登录页', method: 'xpath', value: '//b', elem_index: 0 }], total: 1 } })
    await flushPromises()
    expect(wrapper.text()).toContain('新元素')
    expect(wrapper.text()).not.toContain('旧元素')
  })

  it('扫描未终态离开页面：轮询随即停止，卸载后不再查询扫描状态', async () => {
    const wrapper = await mountView()
    await flushPromises()
    startElementScan.mockResolvedValue({ data: { scan_id: 31, status: 'scanning' } })
    getElementScan.mockResolvedValue({ data: { status: 'scanning' } })

    await wrapper.findAll('button').find((b) => b.text() === '扫描建库').trigger('click')
    await flushPromises()
    const dialog = wrapper.findComponent(ElementScanDialog)
    await dialog.find('input[placeholder="如：https://example.com/login"]').setValue('https://env.example.com')

    vi.useFakeTimers()
    try {
      await dialog.findAll('button').find((b) => b.text() === '开始扫描').trigger('click')
      await vi.advanceTimersByTimeAsync(0)
      expect(startElementScan).toHaveBeenCalledWith(1, { url: 'https://env.example.com' })

      await vi.advanceTimersByTimeAsync(1000)
      expect(getElementScan).toHaveBeenCalledTimes(1)

      wrapper.unmount()
      await vi.advanceTimersByTimeAsync(5000)
      expect(getElementScan).toHaveBeenCalledTimes(1)  // 卸载后不再轮询
    } finally {
      vi.useRealTimers()
    }
  })

  it('卸载即 abort 在途列表请求（request 层 signal 支持）', async () => {
    let config = null
    getElements.mockImplementation((id, params, cfg) => {
      config = cfg
      return new Promise(() => {})
    })
    const wrapper = await mountView()
    expect(config?.signal).toBeInstanceOf(AbortSignal)
    expect(config.signal.aborted).toBe(false)
    wrapper.unmount()
    expect(config.signal.aborted).toBe(true)
  })

  it('壳已缓存项目 meta 时环境候选直接复用，不再发 meta 请求', async () => {
    useShellStore().setMeta(1, { environments: ['https://shell.example.com'] })
    const wrapper = await mountView()
    await flushPromises()
    expect(getProjectMeta).not.toHaveBeenCalled()
    expect(wrapper.vm.$.setupState.projectEnvironments).toEqual(['https://shell.example.com'])
    wrapper.unmount()
  })
})
