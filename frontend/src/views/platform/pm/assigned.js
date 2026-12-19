import { canWrite, ownsTask } from './access'
import { workStage } from '../pmRoutes'

const blocked = new Set(['COMPLETED', 'CANCELLED'])
const rank = row => row.status === 'in_progress' ? 0 : row.stage === 'project' ? 3 : row.planned ? 2 : 1

function sorted(rows) {
  const unique = new Map()
  for (const row of rows) {
    if (!row.id || !row.project_id || !['pending', 'in_progress'].includes(row.status)) continue
    const key = JSON.stringify([String(row.project_id), String(row.id)])
    unique.set(key, { ...row, key })
  }
  return [...unique.values()].sort((a, b) => rank(a) - rank(b)
    || (a.due_at || '9999').localeCompare(b.due_at || '9999')
    || Number(a.project_id) - Number(b.project_id))
}

// 工作记录待办另有来源与去重规则。这里仅展示本人负责的未完成交付任务。
export function assignedProjects(projects, actor) {
  const rows = []
  for (const project of projects) {
    if (!canWrite(actor, project)) continue
    const stages = new Map((project.stages || []).map(s => [s.id, s]))
    for (const task of project.tasks || []) {
      if (!ownsTask(actor, task) || !task.canRecord || !task.applicable) continue
      const stage = stages.get(task.stageId)
      if (task.stageId && (!stage?.applicable || blocked.has(stage.status))) continue
      rows.push({ id:task.id, project_id:project.id, project_name:project.name, title:task.title,
        status:({ TODO:'pending', IN_PROGRESS:'in_progress' })[task.status],
        due_at:task.due, planned:stage?.status === 'PLANNED', stage:workStage(stage?.key), stageId:task.stageId })
    }
  }
  return sorted(rows)
}

export function assignedWorkspace(data, userId, projectId, stageKey) {
  const writable = new Set(data.writable_project_ids)
  const projects = new Map(data.projects.map(p => [p.id, p]))
  const rows = []
  for (const task of data.pm_tasks || []) {
    if (!userId || task.person_id !== userId || !task.can_record || !writable.has(task.project_id)) continue
    if (projectId && String(task.project_id) !== projectId) continue
    if (stageKey && task.stage !== stageKey) continue
    const project = projects.get(task.project_id)
    if (!project || project.archived) continue
    const stage = project.delivery_stages?.find(s => s.key === task.stage)
    if (task.stage !== 'project' && (!stage?.applicable || blocked.has(stage.status))) continue
    rows.push({ ...task, planned:stage?.status === 'PLANNED' })
  }
  return sorted(rows)
}
