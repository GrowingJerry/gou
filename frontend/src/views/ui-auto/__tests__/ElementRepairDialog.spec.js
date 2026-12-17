import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { enableAutoUnmount, flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import ElementPlus, { ElMessage } from 'element-plus'

import ElementRepairDialog from '@/components/ui-auto/ElementRepairDialog.vue'
import {
  cancelRepick, confirmRepick, getElementCandidates, getElementImpact,
  getRepickStatus, repickElement, updateElementLocator,
} from '@/api/uiAuto'
import { listAgents } from '@/api/agent'
import { useProjectStore } from '@/stores/project'

// US-SUITE-03：一键改库弹窗的后端接口整体替身，不触网
vi.mock('@/api/uiAuto', () => ({
  getElementImpact: vi.fn(),
  getElementCandidates: vi.fn(),
  updateElementLocator: vi.fn(),
  repickElement: vi.fn(),
  getRepickStatus: vi.fn(),
  confirmRepick: vi.fn(),
  cancelRepick: vi.fn(),
}))

vi.mock('@/api/agent', () => ({
  listAgents: vi.fn().mockResolvedValue({ data: { results: [], count: 0 } }),
}))

enableAutoUnmount(afterEach)

const impactPayload = () => ({
  total_cases: 2,
  total_steps: 3,
  cases: [
    {
      case_id: 101,
      case_name: '登录成功',
      steps: [
        { step_id: 1, seq: 1, action: 'click', value: '#login-btn' },
        { step_id: 2, seq: 4, action: 'input', value: '#user' },
      ],
    },
    {
      case_id: 104,
      case_name: '退出登录',
      steps: [{ step_id: 9, seq: 2, action: 'click', value: '#logout' }],
    },
  ],
  script_refs: ['登录成功'],
})

const tracePayload = () => ({
  source: 'trace',
  candidates: [
    {
      method: 'css',
      value: '#login-submit',
      similarity: 0.92,
      stats: { success: 3, fail: 1, manual: 0, samples: 4, rate: 0.9, weight: 1.2 },
    },
    { method: 'xpath', value: "//button[@id='login']", similarity: 0.81, stats: null },
  ],
  reason: '',
  screenshots: { new: 'bmV3', old: 'b2xk' },
})

const mountDialog = async (props = {}) => {
  const wrapper = mount(ElementRepairDialog, {
    props: {
      modelValue: true,
      elementId: 7,
      elementName: '登录按钮',
      runId: 501,
      host: 'https://dev.example.com',
      ...props,
    },
    global: { plugins: [ElementPlus] },
  })
  await flushPromises()
  return wrapper
}

const findBtn = (wrapper, text) =>
  wrapper.findAll('button').find((b) => b.text().includes(text))

describe('ElementRepairDialog（US-SUITE-03 一键改库）', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    setActivePinia(createPinia())
    getElementImpact.mockResolvedValue({ data: impactPayload() })
    getElementCandidates.mockResolvedValue({ data: tracePayload() })
    updateElementLocator.mockResolvedValue({
      message: '元素定位已更新',
      data: { same: false, affected_steps: 3, locators_version: 8 },
    })
    repickElement.mockResolvedValue({ data: { repick_id: 88 } })
    getRepickStatus.mockResolvedValue({ data: { status: 'waiting' } })
    confirmRepick.mockResolvedValue({ message: '元素定位已更新', data: {} })
    cancelRepick.mockResolvedValue({ data: { status: 'cancelled' } })
  })

  afterEach(() => {
    vi.restoreAllMocks()
  })

  it('打开时并联拉取影响面与候选，渲染「共 X 个用例 Y 个步骤」与步骤清单', async () => {
    const wrapper = await mountDialog()

    expect(getElementImpact).toHaveBeenCalledWith(7)
    expect(getElementCandidates).toHaveBeenCalledWith(7, {
      run_id: 501,
      url: 'https://dev.example.com',
    }, { silent: true })
    expect(wrapper.text()).toContain('共 2 个用例 3 个步骤')
    expect(wrapper.text()).toContain('脚本引用：登录成功')

    // 展开第一个用例查看步骤（#seq action value）
    const headers = wrapper.findAll('.el-collapse-item__header')
    expect(headers[0].text()).toContain('登录成功')
    await headers[0].trigger('click')
    await flushPromises()

    const steps = wrapper.findAll('.impact-step').map((n) => n.text())
    expect(steps.length).toBe(3)
    expect(steps[0]).toContain('#1')
    expect(steps[0]).toContain('click')
    expect(steps[0]).toContain('#login-btn')
  })

  it('trace 候选：标「自愈留痕」，展示 method/value/相似度与历史统计，截图两列', async () => {
    const wrapper = await mountDialog()

    expect(wrapper.text()).toContain('自愈留痕')
    const items = wrapper.findAll('.candidate-item')
    expect(items.length).toBe(2)
    expect(items[0].text()).toContain('css')
    expect(items[0].text()).toContain('#login-submit')
    expect(items[0].text()).toContain('92%')
    expect(items[0].text()).toContain('成功 3 · 失败 1')
    // 无 stats 的候选不渲染历史统计
    expect(items[1].text()).not.toContain('成功')

    const imgs = wrapper.findAll('.screenshot-img')
    expect(imgs.length).toBe(2)
    expect(imgs[0].attributes('src')).toBe('data:image/png;base64,bmV3')
    expect(imgs[1].attributes('src')).toBe('data:image/png;base64,b2xk')
  })

  it('无候选：显示「未找到候选定位」与降级原因，只留手动拾取且确认改库禁用', async () => {
    getElementCandidates.mockResolvedValue({
      data: {
        source: 'none',
        candidates: [],
        reason: 'no_url',
        screenshots: { new: null, old: null },
      },
    })
    const wrapper = await mountDialog()

    expect(wrapper.text()).toContain('未找到候选定位')
    expect(wrapper.text()).toContain('缺少目标环境地址，无法实时计算')
    expect(wrapper.text()).not.toContain('自愈留痕')
    expect(wrapper.find('.screenshot-compare').exists()).toBe(false)
    expect(findBtn(wrapper, '手动拾取')).toBeTruthy()
    expect(findBtn(wrapper, '确认改库').attributes('disabled')).toBeDefined()
  })

  it('0 引用：显示「该元素无引用步骤」，仍允许手动拾取', async () => {
    getElementImpact.mockResolvedValue({
      data: { total_cases: 0, total_steps: 0, cases: [], script_refs: [] },
    })
    const wrapper = await mountDialog()

    expect(wrapper.text()).toContain('共 0 个用例 0 个步骤')
    expect(wrapper.text()).toContain('该元素无引用步骤')
    expect(findBtn(wrapper, '手动拾取')).toBeTruthy()
  })

  it('选中候选确认改库：payload 带 expected_version/run_id，成功提示 + emit applied + 关闭', async () => {
    const okSpy = vi.spyOn(ElMessage, 'success').mockImplementation(() => {})
    getElementCandidates.mockResolvedValue({
      data: {
        ...tracePayload(),
        locators_version: 7,
        element: { id: 7, method: 'css', value: '#login-btn', locators_version: 7 },
      },
    })
    const wrapper = await mountDialog()

    await wrapper.findAll('.candidate-item')[0].trigger('click')
    await findBtn(wrapper, '确认改库').trigger('click')
    await flushPromises()

    expect(updateElementLocator).toHaveBeenCalledWith(7, {
      method: 'css',
      value: '#login-submit',
      elem_index: 0,
      expected_version: 7,
      run_id: 501,
    })
    expect(okSpy).toHaveBeenCalled()
    expect(wrapper.emitted('applied')[0][0]).toEqual({
      same: false,
      affected_steps: 3,
      locators_version: 8,
    })
    expect(wrapper.emitted('update:modelValue')[0][0]).toBe(false)
  })

  it('409 冲突：提示「元素已被他人修改，请重新确认」并用回传快照刷新当前展示', async () => {
    const okSpy = vi.spyOn(ElMessage, 'success').mockImplementation(() => {})
    getElementCandidates.mockResolvedValue({
      data: {
        ...tracePayload(),
        element: { id: 7, method: 'css', value: '#login-btn', locators_version: 7 },
      },
    })
    updateElementLocator.mockRejectedValueOnce(Object.assign(new Error('冲突'), {
      __handled: true,
      response: {
        status: 409,
        data: {
          code: 409,
          message: '元素定位已被其他操作更新，请刷新后重试',
          data: {
            reason: 'locator_version_conflict',
            element: { id: 7, name: '登录按钮', method: 'id', value: 'login-v2', locators_version: 9 },
          },
        },
      },
    }))
    const wrapper = await mountDialog()

    expect(wrapper.text()).toContain('css=#login-btn')
    await wrapper.findAll('.candidate-item')[0].trigger('click')
    await findBtn(wrapper, '确认改库').trigger('click')
    await flushPromises()

    expect(wrapper.text()).toContain('元素已被他人修改，请重新确认')
    // 用 409 回传的最新快照刷新当前主定位与版本
    expect(wrapper.text()).toContain('id=login-v2')
    expect(wrapper.text()).toContain('v9')
    expect(wrapper.emitted('applied')).toBeUndefined()
    expect(okSpy).not.toHaveBeenCalled()
  })

  it('409 定位重复：展示冲突元素、不涨版本，只有明确点击才请求合并', async () => {
    getElementCandidates.mockResolvedValue({
      data: {
        ...tracePayload(),
        element: { id: 7, method: 'css', value: '#login-btn', locators_version: 7 },
      },
    })
    updateElementLocator.mockRejectedValueOnce(Object.assign(new Error('定位重复'), {
      __handled: true,
      response: {
        status: 409,
        data: {
          code: 409,
          message: '该定位已存在对应元素',
          data: {
            reason: 'locator_conflict',
            conflict_element: { id: 8, name: '既有登录按钮', method: 'css', value: '#login-submit' },
          },
        },
      },
    }))
    const wrapper = await mountDialog()

    await wrapper.findAll('.candidate-item')[0].trigger('click')
    await findBtn(wrapper, '确认改库').trigger('click')
    await flushPromises()

    expect(wrapper.text()).toContain('既有登录按钮')
    expect(wrapper.text()).toContain('css=#login-submit')
    expect(wrapper.text()).toContain('v7')
    expect(wrapper.emitted('applied')).toBeUndefined()
    expect(wrapper.emitted('merge-requested')).toBeUndefined()
    expect(wrapper.emitted('update:modelValue')).toBeUndefined()

    await findBtn(wrapper, '明确合并').trigger('click')
    expect(wrapper.emitted('merge-requested')[0][0]).toEqual({
      source: { id: 7, name: '登录按钮' },
      target: { id: 8, name: '既有登录按钮', method: 'css', value: '#login-submit' },
    })
  })

  // 手动拾取「执行设备」选择（默认服务器本地，仅在线 Agent 可选）
  const findRepickOverlay = (wrapper) =>
    wrapper.findAll('.el-overlay-dialog').find((o) => o.attributes('aria-label') === '手动拾取定位')
  const deviceItem = (overlay) =>
    overlay.findAll('.el-form-item').find((f) => f.text().includes('执行设备'))

  it('手动拾取：选择在线 Agent 后发起 payload 带 agent', async () => {
    useProjectStore().setLastProject(1)
    listAgents.mockResolvedValueOnce({
      data: {
        results: [
          { id: 9, name: '副机', status: 'online', host_info: { device_name: 'WIN-02' } },
          { id: 10, name: '离线机', status: 'offline', host_info: {} },
        ],
        count: 2,
      },
    })
    const wrapper = await mountDialog()
    await findBtn(wrapper, '手动拾取').trigger('click')
    await flushPromises()
    expect(repickElement).not.toHaveBeenCalled()  // 选择态未发起
    expect(listAgents).toHaveBeenCalledWith(1, { page_size: 100 }, { silent: true })
    const overlay = findRepickOverlay(wrapper)
    const item = deviceItem(overlay)
    expect(item.text()).toContain('默认使用服务器本地浏览器')
    await item.findComponent({ name: 'ElSelect' }).vm.$emit('update:modelValue', 9)
    await flushPromises()
    expect(item.text()).toContain('浏览器将在所选设备上打开')
    await overlay.findAll('.el-dialog__footer button').find((b) => b.text() === '开始拾取').trigger('click')
    await flushPromises()
    expect(repickElement).toHaveBeenCalledWith(7, { url: 'https://dev.example.com', agent: 9 })
  })

  it('手动拾取：不选设备时 payload 不带 agent（服务器本地）', async () => {
    useProjectStore().setLastProject(1)
    const wrapper = await mountDialog()
    await findBtn(wrapper, '手动拾取').trigger('click')
    await flushPromises()
    const overlay = findRepickOverlay(wrapper)
    const item = deviceItem(overlay)
    expect(item.text()).toContain('暂无在线 Agent，将使用服务器本地浏览器')
    expect(item.findComponent({ name: 'ElSelect' }).props('disabled')).toBe(true)
    await overlay.findAll('.el-dialog__footer button').find((b) => b.text() === '开始拾取').trigger('click')
    await flushPromises()
    expect(repickElement).toHaveBeenCalledWith(7, { url: 'https://dev.example.com' })
    expect(repickElement.mock.calls.at(-1)[1]).not.toHaveProperty('agent')
  })

  it('手动拾取创建响应晚于卸载：按返回 repick_id 补发 cancelRepick 一次，不再轮询', async () => {
    useProjectStore().setLastProject(1)
    let resolveRepick
    repickElement.mockImplementationOnce(() => new Promise((r) => { resolveRepick = r }))
    const wrapper = await mountDialog()
    await findBtn(wrapper, '手动拾取').trigger('click')
    await flushPromises()
    const overlay = findRepickOverlay(wrapper)
    await overlay.findAll('.el-dialog__footer button').find((b) => b.text() === '开始拾取').trigger('click')
    await flushPromises()
    expect(repickElement).toHaveBeenCalledWith(7, { url: 'https://dev.example.com' })
    expect(cancelRepick).not.toHaveBeenCalled()

    wrapper.unmount()
    await flushPromises()
    expect(cancelRepick).not.toHaveBeenCalled()

    resolveRepick({ data: { repick_id: 88 } })
    await flushPromises()
    expect(cancelRepick).toHaveBeenCalledTimes(1)
    expect(cancelRepick).toHaveBeenCalledWith(88)
    // 未进入 waiting 即未起 2s 轮询：等过一个轮询周期也不应打出状态请求
    await new Promise((r) => setTimeout(r, 2100))
    expect(getRepickStatus).not.toHaveBeenCalled()
  })
})
