import { describe, expect, it } from 'vitest'
import { dates, parseDraft, seed, tasks, today } from './prismData'
import { projects, summary } from './projects'

describe('光域实验室隔离数据', () => {
  it('快照与原版同日，任务、项目及记录一一关联', () => {
    expect(today).toBe('2026-12-18')
    expect(new Set(tasks.map(t=>t.id)).size).toBe(tasks.length)
    for (const entry of seed()) {
      const t=tasks.find(task=>task.id===entry.task)
      expect(t.owner).toBe('我')
      expect(dates).toContain(entry.date)
      expect(projects.find(p=>p.code===t.project).stage).toBe(t.stage)
    }
  })
  it('规则预填只匹配唯一的本人任务', () => {
    expect(parseDraft('昨天 QA-1024 核验 1.5 小时')).toMatchObject({date:'2026-12-17',hours:1.5,task:'QA-1024-T1'})
    expect(parseDraft('QA-1024 与 QA-1025').task).toBeUndefined()
    expect(parseDraft('智能座舱交互终端').task).toBeFalsy()
    expect(parseDraft('无匹配').task).toBeUndefined()
  })
  it('记录快照互相隔离且不会改变任务完成率', () => {
    const before=summary(projects)
    const entries=seed()
    entries[0].hours=24
    entries.pop()
    expect(seed()[0].hours).toBe(1)
    expect(seed()).toHaveLength(entries.length+1)
    expect(summary(projects)).toEqual(before)
    expect(summary([]).percent).toBeNull()
  })
})
