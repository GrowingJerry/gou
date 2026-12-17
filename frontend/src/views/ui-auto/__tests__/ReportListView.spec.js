import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { createRouter, createWebHistory } from 'vue-router'
import ElementPlus from 'element-plus'

import ReportListView from '../ReportListView.vue'
import { exportWord, getAggregatedReports } from '@/api/uiAuto'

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
const PREF_PAGE = 'reports'

// #115 聚合行样例（三源各一）
const CASE_ROW = {
  type: 'case', type_label: '单用例', id: 1, name: 'Login Test',
  host: 'https://example.com', status: 'success', status_label: '通过',
  total: 10, passed: 10, failed: 0, pass_rate: 100,
  time: '2026-09-07T10:00:00Z', url: '/ui-auto/projects/1/reports/1/detail',
}
const SUITE_ROW = {
  type: 'suite', type_label: '测试集', id: 2, name: '冒烟集·第1轮',
  host: 'https://example.com', status: 'partial', status_label: '部分通过',
  total: 5, passed: 4, failed: 1, pass_rate: 80,
  time: '2026-09-07T11:00:00Z', url: '/ui-auto/projects/1/suites/3/runs/2',
}
const PLAN_ROW = {
  type: 'plan', type_label: '测试计划', id: 3, name: 'nightly·第2次',
  host: '', status: 'failed', status_label: '未通过',
  total: 5, passed: 3, failed: 2, pass_rate: 60,
  time: '2026-09-07T12:00:00Z', url: '/ui-auto/projects/1/plans/4/runs/3/report',
}

// Mock API 层
vi.mock('@/api/uiAuto', () => ({
  getAggregatedReports: vi.fn().mockResolvedValue({
    data: { results: [], total: 0 },
  }),
  // 拦截器对 blob 响应原样返回 Blob
  exportWord: vi.fn().mockResolvedValue(new Blob(['docx-content'])),
  getReportDetail: vi.fn(),
}))

// 测试路由
const testRouter = createRouter({
  history: createWebHistory(),
  routes: [
    { path: '/ui-auto/projects/:projectId/reports', component: ReportListView },
    { path: '/ui-auto/projects/:projectId/reports/:reportId/detail', component: { template: '<div>detail</div>' } },
    { path: '/ui-auto/projects/:projectId/suites/:suiteId/runs/:suiteRunId', component: { template: '<div>suite-run</div>' } },
    { path: '/ui-auto/projects/:projectId/plans/:planId/runs/:planRunId/report', component: { template: '<div>plan-report</div>' } },
    { path: '/ui-auto/projects/:projectId/cases', component: { template: '<div>cases</div>' } },
    { path: '/login', component: { template: '<div>login</div>' } },
  ],
})

const mountView = async () => {
  testRouter.push('/ui-auto/projects/1/reports')
  await testRouter.isReady()
  return mount(ReportListView, { global: { plugins: [testRouter, ElementPlus] } })
}

// US-NAV-01：列表请求第三个参数为页面级 AbortController 配置（卸载即 abort）
const LIST_SIGNAL = expect.objectContaining({ signal: expect.any(AbortSignal) })

