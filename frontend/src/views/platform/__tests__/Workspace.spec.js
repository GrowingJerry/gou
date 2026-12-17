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
