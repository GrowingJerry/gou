import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { computed, defineComponent, ref } from 'vue'

import { usePageLifecycle } from '@/composables/usePageLifecycle'
import { useWindowedProjectRows } from '@/composables/useWindowedProjectRows'

const observers = []

class ResizeObserverStub {
  constructor(callback) {
    this.callback = callback
    this.disconnected = false
    this.observed = []
    observers.push(this)
  }

  observe(element) {
    this.observed.push(element)
  }

  disconnect() {
    this.disconnected = true
  }
}

const TestGrid = defineComponent({
  props: {
    items: { type: Array, required: true },
    show: { type: Boolean, default: true },
  },
  setup(props) {
    const gridRef = ref(null)
    const cards = computed(() => props.items)
    const life = usePageLifecycle()
    const windowing = useWindowedProjectRows({ cards, gridRef, life })
    return { gridRef, cards, ...windowing }
  },
  template: `
    <div class="shell-main">
      <div v-if="show" ref="gridRef" class="grid" tabindex="0" @keydown="handleGridKeydown">
        <template v-if="windowed">
          <div class="top-spacer" :style="{ height: topSpacer + 'px' }"></div>
          <div v-for="row in visibleRows" :key="row.key" class="project-row">
            <div v-for="card in row.cards" :key="card.id" class="project-card"
              :data-project-id="card.id" tabindex="0">
              <button>操作{{ card.id }}</button>
            </div>
          </div>
          <div class="bottom-spacer" :style="{ height: bottomSpacer + 'px' }"></div>
        </template>
        <template v-else>
          <div v-for="card in cards" :key="card.id" class="project-card"
            :data-project-id="card.id" tabindex="0">
            <button>操作{{ card.id }}</button>
          </div>
        </template>
      </div>
    </div>
  `,
})

const rows = (count) => Array.from({ length: count }, (_, index) => ({ id: index + 1 }))
const mounted = []

const mountGrid = async (count = 20) => {
  const wrapper = mount(TestGrid, { props: { items: rows(count) }, attachTo: document.body })
  mounted.push(wrapper)
  await flushPromises()
  const shell = wrapper.find('.shell-main').element
  const grid = wrapper.find('.grid').element
  Object.defineProperties(shell, {
    clientHeight: { configurable: true, value: 504 },
    scrollTop: { configurable: true, writable: true, value: 0 },
  })
  Object.defineProperties(grid, {
    clientWidth: { configurable: true, writable: true, value: 672 },
  })
  shell.getBoundingClientRect = () => ({ top: 0 })
  grid.getBoundingClientRect = () => ({ top: -shell.scrollTop })
  await wrapper.vm.refresh()
  await flushPromises()
  return { wrapper, shell, grid }
}

const settleFrames = async () => {
  await flushPromises()
  await new Promise((resolve) => requestAnimationFrame(resolve))
  await flushPromises()
}

