import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { createRouter, createWebHistory } from 'vue-router'
import ElementPlus from 'element-plus'

const apiMock = vi.hoisted(() => ({ getAccessibleProjects: vi.fn() }))
vi.mock('@/api/project', () => apiMock)

import ProjectSwitcher from '../ProjectSwitcher.vue'
import { useUserStore } from '@/stores/user'
import { pushRecent, readRecent } from '@/utils/navRecent'

const USER_ID = 9

const memoryStorage = () => {
  let store = {}
  return {
    getItem: (key) => (key in store ? store[key] : null),
    setItem: (key, value) => { store[key] = String(value) },
    removeItem: (key) => { delete store[key] },
    key: (index) => Object.keys(store)[index] ?? null,
    get length() { return Object.keys(store).length },
    clear: () => { store = {} },
  }
}

const makeRouter = () => createRouter({
  history: createWebHistory(),
  routes: [
    {
      path: '/ui-auto/projects/:projectId/overview',
      name: 'UiAutoProjectOverview',
      component: { template: '<div class="overview-stub">overview</div>' },
    },
  ],
})

const page = (ids, total) => ({ data: { results: ids.map((id) => ({ id, name: `项目${id}` })), total } })
const range = (from, to) => Array.from({ length: to - from + 1 }, (_, index) => from + index)

const mounted = []

const mountSwitcher = async () => {
  const router = makeRouter()
  await router.push('/ui-auto/projects/7/overview')
  await router.isReady()
  const wrapper = mount(ProjectSwitcher, {
    props: { projectId: 7, projectName: '项目甲' },
    attachTo: document.body,
    global: { plugins: [router, ElementPlus] },
  })
  mounted.push(wrapper)
  return { router, wrapper }
}

const openPanel = async (wrapper) => {
  wrapper.vm.open()
  await flushPromises()
}

const rowsText = (wrapper) => wrapper.findAll('.project-row').map((row) => row.text())

describe('ProjectSwitcher 数据加载', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.stubGlobal('localStorage', memoryStorage())
    document.body.innerHTML = ''
    useUserStore().user = { id: USER_ID, username: 'testuser' }
    apiMock.getAccessibleProjects.mockReset()
    apiMock.getAccessibleProjects.mockResolvedValue(page([1, 2], 2))
  })

  afterEach(() => {
    mounted.splice(0).forEach((wrapper) => wrapper.unmount())
    vi.useRealTimers()
  })

  it('打开面板拉第一页（page_size=50）并渲染，当前项目带标记', async () => {
    apiMock.getAccessibleProjects.mockResolvedValue(page([7, 8], 2))
    const { wrapper } = await mountSwitcher()
    await openPanel(wrapper)

    expect(apiMock.getAccessibleProjects).toHaveBeenCalledWith({ keyword: '', page: 1, page_size: 50 })
    expect(rowsText(wrapper)).toHaveLength(2)
    expect(rowsText(wrapper)[0]).toContain('项目7')
    expect(rowsText(wrapper)[1]).toBe('项目8')
    expect(wrapper.find('.project-row.is-current').text()).toContain('当前')
  })

  it('keyword 防抖 300ms：连续输入只发一次请求', async () => {
    vi.useFakeTimers()
    const { wrapper } = await mountSwitcher()
    await openPanel(wrapper)
    const base = apiMock.getAccessibleProjects.mock.calls.length

    const input = wrapper.find('.switcher-search input')
    await input.setValue('ka')
    await input.setValue('kai')
    vi.advanceTimersByTime(299)
    await flushPromises()
    expect(apiMock.getAccessibleProjects).toHaveBeenCalledTimes(base)

    vi.advanceTimersByTime(1)
    await flushPromises()
    expect(apiMock.getAccessibleProjects).toHaveBeenCalledTimes(base + 1)
    expect(apiMock.getAccessibleProjects).toHaveBeenLastCalledWith({ keyword: 'kai', page: 1, page_size: 50 })
  })

  it('滚动到底按页追加，到底后不再请求', async () => {
    apiMock.getAccessibleProjects
      .mockResolvedValueOnce(page(range(1, 50), 60))
      .mockResolvedValueOnce(page(range(51, 60), 60))
    const { wrapper } = await mountSwitcher()
    await openPanel(wrapper)
    expect(wrapper.findAll('.project-row')).toHaveLength(50)

    await wrapper.find('.switcher-list').trigger('scroll')
    await flushPromises()
    expect(apiMock.getAccessibleProjects).toHaveBeenLastCalledWith({ keyword: '', page: 2, page_size: 50 })
    expect(wrapper.findAll('.project-row')).toHaveLength(60)

    await wrapper.find('.switcher-list').trigger('scroll')
    await flushPromises()
    expect(apiMock.getAccessibleProjects).toHaveBeenCalledTimes(2)
  })

  it('搜索无结果显示空搜索态', async () => {
    vi.useFakeTimers()
    const { wrapper } = await mountSwitcher()
    await openPanel(wrapper)

    apiMock.getAccessibleProjects.mockResolvedValue(page([], 0))
    await wrapper.find('.switcher-search input').setValue('不存在')
    vi.advanceTimersByTime(300)
    await flushPromises()

    expect(wrapper.find('.list-state.is-empty').text()).toContain('未找到匹配的项目')
  })

  it('加载失败显示错误态，点击重试恢复', async () => {
    apiMock.getAccessibleProjects.mockRejectedValueOnce({ response: { status: 500 } })
    const { wrapper } = await mountSwitcher()
    await openPanel(wrapper)

    expect(wrapper.find('.list-state.is-error').text()).toContain('加载失败')

    apiMock.getAccessibleProjects.mockResolvedValueOnce(page([1], 1))
    await wrapper.find('.list-state.is-error').trigger('click')
    await flushPromises()
    expect(rowsText(wrapper)).toEqual(['项目1'])
  })
})

