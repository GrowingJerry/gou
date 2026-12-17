import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { createRouter, createWebHistory } from 'vue-router'
import ElementPlus, { ElMessage, ElMessageBox } from 'element-plus'

const apiMock = vi.hoisted(() => ({
  getAccessibleProjects: vi.fn(),
  getGlobalOverview: vi.fn(),
  createProject: vi.fn(),
  updateProject: vi.fn(),
  deleteProject: vi.fn(),
  getProjectDetail: vi.fn(),
}))
const downloadMock = vi.hoisted(() => ({ downloadClient: vi.fn() }))

vi.mock('@/api/project', () => apiMock)
vi.mock('@/api/uiAuto', () => downloadMock)

import GlobalOverviewView from '../GlobalOverviewView.vue'
import { useUserStore } from '@/stores/user'
import { readRecent } from '@/utils/navRecent'

const USER_ID = 9
const AS_OF = '2026-10-03T12:00:00+08:00'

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

const PROJECT_ROWS = [
  {
    id: 1,
    name: 'Alpha 项目',
    environments: ['https://a.com'],
    role: 'owner',
    can_manage: true,
    can_download: true,
    ignore_https_errors: false,
  },
  {
    id: 2,
    name: 'Beta 项目',
    environments: [],
    role: 'member',
    can_manage: true,
    can_download: false,
    ignore_https_errors: false,
  },
]

const kpiOf = (overrides = {}) => ({
  project_count: 2,
  pass_count: 8,
  total_count: 10,
  failing_projects: 1,
  today_activity_count: 5,
  ...overrides,
})

const metricRows = () => ([
  {
    id: 1,
    pass_count: 8,
    total_count: 10,
    fail_count: 2,
    blocked_count: 0,
    activity_count: 12,
    last_activity_at: '2026-10-03T10:00:00+08:00',
    last_activity_status: 'success',
    trend: [{ date: '2026-10-03', pass_count: 8, total_count: 10, activity_count: 12 }],
  },
  {
    id: 2,
    pass_count: 0,
    total_count: 4,
    fail_count: 4,
    blocked_count: 0,
    activity_count: 4,
    last_activity_at: '2026-10-02T10:00:00+08:00',
    last_activity_status: 'failed',
    trend: [{ date: '2026-10-02', pass_count: 0, total_count: 4, activity_count: 4 }],
  },
])

const accessibleOf = (rows = PROJECT_ROWS, total = rows.length) => ({ data: { results: rows, total } })

const overviewOf = ({ projects = metricRows(), kpi = kpiOf(), partial, as_of = AS_OF } = {}) => ({
  data: {
    as_of,
    timezone: 'Asia/Shanghai',
    window: { since: '2026-09-27', until: '2026-10-03' },
    kpi,
    projects,
    ...(partial === undefined ? {} : { partial }),
  },
})

const makeRouter = () => createRouter({
  history: createWebHistory(),
  routes: [
    { path: '/ui-auto/overview', name: 'UiAutoOverview', component: { template: '<div />' } },
    {
      path: '/ui-auto/projects/:projectId/overview',
      name: 'UiAutoProjectOverview',
      component: { template: '<div class="overview-stub" />' },
    },
  ],
})

const mounted = []

const mountView = async () => {
  const router = makeRouter()
  await router.push('/ui-auto/overview')
  await router.isReady()
  const wrapper = mount(GlobalOverviewView, { global: { plugins: [router, ElementPlus] } })
  mounted.push(wrapper)
  return { router, wrapper }
}

const findDialog = (wrapper, title) => (
  wrapper.findAll('.el-overlay-dialog').find((overlay) => overlay.attributes('aria-label') === title)
)

const openCardMenu = async (wrapper, index = 0) => {
  await wrapper.findAll('.project-card')[index].find('.card-menu-trigger').trigger('click')
  await flushPromises()
  return wrapper.findAll('.el-dropdown-menu__item')
}

beforeEach(() => {
  setActivePinia(createPinia())
  vi.stubGlobal('localStorage', memoryStorage())
  localStorage.clear()
  useUserStore().user = { id: USER_ID, username: 'lead', role: 'supervisor' }
  Object.values(apiMock).forEach((fn) => fn.mockReset())
  downloadMock.downloadClient.mockReset()
  apiMock.getAccessibleProjects.mockResolvedValue(accessibleOf())
  apiMock.getGlobalOverview.mockResolvedValue(overviewOf())
  apiMock.createProject.mockResolvedValue({ data: { id: 42 } })
  apiMock.updateProject.mockResolvedValue({ data: { id: 1 } })
  apiMock.deleteProject.mockResolvedValue({ data: {} })
  apiMock.getProjectDetail.mockResolvedValue({ data: { id: 1, env_vars: {} } })
  downloadMock.downloadClient.mockResolvedValue(new Blob(['zip-content']))
})

afterEach(() => {
  mounted.splice(0).forEach((wrapper) => {
    try {
      wrapper.unmount()
    } catch {
      // 已手动卸载的用例不重复报错
    }
  })
  vi.unstubAllGlobals()
})

