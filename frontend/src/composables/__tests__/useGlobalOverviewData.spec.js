import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { enableAutoUnmount, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { h } from 'vue'

import { getAccessibleProjects, getGlobalOverview } from '@/api/project'
import {
  OVERVIEW_MAX_PAGES, useGlobalOverviewData,
} from '@/composables/useGlobalOverviewData'

vi.mock('@/api/project', () => ({
  getAccessibleProjects: vi.fn(),
  getGlobalOverview: vi.fn(),
}))

enableAutoUnmount(afterEach)

const projectRows = (count, offset = 0) => Array.from({ length: count }, (_, index) => ({
  id: offset + index + 1,
  name: `项目${offset + index + 1}`,
}))

const pageOf = (rows, total = rows.length) => ({ data: { results: rows, total } })

const setup = () => {
  let data
  mount({
    setup() {
      data = useGlobalOverviewData()
      return () => h('div')
    },
  })
  return data
}

const fetchAll = (data) => data.fetchAccessibleAll(
  { page_size: 100 }, new AbortController().signal, 0, '',
  { userId: null, permissionContext: 0 },
)

const mockPages = (pages, total) => {
  getAccessibleProjects.mockImplementation(({ page }) => {
    const rows = pages[page - 1] || []
    return Promise.resolve(pageOf(rows, total))
  })
}

describe('useGlobalOverviewData 完整快照', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
    getGlobalOverview.mockResolvedValue({
      data: { projects: [], kpi: { project_count: 0 }, as_of: '2026-10-29T00:00:00Z' },
    })
  })

  it('空集与 101/500 项均按 total 和完整 ID 集拉齐', async () => {
    const data = setup()
    mockPages([[]], 0)
    expect(await fetchAll(data)).toEqual([])

    mockPages([projectRows(100), projectRows(1, 100)], 101)
    expect((await fetchAll(data)).map((row) => row.id)).toHaveLength(101)

    mockPages(Array.from({ length: 5 }, (_, index) => projectRows(100, index * 100)), 500)
    expect((await fetchAll(data)).map((row) => row.id)).toHaveLength(500)
  })

  it('重复 ID 即使数量吻合也失败，不返回半成品', async () => {
    const data = setup()
    mockPages([[{ id: 1, name: '甲' }, { id: 1, name: '甲副本' }]], 2)
    await expect(fetchAll(data)).rejects.toMatchObject({ code: 'duplicate_project_id' })
  })

  it('total 跨页漂移与提前空页均失败', async () => {
    const data = setup()
    getAccessibleProjects
      .mockResolvedValueOnce(pageOf(projectRows(100), 101))
      .mockResolvedValueOnce(pageOf(projectRows(1, 100), 102))
    await expect(fetchAll(data)).rejects.toMatchObject({ code: 'total_mismatch' })

    mockPages([projectRows(100), []], 101)
    await expect(fetchAll(data)).rejects.toMatchObject({ code: 'early_empty_page' })
  })

  it('上限页正常完成算成功，超过上限仍未拉齐报 incomplete_snapshot', async () => {
    const data = setup()
    mockPages(Array.from({ length: OVERVIEW_MAX_PAGES }, (_, index) => projectRows(100, index * 100)), 6000)
    expect(await fetchAll(data)).toHaveLength(6000)

    mockPages(Array.from({ length: OVERVIEW_MAX_PAGES }, (_, index) => projectRows(100, index * 100)), 6001)
    await expect(fetchAll(data)).rejects.toMatchObject({ code: 'incomplete_snapshot' })
  })

  it('成功快照只保留同代次数据，权限代次变化后迟到结果丢弃', async () => {
    const data = setup()
    let resolvePage
    getAccessibleProjects.mockReturnValue(new Promise((resolve) => { resolvePage = resolve }))
    const pending = data.load()
    data.invalidatePermissionContext()
    resolvePage(pageOf(projectRows(1), 1))

    await expect(pending).resolves.toMatchObject({ status: 'stale' })
    expect(data.projects.value).toEqual([])
    expect(data.snapshot.value).toBeNull()
  })

  it('静默失败保留上次快照并提示过期，手动失败不复用旧快照', async () => {
    const data = setup()
    mockPages([projectRows(1)], 1)
    await expect(data.load()).resolves.toMatchObject({ status: 'success' })
    const previous = data.snapshot.value
    expect(previous.projects).toHaveLength(1)
    expect(previous.permissionContext).toBe(0)

    getAccessibleProjects.mockRejectedValue(new Error('offline'))
    await expect(data.load({ silent: true })).resolves.toMatchObject({ status: 'stale' })
    expect(data.snapshot.value).toBe(previous)
    expect(data.projects.value).toHaveLength(1)
    expect(data.degradeText.value).toContain('上次成功快照')

    await expect(data.load()).resolves.toMatchObject({ status: 'error' })
    expect(data.snapshot.value).toBeNull()
    expect(data.errorText.value).toBe('搜索或刷新失败，请重试')
  })

  it('静默 accessible 成功但 overview 失败时完整恢复旧快照', async () => {
    const data = setup()
    mockPages([projectRows(1)], 1)
    getGlobalOverview.mockResolvedValue({
      data: {
        projects: [{ id: 1, name: '旧指标' }],
        kpi: { project_count: 1 },
        as_of: '2026-10-29T01:00:00Z',
      },
    })
    await data.load()
    const previous = data.snapshot.value
    const oldMetrics = data.metrics.value
    const oldKpi = data.kpi.value
    const oldAsOf = data.asOf.value

    mockPages([projectRows(1), projectRows(1, 1)], 2)
    getGlobalOverview.mockRejectedValue(new Error('overview offline'))
    await expect(data.load({ silent: true })).resolves.toMatchObject({ status: 'stale' })

    expect(data.projects.value).toHaveLength(1)
    expect(data.metrics.value).toBe(oldMetrics)
    expect(data.kpi.value).toBe(oldKpi)
    expect(data.asOf.value).toBe(oldAsOf)
    expect(data.snapshot.value).toBe(previous)
    expect(data.accessibleLoaded.value).toBe(true)
    expect(data.awaitingMetrics.value).toBe(false)
    expect(data.degradeText.value).toContain('上次成功快照')
  })

  it('静默 overview partial 同样按失败处理，不提交新 partial 快照', async () => {
    const data = setup()
    mockPages([projectRows(1)], 1)
    await data.load()
    const previous = data.snapshot.value

    mockPages([projectRows(1), projectRows(1, 1)], 2)
    getGlobalOverview.mockResolvedValue({
      data: { partial: true, projects: [], kpi: { project_count: 2 }, as_of: 'new' },
    })
    await expect(data.load({ silent: true })).resolves.toMatchObject({ status: 'stale' })
    expect(data.snapshot.value).toBe(previous)
    expect(data.projects.value).toHaveLength(1)
    expect(data.asOf.value).not.toBe('new')
    expect(data.accessibleLoaded.value).toBe(true)
  })
})
