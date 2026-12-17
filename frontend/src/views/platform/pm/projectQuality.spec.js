import { afterEach, describe, expect, it, vi } from 'vitest'
import domain from '../../../../../backend/apps/test_mgmt/pm_engine/domain.cjs'
import { mountPm } from './runtime'

let view, root
const project = (id, name) => domain.createProject({name, code:id}, id, '2026-01-01')
const bug = (id, title, severity = 'S3') => ({id, title, severity, status:'OPEN', owner:'测试人员', history:[]})
function mount(projects, route = {page:'projects'}) {
  root = document.createElement('div')
  document.body.append(root)
  const model = {projects, worklogs:[], audit:[]}
  const command = vi.fn()
  view = mountPm(root, {model, route, actor:{id:'user-1', role:'SUPERVISOR', projectRoles:{'7':'SUPERVISOR','8':'TESTER'}}, command, navigate:vi.fn()})
  return {model, command}
}
const $ = selector => root.querySelector(selector)
const rows = () => [...root.querySelectorAll('#priority-todo [data-action=quality-source]')]
afterEach(() => {view?.destroy(); root?.remove()})

describe('项目质量事项的范围和来源', () => {
  it('仅有 Bug 时显示原始严重度和状态，从清单直接办理同一项目、同一阶段的 Bug', async () => {
    const p = project('7','甲'), s = p.stages[2]
    s.defects.push({...bug('B10','导出失败','S1'), status:'REGRESSION_PENDING'})
    const {command, model} = mount([p])
    Object.assign(s.external,{verified:true,report:'QA-9'})
    expect(rows().map(row => row.textContent)).toEqual(['导出失败'])
    expect($('#priority-todo').textContent).toContain('S1')
    expect($('#priority-todo').textContent).toContain('待回归')
    rows()[0].focus(); rows()[0].click()
    expect($('#modal-title').textContent).toBe('导出失败')
    $('.modal [data-actionkind=close]').click()
    $('textarea[name=evidence]').value = 'QA-9 复核通过'
    command.mockImplementation(cmd => Promise.resolve({model:domain.dispatch({...model,processedCommands:{}},cmd,
      {id:'user-1',name:'复核人',role:'SUPERVISOR'},'2026-03-01T04:00:00Z')}))
    $('#pm-form').dispatchEvent(new Event('submit',{bubbles:true,cancelable:true}))
    await vi.waitFor(() => expect(command.mock.calls[0]?.[0]).toMatchObject({type:'DEFECT_ACTION', projectId:p.id, stageId:s.id, data:{id:'B10', action:'close'}}))
    await vi.waitFor(() => expect(rows()).toHaveLength(0))
    expect($('#priority-todo').textContent).toContain('暂无待处理质量事项')
    expect(document.activeElement).toBe($('#priority-todo'))
  })
  it('预览与展开共享搜索、真实状态与去向，不跨入只读或归档项目', async () => {
    const p = project('7','甲项目'), q = project('8','乙项目'), hidden = project('9','只读')
    const s = p.stages[0]
    s.impacts.push({id:'reuse',title:'输入待评估',status:'PENDING'},{id:'review',title:'意见待评审',status:'IN_REVIEW'})
    s.issues.push({id:'issue',title:'合同缺项',status:'IN_PROGRESS'})
    s.defects.push(bug('same','第一个 Bug'), bug('other','第二个 Bug'))
    q.stages[0].defects.push(bug('same','另一项目的同号 Bug','S1'))
    hidden.stages[0].defects.push(bug('secret','不可读取的 Bug'))
    mount([p,q,hidden])
    const search = $('#project-search')
    search.value = '甲项目'; search.dispatchEvent(new Event('input',{bubbles:true}))
    expect(rows()).toHaveLength(4)
    expect($('#priority-todo').textContent).toMatch(/共\s*5\s*项/)
    $('[data-action=quality-expand]').click()
    expect(rows()).toHaveLength(5)
    expect($('#priority-todo').textContent).toContain('待评估')
    expect($('#priority-todo').textContent).toContain('待评审')
    expect($('#priority-todo').textContent).not.toContain('同号')
    expect(root.textContent).not.toContain('不可读取的 Bug')
    const origin = rows().find(x => x.dataset.id === 'reuse')
    origin.focus(); origin.click()
    expect($('#modal-title').textContent).toBe('输入待评估')
    $('.modal [data-action=close-modal]').click()
    expect(document.activeElement).toBe(origin)
    expect(rows()).toHaveLength(5)
    expect($('#project-search').value).toBe('甲项目')
  })
  it('收尾项与当前阶段事项分别计数并保留原始来源', () => {
    const p = project('7','甲'), s = p.stages[4]
    Object.assign(s,{applicable:false,status:'CANCELLED'})
    s.defects.push(bug('old','历史遗留问题'))
    mount([p])
    expect(rows()).toHaveLength(0)
    expect($('#project-cleanup').textContent).toContain('历史遗留问题')
    $('#project-cleanup [data-action=quality-source]').click()
    expect($('#modal-title').textContent).toBe('历史遗留问题')
    expect($('.modal [data-action=defect-action]')).toBeNull()
  })
  it('本人提交的整改和修复只能查看待复核进度', () => {
    const p = project('7','甲'), s = p.stages[0]
    s.defects.push({...bug('B','修复待回归'),status:'REGRESSION_PENDING',fixedBy:'user-1'})
    s.issues.push({id:'I',title:'整改待复核',status:'PENDING_REVIEW',contributors:['user-1']})
    s.impacts.push({id:'C',title:'变更待复核',status:'IN_REVIEW',resolvedBy:'user-1'})
    mount([p])
    for (const origin of rows()) {
      origin.click()
      expect($('.modal [data-actionkind=verify]')).toBeNull()
      expect($('.modal [data-actionkind=close]')).toBeNull()
      $('.modal [data-action=close-modal]').click()
    }
  })
  it('阶段门禁可直接打开具体缺陷，缺陷按开放状态与严重度排序，历史默认收起', () => {
    const p = project('7','甲'), s = p.stages[0]
    s.status = 'EXECUTING'
    s.defects.push({...bug('closed','已关闭'),status:'CLOSED'},bug('minor','轻微','S4'),bug('urgent','严重','S1'))
    mount([p],{page:'project',projectId:p.id,stageKey:s.key,tab:'overview'})
    const gate = $('.gate-row [data-action=quality-source][data-id=urgent]')
    expect(gate).toBeTruthy()
    gate.click()
    expect($('#modal-title').textContent).toBe('严重')
    view.update({route:{page:'project',projectId:p.id,stageKey:s.key,tab:'defects'}})
    expect([...root.querySelectorAll('.stage-content .title-cell .text-link')].map(b=>b.textContent)).toEqual(['严重','轻微','已关闭'])
    s.history.push({cycle:1,reason:'有据重开'})
    view.update({route:{page:'project',projectId:p.id,stageKey:s.key,tab:'changes'}})
    expect($('.stage-history').open).toBe(false)
  })
})