describe('GlobalOverviewView 七态', () => {
  it('loading：可访问项目未返回时展示骨架，不渲染卡片', async () => {
    apiMock.getAccessibleProjects.mockReturnValue(new Promise(() => {}))
    apiMock.getGlobalOverview.mockReturnValue(new Promise(() => {}))
    const { wrapper } = await mountView()
    await flushPromises()
    expect(wrapper.attributes('data-state')).toBe('loading')
    expect(wrapper.find('.dash-skeleton').exists()).toBe(true)
    expect(wrapper.find('.project-grid').exists()).toBe(false)
  })

  it('empty-projects：无任何可访问项目时给新建引导', async () => {
    apiMock.getAccessibleProjects.mockResolvedValue(accessibleOf([]))
    apiMock.getGlobalOverview.mockResolvedValue(overviewOf({
      projects: [],
      kpi: kpiOf({
        project_count: 0,
        pass_count: 0,
        total_count: 0,
        failing_projects: 0,
        today_activity_count: 0,
      }),
    }))
    const { wrapper } = await mountView()
    await flushPromises()
    expect(wrapper.attributes('data-state')).toBe('empty-projects')
    expect(wrapper.find('.state-empty-projects').exists()).toBe(true)
    expect(wrapper.find('.empty-create').text()).toContain('新建项目')
    expect(wrapper.find('[data-kpi="rate"] .kpi-value').text()).toBe('暂无运行')
  })

  it.each(['tester', undefined])('角色 %s 可以创建业务项目', async (role) => {
    useUserStore().user = { id: USER_ID, username: 'member', role }
    apiMock.getAccessibleProjects.mockResolvedValue(accessibleOf([], 0))
    const { wrapper } = await mountView()
    await flushPromises()
    expect(wrapper.find('.create-btn').exists()).toBe(true)
    expect(wrapper.find('.empty-create').exists()).toBe(true)
    await wrapper.find('.create-btn').trigger('click')
    await flushPromises()
    expect(findDialog(wrapper, '新建项目')).toBeTruthy()
    expect(apiMock.createProject).not.toHaveBeenCalled()
  })

  it('empty-runs：有项目但全部无终态时保留网格与灰环', async () => {
    apiMock.getGlobalOverview.mockResolvedValue(overviewOf({
      projects: [
        {
          id: 1,
          pass_count: 0,
          total_count: 0,
          activity_count: 3,
          last_activity_at: '2026-10-03T10:00:00+08:00',
          last_activity_status: 'running',
        },
        { id: 2, pass_count: 0, total_count: 0, activity_count: 0 },
      ],
    }))
    const { wrapper } = await mountView()
    await flushPromises()
    expect(wrapper.attributes('data-state')).toBe('empty-runs')
    expect(wrapper.find('.grid-hint').exists()).toBe(true)
    const cards = wrapper.findAll('.project-card')
    expect(cards).toHaveLength(2)
    expect(cards[0].find('.running-badge').text()).toBe('运行中')
    expect(cards[0].find('.ring-text').text()).toBe('运行中')
    expect(cards[1].find('.ring-text').text()).toBe('暂无运行')
  })

  it('empty-search：keyword 无命中时提示未找到匹配的项目', async () => {
    const { wrapper } = await mountView()
    await flushPromises()
    apiMock.getAccessibleProjects.mockResolvedValue(accessibleOf([]))
    apiMock.getGlobalOverview.mockResolvedValue(overviewOf({ projects: [] }))
    await wrapper.find('input[placeholder="搜索项目名称"]').setValue('不存在')
    await new Promise((resolve) => setTimeout(resolve, 350))
    await flushPromises()
    expect(wrapper.attributes('data-state')).toBe('empty-search')
    expect(wrapper.find('.state-empty-search').exists()).toBe(true)
    expect(wrapper.text()).toContain('未找到匹配的项目')
  })

  it('error：可访问项目失败时整页错误，重试后恢复', async () => {
    apiMock.getAccessibleProjects.mockRejectedValue(new Error('network'))
    apiMock.getGlobalOverview.mockRejectedValue(new Error('network'))
    const { wrapper } = await mountView()
    await flushPromises()
    expect(wrapper.attributes('data-state')).toBe('error')
    expect(wrapper.find('.dash-error').exists()).toBe(true)
    expect(wrapper.find('.project-grid').exists()).toBe(false)

    apiMock.getAccessibleProjects.mockResolvedValue(accessibleOf())
    apiMock.getGlobalOverview.mockResolvedValue(overviewOf())
    await wrapper.find('.error-retry').trigger('click')
    await flushPromises()
    expect(wrapper.attributes('data-state')).toBe('ready')
    expect(wrapper.findAll('.project-card')).toHaveLength(2)
  })

  it('partial：指标接口失败时顶部降级条 + 基础卡降级渲染', async () => {
    apiMock.getGlobalOverview.mockRejectedValue(new Error('500'))
    const { wrapper } = await mountView()
    await flushPromises()
    expect(wrapper.attributes('data-state')).toBe('partial')
    expect(wrapper.find('.degrade-bar').text()).toContain('部分项目数据暂不可用')
    expect(wrapper.find('.dash-skeleton').exists()).toBe(false)
    expect(wrapper.findAll('.project-card')).toHaveLength(2)
    expect(wrapper.findAll('.project-card.is-degraded')).toHaveLength(2)
    // 审查口径：partial/整批失败时项目总数取权威列表长度，其余 KPI 才是 —
    expect(wrapper.find('[data-kpi="projects"] .kpi-value').text()).toBe('2')
  })

  it('partial：接口返回 partial:true 时同样走降级条，重试可恢复', async () => {
    apiMock.getGlobalOverview.mockResolvedValue(overviewOf({ projects: [], partial: true }))
    const { wrapper } = await mountView()
    await flushPromises()
    expect(wrapper.attributes('data-state')).toBe('partial')
    expect(wrapper.find('.degrade-bar').exists()).toBe(true)
    expect(wrapper.findAll('.project-card.is-degraded')).toHaveLength(2)

    apiMock.getGlobalOverview.mockResolvedValue(overviewOf())
    await wrapper.find('.degrade-retry').trigger('click')
    await flushPromises()
    expect(wrapper.attributes('data-state')).toBe('ready')
    expect(wrapper.find('.degrade-bar').exists()).toBe(false)
  })

  it('ready：KPI 四项 + 按最近活动倒序渲染卡片', async () => {
    const { wrapper } = await mountView()
    await flushPromises()
    expect(wrapper.attributes('data-state')).toBe('ready')
    expect(wrapper.find('[data-kpi="projects"] .kpi-value').text()).toBe('2')
    expect(wrapper.find('[data-kpi="rate"] .kpi-value').text()).toBe('80%')
    expect(wrapper.find('[data-kpi="failing"] .kpi-value').text()).toBe('1')
    expect(wrapper.find('[data-kpi="today"] .kpi-value').text()).toBe('5')
    expect(wrapper.find('.kpi-asof').text()).toContain('2026-10-03 12:00')
    expect(wrapper.find('.kpi-scope').exists()).toBe(true)

    const cards = wrapper.findAll('.project-card')
    expect(cards.map((card) => card.attributes('data-project-id'))).toEqual(['1', '2'])
    expect(cards[0].find('.ring-text').text()).toBe('80%')
    expect(cards[0].text()).toContain('成功')
    expect(cards[1].text()).toContain('失败')
  })

  it('汇总页可切换名称降序排列', async () => {
    const { wrapper } = await mountView()
    await flushPromises()
    expect(wrapper.findAll('.project-card').map((card) => card.attributes('data-project-id')))
      .toEqual(['1', '2'])

    await wrapper.find('.dash-sort .el-select__wrapper').trigger('click')
    await flushPromises()
    const option = [...document.body.querySelectorAll('.el-select-dropdown__item')]
      .find((item) => item.textContent.includes('名称降序'))
    option.dispatchEvent(new MouseEvent('click', { bubbles: true }))
    await flushPromises()

    expect(wrapper.findAll('.project-card').map((card) => card.attributes('data-project-id')))
      .toEqual(['2', '1'])
  })
})

