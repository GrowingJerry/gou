import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { enableAutoUnmount, flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import ElementPlus, { ElMessage, ElMessageBox } from 'element-plus'

import BatchPickDialog from '@/components/ui-auto/BatchPickDialog.vue'
import {
  cancelBatchPick, confirmBatchPick, createBatchPick, getBatchPick, resumeBatchPick,
} from '@/api/uiAuto'
import { useUserStore } from '@/stores/user'

// US-SUITE-03：API 层整体替身，不触网
vi.mock('@/api/uiAuto', () => ({
  createBatchPick: vi.fn(),
  getBatchPick: vi.fn(),
  confirmBatchPick: vi.fn(),
  resumeBatchPick: vi.fn(),
  cancelBatchPick: vi.fn(),
}))

enableAutoUnmount(afterEach)

// 任务条通知事件（同标签页）：用例内登记，用例结束统一解绑
const changeListeners = []
const trackChangeEvents = () => {
  const spy = vi.fn()
  window.addEventListener('nav:batchpick-change', spy)
  changeListeners.push(spy)
  return spy
}

afterEach(() => {
  vi.useRealTimers()
  changeListeners.splice(0).forEach((fn) => window.removeEventListener('nav:batchpick-change', fn))
})

// US-NAV-01 BR-7：任务条键按 userId 隔离，先备好登录用户
beforeEach(() => {
  setActivePinia(createPinia())
  useUserStore().user = { id: 7 }
  sessionStorage.clear()
})

const HOST = 'https://dev.example.com'

// 勾选项契约：{run_id, case_id, action, target, element_id?}
const ITEMS = [
  { run_id: 301, case_id: 11, action: 'click', target: '#submit',
    auth_profile_id: 3, auth_profile_name: 'admin' },
  { run_id: 302, case_id: 12, action: 'input', target: '#username', element_id: 44,
    auth_profile_id: null, auth_profile_name: '无登录态' },
]

const runningTask = (overrides = {}) => ({
  id: 55, status: 'running', total: 2, picked: 0, batches: [], items: [],
  ...overrides,
})

const RUNNING_WITH_BATCHES = runningTask({
  picked: 1,
  batches: [
    { key: 3, label: 'admin', total: 1, picked: 1, pending: 0 },
    { key: 0, label: '无登录态', total: 1, picked: 0, pending: 1 },
  ],
  items: [
    {
      id: 1, batch_key: 3, case_name: '登录冒烟', element_name: '登录按钮', status: 'picked',
      picked: { method: 'css', value: '#login', page_url: 'https://dev.example.com/login' },
    },
    { id: 2, batch_key: 0, case_name: '下单冒烟', element_name: '提交按钮', status: 'waiting' },
  ],
})

const COMPLETED_TASK = runningTask({
  status: 'completed',
  picked: 1,
  batches: [{ key: 3, label: 'admin', total: 2, picked: 1, pending: 0 }],
  items: [
    {
      id: 1, batch_key: 3, case_name: '登录冒烟', element_name: '登录按钮', status: 'picked',
      picked: { method: 'css', value: '#login', page_url: 'https://dev.example.com/login' },
    },
    {
      id: 2, batch_key: 3, case_name: '下单冒烟', element_name: '提交按钮',
      status: 'timeout', error: '点选超时',
    },
  ],
})

const mountDialog = async (props = {}) => {
  const wrapper = mount(BatchPickDialog, {
    props: {
      modelValue: true,
      suiteRunId: 9,
      items: structuredClone(ITEMS),
      host: HOST,
      ...props,
    },
    global: { plugins: [ElementPlus] },
  })
  await flushPromises()
  return wrapper
}

const findBtn = (wrapper, text) => wrapper.findAll('button').find((b) => b.text().includes(text))
const urlInputs = (wrapper) => wrapper.findAll('.pick-row .row-url input')

// 开始拾取（轮询窗口内保持 fake timers，避免 VTU stale-event guard 拦截后续点击）
const startPick = async (wrapper) => {
  await findBtn(wrapper, '开始拾取').trigger('click')
  await flushPromises()
}

describe('BatchPickDialog 确认清单', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    createBatchPick.mockResolvedValue({ data: runningTask() })
    getBatchPick.mockResolvedValue({ data: runningTask() })
    confirmBatchPick.mockResolvedValue({
      data: { updated_elements: 3, bound_steps: 5, unbound_steps: 2, skipped: 4 },
    })
    resumeBatchPick.mockResolvedValue({ data: {} })
    cancelBatchPick.mockResolvedValue({ data: {} })
  })

  it('渲染勾选条数与自动分批口径，每项入口地址默认取测试集环境', async () => {
    const wrapper = await mountDialog()
    expect(wrapper.find('.el-overlay-dialog').attributes('aria-label')).toBe('批量拾取定位')
    expect(wrapper.text()).toContain('已勾选 2 条失败步骤')
    expect(wrapper.text()).toContain('按登录态自动分批')

    const rows = wrapper.findAll('.pick-row')
    expect(rows.length).toBe(2)
    expect(rows[0].text()).toContain('#submit')
    expect(rows[0].text()).toContain('用例 #11')
    expect(rows[1].find('.row-action').text()).toBe('输入')

    const inputs = urlInputs(wrapper)
    expect(inputs.map((i) => i.element.value)).toEqual([HOST, HOST])
  })

  it('确认清单按登录态分组展示（AC6：不同登录态分组提示）', async () => {
    const wrapper = await mountDialog()
    const groups = wrapper.findAll('.auth-group')
    expect(groups.length).toBe(2)
    expect(groups[0].find('.auth-group-name').text()).toBe('admin')
    expect(groups[0].findAll('.pick-row').length).toBe(1)
    expect(groups[1].find('.auth-group-name').text()).toBe('无登录态')
    expect(groups[1].findAll('.pick-row').length).toBe(1)
  })

  it('空入口地址：行标红提示且不发起任务', async () => {
    const warnSpy = vi.spyOn(ElMessage, 'warning').mockImplementation(() => {})
    const wrapper = await mountDialog()

    await urlInputs(wrapper)[1].setValue('')
    await flushPromises()
    expect(wrapper.findAll('.pick-row.is-invalid').length).toBe(1)
    expect(wrapper.find('.row-error').text()).toBe('请填写入口地址')

    await startPick(wrapper)
    expect(createBatchPick).not.toHaveBeenCalled()
    expect(warnSpy).toHaveBeenCalledWith('有 1 条步骤未填写入口地址')
    warnSpy.mockRestore()
  })

  it('开始拾取：按 items 契约提交，逐项带改写后的入口地址', async () => {
    const wrapper = await mountDialog()

    await urlInputs(wrapper)[1].setValue('https://test.example.com/login')
    await startPick(wrapper)

    expect(createBatchPick).toHaveBeenCalledWith(9, {
      items: [
        {
          run_id: 301, case_id: 11, action: 'click', target: '#submit', url: HOST,
        },
        {
          run_id: 302, case_id: 12, action: 'input', target: '#username',
          url: 'https://test.example.com/login', element_id: 44,
        },
      ],
    })
    expect(wrapper.find('.running-panel').exists()).toBe(true)
    expect(wrapper.text()).toContain('已拾取 0 / 共 2 项')
  })

  it('创建响应晚于卸载：按返回 taskId 补发取消一次且不再轮询', async () => {
    let resolveCreate
    createBatchPick.mockImplementationOnce(() => new Promise((r) => { resolveCreate = r }))
    const wrapper = await mountDialog({ projectId: 1, suiteId: 5 })

    vi.useFakeTimers()
    try {
      await startPick(wrapper)
      expect(createBatchPick).toHaveBeenCalledTimes(1)
      wrapper.unmount()
      await flushPromises()
      // 卸载时 taskId 仍为空：本地无从取消，收口只能等响应里的 id
      expect(cancelBatchPick).not.toHaveBeenCalled()

      resolveCreate({ data: runningTask() })
      await flushPromises()
      expect(cancelBatchPick).toHaveBeenCalledTimes(1)
      expect(cancelBatchPick).toHaveBeenCalledWith(55)
      expect(sessionStorage.getItem('nav_batchpick:7')).toBeNull()  // 不再写任务条快照
      // 不再起 2s 轮询：等过一个轮询周期也不应打出状态请求
      await vi.advanceTimersByTimeAsync(2100)
      await flushPromises()
      expect(getBatchPick).not.toHaveBeenCalled()
    } finally {
      vi.useRealTimers()
    }
  })
})

