const legacyKinds = ['plans', 'cases', 'todos', 'activity']
const paths = { projects: '/project-management', project: '/project-management', tasks: '/my-todos', audit: '/activity', workspace: '/workspace', knowledge: '/knowledge', documents: '/documents' }
export const workStage = key => ({ config: 'configuration', third: 'third_party', outbound: 'delivery' })[key] || key || 'project'
export function stageLocation(projectId, workKey, tab = 'overview') {
  const stage = ({configuration:'config', third_party:'third', delivery:'outbound'})[workKey] || workKey
  return { path:'/project-management', query:{project:String(projectId), ...(stage && stage !== 'project' ? {stage} : {}), tab} }
}
export function linkedTaskLocation(entry) {
  const project = String(entry.project_id)
  if (!entry.pm_task_id) return { path:'/my-todos', query:{ project, record:String(entry.task_id) } }
  const dest = stageLocation(project, entry.stage, 'tasks')
  return { ...dest, query:{...dest.query, item:entry.pm_task_id} }
}
export function workflowRoute({ path, query }) {
  const normalizedPath = path.replace(/\/$/, '')
  const personal = normalizedPath === '/my-todos' || normalizedPath === '/workspace' && query.tab === 'todos'
  const projectId = query.project == null ? null : String(query.project)
  let resource = null
  if (personal && (query.record != null || query.scope === 'team')) resource = 'todos'
  if (!personal && projectId != null && legacyKinds.includes(query.tab)) resource = query.tab
  return { page:personal ? 'tasks' : projectId != null ? 'project' : 'projects', projectId,
    stageKey:query.stage || null, tab:query.tab || 'overview', resource:resource || null,
    status:query.status || 'all', due:query.due || 'all',
    inboxItem:personal && query.detail ? JSON.stringify([query.detail,query.taskType,query.task,query.worklog,query.itemProject]) : '' }
}
export const sourceKind = route => workflowRoute(route).resource
export function inboxListQuery(query) {
  const {detail, taskType, task, worklog, itemProject, itemStage, ...list} = query
  return list
}
export function inboxItemQuery(query, row, detail) {
  return {...inboxListQuery(query), detail, itemProject:String(row.project.id), taskType:row.type,
    ...(row.task ? {task:row.task} : {}), ...(row.record ? {worklog:row.record} : {}), itemStage:row.stage}
}
export function platformLocation(hash, current = {}) {
  if (typeof hash !== 'string' || !hash.startsWith('#/')) return null
  const [raw, search] = hash.slice(2).split('?'), [page, id] = raw.split('/')
  if (!Object.hasOwn(paths, page)) return null
  const query = Object.fromEntries(new URLSearchParams(search))
  if (page === 'project') query.project = decodeURIComponent(id || '')
  if ((page === 'tasks' || page === 'projects') && !Object.keys(query).length) return { path: paths[page] }
  if (page === 'audit' && !query.project && current.projectId) query.project = current.projectId
  if (page === 'workspace' && query.stage) query.stage = workStage(query.stage)
  return { path: paths[page], query }
}
