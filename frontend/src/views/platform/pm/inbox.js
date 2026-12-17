import { canWrite } from './access'

const states = {pending:'pending', TODO:'pending', doing:'doing', in_progress:'doing', IN_PROGRESS:'doing', review:'review', IN_REVIEW:'review', PENDING_REVIEW:'review'}

export function inboxRows(model, actor) {
  const projects = new Map((model?.projects || []).filter(p => canWrite(actor, p)).map(p => [String(p.id), p]))
  const rows = new Map()
  for (const raw of model?.personalTodos || []) {
    const project = projects.get(String(raw.project_id ?? raw.project)), state = states[raw.status]
    if (!project || !state || raw.source_type !== 'worklog') continue
    const type = raw.pm_task_id != null && raw.pm_task_id !== '' ? 'pm' : 'todo'
    const task = String((type === 'pm' ? raw.pm_task_id : raw.task_id) ?? '')
    const record = String(raw.worklog_id ?? raw.source_id ?? '')
    const key = JSON.stringify([project.id, type, task || 'record:' + (record || raw.id)])
    if (rows.has(key)) continue
    const due = raw.due_at || ''
    const deadline = Date.parse(due.length === 10 ? due + 'T23:59:59+08:00' : due)
    rows.set(key, {project, type, task, record, state, title:raw.title, owner:raw.owner_name || raw.person_name || '待分派',
      stage:raw.stage || 'project', handle:raw.can_handle === true, review:raw.can_review === true, due,
      deadline:Number.isFinite(deadline) ? deadline : Infinity})
  }
  return [...rows.values()].sort((a,b) => Number(b.handle || b.review) - Number(a.handle || a.review) || a.deadline - b.deadline)
}

export function matchesInboxDue(row, filter, now) {
  if (filter === 'unset') return row.deadline === Infinity
  if (filter === 'overdue') return row.deadline <= now
  if (filter === 'week') return row.deadline > now && row.deadline <= now + 7 * 86400000
  return true
}

export function inboxControlId(row, detail) {
  return 'todo-' + encodeURIComponent(JSON.stringify([String(row.project.id), row.type, row.task || row.record, detail]))
}

export function inboxActionLabel(row) {
  if (row.review) return '独立验证'
  if (!row.handle) return '查看进度'
  return row.type === 'pm' && row.state === 'pending' ? '接收任务' : '办理任务'
}