describe('ProjectSwitcher 最近访问与登出清理', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.stubGlobal('localStorage', memoryStorage())
    document.body.innerHTML = ''
    useUserStore().user = { id: USER_ID, username: 'testuser' }
    apiMock.getAccessibleProjects.mockReset()
    apiMock.getAccessibleProjects.mockResolvedValue(page([1, 2, 3], 3))
  })

  afterEach(() => {
    mounted.splice(0).forEach((wrapper) => wrapper.unmount())
  })

  it('最近访问 5 条置顶且不重复出现在全部项目里', async () => {
    pushRecent(USER_ID, { id: 3, name: '最近丙' })
    pushRecent(USER_ID, { id: 2, name: '最近乙' })
    const { wrapper } = await mountSwitcher()
    await openPanel(wrapper)

    expect(wrapper.findAll('.block-title')[0].text()).toBe('最近访问')
    expect(rowsText(wrapper)).toEqual(['最近乙', '最近丙', '项目1'])
  })

  it('首次触发器展开回填最近项，再展开读取同账号新顺序且不读其他用户', async () => {
    pushRecent(USER_ID, { id: 2, name: '最近乙' })
    pushRecent(USER_ID, { id: 3, name: '最近丙' })
    pushRecent(999, { id: 1, name: '其他用户最近' })
    const { wrapper } = await mountSwitcher()

    await wrapper.find('.switcher-trigger').trigger('click')
    await flushPromises()
    expect(wrapper.findAll('.block-title')[0].text()).toBe('最近访问')
    expect(rowsText(wrapper)).toEqual(['最近丙', '最近乙', '项目1'])
    expect(rowsText(wrapper)).not.toContain('其他用户最近')

    wrapper.vm.close()
    await flushPromises()
    pushRecent(USER_ID, { id: 1, name: '最近甲新' })
    await wrapper.find('.switcher-trigger').trigger('click')
    await new Promise((resolve) => setTimeout(resolve, 0))
    await flushPromises()
    expect(rowsText(wrapper)).toEqual(['最近甲新', '最近丙', '最近乙'])
  })

  it('选中项目 push 到该项目概览并写入最近访问', async () => {
    const { router, wrapper } = await mountSwitcher()
    await openPanel(wrapper)

    const target = wrapper.findAll('.project-row').find((row) => row.text().includes('项目2'))
    await target.trigger('click')
    await flushPromises()

    expect(router.currentRoute.value.fullPath).toBe('/ui-auto/projects/2/overview')
    expect(readRecent(USER_ID)[0]).toMatchObject({ id: 2, name: '项目2' })
  })

  it('登出（user 置空）清除最近访问并不再展示', async () => {
    pushRecent(USER_ID, { id: 3, name: '最近丙' })
    const { wrapper } = await mountSwitcher()
    await openPanel(wrapper)
    expect(rowsText(wrapper)[0]).toBe('最近丙')

    useUserStore().user = null
    await flushPromises()

    expect(localStorage.getItem(`nav_recent:${USER_ID}`)).toBeNull()
    expect(wrapper.findAll('.block-title').map((title) => title.text())).toEqual(['全部项目'])
  })

  it('最近访问项目命中搜索时仍出现在服务端结果里（搜索态不做最近去重）', async () => {
    vi.useFakeTimers()
    pushRecent(USER_ID, { id: 3, name: '最近丙' })
    const { wrapper } = await mountSwitcher()
    await openPanel(wrapper)
    expect(rowsText(wrapper)).toEqual(['最近丙', '项目1', '项目2'])

    apiMock.getAccessibleProjects.mockResolvedValue(page([3], 1))
    await wrapper.find('.switcher-search input').setValue('最近')
    vi.advanceTimersByTime(300)
    await flushPromises()

    expect(rowsText(wrapper)).toEqual(['项目3'])
    expect(wrapper.findAll('.block-title').map((title) => title.text())).toEqual(['全部项目'])
    vi.useRealTimers()
  })

  it('本地记录损坏或 storage 抛异常时静默降级', async () => {
    localStorage.setItem(`nav_recent:${USER_ID}`, '{不是 JSON')
    const { wrapper } = await mountSwitcher()
    await openPanel(wrapper)
    expect(wrapper.findAll('.block-title').map((title) => title.text())).toEqual(['全部项目'])
    expect(rowsText(wrapper)).toEqual(['项目1', '项目2', '项目3'])

    vi.stubGlobal('localStorage', {
      getItem: () => { throw new Error('denied') },
      setItem: () => { throw new Error('denied') },
      removeItem: () => { throw new Error('denied') },
      key: () => { throw new Error('denied') },
      get length() { throw new Error('denied') },
    })
    const second = await mountSwitcher()
    await openPanel(second.wrapper)
    expect(rowsText(second.wrapper)).toEqual(['项目1', '项目2', '项目3'])
  })
})

describe('ProjectSwitcher 键盘可达', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    apiMock.getAccessibleProjects.mockReset().mockResolvedValue(page([1, 2, 3], 3))
    useUserStore().user = { id: USER_ID, username: 'tester' }
  })

  it('面板打开时按 Escape 关闭', async () => {
    const panelVisible = () => {
      const el = document.querySelector('.switcher-panel')
      if (!el) return false
      let node = el
      while (node && node !== document.body) {
        if (node.style && node.style.display === 'none') return false
        node = node.parentElement
      }
      return true
    }

    const { wrapper } = await mountSwitcher()
    await openPanel(wrapper)
    expect(panelVisible()).toBe(true)

    document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape' }))
    await flushPromises()

    expect(panelVisible()).toBe(false)
  })

  it('打开再关闭后不再响应 Escape（监听已解绑）', async () => {
    const { wrapper } = await mountSwitcher()
    await openPanel(wrapper)
    const removeSpy = vi.spyOn(document, 'removeEventListener')
    wrapper.vm.close()
    await flushPromises()
    expect(removeSpy).toHaveBeenCalledWith('keydown', expect.any(Function))
    removeSpy.mockRestore()
  })
})
