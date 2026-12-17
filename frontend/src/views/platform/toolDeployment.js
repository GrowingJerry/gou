import { format } from './catalog'

export function deploymentGate(job, allowed, action) {
  if (!job) return '请先选择部署计划'
  if (!allowed) return '当前账号没有部署管理权限'
  const pending = Object.keys(job.pending_change || {}).length > 0
  if (action === 'reconcile-deploy') return pending ? '' : '没有待对账的发布'
  if (pending) return '上次执行结果未知，请先对账，禁止直接重试'
  if (job.target === 'production') return '生产发布与回滚尚未接入独立审批，暂不可执行'
  if (job.target !== 'staging') return '目标环境未识别，暂不可执行'
  if (action === 'rollback-deploy' && !job.previous_release) return '没有可回滚的上一版本'
  return ''
}

export function deploymentStages(job) {
  const pending = Object.keys(job?.pending_change || {}).length > 0
  return [
    { key: 'review', title: '授权与独立审核', state: '未接入', detail: '当前未提供审批单、授权登记和维护窗口；生产发布受阻。' },
    { key: 'precheck', title: '制品与恢复点', state: job?.previous_release ? '已记录上一版本' : '未提供恢复点', detail: '执行时由服务端检查本地构建产物与发布指针；未提供独立预检证据。' },
    { key: 'release', title: '发布切换与对账', state: pending ? '待对账' : format(job?.status), detail: pending ? '先核对目标实际版本，再决定后续操作。' : (job?.last_message || '尚无已记录的发布版本。') },
    { key: 'health', title: '健康与业务冒烟', state: '未提供证据', detail: '发布指针切换不等于业务验证通过；当前接口未提供健康检查结果。' },
  ]
}

export function performanceMetrics(row) {
  return [['原始 P95', 'p95_latency', 'ms'], ['原始吞吐量', 'throughput', 'req/s'], ['原始错误率', 'error_rate', '%']].map(([label, key, unit]) => {
    const value = row?.[key]
    return { label, unit, value: row && !['queued', 'running', 'pending'].includes(row.status) && typeof value === 'number' && Number.isFinite(value) ? String(value) : '—' }
  })
}

export function zentaoMappings(rows) {
  const counts = new Map()
  for (const row of rows) {
    const match = /^zentao:(\d+):(\d+)$/.exec(row.source_ref || '')
    if (match) counts.set(match[1], (counts.get(match[1]) || 0) + 1)
  }
  return Array.from(counts, ([project, count]) => ({ project, count }))
}