describe('useWindowedProjectRows', () => {
  beforeEach(() => {
    observers.length = 0
    vi.stubGlobal('ResizeObserver', ResizeObserverStub)
    document.body.innerHTML = ''
  })

  afterEach(() => {
    mounted.splice(0).forEach((wrapper) => wrapper.unmount())
    vi.unstubAllGlobals()
  })

  it('500 项只挂载可见行与缓冲区，滚动跳跃用占位保持完整高度', async () => {
    const { wrapper, shell, grid } = await mountGrid(500)
    expect(wrapper.vm.columns).toBe(2)
    expect(wrapper.findAll('.project-card').length).toBeLessThan(20)
    expect(Number.parseFloat(wrapper.find('.bottom-spacer').element.style.height)).toBeGreaterThan(0)

    shell.scrollTop = 252 * 100
    shell.dispatchEvent(new Event('scroll'))
    await flushPromises()
    expect(wrapper.vm.visibleRows[0].key).toBe(98)
    expect(Number.parseFloat(wrapper.find('.top-spacer').element.style.height)).toBe(98 * 252)
    expect(grid.querySelector('.project-card').dataset.projectId).toBe('197')
  })

  it('首屏骨架结束后才出现的网格会延迟绑定滚动容器', async () => {
    const wrapper = mount(TestGrid, {
      props: { items: rows(100), show: false }, attachTo: document.body,
    })
    mounted.push(wrapper)
    await flushPromises()
    expect(wrapper.vm.gridRef).toBeNull()

    await wrapper.setProps({ show: true })
    await flushPromises()
    const shell = wrapper.find('.shell-main').element
    const grid = wrapper.find('.grid').element
    Object.defineProperties(shell, {
      clientHeight: { configurable: true, value: 504 },
      scrollTop: { configurable: true, writable: true, value: 0 },
    })
    Object.defineProperty(grid, 'clientWidth', { configurable: true, value: 672 })
    shell.getBoundingClientRect = () => ({ top: 0 })
    grid.getBoundingClientRect = () => ({ top: -shell.scrollTop })
    await wrapper.vm.refresh()
    await flushPromises()

    expect(wrapper.vm.windowed).toBe(true)
    expect(wrapper.findAll('.project-card').length).toBeLessThan(20)
    expect(observers).toHaveLength(1)
  })

  it('resize 改变列数，空集清空窗口，离页断开 observer', async () => {
    const { wrapper, grid } = await mountGrid(10)
    Object.defineProperty(grid, 'clientWidth', { configurable: true, value: 336 })
    observers[0].callback()
    await flushPromises()
    expect(wrapper.vm.columns).toBe(1)

    await wrapper.setProps({ items: [] })
    await flushPromises()
    expect(wrapper.vm.visibleRows).toEqual([])
    expect(wrapper.vm.topSpacer).toBe(0)
    expect(wrapper.vm.bottomSpacer).toBe(0)

    wrapper.unmount()
    expect(observers[0].disconnected).toBe(true)
  })

  it('无 ResizeObserver 回退完整渲染', async () => {
    vi.stubGlobal('ResizeObserver', undefined)
    const { wrapper } = await mountGrid(3)
    expect(wrapper.vm.windowed).toBe(false)
    expect(wrapper.findAll('.project-card')).toHaveLength(3)
  })

  it('卡片自身尺寸变化被观察，超出统一行高即回退', async () => {
    const { wrapper, grid } = await mountGrid(3)
    const card = grid.querySelector('.project-card')
    expect(observers[0].observed).toContain(card)
    Object.defineProperties(card, {
      scrollHeight: { configurable: true, value: 300 },
      clientHeight: { configurable: true, value: 236 },
    })
    observers[0].callback()
    await flushPromises()
    expect(wrapper.vm.windowed).toBe(false)
    expect(wrapper.findAll('.project-card')).toHaveLength(3)
  })

  it('卡片内容或样式变化即使不改变边框尺寸也会触发超高回退', async () => {
    const { wrapper, grid } = await mountGrid(3)
    const card = grid.querySelector('.project-card')
    Object.defineProperties(card, {
      scrollHeight: { configurable: true, value: 300 },
      clientHeight: { configurable: true, value: 236 },
    })
    card.setAttribute('style', 'font-size: 32px')
    await flushPromises()
    expect(wrapper.vm.windowed).toBe(false)
    expect(wrapper.findAll('.project-card')).toHaveLength(3)
  })

  it('正向 Tab 到挂载边界时先滚动挂载下一卡再聚焦', async () => {
    const { wrapper, grid } = await mountGrid(20)
    const last = grid.querySelector('[data-project-id="8"] button')
    last.focus()
    last.dispatchEvent(new KeyboardEvent('keydown', { key: 'Tab', bubbles: true, cancelable: true }))
    await settleFrames()
    expect(document.activeElement.dataset.projectId).toBe('9')
  })

  it('反向 Shift+Tab 到挂载边界时聚焦上一卡最后一个操作', async () => {
    const { wrapper, shell, grid } = await mountGrid(30)
    shell.scrollTop = 252 * 10
    shell.dispatchEvent(new Event('scroll'))
    await flushPromises()
    const first = grid.querySelector('[data-project-id="17"]')
    first.focus()
    first.dispatchEvent(new KeyboardEvent('keydown', {
      key: 'Tab', shiftKey: true, bubbles: true, cancelable: true,
    }))
    await settleFrames()
    expect(document.activeElement.closest('.project-card').dataset.projectId).toBe('16')
    expect(document.activeElement.tagName).toBe('BUTTON')
  })

  it('主动滚动使聚焦卡卸载时先关菜单并将焦点移到网格', async () => {
    const { wrapper, shell, grid } = await mountGrid(100)
    const closeMenu = vi.fn()
    document.body.addEventListener('mousedown', closeMenu)
    grid.querySelector('[data-project-id="1"]').focus()

    shell.scrollTop = 252 * 100
    shell.dispatchEvent(new Event('scroll'))
    await flushPromises()

    expect(closeMenu).toHaveBeenCalled()
    expect(document.activeElement).toBe(grid)
    document.body.removeEventListener('mousedown', closeMenu)
  })
})
