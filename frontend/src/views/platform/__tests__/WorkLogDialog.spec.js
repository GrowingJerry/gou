import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createWorkLog, updateWorkLog, workLog } from '@/api/platform'
import WorkLogDialog from '../WorkLogDialog.vue'

vi.mock('@/api/platform', () => ({createWorkLog:vi.fn(), updateWorkLog:vi.fn(), workLog:vi.fn(), newRequestKey:() => 'new-key'}))
const project = {id:1, name:'记录项目'}
const todo = {id:7, project_id:1, stage:'system', title:'校对清单'}
const pm = {...todo, id:'7', pm:true, title:'查验交付'}
const tasks = [todo, pm, {...pm, id:'pm:7', title:'已存在的交付编号'}]
let wrapper
function open(props = {}) {
  wrapper = mount(WorkLogDialog, {props:{mode:'create', projects:[project], tasks, projectId:'1', stage:'system',
    today:'2026-01-03', ...props}, global:{stubs:{ElDialog:{template:'<section><slot/><slot name="footer"/></section>'}}}})
}
const select = () => wrapper.findAll('select')[2]
const sourceLabel = task => task.title + (task.pm ? '（交付任务）' : '（普通待办）')
const option = title => select().findAll('option').find(o => o.text() === title)
const selectedTitle = () => select().element.selectedOptions[0]?.textContent
async function submit() { await wrapper.get('form').trigger('submit'); await flushPromises() }
beforeEach(() => {vi.clearAllMocks()})
afterEach(() => {wrapper?.unmount()})

it('同一阶段中待办和交付的编号相同，手动选择后分别提交对应来源', async () => {
  open()
  const choices = [option(sourceLabel(todo)), option(sourceLabel(pm)), option(tasks[2].title)].map(o => o.element.value)
  expect(choices[0]).toBe('7')
  expect(choices[2]).toBe('pm:7')
  expect(new Set(choices).size).toBe(3)
  await select().setValue(choices[0]); await submit()
  expect(createWorkLog.mock.calls.at(-1)[1]).toMatchObject({task_id:7})
  expect(createWorkLog.mock.calls.at(-1)[1]).not.toHaveProperty('pm_task_id')
  await select().setValue(choices[1]); await submit()
  expect(createWorkLog.mock.calls.at(-1)[1]).toMatchObject({task_id:null, pm_task_id:'7'})
})

it.each([todo, pm])('更正时还原原链接 $title，即使可选列表只剩其他来源的同编号任务', async original => {
  const entry = {id:3, version:2, project_id:1, stage:'system', task:original.title,
    task_id:original.pm ? null : 7, pm_task_id:original.pm ? '7' : ''}
  open({mode:'correct', entry, tasks:[original.pm ? todo : pm]})
  expect(selectedTitle()).toBe(sourceLabel(original))
  await submit()
  const data = updateWorkLog.mock.calls.at(-1)[2]
  expect(data.task_id).toBe(original.pm ? null : 7)
  expect(data.pm_task_id).toBe(original.pm ? '7' : undefined)
})

it.each([todo, pm])('文本预填能够区分同编号的任务 $title', async task => {
  open({mode:'recognize', draft:`今天在记录项目的系统测试完成${task.title}。成果：确认。`})
  await flushPromises()
  expect(selectedTitle()).toBe(sourceLabel(task))
  await submit()
  const data = createWorkLog.mock.calls.at(-1)[1]
  expect(data.task_id).toBe(task.pm ? null : 7)
  expect(data.pm_task_id).toBe(task.pm ? '7' : undefined)
})

it('交付详情预填保留来源，其他项目或阶段的编号不改变可选值', async () => {
  open({prefill:{taskId:'7', pmTask:true}})
  expect(selectedTitle()).toBe(sourceLabel(pm))
  await wrapper.setProps({tasks:[pm, {...todo, project_id:2}, {...todo, stage:'range'}]})
  expect(select().element.value).toBe('7')
  await submit()
  expect(createWorkLog.mock.calls.at(-1)[1]).toMatchObject({task_id:null, pm_task_id:'7'})
})

it('可选任务刷新时已选来源消失，要求重新选择，保留同编号另一来源', async () => {
  open({prefill:{taskId:'7', pmTask:true}})
  await wrapper.setProps({tasks:[todo]})
  expect(select().element.value).toBe('')
  await submit()
  expect(createWorkLog).not.toHaveBeenCalled()
  await select().setValue('7'); await submit()
  expect(createWorkLog.mock.calls.at(-1)[1]).toMatchObject({task_id:7})
  expect(createWorkLog.mock.calls.at(-1)[1]).not.toHaveProperty('pm_task_id')
})

it('版本冲突时显示最新内容，本地修改和其他人的未冲突修改分别保留', async () => {
  const entry = {id:3,version:2,project_id:1,stage:'system',task_id:7,task:todo.title,can_edit:true,
    work_date:'2026-01-03',content:'旧工作',outcome:'旧成果'}
  updateWorkLog.mockRejectedValueOnce({response:{status:409,data:{message:'记录已更新'}}}).mockResolvedValue({})
  workLog.mockResolvedValue({...entry,version:3,outcome:'同事补充的成果'})
  open({mode:'correct',entry})
  await wrapper.findAll('textarea')[0].setValue('我的工作修改')
  await wrapper.findAll('textarea').at(-1).setValue('更正依据')
  await submit()
  expect(wrapper.text()).toContain('同事补充的成果')
  expect(wrapper.get('[form=wb-log-form]').element.disabled).toBe(true)
  await wrapper.findAll('button').find(b => b.text().includes('采用最新版本')).trigger('click')
  await submit()
  expect(updateWorkLog).toHaveBeenLastCalledWith(1,3,expect.objectContaining({version:3,content:'我的工作修改',outcome:'同事补充的成果',reason:'更正依据'}))
})

it('新记录必须明确选择关联方式，更换项目或阶段后不沿用原任务', async () => {
  open()
  expect(select().element.value).toBe('')
  await submit()
  expect(createWorkLog).not.toHaveBeenCalled()
  await select().setValue('none')
  await submit()
  expect(createWorkLog.mock.calls[0][1]).toMatchObject({task_id:null})
  await select().setValue('7')
  await wrapper.findAll('select')[1].setValue('project')
  expect(select().element.value).toBe('')
  await submit()
  expect(createWorkLog).toHaveBeenCalledTimes(1)
})

it('工作记录分组计数独立更新且不产生额外写入', async () => {
  open()
  await wrapper.get('.entry-outcome textarea').setValue('阶段核对')
  expect(wrapper.findAll('.entry-counter').map(el=>el.text())).toEqual(['4 / 4000','0 / 4000'])
  expect(createWorkLog).not.toHaveBeenCalled()
})