describe('GlobalOverviewView 合并（accessible 权威 + 指标按 id 补齐）', () => {
  it('名称与管理权取 accessible，指标多余 id 不新增卡片', async () => {
    apiMock.getAccessibleProjects.mockResolvedValue(accessibleOf([
      {
        id: 1,
        name: '权威名称',
        environments: ['https://a.com'],
        role: 'owner',
        can_manage: true,
        can_download: true,
      },
    ]))
    apiMock.getGlobalOverview.mockResolvedValue(overviewOf({
      projects: [
        {
          id: 1,
          name: '指标名称',
          role: 'staff',
          can_manage: false,
          pass_count: 3,
          total_count: 4,
          activity_count: 6,
          last_activity_at: '2026-10-03T10:00:00+08:00',
          last_activity_status: 'success',
        },
        { id: 99, pass_count: 1, total_count: 1 },
      ],
    }))
    const { wrapper } = await mountView()
    await flushPromises()
    const cards = wrapper.findAll('.project-card')
    expect(cards).toHaveLength(1)
    expect(cards[0].text()).toContain('权威名称')
    expect(cards[0].text()).not.toContain('指标名称')
    expect(cards[0].find('.card-menu-trigger').exists()).toBe(true)
    expect(cards[0].find('.ring-text').text()).toBe('75%')
    expect(wrapper.find('[data-project-id="99"]').exists()).toBe(false)
  })

  it('缺指标的卡片单独降级，不影响其它卡片', async () => {
    apiMock.getGlobalOverview.mockResolvedValue(overviewOf({ projects: [metricRows()[0]] }))
    const { wrapper } = await mountView()
    await flushPromises()
    const cards = wrapper.findAll('.project-card')
    expect(cards[0].classes()).not.toContain('is-degraded')
    expect(cards[0].find('.ring-text').text()).toBe('80%')
    expect(cards[1].classes()).toContain('is-degraded')
    expect(cards[1].text()).toContain('指标暂不可用')
    expect(cards[1].find('.pass-rate-ring').exists()).toBe(false)
  })

  it('可访问项目先到先渲染基础卡，指标后到再补环', async () => {
    let resolveOverview
    apiMock.getGlobalOverview.mockReturnValue(new Promise((resolve) => { resolveOverview = resolve }))
    const { wrapper } = await mountView()
    await flushPromises()
    expect(wrapper.findAll('.project-card')).toHaveLength(2)
    expect(wrapper.findAll('.project-card.is-degraded')).toHaveLength(2)

    resolveOverview(overviewOf())
    await flushPromises()
    expect(wrapper.findAll('.project-card.is-degraded')).toHaveLength(0)
    expect(wrapper.findAll('.ring-text').map((node) => node.text())).toEqual(['80%', '0%'])
  })

  it('trend_omitted 时用灰点摘要替代趋势图', async () => {
    apiMock.getGlobalOverview.mockResolvedValue(overviewOf({
      projects: [{ id: 1, pass_count: 1, total_count: 2, activity_count: 2, trend_omitted: true }],
    }))
    const { wrapper } = await mountView()
    await flushPromises()
    const card = wrapper.find('[data-project-id="1"]')
    expect(card.find('.trend-omitted').exists()).toBe(true)
    expect(card.find('.trend-sparkline').exists()).toBe(false)
    expect(card.findAll('.omitted-dot')).toHaveLength(7)
  })
})

