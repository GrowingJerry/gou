import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import ElementPlus, { ElMessageBox } from 'element-plus'
import Records from '../Records.vue'
import KnowledgeWorkspace from '../KnowledgeWorkspace.vue'
import * as api from '@/api/platform'

vi.mock('@/api/platform', () => ({ __v_isRef: false, list: vi.fn(), getRecord: vi.fn(), documentRevision: vi.fn(), save: vi.fn(), remove: vi.fn(), run: vi.fn() }))
vi.mock('vue-router', () => ({ useRoute: () => ({ query: {} }), useRouter: () => ({ replace: vi.fn() }) }))
const local = { id: 1, title: '本地知识', category: '测试实践', content: '正文', tags: [], status: 'published', source_ref: '' }
const external = { ...local, id: 2, title: '外部文档', source_ref: 'tdsp:7:2' }
let wrapper
const open = async (component = Records, props = {}) => {
  wrapper = mount(component, { props: { project: 7, kind: 'knowledge', manage: true, ...props }, global: { plugins: [ElementPlus], stubs: { teleport: true, RecordEditor: true, RouterLink: true, ElSelect: true, ElOption: true } } })
  await flushPromises()
}
const button = label => wrapper.findAll('button').find(node => node.text() === label)
beforeEach(() => {
  vi.resetAllMocks()
  api.list.mockResolvedValue({ results: [local, external], total: 2, editable: true })
  api.getRecord.mockResolvedValue(external)
})
afterEach(() => { wrapper?.unmount(); vi.restoreAllMocks() })

