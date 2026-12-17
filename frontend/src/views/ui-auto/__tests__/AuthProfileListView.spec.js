import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { createRouter, createWebHistory } from 'vue-router'
import ElementPlus, { ElMessageBox } from 'element-plus'

import AuthProfileListView from '../AuthProfileListView.vue'
import {
  cancelAuthCapture, completeAuthCapture, createAuthCapture, deleteAuthProfile,
  getAuthExtractionStatus, getAuthProfiles, refreshAuthProfile,
  setAuthProfileDefault, unsetAuthProfileDefault,
} from '@/api/uiAuto'
import { getProjectMeta } from '@/api/project'
import { listAgents } from '@/api/agent'
import { useShellStore } from '@/stores/shell'

vi.mock('@/api/uiAuto', () => ({
  getAuthProfiles: vi.fn().mockResolvedValue({
    data: {
      results: [
        { id: 1, name: 'admin', host: 'http://x.com', is_default: true,
          last_refreshed_at: '2026-10-01T10:00:00', created_at: '2026-09-30T10:00:00' },
        { id: 2, name: 'tester', host: 'http://y.com', is_default: false,
          last_refreshed_at: '2026-10-01T09:00:00', created_at: '2026-09-29T09:00:00' },
      ],
      total: 2, page: 1, page_size: 10,
    },
  }),
  createAuthCapture: vi.fn().mockResolvedValue({ data: { capture_id: 5 } }),
  getAuthCaptureStatus: vi.fn().mockResolvedValue({ data: { status: 'waiting_login' } }),
  completeAuthCapture: vi.fn().mockResolvedValue({
    data: { profile: { id: 3, name: 'admin', host: 'http://x.com', is_default: false,
                       last_refreshed_at: '2026-10-01T11:00:00', created_at: '2026-10-01T11:00:00' } },
  }),
  cancelAuthCapture: vi.fn().mockResolvedValue({ data: { cancelled: true } }),
  deleteAuthProfile: vi.fn().mockResolvedValue({ data: {} }),
  setAuthProfileDefault: vi.fn().mockResolvedValue({ data: {} }),
  unsetAuthProfileDefault: vi.fn().mockResolvedValue({ data: {} }),
  refreshAuthProfile: vi.fn().mockResolvedValue({ data: { mode: 'replay', extraction_id: 21 } }),
  getAuthExtractionStatus: vi.fn().mockResolvedValue({ data: { status: 'success' } }),
}))

vi.mock('@/api/project', () => ({
  // US-NAV-01：环境下拉取项目壳元数据（成员安全九字段），不再拉项目详情
  getProjectMeta: vi.fn().mockResolvedValue({
    data: { environments: ['http://x.com', 'http://y.com'], role: 'owner' },
  }),
}))

vi.mock('@/api/agent', () => ({
  listAgents: vi.fn().mockResolvedValue({ data: { results: [], count: 0 } }),
}))

const testRouter = createRouter({
  history: createWebHistory(),
  routes: [
    { path: '/ui-auto/projects/:projectId/auth-profiles', component: AuthProfileListView },
  ],
})

const mountView = async () => {
  testRouter.push('/ui-auto/projects/1/auth-profiles')
  await testRouter.isReady()
  const wrapper = mount(AuthProfileListView, { global: { plugins: [testRouter, ElementPlus] } })
  await flushPromises()
  return wrapper
}