describe('GlobalOverviewView 搜索（300ms 防抖，KPI 恒全量）', () => {
  it('连续输入只发一次请求，两接口携带同一 keyword', async () => {
    const { wrapper } = await mountView()
    await flushPromises()
    apiMock.getAccessibleProjects.mockResolvedValue(accessibleOf([PROJECT_ROWS[0]]))
    apiMock.getGlobalOverview.mockResolvedValue(overviewOf({ projects: [metricRows()[0]] }))

    const input = wrapper.find('input[placeholder="搜索项目名称"]')
    await input.setValue('Al')
    await input.setValue('Alpha')
    await new Promise((resolve) => setTimeout(resolve, 120))
    expect(apiMock.getAccessibleProjects).toHaveBeenCalledTimes(1)

    await new Promise((resolve) => setTimeout(resolve, 260))
    await flushPromises()
    expect(apiMock.getAccessibleProjects).toHaveBeenCalledTimes(2)
    expect(apiMock.getAccessibleProjects).toHaveBeenLastCalledWith(
      { page_size: 100, page: 1, keyword: 'Alpha' },
      expect.objectContaining({ signal: expect.anything() }),
    )
    expect(apiMock.getGlobalOverview).toHaveBeenLastCalledWith(
      'Alpha',
      expect.objectContaining({ signal: expect.anything() }),
    )
    expect(wrapper.findAll('.project-card')).toHaveLength(1)
  })

  it('keyword 变化后 KPI 仍取接口全量值，不随命中数变化', async () => {
    const { wrapper } = await mountView()
    await flushPromises()
    const before = wrapper.findAll('.kpi-value').map((node) => node.text())
    expect(before).toEqual(['2', '80%', '1', '5'])

    apiMock.getAccessibleProjects.mockResolvedValue(accessibleOf([PROJECT_ROWS[0]]))
    apiMock.getGlobalOverview.mockResolvedValue(overviewOf({ projects: [metricRows()[0]], kpi: kpiOf() }))
    await wrapper.find('input[placeholder="搜索项目名称"]').setValue('Alpha')
    await new Promise((resolve) => setTimeout(resolve, 350))
    await flushPromises()

    expect(wrapper.findAll('.project-card')).toHaveLength(1)
    expect(wrapper.findAll('.kpi-value').map((node) => node.text())).toEqual(before)
  })
})

describe('GlobalOverviewView 卡片动作', () => {
  it('点卡片进入项目概览并写入最近访问', async () => {
    const { router, wrapper } = await mountView()
    await flushPromises()
    await wrapper.findAll('.project-card')[0].trigger('click')
    await flushPromises()
    expect(router.currentRoute.value.path).toBe('/ui-auto/projects/1/overview')
    expect(readRecent(USER_ID)[0]).toMatchObject({ id: 1, name: 'Alpha 项目' })
  })

  it('新建项目成功后消费响应 id 直达新项目概览并写入最近访问', async () => {
    const { router, wrapper } = await mountView()
    await flushPromises()
    await wrapper.find('.create-btn').trigger('click')
    await flushPromises()

    const overlay = findDialog(wrapper, '新建项目')
    expect(overlay).toBeTruthy()
    await overlay.find('input[placeholder="请输入项目名称"]').setValue('新项目')
    await overlay.find('.el-dialog__footer .el-button--primary').trigger('click')
    await flushPromises()

    expect(apiMock.createProject).toHaveBeenCalledWith({
      name: '新项目',
      environments: [],
      env_vars: {},
      ignore_https_errors: false,
    })
    expect(router.currentRoute.value.path).toBe('/ui-auto/projects/42/overview')
    expect(readRecent(USER_ID)[0]).toMatchObject({ id: 42, name: '新项目' })
  })

  it('B3：大屏 ⋯ 编辑跳转项目信息页（唯一入口，不再弹过渡对话框）', async () => {
    const { router, wrapper } = await mountView()
    await flushPromises()
    const items = await openCardMenu(wrapper)
    await items.find((item) => item.text().includes('编辑')).trigger('click')
    await flushPromises()

    expect(router.currentRoute.value.path).toBe('/ui-auto/projects/1/settings')
    expect(findDialog(wrapper, '编辑项目')).toBeUndefined()
  })

  it('删除：确认后调用接口并重新拉取大屏数据', async () => {
    const confirmSpy = vi.spyOn(ElMessageBox, 'confirm').mockResolvedValue('confirm')
    const successSpy = vi.spyOn(ElMessage, 'success').mockImplementation(() => {})
    const { wrapper } = await mountView()
    await flushPromises()
    expect(apiMock.getAccessibleProjects).toHaveBeenCalledTimes(1)

    const items = await openCardMenu(wrapper)
    await items.find((item) => item.text().includes('删除')).trigger('click')
    await flushPromises()

    expect(confirmSpy).toHaveBeenCalled()
    expect(apiMock.deleteProject).toHaveBeenCalledWith(1)
    expect(apiMock.getAccessibleProjects).toHaveBeenCalledTimes(2)
    confirmSpy.mockRestore()
    successSpy.mockRestore()
  })

  it('成员可管理项目业务，但看不到客户端下载入口', async () => {
    const { router, wrapper } = await mountView()
    await flushPromises()

    const card = wrapper.findAll('.project-card')[1]
    expect(card.find('.card-menu-trigger').exists()).toBe(true)
    expect(card.find('.card-download').exists()).toBe(false)
    expect(downloadMock.downloadClient).not.toHaveBeenCalled()
    expect(router.currentRoute.value.path).toBe('/ui-auto/overview')
  })

  it('下载过程中 loading，失败后恢复', async () => {
    let rejectDownload
    downloadMock.downloadClient.mockImplementationOnce(
      () => new Promise((resolve, reject) => { rejectDownload = reject })
    )
    const { wrapper } = await mountView()
    await flushPromises()
    const card = wrapper.findAll('.project-card')[0]

    await card.find('.card-download').trigger('click')
    await wrapper.vm.$nextTick()
    expect(card.find('.card-download').classes()).toContain('is-loading')

    rejectDownload(new Error('500 打包失败'))
    await flushPromises()
    expect(wrapper.findAll('.project-card')[0].find('.card-download').classes()).not.toContain('is-loading')
  })
})

