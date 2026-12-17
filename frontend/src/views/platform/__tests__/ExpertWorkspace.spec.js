import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import KnowledgeWorkspace from '../KnowledgeWorkspace.vue'
import ExpertWorkspace from '../ExpertWorkspace.vue'
import ExpertRecommendations from '../ExpertRecommendations.vue'
import * as api from '@/api/expert'

const route = vi.hoisted(() => ({ query: {} }))
vi.mock('vue-router', () => ({ useRoute: () => route, useRouter: () => ({ replace: vi.fn() }) }))
vi.mock('@/api/platform', () => ({ list: vi.fn().mockResolvedValue({ results: [], total: 0, editable: true }) }))
vi.mock('@/api/expert', () => ({
  listMaterials: vi.fn(), getReviewEligibility: vi.fn(),
  listOpinions: vi.fn(), getOpinion: vi.fn(), listSources: vi.fn(), createOpinion: vi.fn(), reviseOpinion: vi.fn(),
  reviewOpinion: vi.fn(), listTargets: vi.fn(), linkAction: vi.fn(), groupOpinions: vi.fn(), listAssets: vi.fn(),
  createAsset: vi.fn(), getAsset: vi.fn(), reviseAsset: vi.fn(), getRecommendations: vi.fn(),
  listImpacts: vi.fn(), resolveImpact: vi.fn(),
}))

const eligible = { candidates: [{ id: 21, name: '项目主管甲' }], reason: '' }
const base = {
  id: 41, revision: 1, version_ref: 'expert-opinion:41:1', title: '重复退款', original_text: '原话：可能多次退款',
  expert_role: '评审专家', requirement: 'REQ-3', product: '商城', version_scope: '2.3', module: '订单',
  source: { kind: 'meeting', id: '评审会议', section: '议题三' }, visibility: 'project',
  source_changed: false, can_review: true, can_revise: true, can_link: false, review: null, links: [],
  versions: [{ revision: 1 }], registrar: { id: 31, name: '登记成员' }, version_author: { id: 32, name: '修订成员' }, review_eligibility: eligible,
}
const adopted = { ...base, can_review: false, can_link: true, can_derive_asset: true, review: { decision: 'partial', reason: '评审理由', conclusion: '只验证退款次数' } }
const article = {
  key: 'article:19', kind: 'article', id: '19', article_id: 19, title: '订单退款说明', version: 'source-version-123',
  original_text: '同一笔退款只入账一次。', visibility: 'project', opinions: [], status: 'unstarted', pending_count: 0,
  review_eligibility: eligible,
}
const materials = rows => ({
  results: rows, total: rows.length, source_count: rows.length, pending_count: rows.reduce((count, row) => count + row.pending_count, 0),
  page: 1, page_size: 12, can_manage: true, can_write: true, read_only: false,
})
const pmSource = { kind: 'pm_document', id: '7-system:SPEC', title: '系统测试说明', version: 'source-v3', visibility: 'restricted' }
const recipe = { id: 12, version: 2, version_ref: 'expert-asset:12:2', title: '已支付订单准备', summary: '复用测试专用数据', category: 'recipe', recipe_id: 31, recipe_version: 'recipe-v1', details: { outputs: '订单号' } }
let wrapper

async function open(component, props = {}) {
  wrapper = mount(component, { props: { project: 7, ...props } })
  await flushPromises()
}

const button = name => wrapper.findAll('button').find(item => item.text() === name)
const click = async name => { await button(name).trigger('click'); await flushPromises() }

beforeEach(() => {
  route.query = {}
  vi.resetAllMocks()
  api.listMaterials.mockResolvedValue(materials([{ ...article, opinions: [{ ...base, review_eligibility: eligible }], status: 'pending', pending_count: 1 }]))
  api.getReviewEligibility.mockResolvedValue(eligible)
  api.listOpinions.mockResolvedValue({ results: [base], can_manage: true, read_only: false })
  api.getOpinion.mockResolvedValue(base)
  api.listSources.mockResolvedValue({ results: [pmSource] })
  api.listTargets.mockResolvedValue({ results: [] })
  api.listAssets.mockResolvedValue({ results: [] })
  api.listImpacts.mockResolvedValue({ results: [] })
})
afterEach(() => wrapper?.unmount())

