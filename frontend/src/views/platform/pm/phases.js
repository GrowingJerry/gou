export const riskLabels = { normal: '正常', warning: '延期提醒', critical: '延期升级' }
const complete = phase => phase?.completed || phase?.status === 'COMPLETED'
const deadline = phase => {
  if (phase?.deadlineAt) return new Date(phase.deadlineAt).getTime()
  if (phase?.end) return new Date(phase.end.length === 10 ? `${phase.end}T23:59:59+08:00` : phase.end).getTime()
  return Number.NaN
}

export function phaseCountdown(phase = {}, now = Date.now()) {
  if (phase.applicable === false || phase.status === 'CANCELLED') return '不适用'
  if (complete(phase)) return '已完成'
  const seconds = Math.ceil((deadline(phase) - now) / 1000)
  if (!Number.isFinite(seconds)) return '未设置截止时间'
  if (seconds === 0) return phase.riskMessage || '已到截止时间'
  const prefix = seconds < 0 ? '已超期' : '剩余'
  const duration = Math.abs(seconds)
  const days = Math.floor(duration / 86400)
  const hours = Math.floor(duration % 86400 / 3600)
  if (days) return `${prefix} ${days} 天 ${hours} 小时`
  if (hours) return `${prefix} ${hours} 小时 ${Math.floor(duration % 3600 / 60)} 分钟`
  if (duration >= 60) return `${prefix} ${Math.floor(duration / 60)} 分钟`
  return `${prefix} ${duration} 秒`
}
