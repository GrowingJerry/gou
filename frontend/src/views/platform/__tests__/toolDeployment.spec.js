import { describe, expect, it } from 'vitest'
import { deploymentGate, deploymentStages, performanceMetrics, zentaoMappings } from '../toolDeployment'

describe('工具与部署的真实状态边界', () => {
  it('blocks production and unknown release retries while allowing reconciliation', () => {
    const job = { target: 'production', pending_change: { after: 'release-a' } }
    expect(deploymentGate(job, true, 'deploy')).toContain('对账')
    expect(deploymentGate(job, true, 'rollback-deploy')).toContain('对账')
    expect(deploymentGate(job, true, 'reconcile-deploy')).toBe('')
    expect(deploymentGate({ target: 'production' }, true, 'deploy')).toContain('独立审批')
    expect(deploymentGate({ target: 'staging' }, false, 'deploy')).toContain('权限')
    expect(deploymentGate({ target: 'staging' }, true, 'rollback-deploy')).toContain('上一版本')
    expect(deploymentGate({ target: 'staging' }, true, 'deploy')).toBe('')
  })
  it('never marks independent review or health verification done from a published pointer', () => {
    const stages = deploymentStages({ status: 'published', last_message: 'abc' })
    expect(stages.find(s => s.key === 'release').state).toBe('已发布')
    expect(stages.find(s => s.key === 'review').state).toBe('未接入')
    expect(stages.find(s => s.key === 'health').state).toBe('未提供证据')
    expect(deploymentStages({ status: 'published', pending_change: { after: 'b' } }).find(s => s.key === 'release').state).toBe('待对账')
  })
  it('keeps absent metrics distinct from actual zeros and does not invent queued samples', () => {
    expect(performanceMetrics(null).every(m => m.value === '—')).toBe(true)
    expect(performanceMetrics({ status: 'queued', p95_latency: 0 }).every(m => m.value === '—')).toBe(true)
    const result = performanceMetrics({ status: 'passed', p95_latency: 0, throughput: 12.4, error_rate: 0 })
    expect(result.map(m => m.value)).toEqual(['0', '12.4', '0'])
    expect(performanceMetrics({ status: 'failed', throughput: null })[1].value).toBe('—')
  })
  it('derives only source mappings that are present in imported records', () => {
    expect(zentaoMappings([{ source_ref: 'zentao:17:54' }, { source_ref: 'zentao:17:55' }, { source_ref: 'tdsp:3' }, { source_ref: 'zentao:bad' }])).toEqual([{ project: '17', count: 2 }])
  })
})
