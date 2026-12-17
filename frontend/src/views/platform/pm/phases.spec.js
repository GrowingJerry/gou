import { describe, expect, it } from 'vitest'
import { phaseCountdown } from './phases'

describe('项目阶段倒计时与风险', () => {
  const deadlineAt = '2026-12-10T12:00:00+08:00'
  it('倒计时实时更新，延期文案取后端快照', () => {
    const phase = { deadlineAt, riskMessage: '需求评审已延期 1 天，尚未完成' }
    expect(phaseCountdown(phase, Date.parse(deadlineAt) - 1000)).toBe('剩余 1 秒')
    expect(phaseCountdown(phase, Date.parse(deadlineAt))).toBe(phase.riskMessage)
  })
  it('跨零点升级时显示实际偏差，旧日期按北京时间当天结束', () => {
    const end = '2026-12-10T23:50:00+08:00'
    const now = Date.parse('2026-12-11T00:01:00+08:00')
    expect(phaseCountdown({end, riskLevel:'critical'}, now)).toBe('已超期 11 分钟')
    expect(phaseCountdown({end:'2026-12-10'}, now)).toBe('已超期 1 分钟')
  })
  it('已完成和已裁剪阶段显示对应状态', () => {
    expect(phaseCountdown({ deadlineAt, completed: true })).toBe('已完成')
    expect(phaseCountdown({ deadlineAt, status: 'COMPLETED', applicable: true })).toBe('已完成')
    expect(phaseCountdown({ applicable: false })).toBe('不适用')
    expect(phaseCountdown({})).toBe('未设置截止时间')
  })
})
