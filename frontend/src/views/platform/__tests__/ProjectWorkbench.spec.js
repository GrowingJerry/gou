import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createMemoryHistory, createRouter } from 'vue-router'
import ProjectWorkbench from '../ProjectWorkbench.vue'
import ProjectWorkspace from '../ProjectWorkspace.vue'
import { getNotificationPreferences, workspace } from '@/api/platform'
import { loadWorkflow } from '@/api/projectWorkflow'

vi.mock('@/api/platform', () => ({
  getNotificationPreferences: vi.fn(), saveNotificationPreferences: vi.fn(),
  taskWorkLogs: vi.fn(), workLog: vi.fn(), workspace: vi.fn(),
}))
vi.mock('@/api/projectWorkflow', () => ({
  backupWorkflow: vi.fn(), loadWorkflow: vi.fn(), restoreWorkflow: vi.fn(), sendWorkflow: vi.fn(), workflowFile: vi.fn(),
}))
vi.mock('@/stores/user', () => ({ useUserStore: () => ({ user: { id: 'u1', username: 'qa' } }) }))

const workbenchData = {
  rows: [], total: 0, metrics: { count: 0, people: 0, tasks: 0, verified: 0, hours: 0, filled: 0 },
  trend: {}, task_states: {}, projects: [], project_options: [], writable_project_ids: [], blockers: [],
  tasks: [], events: [], daily: [], calendar_rows: [], calendar_total: 0, people: [], people_counts: [],
  pm_reviews: [], team: false,
}
const workflowData = { model: { projects: [], personalTodos: [], worklogs: [], audit: [] }, actor: { id: 'u1', role: 'TESTER', projectRoles: {} } }

beforeEach(() => {
  vi.resetAllMocks()
  workspace.mockResolvedValue(workbenchData)
  getNotificationPreferences.mockResolvedValue({ mode: 'all' })
  loadWorkflow.mockResolvedValue(workflowData)
})

describe('项目工作台待办入口', () => {
  it('opens the shared todo inbox from a workbench tab while the legacy route remains available', async () => {
    const router = createRouter({ history: createMemoryHistory(), routes: [
      { path: '/workspace', component: ProjectWorkbench },
      { path: '/project-management', component: ProjectWorkspace },
      { path: '/my-todos', component: ProjectWorkspace },
    ] })
    await router.push('/workspace')
    const wrapper = mount({ template: '<router-view />' }, { global: { plugins: [router] } })
    await flushPromises()
    await wrapper.get('#workbench-tab-todos').trigger('click')
    await flushPromises()
    expect(router.currentRoute.value.query.tab).toBe('todos')
    expect(wrapper.text()).toContain('我的待办')
    expect(wrapper.text()).toContain('暂无待处理事项')
    await router.push('/my-todos')
    await flushPromises()
    expect(loadWorkflow).toHaveBeenCalledTimes(2)
    wrapper.unmount()
  })

  it('opens the related detail tab from a workbench metric card', async () => {
    const router = createRouter({ history: createMemoryHistory(), routes: [
      { path: '/workspace', component: ProjectWorkbench },
      { path: '/project-management', component: ProjectWorkspace },
      { path: '/my-todos', component: ProjectWorkspace },
    ] })
    await router.push('/workspace')
    const wrapper = mount({ template: '<router-view />' }, { global: { plugins: [router] } })
    await flushPromises()
    await wrapper.get('.wb-stat').trigger('click')
    await flushPromises()
    expect(router.currentRoute.value.query.tab).toBe('records')
    expect(wrapper.find('#workbench-panel-records').exists()).toBe(true)
    wrapper.unmount()
  })
})