describe('GlobalOverviewView 生命周期', () => {
  it('visibilitychange 可见时静默重取，不显示骨架', async () => {
    const { wrapper } = await mountView()
    await flushPromises()
    let resolveSecond
    apiMock.getAccessibleProjects.mockReturnValueOnce(new Promise((resolve) => { resolveSecond = resolve }))
    apiMock.getGlobalOverview.mockResolvedValueOnce(overviewOf())

    document.dispatchEvent(new Event('visibilitychange'))
    await flushPromises()

    expect(apiMock.getAccessibleProjects).toHaveBeenCalledTimes(2)
    expect(wrapper.find('.dash-skeleton').exists()).toBe(false)
    expect(wrapper.findAll('.project-card')).toHaveLength(2)

    resolveSecond(accessibleOf())
    await flushPromises()
  })

  it('切 keyword 后前一次搜索的迟到响应不写状态', async () => {
    const { wrapper } = await mountView()
    await flushPromises()
    const input = wrapper.find('input[placeholder="搜索项目名称"]')

    let resolveStaleOverview
    apiMock.getAccessibleProjects.mockResolvedValueOnce(accessibleOf([]))
    apiMock.getGlobalOverview.mockReturnValueOnce(new Promise((resolve) => { resolveStaleOverview = resolve }))
    await input.setValue('First')
    await new Promise((resolve) => setTimeout(resolve, 320))
    await flushPromises()

    apiMock.getAccessibleProjects.mockResolvedValueOnce(accessibleOf())
    apiMock.getGlobalOverview.mockResolvedValueOnce(overviewOf())
    await input.setValue('Second')
    await new Promise((resolve) => setTimeout(resolve, 320))
    await flushPromises()
    expect(wrapper.findAll('.project-card')).toHaveLength(2)
    expect(wrapper.findAll('.project-card.is-degraded')).toHaveLength(0)

    // 前一次搜索的指标迟到：代次已过期，不得把当前卡片打回降级态
    resolveStaleOverview(overviewOf({ projects: [] }))
    await flushPromises()
    expect(wrapper.findAll('.project-card')).toHaveLength(2)
    expect(wrapper.findAll('.project-card.is-degraded')).toHaveLength(0)
  })

  it('卸载时中止在途请求，迟到响应不写状态', async () => {
    let rejectAccessible
    apiMock.getAccessibleProjects.mockImplementationOnce(
      () => new Promise((resolve, reject) => { rejectAccessible = reject })
    )
    const { wrapper } = await mountView()
    await flushPromises()
    const config = apiMock.getAccessibleProjects.mock.calls[0][1]
    expect(config.signal.aborted).toBe(false)

    wrapper.unmount()
    expect(config.signal.aborted).toBe(true)
    rejectAccessible(Object.assign(new Error('canceled'), { code: 'ERR_CANCELED' }))
    await flushPromises()
    expect(wrapper.find('.project-card').exists()).toBe(false)
  })
})

