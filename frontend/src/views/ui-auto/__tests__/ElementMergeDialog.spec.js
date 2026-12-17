import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { enableAutoUnmount, flushPromises, mount } from '@vue/test-utils'
import ElementPlus, { ElMessage } from 'element-plus'

import ElementMergeDialog from '@/components/ui-auto/ElementMergeDialog.vue'
import { getElementMergeOperation, getElements, getMergePreview, mergeElements } from '@/api/uiAuto'

// US-ELEM-02：合并弹窗接口整体替身，不触网
vi.mock('@/api/uiAuto', () => ({
  getElements: vi.fn(),
  getMergePreview: vi.fn(),
  mergeElements: vi.fn(),
  getElementMergeOperation: vi.fn(),
}))

enableAutoUnmount(afterEach)

const SOURCE = {
  id: 1, name: '登录按钮', page: '登录页', method: 'xpath', value: "//button[@id='login']",
  source: 'record', source_display: '录制', auto_created: true,
}
const TARGET = {
  id: 2, name: '登录按钮v2', page: '登录页', method: 'css selector', value: '#login',
  source: 'manual', source_display: '手动', auto_created: false,
}

const previewPayload = (over = {}) => ({
  source: SOURCE,
  target: TARGET,
  impact: {
    total_cases: 2,
    total_steps: 3,
    cases: [
      {
        case_id: 11,
        case_name: '登录成功',
        steps: [
          { step_id: 1, seq: 1, action: 'click', value: '#login' },
          { step_id: 2, seq: 4, action: 'input', value: '#user' },
        ],
      },
      {
        case_id: 12,
        case_name: '退出登录',
        steps: [{ step_id: 9, seq: 2, action: 'click', value: '#logout' }],
      },
    ],
    script_refs: [],
  },
  unbound_steps: 2,
  source_version: 0,
  target_version: 0,
  blocked: false,
  block_reason: '',
  ...over,
})

const mountDialog = async (props = {}) => {
  const wrapper = mount(ElementMergeDialog, {
    props: { visible: true, projectId: 1, source: SOURCE, target: null, ...props },
    global: { plugins: [ElementPlus] },
  })
  await flushPromises()
  return wrapper
}

const findBtn = (wrapper, text) => wrapper.findAll('button').find((b) => b.text().includes(text))
const selectTarget = async (wrapper, id) => {
  await wrapper.findComponent({ name: 'ElSelect' }).vm.$emit('update:modelValue', id)
  await flushPromises()
}

