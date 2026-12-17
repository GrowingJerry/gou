import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import ElementPlus from 'element-plus'
import RecordEditor from '../platform/RecordEditor.vue'
import { optionsAll } from '@/api/platform'

vi.mock('@/api/platform', () => ({ optionsAll: vi.fn() }))

describe('测试管理关联选择', () => {
  let wrapper
  beforeEach(() => optionsAll.mockReset())
  afterEach(() => wrapper?.unmount())

  async function open(kind, row) {
    wrapper = mount(RecordEditor, {
      props: { project: 7, kind, row },
      attachTo: document.body,
      global: { plugins: [ElementPlus] },
    })
    await flushPromises()
  }
  async function save() {
    Array.from(document.querySelectorAll('button')).find(b => b.textContent.trim() === '保存').click()
    await flushPromises()
  }

  it('新增请求必须选择本项目集合，不使用默认编号', async () => {
    optionsAll.mockResolvedValue([{ id: 42, name: '订单冒烟' }])
    await open('requests', { name: '健康检查' })
    expect(optionsAll).toHaveBeenCalledWith(7, 'collections')
    await save()
    expect(document.querySelector('[role="alert"]').textContent).toContain('请选择当前项目的请求集合')
    expect(wrapper.emitted('save')).toBeUndefined()
    wrapper.findAllComponents({ name: 'ElSelect' })[0].vm.$emit('update:modelValue', 42)
    await save()
    expect(wrapper.emitted('save')[0][0].collection_id).toBe(42)
  })

  it('编辑计划保留已选编号，允许从本项目重新多选', async () => {
    optionsAll.mockResolvedValue([{ id: 8, name: '登录' }, { id: 66, name: '退出' }])
    await open('plans', { name: '回归', case_ids: [66] })
    expect(optionsAll).toHaveBeenCalledWith(7, 'cases')
    const select = wrapper.getComponent({ name: 'ElSelect' })
    expect(select.props('modelValue')).toEqual([66])
    select.vm.$emit('update:modelValue', [8, 66])
    await save()
    expect(wrapper.emitted('save')[0][0].case_ids).toEqual([8, 66])
  })
})
