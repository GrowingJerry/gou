import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { nextTick } from 'vue'
import { ElMessageBox } from 'element-plus'
import domain from '../../../../../backend/apps/test_mgmt/pm_engine/domain.cjs'
import { mountPm } from './runtime'
import { gates, STAGES } from './metrics'

const route = (page, projectId = null, stageKey = null, tab = 'overview') => ({page, projectId, stageKey, tab})
function project(id, name, extra = {}) {
  return { id, name, code:`P-${id}`, classification:'INTERNAL', revision:3, stages: STAGES.map(def => ({...def,
    id:`${id}-${def.key}`, owner:'张三', cycle:1, configVersion:1, inputRevision:1, status:'PLANNED', applicable:true,
    dependencies:[], checks:[], issues:[], docs:def.docs.map(type => ({type, label:type, status:'MISSING',version:0,opinions:[],history:[]})),
    cases:[], batches:[], defects:[], impacts:[], history:[], external:{items:[]},
  })), tasks:[], ...extra }
}
let root, view, opts, p, q, model
const $ = selector => root.querySelector(selector)
const click = async selector => { expect($(selector), selector).toBeTruthy(); $(selector).click(); await Promise.resolve() }
const input = (el, text) => { el.value = text; el.dispatchEvent(new Event('input', {bubbles:true})) }
const mount = (r = route('projects')) => view = mountPm(root, {...opts, route:r})
const submit = () => $('#pm-form').dispatchEvent(new Event('submit',{bubbles:true,cancelable:true}))
beforeEach(() => {
  root = document.createElement('div'); document.body.append(root)
  p = project('7','甲项目'); q = project('8','乙项目'); model = {projects:[p,q],audit:[],worklogs:[]}
  opts = { model, actor:{id:'user-1',name:'李四',role:'SUPERVISOR',projectRoles:{7:'SUPERVISOR',8:'TESTER'}}, navigate:vi.fn(), command:vi.fn(), reload:vi.fn(), openTodo:vi.fn() }
})
afterEach(() => { view?.destroy(); root.remove(); vi.restoreAllMocks() })

