import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { createRouter, createWebHistory } from 'vue-router'
import ElementPlus, { ElMessage } from 'element-plus'

const apiMock = vi.hoisted(() => ({ getBatchPick: vi.fn(), cancelBatchPick: vi.fn() }))
vi.mock('@/api/uiAuto', () => apiMock)

import BatchPickBar from '../BatchPickBar.vue'
import { useUserStore } from '@/stores/user'

const USER_ID = 5
const STORAGE_KEY = `nav_batchpick:${USER_ID}`

const memoryStorage = () => {
  let store = {}
  return {
    getItem: (key) => (key in store ? store[key] : null),
    setItem: (key, value) => { store[key] = String(value) },
    removeItem: (key) => { delete store[key] },
    key: (index) => Object.keys(store)[index] ?? null,
    get length() { return Object.keys(store).length },
    clear: () => { store = {} },
  }
}

const seed = (payload = {}) => {
  sessionStorage.setItem(STORAGE_KEY, JSON.stringify({
    taskId: 33,
    name: '批量拾取测试',
    path: '/ui-auto/projects/7/suites/3/runs/55',
    ...payload,
  }))
}

const storedTaskId = () => {
  const raw = sessionStorage.getItem(STORAGE_KEY)
  return raw ? JSON.parse(raw).taskId : null
}

const makeRouter = () => createRouter({
  history: createWebHistory(),
  routes: [
    {
      path: '/ui-auto/projects/:projectId/suites/:suiteId/runs/:suiteRunId',
      name: 'UiAutoSuiteReport',
      component: { template: '<div class="suite-report-stub">run</div>' },
    },
    { path: '/:pathMatch(.*)*', component: { template: '<div>fallback</div>' } },
  ],
})

const mounted = []

const mountBar = async () => {
  const router = makeRouter()
  await router.push('/ui-auto/projects/7/overview')
  const wrapper = mount(BatchPickBar, {
    attachTo: document.body,
    global: { plugins: [router, ElementPlus] },
  })
  mounted.push(wrapper)
  await flushPromises()
  return { router, wrapper }
}