describe('AuthProfileListView（US-AUTH-01 登录态管理）', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
    getAuthProfiles.mockResolvedValue({
      data: {
        results: [
          { id: 1, name: 'admin', host: 'http://x.com', is_default: true,
            last_refreshed_at: '2026-10-01T10:00:00', created_at: '2026-09-30T10:00:00' },
          { id: 2, name: 'tester', host: 'http://y.com', is_default: false,
            last_refreshed_at: '2026-10-01T09:00:00', created_at: '2026-09-29T09:00:00' },
        ],
        total: 2, page: 1, page_size: 10,
      },
    })
  })

  it('元数据列表渲染（名称/环境/默认标记/时间），不展示 storage_state', async () => {
    const wrapper = await mountView()
    const text = wrapper.text()
    expect(text).toContain('admin')
    expect(text).toContain('http://x.com')
    expect(text).toContain('环境默认')
    expect(text).not.toContain('storage_state')
    expect(text).not.toContain('cookies')
    wrapper.unmount()
  })

  it('环境下拉取项目壳元数据 getProjectMeta（不再拉项目详情）', async () => {
    const wrapper = await mountView()
    await flushPromises()
    expect(getProjectMeta).toHaveBeenCalledWith(1)
    // 元数据 environments 驱动捕获表单默认环境（详情接口未 mock，调用即报错）
    await wrapper.findAll('button').find((b) => b.text() === '新建捕获').trigger('click')
    await flushPromises()
    const overlay = wrapper.findAll('.el-overlay-dialog')
      .find((o) => o.attributes('aria-label') === '新建登录态捕获')
    await overlay.find('input[placeholder="如：admin"]').setValue('newauth')
    await overlay.findAll('button').find((b) => b.text() === '开始捕获').trigger('click')
    await flushPromises()
    expect(createAuthCapture).toHaveBeenCalledWith(1, { host: 'http://x.com', name: 'newauth' })
    wrapper.unmount()
  })

  it('新建捕获两阶段：表单提交 → 等待态（完成并导出/取消按钮）', async () => {
    const wrapper = await mountView()
    await wrapper.findAll('button').find((b) => b.text() === '新建捕获').trigger('click')
    await flushPromises()
    const overlay = wrapper.findAll('.el-overlay-dialog')
      .find((o) => o.attributes('aria-label') === '新建登录态捕获')
    expect(overlay).toBeTruthy()
    // 表单：环境默认选第一个；填名称
    await overlay.find('input[placeholder="如：admin"]').setValue('newauth')
    await overlay.findAll('button').find((b) => b.text() === '开始捕获').trigger('click')
    await flushPromises()
    expect(createAuthCapture).toHaveBeenCalledWith(1, { host: 'http://x.com', name: 'newauth' })
    // 阶段②等待态
    const text = wrapper.text()
    expect(text).toContain('完成并导出')
    expect(text).toContain('取消捕获')
    wrapper.unmount()
  })

  it('完成并导出：调 complete 并刷新列表', async () => {
    const wrapper = await mountView()
    await wrapper.findAll('button').find((b) => b.text() === '新建捕获').trigger('click')
    await flushPromises()
    const overlay = wrapper.findAll('.el-overlay-dialog')
      .find((o) => o.attributes('aria-label') === '新建登录态捕获')
    await overlay.find('input[placeholder="如：admin"]').setValue('newauth')
    await overlay.findAll('button').find((b) => b.text() === '开始捕获').trigger('click')
    await flushPromises()
    const callsBefore = getAuthProfiles.mock.calls.length
    await wrapper.findAll('button').find((b) => b.text() === '完成并导出').trigger('click')
    await flushPromises()
    expect(completeAuthCapture).toHaveBeenCalledWith(5)
    expect(getAuthProfiles.mock.calls.length).toBeGreaterThan(callsBefore)
    wrapper.unmount()
  })

  it('重新捕获带 profile_id；删除需确认后调 delete', async () => {
    vi.spyOn(ElMessageBox, 'confirm').mockResolvedValue(true)
    const wrapper = await mountView()
    const rows = wrapper.findAll('.el-table__row')
    // 重新捕获（第 2 行 tester）
    await rows[1].findAll('button').find((b) => b.text() === '重新捕获').trigger('click')
    await flushPromises()
    const overlay = wrapper.findAll('.el-overlay-dialog')
      .find((o) => o.attributes('aria-label') === '重新捕获登录态')
    expect(overlay).toBeTruthy()
    await overlay.findAll('button').find((b) => b.text() === '开始捕获').trigger('click')
    await flushPromises()
    expect(createAuthCapture).toHaveBeenCalledWith(1, {
      host: 'http://y.com', name: 'tester', profile_id: 2,
    })
    // 删除（第 1 行 admin）
    const rows2 = wrapper.findAll('.el-table__row')
    await rows2[0].findAll('button').find((b) => b.text() === '删除').trigger('click')
    await flushPromises()
    expect(deleteAuthProfile).toHaveBeenCalledWith(1)
    wrapper.unmount()
  })

  it('设为/取消默认标记', async () => {
    const wrapper = await mountView()
    const rows = wrapper.findAll('.el-table__row')
    await rows[1].findAll('button').find((b) => b.text() === '设为默认').trigger('click')
    await flushPromises()
    expect(setAuthProfileDefault).toHaveBeenCalledWith(2)
    await rows[0].findAll('button').find((b) => b.text() === '取消默认').trigger('click')
    await flushPromises()
    expect(unsetAuthProfileDefault).toHaveBeenCalledWith(1)
    wrapper.unmount()
  })

  it('空态：空列表渲染引导文案与「新建登录态」按钮，点击打开捕获对话框', async () => {
    getAuthProfiles.mockResolvedValue({ data: { results: [], total: 0 } })
    const wrapper = await mountView()
    expect(wrapper.find('.el-empty').exists()).toBe(true)
    expect(wrapper.text()).toContain('登录态保存各环境的登录会话')
    const createBtn = wrapper.findAll('button').find((b) => b.text().includes('新建登录态'))
    expect(createBtn).toBeTruthy()
    await createBtn.trigger('click')
    await flushPromises()
    const overlay = wrapper.findAll('.el-overlay-dialog')
      .find((o) => o.attributes('aria-label') === '新建登录态捕获')
    expect(overlay).toBeTruthy()
    wrapper.unmount()
  })

  it('空态：loading 期间不显示，请求返回空列表后才显示', async () => {
    let resolveReq
    getAuthProfiles.mockImplementation(() => new Promise((r) => { resolveReq = r }))
    const wrapper = await mountView()
    // loading 中：空态不渲染（不闪空态）
    expect(wrapper.find('.el-empty').exists()).toBe(false)
    resolveReq({ data: { results: [], total: 0 } })
    await flushPromises()
    expect(wrapper.find('.el-empty').exists()).toBe(true)
    wrapper.unmount()
  })

  it('空态：有数据时不显示', async () => {
    const wrapper = await mountView()
    expect(wrapper.find('.el-empty').exists()).toBe(false)
    expect(wrapper.text()).toContain('admin')
    wrapper.unmount()
  })

  it('#68 删除登录态二次确认：弹确认框，取消不删，确认才调 API', async () => {
    const confirmSpy = vi.spyOn(ElMessageBox, 'confirm')
    const wrapper = await mountView()
    const deleteBtnOf = (name) => wrapper.findAll('.el-table__row')
      .find((r) => r.text().includes(name))
      .findAll('button').find((b) => b.text() === '删除')
    // 取消：不调删除 API
    confirmSpy.mockRejectedValue('cancel')
    await deleteBtnOf('admin').trigger('click')
    await flushPromises()
    expect(confirmSpy).toHaveBeenCalledWith(
      expect.stringContaining('「admin」'), '警告', expect.any(Object))
    expect(deleteAuthProfile).not.toHaveBeenCalled()
    // 确认：才调删除 API
    confirmSpy.mockResolvedValue('confirm')
    await deleteBtnOf('admin').trigger('click')
    await flushPromises()
    expect(deleteAuthProfile).toHaveBeenCalledWith(1)
    wrapper.unmount()
  })
})

