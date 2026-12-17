import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'

import RecordSessionView from '../RecordSessionView.vue'

describe('RecordSessionView 去壳（US-NAV-01 B1）', () => {
  it('唯一内容是 SessionWorkbench：不再二次渲染 旧壳 顶栏/左菜单', () => {
    const wrapper = mount(RecordSessionView, {
      global: { stubs: { SessionWorkbench: true } },
    })
    expect(wrapper.find('.subsystem-layout').exists()).toBe(false)
    expect(wrapper.findAll('.el-menu-item')).toHaveLength(0)
    expect(wrapper.find('session-workbench-stub').exists()).toBe(true)
    expect(wrapper.find('.layout-header').exists()).toBe(false)
  })
})
