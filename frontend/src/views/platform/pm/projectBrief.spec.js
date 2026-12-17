import { describe, expect, it } from 'vitest'
import { briefProjection, selectProjectBrief } from './projectBrief'

const phase = {key:'requirement', name:'需求阶段', nodeName:'需求评审', riskLevel:'normal'}
const system = {id:'sys', key:'system', name:'系统测试', applicable:true, end:'2026-01-01', riskLevel:'critical'}
const setup = {id:'setup', key:'config', name:'配置', applicable:false, dependencies:['sys']}
const acceptance = {id:'accept', key:'acceptance', name:'验收测试', applicable:true, dependencies:['setup']}
const base = {lifecycle:'EXECUTING', currentPhaseInfo:phase, stages:[system,setup,acceptance]}

describe('各入口的授权项目摘要', () => {
  it('跨日延期排在普通缺陷之前，展示经裁剪阶段传递的真实依赖', () => {
    const p = {...base,stages:[{...system,defects:[{id:'B',title:'阻塞',severity:'S2',status:'OPEN'}]}, setup, acceptance]}
    const summary = selectProjectBrief(p)
    expect(summary.state).toBe('执行中')
    expect(summary.node.key).toBe('system')
    expect(summary.risk).toMatchObject({kind:'stage', label:'延期升级',scope:'验收测试准入'})
    p.stages[0].defects[0].severity = 'S1'
    expect(selectProjectBrief(p).risk).toMatchObject({kind:'defect',id:'B',scope:'系统测试'})
    expect(selectProjectBrief(briefProjection(p,true)).risk.kind).toBe('stage')
  })
  it('无日期时优先显示未完成节点，归档及受控目录退出活动风险排序', () => {
    const p = {...base,currentPhaseInfo:{...phase,completed:true},stages:[{...system,end:'',riskLevel:'normal'}]}
    expect(selectProjectBrief(p).node.key).toBe('system')
    expect(selectProjectBrief({...base,archived:true})).toMatchObject({state:'已归档',node:null,risk:null})
    expect(selectProjectBrief({...base,classification:'CONTROLLED'})).toMatchObject({state:'受控目录',node:null,risk:null})
  })
})
