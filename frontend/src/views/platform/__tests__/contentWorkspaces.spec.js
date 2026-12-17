import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import ElementPlus from 'element-plus'
import KnowledgeWorkspace from '../KnowledgeWorkspace.vue'
import DocumentWorkspace from '../DocumentWorkspace.vue'
import ContentRecordDetail from '../ContentRecordDetail.vue'
import DocumentConversation from '../DocumentConversation.vue'
import * as api from '@/api/platform'
import { loadWorkflow, sendWorkflow } from '@/api/projectWorkflow'

vi.mock('@/api/projectWorkflow', () => ({ loadWorkflow: vi.fn(), sendWorkflow: vi.fn() }))
const nav = vi.hoisted(() => ({ query:{}, push:vi.fn() }))

vi.mock('@/api/platform', () => ({
  list: vi.fn(), getRecord: vi.fn(), save: vi.fn(), remove: vi.fn(), run: vi.fn(), integrationList: vi.fn(), integrationRevision: vi.fn(),
  documentIntegrationEntry: vi.fn(), documentRevision: vi.fn(), appendDocumentRevision: vi.fn(), newRequestKey: vi.fn(),
}))
vi.mock('vue-router', () => ({ useRoute: () => nav, useRouter: () => ({ replace: vi.fn(), push: nav.push }) }))

const article = (id, extra = {}) => ({ id, title: `知识 ${id}`, category: '测试实践', content: '正文', tags: [], status: 'published', source_ref: '', ...extra })
const revision = { name: '测试计划', selected: 2, latest: 2, can_append: true, revisions: [{ id: 1, label: 'v1' }, { id: 2, label: 'v2' }], fields: [{ label: '范围', value: '登录模块' }] }
let wrapper
const open = async (component, props = {}, stubs = {}) => {
  wrapper = mount(component, { props: { project: 7, manage: true, ...props }, global: { plugins: [ElementPlus], stubs: { teleport: true, RecordEditor: true, ...stubs } } })
  await flushPromises()
  return wrapper
}
const button = text => wrapper.findAll('button').find(item => item.text().includes(text))
async function openKnowledgeEditor(row) {
  if (row) api.list.mockResolvedValue({ results: [row], total: 1, editable: true })
  await open(KnowledgeWorkspace, {}, { RecordEditor: false, teleport: false })
  await button(row ? '编辑' : '登记知识').trigger('click')
  await flushPromises()
}
const saveKnowledge = async () => {
  const save = wrapper.findAllComponents({ name: 'ElButton' }).find(item => item.text() === '保存')
  await save.trigger('click')
  await flushPromises()
}
const editorField = label => {
  const item = wrapper.findAllComponents({ name: 'ElFormItem' }).find(item => item.props('label') === label)
  expect(item, `表单缺少「${label}」`).toBeDefined()
  return item.get('input, textarea')
}
beforeEach(() => { nav.query = {}; vi.resetAllMocks(); api.list.mockResolvedValue({ results: [], total: 0, editable: true }); api.integrationList.mockResolvedValue({ results: [], total: 0, editable: false }); api.documentIntegrationEntry.mockResolvedValue({ url: null }) })
afterEach(() => { wrapper?.unmount(); vi.unstubAllGlobals() })