describe('GlobalOverviewView 全量加载（accessible 跨页拉齐）', () => {
  const manyProjects = (count) => Array.from({ length: count }, (_, index) => ({
    id: index + 1,
    name: `批量项目 ${index + 1}`,
    environments: [],
    role: 'owner',
    can_manage: true,
    can_download: true,
    ignore_https_errors: false,
  }))

  // 后端单页上限 100：按 page/page_size 切片模拟真实分页
  const pagedAccessible = (rows, { failPage = 0 } = {}) => {
    apiMock.getAccessibleProjects.mockImplementation((params = {}) => {
      const page = params.page || 1
      if (failPage && page === failPage) {
        return Promise.reject(Object.assign(new Error('aborted'), { name: 'AbortError' }))
      }
      const start = (page - 1) * params.page_size
      return Promise.resolve(accessibleOf(rows.slice(start, start + params.page_size), rows.length))
    })
  }

  const metricOf = (id, overrides = {}) => ({
    id,
    pass_count: 10,
    total_count: 10,
    activity_count: 10,
    last_activity_at: '2026-10-03T10:00:00+08:00',
    last_activity_status: 'success',
    ...overrides,
  })

  it('101 个项目跨两页：翻页 2 次后 101 张卡并进入 ready', async () => {
    pagedAccessible(manyProjects(101))
    apiMock.getGlobalOverview.mockResolvedValue(overviewOf({
      projects: [metricOf(1)],
      kpi: kpiOf({ project_count: 101 }),
    }))
    const { wrapper } = await mountView()
    await flushPromises()

    expect(apiMock.getAccessibleProjects).toHaveBeenCalledTimes(2)
    expect(apiMock.getAccessibleProjects.mock.calls.map(([params]) => params.page)).toEqual([1, 2])
    expect(apiMock.getAccessibleProjects.mock.calls.every(([params]) => params.page_size === 100)).toBe(true)
    expect(apiMock.getAccessibleProjects.mock.calls.every(([, config]) => Boolean(config?.signal))).toBe(true)
    expect(wrapper.findAll('.project-card')).toHaveLength(101)
    expect(wrapper.find('[data-project-id="101"]').exists()).toBe(true)
    expect(wrapper.attributes('data-state')).toBe('ready')
  })

  it('第二页项目的指标按 id 正常合并', async () => {
    pagedAccessible(manyProjects(101))
    apiMock.getGlobalOverview.mockResolvedValue(overviewOf({
      projects: [metricOf(101, { pass_count: 3, total_count: 4, last_activity_status: 'failed' })],
      kpi: kpiOf({ project_count: 101 }),
    }))
    const { wrapper } = await mountView()
    await flushPromises()

    const lastCard = wrapper.find('[data-project-id="101"]')
    expect(lastCard.classes()).not.toContain('is-degraded')
    expect(lastCard.find('.ring-text').text()).toBe('75%')
    expect(lastCard.find('.card-foot-note').text()).toBe('3/4 通过')
    expect(wrapper.find('[data-project-id="1"]').classes()).toContain('is-degraded')
    expect(wrapper.findAll('.project-card')).toHaveLength(101)
  })

  it('翻页中切 keyword：旧页响应按代次丢弃，不写进新列表', async () => {
    const oldRows = Array.from({ length: 101 }, (_, index) => ({
      id: 1000 + index,
      name: `旧页项目 ${index + 1}`,
      environments: [],
      role: 'owner',
      can_manage: true,
      can_download: true,
    }))
    let resolvePageTwo
    apiMock.getAccessibleProjects.mockImplementation((params = {}) => {
      if (params.keyword === 'First') {
        if ((params.page || 1) === 1) {
          return Promise.resolve(accessibleOf(oldRows.slice(0, 100), oldRows.length))
        }
        return new Promise((resolve) => { resolvePageTwo = resolve })
      }
      if (params.keyword === 'Second') {
        return Promise.resolve(accessibleOf([{
          id: 777,
          name: '新页项目',
          environments: [],
          role: 'owner',
          can_manage: true,
          can_download: true,
        }], 1))
      }
      return Promise.resolve(accessibleOf())
    })
    const { wrapper } = await mountView()
    await flushPromises()
    expect(wrapper.findAll('.project-card')).toHaveLength(2)

    const input = wrapper.find('input[placeholder="搜索项目名称"]')
    await input.setValue('First')
    await new Promise((resolve) => setTimeout(resolve, 320))
    await flushPromises()
    expect(typeof resolvePageTwo).toBe('function')
    expect(wrapper.attributes('data-state')).toBe('loading')

    await input.setValue('Second')
    await new Promise((resolve) => setTimeout(resolve, 320))
    await flushPromises()
    expect(wrapper.attributes('data-state')).not.toBe('loading')
    expect(wrapper.findAll('.project-card')).toHaveLength(1)
    expect(wrapper.text()).toContain('新页项目')

    resolvePageTwo(accessibleOf(oldRows.slice(100), oldRows.length))
    await flushPromises()
    expect(wrapper.findAll('.project-card')).toHaveLength(1)
    expect(wrapper.text()).not.toContain('旧页项目')
  })

  it('后续页失败：第 2 页失败按非静默语义进 error，不渲染半成品列表', async () => {
    pagedAccessible(manyProjects(101), { failPage: 2 })
    apiMock.getGlobalOverview.mockResolvedValue(overviewOf({ projects: [metricOf(1)] }))
    const { wrapper } = await mountView()
    await flushPromises()

    expect(wrapper.attributes('data-state')).toBe('error')
    expect(wrapper.find('.dash-error').exists()).toBe(true)
    expect(wrapper.findAll('.project-card')).toHaveLength(0)
    expect(wrapper.find('.degrade-bar').exists()).toBe(false)
  })

  it('翻页途中卸载：第二页请求被 abort，迟到响应不写状态', async () => {
    const rows = manyProjects(101)
    let pageTwoConfig
    apiMock.getAccessibleProjects.mockImplementation((params = {}, config = {}) => {
      if ((params.page || 1) === 1) return Promise.resolve(accessibleOf(rows.slice(0, 100), rows.length))
      pageTwoConfig = config
      return new Promise(() => {})
    })
    const { wrapper } = await mountView()
    await flushPromises()
    expect(pageTwoConfig.signal.aborted).toBe(false)

    wrapper.unmount()
    expect(pageTwoConfig.signal.aborted).toBe(true)
    await flushPromises()
    expect(wrapper.findAll('.project-card')).toHaveLength(0)
  })
})

describe('GlobalOverviewView 失败语义（非静默 error / 静默保留旧卡）', () => {
  it('静默刷新失败：保留旧卡与旧指标，只挂降级条', async () => {
    const { wrapper } = await mountView()
    await flushPromises()
    expect(wrapper.findAll('.project-card')).toHaveLength(2)
    expect(wrapper.findAll('.ring-text').map((node) => node.text())).toEqual(['80%', '0%'])

    apiMock.getAccessibleProjects.mockRejectedValue(new Error('network'))
    apiMock.getGlobalOverview.mockRejectedValue(new Error('network'))
    document.dispatchEvent(new Event('visibilitychange'))
    await flushPromises()

    expect(wrapper.attributes('data-state')).toBe('partial')
    expect(wrapper.find('.degrade-bar').exists()).toBe(true)
    expect(wrapper.find('.dash-error').exists()).toBe(false)
    expect(wrapper.findAll('.project-card')).toHaveLength(2)
    expect(wrapper.findAll('.project-card.is-degraded')).toHaveLength(0)
  })

  it('搜索失败（非静默）：进 error，且不展示旧卡、不合并该轮指标', async () => {
    const { wrapper } = await mountView()
    await flushPromises()
    expect(wrapper.findAll('.project-card')).toHaveLength(2)

    apiMock.getAccessibleProjects.mockRejectedValue(new Error('network'))
    apiMock.getGlobalOverview.mockResolvedValue(overviewOf())
    await wrapper.find('input[placeholder="搜索项目名称"]').setValue('Alpha')
    await new Promise((resolve) => setTimeout(resolve, 350))
    await flushPromises()

    expect(wrapper.attributes('data-state')).toBe('error')
    expect(wrapper.find('.dash-error').exists()).toBe(true)
    expect(wrapper.find('.project-grid').exists()).toBe(false)
    expect(wrapper.findAll('.project-card')).toHaveLength(0)
    expect(wrapper.find('.degrade-bar').exists()).toBe(false)
  })

  it('手动重试失败（非静默）：已有旧卡也不降级保留，直接进 error', async () => {
    const { wrapper } = await mountView()
    await flushPromises()
    expect(wrapper.findAll('.project-card')).toHaveLength(2)

    apiMock.getAccessibleProjects.mockRejectedValue(new Error('network'))
    apiMock.getGlobalOverview.mockRejectedValue(new Error('network'))
    document.dispatchEvent(new Event('visibilitychange'))
    await flushPromises()
    expect(wrapper.find('.degrade-bar').exists()).toBe(true)

    await wrapper.find('.degrade-retry').trigger('click')
    await flushPromises()

    expect(wrapper.attributes('data-state')).toBe('error')
    expect(wrapper.find('.dash-error').exists()).toBe(true)
    expect(wrapper.findAll('.project-card')).toHaveLength(0)
    expect(wrapper.find('.degrade-bar').exists()).toBe(false)
  })
})