describe('专家意见和可复用资产', () => {
  it('counts source materials separately and registers with the frozen source version', async () => {
    api.listMaterials.mockResolvedValue(materials([article]))
    await open(ExpertWorkspace)
    expect(wrapper.text()).toContain('1 份来源资料')
    expect(wrapper.text()).toContain('0 条待评意见')
    expect(wrapper.text()).toContain('尚未发起')
    await click('从此资料发起评审')
    expect(wrapper.text()).toContain('项目主管甲')
    expect(wrapper.get('[aria-label="专家原话"]').element.value).toBe(article.original_text)
    for (const [label, value] of Object.entries({ 意见标题: '复核规则', 专家角色: '业务代表', 关联需求: 'R-20', 适用产品: '收银', 适用版本: '2', '会议议题 / 文档章节': '退款' })) {
      await wrapper.get(`[aria-label="${label}"]`).setValue(value)
    }
    api.createOpinion.mockResolvedValue(base)
    await wrapper.get('form[aria-label="专家意见表单"]').trigger('submit')
    await flushPromises()
    expect(api.createOpinion).toHaveBeenCalledWith(7, expect.objectContaining({ source: { kind: 'article', id: '19', version: article.version, section: '退款' } }))
  })

  it('blocks submission when preflight eligibility changes and keeps the entered quotation', async () => {
    api.listMaterials.mockResolvedValue(materials([article]))
    await open(ExpertWorkspace)
    await click('从此资料发起评审')
    await wrapper.get('[aria-label="专家原话"]').setValue('办理人核对过的引文')
    api.getReviewEligibility.mockResolvedValue({ candidates: [], reason: '本项目缺少可独立签署的测试主管。' })
    await wrapper.get('[aria-label="可见范围"]').setValue('restricted')
    await flushPromises()
    expect(button('保存意见版本').element.disabled).toBe(true)
    expect(wrapper.text()).toContain('本项目缺少可独立签署的测试主管。')
    expect(wrapper.get('[aria-label="专家原话"]').element.value).toBe('办理人核对过的引文')
    await wrapper.get('form[aria-label="专家意见表单"]').trigger('submit')
    expect(api.createOpinion).not.toHaveBeenCalled()
  })
  it('preserves the excerpt across a source conflict and retries against the explicitly reloaded material', async () => {
    api.listMaterials.mockResolvedValue(materials([article]))
    await open(ExpertWorkspace)
    await click('从此资料发起评审')
    await wrapper.get('[aria-label="专家原话"]').setValue('保留我圈定的原话')
    api.createOpinion.mockRejectedValueOnce({ response: { status: 409, data: { message: '来源已更新' } } })
    await wrapper.get('form[aria-label="专家意见表单"]').trigger('submit')
    await flushPromises()
    expect(button('保存意见版本').element.disabled).toBe(true)
    api.listMaterials.mockResolvedValue(materials([{ ...article, version: 'source-v2', original_text: '新版退款条款' }]))
    await click('重新读取办理依据')
    expect(wrapper.text()).toContain('新版退款条款')
    expect(wrapper.get('[aria-label="专家原话"]').element.value).toBe('保留我圈定的原话')
    api.createOpinion.mockResolvedValue(base)
    await wrapper.get('form[aria-label="专家意见表单"]').trigger('submit')
    await flushPromises()
    expect(api.createOpinion).toHaveBeenLastCalledWith(7, expect.objectContaining({
      original_text: '保留我圈定的原话', source: expect.objectContaining({ version: 'source-v2' }),
    }))
  })

  it('revises a derived meeting opinion against its current named source', async () => {
    api.getOpinion.mockResolvedValue({ ...base, source_changed: true,
      current_source: { kind: 'meeting', id: '退款复议会', version: '第2次', opinion: 19, visibility: 'project' } })
    await open(ExpertWorkspace, { opinionId: 41 })
    await click('登记新版意见')
    expect(wrapper.text()).toContain('退款复议会')
    expect(wrapper.find('[aria-label="会议名称"]').exists()).toBe(false)
    api.reviseOpinion.mockResolvedValue({ ...base, revision: 2 })
    await wrapper.get('form[aria-label="专家意见表单"]').trigger('submit')
    await flushPromises()
    expect(api.reviseOpinion).toHaveBeenCalledWith(7, 41, expect.objectContaining({
      source: { kind: 'meeting', id: '退款复议会', version: '第2次', opinion: 19, section: '议题三' },
    }))
  })

  it('enters the expert workspace and submits the selected document version with restricted scope', async () => {
    await open(KnowledgeWorkspace)
    expect(api.listOpinions).not.toHaveBeenCalled()
    await wrapper.findAll('.knowledge-directory button').find(item => item.text().includes('专家意见')).trigger('click')
    await flushPromises()
    await click('新增来源')
    await click('项目文档意见')
    for (const [label, value] of Object.entries({ 意见标题: '幂等性', 专家原话: '专家说应核对退款', 专家角色: '支付专家', 关联需求: 'REQ-1', 适用产品: '商城', 适用版本: '2.4', '会议议题 / 文档章节': '第 2 节' })) {
      await wrapper.get(`[aria-label="${label}"]`).setValue(value)
    }
    await wrapper.get('[aria-label="来源文档"]').setValue(pmSource.id)
    await flushPromises()
    api.createOpinion.mockResolvedValue(base)
    await wrapper.get('form[aria-label="专家意见表单"]').trigger('submit')
    await flushPromises()
    expect(api.createOpinion).toHaveBeenCalledWith(7, expect.objectContaining({
      original_text: '专家说应核对退款', visibility: 'restricted',
      source: { kind: 'pm_document', id: pmSource.id, version: pmSource.version, section: '第 2 节' },
    }))
  })

  it('keeps original words separate when reviewing, links only an adopted version, and opens an empty curated form', async () => {
    await open(ExpertWorkspace)
    await click('重复退款')
    expect(wrapper.text()).toContain(base.original_text)
    expect(button('关联测试行动')).toBeUndefined()
    await click('填写评审决定')
    await wrapper.get('[aria-label="评审决定"]').setValue('partial')
    await wrapper.get('[aria-label="评审理由"]').setValue('只覆盖一部分')
    await wrapper.get('[aria-label="处理结论"]').setValue('限定退款次数')
    api.reviewOpinion.mockResolvedValue(adopted)
    await wrapper.get('form[aria-label="评审专家意见"]').trigger('submit')
    await flushPromises()
    expect(api.reviewOpinion).toHaveBeenCalledWith(7, 41, { revision: 1, decision: 'partial', reason: '只覆盖一部分', conclusion: '限定退款次数' })
    expect(wrapper.text()).toContain(base.original_text)
    expect(wrapper.text()).toContain('只验证退款次数')
    api.listTargets.mockResolvedValue({ results: [{ id: 32, kind: 'case', version: 'case-version', title: '退款回归用例' }] })
    await click('关联测试行动')
    await wrapper.get('[aria-label="测试行动"]').setValue('32')
    api.linkAction.mockResolvedValue({ id: 1, kind: 'case', target_id: 32, target_version: 'case-version' })
    await wrapper.get('form[aria-label="关联测试行动"]').trigger('submit')
    await flushPromises()
    expect(api.linkAction).toHaveBeenCalledWith(7, 41, { revision: 1, target: { kind: 'case', id: 32, version: 'case-version' } })
    await click('提炼复用资产')
    expect(wrapper.get('[aria-label="整理后的摘要"]').element.value).toBe('')
    expect(wrapper.text()).not.toContain(base.original_text)
  })

  it('opens the impact deep link and completes a real impact with written disposition', async () => {
    route.query = { expert: 'impacts' }
    api.listImpacts.mockResolvedValue({ results: [{ id: 27, case_id: 12, case_code: 'TC-12', case_title: '退款回归', cause: 'source', resolved: false, can_resolve: true }] })
    await open(KnowledgeWorkspace)
    await click('处理复核')
    await wrapper.get('[aria-label="复核结果与行动"]').setValue('已重跑退款用例')
    api.resolveImpact.mockResolvedValue({ id: 27, case_title: '退款回归', cause: 'source', resolution: '已重跑退款用例', resolved: true })
    await wrapper.get('form[aria-label="处理复核待办"]').trigger('submit')
    await flushPromises()
    expect(api.resolveImpact).toHaveBeenCalledWith(7, 27, { resolution: '已重跑退款用例' })
    expect(wrapper.text()).toContain('已重跑退款用例')
  })

  it('opens the exact historical opinion version from a report reference', async () => {
    route.query = { expert: 'opinions', project: '7', opinion: '41', version: '1' }
    api.getOpinion.mockResolvedValue({ ...adopted, can_link: false, can_revise: false })
    await open(KnowledgeWorkspace)
    expect(api.getOpinion).toHaveBeenCalledWith(7, 41, 1, expect.any(AbortSignal))
    expect(wrapper.text()).toContain(adopted.original_text)
    expect(button('关联测试行动')).toBeUndefined()
  })

  it('ignores stale recommendation responses across projects and emits a pinned recipe selection', async () => {
    let resolveOld
    api.getRecommendations.mockImplementation(project => project === 7
      ? new Promise(resolve => { resolveOld = resolve })
      : Promise.resolve({ results: [recipe] }))
    await open(ExpertRecommendations, { context: 'recipe', module: '订单', selectable: true })
    await wrapper.setProps({ project: 8 })
    await flushPromises()
    resolveOld({ results: [{ ...recipe, title: '其他项目的配方' }] })
    await flushPromises()
    expect(wrapper.text()).not.toContain('其他项目的配方')
    expect(api.getRecommendations).toHaveBeenLastCalledWith(8, 'recipe', { module: '订单', product: undefined, version: undefined }, expect.any(AbortSignal))
    await click('选择此配方')
    expect(wrapper.emitted('select-recipe')).toEqual([[{ recipe_id: 31, recipe_version: 'recipe-v1' }]])
  })
})
