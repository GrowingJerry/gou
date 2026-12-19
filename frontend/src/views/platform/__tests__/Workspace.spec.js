import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import ElementPlus from 'element-plus'
import { createMemoryHistory, createRouter } from 'vue-router'
import Workspace from '../Workspace.vue'
import { documentIntegrationEntry } from '@/api/platform'

vi.mock('@/api/platform', () => ({ documentIntegrationEntry: vi.fn() }))

beforeEach(() => {
  vi.resetAllMocks()
})

describe('模块项目入口', () => {
  async function openModule(props) {
    const router = createRouter({ history:createMemoryHistory(), routes:[{ path:'/data-factory', component:Workspace }] })
    await router.push('/data-factory')
    return mount(Workspace, { global: { plugins:[router, ElementPlus] }, props })
  }

  it('仅列出传入的项目，同名时按 ID 定位，输入法确认时不进入', async () => {
    const wrapper = await openModule({ projects:[{id:1,name:'测试'}, {id:2,name:'测试'}] })
    const search = wrapper.get('.project-start input')
    expect(wrapper.findAll('.project-start li')).toHaveLength(2)
    await search.setValue('#2')
    expect(wrapper.findAll('.project-start li')).toHaveLength(1)
    await search.trigger('keydown.enter', { isComposing:true })
    expect(wrapper.emitted('select-project')).toBeUndefined()
    await search.trigger('keydown.enter')
    expect(wrapper.emitted('select-project')).toEqual([['2']])
    await search.setValue('无匹配')
    await wrapper.get('.no-result button').trigger('click')
    expect(wrapper.findAll('.project-start li')).toHaveLength(2)
    await wrapper.get('.project-start li button').trigger('click')
    expect(wrapper.emitted('select-project').at(-1)).toEqual(['1'])
  })

  it('项目无权访问时保留错误提示，不自动选用其他项目', async () => {
    const wrapper = await openModule({ invalidProject:true, projects:[{id:1,name:'可访问'}] })
    expect(wrapper.find('.project-start').exists()).toBe(false)
    expect(wrapper.text()).toContain('项目不存在或你无权访问')
    expect(wrapper.emitted('select-project')).toBeUndefined()
  })
})

describe('无项目时的文档助手入口', () => {
  it('keeps the configured original assistant available from the document page', async () => {
    documentIntegrationEntry.mockResolvedValue({ url: 'http://127.0.0.1:8770/' })
    const router = createRouter({ history: createMemoryHistory(), routes: [
      { path: '/documents', component: Workspace },
    ] })
    await router.push('/documents')
    const wrapper = mount({ template: '<router-view />' }, { global: { plugins: [router, ElementPlus] } })
    await flushPromises()
    const entry = wrapper.get('a[href="http://127.0.0.1:8770/"]')
    expect(entry.text()).toContain('打开文档助手原系统')
    expect(entry.attributes('target')).toBe('_blank')
    expect(wrapper.text()).toContain('文档业务可直接在原系统办理')
    wrapper.unmount()
  })
})