describe('BatchPickDialog 执行中', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    createBatchPick.mockResolvedValue({ data: runningTask({ status: 'queued' }) })
    getBatchPick.mockResolvedValue({ data: runningTask() })
    confirmBatchPick.mockResolvedValue({
      data: { updated_elements: 3, bound_steps: 5, unbound_steps: 2, skipped: 4 },
    })
    resumeBatchPick.mockResolvedValue({ data: {} })
    cancelBatchPick.mockResolvedValue({ data: {} })
  })

  it('2s 轮询：按批展示已拾取/待拾取与每项状态', async () => {
    const wrapper = await mountDialog()
    getBatchPick.mockResolvedValue({ data: RUNNING_WITH_BATCHES })

    vi.useFakeTimers()
    try {
      await startPick(wrapper)
      expect(getBatchPick).not.toHaveBeenCalled()  // 首屏用 create 返回的快照
      await vi.advanceTimersByTimeAsync(2100)
      await flushPromises()

      expect(getBatchPick).toHaveBeenCalledWith(55, { silent: true })
      expect(wrapper.text()).toContain('已拾取 1 / 共 2 项')

      const blocks = wrapper.findAll('.batch-block')
      expect(blocks.length).toBe(2)
      expect(blocks[0].text()).toContain('admin')
      expect(blocks[0].text()).toContain('已拾取 1 / 1，待拾取 0')
      expect(blocks[1].text()).toContain('无登录态')
      expect(blocks[1].text()).toContain('已拾取 0 / 1，待拾取 1')

      const items = wrapper.findAll('.pick-item')
      expect(items.length).toBe(2)
      expect(items[0].text()).toContain('登录冒烟 · 登录按钮')
      expect(items[0].text()).toContain('已拾取')
      expect(items[1].text()).toContain('下单冒烟 · 提交按钮')
      expect(items[1].text()).toContain('等待点选')
    } finally {
      vi.useRealTimers()
    }
  })

  it('US-NAV-01 BR-7：创建成功后按 userId 写入任务条快照（名称 + 查看回跳地址）', async () => {
    const wrapper = await mountDialog({ projectId: 1, suiteId: 5 })

    vi.useFakeTimers()
    try {
      await startPick(wrapper)
      expect(JSON.parse(sessionStorage.getItem('nav_batchpick:7'))).toEqual({
        taskId: 55,
        name: '批量拾取 2 项',
        path: '/ui-auto/projects/1/suites/5/runs/9',
      })
    } finally {
      vi.useRealTimers()
    }
  })

  it('US-NAV-01 BR-7：创建成功后 dispatch nav:batchpick-change，任务条无需重挂载', async () => {
    const changed = trackChangeEvents()
    const wrapper = await mountDialog({ projectId: 1, suiteId: 5 })

    vi.useFakeTimers()
    try {
      await startPick(wrapper)
      expect(changed).toHaveBeenCalledTimes(1)
      expect(JSON.parse(sessionStorage.getItem('nav_batchpick:7')).taskId).toBe(55)
    } finally {
      vi.useRealTimers()
    }
  })

  it('US-NAV-01 BR-7：取不到 userId 时不写存储键', async () => {
    useUserStore().user = null
    const wrapper = await mountDialog({ projectId: 1, suiteId: 5 })

    vi.useFakeTimers()
    try {
      await startPick(wrapper)
      expect(sessionStorage.getItem('nav_batchpick:7')).toBeNull()
      expect(sessionStorage.length).toBe(0)
    } finally {
      vi.useRealTimers()
    }
  })

  it('US-NAV-01 BR-7：轮询到终态只通知任务条，不删键（终态摘要与清键归任务条）', async () => {
    const changed = trackChangeEvents()
    const wrapper = await mountDialog({ projectId: 1, suiteId: 5 })
    getBatchPick.mockResolvedValue({ data: COMPLETED_TASK })

    vi.useFakeTimers()
    try {
      await startPick(wrapper)
      const afterCreate = changed.mock.calls.length
      expect(sessionStorage.getItem('nav_batchpick:7')).toBeTruthy()

      await vi.advanceTimersByTimeAsync(2100)
      await flushPromises()
      expect(changed.mock.calls.length).toBe(afterCreate + 1)
      // 键留给任务条展示终态摘要，弹窗不得抢先删除
      expect(JSON.parse(sessionStorage.getItem('nav_batchpick:7')).taskId).toBe(55)
      expect(wrapper.find('.result-panel').exists()).toBe(true)
    } finally {
      vi.useRealTimers()
    }
  })

  it('Agent 断线 paused：提示暂停并可续跑，续跑后继续轮询到终态', async () => {
    const wrapper = await mountDialog()
    getBatchPick.mockResolvedValue({ data: runningTask({ status: 'paused', error: 'agent 断线' }) })

    vi.useFakeTimers()
    try {
      await startPick(wrapper)
      await vi.advanceTimersByTimeAsync(2100)
      await flushPromises()

      const paused = wrapper.find('.paused-alert')
      expect(paused.exists()).toBe(true)
      expect(paused.text()).toContain('Agent 断线已暂停')
      expect(findBtn(wrapper, '续跑')).toBeTruthy()

      getBatchPick.mockResolvedValue({ data: COMPLETED_TASK })
      await findBtn(wrapper, '续跑').trigger('click')
      await flushPromises()

      expect(resumeBatchPick).toHaveBeenCalledWith(55)
      expect(wrapper.find('.result-panel').exists()).toBe(true)
      expect(wrapper.text()).toContain('已拾取 1 项')
    } finally {
      vi.useRealTimers()
    }
  })

  it('US-NAV-01 BR-7：取消任务只通知任务条，不删键（清键归任务条）', async () => {
    const confirmSpy = vi.spyOn(ElMessageBox, 'confirm').mockResolvedValue('confirm')
    const changed = trackChangeEvents()
    const wrapper = await mountDialog()
    getBatchPick.mockResolvedValue({ data: runningTask({ status: 'cancelled' }) })

    vi.useFakeTimers()
    try {
      await startPick(wrapper)
      const beforeCancel = changed.mock.calls.length
      await findBtn(wrapper, '取消任务').trigger('click')
      await flushPromises()

      expect(confirmSpy).toHaveBeenCalledWith(
        expect.stringContaining('取消后已拾取的结果仍可确认回填'),
        '取消批量拾取',
        expect.objectContaining({ confirmButtonText: '取消任务' }),
      )
      expect(cancelBatchPick).toHaveBeenCalledWith(55)
      expect(wrapper.text()).toContain('任务已取消')
      // 取消后键保留：任务条据此展示已取消摘要，再自行清理
      expect(JSON.parse(sessionStorage.getItem('nav_batchpick:7')).taskId).toBe(55)
      expect(changed.mock.calls.length).toBe(beforeCancel + 1)
      expect(wrapper.emitted('update:modelValue')).toBeUndefined()
    } finally {
      vi.useRealTimers()
    }
    confirmSpy.mockRestore()
  })

  it('进行中关闭：二次确认后只隐藏（不取消任务）', async () => {
    const confirmSpy = vi.spyOn(ElMessageBox, 'confirm').mockResolvedValue('confirm')
    const wrapper = await mountDialog()

    vi.useFakeTimers()
    try {
      await startPick(wrapper)
      await findBtn(wrapper, '关闭').trigger('click')
      await flushPromises()
    } finally {
      vi.useRealTimers()
    }

    expect(confirmSpy).toHaveBeenCalledWith(
      expect.stringContaining('任务仍在进行'),
      '关闭批量拾取',
      expect.objectContaining({ confirmButtonText: '关闭' }),
    )
    expect(cancelBatchPick).not.toHaveBeenCalled()
    expect(wrapper.emitted('update:modelValue')[0][0]).toBe(false)
    confirmSpy.mockRestore()
  })
})