describe('ReportListView', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
    localStorage.clear()  // 复位 #64 偏好，防用例串扰
    getAggregatedReports.mockResolvedValue({
      data: { results: [CASE_ROW], total: 1 },
    })
  })

  it('渲染工具栏与列表卡片，挂载时拉取聚合报告', async () => {
    const wrapper = await mountView()
    await flushPromises()
    expect(wrapper.find('.toolbar-card').exists()).toBe(true)
    expect(wrapper.find('.list-card').exists()).toBe(true)
    expect(getAggregatedReports).toHaveBeenCalledWith(
      1, expect.objectContaining({ page: 1, page_size: 10, type: 'all' }), LIST_SIGNAL)
    // 表格渲染出 mock 数据（名称 + 状态文案 + 类型徽标）
    expect(wrapper.text()).toContain('Login Test')
    expect(wrapper.text()).toContain('通过')
    expect(wrapper.text()).toContain('单用例')
  })

  it('搜索输入防抖后携带 keyword 参数请求', async () => {
    const wrapper = await mountView()
    await flushPromises()
    await wrapper.find('input[placeholder="搜索用例名称或环境"]').setValue('Login')
    await new Promise((r) => setTimeout(r, 400))  // 防抖 300ms
    await flushPromises()
    expect(getAggregatedReports).toHaveBeenCalledWith(
      1, expect.objectContaining({ keyword: 'Login' }), LIST_SIGNAL)
  })

  it('点击查看详情按行 url 直达（case → detail）', async () => {
    const pushSpy = vi.spyOn(testRouter, 'push')
    const wrapper = await mountView()
    await flushPromises()
    await wrapper.find('.el-table__row .el-button--primary').trigger('click')
    await flushPromises()
    expect(pushSpy).toHaveBeenCalledWith('/ui-auto/projects/1/reports/1/detail')
  })

  it('三源行各自直达现有报告页', async () => {
    getAggregatedReports.mockResolvedValue({
      data: { results: [CASE_ROW, SUITE_ROW, PLAN_ROW], total: 3 },
    })
    const pushSpy = vi.spyOn(testRouter, 'push')
    const wrapper = await mountView()
    await flushPromises()
    const rows = wrapper.findAll('.el-table__row')
    expect(rows).toHaveLength(3)
    // 类型徽标
    expect(wrapper.text()).toContain('测试集')
    expect(wrapper.text()).toContain('测试计划')
    await rows[1].find('.el-button--primary').trigger('click')
    expect(pushSpy).toHaveBeenCalledWith('/ui-auto/projects/1/suites/3/runs/2')
    await rows[2].find('.el-button--primary').trigger('click')
    expect(pushSpy).toHaveBeenCalledWith('/ui-auto/projects/1/plans/4/runs/3/report')
  })

  it('类型 tab 切换携带 type 参数并重置分页', async () => {
    const wrapper = await mountView()
    await flushPromises()
    await wrapper.find('.type-tabs input[value="suite"]').setValue(true)
    await flushPromises()
    expect(getAggregatedReports).toHaveBeenLastCalledWith(
      1, expect.objectContaining({ type: 'suite', page: 1 }), LIST_SIGNAL)
  })

  it('点击导出 Word 触发 blob 下载', async () => {
    // jsdom 无 createObjectURL/revokeObjectURL，需桩
    const createUrlSpy = vi.fn().mockReturnValue('blob:mock-url')
    const revokeSpy = vi.fn()
    global.URL.createObjectURL = createUrlSpy
    global.URL.revokeObjectURL = revokeSpy
    const wrapper = await mountView()
    await flushPromises()
    const btn = wrapper.findAll('button').find((b) => b.text().includes('导出 Word'))
    await btn.trigger('click')
    await flushPromises()
    expect(exportWord).toHaveBeenCalledWith(1)
    expect(createUrlSpy).toHaveBeenCalled()
    expect(revokeSpy).toHaveBeenCalledWith('blob:mock-url')
  })

  it('空态：空列表渲染引导文案与「去执行用例」按钮，点击跳用例管理', async () => {
    getAggregatedReports.mockResolvedValue({ data: { results: [], total: 0 } })
    const wrapper = await mountView()
    await flushPromises()
    expect(wrapper.find('.el-empty').exists()).toBe(true)
    expect(wrapper.text()).toContain('报告中心汇总每次用例执行的结果')
    const goBtn = wrapper.findAll('button').find((b) => b.text().includes('去执行用例'))
    expect(goBtn).toBeTruthy()
    await goBtn.trigger('click')
    await flushPromises()
    // 报告由用例执行产生，引导到用例管理发起执行
    expect(testRouter.currentRoute.value.path).toBe('/ui-auto/projects/1/cases')
  })

  it('空态：类型过滤下无数据提示「暂无该类型的报告」', async () => {
    getAggregatedReports.mockResolvedValue({ data: { results: [], total: 0 } })
    const wrapper = await mountView()
    await flushPromises()
    await wrapper.find('.type-tabs input[value="plan"]').setValue(true)
    await flushPromises()
    expect(wrapper.text()).toContain('暂无该类型的报告')
  })

  it('空态：loading 期间不显示，请求返回空列表后才显示', async () => {
    let resolveReq
    getAggregatedReports.mockImplementation(() => new Promise((r) => { resolveReq = r }))
    const wrapper = await mountView()
    await flushPromises()
    // loading 中：空态不渲染（不闪空态）
    expect(wrapper.find('.el-empty').exists()).toBe(false)
    resolveReq({ data: { results: [], total: 0 } })
    await flushPromises()
    expect(wrapper.find('.el-empty').exists()).toBe(true)
  })

  it('空态：有数据时不显示', async () => {
    const wrapper = await mountView()
    await flushPromises()
    expect(wrapper.find('.el-empty').exists()).toBe(false)
    expect(wrapper.text()).toContain('Login Test')
  })

  it('卸载即 abort 在途列表请求（页面级 AbortController，ERR_CANCELED 由拦截器静默）', async () => {
    let captured = null
    getAggregatedReports.mockImplementation((id, params, config) => {
      captured = config?.signal
      return new Promise(() => {})  // 保持在途：模拟路由快速离开
    })
    const wrapper = await mountView()
    await flushPromises()
    expect(captured).toBeInstanceOf(AbortSignal)
    expect(captured.aborted).toBe(false)

    wrapper.unmount()
    expect(captured.aborted).toBe(true)
  })
})

