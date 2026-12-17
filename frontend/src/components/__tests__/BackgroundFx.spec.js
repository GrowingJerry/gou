import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'

import BackgroundFx from '../BackgroundFx.vue'

describe('BackgroundFx（全站背景层）', () => {
  it('挂载光斑/网格/粒子画布（jsdom 无 2d context 时粒子安全跳过）', () => {
    const wrapper = mount(BackgroundFx)
    expect(wrapper.findAll('.orb')).toHaveLength(3)
    expect(wrapper.find('.bgfx-mesh').exists()).toBe(true)
    expect(wrapper.find('canvas.bgfx-particles').exists()).toBe(true)
  })
})