describe('BatchPickDialog 结果确认', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    createBatchPick.mockResolvedValue({ data: COMPLETED_TASK })
    getBatchPick.mockResolvedValue({ data: COMPLETED_TASK })
    confirmBatchPick.mockResolvedValue({
      data: { updated_elements: 3, bound_steps: 5, unbound_steps: 2, skipped: 4 },
    })
    resumeBatchPick.mockResolvedValue({ data: {} })
    cancelBatchPick.mockResolvedValue({ data: {} })
  })

  it('终态直接进结果确认：列出定位与页面地址，并提示未拾取步骤', async () => {
    const wrapper = await mountDialog()

    vi.useFakeTimers()
    try {
      await startPick(wrapper)
      await flushPromises()
    } finally {
      vi.useRealTimers()
    }

    expect(wrapper.find('.result-panel').exists()).toBe(true)
    expect(wrapper.text()).toContain('已拾取 1 项')
    expect(wrapper.text()).toContain('css=#login')
    expect(wrapper.text()).toContain('https://dev.example.com/login')
    expect(wrapper.text()).toContain('还有 1 条步骤未拾取（失败/超时/跳过），确认回填后仍保留原定位')
  })

  it('确认回填：展示摘要、emit done，点「完成」关闭', async () => {
    const wrapper = await mountDialog()

    vi.useFakeTimers()
    try {
      await startPick(wrapper)
      await findBtn(wrapper, '确认回填').trigger('click')
      await flushPromises()

      expect(confirmBatchPick).toHaveBeenCalledWith(55)
      const summary = { updated_elements: 3, bound_steps: 5, unbound_steps: 2, skipped: 4 }
      expect(wrapper.findAll('.el-descriptions__content').map((c) => c.text()))
        .toEqual(['3', '5', '2', '4'])
      expect(wrapper.emitted('done')).toHaveLength(1)
      expect(wrapper.emitted('done')[0][0]).toEqual(summary)

      await findBtn(wrapper, '完成').trigger('click')
      await flushPromises()
      expect(wrapper.emitted('update:modelValue')[0][0]).toBe(false)
    } finally {
      vi.useRealTimers()
    }
  })
})