describe('外部文档只读边界', () => {
  it('retains a rejected plan confirmation and submits refreshed execution evidence', async () => {
    api.list.mockResolvedValue({ results: [{ id: 9, name: '回归计划' }], total: 1, editable: true })
    const row = { id: 10, version: 'case-v1', suggested: 'passed', execution: { run_id: 9 } }
    const preview = token => ({ data: { confirmation: token, plan: { version: 'v2' }, cases: [row] } })
    api.run.mockResolvedValueOnce(preview('first')).mockRejectedValueOnce({ response: { data: { message: '证据已变更' } } })
      .mockResolvedValueOnce(preview('second')).mockResolvedValueOnce({ data: { report_id: 99 } })
    await open(Records, { kind: 'plans' })
    await button('汇总结果').trigger('click')
    await flushPromises()
    await button('确认汇总').trigger('click')
    await flushPromises()
    expect(wrapper.text()).toContain('证据已变更')
    await button('刷新执行证据').trigger('click')
    await flushPromises()
    await button('确认汇总').trigger('click')
    await flushPromises()
    expect(api.run).toHaveBeenLastCalledWith(7, 'plan', { id: 9, plan_version: 'v2', confirmation: 'second',
      results: [{ case_id: 10, status: 'passed', version: row.version, execution: row.execution }] })
  })

  it('lets a manager save an adopted AI case while keeping upstream cases read only', async () => {
    const draft = { id: 9, case_id: 'TC-9', name: '已采纳候选', status: 'draft', source_ref: 'ai:REQ-15 v1' }
    const imported = { ...draft, id: 10, case_id: 'ZT-10', name: '外部用例', source_ref: 'zentao:7:10' }
    api.list.mockResolvedValue({ results: [draft, imported], total: 2, editable: true })
    api.save.mockResolvedValue({ message: 'ok' })
    await open(Records, { kind: 'cases' })
    const rows = wrapper.findAll('tbody tr')
    expect(rows[1].text()).not.toContain('编辑')
    await button('编辑').trigger('click')
    expect(wrapper.getComponent({ name: 'RecordEditor' }).props('row')).toEqual(draft)
    wrapper.getComponent({ name: 'RecordEditor' }).vm.$emit('save', { name: '更正已采纳候选' })
    await flushPromises()
    expect(api.save).toHaveBeenCalledWith(7, 'cases', 9, { name: '更正已采纳候选' })
  })

  it('allows an assigned member to edit and complete their own server-scoped todos', async () => {
    const todo = { id: 9, title: '本人待办', status: 'pending', priority: 'normal', requires_review: false, can_edit:true, can_handle:true }
    api.list.mockResolvedValue({ results: [todo], total: 1, editable: true })
    api.save.mockResolvedValue({ message: 'ok' })
    api.run.mockResolvedValue({ message: 'ok' })
    vi.spyOn(ElMessageBox, 'confirm').mockResolvedValue('confirm')
    await open(Records, { kind: 'todos', manage: false })
    expect(button('新建待办事项')).toBeUndefined()
    await button('编辑').trigger('click')
    expect(wrapper.getComponent({ name: 'RecordEditor' }).props('row')).toEqual(todo)
    wrapper.getComponent({ name: 'RecordEditor' }).vm.$emit('save', { title: '更正本人待办' })
    await flushPromises()
    expect(api.save).toHaveBeenLastCalledWith(7, 'todos', 9, { title: '更正本人待办' })
    api.list.mockResolvedValue({ results: [{ ...todo, status: 'done' }], total: 1, editable: true })
    await button('标为完成').trigger('click')
    await flushPromises()
    expect(api.run).toHaveBeenCalledWith(7, 'complete', { id: 9 })
    expect(button('标为完成')).toBeUndefined()
    expect(wrapper.text()).toContain('已完成')
  })

  it('按对象动作分别授权转派和核对，主管身份不能替代可复核标记', async () => {
    const todo = { id:9, title:'同事的核对任务', status:'pending', requires_review:true, can_assign:true }
    api.list.mockResolvedValue({ results:[todo], total:1, editable:true })
    await open(Records, {kind:'todos', manage:true})
    expect(button('转派')).toBeDefined()
    expect(button('完成核对')).toBeUndefined()
    expect(button('编辑')).toBeUndefined()
    api.list.mockResolvedValue({ results:[{...todo,can_assign:false,can_review:true}], total:1, editable:true })
    await wrapper.find('form').trigger('submit'); await flushPromises()
    expect(button('转派')).toBeUndefined()
    expect(button('完成核对')).toBeDefined()
  })

  it('团队详情带进度范围，即使返回对象有可办标记也保持只读', async () => {
    const todo = {id:9,title:'团队可见',status:'pending',can_assign:true,can_edit:true,can_handle:true}
    api.getRecord.mockResolvedValue(todo)
    await open(Records,{kind:'todos',progress:true,record:'9'})
    expect(api.list).toHaveBeenCalledWith(7,'todos',expect.objectContaining({scope:'progress'}))
    expect(api.getRecord).toHaveBeenCalledWith(7,'todos','9',expect.objectContaining({scope:'progress'}))
    expect(button('标为完成')).toBeUndefined()
    expect(button('转派')).toBeUndefined()
  })

  it('个人普通待办深链仅请求目标任务，处理回执后通知收件箱刷新', async () => {
    api.getRecord.mockResolvedValue({id:9,title:'本人待办',status:'pending',can_handle:true})
    api.run.mockResolvedValue({message:'ok',data:{status:'done'}})
    vi.spyOn(ElMessageBox,'confirm').mockResolvedValue('confirm')
    await open(Records,{kind:'todos',detailOnly:true,record:'9'})
    expect(api.list).not.toHaveBeenCalled()
    await button('标为完成').trigger('click'); await flushPromises()
    expect(api.run).toHaveBeenCalledWith(7,'complete',{id:9})
    expect(wrapper.emitted('changed')).toHaveLength(1)
    expect(button('标为完成')).toBeUndefined()
  })

  it('still respects server editability and external source restrictions for member todos', async () => {
    api.list.mockResolvedValue({ results: [{ id: 9, title: '本人待办', status: 'pending' }], total: 1, editable: false })
    await open(Records, { kind: 'todos', manage: false })
    expect(button('新建待办事项')).toBeUndefined()
    expect(button('编辑')).toBeUndefined()
    expect(button('标为完成')).toBeUndefined()
    wrapper.unmount()
    api.list.mockResolvedValue({ results: [{ id: 9, title: '外部待办', status: 'pending', source_ref: 'tdsp:7:9' }], total: 1, editable: true })
    await open(Records, { kind: 'todos', manage: false, source: 'tdsp' })
    expect(button('新建待办事项')).toBeUndefined()
    expect(button('编辑')).toBeUndefined()
    expect(button('标为完成')).toBeUndefined()
    expect(api.save).not.toHaveBeenCalled()
    expect(api.run).not.toHaveBeenCalled()
  })

  it('keeps legacy detail revision reading but never offers creation even when can_append is true', async () => {
    api.documentRevision.mockResolvedValue({ name: '上游正文', can_append: true, selected: 2, latest: 2, revisions: [{ id: 1, label: 'v1' }, { id: 2, label: 'v2' }], fields: [{ label: '范围', value: '登录测试' }] })
    await open(Records, { record: '2' })
    await button('读取文档助手正文').trigger('click')
    await flushPromises()
    expect(wrapper.text()).toContain('登录测试')
    expect(wrapper.text()).not.toContain('创建修订')
    expect(wrapper.text()).not.toContain('修订说明')
    const select = wrapper.findComponent({ name: 'ElSelect' })
    select.vm.$emit('change', 1)
    await flushPromises()
    expect(api.documentRevision).toHaveBeenLastCalledWith(7, 2, 1)
    expect(api.save).not.toHaveBeenCalled()
    expect(api.run).not.toHaveBeenCalled()
  })

  it('requires manage permission even when the list claims to be editable', async () => {
    await open(Records, { manage: false })
    expect(button('新建文章')).toBeUndefined()
    expect(button('编辑')).toBeUndefined()
    expect(button('删除')).toBeUndefined()
  })

  it('keeps external source rows read only while local records remain editable', async () => {
    await open()
    const rows = wrapper.findAll('.el-table__body tbody tr')
    expect(rows[0].text()).toContain('编辑')
    expect(rows[1].text()).not.toContain('编辑')
    expect(rows[1].text()).not.toContain('删除')
    await wrapper.setProps({ source: 'tdsp' })
    await flushPromises()
    expect(button('编辑')).toBeUndefined()
    expect(button('同步文档助手')).toBeUndefined()
  })

  it('does not allow the knowledge card view to edit or delete upstream document copies', async () => {
    await open(KnowledgeWorkspace)
    const cards = wrapper.findAll('.knowledge-card')
    expect(cards[0].text()).toContain('编辑')
    expect(cards[1].text()).not.toContain('编辑')
    expect(cards[1].text()).not.toContain('删除')
    expect(cards[1].text()).toContain('查看正文与版本')
  })
})