// 捕获对话框「执行设备」选择（默认服务器本地，仅在线 Agent 可选）
describe('AuthProfileListView 捕获执行设备', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
    getAuthProfiles.mockResolvedValue({ data: { results: [], total: 0 } })
  })

  const openCaptureDialog = async (wrapper) => {
    await wrapper.findAll('button').find((b) => b.text() === '新建捕获').trigger('click')
    await flushPromises()
    return wrapper.findAll('.el-overlay-dialog')
      .find((o) => o.attributes('aria-label') === '新建登录态捕获')
  }
  const deviceItem = (overlay) =>
    overlay.findAll('.el-form-item').find((f) => f.text().includes('执行设备'))

  it('选择在线 Agent 后提交 payload 带 agent', async () => {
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
    const overlay = await openCaptureDialog(wrapper)
    expect(listAgents).toHaveBeenCalledWith(1, { page_size: 100 }, { silent: true })
    const item = deviceItem(overlay)
    expect(item.text()).toContain('默认使用服务器本地浏览器')
    await item.findComponent({ name: 'ElSelect' }).vm.$emit('update:modelValue', 9)
    await flushPromises()
    expect(item.text()).toContain('浏览器将在所选设备上打开')
    await overlay.find('input[placeholder="如：admin"]').setValue('newauth')
    await overlay.findAll('button').find((b) => b.text() === '开始捕获').trigger('click')
    await flushPromises()
    expect(createAuthCapture).toHaveBeenCalledWith(1, expect.objectContaining({ agent: 9 }))
    wrapper.unmount()
  })

  it('无在线 Agent 时提示并禁用选择，仍可本地捕获（payload 不带 agent）', async () => {
    listAgents.mockResolvedValueOnce({
      data: { results: [{ id: 10, name: '离线机', status: 'offline', host_info: {} }], count: 1 },
    })
    const wrapper = await mountView()
    const overlay = await openCaptureDialog(wrapper)
    const item = deviceItem(overlay)
    expect(item.text()).toContain('暂无在线 Agent，仍可使用服务器本地捕获')
    expect(item.findComponent({ name: 'ElSelect' }).props('disabled')).toBe(true)
    await overlay.find('input[placeholder="如：admin"]').setValue('newauth')
    await overlay.findAll('button').find((b) => b.text() === '开始捕获').trigger('click')
    await flushPromises()
    expect(createAuthCapture.mock.calls.at(-1)[1]).not.toHaveProperty('agent')
    wrapper.unmount()
  })

  it('捕获文案随执行设备切换（服务端/所选设备）', async () => {
    listAgents.mockResolvedValueOnce({
      data: {
        results: [{ id: 9, name: '副机', status: 'online', host_info: { device_name: 'WIN-02' } }],
        count: 1,
      },
    })
    const wrapper = await mountView()
    const overlay = await openCaptureDialog(wrapper)
    const hint = overlay.find('.suggest-hint')
    expect(hint.text()).toContain('提交后服务端将打开')
    const item = deviceItem(overlay)
    await item.findComponent({ name: 'ElSelect' }).vm.$emit('update:modelValue', 9)
    await flushPromises()
    expect(hint.text()).toContain('提交后将在所选设备上打开')
    expect(hint.text()).not.toContain('服务端')
    wrapper.unmount()
  })
})

