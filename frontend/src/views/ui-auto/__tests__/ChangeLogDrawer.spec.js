import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { enableAutoUnmount, flushPromises, mount } from '@vue/test-utils'
import ElementPlus from 'element-plus'

import ChangeLogDrawer from '@/components/ui-auto/ChangeLogDrawer.vue'
import { getElementChangeLogs } from '@/api/uiAuto'

vi.mock('@/api/uiAuto', () => ({
  getElementChangeLogs: vi.fn(),
}))

enableAutoUnmount(afterEach)

const ROWS = [
  {
    id: 1, element_id: 5, element_name: '登录按钮', action: 'update',
    action_display: '改库', operator_name: '张三', source: 'auto',
    old_method: 'xpath', old_value: '//button', new_method: 'css selector',
    new_value: '#login', detail: {}, run_id: null,
    created_at: '2026-10-20T10:00:00+08:00',
  },
  {
    id: 2, element_id: null, element_name: '已删元素', action: 'delete',
    action_display: '删除', operator_name: '', source: 'manual',
    old_method: 'id', old_value: 'old-btn', new_method: '', new_value: '',
    detail: { bound_steps: 0 }, run_id: null,
    created_at: '2026-10-20T09:00:00+08:00',
  },
  {
    id: 3, element_id: 6, element_name: '合并目标', action: 'merge',
    action_display: '合并', operator_name: '李四', source: 'repick',
    old_method: 'css selector', old_value: '#a', new_method: 'css selector',
    new_value: '#b', detail: { source_element_id: 5, rebound_steps: 3 }, run_id: 9,
    created_at: '2026-10-20T08:00:00+08:00',
  },
]

const mockPage = (rows = ROWS, total = rows.length) => {
  getElementChangeLogs.mockResolvedValue({ data: { total, results: rows } })
}

const mountDrawer = async (props = {}) => {
  const wrapper = mount(ChangeLogDrawer, {
    props: { visible: false, projectId: 1, elementId: null, elementName: '', ...props },
    global: { plugins: [ElementPlus] },
  })
  await wrapper.setProps({ visible: true })
  await flushPromises()
  return wrapper
}

describe('ChangeLogDrawer', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    mockPage()
  })

  it('渲染留痕列表：动作标签、已删快照、来源、定位变更与明细入口', async () => {
    const wrapper = await mountDrawer()

    expect(getElementChangeLogs).toHaveBeenCalledWith(1, { page: 1, page_size: 10 })
    const text = wrapper.text()
    expect(text).toContain('改库')
    expect(text).toContain('删除')
    expect(text).toContain('合并')
    expect(text).toContain('已删元素')
    expect(text).toContain('已删')
    expect(text).toContain('自动改库')
    expect(text).toContain('重新拾取')
    expect(text).toContain('xpath=//button → css selector=#login')
    expect(text).toContain('#9')
  })

  it('动作过滤触发重拉并重置到第 1 页', async () => {
    const wrapper = await mountDrawer()
    const select = wrapper.findComponent({ name: 'ElSelect' })
    select.vm.$emit('update:modelValue', 'merge')
    select.vm.$emit('change', 'merge')
    await flushPromises()

    expect(getElementChangeLogs).toHaveBeenLastCalledWith(
      1, { page: 1, page_size: 10, action: 'merge' })
  })

  it('空态提示', async () => {
    mockPage([], 0)
    const wrapper = await mountDrawer()
    expect(wrapper.text()).toContain('暂无变更记录')
  })

  it('分页切换请求对应页码', async () => {
    mockPage(ROWS, 25)
    const wrapper = await mountDrawer()
    const pagination = wrapper.findComponent({ name: 'ElPagination' })
    pagination.vm.$emit('update:current-page', 2)
    pagination.vm.$emit('current-change', 2)
    await flushPromises()

    expect(getElementChangeLogs).toHaveBeenLastCalledWith(1, { page: 2, page_size: 10 })
  })

  it('行内入口带 element_id，chip 可清除回全局', async () => {
    const wrapper = await mountDrawer({ elementId: 5, elementName: '登录按钮' })

    expect(getElementChangeLogs).toHaveBeenCalledWith(
      1, { page: 1, page_size: 10, element_id: 5 })
    expect(wrapper.text()).toContain('仅看元素：登录按钮')

    await wrapper.find('.element-chip .el-tag__close').trigger('click')
    await flushPromises()
    expect(getElementChangeLogs).toHaveBeenLastCalledWith(1, { page: 1, page_size: 10 })
  })

  it('403 显示错误态并可重试', async () => {
    getElementChangeLogs.mockRejectedValueOnce(
      Object.assign(new Error('Forbidden'), { response: { status: 403 } }))
    const wrapper = await mountDrawer()

    expect(wrapper.text()).toContain('无权查看该项目的变更留痕')
    getElementChangeLogs.mockResolvedValueOnce({ data: { total: 1, results: [ROWS[0]] } })
    await wrapper.find('.error-alert button').trigger('click')
    await flushPromises()
    expect(wrapper.text()).toContain('登录按钮')
  })
})