describe('知识与文档工作区', () => {
  it('aborts a pending conversation read and clears the draft on project change', async () => {
    let resolveOld
    api.integrationList.mockImplementationOnce(() => new Promise(resolve => { resolveOld = resolve }))
    await open(DocumentConversation)
    await button('浏览项目文档').trigger('click')
    const signal = api.integrationList.mock.calls[0][3]
    await wrapper.get('input').setValue('旧项目草稿')
    await wrapper.setProps({ project: 8 })
    expect(signal.aborted).toBe(true)
    resolveOld({ results: [article(17)], total: 1 })
    await flushPromises()
    expect(wrapper.get('input').element.value).toBe('')
    expect(wrapper.find('.chat-turn').exists()).toBe(false)
  })

  it('opens the revision actually returned for the matching field', async () => {
    const row = article(3)
    api.integrationList.mockResolvedValue({ results: [row], total: 1 })
    api.integrationRevision.mockResolvedValue({ ...revision, selected: 1 })
    await open(DocumentConversation)
    await button('浏览项目文档').trigger('click')
    await flushPromises()
    await button('在此文档中查找').trigger('click')
    await wrapper.get('input').setValue('范围')
    await wrapper.get('form').trigger('submit')
    await flushPromises()
    expect(wrapper.get('dd').text()).toBe('登录模块')
    await button('打开引用版本').trigger('click')
    expect(wrapper.emitted('open')[0]).toEqual([row, 1])
  })
  it('opens the import dialog from the directory and keeps the directory visible for expert reviews', async () => {
    await open(KnowledgeWorkspace, {}, { KnowledgeImport: { template: '<div role="dialog">选择文件</div>' }, ExpertWorkspace: true })
    expect(button('导入文件')).toBeDefined()
    await button('导入文件').trigger('click')
    expect(wrapper.get('[role="dialog"]').text()).toContain('选择文件')
    expect(button('专家评审与复用')).toBeUndefined()
    await button('专家意见').trigger('click')
    expect(wrapper.find('.knowledge-directory').exists()).toBe(true)
    expect(wrapper.find('expert-workspace-stub').exists()).toBe(true)
  })

  it('专家目录只显示资料与评审，并从同一篇可见文章打开详情和编辑', async () => {
    nav.query = { project: '7', expert: 'opinions', opinion: '14', version: '2' }
    const row = article(3, { category: '专家意见' })
    api.list.mockResolvedValue({ results: [row], total: 1, editable: true })
    api.getRecord.mockResolvedValue(row)
    await open(KnowledgeWorkspace, {}, { ExpertWorkspace: true, ContentRecordDetail: true })
    const workspace = wrapper.getComponent({ name: 'ExpertWorkspace' })
    expect(button('专家意见').text()).toContain('1 篇')
    expect(wrapper.find('[aria-label="搜索知识"]').exists()).toBe(false)
    expect(workspace.props()).toMatchObject({ opinionId: 14, selectedVersion: 2, articleEditable: true })
    workspace.vm.$emit('view-article', 3)
    await flushPromises()
    expect(wrapper.getComponent({ name: 'ContentRecordDetail' }).props('row')).toEqual(row)
    wrapper.getComponent({ name: 'ContentRecordDetail' }).vm.$emit('close')
    workspace.vm.$emit('edit-article', 3)
    await flushPromises()
    expect(wrapper.getComponent({ name: 'RecordEditor' }).props('row')).toEqual(row)
    const refresh = workspace.props('materialRefresh')
    wrapper.getComponent({ name: 'RecordEditor' }).vm.$emit('save', { title: '业务规则' })
    await flushPromises()
    expect(api.save).toHaveBeenCalledWith(7, 'knowledge', 3, { title: '业务规则' })
    expect(workspace.props('materialRefresh')).toBeGreaterThan(refresh)
    await button('软测标准').trigger('click')
    expect(wrapper.findComponent({ name: 'ExpertWorkspace' }).exists()).toBe(false)
    expect(wrapper.find('[aria-label="搜索知识"]').exists()).toBe(true)
  })

  it('shows the original document assistant even when project documents cannot be loaded', async () => {
    nav.query = { project: '7', stage: 'config' }
    api.documentIntegrationEntry.mockResolvedValue({ url: 'https://web.example.test/tdsp/' })
    api.integrationList.mockRejectedValueOnce(new Error('未配置有效的来源服务与项目映射'))
      .mockResolvedValue({ results: [article(3)], total: 1 })
    await open(DocumentWorkspace)
    const entry = wrapper.get('a[href="https://web.example.test/tdsp/"]')
    expect(entry.text()).toContain('打开文档助手原系统')
    expect(entry.attributes('target')).toBe('_blank')
    expect(entry.attributes('rel')).toContain('noreferrer')
    const alert = wrapper.get('[role="alert"]')
    expect(alert.text()).toContain('加载失败')
    await flushPromises()
    expect(api.integrationList).toHaveBeenCalledTimes(1)
    await alert.get('button').trigger('click')
    await flushPromises()
    expect(api.integrationList).toHaveBeenCalledTimes(2)
    expect(wrapper.find('[role="alert"]').exists()).toBe(false)
    expect(wrapper.get('tbody').text()).toContain('知识 3')
    await wrapper.setProps({ mode: 'reports' })
    expect(wrapper.find('a[href="https://web.example.test/tdsp/"]').exists()).toBe(false)
  })

  it('keeps the five standard directories visible when empty and preserves legacy categories', async () => {
    api.list.mockResolvedValue({ results: [article(1)], total: 1, editable: true })
    await open(KnowledgeWorkspace)
    for (const directory of ['用例库', '软测知识', '软测标准', '甲方意见', '专家意见']) {
      expect(button(directory)).toBeDefined()
      expect(button(directory).text()).toContain('0')
    }
    expect(button('测试实践').text()).toContain('1')
    await button('专家意见').trigger('click')
    expect(wrapper.findAll('.knowledge-card')).toHaveLength(0)
  })

  it('keeps documents read only for managers while reading latest and historical revisions', async () => {
    api.integrationList.mockResolvedValue({ results: [article(3, { source_ref: 'tdsp:4:5' })], total: 1, editable: true })
    api.getRecord.mockResolvedValue(article(3, { source_ref: 'tdsp:4:5' }))
    api.integrationRevision.mockResolvedValue(revision)
    await open(DocumentWorkspace, { manage: true })
    expect(button('同步文档助手')).toBeUndefined()
    expect(button('编辑')).toBeUndefined()
    await button('正文 / 版本').trigger('click')
    await flushPromises()
    expect(wrapper.text()).toContain('登录模块')
    expect(wrapper.find('input[aria-label="新版本"]').exists()).toBe(false)
    expect(button('创建修订')).toBeUndefined()
    api.integrationRevision.mockResolvedValue({ ...revision, selected: 1 })
    await wrapper.get('select[aria-label="文档修订"]').setValue('1')
    await flushPromises()
    expect(api.integrationRevision).toHaveBeenLastCalledWith(7, 3, 1)
    expect(api.getRecord).not.toHaveBeenCalled()
    expect(api.list).not.toHaveBeenCalled()
    expect(api.documentRevision).not.toHaveBeenCalled()
    for (const mutation of [api.run, api.save, api.remove, api.appendDocumentRevision]) expect(mutation).not.toHaveBeenCalled()
  })

  it('只引用已选的来源版本，网络未确认时重用请求编号，成功后回到原阶段', async () => {
    nav.query = { project:'7', stage:'config', type:'PLAN' }
    api.newRequestKey.mockReturnValue('stable-key')
    loadWorkflow.mockResolvedValue({model:{projects:[{id:'7',revision:3,stages:[{id:'7-config',key:'config',applicable:true,docs:[{type:'PLAN'}]}]}]}})
    api.integrationList.mockResolvedValue({results:[article(3)],total:1})
    api.integrationRevision.mockResolvedValue({...revision,selected:1})
    sendWorkflow.mockRejectedValueOnce(new Error('网络未确认')).mockResolvedValueOnce({})
    await open(DocumentWorkspace); await button('正文 / 版本').trigger('click'); await flushPromises()
    await button('引用此版本并返回').trigger('click'); await flushPromises()
    expect(wrapper.text()).toContain('网络未确认'); expect(nav.push).not.toHaveBeenCalled()
    await button('引用此版本并返回').trigger('click'); await flushPromises()
    expect(sendWorkflow.mock.calls[0]).toEqual(sendWorkflow.mock.calls[1]); expect(sendWorkflow).toHaveBeenCalledWith({id:'stable-key',type:'DOC_LINK_SOURCE',projectId:'7',stageId:'7-config',expectedRevision:3,data:{docType:'PLAN',documentId:'3',revisionId:'1'}})
    expect(nav.push).toHaveBeenCalledWith({path:'/project-management',query:{project:'7',stage:'config',tab:'documents'}})
  })

  it('requests only one page and searches through the server without fetching all documents', async () => {
    api.integrationList.mockResolvedValue({ results: [article(1)], total: 10000, editable: true })
    await open(DocumentWorkspace)
    expect(api.integrationList).toHaveBeenCalledTimes(1)
    expect(wrapper.text()).toContain('共 10000 条')
    expect(wrapper.text()).toContain('第 1 / 400 页')
    await button('下一页').trigger('click')
    await flushPromises()
    expect(api.integrationList).toHaveBeenLastCalledWith(7, 'tdsp', { page: 2, q: '' })
    await wrapper.get('input[aria-label="搜索文档"]').setValue('目标文档')
    expect(api.integrationList).toHaveBeenCalledTimes(2)
    api.integrationList.mockResolvedValue({ results: [article(88, { title: '目标文档' })], total: 1, editable: true })
    await wrapper.get('form.document-toolbar').trigger('submit')
    await flushPromises()
    expect(api.integrationList).toHaveBeenLastCalledWith(7, 'tdsp', { page: 1, q: '目标文档' })
    expect(wrapper.get('tbody').text()).toContain('目标文档')
    expect(wrapper.text()).toContain('第 1 / 1 页')
  })

  it('ignores old page responses after project changes and does not show stale rows on error', async () => {
    let finish
    api.integrationList.mockImplementation(project => project === 7 ? new Promise(resolve => { finish = resolve }) : Promise.resolve({ results: [article(8)], total: 1, editable: false }))
    await open(DocumentWorkspace)
    await wrapper.setProps({ project: 8 })
    await flushPromises()
    finish({ results: [article(7)], total: 1, editable: true })
    await flushPromises()
    expect(wrapper.get('tbody').text()).toContain('知识 8')
    expect(wrapper.text()).not.toContain('知识 7')
    api.integrationList.mockRejectedValue(new Error('offline'))
    await button('刷新').trigger('click')
    await flushPromises()
    expect(wrapper.get('[role="alert"]').text()).toContain('加载失败')
    expect(wrapper.find('tbody').exists()).toBe(false)
  })

  it('keeps page navigation available when local page filters match no records', async () => {
    api.integrationList.mockResolvedValue({ results: [article(1)], total: 50, editable: false })
    await open(DocumentWorkspace)
    await wrapper.get('[aria-label="分类筛选"]').findAll('button').find(item => item.text() === '测试实践').trigger('click')
    api.integrationList.mockResolvedValue({ results: [article(2, { category: '其他分类' })], total: 50, editable: false })
    await button('下一页').trigger('click')
    await flushPromises()
    expect(wrapper.text()).toContain('本页没有匹配的记录')
    expect(button('上一页').element.disabled).toBe(false)
    expect(wrapper.text()).toContain('第 2 / 2 页')
    await button('清除筛选').trigger('click')
    await flushPromises()
    expect(wrapper.text()).toContain('知识 2')
  })

  it('ignores an older search result when newer search completes first', async () => {
    let finishOld
    api.integrationList.mockImplementation((project, source, { q }) => q === '旧搜索'
      ? new Promise(resolve => { finishOld = resolve })
      : Promise.resolve({ results: q ? [article(9, { title: '新搜索结果' })] : [], total: q ? 1 : 0, editable: false }))
    await open(DocumentWorkspace)
    await wrapper.get('input[aria-label="搜索文档"]').setValue('旧搜索')
    await wrapper.get('form.document-toolbar').trigger('submit')
    await wrapper.get('input[aria-label="搜索文档"]').setValue('新搜索')
    await wrapper.get('form.document-toolbar').trigger('submit')
    await flushPromises()
    finishOld({ results: [article(1, { title: '旧搜索结果' })], total: 1, editable: false })
    await flushPromises()
    expect(wrapper.get('tbody').text()).toContain('新搜索结果')
    expect(wrapper.text()).not.toContain('旧搜索结果')
  })

  it('reloads the last valid server page when the requested page no longer exists', async () => {
    api.integrationList.mockResolvedValue({ results: [article(1)], total: 26, editable: false })
    await open(DocumentWorkspace)
    api.integrationList.mockImplementation((project, source, { page }) => Promise.resolve({ results: page === 1 ? [article(2)] : [], total: 1, editable: false }))
    await button('下一页').trigger('click')
    await flushPromises()
    expect(api.integrationList).toHaveBeenLastCalledWith(7, 'tdsp', { page: 1, q: '' })
    expect(wrapper.text()).toContain('第 1 / 1 页')
    expect(wrapper.get('tbody').text()).toContain('知识 2')
  })

  it('loads every page before deriving categories and searches tags and body across pages', async () => {
    api.list.mockImplementation((project, kind, { page }) => Promise.resolve({
      results: page === 1 ? [article(1)] : [article(2, { category: '软测标准', tags: ['边界'], content: '标准正文' })], total: 2, editable: true,
    }))
    await open(KnowledgeWorkspace)
    expect(api.list).toHaveBeenCalledTimes(2)
    await wrapper.get('input[aria-label="搜索知识"]').setValue('边界')
    expect(wrapper.findAll('.knowledge-card')).toHaveLength(1)
    expect(wrapper.get('.knowledge-card').text()).toContain('知识 2')
    await wrapper.get('input[aria-label="搜索知识"]').setValue('')
    await button('软测标准').trigger('click')
    expect(wrapper.findAll('.knowledge-card')).toHaveLength(1)
    expect(wrapper.get('.knowledge-card').text()).toContain('标准正文')
  })

  it('honors server editability and caller permissions', async () => {
    api.list.mockResolvedValue({ results: [article(1)], total: 1, editable: false })
    await open(KnowledgeWorkspace)
    expect(button('登记知识')).toBeUndefined()
    api.list.mockResolvedValue({ results: [article(1)], total: 1, editable: true })
    await wrapper.setProps({ project: 8, manage: false })
    await flushPromises()
    expect(button('登记知识')).toBeUndefined()
  })

  it('does not expose stale rows or accept late responses after project changes', async () => {
    let resolveOld
    api.list.mockImplementation(project => project === 7 ? new Promise(resolve => { resolveOld = resolve }) : Promise.resolve({ results: [article(8)], total: 1, editable: false }))
    await open(KnowledgeWorkspace)
    await wrapper.setProps({ project: 8 })
    await flushPromises()
    resolveOld({ results: [article(7)], total: 1, editable: true })
    await flushPromises()
    expect(wrapper.text()).toContain('知识 8')
    expect(wrapper.text()).not.toContain('知识 7')
  })

  it('distinguishes a failed request from a real empty library and supports retry', async () => {
    api.list.mockRejectedValueOnce(new Error('offline'))
    await open(KnowledgeWorkspace)
    expect(wrapper.get('[role="alert"]').text()).toContain('加载失败')
    expect(wrapper.text()).not.toContain('暂无知识条目')
    await button('重试').trigger('click')
    await flushPromises()
    expect(wrapper.text()).toContain('暂无知识条目')
  })

  it('loads document indexes through the TDSP filter and never invents templates', async () => {
    api.integrationList.mockResolvedValue({ results: [article(3, { source_ref: 'tdsp:4:5' })], total: 1, editable: true })
    await open(DocumentWorkspace, { mode: 'documents' })
    expect(api.integrationList).toHaveBeenCalledWith(7, 'tdsp', { page: 1, q: '' })
    expect(wrapper.text()).toContain('tdsp:4:5')
    expect(wrapper.text()).toContain('模板信息由文档助手维护')
    expect(button('登记知识')).toBeUndefined()
  })

  it('shows actual report totals, supports source filtering and keeps reports read only', async () => {
    api.list.mockResolvedValue({ results: [
      { id: 2, name: '接口检查', source: 'api', status: 'failed', total: 3, passed: 2, failed: 1, summary: { evidence: '实测结果' } },
      { id: 3, name: '计划检查', source: 'plan', status: 'unconfirmed', total: 0, passed: 0, failed: 0, summary: {} },
    ], total: 2, editable: false })
    await open(DocumentWorkspace, { mode: 'reports' })
    api.list.mockResolvedValue({ results: [{ id: 2, name: '接口检查', source: 'api', status: 'failed', total: 3, passed: 2, failed: 1 }], total: 1, editable: false })
    await wrapper.get('[aria-label="来源筛选"]').findAll('button').find(item => item.text() === '接口测试' || item.text() === '接口').trigger('click')
    await flushPromises()
    expect(api.list).toHaveBeenLastCalledWith(7, 'reports', { page: 1, source: 'api', q: '' })
    expect(wrapper.findAll('tbody tr')).toHaveLength(1)
    expect(wrapper.get('tbody').text()).toContain('接口检查')
    expect(wrapper.text()).not.toContain('生成报告草稿')
    expect(button('编辑')).toBeUndefined()
  })

  it('rejects ambiguous record IDs without requesting a detail', async () => {
    await open(KnowledgeWorkspace, { record: ['1', '2'] })
    expect(wrapper.text()).toContain('记录编号无效')
    expect(api.getRecord).not.toHaveBeenCalled()
  })

  it('清空知识标签仍能从真实表单保存并刷新列表', async () => {
    await openKnowledgeEditor()
    await editorField('标题').setValue('无需标签的知识')
    await editorField('标签').setValue('')
    await saveKnowledge()
    expect(document.body.textContent).not.toContain('请检查「标签」的 JSON 格式')
    expect(api.save).toHaveBeenCalledWith(7, 'knowledge', undefined, expect.objectContaining({ title: '无需标签的知识', tags: [] }))
    expect(api.list).toHaveBeenCalledTimes(2)
  })

  it('新建时输入普通标签、专家姓名和甲方名称，不需要填写 JSON', async () => {
    await openKnowledgeEditor()
    await editorField('标题').setValue('验收记录')
    await editorField('标签').setValue(' 回归，认证, 用户体验\n接口联调 ')
    await editorField('专家姓名').setValue('林工')
    await editorField('甲方名称').setValue('北辰公司')
    await saveKnowledge()
    expect(api.save).toHaveBeenCalledWith(7, 'knowledge', undefined, expect.objectContaining({
      tags: ['回归', '认证', '用户体验', '接口联调'], expert_name: '林工', client_name: '北辰公司',
    }))
  })

  it('保存知识等待回执时保留弹窗，失败后可以修改并重试', async () => {
    let rejectSave
    api.save.mockImplementationOnce(() => new Promise((resolve, reject) => { rejectSave = reject }))
    await openKnowledgeEditor(article(4))
    await editorField('专家姓名').setValue('陈工')
    await editorField('甲方名称').setValue('北辰公司')
    await saveKnowledge()

    const cancel = wrapper.findAllComponents({ name: 'ElButton' }).find(item => item.text() === '取消')
    expect(cancel.element.disabled).toBe(true)
    cancel.element.click()
    await saveKnowledge()
    expect(api.save).toHaveBeenCalledTimes(1)
    expect(editorField('专家姓名').element.disabled).toBe(true)

    rejectSave({ response: { data: { message: '保存失败，请重试' } } })
    await flushPromises()
    expect(document.querySelector('.el-dialog [role="alert"]').textContent).toContain('保存失败，请重试')
    expect(cancel.element.disabled).toBe(false)
    expect(editorField('甲方名称').element.value).toBe('北辰公司')
    await editorField('甲方名称').setValue('东山公司')
    await saveKnowledge()
    expect(api.save).toHaveBeenLastCalledWith(7, 'knowledge', 4, expect.objectContaining({ expert_name: '陈工', client_name: '东山公司' }))
    expect(wrapper.findComponent({ name: 'RecordEditor' }).exists()).toBe(false)
  })

  it('编辑时回显双方名称，改名或清空时不拆分旧数组中的标签', async () => {
    const tags = ['带，标点的标签', 'API 回归']
    await openKnowledgeEditor(article(4, { tags, expert_name: '林工', client_name: '北辰公司' }))
    expect(editorField('专家姓名').element.value).toBe('林工')
    expect(editorField('甲方名称').element.value).toBe('北辰公司')
    await editorField('专家姓名').setValue('陈工')
    await editorField('甲方名称').setValue('')
    await saveKnowledge()
    expect(api.save).toHaveBeenCalledWith(7, 'knowledge', 4, expect.objectContaining({ tags, expert_name: '陈工', client_name: '' }))
  })

  it('仍接受旧格式的 JSON 字符串数组，不把数组内的逗号当作分隔符', async () => {
    await openKnowledgeEditor(article(4))
    await editorField('标签').setValue('["A,B", "回归"]')
    await saveKnowledge()
    expect(api.save).toHaveBeenCalledWith(7, 'knowledge', 4, expect.objectContaining({ tags: ['A,B', '回归'] }))
  })

  it('遇到旧数据中的非文本项仍可打开编辑器，清空后可以修正', async () => {
    await openKnowledgeEditor(article(4, { tags: [{ toString: '旧值' }] }))
    await saveKnowledge()
    expect(api.save).not.toHaveBeenCalled()
    expect(editorField('标签').element.value).toContain('旧值')
    await editorField('标签').setValue('  ')
    await saveKnowledge()
    expect(api.save).toHaveBeenCalledWith(7, 'knowledge', 4, expect.objectContaining({ tags: [] }))
  })

  it.each(['["有效", 1]', '[" "]', '{"标签": "值"}', 'null', '["未完成"'])('拒绝无效标签 %s 并保留输入', async text => {
    await openKnowledgeEditor(article(4))
    await editorField('标签').setValue(text)
    await saveKnowledge()
    expect(api.save).not.toHaveBeenCalled()
    expect(document.querySelector('.el-dialog [role="alert"]').textContent).toBeTruthy()
    expect(editorField('标签').element.value).toBe(text)
  })

  it('opens fresh details through the project endpoint instead of relying on a list snapshot', async () => {
    api.list.mockResolvedValue({ results: [article(4, { expert_name: '林工', client_name: '北辰公司' })], total: 1, editable: true })
    api.getRecord.mockResolvedValue(article(4, { content: '详情实时正文', expert_name: '陈工', client_name: '东山公司' }))
    await open(KnowledgeWorkspace)
    const card = wrapper.get('.knowledge-card').text()
    expect(card).toContain('专家姓名：林工')
    expect(card).toContain('甲方名称：北辰公司')
    await button('查看详情').trigger('click')
    await flushPromises()
    expect(api.getRecord).toHaveBeenCalledWith(7, 'knowledge', 4, { source: undefined })
    const detail = wrapper.getComponent(ContentRecordDetail).text()
    expect(detail).toContain('详情实时正文')
    expect(detail).toContain('专家姓名：陈工')
    expect(detail).toContain('甲方名称：东山公司')
  })

  it('keeps the editor open and exposes failed saves', async () => {
    await open(KnowledgeWorkspace)
    await button('登记知识').trigger('click')
    api.save.mockRejectedValue({ response: { data: { message: '没有修改权限' } } })
    wrapper.getComponent({ name: 'RecordEditor' }).vm.$emit('save', { title: '保留输入' })
    await flushPromises()
    expect(wrapper.text()).toContain('没有修改权限')
    expect(wrapper.findComponent({ name: 'RecordEditor' }).exists()).toBe(true)
  })

  it('returns to an existing page when refreshing removes the last page', async () => {
    api.list.mockResolvedValue({ results: Array.from({ length: 13 }, (_, index) => article(index + 1)), total: 13, editable: true })
    await open(KnowledgeWorkspace)
    await button('下一页').trigger('click')
    expect(wrapper.findAll('.knowledge-card')).toHaveLength(1)
    api.list.mockResolvedValue({ results: [article(1)], total: 1, editable: true })
    await button('刷新').trigger('click')
    await flushPromises()
    expect(wrapper.get('.knowledge-card').text()).toContain('知识 1')
    expect(wrapper.text()).toContain('第 1 / 1 页')
  })

  it('does not interpret upstream deep links as local knowledge IDs', async () => {
    await open(DocumentWorkspace, { mode: 'documents', record: '5' })
    expect(api.getRecord).not.toHaveBeenCalled()
    expect(wrapper.text()).toContain('请从当前文档列表打开记录')
    expect(wrapper.findComponent(ContentRecordDetail).exists()).toBe(false)
  })})

