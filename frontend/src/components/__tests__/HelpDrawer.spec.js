import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import ElementPlus from 'element-plus'
import { nextTick } from 'vue'

import HelpDrawer from '../HelpDrawer.vue'
import { useHelpStore } from '@/stores/help'
import { concepts, faqs, guides } from '@/content/help_content'

const storageMock = () => {
  const store = {}
  return {
    getItem: vi.fn((k) => (k in store ? store[k] : null)),
    setItem: vi.fn((k, v) => { store[k] = String(v) }),
    removeItem: vi.fn((k) => { delete store[k] }),
  }
}

const mountDrawer = () => {
  const pinia = createPinia()
  setActivePinia(pinia)
  const wrapper = mount(HelpDrawer, { global: { plugins: [pinia, ElementPlus] } })
  return { wrapper, help: useHelpStore() }
}

describe('HelpDrawer（US-GUIDE-01 V-2 / BR-9）', () => {
  beforeEach(() => {
    vi.stubGlobal('localStorage', storageMock())
  })

  afterEach(() => {
    document.body.innerHTML = ''
    vi.unstubAllGlobals()
  })

  it('关闭态不渲染内容', async () => {
    const { wrapper } = mountDrawer()
    await flushPromises()

    expect(wrapper.text()).not.toContain('核心概念')
  })

  it('打开后呈现概念/操作指南/FAQ 三节', async () => {
    const { wrapper, help } = mountDrawer()

    help.open()
    await nextTick()
    await flushPromises()

    const text = wrapper.text()
    expect(text).toContain('帮助中心')
    expect(text).toContain('核心概念')
    expect(text).toContain('操作指南')
    expect(text).toContain('常见问题')
    concepts.forEach((item) => expect(text).toContain(item.name))
    guides.forEach((item) => expect(text).toContain(item.title))
    faqs.forEach((item) => expect(text).toContain(item.q))
  })

  it('关闭只收起抽屉，不写任何偏好（永不消退无关闭状态）', async () => {
    const { help } = mountDrawer()

    help.open()
    await nextTick()
    await flushPromises()
    help.close()
    await nextTick()

    expect(help.visible).toBe(false)
    expect(localStorage.setItem).not.toHaveBeenCalled()
    expect(localStorage.getItem).not.toHaveBeenCalled()
  })
})
