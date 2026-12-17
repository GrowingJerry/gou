import { computed, ref, watch } from 'vue'

import { getAccessibleProjects, getGlobalOverview } from '@/api/project'
import { normalizeKpi } from '@/utils/dashboardMerge'
import { usePageLifecycle } from '@/composables/usePageLifecycle'
import { useUserStore } from '@/stores/user'

export const OVERVIEW_PAGE_SIZE = 100
export const OVERVIEW_MAX_PAGES = 60
const SEARCH_DEBOUNCE = 300

export class OverviewSnapshotError extends Error {
  constructor(code, message) {
    super(message)
    this.code = code
  }
}

export function useGlobalOverviewData({ onAccessible, onComplete } = {}) {
  const userStore = useUserStore()
  const life = usePageLifecycle()

  const keyword = ref('')
  const projects = ref([])
  const metrics = ref([])
  const kpi = ref(null)
  const asOf = ref('')
  const partial = ref(false)
  const kpiPartial = ref(false)
  const loading = ref(true)
  const awaitingMetrics = ref(true)
  const loadError = ref(false)
  const errorKind = ref('initial')
  const stale = ref(false)
  const accessibleLoaded = ref(false)
  const snapshot = ref(null)
  const permissionGeneration = ref(0)

  let searchTimer = null

  const currentUserId = () => userStore.user?.id ?? null
  const isCurrent = (generation, keywordAtStart, context) => (
    !life.isStale(generation)
    && keyword.value === keywordAtStart
    && currentUserId() === context.userId
    && permissionGeneration.value === context.permissionContext
  )

  const fetchAccessibleAll = async (params, signal, generation, keywordAtStart, context) => {
    const rows = []
    const seen = new Set()
    let expectedTotal = null

    for (let page = 1; page <= OVERVIEW_MAX_PAGES; page += 1) {
      const res = await getAccessibleProjects({ ...params, page }, { signal })
      if (!isCurrent(generation, keywordAtStart, context)) return null
      const pageRows = Array.isArray(res?.data?.results) ? res.data.results : null
      const total = Number(res?.data?.total)
      if (!pageRows || !Number.isInteger(total) || total < 0) {
        throw new OverviewSnapshotError('invalid_page', '项目分页响应缺少有效 results/total')
      }
      if (expectedTotal !== null && total !== expectedTotal) {
        throw new OverviewSnapshotError('total_mismatch', '项目总数在分页加载期间发生变化')
      }
      expectedTotal = total
      if (pageRows.length > OVERVIEW_PAGE_SIZE) {
        throw new OverviewSnapshotError('invalid_page', '项目分页超过约定的单页上限')
      }
      if (!pageRows.length && seen.size !== expectedTotal) {
        throw new OverviewSnapshotError('early_empty_page', '项目分页提前结束，完整集合未拉齐')
      }

      rows.push(...pageRows)
      for (const row of pageRows) {
        const id = Number(row?.id)
        if (!Number.isInteger(id) || id <= 0) {
          throw new OverviewSnapshotError('invalid_project_id', '项目集合包含无效 ID')
        }
        if (seen.has(id)) {
          throw new OverviewSnapshotError('duplicate_project_id', `项目集合包含重复 ID：${id}`)
        }
        seen.add(id)
      }
      if (seen.size > expectedTotal || rows.length !== seen.size) {
        throw new OverviewSnapshotError('total_mismatch', '项目完整集合与服务端 total 不一致')
      }
      if (seen.size === expectedTotal) return rows
      if (pageRows.length < OVERVIEW_PAGE_SIZE) {
        throw new OverviewSnapshotError('total_mismatch', '项目末页数量与服务端 total 不一致')
      }
    }
    throw new OverviewSnapshotError('incomplete_snapshot', '达到分页安全上限，项目完整集合仍未拉齐')
  }

  const captureView = () => ({
    projects: projects.value,
    metrics: metrics.value,
    kpi: kpi.value,
    asOf: asOf.value,
    partial: partial.value,
    kpiPartial: kpiPartial.value,
    accessibleLoaded: accessibleLoaded.value,
    snapshot: snapshot.value,
  })

  const restoreStale = (previous, generation, error) => {
    projects.value = previous.projects
    metrics.value = previous.metrics
    kpi.value = previous.kpi
    asOf.value = previous.asOf
    partial.value = true
    kpiPartial.value = previous.kpiPartial
    accessibleLoaded.value = previous.accessibleLoaded
    snapshot.value = previous.snapshot
    stale.value = true
    loadError.value = false
    loading.value = false
    awaitingMetrics.value = false
    return { status: 'stale', generation, error }
  }

  const load = async ({ silent = false } = {}) => {
    const generation = life.begin()
    const { signal } = life.newController()
    const keywordAtStart = keyword.value
    const kw = keywordAtStart.trim()
    const context = { userId: currentUserId(), permissionContext: permissionGeneration.value }
    const hadSnapshot = Boolean(snapshot.value || projects.value.length)
    const keepOnFailure = silent && hadSnapshot
    const previous = captureView()
    if (!silent) {
      loading.value = true
      loadError.value = false
      stale.value = false
      snapshot.value = null
      metrics.value = []
      kpi.value = null
      asOf.value = ''
      partial.value = true
      kpiPartial.value = false
    }
    accessibleLoaded.value = false
    awaitingMetrics.value = true
    const params = { page_size: OVERVIEW_PAGE_SIZE }
    if (kw) params.keyword = kw

    const accessiblePromise = fetchAccessibleAll(
      params, signal, generation, keywordAtStart, context,
    ).then((rows) => {
      if (rows === null || !isCurrent(generation, keywordAtStart, context)) return rows
      projects.value = rows
      accessibleLoaded.value = true
      loadError.value = false
      loading.value = false
      if (!silent) onAccessible?.({ generation, context })
      return rows
    })

    const [accessibleResult, overviewResult] = await Promise.allSettled([
      accessiblePromise,
      getGlobalOverview(kw, { signal }),
    ])
    if (!isCurrent(generation, keywordAtStart, context)) return { status: 'stale', generation }
    awaitingMetrics.value = false

    if (accessibleResult.status === 'rejected') {
      if (keepOnFailure) return restoreStale(previous, generation, accessibleResult.reason)
      projects.value = []
      metrics.value = []
      kpi.value = null
      kpiPartial.value = false
      asOf.value = ''
      accessibleLoaded.value = false
      snapshot.value = null
      errorKind.value = hadSnapshot ? 'manual' : 'initial'
      loadError.value = true
      loading.value = false
      return { status: 'error', generation, error: accessibleResult.reason }
    }

    const overviewFailed = overviewResult.status === 'rejected'
    const data = overviewFailed ? null : overviewResult.value?.data || null
    const overviewPartial = overviewFailed || data?.partial === true
    if (keepOnFailure && overviewPartial) {
      return restoreStale(previous, generation, overviewResult.reason || data)
    }

    stale.value = false
    if (!overviewFailed) {
      metrics.value = Array.isArray(data?.projects) ? data.projects : []
      kpi.value = normalizeKpi(data?.kpi)
      kpiPartial.value = data?.partial === true
      asOf.value = data?.as_of || ''
      partial.value = kpiPartial.value
    } else {
      metrics.value = []
      kpi.value = null
      kpiPartial.value = false
      asOf.value = ''
      partial.value = true
    }
    loading.value = false
    snapshot.value = {
      generation,
      keyword: keywordAtStart,
      userId: context.userId,
      permissionContext: context.permissionContext,
      projects: projects.value,
      metrics: metrics.value,
      kpi: kpi.value,
      asOf: asOf.value,
      completedAt: Date.now(),
    }
    if (silent) onAccessible?.({ generation, context })
    if (!partial.value) onComplete?.({ generation, context, partial: false })
    return { status: 'success', generation, partial: partial.value }
  }

  const reload = () => load()

  const onKeywordInput = () => {
    life.begin()
    life.newController()
    clearTimeout(searchTimer)
    searchTimer = setTimeout(() => {
      searchTimer = null
      load()
    }, SEARCH_DEBOUNCE)
  }

  const invalidatePermissionContext = () => {
    permissionGeneration.value += 1
    snapshot.value = null
    life.begin()
    life.newController()
  }

  watch(currentUserId, (next, previous) => {
    if (previous !== undefined && next !== previous) invalidatePermissionContext()
  })
  life.onDispose(() => clearTimeout(searchTimer))

  const degradeText = computed(() => (
    stale.value ? '刷新失败，当前展示上次成功快照，数据可能已过期' : '部分项目数据暂不可用'
  ))
  const errorText = computed(() => (
    errorKind.value === 'manual' ? '搜索或刷新失败，请重试' : '项目数据加载失败，请重试'
  ))

  return {
    keyword,
    projects,
    metrics,
    kpi,
    asOf,
    partial,
    kpiPartial,
    loading,
    awaitingMetrics,
    loadError,
    stale,
    accessibleLoaded,
    snapshot,
    degradeText,
    errorText,
    load,
    reload,
    onKeywordInput,
    invalidatePermissionContext,
    fetchAccessibleAll,
    life,
  }
}