describe('ReportListView #64 列表偏好持久化', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
    localStorage.clear()
    getAggregatedReports.mockResolvedValue({ data: { results: [], total: 0 } })
  })

  const readPrefs = () => JSON.parse(localStorage.getItem(PREFS_KEY) || '{}')[PREF_PAGE] || {}

  it('pageSize 初始读取：预写偏好后挂载按 50 请求', async () => {
    localStorage.setItem(PREFS_KEY, JSON.stringify({ [PREF_PAGE]: { pageSize: 50 } }))
    await mountView()
    await flushPromises()
    expect(getAggregatedReports).toHaveBeenCalledWith(
      1, expect.objectContaining({ page_size: 50 }), LIST_SIGNAL)
  })

  it('pageSize 切换写回：偏好更新并按新大小拉取', async () => {
    const wrapper = await mountView()
    await flushPromises()
    wrapper.findComponent({ name: 'ElPagination' }).vm.$emit('size-change', 20)
    await flushPromises()
    expect(readPrefs().pageSize).toBe(20)
    expect(getAggregatedReports).toHaveBeenLastCalledWith(
      1, expect.objectContaining({ page_size: 20 }), LIST_SIGNAL)
  })

  it('keyword 初始读取恢复：预写偏好回填搜索框并携带请求', async () => {
    localStorage.setItem(PREFS_KEY, JSON.stringify({ [PREF_PAGE]: { 'keyword:1': 'Login' } }))
    const wrapper = await mountView()
    await flushPromises()
    expect(wrapper.find('input[placeholder="搜索用例名称或环境"]').element.value).toBe('Login')
    expect(getAggregatedReports).toHaveBeenCalledWith(
      1, expect.objectContaining({ keyword: 'Login' }), LIST_SIGNAL)
  })

  it('keyword 变化写回：防抖后偏好更新并携带请求', async () => {
    const wrapper = await mountView()
    await flushPromises()
    await wrapper.find('input[placeholder="搜索用例名称或环境"]').setValue('Login')
    await new Promise((r) => setTimeout(r, 350))  // 防抖 300ms
    await flushPromises()
    expect(readPrefs()['keyword:1']).toBe('Login')
    expect(getAggregatedReports).toHaveBeenLastCalledWith(
      1, expect.objectContaining({ keyword: 'Login' }), LIST_SIGNAL)
  })
})

describe('ReportListView 去壳（US-NAV-01 B1）', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
    localStorage.clear()
    getAggregatedReports.mockResolvedValue({ data: { results: [CASE_ROW], total: 1 } })
  })

  it('可独立挂载：不渲染 旧壳 壳（无左菜单/顶栏），根节点为页面容器', async () => {
    const wrapper = await mountView()
    await flushPromises()
    expect(wrapper.find('.subsystem-layout').exists()).toBe(false)
    expect(wrapper.findAll('.el-menu-item')).toHaveLength(0)
    expect(wrapper.find('.report-list').exists()).toBe(true)
    expect(wrapper.text()).toContain('Login Test')
  })
})
