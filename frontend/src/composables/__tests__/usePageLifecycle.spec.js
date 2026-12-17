import { describe, expect, it, vi } from 'vitest'
import { defineComponent, h, nextTick } from 'vue'
import { mount } from '@vue/test-utils'

import { usePageLifecycle } from '../usePageLifecycle'

const mountHost = () => {
  let life = null
  const Host = defineComponent({
    setup() {
      life = usePageLifecycle()
      return () => h('div')
    },
  })
  const wrapper = mount(Host)
  return { life, wrapper }
}

describe('usePageLifecycle', () => {
  it('代次号递增后旧代次即过期', () => {
    const { life } = mountHost()
    const first = life.begin()
    expect(life.isStale(first)).toBe(false)
    const second = life.begin()
    expect(life.isStale(first)).toBe(true)
    expect(life.isStale(second)).toBe(false)
  })

  it('不同通道代次互不影响，默认通道行为不变', async () => {
    const { life, wrapper } = mountHost()
    const mainFirst = life.begin()
    expect(mainFirst).toBe(1)
    const auxFirst = life.begin('aux')
    expect(auxFirst).toBe(1)  // 各通道独立从 1 起算
    const mainSecond = life.begin()
    expect(life.isStale(mainFirst)).toBe(true)
    expect(life.isStale(mainSecond)).toBe(false)
    expect(life.isStale(auxFirst, 'aux')).toBe(false)  // main 递增不判过期 aux 通道

    const auxSecond = life.begin('aux')
    expect(life.isStale(auxFirst, 'aux')).toBe(true)
    expect(life.isStale(auxSecond, 'aux')).toBe(false)
    expect(life.isStale(mainSecond)).toBe(false)  // aux 递增同样不影响默认通道

    wrapper.unmount()
    await nextTick()
    expect(life.isStale(mainSecond)).toBe(true)  // 卸载后所有通道整体失效
    expect(life.isStale(auxSecond, 'aux')).toBe(true)
  })

  it('卸载后代次全部过期且 isDisposed 为真', async () => {
    const { life, wrapper } = mountHost()
    const gen = life.begin()
    wrapper.unmount()
    await nextTick()
    expect(life.isDisposed()).toBe(true)
    expect(life.isStale(gen)).toBe(true)
  })

  it('newController 会 abort 上一个控制器，并在卸载时 abort 当前控制器', async () => {
    const { life, wrapper } = mountHost()
    const first = life.newController()
    const second = life.newController()
    expect(first.signal.aborted).toBe(true)
    expect(second.signal.aborted).toBe(false)
    wrapper.unmount()
    await nextTick()
    expect(second.signal.aborted).toBe(true)
  })

  it('onDispose 登记的清理在卸载时全部执行，单个抛错不影响其余', async () => {
    const { life, wrapper } = mountHost()
    const first = vi.fn()
    const second = vi.fn()
    life.onDispose(first)
    life.onDispose(() => {
      throw new Error('cleanup boom')
    })
    life.onDispose(second)
    wrapper.unmount()
    await nextTick()
    expect(first).toHaveBeenCalledTimes(1)
    expect(second).toHaveBeenCalledTimes(1)
  })

  it('非函数清理项被忽略', async () => {
    const { life, wrapper } = mountHost()
    expect(() => life.onDispose(null)).not.toThrow()
    wrapper.unmount()
    await nextTick()
    expect(life.isDisposed()).toBe(true)
  })
})