describe('ElementMergeDialog（US-ELEM-02 手动合并）', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    getElements.mockResolvedValue({ data: { results: [SOURCE, TARGET], total: 2 } })
    getMergePreview.mockResolvedValue({ data: previewPayload() })
    mergeElements.mockResolvedValue({
      data: { status: 'succeeded', result: { rebound_steps: 3, target_id: 2, log_id: 9 } },
    })
  })

  afterEach(() => {
    vi.restoreAllMocks()
    vi.useRealTimers()
  })

  it('打开时拉目标候选（排除源元素），远端搜索按 keyword 请求', async () => {
    const wrapper = await mountDialog()

    expect(getElements).toHaveBeenCalledWith(1, { page: 1, page_size: 20, keyword: undefined })
    expect(wrapper.text()).toContain('登录按钮')
    // 源=源：不请求预览且确认禁用
    await selectTarget(wrapper, SOURCE.id)
    expect(getMergePreview).not.toHaveBeenCalled()
    expect(findBtn(wrapper, '确认合并').attributes('disabled')).toBeDefined()

    // 远端搜索：关键词透传后端
    await wrapper.findComponent({ name: 'ElSelect' }).vm.$props.remoteMethod('登录')
    await flushPromises()
    expect(getElements).toHaveBeenLastCalledWith(1, expect.objectContaining({ keyword: '登录' }))
    expect(getElements).toHaveBeenCalledTimes(2)
  })

  it('目标候选下拉排除源元素：只列出其他元素', async () => {
    const wrapper = await mountDialog()
    await wrapper.find('.target-select').trigger('click')
    await flushPromises()

    const labels = [...document.querySelectorAll('.el-select-dropdown__item')]
      .map((n) => n.textContent.trim())
    expect(labels).toContain('登录按钮v2 · 登录页')
    expect(labels).not.toContain('登录按钮 · 登录页')
  })

  it('选中目标后拉预览：展示「X 用例 Y 步骤」、可展开步骤与未绑定步骤数', async () => {
    const wrapper = await mountDialog()
    await selectTarget(wrapper, TARGET.id)

    expect(getMergePreview).toHaveBeenCalledWith(1, 2)
    expect(wrapper.text()).toContain('共 2 个用例 3 个步骤')
    expect(wrapper.text()).toContain('未绑定用例的步骤：2 个')

    const headers = wrapper.findAll('.el-collapse-item__header')
    expect(headers.length).toBe(2)
    expect(headers[0].text()).toContain('登录成功')
    await headers[0].trigger('click')
    await flushPromises()
    const steps = wrapper.findAll('.impact-step').map((n) => n.text())
    expect(steps.length).toBe(3)
    expect(steps[0]).toContain('#1')
    expect(steps[0]).toContain('click')
    expect(steps[0]).toContain('#login')

    // 无脚本引用：确认可用
    expect(findBtn(wrapper, '确认合并').attributes('disabled')).toBeUndefined()
  })

  it('脚本引用非空：红色阻断提示列出用例名，确认按钮禁用且点击不调合并接口', async () => {
    getMergePreview.mockResolvedValue({
      data: previewPayload({
        impact: { ...previewPayload().impact, script_refs: ['登录成功', '退出登录'] },
        blocked: true,
        block_reason: '元素被脚本引用',
      }),
    })
    const wrapper = await mountDialog()
    await selectTarget(wrapper, TARGET.id)

    expect(wrapper.text()).toContain('脚本引用阻断')
    expect(wrapper.text()).toContain('登录成功')
    expect(wrapper.text()).toContain('退出登录')
    const btn = findBtn(wrapper, '确认合并')
    expect(btn.attributes('disabled')).toBeDefined()
    await btn.trigger('click')
    await flushPromises()
    expect(mergeElements).not.toHaveBeenCalled()
  })

  it('确认合并：调用 mergeElements，成功提示 + emit merged 并关闭', async () => {
    const okSpy = vi.spyOn(ElMessage, 'success').mockImplementation(() => {})
    const wrapper = await mountDialog()
    await selectTarget(wrapper, TARGET.id)
    await findBtn(wrapper, '确认合并').trigger('click')
    await flushPromises()

    expect(mergeElements).toHaveBeenCalledWith(1, expect.objectContaining({
      target: 2,
      source_version: 0,
      target_version: 0,
      merge_operation_id: expect.any(String),
    }))
    expect(okSpy).toHaveBeenCalled()
    expect(wrapper.emitted('merged')[0][0]).toEqual({ rebound_steps: 3, target_id: 2, log_id: 9 })
    expect(wrapper.emitted('update:visible')[0][0]).toBe(false)
  })

  it('预填目标（疑似重复去合并）：打开即回显目标并拉预览', async () => {
    const wrapper = await mountDialog({ target: TARGET })

    expect(getMergePreview).toHaveBeenCalledWith(1, 2)
    expect(wrapper.text()).toContain('共 2 个用例 3 个步骤')
    expect(wrapper.text()).toContain('登录按钮v2 · 登录页')
  })

  it('合并 409（脚本引用）：展示接口提示，不 emit merged', async () => {
    mergeElements.mockRejectedValueOnce(Object.assign(new Error('脚本引用'), {
      __handled: true,
      response: {
        status: 409,
        data: { code: 409, message: '该元素被脚本引用，无法合并' },
      },
    }))
    const wrapper = await mountDialog()
    await selectTarget(wrapper, TARGET.id)
    await findBtn(wrapper, '确认合并').trigger('click')
    await flushPromises()

    expect(wrapper.text()).toContain('该元素被脚本引用，无法合并')
    expect(wrapper.emitted('merged')).toBeUndefined()
    expect(getElementMergeOperation).not.toHaveBeenCalled()
  })

  it('同一 operation 重试复用 UUID，新意图生成新 UUID', async () => {
    const wrapper = await mountDialog()
    await selectTarget(wrapper, TARGET.id)
    await findBtn(wrapper, '确认合并').trigger('click')
    await flushPromises()
    await findBtn(wrapper, '确认合并').trigger('click')
    await flushPromises()
    const firstId = mergeElements.mock.calls[0][1].merge_operation_id
    const secondId = mergeElements.mock.calls[1][1].merge_operation_id
    expect(secondId).toBe(firstId)

    await selectTarget(wrapper, 3)
    await findBtn(wrapper, '确认合并').trigger('click')
    await flushPromises()
    expect(mergeElements.mock.calls[2][1].merge_operation_id).not.toBe(firstId)
  })

  it('202 在途时按原 operation 查询恢复并成功收口', async () => {
    vi.useFakeTimers()
    mergeElements.mockResolvedValue({ data: { status: 'pending', result: {} } })
    getElementMergeOperation.mockResolvedValue({
      data: { status: 'succeeded', result: { rebound_steps: 3, target_id: 2, log_id: 9 } },
    })
    const wrapper = await mountDialog()
    await selectTarget(wrapper, TARGET.id)
    await findBtn(wrapper, '确认合并').trigger('click')
    await flushPromises()
    expect(getElementMergeOperation).not.toHaveBeenCalled()

    await vi.advanceTimersByTimeAsync(1000)
    await flushPromises()
    const operationId = mergeElements.mock.calls[0][1].merge_operation_id
    expect(getElementMergeOperation).toHaveBeenCalledWith(operationId)
    expect(wrapper.emitted('merged')).toBeTruthy()
    expect(wrapper.emitted('update:visible')[0][0]).toBe(false)
  })
})