// US-NAV-01 E8：等待态离开页面要关浏览器，但同一捕获只能取消一次
describe('AuthProfileListView 捕获生命周期', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
    getAuthProfiles.mockResolvedValue({ data: { results: [], total: 0 } })
    createAuthCapture.mockResolvedValue({ data: { capture_id: 5 } })
  })

  const startCapture = async () => {
    const wrapper = await mountView()
    await wrapper.findAll('button').find((b) => b.text() === '新建捕获').trigger('click')
    await flushPromises()
    const overlay = wrapper.findAll('.el-overlay-dialog')
      .find((o) => o.attributes('aria-label') === '新建登录态捕获')
    await overlay.find('input[placeholder="如：admin"]').setValue('newauth')
    await overlay.findAll('button').find((b) => b.text() === '开始捕获').trigger('click')
    await flushPromises()
    return wrapper
  }

  it('等待态直接卸载：调用一次 cancel 且只调一次', async () => {
    const wrapper = await startCapture()
    expect(cancelAuthCapture).not.toHaveBeenCalled()
    wrapper.unmount()
    expect(cancelAuthCapture).toHaveBeenCalledTimes(1)
    expect(cancelAuthCapture).toHaveBeenCalledWith(5)
  })

  it('先「取消捕获」关窗再卸载：同一会话只发一次 cancel', async () => {
    const wrapper = await startCapture()
    await wrapper.findAll('button').find((b) => b.text() === '取消捕获').trigger('click')
    await flushPromises()
    expect(cancelAuthCapture).toHaveBeenCalledTimes(1)
    wrapper.unmount()
    expect(cancelAuthCapture).toHaveBeenCalledTimes(1)
  })

  it('列表请求带 AbortController signal，卸载即 abort 在途拉取', async () => {
    let config = null
    getAuthProfiles.mockImplementation((id, params, cfg) => {
      config = cfg
      return new Promise(() => {})
    })
    const wrapper = await mountView()
    expect(config?.signal).toBeInstanceOf(AbortSignal)
    expect(config.signal.aborted).toBe(false)
    wrapper.unmount()
    expect(config.signal.aborted).toBe(true)
  })

  it('卸载后迟到的创建响应：按返回 capture_id 补一次取消', async () => {
    let resolveCreate
    createAuthCapture.mockImplementation(() => new Promise((r) => { resolveCreate = r }))
    const wrapper = await mountView()
    await wrapper.findAll('button').find((b) => b.text() === '新建捕获').trigger('click')
    await flushPromises()
    const overlay = wrapper.findAll('.el-overlay-dialog')
      .find((o) => o.attributes('aria-label') === '新建登录态捕获')
    await overlay.find('input[placeholder="如：admin"]').setValue('newauth')
    await overlay.findAll('button').find((b) => b.text() === '开始捕获').trigger('click')
    await flushPromises()
    expect(cancelAuthCapture).not.toHaveBeenCalled()
    wrapper.unmount()
    expect(cancelAuthCapture).not.toHaveBeenCalled()  // 卸载时没有 id，不能瞎取消
    resolveCreate({ data: { capture_id: 9 } })
    await flushPromises()
    expect(cancelAuthCapture).toHaveBeenCalledTimes(1)
    expect(cancelAuthCapture).toHaveBeenCalledWith(9)
  })

  it('壳已缓存项目 meta 时环境候选直接复用，不再发 meta 请求', async () => {
    useShellStore().setMeta(1, { environments: ['http://shell.example.com'] })
    const wrapper = await mountView()
    expect(getProjectMeta).not.toHaveBeenCalled()
    expect(wrapper.vm.$.setupState.projectEnvironments).toEqual(['http://shell.example.com'])
    wrapper.unmount()
  })
})

