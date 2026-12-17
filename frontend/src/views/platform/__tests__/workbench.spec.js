import { describe, expect, it } from 'vitest'
import { calendarDays, dateRange, dayKey, matchesWorkLogFilters, monthRange, offset, parseWorkText, stages, toDay } from '../workbench'

const today = '2026-11-24'
const projects = [
  { id: 1, name: '星河 · 业务中台', code: 'PRJ-2026-001' },
  { id: 2, name: '星河 · 结算门户', code: 'PRJ-2026-002' },
]
const tasks = [
  { id: 10, title: '合同指标一致性核对', project_id: 1, stage: 'configuration' },
  { id: 11, title: '合同指标一致性核对复核', project_id: 1, stage: 'configuration' },
]

describe('项目工作台日期与自然语言识别', () => {
  it('recognizes unambiguous project, stage, exact task, today, and decimal hours without saving', () => {
    const result = parseWorkText(
      '今天在星河 · 业务中台的配置项测试完成合同指标一致性核对，花了2.5小时。', projects, tasks, today,
    )
    expect(result).toMatchObject({
      projectId: '1', stage: 'configuration', taskId: '10', work_date: today,
      hours: '2.5', content: '今天在星河 · 业务中台的配置项测试完成合同指标一致性核对，花了2.5小时。',
      original: '今天在星河 · 业务中台的配置项测试完成合同指标一致性核对，花了2.5小时。',
    })
  })

  it('requires manual resolution when project, stage, date, or task is ambiguous', () => {
    const ambiguousProject = parseWorkText('今天在星河核对。', projects, tasks, today)
    expect(ambiguousProject.projectId).toBe('')

    const ambiguousTask = parseWorkText('今天在星河 · 业务中台的配置项测试完成合同指标一致性核对。', projects,
      [...tasks, { ...tasks[0], id: 12 }], today)
    expect(ambiguousTask.projectId).toBe('1')
    expect(ambiguousTask.taskId).toBe('')

    const ambiguousDate = parseWorkText('2026-11-23 和 2026-11-24 在星河核对。', projects, tasks, today)
    expect(ambiguousDate.work_date).toBe('')

    const ambiguousStage = parseWorkText('今天在星河的系统测试、验收测试做检查。', projects, tasks, today)
    expect(ambiguousStage.stage).toBe('')
    expect(ambiguousStage.taskId).toBe('')
  })

  it('accepts numbered project IDs and full-width dates and safely leaves invalid dates blank', () => {
    expect(parseWorkText('项目#1 2026年11月23日完成检查。', projects, [], today)).toMatchObject({
      projectId: '1', stage: 'project', taskId: 'none', work_date: '2026-11-23',
    })
    expect(parseWorkText('今天在星河 2026-02-30 检查。', projects, [], today).work_date).toBe('')
    expect(Object.values(stages)).toContain('靶场测试')
  })

  it('preserves the original while separating explicit results and does not invent missing outcomes', () => {
    const original = '今天做了合同核对；成果：已登记差异。'
    expect(parseWorkText(original, projects, tasks, today)).toMatchObject({
      original, content: '今天做了合同核对', outcome: '已登记差异。',
    })
    expect(parseWorkText('今天做了合同核对', projects, tasks, today).outcome).toBe('')
  })

  it('treats task-scoped records as outside the current view when the new record is unassociated', () => {
    const row = { project_id: 1, task_id: null, stage: 'project', person_id: 7, work_date: today }
    expect(matchesWorkLogFilters(row,
      { project: '1', task: '10', stage: '', start: '2026-11-01', end: '2026-11-30' }, 7,
    )).toBe(false)
    expect(matchesWorkLogFilters(row,
      { project: '1', task: '', stage: '', start: '2026-11-01', end: '2026-11-30' }, 7,
    )).toBe(true)
  })

  it('enumerates days including both endpoints and caps oversized ranges', () => {
    expect(dateRange('2024-02-28', '2024-03-01')).toEqual(['2024-02-28', '2024-02-29', '2024-03-01'])
    expect(dateRange('9999-12-30', '9999-12-31')).toHaveLength(2)
    expect(dateRange('2026-01-01', '2028-01-01')).toHaveLength(366)
  })

  it('builds Monday-first day, week, and complete month grids across year boundaries', () => {
    expect(monthRange(toDay('2026-11-24'))).toEqual({ start: '2026-11-01', end: '2026-11-30' })
    expect(calendarDays('2026-11-24', 'day')).toEqual(['2026-11-24'])
    expect(calendarDays('2026-11-24', 'week')).toEqual([
      '2026-11-23', '2026-11-24', '2026-11-25', '2026-11-26', '2026-11-27', '2026-11-28', '2026-11-29',
    ])
    const november = calendarDays('2026-11-24', 'month')
    expect(november).toHaveLength(42)
    expect(november).toContain('2026-11-01')
    expect(november).toContain('2026-11-30')
    expect(dayKey(offset(toDay('2026-12-31'), 1))).toBe('2027-01-01')
  })
})