describe('文档修订详情', () => {
  it('does not leak a pending document read into another document after closing', async () => {
    let finish
    const first = article(3, { source_ref: 'tdsp:4:3' })
    const second = article(4, { source_ref: 'tdsp:4:4' })
    api.integrationList.mockResolvedValue({ results: [first, second], total: 2, editable: true })
    api.getRecord.mockImplementation((project, kind, id) => Promise.resolve(id === 3 ? first : second))
    api.integrationRevision.mockImplementation(() => new Promise(resolve => { finish = resolve }))
    await open(DocumentWorkspace)
    await wrapper.findAll('tbody .wb-text')[0].trigger('click')
    await flushPromises()
    await button('读取文档正文').trigger('click')
    await wrapper.findAll('button').find(item => item.text() === '关闭').trigger('click')
    await flushPromises()
    await wrapper.findAll('tbody .wb-text')[2].trigger('click')
    await flushPromises()
    finish({ ...revision, name: '旧文档读取结果' })
    await flushPromises()
    const detail = wrapper.getComponent(ContentRecordDetail)
    expect(detail.props('row').id).toBe(4)
    expect(detail.text()).not.toContain('旧文档读取结果')
    expect(detail.find('select').exists()).toBe(false)
  })

  it('does not allow a viewer to append even if a source response allows writing', async () => {
    api.documentRevision.mockResolvedValue(revision)
    await open(ContentRecordDetail, { manage: false, row: article(3, { source_ref: 'tdsp:4:5' }), kind: 'knowledge' })
    await button('读取文档正文').trigger('click')
    await flushPromises()
    expect(wrapper.find('form').exists()).toBe(false)
    expect(wrapper.text()).toContain('当前文档仅可读取')
  })

  it('exports the actual detail as JSON', async () => {
    vi.useFakeTimers()
    const create = vi.fn(() => 'blob:test')
    vi.stubGlobal('URL', { createObjectURL: create, revokeObjectURL: vi.fn() })
    const click = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {})
    await open(ContentRecordDetail, { row: article(3), kind: 'knowledge' })
    await button('导出 JSON').trigger('click')
    expect(create).toHaveBeenCalledWith(expect.any(Blob))
    expect(click).toHaveBeenCalledOnce()
    vi.advanceTimersByTime(1000)
    expect(URL.revokeObjectURL).toHaveBeenCalledWith('blob:test')
    vi.useRealTimers()
    click.mockRestore()
  })

  it('renders actual document fields and disables append when a historical revision is selected', async () => {
    api.documentRevision.mockResolvedValue(revision)
    await open(ContentRecordDetail, { row: article(3, { source_ref: 'tdsp:4:5' }), kind: 'knowledge' })
    await button('读取文档正文').trigger('click')
    await flushPromises()
    expect(wrapper.text()).toContain('登录模块')
    api.documentRevision.mockResolvedValue({ ...revision, selected: 1 })
    await wrapper.get('select[aria-label="文档修订"]').setValue('1')
    await flushPromises()
    expect(api.documentRevision).toHaveBeenLastCalledWith(7, 3, 1)
    expect(wrapper.find('form').exists()).toBe(false)
  })

  it('shows revision read failures without offering write or retry mutations', async () => {
    api.documentRevision.mockRejectedValue({ response: { data: { message: '无法读取上游文档' } } })
    await open(ContentRecordDetail, { row: article(3, { source_ref: 'tdsp:4:5' }), kind: 'knowledge' })
    await button('读取文档正文').trigger('click')
    await flushPromises()
    expect(wrapper.text()).toContain('无法读取上游文档')
    expect(wrapper.find('form').exists()).toBe(false)
    expect(api.appendDocumentRevision).not.toHaveBeenCalled()
  })
})
