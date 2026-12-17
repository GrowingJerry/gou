import { describe, expect, it } from 'vitest'

import {
  mergeProjects, normalizeKpi, overallPassRate, passRateOf, sortByLastActivity, sortProjects, toCount,
} from '../dashboardMerge'

const accessibleRows = () => ([
  {
    id: 1,
    name: 'Alpha 项目',
    environments: ['https://a.com'],
    ignore_https_errors: true,
    role: 'owner',
    can_manage: true,
    can_download: true,
  },
  {
    id: 2,
    name: 'Beta 项目',
    environments: [],
    role: 'member',
    can_manage: false,
    can_download: true,
  },
])

describe('dashboardMerge 计数归一', () => {
  it('非数值/负数/小数一律归一为安全整数 0 基', () => {
    expect(toCount(undefined)).toBe(0)
    expect(toCount('12')).toBe(12)
    expect(toCount(-3)).toBe(0)
    expect(toCount(2.8)).toBe(2)
    expect(toCount('abc')).toBe(0)
  })
})

describe('dashboardMerge 合并（accessible 权威 + 指标按 id 补齐）', () => {
  it('名称/角色/管理权/基础信息取 accessible，指标只补计数与最近活动', () => {
    const cards = mergeProjects(accessibleRows(), [{
      id: 1,
      name: '指标里的错误名称',
      role: 'staff',
      can_manage: false,
      pass_count: 8,
      total_count: 10,
      fail_count: 2,
      blocked_count: 0,
      activity_count: 12,
      last_activity_at: '2026-10-01T10:00:00+08:00',
      last_activity_status: 'failed',
      trend: [{ date: '2026-10-01', pass_count: 8, total_count: 10, activity_count: 12 }],
    }])

    expect(cards).toHaveLength(2)
    const alpha = cards[0]
    expect(alpha.name).toBe('Alpha 项目')
    expect(alpha.role).toBe('owner')
    expect(alpha.canManage).toBe(true)
    expect(alpha.environments).toEqual(['https://a.com'])
    expect(alpha.ignoreHttpsErrors).toBe(true)
    expect(alpha.hasMetrics).toBe(true)
    expect(alpha.passCount).toBe(8)
    expect(alpha.totalCount).toBe(10)
    expect(alpha.failCount).toBe(2)
    expect(alpha.activityCount).toBe(12)
    expect(alpha.lastActivityStatus).toBe('failed')
    expect(alpha.trend).toHaveLength(1)
  })

  it('指标缺失的卡片标记降级态且计数为 0', () => {
    const cards = mergeProjects(accessibleRows(), [{
      id: 1, pass_count: 8, total_count: 10, activity_count: 12,
    }])
    const beta = cards.find((card) => card.id === 2)
    expect(beta.hasMetrics).toBe(false)
    expect(beta.totalCount).toBe(0)
    expect(beta.activityCount).toBe(0)
  })

  it('指标里多余的 id 被忽略，不新增卡片', () => {
    const cards = mergeProjects(accessibleRows(), [
      { id: 1, total_count: 3 },
      { id: 99, total_count: 5 },
      { id: null, total_count: 7 },
    ])
    expect(cards.map((card) => card.id)).toEqual([1, 2])
  })

  it('trend_omitted 与 trend 数组按指标原样透出', () => {
    const [alpha] = mergeProjects([accessibleRows()[0]], [{ id: 1, trend_omitted: true }])
    expect(alpha.trendOmitted).toBe(true)
    expect(alpha.trend).toEqual([])
  })
})

describe('dashboardMerge 排序（最近活动倒序，空值排后）', () => {
  const cards = [
    { id: 1, lastActivityAt: '2026-10-01T09:00:00+08:00' },
    { id: 2, lastActivityAt: null },
    { id: 3, lastActivityAt: '2026-10-02T09:00:00+08:00' },
    { id: 4, lastActivityAt: '2026-10-01T09:00:00+08:00' },
    { id: 5, lastActivityAt: '' },
  ]

  it('活动时间倒序，空值/非法值排在最后，同刻 id 倒序', () => {
    expect(sortByLastActivity(cards).map((card) => card.id)).toEqual([3, 4, 1, 5, 2])
  })

  it('不修改入参数组（纯函数）', () => {
    const source = [...cards]
    sortByLastActivity(source)
    expect(source.map((card) => card.id)).toEqual([1, 2, 3, 4, 5])
  })
})

describe('dashboardMerge 项目多口径排序', () => {
  const cards = [
    { id: 1, name: '项目 10', updatedAt: '2026-10-01T09:00:00+08:00', lastActivityAt: null },
    { id: 2, name: '项目 2', updatedAt: '2026-10-03T09:00:00+08:00', lastActivityAt: '2026-10-02T09:00:00+08:00' },
    { id: 3, name: 'Alpha', updatedAt: null, lastActivityAt: '2026-10-01T09:00:00+08:00' },
  ]

  it('默认保持最近活动排序，最近更新将空时间排后', () => {
    expect(sortProjects(cards).map((card) => card.id)).toEqual([2, 3, 1])
    expect(sortProjects(cards, 'updated').map((card) => card.id)).toEqual([2, 1, 3])
  })

  it('名称支持升降序且数字按自然顺序排列', () => {
    expect(sortProjects(cards, 'name-asc').map((card) => card.id)).toEqual([2, 1, 3])
    expect(sortProjects(cards, 'name-desc').map((card) => card.id)).toEqual([3, 1, 2])
  })
})

describe('dashboardMerge 通过率与 KPI 派生', () => {
  it('通过率四舍五入；无终态结果返回 null 而不是 0%', () => {
    expect(passRateOf(1, 3)).toBe(33)
    expect(passRateOf(8, 10)).toBe(80)
    expect(passRateOf(0, 0)).toBeNull()
    expect(passRateOf(5, 0)).toBeNull()
  })

  it('KPI 归一为五字段；空响应返回 null', () => {
    expect(normalizeKpi(null)).toBeNull()
    expect(normalizeKpi({
      project_count: 4,
      pass_count: 11,
      total_count: 20,
      failing_projects: 2,
      today_activity_count: 7,
    })).toEqual({
      projectCount: 4,
      passCount: 11,
      totalCount: 20,
      failingProjects: 2,
      todayActivityCount: 7,
    })
  })

  it('整体通过率取 KPI 的原始通过/总数；总数 0 返回 null', () => {
    expect(overallPassRate(normalizeKpi({ pass_count: 3, total_count: 4 }))).toBe(75)
    expect(overallPassRate(normalizeKpi({ pass_count: 0, total_count: 0 }))).toBeNull()
    expect(overallPassRate(null)).toBeNull()
  })
})