describe('AuthProfileListView 刷新登录态（US-AUTH-02 B6）', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
    getAuthProfiles.mockResolvedValue({
      data: {
        results: [
          { id: 1, name: 'admin', host: 'http://x.com', is_default: true,
            last_refreshed_at: '2026-10-01T10:00:00', created_at: '2026-09-30T10:00:00' },
        ],
        total: 1, page: 1, page_size: 10,
      },
    })
  })

  it('点「刷新」→ replay 重放轮询至成功并刷新列表', async () => {
    refreshAuthProfile.mockResolvedValue({ data: { mode: 'replay', extraction_id: 21 } })
    getAuthExtractionStatus.mockResolvedValue({ data: { status: 'success' } })
    const wrapper = await mountView()
    const callsBefore = getAuthProfiles.mock.calls.length
    vi.useFakeTimers()  // 点击会创建轮询 setInterval，须先接管时钟
    try {
      await wrapper.findAll('.el-table__row')[0]
        .findAll('button').find((b) => b.text() === '刷新').trigger('click')
      await vi.advanceTimersByTimeAsync(0)  // 走通 refreshAuthProfile 微任务链
      expect(refreshAuthProfile).toHaveBeenCalledWith(1)
      expect(wrapper.text()).toContain('一键重放刷新进行中')
      await vi.advanceTimersByTimeAsync(2100)
      expect(getAuthExtractionStatus).toHaveBeenCalledWith(21)
      expect(wrapper.text()).toContain('登录态已刷新')
      expect(getAuthProfiles.mock.calls.length).toBeGreaterThan(callsBefore)
    } finally {
      vi.useRealTimers()
      wrapper.unmount()
    }
  })

  it('无来源会话 → manual 引导（可跳「重新捕获」）', async () => {
    refreshAuthProfile.mockResolvedValue({
      data: { mode: 'manual' }, message: '该登录态无来源会话，请经半自动捕获手工刷新',
    })
    const wrapper = await mountView()
    await wrapper.findAll('.el-table__row')[0]
      .findAll('button').find((b) => b.text() === '刷新').trigger('click')
    await flushPromises()
    expect(refreshAuthProfile).toHaveBeenCalledWith(1)
    expect(wrapper.text()).toContain('该登录态无来源会话')
    expect(wrapper.text()).toContain('前往重新捕获')
    wrapper.unmount()
  })
})
