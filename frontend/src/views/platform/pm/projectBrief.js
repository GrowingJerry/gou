import { riskLabels } from './phases'
import { projectQualityItems } from './projectQuality'

const lifecycleLabels = { PLANNED:'计划中', READY:'可执行', EXECUTING:'执行中', COMPLETED:'已完成', PAUSED:'已暂停' }
const severityRank = { S1:6, S2:4, S3:2, S4:1 }
const byPriority = (a,b) => b.rank - a.rank || a.deadline - b.deadline

function deadlineOf(item) {
  const end = item?.deadlineAt || item?.end
  if (!end) return Infinity
  const time = Date.parse(end.length === 10 ? end + 'T23:59:59+08:00' : end)
  return Number.isFinite(time) ? time : Infinity
}

function delay(item, kind, scope) {
  if (!item || item.completed || item.applicable === false || ['CANCELLED','COMPLETED'].includes(item.status)) return null
  const level = item.riskLevel
  if (!['warning','critical'].includes(level)) return null
  return { kind, stage:kind === 'stage' ? item.key : '', key:item.key,
    label:riskLabels[level], title:item.nodeName || item.name, scope,
    rank:level === 'critical' ? 5 : 3, tone:level === 'critical' ? 'red' : 'amber', deadline:deadlineOf(item) }
}

function stageImpact(stages, stage) {
  const cancelled = new Map(stages.filter(s => s.applicable === false || s.status === 'CANCELLED').map(s => [s.id,s]))
  function dependsOn(ids = [], visited = new Set()) {
    return ids.some(id => {
      if (id === stage.id) return true
      if (!cancelled.has(id) || visited.has(id)) return false
      visited.add(id)
      return dependsOn(cancelled.get(id).dependencies, visited)
    })
  }
  return stages.filter(s => s.applicable !== false && !['COMPLETED','CANCELLED'].includes(s.status) && dependsOn(s.dependencies))
    .map(s => s.name + '准入').join('、') || stage.name
}

export function briefProjection(project,readOnly) {
  if (!readOnly) return project
  const stages = (project.stages || []).map(({id, key, name, status, applicable, start, end, deadlineAt, nextRiskAt, riskLevel}) =>
    ({id, key, name, status, applicable, start, end, deadlineAt, nextRiskAt, riskLevel}))
  return {...project, stages}
}

export function selectProjectBrief(project) {
  const archived = !!project.archived
  const state = archived ? '已归档' : project.paused ? '已暂停' : lifecycleLabels[project.lifecycle] || '状态待确认'
  if (project.classification === 'CONTROLLED') return {state:'受控目录',rank:0,deadline:Infinity,node:null,risk:null}
  const stages = project.stages || []
  const phase = project.currentPhaseInfo
  const active = stages.filter(s => s.applicable !== false && !['COMPLETED','CANCELLED'].includes(s.status))
  const candidates = [phase && !phase.completed ? phase : null, ...active].filter(Boolean)
  const scheduled = candidates.filter(s => Number.isFinite(deadlineOf(s))).sort((a,b) => deadlineOf(a) - deadlineOf(b))
  const node = archived ? null : scheduled[0] || candidates[0] || phase || null
  const risks = []
  if (!archived) {
    const current = delay(phase,'phase',phase?.name)
    if (current) risks.push(current)
    for (const stage of active) {
      const alert = delay(stage,'stage',stage.name)
      if (alert) risks.push({...alert, scope:stageImpact(stages,stage)})
    }
    for (const {stage, kind, item, cleanup} of projectQualityItems(project)) {
      if (cleanup) continue
      const defect = kind === 'defect'
      const rank = defect ? severityRank[item.severity] || 2 : 2
      risks.push({ kind, stage:stage.key, key:stage.key, id:item.id, rank, title:item.title,
        label:defect ? (item.severity || 'Bug') : kind === 'issue' ? '一致性问题' : '变更影响',
        scope:stage.name, tone:rank >= 5 ? 'red' : 'amber', deadline:deadlineOf({end:item.due}) })
    }
  }
  risks.sort(byPriority)
  return {state,node,risk:risks[0] || null,rank:risks[0]?.rank || 0,deadline:deadlineOf(node)}
}

export function compareProjectBrief(a,b) {
  const first = selectProjectBrief(a), second = selectProjectBrief(b)
  return byPriority(first,second) || String(a.name || '').localeCompare(String(b.name || ''),'zh-CN')
}
