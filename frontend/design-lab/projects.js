// 固定演示快照。每行的七日完成数与趋势、项目进度共用同一来源。
const sample = [
  ['星云数据交换平台', 'database', '林澈', '系统测试', '测试完成', 14, '延期升级', 12, [1, 1, 0, 2, 1, 1, 3], '复核接口回归结果，确认两个阻塞项的处理时间。'],
  ['云端任务调度系统', 'layers-2', '陈雨', '配置项测试', '开发评审', 17, '延期提醒', 10, [0, 2, 1, 2, 0, 1, 2], '核对调度策略变更，补齐开发评审记录。'],
  ['智能座舱交互终端', 'monitor-check', '周予安', '第三方测试', '送测交接', 19, '正常', 8, [1, 1, 1, 1, 1, 1, 1], '确认送测版本与交接清单一致。'],
  ['边缘计算网关', 'cpu', '沈知远', '验收测试', '验收评审', 21, '正常', 10, [0, 0, 1, 1, 1, 1, 1], '汇总验收证据，准备独立复核。'],
  ['数字孪生验证平台', 'blocks', '许禾', '系统测试', '回归完成', 25, '正常', 6, [0, 1, 0, 1, 0, 1, 1], '核对回归范围，更新缺陷验证记录。'],
  ['遥测数据服务', 'gauge', '唐明', '出所测试', '出所评审', 30, '正常', 4, [0, 0, 0, 0, 1, 1, 1], '检查现场测试记录和交付附件。'],
]

export const projects = sample.map(([name, icon, owner, stage, node, date, risk, total, days, next], i) => {
  const done = days.reduce((sum, count) => sum + count, 0)
  return {
    name, icon, owner, stage, node, date, risk, total, days, next, done,
    code: 'QA-' + (1024 + i), color: 'c' + i,
    percent: Math.round(done / total * 100),
    tone: { 延期升级: 'danger', 延期提醒: 'warning', 正常: 'success' }[risk],
  }
})

export function summary(rows) {
  const sum = fn => rows.reduce((value, p) => value + fn(p), 0)
  const total = sum(p => p.total)
  const done = sum(p => p.done)
  return {
    total, done, percent: total ? Math.round(100 * done / total) : null,
    delayed: rows.filter(p => p.tone !== 'success').length,
    days: Array.from({ length: 7 }, (_, i) => sum(p => p.days[i])),
  }
}