describe('GlobalOverviewView partial KPI', () => {
  it('partial:true 时只信任 project_count，其余 KPI 显示 — 且不出现暂无运行', async () => {
    apiMock.getGlobalOverview.mockResolvedValue(overviewOf({
      projects: [],
      partial: true,
      kpi: kpiOf({
        project_count: 2,
        pass_count: 0,
        total_count: 0,
        failing_projects: 0,
        today_activity_count: 0,
      }),
    }))
    const { wrapper } = await mountView()
    await flushPromises()

    expect(wrapper.attributes('data-state')).toBe('partial')
    expect(wrapper.find('[data-kpi="projects"] .kpi-value').text()).toBe('2')
    expect(wrapper.find('[data-kpi="rate"] .kpi-value').text()).toBe('—')
    expect(wrapper.find('[data-kpi="failing"] .kpi-value').text()).toBe('—')
    expect(wrapper.find('[data-kpi="today"] .kpi-value').text()).toBe('—')
    expect(wrapper.find('.kpi-bar').text()).not.toContain('暂无运行')
  })

  it('overview 整批失败（无 kpi）时项目总数回退权威列表长度，其余 KPI 为 —', async () => {
    accessibleOf([{ id: 1, name: '甲' }, { id: 2, name: '乙' }], 2)
    apiMock.getGlobalOverview.mockRejectedValueOnce(new Error('batch down'))
    const { wrapper } = await mountView()
    await flushPromises()

    const text = wrapper.find('.kpi-item[data-kpi="projects"] .kpi-value').text()
    expect(text).toBe('2')
    expect(wrapper.find('.kpi-item[data-kpi="rate"] .kpi-value').text()).toBe('—')
    expect(wrapper.find('.degrade-bar').exists()).toBe(true)
  })

  it('非 partial 时同口径 KPI 仍按真实值/暂无运行展示', async () => {
    apiMock.getGlobalOverview.mockResolvedValue(overviewOf({
      projects: [],
      kpi: kpiOf({ pass_count: 0, total_count: 0, failing_projects: 0, today_activity_count: 0 }),
    }))
    const { wrapper } = await mountView()
    await flushPromises()

    expect(wrapper.find('[data-kpi="rate"] .kpi-value').text()).toBe('暂无运行')
    expect(wrapper.find('[data-kpi="failing"] .kpi-value').text()).toBe('0')
    expect(wrapper.find('[data-kpi="today"] .kpi-value').text()).toBe('0')
  })
})