describe('PM2.4.1', () => {
  it('主管创建项目时提交选中的测试人员账号', async () => {
    model.phaseDefinitions = [{key:'development',name:'开发阶段',nodeName:'开发完成'}]
    model.assignees = [{ id: '2', name: '测试甲', username: 'tester-a' }, { id: '3', name: '测试乙', username: 'tester-b' }]
    mount()
    await click('[data-action=new-project]')
    input($('[name=code]'), 'ASSIGN-2')
    input($('[name=name]'), '分配项目')
    $('[name=currentPhase]').value = 'development'
    input($('[name=development-deadlineAt]'), '2026-12-16T15:30')
    const members = [...root.querySelectorAll('[name=memberIds]')]
    for (const member of members) member.click()
    members[0].click(); expect(members[0].checked).toBe(false); members[0].click()
    opts.command.mockResolvedValue({ model, actor: opts.actor })
    submit()
    await vi.waitFor(() => expect(opts.command.mock.calls[0]?.[0]).toMatchObject({ type: 'PROJECT_CREATE', data: { memberIds: ['2', '3'], currentPhase: 'development', phases: expect.arrayContaining([expect.objectContaining({ key: 'development', deadlineAt: '2026-12-16T07:30:00.000Z' })]) } }))
  })
  it('默认流程禁止选择下游为前置，在同一弹窗批量裁剪验收和靶场', async () => {
    p.stages.forEach((s,i) => { s.dependencies = i ? [p.stages[i-1].id] : [] })
    mount(route('project',p.id,'config','checks'))
    await click('[data-action=stage-settings]')
    expect($('[name=dependencies][value="7-acceptance"]').disabled).toBe(true)
    expect($('[name=dependencies][value="7-range"]').disabled).toBe(true)
    await click('#pm-form [data-action=stage-scope]')
    await click('[name=excludedStageIds][value="7-acceptance"]')
    await click('[name=excludedStageIds][value="7-range"]')
    input($('[name=reason]'), '本项目限定范围')
    opts.command.mockResolvedValue({ model, actor:opts.actor })
    submit()
    await vi.waitFor(() => expect(opts.command.mock.calls[0]?.[0]).toMatchObject({type:'PROJECT_STAGE_SCOPE', stageId:null, data:{excludedStageIds:['7-acceptance','7-range']}}))
  })
  it('显示当前项目阶段，按角色维护计划和确认节点', async () => {
    p.currentPhase = 'requirement'
    p.phases = [{ key:'requirement', name:'需求阶段', nodeName:'需求评审', riskLevel:'critical', deadlineAt:'2020-01-01T12:00:00+08:00', isCurrent:true }]
    p.currentPhaseInfo = p.phases[0]
    mount(route('project',p.id))
    expect($('.project-phases').textContent).toContain('延期升级')
    await click('[data-action=phase-settings]')
    input($('[name=requirement-nodeName]'), '完成需求评审')
    opts.command.mockResolvedValue({model, actor:opts.actor})
    submit()
    await vi.waitFor(() => expect(opts.command.mock.calls[0]?.[0]).toMatchObject({ type:'PROJECT_PHASE_SETTINGS', stageId:null, data:{ currentPhase:'requirement', phases:expect.arrayContaining([expect.objectContaining({ key:'requirement', nodeName:'完成需求评审' })]) } }))
    await vi.waitFor(() => expect($('#pm-form')).toBeNull())
    await click('[data-action=phase-complete][data-phase=requirement]')
    await vi.waitFor(() => expect($('#pm-form')).toBeTruthy())
    submit()
    await vi.waitFor(() => expect(opts.command.mock.calls[1]?.[0]).toMatchObject({ type:'PROJECT_PHASE_COMPLETE', data:{ phaseKey:'requirement' } }))
    view.update({actor:{...opts.actor, role:'TESTER', projectRoles:{7:'TESTER'}}})
    expect($('[data-action=phase-complete]')).toBeNull()
    expect($('[data-action=phase-settings]')).toBeTruthy()
  })
  it('默认收起节点明细，保留当前节点和单一阶段排期入口', async () => {
    p.phases = [{ key:'requirement', name:'需求阶段', nodeName:'需求评审' }]
    p.currentPhaseInfo = p.phases[0]
    mount(route('project',p.id,'config'))
    expect($('.node-plan').open).toBe(false)
    expect($('.node-summary').textContent).toContain('需求评审')
    expect($('.node-steps [aria-current=step]').textContent).toContain('需求阶段')
    expect($('.schedule-time').textContent).toBe('截止待设置')
    expect($('.test-stage-nav').textContent).not.toContain('正常')
    expect(root.querySelectorAll('[data-action=stage-time]')).toHaveLength(1)
    expect($('[data-action=stage-time]').dataset.stage).toBe('config')
    expect($('[data-action=phase-complete]')).toBeTruthy()
    await click('#node-plan-toggle')
    view.update({route:route('project',p.id,'system')})
    expect($('.node-plan').open).toBe(true)
    expect($('.selected-stage h3').textContent).toBe('系统测试')
    expect($('.node-summary h3').textContent).toBe('需求评审')
    await click('[data-action=stage-time]')
    expect($('#pm-form').closest('.modal').textContent).toContain('系统测试')
    await view.action('close-modal')
    const select = $('#test-stage-select')
    select.value = 'third'
    select.dispatchEvent(new Event('change', {bubbles:true}))
    expect(opts.navigate).toHaveBeenLastCalledWith('#/project/7?stage=third&tab=overview')
  })
  it('查看将来节点只更新详情，完成确认始终属于当前节点', async () => {
    p.phases = [
      {key:'requirement', name:'需求阶段', nodeName:'需求评审'},
      {key:'development', name:'开发阶段', nodeName:'开发完成'},
    ]
    p.currentPhaseInfo = p.phases[0]
    mount(route('project',p.id,'config'))
    expect($('.twin-map img').getAttribute('src')).toMatch(/#requirement$/)
    await click('#twin-step-development')
    expect($('#twin-step-development').getAttribute('aria-pressed')).toBe('true')
    expect($('.twin-map img').getAttribute('src')).toMatch(/#requirement$/)
    expect($('[data-action=phase-settings]').dataset.phase).toBe('development')
    await click('[data-action=phase-settings]')
    await vi.waitFor(() => expect(document.activeElement.name).toBe('development-nodeName'))
    await view.action('close-modal')
    expect($('.twin-inspector h3').textContent).toBe('开发完成')
    expect($('[data-action=phase-complete]')).toBeNull()
    expect(opts.command).not.toHaveBeenCalled()
    view.update({route:route('project',p.id,'system')})
    expect($('.twin-hotspot[aria-pressed=true]').dataset.phaseKey).toBe('development')
    await click('.twin-hotspot[data-phase-key=requirement]')
    expect($('[data-action=phase-complete]').dataset.phase).toBe('requirement')
    p.phases[0].completed = true
    Object.assign(p,{currentPhaseInfo:p.phases[1]})
    view.update({model})
    expect($('.twin-map img').getAttribute('src')).toMatch(/#development$/)
    expect($('.twin-node-count').textContent).toBe('已完成 1 / 2')
    expect($('.twin-hotspot[aria-pressed=true]').dataset.phaseKey).toBe('development')
  })
  it('只对指针触发且成功切换的节点或阶段标记过渡', async () => {
    p.phases = [
      {key:'requirement', name:'需求阶段', nodeName:'需求评审'},
      {key:'development', name:'开发阶段', nodeName:'开发完成'},
    ]
    p.currentPhaseInfo = p.phases[0]
    opts.navigateStage = vi.fn(async () => {
      await Promise.resolve()
      view.update({route:route('project',p.id,'system')})
    })
    mount(route('project',p.id,'config'))
    const press = selector => $(selector).dispatchEvent(new MouseEvent('click',{bubbles:true,detail:1}))
    expect($('.twin-selection-changed')).toBeNull()
    press('#twin-phase-development')
    await vi.waitFor(() => expect($('#project-phases').classList.contains('twin-selection-changed')).toBe(true))
    press('#twin-step-development')
    expect($('.twin-selection-changed')).toBeNull()
    $('#twin-step-requirement').focus()
    await click('#twin-step-requirement')
    expect(document.activeElement).toBe($('#twin-step-requirement'))
    expect($('.twin-selection-changed')).toBeNull()

    press('#stage-nav-system')
    await vi.waitFor(() => expect($('#project-stage-strip').classList.contains('twin-selection-changed')).toBe(true))
    expect(opts.navigateStage).toHaveBeenCalledWith('#/project/7?stage=system&tab=overview')
    expect(opts.navigate).not.toHaveBeenCalled()
    view.update({model})
    expect($('.twin-selection-changed')).toBeNull()
  })
  it('未选阶段的延期在摘要与导航中可见，排除裁剪和已完成阶段', async () => {
    const [,system,third,site] = p.stages
    Object.assign(system,{riskLevel:'critical',deadlineAt:'2020-01-01T10:00:00Z'})
    third.dependencies = [system.id]
    Object.assign(site,{riskLevel:'critical',status:'CANCELLED',applicable:false})
    mount(route('project',p.id,'config'))
    expect($('.schedule-alert').textContent).toContain('延期升级')
    expect($('.schedule-alert').textContent).toContain(third.name+'准入')
    expect(root.querySelectorAll('.schedule-alert')).toHaveLength(1)
    expect($('.test-stage-link[data-stage=system]').textContent).toContain('延期升级')
    expect($('#test-stage-select option[value=system]').textContent).toContain('延期升级')
    await click('.schedule-alert button')
    expect(opts.navigate).toHaveBeenCalledWith('#/project/7?stage=system&tab=overview')
    view.update({route:route('projects')})
    expect($('tbody tr').textContent).toContain('延期升级')
    system.status = 'COMPLETED'
    view.update({route:route('project',p.id,'system')})
    expect($('.schedule-alert')).toBeNull()
    expect($('[data-action=stage-time]')).toBeNull()
  })
  it('待办拒绝无工作记录来源的数据并排除完成状态', () => {
    model.personalTodos = [
      { id: 1, project_id: 7, title: '缺少来源', status: 'pending' },
      { id: 2, project_id: 7, title: '已完成记录', status: 'verified', source_type: 'worklog' },
      { id: 3, project_id: 7, title: '有效待办', status: 'in_progress', source_type: 'worklog' },
    ]
    mount(route('tasks'))
    expect(root.querySelectorAll('.todo-row')).toHaveLength(1)
    expect($('.todo-row').textContent).toContain('有效待办')
    expect(root.textContent).not.toContain('缺少来源')
    expect(root.textContent).not.toContain('已完成记录')
  })
  it('only submits an external task assignment after explicit consent', async () => {
    p.assignees = [{ id:'user-9', username:'peer', name:'Peer', external:true }]
    const confirm = vi.spyOn(ElMessageBox, 'confirm').mockRejectedValueOnce('cancel').mockResolvedValueOnce('confirm')
    mount(route('project','7','config','tasks')); await click('[data-action=new-task]')
    input($('[name=title]'), '分派'); $('[name=ownerId]').value = 'user-9'
    submit(); await vi.waitFor(() => expect($('#form-submit').disabled).toBe(false))
    expect(confirm).toHaveBeenCalledTimes(1); expect(opts.command).not.toHaveBeenCalled()
    opts.command.mockResolvedValue({model,actor:opts.actor}); submit()
    await vi.waitFor(() => expect(opts.command.mock.calls[0]?.[0]).toMatchObject({type:'TASK_CREATE',data:{ownerId:'user-9',confirm_add_member:true}}))
  })
  it('主管给项目外账号派发第三方协同事项前须确认入组', async () => {
    p.assignees = [{ id:'user-9', username:'peer', name:'同事', external:true }]
    const dialog = vi.spyOn(ElMessageBox, 'confirm').mockRejectedValueOnce('cancel').mockResolvedValueOnce('confirm')
    mount(route('project', p.id, 'third', 'collaboration'))
    await click('[data-action=new-collab]')
    input($('[name=title]'), '交接材料')
    $('[name=ownerId]').value = 'user-9'
    opts.command.mockResolvedValue({model, actor:opts.actor})
    submit()
    await vi.waitFor(() => expect(dialog).toHaveBeenCalledTimes(1))
    expect(opts.command).not.toHaveBeenCalled()
    await vi.waitFor(() => expect($('#form-submit').disabled).toBe(false))
    submit()
    await vi.waitFor(() => expect(opts.command.mock.calls[0]?.[0]).toMatchObject({
      type:'COLLAB_CREATE', data:{ownerId:'user-9', confirm_add_member:true},
    }))
  })

  it.each(['new-issue', 'new-defect'])('普通用户登记时只显示本人为责任人 %s', async action => {
    opts.actor.role = 'TESTER'
    opts.actor.projectRoles[p.id] = 'TESTER'
    mount(route('project', p.id, 'config', action === 'new-issue' ? 'checks' : 'defects'))
    await view.action(action)
    const owner = $('select[name=owner]')
    expect(owner).toBeTruthy()
    expect([...owner.options].map(item => item.value)).toEqual([opts.actor.name])
  })

  it('按筛选后的可见项目统计最高风险，单个项目只计一次', async () => {
    p.stages[0].defects.push({status:'OPEN', title:'数据不一致', severity:'S1'})
    p.stages[1].riskLevel = 'warning'
    q.stages[0].riskLevel = 'critical'
    model.projects.push(project('9','受控目录',{classification:'CONTROLLED'}), project('10','归档',{archived:{}}))
    mount()
    const counts = selector => [...root.querySelectorAll(selector)].map(el => Number(el.textContent))
    expect(counts('.portfolio-values strong')).toEqual([3,2,2])
    expect(root.querySelectorAll('.prism-pin')).toHaveLength(2)
    const pin = root.querySelectorAll('.prism-pin')[1]
    pin.dispatchEvent(new Event('focus'))
    await nextTick()
    expect($('.portfolio-lead:not(.concealed)').textContent).toContain(pin.title)
    pin.dispatchEvent(new Event('blur'))
    await nextTick()
    expect($('.portfolio-lead:not(.concealed)').textContent).toContain('最高风险项目')
    expect(counts('.portfolio-bar b')).toEqual([1,1,0])
    input($('#project-search'), '甲')
    expect(counts('.portfolio-bar b')).toEqual([0,1,0])
    expect($('.portfolio-bar:enabled').dataset.project).toBe(p.id)
    expect([...root.querySelectorAll('.prism-pin')].map(el=>el.dataset.project)).toEqual([p.id])
    expect($('.portfolio-bar:disabled').dataset.action).toBeUndefined()
    input($('#project-search'), '受控目录')
    expect(counts('.portfolio-values strong')).toEqual([0,0,0])
    expect($('.portfolio-bar')).toBeNull()
    expect($('.prism-pin')).toBeNull()
  })

  it('只读项目不暴露质量问题，卡片只展开本人可参与项目的节点', async () => {
    opts.actor.projectRoles[8] = 'VIEWER'
    q.stages[0].defects.push({status:'OPEN', title:'非成员不可见', severity:'S1'})
    p.phases = [{name:'需求阶段', completed:true}]
    q.phases = [{name:'节点保密', completed:false}]
    mount()
    expect($('.portfolio-values div:last-child strong').textContent).toBe('0')
    await click('[data-action=layout][data-value=grid]')
    expect($('#card-plan-8')).toBeNull()
    expect(root.textContent).not.toContain('非成员不可见')
    expect($('#card-plan-7').textContent).toContain('需求阶段')
    $('#card-plan-7').open = true
    view.update({model})
    expect($('#card-plan-7').open).toBe(true)
  })

  it('preserves search focus and combines archive filters and display modes', async () => {
    q.archived = {at:'2025-02-01'}; mount(); expect(root.querySelectorAll('.stat-card')).toHaveLength(4)
    $('#project-search').focus(); input($('#project-search'),'甲'); expect(document.activeElement).toBe($('#project-search'))
    await click('[data-action=filter-project][data-value=archived]'); expect(root.textContent).toContain('没有符合条件的项目')
    await click('[data-action=reset-project-filters]'); await click('[data-value=grid]'); expect(root.querySelectorAll('.project-card')).toHaveLength(2)
    await click('[data-value=archived]'); expect($('.project-card').textContent).toContain('乙项目')
  })
  it('renders every applicable stage panel, preserves context and follows scoped permissions', async () => {
    mount(route('project','7','config')); expect($('[data-action=stage-settings]')).toBeTruthy()
    for (const s of p.stages) {
      view.update({route:route('project','7',s.key)}); const tabs = [...root.querySelectorAll('[data-action=tab][data-tab].active, .stage-tabs [data-tab]')].map(b=>b.dataset.tab)
      expect(tabs).toContain(s.key === 'third' ? 'collaboration' : 'execution')
      expect($('[data-action=jump-stage-tabs]').textContent).toContain(String(tabs.length))
      await click('[data-action=jump-stage-tabs]')
      expect(document.activeElement).toBe($('.stage-tabs .active'))
      for (const tab of tabs) { view.update({route:route('project','7',s.key,tab)}); expect($('.stage-tabs .active')?.dataset.tab, s.key+':'+tab).toBe(tab) }
    }
    view.update({route:route('project','8','system')}); expect($('[data-action=stage-settings]')).toBeTruthy()
    await click('.test-stage-link[data-stage=range]'); expect(opts.navigate).toHaveBeenCalledWith('#/project/8?stage=range&tab=overview')
  })
  it('shows restricted and missing projects without falling back to another project', () => {
    q.classification='CONTROLLED'; q.stages=[]; mount(route('project','8')); expect(root.textContent).toContain('受控项目脱敏目录'); expect($('.test-stage-link')).toBeNull()
    view.update({route:route('project','unknown')}); expect(root.textContent).toContain('未找到项目')
  })
  it('opens the worklog and its typed task independently, even with colliding IDs', async () => {
    const base = {project_id:7, title:'来自工作记录',status:'pending',can_handle:true,source_type:'worklog'}
    model.personalTodos=[{...base,id:101,task_id:1,worklog_id:101},{...base,id:100,task_id:1,worklog_id:100},
      {...base,id:102,title:'项目交付',pm_task_id:'1',worklog_id:102}]
    mount(route('tasks'))
    expect(root.querySelectorAll('.todo-row')).toHaveLength(2)
    await click('[data-action=inbox-source][data-type=todo]')
    expect(opts.openTodo).toHaveBeenLastCalledWith(expect.objectContaining({project:p, task:'1',type:'todo',record:'101'}),'source')
    await click('[data-action=inbox-task][data-type=pm]')
    expect(opts.openTodo).toHaveBeenLastCalledWith(expect.objectContaining({project:p,task:'1',type:'pm',record:'102'}),'task')
    expect($('.todo-row [data-action=inbox-task]').textContent).toBe('办理任务')
    expect($('[data-action=inbox-task][data-type=pm]').textContent).toBe('接收任务')
  })
  it('groups inbox rows and orders the earliest actionable work before read-only work', () => {
    const row = {status:'pending',owner_name:'张三',source_type:'worklog',project_id:7,can_handle:true}
    model.personalTodos=[
      {...row,id:12,task_id:12,title:'观察中',can_handle:false,due_at:'2025-01-01'},
      {...row,id:14,task_id:14,title:'早到期',due_at:'2025-02-01'},
      {...row,id:15,task_id:15,title:'晚到期',due_at:'2025-03-01'},
      {...row,id:16,task_id:16,project_id:8,title:'乙待接收'},
    ]
    mount(route('tasks'))
    expect(root.querySelectorAll('.todo-project-group')).toHaveLength(2)
    expect([...$('.todo-project-group').querySelectorAll('h3')].map(el=>el.textContent)).toEqual(['早到期','晚到期','观察中'])
    expect(root.textContent).toContain('来源未登记')
    expect(root.textContent).toContain('负责人：张三')
    expect(root.textContent).toContain('测试主管独立审核')
  })
  it('keeps the filtered project summary visible for empty results and counts only eligible reviews', () => {
    const row = {project_id:7,status:'review',requires_review:true,source_type:'worklog'}
    model.personalTodos=[{...row,id:21,task_id:21,title:'可核对',can_review:true},{...row,id:22,task_id:22,title:'已提交，等待他人'},{...row,id:23,task_id:23,project_id:8,title:'其他项目'}]
    mount({...route('tasks','7'),status:'review'})
    expect(root.querySelectorAll('.todo-row')).toHaveLength(1)
    expect($('.todo-row').textContent).toContain('可核对')
    expect($('#todo-filter-review').textContent).toContain('1')
    view.update({route:{...route('tasks','7'),status:'pending'}})
    expect(root.textContent).toContain('没有符合筛选的待办')
    expect(root.textContent).toContain('甲项目')
    expect(root.textContent).toContain('最高风险')
    expect($('.todo-count-label').textContent).toContain('项目范围内共 2 项')
  })
  it('opens the matching project list when a summary count is selected', async () => {
    q.archived = { at: '2025-02-01' }
    mount()
    await click('.stat-card[data-action=project-stat][data-value=archived]')
    expect($('.filter-tab[data-value=archived]').classList.contains('active')).toBe(true)
    expect(root.textContent).toContain('乙项目')
    expect(root.textContent).not.toContain('甲项目')
  })
  it('keeps invalid/failed inputs, prevents duplicate in-flight submission, and navigates only after a confirmed create', async () => {
    let reject; opts.command.mockImplementationOnce(()=>new Promise((_,no)=>{reject=no}));mount();await click('[data-action=new-project]');submit();expect(root.querySelectorAll('[aria-invalid=true]')).toHaveLength(2)
    input($('[name=code]'),'P-9');input($('[name=name]'),'新项目');submit();submit();expect(opts.command).toHaveBeenCalledTimes(1);expect($('#form-submit').disabled).toBe(true)
    expect(opts.command.mock.calls[0][0]).toMatchObject({type:'PROJECT_CREATE',projectId:null,stageId:null,expectedRevision:0});reject(new Error('编号已存在'));await vi.waitFor(()=>expect($('#form-error').textContent).toBe('编号已存在'));expect($('[name=name]').value).toBe('新项目');expect(opts.navigate).not.toHaveBeenCalled()
    opts.command.mockResolvedValue({model:{...model,projects:[...model.projects,project('9','新项目')]},actor:opts.actor});submit();await vi.waitFor(()=>expect(opts.navigate).toHaveBeenCalledWith('#/project/9?stage=config&tab=overview'));expect($('.modal')).toBeNull()
  })
  it('confirms abandonment, restores focus and removes handlers on unmount', async () => {
    mount();const trigger=$('[data-action=new-project]');trigger.focus();await click('[data-action=new-project]');input($('[name=name]'),'保留');vi.spyOn(window,'confirm').mockReturnValue(false);expect(view.canLeave()).toBe(false);await click('.modal-header button');expect($('[name=name]').value).toBe('保留');window.confirm.mockReturnValue(true);await click('.modal-header button');expect(document.activeElement).toBe(trigger);view.destroy();expect(root.innerHTML).toBe('')
  })
})


describe('PM 进度授权', () => {
  it('跨项目主管只看到进度、可阅读任务和日志，不能打开办理表单', async () => {
    opts.actor.projectRoles[8] = 'VIEWER'
    q.tasks.push({id:'T',title:'验收交付',status:'TODO',owner:'甲',ownerId:'user-2',stageId:q.stages[0].id})
    model.worklogs.push({id:'L',projectId:q.id,content:'提交检查记录',result:'检查完成',status:'ACTIVE',date:'2026-01-02'})
    mount(route('project',q.id,'config','execution'))
    expect(root.textContent).toContain('进度只读'); expect(root.textContent).toContain('提交检查记录')
    for (const action of ['project-pause','archive','stage-start','new-task','wl-new','new-case','record-result']) expect($(`[data-action=${action}]`)).toBeNull()
    await view.action('task-detail',{dataset:{project:q.id,id:'T'}})
    expect($('.modal').textContent).toContain('验收交付'); expect($('[data-action=task-action]')).toBeNull(); expect($('[data-action=wl-new]')).toBeNull()
    await view.action('close-modal'); await view.action('project-pause',{dataset:{project:q.id}})
    expect($('#pm-form')).toBeNull(); expect(opts.command).not.toHaveBeenCalled()
  })
  it.each(['TESTER', 'SUPERVISOR'])('缺陷回归审核和重开的入口按项目角色显示（%s）', async role => {
    opts.actor.role = role
    opts.actor.projectRoles[p.id] = role
    const defect = {id:'bug-1', title:'回归验收', status:'REGRESSION_PENDING', history:[]}
    p.stages[0].defects.push(defect)
    mount(route('project',p.id,'config','defects'))
    await view.action('defect-detail',{dataset:{id:defect.id}})
    for (const action of ['close','fail']) expect(Boolean($(`[data-actionkind=${action}]`))).toBe(role === 'SUPERVISOR')
    await view.action('close-modal')
    defect.status = 'CLOSED'
    await view.action('defect-detail',{dataset:{id:defect.id}})
    expect(Boolean($('[data-actionkind=reopen]'))).toBe(role === 'SUPERVISOR')
    await view.action('close-modal')
    defect.status = 'OPEN'
    await view.action('defect-detail',{dataset:{id:defect.id}})
    expect($('[data-actionkind=fix]')).toBeTruthy()
  })
  it('普通用户可办理项目非审核业务，但不能评审或派发', async () => {
    opts.actor.role = 'TESTER'; opts.actor.projectRoles = {7:'TESTER',8:'TESTER'}
    p.tasks.push({id:'T1',title:'已交付',ownerId:'user-1',status:'DONE'},{id:'T2',title:'进行中',ownerId:'user-1',status:'IN_PROGRESS',stageId:p.stages[0].id})
    p.taskProgress = {total:2,done:1,percent:50}; q.taskProgress = {total:0,done:0,percent:null}
    p.tasks.push({id:'peer',title:'同事交付',ownerId:'user-2',status:'TODO',stageId:p.stages[0].id}); mount(); expect(root.textContent).toContain('项目进度')
    expect(root.textContent).toContain('待处理质量事项'); expect($('[data-action=new-project]')).toBeTruthy()
    expect($('[data-action=backup]')).toBeTruthy()
    expect($('[data-action=restore]')).toBeNull()
    await view.action('restore')
    expect($('#pm-form')).toBeNull()
    view.update({route:route('project',p.id,'config','tasks')}); expect(root.textContent).toContain('同事交付'); expect(root.textContent).toContain('项目流程进度')
    expect($('[data-action=project-pause]')).toBeNull(); expect($('[data-action=stage-start]')).toBeNull()
    expect($('[data-action=stage-pause]')).toBeNull(); expect($('[data-action=archive]')).toBeNull()
    expect($('[data-action=stage-settings]')).toBeTruthy(); expect($('[data-action=new-task]')).toBeNull()
    await click('[data-action=stage-settings]')
    expect($('[name=owner]')).toBeNull(); expect($('[name=start]')).toBeTruthy()
    await click('[data-action=close-modal]')
    await view.action('task-detail',{dataset:{project:p.id,id:'T2'}})
    expect($('[data-actionkind=submit]')).toBeTruthy(); expect($('[data-action=wl-new]')).toBeTruthy()
  })
  it('主管作为成员不能代办或代填同事任务，但仍可提交自己的任务', async () => {
    q.tasks = [{id:'theirs',owner:'李四',ownerId:'user-2',status:'TODO'},{id:'mine',owner:'旧名',ownerId:'user-1',status:'TODO'}]
    mount(route('tasks'))
    for (const task of q.tasks) {
      await view.action('task-detail',{dataset:{project:q.id,id:task.id}})
      expect(Boolean($('[data-action=wl-new]'))).toBe(task.id === 'mine')
      expect(Boolean($('[data-actionkind=submit]'))).toBe(task.id === 'mine')
      await view.action('close-modal')
    }
  })
})

it('权限或任务范围刷新时，已经打开的旧任务详情不继续展示', async () => {
  p.tasks = [{id:'private',title:'之前可见的任务',status:'TODO',ownerId:'user-2'}]
  mount(route('project',p.id,'config','tasks')); await view.action('task-detail',{dataset:{project:p.id,id:'private'}})
  expect($('.modal').textContent).toContain('之前可见的任务')
  view.update({model:{...model,projects:[{...p,tasks:[]}]},actor:{...opts.actor,role:'TESTER',projectRoles:{7:'TESTER'}}})
  expect($('.modal')).toBeNull(); expect(root.textContent).not.toContain('之前可见的任务')
})

it('普通用户可以查看阶段准入条件但不能审核或派发', () => {
  opts.actor.role = 'TESTER'; opts.actor.projectRoles[7] = 'TESTER'
  mount(route('project',p.id,'config'))
  expect(root.textContent).toContain('四环节 · 三道门')
  expect($('[data-action=stage-input]')).toBeTruthy()
  for (const action of ['stage-start','stage-complete','new-task','new-collab']) expect($(`[data-action=${action}]`)).toBeNull()
  const third = p.stages.find(stage => stage.key === 'third')
  expect(() => domain.dispatch(model, {id:'collab-denied',type:'COLLAB_CREATE',projectId:p.id,stageId:third.id,
    data:{title:'新协同',kind:'配合事项',owner:'同事'}}, opts.actor, '2026-12-08T10:00:00Z')).toThrow()
})

it('按提交账号撤回，成员不能核验或撤回同事的提交', async () => {
  opts.actor.role = 'TESTER'; opts.actor.projectRoles[7] = 'TESTER'
  p.tasks.push({ id:'T', title:'待审成果', stageId:p.stages[0].id, status:'IN_PROGRESS', ownerId:opts.actor.id })
  model = domain.dispatch({...model, processedCommands:{}}, {id:'submit-T', type:'TASK_ACTION', projectId:p.id, data:{id:'T', action:'submit', evidence:'验收记录'}}, opts.actor, '2026-12-07T10:00:00Z')
  opts.model = model
  const task = model.projects[0].tasks[0]
  expect(task.submittedBy).toBe('user-1')
  task.ownerId = 'user-2'
  mount(route('project',p.id,'config','tasks'))
  await click('[data-action=task-detail]')
  expect($('[data-actionkind=verify]')).toBeNull()
  opts.command.mockResolvedValue({model, actor:opts.actor})
  await click('[data-actionkind=withdraw]'); submit()
  await vi.waitFor(() => expect($('.modal')).toBeNull())
  const withdrawal = opts.command.mock.calls[0][0]
  expect(withdrawal).toMatchObject({type:'TASK_ACTION', projectId:p.id, stageId:task.stageId, data:{id:'T',action:'withdraw'}})
  expect(domain.dispatch(model, withdrawal, opts.actor, '2026-12-07T10:01:00Z').projects[0].tasks[0].status).toBe('IN_PROGRESS')
  await view.action('close-modal')
  task.canWithdraw = false
  await click('[data-action=task-detail]'); expect($('[data-actionkind=withdraw]')).toBeNull()
  await view.action('close-modal')
  delete task.canWithdraw
  task.submittedBy = 'user-2'; task.ownerId = opts.actor.id
  await click('[data-action=task-detail]'); expect($('[data-actionkind=withdraw]')).toBeNull()
  await view.action('task-action',{dataset:{project:p.id,id:'T',actionkind:'withdraw'}})
  expect($('#pm-form')).toBeNull()
})

it('新建任务通过账号下拉框区分同名人员；项目负责人不是可改文字', async () => {
  opts.actor.role = 'SUPERVISOR'; opts.actor.projectRoles[7] = 'SUPERVISOR'
  p.assignees = [{id:'user-1',name:'同名',username:'qa-a'},{id:'user-2',name:'同名',username:'qa-b'}]
  mount(route('project',p.id,'config','tasks'))
  await click('[data-action=new-task]')
  const owner = $('select[name=ownerId]'); expect([...owner.options].map(o => o.textContent)).toEqual(['同名（qa-a）','同名（qa-b）'])
  owner.value = 'user-2'; input($('[name=title]'),'测试任务'); submit()
  expect(opts.command.mock.calls[0][0].data).toMatchObject({ownerId:'user-2'}); expect(opts.command.mock.calls[0][0].data).not.toHaveProperty('owner')
  await view.action('close-modal'); await view.action('project-profile'); await view.action('edit-project')
  expect($('[name=lead]')).toBeNull()
})

it('只读主管的列表和收件箱兼容仅含公开进度字段的快照', async () => {
  opts.actor.projectRoles = {8:'VIEWER'}
  model.projects = [{id:'8',name:'外部项目',code:'P8',classification:'INTERNAL',lifecycle:'PLANNED',
    stages:[{id:'8-config',key:'config',name:'配置项',applicable:true,status:'PLANNED'}],
    tasks:[{id:'T',title:'团队任务',stageId:'8-config',ownerId:'user-2',status:'TODO'}],taskProgress:{total:1,done:0,percent:0}}]
  mount(); expect(root.textContent).toContain('外部项目'); expect(root.textContent).toContain('进度只读')
  expect($('[data-action=backup]')).toBeNull(); expect($('[data-action=restore]')).toBeNull(); expect($('[data-action=new-project]')).toBeTruthy()
  view.update({route:route('tasks')}); expect(root.textContent).not.toContain('团队任务')
  view.update({route:route('project','8')}); expect(root.textContent).toContain('团队任务')
})


it('准入只承认绑定的负责人账号；历史自由文本不算合格负责人', () => {
  Object.assign(p, Object.fromEntries(['basis','knownAt','knownEvidence','start','end','chief','lead','product','technical','tester'].map(k => [k,'已登记'])))
  const facts = () => gates(p,p.stages[0]).global.find(g => g.key === 'projectFacts').ok
  expect(facts()).toBe(false); p.leadId='user-1'; expect(facts()).toBe(true)
})

it('裁剪阶段的任务保留历史详情，退出办理与复核收件箱', async () => {
  const s = p.stages[0]
  s.applicable = false; s.status = 'CANCELLED'
  p.tasks = [
    {id:'old-own',title:'个人历史交付',ownerId:'user-1',stageId:s.id,status:'TODO',applicable:false,canRecord:false,canReview:false},
    {id:'old-review',title:'历史复核',ownerId:'user-2',stageId:s.id,status:'IN_REVIEW',applicable:false,canRecord:false,canReview:false},
  ]
  mount(route('tasks'))
  expect(root.textContent).not.toContain('历史交付')
  expect(root.textContent).not.toContain('历史复核')
  for (const task of p.tasks) {
    await view.action('task-detail',{dataset:{project:p.id,id:task.id}})
    expect($('.modal').textContent).toContain(task.title)
    expect($('[data-action=wl-new]')).toBeNull()
    expect($('[data-action=task-action]')).toBeNull()
    await view.action('close-modal')
  }
})

it('没有工作记录时可查本人任务，待办计数保持独立，不显示他人或已锁定任务', async () => {
  const mine = {id:'task-1', title:'负责交付', ownerId:'user-1', status:'TODO', applicable:true, canRecord:true}
  p.tasks = [mine, {...mine, id:'peer', ownerId:'user-2'}, {...mine, id:'done', status:'DONE'},
    {...mine, id:'trim', applicable:false}, {...mine, id:'lock', stageId:p.stages[0].id}]
  p.stages[0].status = 'COMPLETED'
  q.tasks = [{...mine, title:'先处理', status:'IN_PROGRESS'}]
  mount(route('tasks'))
  expect($('.delivery-head span').textContent).toBe('2')
  expect($('.delivery-title').textContent).toContain('先处理')
  expect($('.todo-row')).toBeNull()
  await click('.delivery-title')
  expect($('.modal').textContent).toContain('乙项目')
  await click('[data-action=close-modal]')
  await click('.delivery-record')
  expect(opts.navigate).toHaveBeenCalledWith(expect.stringContaining('project=8&task=task-1&compose=1'))
  view.update({route:route('tasks','7')})
  expect($('.delivery-head span').textContent).toBe('1')
  view.update({actor:{...opts.actor, projectRoles:{7:'VIEWER'}}})
  expect($('.delivery-title')).toBeNull()
})

it('列表只给本人进行中的任务提供记录快捷入口，沿用对应项目和任务', async () => {
  const mine = { id:'task-1', title:'本人交付', ownerId:'user-1', status:'IN_PROGRESS', applicable:true, canRecord:true }
  p.tasks = [mine]
  q.tasks = [{ ...mine, ownerId:'user-2' }]
  mount()
  const shortcut = '.project-shortcut [data-action=wl-new]'
  expect(root.querySelectorAll(shortcut)).toHaveLength(1)
  await click(shortcut)
  expect(opts.navigate).toHaveBeenCalledWith(expect.stringContaining('project=7&task=task-1&compose=1'))
  mine.canRecord = false
  view.update({model})
  expect($(shortcut)).toBeNull()
})

it('我的待办未展开时也能搜索第三项并恢复列表', async () => {
  p.tasks = ['一','二','三'].map(id => ({ id, title:'交付' + id, ownerId:'user-1', status:'IN_PROGRESS', applicable:true, canRecord:true }))
  mount(route('tasks'))
  expect(root.querySelectorAll('.delivery-title')).toHaveLength(2)
  input($('.delivery-search'), '交付三')
  await Promise.resolve()
  expect(root.querySelectorAll('.delivery-title')).toHaveLength(1)
  expect($('.delivery-title').textContent).toContain('交付三')
  input($('.delivery-search'), '')
  await click('.task-wave')
  expect(root.querySelectorAll('.delivery-title')).toHaveLength(3)
})

it('项目档案分区按可见字段生成，键盘定位不提交也不重置草稿', async () => {
  mount()
  await click('[data-action=new-project]')
  input($('#pm-form [name=name]'), '项目分区测试')
  expect($('.form-jumps [aria-controls=profile-section-currentPhase]')).toBeNull()
  await click('.form-jumps [aria-controls=profile-section-basis]')
  expect(document.activeElement).toBe($('#profile-section-basis'))
  expect($('#pm-form [name=name]').value).toBe('项目分区测试')
  expect(opts.command).not.toHaveBeenCalled()
})

it('从任务标题打开办理，取消返回详情且只展示本任务的可见历史', async () => {
  p.tasks.push({id:'T', title:'回归验收', stageId:p.stages[0].id, status:'IN_PROGRESS', ownerId:opts.actor.id, evidence:'<附件>'})
  const entry = {type:'TASK_ACTION', objectId:'T', projectId:p.id, action:'退回交付任务', actor:'甲', at:'2026-12-10T00:00:00Z'}
  model.audit.push(entry, {...entry, projectId:q.id, action:'跨项目'}, {...entry, objectId:'T2', action:'其他任务'})
  mount(route('project',p.id,'config','tasks'))
  await click('.title-cell [data-action=task-detail]')
  expect($('.task-trail').textContent).toContain('退回交付任务')
  expect($('.task-trail').textContent).not.toMatch(/跨项目|其他任务/)
  await click('[data-actionkind=submit]')
  expect($('#form-submit').textContent).toContain('提交验证')
  expect($('.task-transition blockquote').textContent).toContain('<附件>')
  await click('.modal-foot [data-action=close-modal]')
  expect($('#modal-title').textContent).toBe('回归验收')
  expect(opts.command).not.toHaveBeenCalled()
})

it('本人从待办直接接收和提交，确认前不写入，接收优先于提交', async () => {
  const task = {id:'mine', title:'复核清单', ownerId:'user-1', status:'TODO', applicable:true, canRecord:true}
  p.tasks = [task]
  mount(route('tasks'))
  expect($('.inbox-heading').textContent).toContain('工作记录待办 0 项')
  expect($('.delivery-handle').textContent).toBe('接收并开始')
  await click('.delivery-title')
  expect($('.modal-foot .primary').dataset.actionkind).toBe('start')
  await click('.modal-foot [data-action=close-modal]')
  await click('.delivery-handle')
  expect($('#form-submit').textContent).toContain('开始任务')
  await click('.modal-foot [data-action=close-modal]')
  task.status = 'IN_PROGRESS'
  view.update({model})
  await click('.delivery-handle')
  expect($('#pm-form [name=evidence]')).toBeTruthy()
  expect(opts.command).not.toHaveBeenCalled()
  await click('.modal-foot [data-action=close-modal]')
  task.canRecord = false
  view.update({model})
  expect($('.delivery-handle')).toBeNull()
})

it('提交后回执读取服务端返回的本项目任务状态，不能把接收或提交当成完成', async () => {
  const task = { id:'mine', title:'验证支付链路', ownerId:'user-1', status:'TODO', applicable:true, canRecord:true }
  p.tasks = [task]
  q.tasks = [{ ...task, title:'其他项目', status:'DONE' }]
  mount(route('tasks'))
  await click('.delivery-handle')
  opts.command.mockResolvedValue({ model:{ ...model, projects:[q, { ...p, tasks:[{ ...task, status:'IN_PROGRESS' }] }] } })
  submit()
  await vi.waitFor(() => expect($('.toast')?.textContent).toContain('处理中'))
  expect($('.toast').textContent).toContain(task.title)
  expect($('.toast').textContent).not.toContain('验证完成')
})

it('节点时间轴复用项目筛选、关键节点和目录脱敏，打开正确项目', async () => {
  p.currentPhaseInfo = { name:'提交测评', deadlineAt:'2026-12-11T17:00:00Z', riskLevel:'critical' }
  q.classification = 'CONTROLLED'
  q.currentPhaseInfo = { name:'受控节点内容', deadlineAt:'2026-12-15T17:00:00Z' }
  model.projects.push(project('9','旧项目',{ archived:{}, currentPhaseInfo:p.currentPhaseInfo }))
  mount()
  await click('[data-action=layout][data-value=schedule]')
  expect(root.querySelectorAll('.schedule .line')).toHaveLength(3)
  expect(root.querySelectorAll('.schedule .pin')).toHaveLength(1)
  expect($('.schedule .pin.alert').getAttribute('aria-label')).toContain('2026-12-12 01:00')
  expect($('.schedule').textContent).not.toContain('受控节点内容')
  expect($('.schedule').textContent).toContain('受控目录')
  input($('#project-search'), '甲项目')
  expect(root.querySelectorAll('.schedule .line')).toHaveLength(1)
  await click('.schedule .pin')
  expect(opts.navigate).toHaveBeenCalledWith(expect.stringContaining('/project/7'))
  await click('[data-action=layout][data-value=list]')
  expect($('.schedule')).toBeNull()
  expect($('.project-ledger').textContent).toContain('甲项目')
  expect($('.project-ledger').textContent).not.toContain('乙项目')
})
