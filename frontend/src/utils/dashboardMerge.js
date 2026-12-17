// US-NAV-02 B2：大屏汇总的纯函数归并层。
// 可访问项目列表是权威（名称/角色/管理权/基础信息），/ui/overview/ 只按 id 补指标；
// 指标侧多余的 id 一律忽略，缺失指标的卡片由 hasMetrics=false 标记为降级态。

const isProjectId = (value) => {
  const id = Number(value)
  return Number.isFinite(id) && id > 0
}

export const toCount = (value) => {
  const parsed = Number(value)
  return Number.isFinite(parsed) ? Math.max(0, Math.trunc(parsed)) : 0
}

const parseTime = (value) => {
  if (!value) return null
  const ts = Date.parse(String(value))
  return Number.isFinite(ts) ? ts : null
}

export function mergeProjects(projects = [], metrics = []) {
  const metricById = new Map()
  ;(Array.isArray(metrics) ? metrics : []).forEach((row) => {
    const id = Number(row?.id)
    if (!isProjectId(id) || metricById.has(id)) return
    metricById.set(id, row || {})
  })

  const seen = new Set()
  const cards = []
  ;(Array.isArray(projects) ? projects : []).forEach((row) => {
    const id = Number(row?.id)
    if (!isProjectId(id) || seen.has(id)) return
    seen.add(id)
    const metric = metricById.get(id)
    cards.push({
      id,
      name: String(row.name || ''),
      updatedAt: row.updated_at || null,
      environments: Array.isArray(row.environments) ? row.environments : [],
      ignoreHttpsErrors: row.ignore_https_errors === true,
      role: String(row.role || ''),
      canManage: row.can_manage === true,
      canDownload: row.can_download !== false,
      hasMetrics: Boolean(metric),
      passCount: toCount(metric?.pass_count),
      totalCount: toCount(metric?.total_count),
      failCount: toCount(metric?.fail_count),
      blockedCount: toCount(metric?.blocked_count),
      activityCount: toCount(metric?.activity_count),
      lastActivityAt: metric?.last_activity_at || null,
      lastActivityStatus: String(metric?.last_activity_status || ''),
      trend: Array.isArray(metric?.trend) ? metric.trend : [],
      trendOmitted: metric?.trend_omitted === true,
    })
  })
  return cards
}

// 最近活动倒序；无活动的卡片排后；同刻按 id 倒序，保证结果稳定可断言
export function sortByLastActivity(cards = []) {
  return [...(Array.isArray(cards) ? cards : [])].sort((a, b) => {
    const left = parseTime(a?.lastActivityAt)
    const right = parseTime(b?.lastActivityAt)
    if (left === null && right === null) return Number(b?.id || 0) - Number(a?.id || 0)
    if (left === null) return 1
    if (right === null) return -1
    if (left !== right) return right - left
    return Number(b?.id || 0) - Number(a?.id || 0)
  })
}

export function sortProjects(cards = [], mode = 'recent') {
  if (mode === 'recent') return sortByLastActivity(cards)
  if (mode === 'updated') {
    return [...(Array.isArray(cards) ? cards : [])].sort((a, b) => {
      const left = parseTime(a?.updatedAt)
      const right = parseTime(b?.updatedAt)
      if (left === null && right === null) return Number(b?.id || 0) - Number(a?.id || 0)
      if (left === null) return 1
      if (right === null) return -1
      if (left !== right) return right - left
      return Number(b?.id || 0) - Number(a?.id || 0)
    })
  }
  const direction = mode === 'name-desc' ? -1 : 1
  return [...(Array.isArray(cards) ? cards : [])].sort((a, b) => {
    const compared = String(a?.name || '').localeCompare(
      String(b?.name || ''), 'zh-CN', { numeric: true, sensitivity: 'base' },
    )
    if (compared !== 0) return compared * direction
    return Number(a?.id || 0) - Number(b?.id || 0)
  })
}

// 通过率派生：无终态结果返回 null（由调用方显示「暂无运行」而不是 0%）
export function passRateOf(passCount, totalCount) {
  const total = toCount(totalCount)
  if (total <= 0) return null
  return Math.round((toCount(passCount) / total) * 100)
}

export function normalizeKpi(raw) {
  if (!raw || typeof raw !== 'object') return null
  return {
    projectCount: toCount(raw.project_count),
    passCount: toCount(raw.pass_count),
    totalCount: toCount(raw.total_count),
    failingProjects: toCount(raw.failing_projects),
    todayActivityCount: toCount(raw.today_activity_count),
  }
}

export function overallPassRate(kpi) {
  if (!kpi) return null
  return passRateOf(kpi.passCount, kpi.totalCount)
}