describe('GlobalOverviewView 时序与中间态（复审 2/3/4）', () => {
  const defer = () => {
    let resolve
    let reject
    const promise = new Promise((res, rej) => { resolve = res; reject = rej })
    return { promise, resolve, reject }
  }

  it('partial → 重试：accessible 先返回也不提前结束加载，旧 partial 占位零值不变成真实值', async () => {
    apiMock.getAccessibleProjects.mockResolvedValue(accessibleOf(PROJECT_ROWS, 2))
    apiMock.getGlobalOverview.mockResolvedValue(overviewOf({
      projects: [], partial: true,
      kpi: kpiOf({ pass_count: 0, total_count: 0, failing_projects: 0, today_activity_count: 0 }),
    }))
    const { wrapper } = await mountView()
    await flushPromises()
    expect(wrapper.find('[data-kpi="rate"] .kpi-value').text()).toBe('—')

    const pending = defer()
    apiMock.getGlobalOverview.mockReturnValue(pending.promise)
    wrapper.vm.reload()
    await flushPromises()

    expect(wrapper.find('.degrade-bar').exists()).toBe(true)
    expect(wrapper.attributes('data-state')).not.toBe('ready')
    expect(wrapper.find('[data-kpi="rate"] .kpi-value').text()).toBe('—')
    expect(wrapper.find('[data-kpi="failing"] .kpi-value').text()).toBe('—')
    expect(wrapper.find('[data-kpi="today"] .kpi-value').text()).toBe('—')

    pending.resolve(overviewOf())
    await flushPromises()
    expect(wrapper.find('[data-kpi="rate"] .kpi-value').text()).toBe('80%')
    wrapper.unmount()
  })

  it('ready → 重试：overview 未返回前保持整轮加载，不把旧指标并给新列表', async () => {
    apiMock.getAccessibleProjects.mockResolvedValue(accessibleOf(PROJECT_ROWS, 2))
    apiMock.getGlobalOverview.mockResolvedValue(overviewOf())
    const { wrapper } = await mountView()
    await flushPromises()
    expect(wrapper.attributes('data-state')).toBe('ready')

    const pending = defer()
    apiMock.getGlobalOverview.mockReturnValue(pending.promise)
    wrapper.vm.reload()
    await flushPromises()

    // overview 未返回前：降级条仍在、KPI 为 —，不出现旧指标/旧占位零值
    expect(wrapper.find('.degrade-bar').exists()).toBe(true)
    expect(wrapper.attributes('data-state')).toBe('partial')
    expect(wrapper.find('[data-kpi="rate"] .kpi-value').text()).toBe('—')
    expect(wrapper.find('[data-kpi="failing"] .kpi-value').text()).toBe('—')
    expect(wrapper.find('[data-kpi="today"] .kpi-value').text()).toBe('—')

    pending.resolve(overviewOf())
    await flushPromises()
    expect(wrapper.attributes('data-state')).toBe('ready')
    wrapper.unmount()
  })

  it('搜索有命中但 overview 整批失败：项目总数显示 — 而不是命中数', async () => {
    apiMock.getAccessibleProjects.mockResolvedValue(accessibleOf(PROJECT_ROWS, 2))
    apiMock.getGlobalOverview.mockResolvedValue(overviewOf())
    const { wrapper } = await mountView()
    await flushPromises()

    wrapper.vm.keyword = 'Alpha'
    apiMock.getGlobalOverview.mockRejectedValue(new Error('batch down'))
    wrapper.vm.reload()
    await flushPromises()

    expect(wrapper.find('[data-kpi="projects"] .kpi-value').text()).toBe('—')
    expect(wrapper.find('.project-card').exists()).toBe(true)
    wrapper.unmount()
  })

  it('有 keyword 且 overview 失败：统计 tooltip 与 KPI 同口径（不把命中数当全量）', async () => {
    apiMock.getAccessibleProjects.mockResolvedValue(accessibleOf([PROJECT_ROWS[0]], 1))
    apiMock.getGlobalOverview.mockRejectedValue(new Error('batch down'))
    const { wrapper } = await mountView()
    wrapper.vm.keyword = 'Alpha'
    wrapper.vm.reload()
    await flushPromises()

    expect(wrapper.find('[data-kpi="projects"] .kpi-value').text()).toBe('—')
    const tooltip = wrapper.findAllComponents({ name: 'ElTooltip' })
      .find((node) => String(node.props('content') || '').includes('你可访问'))?.props('content')
    expect(tooltip).not.toContain('1 个项目')
    expect(tooltip).toContain('暂不可知')
    wrapper.unmount()
  })

  it('无 keyword 且 overview 失败：tooltip 用权威列表长度（与 KPI 同源）', async () => {
    apiMock.getAccessibleProjects.mockResolvedValue(accessibleOf(PROJECT_ROWS, 2))
    apiMock.getGlobalOverview.mockRejectedValue(new Error('batch down'))
    const { wrapper } = await mountView()
    await flushPromises()

    const tooltip = wrapper.findAllComponents({ name: 'ElTooltip' })
      .find((node) => String(node.props('content') || '').includes('你可访问'))?.props('content')
    expect(tooltip).toBe('基于你可访问的 2 个项目')
    wrapper.unmount()
  })

  it('空项目集且 overview 失败：项目总数显示 0 而不是 —', async () => {
    apiMock.getAccessibleProjects.mockResolvedValue({ data: { results: [], total: 0 } })
    apiMock.getGlobalOverview.mockRejectedValue(new Error('batch down'))
    const { wrapper } = await mountView()
    await flushPromises()

    expect(wrapper.find('[data-kpi="projects"] .kpi-value').text()).toBe('0')
    wrapper.unmount()
  })

  it('第二趟请求尚未启动：旧搜索在防抖窗口内返回也不得写回', async () => {
    apiMock.getAccessibleProjects.mockResolvedValue(accessibleOf([PROJECT_ROWS[0]], 1))
    const first = defer()
    apiMock.getGlobalOverview.mockReturnValue(first.promise)
    const { wrapper } = await mountView()
    await flushPromises()

    await wrapper.find('.dash-search input').setValue('Alpha')  // 触发 @input，第二趟仅排程未发起
    first.resolve(overviewOf())  // 旧 overview 在 300ms 窗口内返回
    await flushPromises()

    // 旧 overview 被作废：指标区仍为空态（不是把旧指标写回来）
    expect(wrapper.find('.kpi-item[data-kpi="rate"] .kpi-value').text()).toBe('—')
    expect(wrapper.find('.kpi-item[data-kpi="failing"] .kpi-value').text()).toBe('—')
    wrapper.unmount()
  })
})

describe('GlobalOverviewView 性能完成标记', () => {
  const nextFrame = () => new Promise((resolve) => requestAnimationFrame(resolve))

  it('partial 响应不形成全量可用样本', async () => {
    const mark = vi.spyOn(performance, 'mark').mockImplementation(() => {})
    apiMock.getGlobalOverview.mockResolvedValue(overviewOf({ partial: true }))
    await mountView()
    await flushPromises()
    await nextFrame()
    await nextFrame()

    expect(mark).not.toHaveBeenCalledWith('global-overview:full-available')
  })

  it('等待绘制期间开始新代次后，旧代次不再打标', async () => {
    const mark = vi.spyOn(performance, 'mark').mockImplementation(() => {})
    const { wrapper } = await mountView()
    await flushPromises()

    apiMock.getAccessibleProjects.mockReturnValue(new Promise(() => {}))
    apiMock.getGlobalOverview.mockReturnValue(new Promise(() => {}))
    wrapper.vm.reload()
    await nextFrame()
    await nextFrame()

    expect(mark).not.toHaveBeenCalledWith('global-overview:full-available')
  })
})
