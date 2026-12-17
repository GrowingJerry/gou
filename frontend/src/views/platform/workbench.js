export const stages = {
  project: '项目级工作（不关联阶段）', configuration: '配置项测试', system: '系统测试',
  third_party: '第三方测试', delivery: '出所测试', acceptance: '验收测试', range: '靶场测试',
}

export const taskStates = {
  pending: '待接收', in_progress: '进行中', review: '待独立验证', verified: '已验证完成', done: '已办理',
}

export function dayKey(day) {
  return [day.getFullYear(), day.getMonth() + 1, day.getDate()].map((n, i) => String(n).padStart(i ? 2 : 4, '0')).join('-')
}

export function toDay(key) {
  const [year, month, day] = key.split('-').map(Number)
  return new Date(year, month - 1, day)
}

export function offset(day, days) {
  return new Date(day.getFullYear(), day.getMonth(), day.getDate() + days)
}

export function monthRange(day) {
  const y = day.getFullYear(), m = day.getMonth()
  return { start: dayKey(new Date(y, m, 1)), end: dayKey(new Date(y, m + 1, 0)) }
}

export function calendarDays(key, mode) {
  const day = toDay(key)
  if (mode === 'day') return [key]
  const first = mode === 'month' ? new Date(day.getFullYear(), day.getMonth(), 1) : day
  const monday = offset(first, -((first.getDay() + 6) % 7))
  const count = mode === 'month' ? 42 : 7
  return Array.from({ length: count }, (_, i) => dayKey(offset(monday, i)))
}

export function dateRange(start, end, limit = 366) {
  if (!start || !end) return []
  const dates = []
  for (let date = start; date <= end && dates.length < limit; date = dayKey(offset(toDay(date), 1))) {
    dates.push(date)
    if (date === end) break
  }
  return dates
}

export function matchesWorkLogFilters(row, filters, currentUserId) {
  const person = filters.person || String(currentUserId ?? '')
  return (!filters.project || String(row.project_id) === String(filters.project))
    && (!filters.task || String(row.task_id) === String(filters.task))
    && (!filters.stage || row.stage === filters.stage)
    && (person === 'all' || !person || String(row.person_id) === person)
    && (!filters.start || row.work_date >= filters.start)
    && (!filters.end || row.work_date <= filters.end)
}

export function recordTaskOptions(tasks, otherAuthorRecord, canRecord = task => task.can_record) {
  if (!otherAuthorRecord) return tasks.filter(canRecord)
  return tasks.filter(task => otherAuthorRecord.person_id != null && task.person_id === otherAuthorRecord.person_id
    && String(task.project_id) === String(otherAuthorRecord.project_id))
}

export function parseWorkText(input, projects, tasks, today) {
  const original = input.trim()
  const normalized = original.normalize('NFKC')
  const projectHits = projects.filter((project) =>
    [project.name, project.code].filter(Boolean).some((name) => normalized.includes(name.normalize('NFKC')))
    || new RegExp(`(?:项目编号|项目)\\s*#?${Number(project.id)}(?!\\d)`).test(normalized))
  if (!projectHits.length) {
    projectHits.push(...projects.filter((project) => {
      const short = project.name.split('·')[0].trim().normalize('NFKC')
      return short.length >= 2 && normalized.includes(short)
    }))
  }
  const projectId = projectHits.length === 1 ? String(projectHits[0].id) : ''
  const stageHits = Object.entries(stages).filter(([key, label]) => key !== 'project' && normalized.includes(label))
  const matches = tasks.filter((task) => {
    const label = task.title.normalize('NFKC')
    const start = normalized.indexOf(label)
    return projectId === String(task.project_id) && start >= 0 && !tasks.some((other) => {
      const otherLabel = other.title.normalize('NFKC')
      return other.project_id === task.project_id && otherLabel.length > label.length
        && otherLabel.includes(label) && normalized.includes(otherLabel)
    })
  })
  const stage = stageHits.length === 1 ? stageHits[0][0] : !stageHits.length && matches.length === 1
    ? matches[0].stage : !stageHits.length ? 'project' : ''
  const taskHits = matches.filter((task) => task.stage === stage)
  const dateHits = new Set()
  const explicit = [...normalized.matchAll(/(?<!\d)(\d{4})[-/.年](\d{1,2})[-/.月](\d{1,2})(?:日)?(?!\d)/g)]
  for (const [, y, m, d] of explicit) {
    const key = `${y}-${m.padStart(2, '0')}-${d.padStart(2, '0')}`
    dateHits.add(dayKey(toDay(key)) === key ? key : '')
  }
  if (/今天|今日/.test(normalized)) dateHits.add(today)
  if (/昨天|昨日/.test(normalized)) dateHits.add(dayKey(offset(toDay(today), -1)))
  const work_date = dateHits.size === 1 ? [...dateHits][0] : dateHits.size ? '' : today
  const hourHits = [...normalized.matchAll(/([-+]?\d+(?:\.\d+)?)\s*(?:小时|钟头|h\b)/gi)]
  const hours = hourHits.length === 1 ? hourHits[0][1] : ''
  const outcomeStart = /(?:成果(?:说明)?|结果)\s*[:：]/.exec(original)
  const content = outcomeStart ? original.slice(0, outcomeStart.index).trimEnd().replace(/[；;，,]+$/, '') : original
  const outcome = outcomeStart ? original.slice(outcomeStart.index + outcomeStart[0].length).trim() : ''
  return { projectId, stage, taskId: taskHits.length === 1 ? String(taskHits[0].id)
    : taskHits.length || !stage || !projectId || matches.length ? '' : 'none',
    ...(taskHits.length === 1 && taskHits[0].pm ? {pmTask:true} : {}), work_date, hours, content, outcome, original }
}
