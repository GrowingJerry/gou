export const projectRole = (actor, project) => actor?.projectRoles?.[project?.id] || 'VIEWER'
export const participates = (actor, project) => ['SUPERVISOR', 'TESTER'].includes(projectRole(actor, project))
export const canWrite = (actor, project) => participates(actor, project) && !project.archived && project.classification !== 'CONTROLLED'
export const manages = (actor, project) => projectRole(actor, project) === 'SUPERVISOR' && project.classification !== 'CONTROLLED'
export const ownsTask = (actor, task) => Boolean(actor?.id && task?.ownerId === actor.id)
export const ownsRecord = (actor, row) => `user-${row.person_id}` === actor?.id
