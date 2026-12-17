import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { enableAutoUnmount, flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { createRouter, createWebHistory } from 'vue-router'
import ElementPlus, { ElMessageBox } from 'element-plus'

import RecordSessionListView from '../RecordSessionListView.vue'
import { deleteRecordSession, getRecordSessions } from '@/api/uiAuto'

enableAutoUnmount(afterEach)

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
const PREF_PAGE = 'record-sessions'

// Mock API 层（不触网）
vi.mock('@/api/uiAuto', () => ({
  getRecordSessions: vi.fn().mockResolvedValue({
    data: {
      results: [
        {
          id: 81, name: 'AI登录录制', host: 'http://localhost:5173', mode: 'ai',
          status: 'stopped', step_count: 9, created_at: '2026-09-21T14:00:00',
        },
        {
          id: 74, name: '登录', host: 'http://localhost:5173', mode: 'manual',
          status: 'generated', step_count: 10, created_at: '2026-09-20T10:00:00',
        },
      ],
      total: 2,
    },
  }),
  deleteRecordSession: vi.fn().mockResolvedValue({ data: {} }),
}))

const testRouter = createRouter({
  history: createWebHistory(),
  routes: [
    { path: '/ui-auto/projects/:projectId/record-sessions', component: RecordSessionListView },
    { path: '/ui-auto/projects/:projectId/record-sessions/:sessionId', component: { template: '<div>session</div>' } },
    { path: '/ui-auto/projects/:projectId/cases', component: { template: '<div>cases</div>' } },
    { path: '/login', component: { template: '<div>login</div>' } },
  ],
})

const mountView = async () => {
  testRouter.push('/ui-auto/projects/47/record-sessions')
  await testRouter.isReady()
  return mount(RecordSessionListView, { global: { plugins: [testRouter, ElementPlus] } })
}

describe('RecordSessionListView（录制会话列表）', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
    localStorage.clear()  // 复位 #64 偏好，防用例串扰
    getRecordSessions.mockResolvedValue({
      data: {
        results: [
          {
            id: 81, name: 'AI登录录制', host: 'http://localhost:5173', mode: 'ai',
            status: 'stopped', step_count: 9, created_at: '2026-09-21T14:00:00',
          },
          {
            id: 74, name: '登录', host: 'http://localhost:5173', mode: 'manual',
            status: 'generated', step_count: 10, created_at: '2026-09-20T10:00:00',
          },
        ],
        total: 2,
      },
    })
  })

  it('渲染列表：模式/状态/步骤数/时间', async () => {
    const wrapper = await mountView()
    await flushPromises()
    expect(wrapper.text()).toContain('AI登录录制')
    expect(wrapper.text()).toContain('AI')
    expect(wrapper.text()).toContain('人工')
    expect(wrapper.text()).toContain('已停止')
    expect(wrapper.text()).toContain('已生成脚本')
    expect(getRecordSessions).toHaveBeenCalledWith(47, expect.objectContaining({ page: 1 }))
  })

  it('「进入」AI 会话跳转带 ?mode=ai，人工会话不带', async () => {
    const wrapper = await mountView()
    await flushPromises()
    const enterBtns = wrapper.findAll('.el-table__row button').filter((b) => b.text() === '进入')
    await enterBtns[0].trigger('click')  // AI 会话
    await flushPromises()
    expect(testRouter.currentRoute.value.path).toBe('/ui-auto/projects/47/record-sessions/81')
    expect(testRouter.currentRoute.value.query.mode).toBe('ai')

    await wrapper.findAll('.el-table__row button').filter((b) => b.text() === '进入')[1].trigger('click')
    await flushPromises()
    expect(testRouter.currentRoute.value.path).toBe('/ui-auto/projects/47/record-sessions/74')
    expect(testRouter.currentRoute.value.query.mode).toBeUndefined()
  })

  it('删除：确认后调用 deleteRecordSession 并刷新', async () => {
    const wrapper = await mountView()
    await flushPromises()
    const confirmSpy = vi.spyOn(ElMessageBox, 'confirm').mockResolvedValue('confirm')
    await wrapper.findAll('.el-table__row button').filter((b) => b.text() === '删除')[0].trigger('click')
    await flushPromises()
    expect(confirmSpy).toHaveBeenCalled()
    expect(deleteRecordSession).toHaveBeenCalledWith(81)
  })

  it('空态：空列表渲染引导文案与「新建录制会话」按钮，点击跳用例管理发起录制', async () => {
    getRecordSessions.mockResolvedValue({ data: { results: [], total: 0 } })
    const wrapper = await mountView()
    await flushPromises()
    expect(wrapper.find('.el-empty').exists()).toBe(true)
    expect(wrapper.text()).toContain('录制会话承载人工/AI 录制的操作步骤')
    const createBtn = wrapper.findAll('button').find((b) => b.text().includes('新建录制会话'))
    expect(createBtn).toBeTruthy()
    await createBtn.trigger('click')
    await flushPromises()
    // 录制发起入口在用例管理页（人工录制 / AI 录制）
    expect(testRouter.currentRoute.value.path).toBe('/ui-auto/projects/47/cases')
  })

  it('空态：loading 期间不显示，请求返回空列表后才显示', async () => {
    let resolveReq
    getRecordSessions.mockImplementation(() => new Promise((r) => { resolveReq = r }))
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
    expect(wrapper.text()).toContain('AI登录录制')
  })

  it('浏览器恢复缓存页面时自动刷新，卸载后移除监听', async () => {
    const wrapper = await mountView()
    await flushPromises()
    expect(getRecordSessions).toHaveBeenCalledTimes(1)
    const event = new Event('pageshow')
    Object.defineProperty(event, 'persisted', { value: true })
    window.dispatchEvent(event)
    await flushPromises()
    expect(getRecordSessions).toHaveBeenCalledTimes(2)
    wrapper.unmount()
    window.dispatchEvent(event)
    expect(getRecordSessions).toHaveBeenCalledTimes(2)
  })
})