describe('BatchPickBar 任务条', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.stubGlobal('sessionStorage', memoryStorage())
    document.body.innerHTML = ''
    useUserStore().user = { id: USER_ID, username: 'testuser' }
    apiMock.getBatchPick.mockReset()
    apiMock.cancelBatchPick.mockReset()
  })

  afterEach(() => {
    mounted.splice(0).forEach((wrapper) => wrapper.unmount())
    vi.useRealTimers()
  })

  it('按 sessionStorage 恢复任务并以 2s 轮询进度', async () => {
    vi.useFakeTimers()
    seed()
    apiMock.getBatchPick.mockResolvedValue({
      data: { id: 33, status: 'running', total: 5, picked: 2, failed: 0 },
    })
    const { wrapper } = await mountBar()

    expect(apiMock.getBatchPick).toHaveBeenCalledWith(33, { silent: true })
    expect(wrapper.find('.batch-pick-bar').exists()).toBe(true)
    expect(wrapper.find('.bar-title').text()).toBe('批量拾取测试')
    expect(wrapper.find('.bar-progress').text()).toBe('已拾取 2 / 共 5 项')

    vi.advanceTimersByTime(2000)
    await flushPromises()
    expect(apiMock.getBatchPick).toHaveBeenCalledTimes(2)
  })

  it('终态显示结果摘要，3s 后消隐并清键', async () => {
    vi.useFakeTimers()
    seed()
    apiMock.getBatchPick.mockResolvedValue({
      data: { id: 33, status: 'partial', total: 5, picked: 4, failed: 1 },
    })
    const { wrapper } = await mountBar()

    expect(wrapper.find('.bar-progress').text()).toBe('已拾取 4 / 共 5 项，失败 1 项')
    expect(sessionStorage.getItem(STORAGE_KEY)).toBeTruthy()

    vi.advanceTimersByTime(3000)
    await flushPromises()
    expect(wrapper.find('.batch-pick-bar').exists()).toBe(false)
    expect(sessionStorage.getItem(STORAGE_KEY)).toBeNull()
  })

  it('任务不存在：清键 + 一次性提示', async () => {
    vi.useFakeTimers()
    seed()
    const infoSpy = vi.spyOn(ElMessage, 'info')
    apiMock.getBatchPick.mockRejectedValue({ response: { status: 404 } })
    const { wrapper } = await mountBar()

    expect(wrapper.find('.batch-pick-bar').exists()).toBe(false)
    expect(sessionStorage.getItem(STORAGE_KEY)).toBeNull()
    expect(infoSpy).toHaveBeenCalledTimes(1)

    vi.advanceTimersByTime(10000)
    await flushPromises()
    expect(infoSpy).toHaveBeenCalledTimes(1)
  })

  it('取消按钮调用 cancelBatchPick，离开组件不取消任务', async () => {
    vi.useFakeTimers()
    seed()
    apiMock.getBatchPick.mockResolvedValue({
      data: { id: 33, status: 'running', total: 5, picked: 1, failed: 0 },
    })
    apiMock.cancelBatchPick.mockResolvedValue({
      data: { id: 33, status: 'cancelled', total: 5, picked: 1, failed: 0 },
    })
    const { wrapper } = await mountBar()

    const cancelBtn = wrapper.findAll('.bar-actions button').find((btn) => btn.text().includes('取消'))
    await cancelBtn.trigger('click')
    await flushPromises()
    expect(apiMock.cancelBatchPick).toHaveBeenCalledWith(33)

    const callsBeforeLeave = apiMock.getBatchPick.mock.calls.length
    wrapper.unmount()
    vi.advanceTimersByTime(20000)
    await flushPromises()
    expect(apiMock.getBatchPick).toHaveBeenCalledTimes(callsBeforeLeave)
    expect(apiMock.cancelBatchPick).toHaveBeenCalledTimes(1)
  })

  it('US-NAV-01 BR-7：同标签页 dispatch nav:batchpick-change，不重挂载也能读到新任务并显示', async () => {
    vi.useFakeTimers()
    const { wrapper } = await mountBar()
    expect(wrapper.find('.batch-pick-bar').exists()).toBe(false)

    apiMock.getBatchPick.mockResolvedValue({
      data: { id: 44, status: 'running', total: 3, picked: 1, failed: 0 },
    })
    seed({ taskId: 44, name: '任务 B' })
    window.dispatchEvent(new CustomEvent('nav:batchpick-change'))
    await flushPromises()

    expect(apiMock.getBatchPick).toHaveBeenCalledWith(44, { silent: true })
    expect(wrapper.find('.batch-pick-bar').exists()).toBe(true)
    expect(wrapper.find('.bar-title').text()).toBe('任务 B')
    expect(wrapper.find('.bar-progress').text()).toBe('已拾取 1 / 共 3 项')
  })

  it('US-NAV-01 BR-7：同源其它文档写入（storage 事件）也重读任务', async () => {
    vi.useFakeTimers()
    const { wrapper } = await mountBar()

    apiMock.getBatchPick.mockResolvedValue({
      data: { id: 66, status: 'running', total: 2, picked: 0, failed: 0 },
    })
    seed({ taskId: 66, name: '跨文档任务' })
    window.dispatchEvent(new StorageEvent('storage', { key: STORAGE_KEY }))
    await flushPromises()

    expect(apiMock.getBatchPick).toHaveBeenCalledWith(66, { silent: true })
    expect(wrapper.find('.bar-title').text()).toBe('跨文档任务')
  })

  it('US-NAV-01 BR-7：旧任务淡出期间换成新任务，旧任务不得删新键', async () => {
    vi.useFakeTimers()
    seed()
    apiMock.getBatchPick.mockResolvedValue({
      data: { id: 33, status: 'completed', total: 5, picked: 5, failed: 0 },
    })
    const { wrapper } = await mountBar()
    expect(wrapper.find('.batch-pick-bar').exists()).toBe(true)

    // 淡出计时未结束，键已被新任务覆盖（通知事件还未到达）
    seed({ taskId: 44, name: '任务 B' })
    await vi.advanceTimersByTimeAsync(3000)
    await flushPromises()

    expect(wrapper.find('.batch-pick-bar').exists()).toBe(false)
    expect(JSON.parse(sessionStorage.getItem(STORAGE_KEY)).taskId).toBe(44)
  })

  it('US-NAV-01 BR-7：终态摘要展示约 3s 后才清键，且只清自己的', async () => {
    vi.useFakeTimers()
    seed()
    apiMock.getBatchPick.mockResolvedValue({
      data: { id: 33, status: 'partial', total: 5, picked: 4, failed: 1 },
    })
    const { wrapper } = await mountBar()

    // 终态摘要先展示，未到 3s 不得删键
    await vi.advanceTimersByTimeAsync(2900)
    await flushPromises()
    expect(wrapper.find('.batch-pick-bar').exists()).toBe(true)
    expect(wrapper.find('.bar-progress').text()).toBe('已拾取 4 / 共 5 项，失败 1 项')
    expect(JSON.parse(sessionStorage.getItem(STORAGE_KEY)).taskId).toBe(33)

    await vi.advanceTimersByTimeAsync(200)
    await flushPromises()
    expect(wrapper.find('.batch-pick-bar').exists()).toBe(false)
    expect(sessionStorage.getItem(STORAGE_KEY)).toBeNull()
  })

  it('US-NAV-01 F2(a)：旧任务 A 迟到 404，不得删除新任务 B 的恢复键', async () => {
    vi.useFakeTimers()
    seed()
    apiMock.getBatchPick
      .mockResolvedValueOnce({ data: { id: 33, status: 'running', total: 5, picked: 1, failed: 0 } })
      .mockRejectedValue({ response: { status: 404 } })
    const { wrapper } = await mountBar()
    expect(wrapper.find('.bar-title').text()).toBe('批量拾取测试')

    // 新任务 B 的键已写入，但 nav:batchpick-change 还未处理（组件仍认为当前是 A）
    seed({ taskId: 44, name: '任务 B' })
    await vi.advanceTimersByTimeAsync(2000)
    await flushPromises()

    expect(wrapper.find('.batch-pick-bar').exists()).toBe(false)
    expect(storedTaskId()).toBe(44)
  })

  it('US-NAV-01 F2(b)：A 的取消响应晚到，不得覆盖已切到 B 的任务条', async () => {
    vi.useFakeTimers()
    seed()
    apiMock.getBatchPick.mockResolvedValue({
      data: { id: 33, status: 'running', total: 5, picked: 1, failed: 0 },
    })
    let resolveCancel
    apiMock.cancelBatchPick.mockImplementation(() => new Promise((resolve) => { resolveCancel = resolve }))
    const { wrapper } = await mountBar()

    const cancelBtn = wrapper.findAll('.bar-actions button').find((btn) => btn.text().includes('取消'))
    await cancelBtn.trigger('click')
    expect(apiMock.cancelBatchPick).toHaveBeenCalledWith(33)

    // 取消请求仍在途时任务条已切到 B
    apiMock.getBatchPick.mockResolvedValue({
      data: { id: 44, status: 'running', total: 3, picked: 1, failed: 0 },
    })
    seed({ taskId: 44, name: '任务 B' })
    window.dispatchEvent(new CustomEvent('nav:batchpick-change'))
    await flushPromises()
    expect(wrapper.find('.bar-title').text()).toBe('任务 B')

    resolveCancel({ data: { id: 33, status: 'cancelled', total: 5, picked: 1, failed: 0 } })
    await flushPromises()
    expect(wrapper.find('.bar-progress').text()).toBe('已拾取 1 / 共 3 项')

    // A 的终态也不得触发淡出清键
    await vi.advanceTimersByTimeAsync(3000)
    await flushPromises()
    expect(wrapper.find('.batch-pick-bar').exists()).toBe(true)
    expect(storedTaskId()).toBe(44)
  })

  it('US-NAV-01 F2(c)：卸载后终态响应到达，不再 fade、不再清键、无定时器泄漏', async () => {
    vi.useFakeTimers()
    seed()
    let resolveFetch
    apiMock.getBatchPick.mockImplementation(() => new Promise((resolve) => { resolveFetch = resolve }))
    const { wrapper } = await mountBar()
    expect(wrapper.find('.batch-pick-bar').exists()).toBe(true)

    wrapper.unmount()
    const timersAfterUnmount = vi.getTimerCount()

    resolveFetch({ data: { id: 33, status: 'completed', total: 5, picked: 5, failed: 0 } })
    await flushPromises()
    expect(vi.getTimerCount()).toBe(timersAfterUnmount)

    await vi.advanceTimersByTimeAsync(10000)
    await flushPromises()
    expect(vi.getTimerCount()).toBe(timersAfterUnmount)
    expect(storedTaskId()).toBe(33)
  })
})