describe('RecordSessionListView #64 列表偏好持久化', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
    localStorage.clear()
    getRecordSessions.mockResolvedValue({ data: { results: [], total: 0 } })
  })

  const readPrefs = () => JSON.parse(localStorage.getItem(PREFS_KEY) || '{}')[PREF_PAGE] || {}

  it('pageSize 初始读取：预写偏好后挂载按 50 请求', async () => {
    localStorage.setItem(PREFS_KEY, JSON.stringify({ [PREF_PAGE]: { pageSize: 50 } }))
    await mountView()
    await flushPromises()
    expect(getRecordSessions).toHaveBeenCalledWith(47, expect.objectContaining({ page_size: 50 }))
  })

  it('pageSize 切换写回：偏好更新并按新大小拉取', async () => {
    const wrapper = await mountView()
    await flushPromises()
    wrapper.findComponent({ name: 'ElPagination' }).vm.$emit('size-change', 20)
    await flushPromises()
    expect(readPrefs().pageSize).toBe(20)
    expect(getRecordSessions).toHaveBeenLastCalledWith(47, expect.objectContaining({ page_size: 20 }))
  })

  it('keyword 初始读取恢复：预写偏好回填搜索框并携带请求', async () => {
    localStorage.setItem(PREFS_KEY, JSON.stringify({ [PREF_PAGE]: { 'keyword:47': '登录' } }))
    const wrapper = await mountView()
    await flushPromises()
    expect(wrapper.find('input[placeholder="搜索会话名称"]').element.value).toBe('登录')
    expect(getRecordSessions).toHaveBeenCalledWith(47, expect.objectContaining({ keyword: '登录' }))
  })

  it('keyword 变化写回：防抖后偏好更新并携带请求', async () => {
    const wrapper = await mountView()
    await flushPromises()
    await wrapper.find('input[placeholder="搜索会话名称"]').setValue('登录')
    await new Promise((r) => setTimeout(r, 350))  // 防抖 300ms
    await flushPromises()
    expect(readPrefs()['keyword:47']).toBe('登录')
    expect(getRecordSessions).toHaveBeenLastCalledWith(47, expect.objectContaining({ keyword: '登录' }))
  })

  // US-NAV-01 E8：分页/搜索并发时旧响应不得覆盖新结果（代次守卫）
  it('请求乱序返回：旧响应不覆盖新结果', async () => {
    const pending = []
    getRecordSessions.mockImplementation(() => new Promise((resolve) => { pending.push(resolve) }))
    const wrapper = await mountView()
    expect(pending.length).toBe(1)

    wrapper.findComponent({ name: 'ElPagination' }).vm.$emit('size-change', 20)
    expect(pending.length).toBe(2)

    pending[1]({ data: { results: [{ id: 1, name: '新会话', mode: 'manual', status: 'stopped', step_count: 1 }], total: 1 } })
    await flushPromises()
    expect(wrapper.text()).toContain('新会话')

    pending[0]({ data: { results: [{ id: 2, name: '旧会话', mode: 'manual', status: 'stopped', step_count: 1 }], total: 1 } })
    await flushPromises()
    expect(wrapper.text()).toContain('新会话')
    expect(wrapper.text()).not.toContain('旧会话')
  })
})
