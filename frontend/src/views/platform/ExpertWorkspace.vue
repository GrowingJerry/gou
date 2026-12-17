<script setup>
import { computed, onBeforeUnmount, reactive, ref, watch } from 'vue'
import { Collection, List, Warning } from '@element-plus/icons-vue'
import * as api from '@/api/expert'
import ExpertAssetForm from './ExpertAssetForm.vue'
import ExpertOpinionForm from './ExpertOpinionForm.vue'
import ExpertMaterialBrowser from './ExpertMaterialBrowser.vue'
import { candidateNames, categories, categoryFields, dateLabel, decisions, eligibilityMessage, requestMessage, sources, sourceVersion, targetKinds } from './ExpertLabels'
import { useExpertLoad } from './ExpertLoad'

const props = defineProps({
  project: Number, initialTab: String, opinionId: Number, assetId: Number, impactId: Number, selectedVersion: Number,
  articleEditable: Boolean, materialRefresh: Number,
})
const emit = defineEmits(['create-article', 'view-article', 'edit-article', 'delete-article', 'export-articles'])
const tabs = { opinions: '资料与评审', assets: '测试资产', impacts: '影响复核' }
const tabIcons = { opinions: List, assets: Collection, impacts: Warning }
const impactCauses = { source: '来源版本变化', rule: '业务规则修订', asset: '依赖资产换版或撤下' }
const casePath = (project, id) => `/project-management?${new URLSearchParams({ project, tab: 'cases', record: id })}`
const sameRevision = (row, other) => row?.id === other?.id && row?.revision === other?.revision
const normalizeTab = value => Object.hasOwn(tabs, value) ? value : 'opinions'
const tab = ref(normalizeTab(props.initialTab))
const routeSelection = id => id ? { id, revision: props.selectedVersion } : null
const selection = ref(routeSelection(props.opinionId))
const assetSelection = ref(routeSelection(props.assetId))
const materialQuery = ref('')
const materialStatus = ref('all')
const materialPage = ref(1)
const materialKey = ref(null)
const locateOpinion = ref(props.opinionId)
const materialForForm = ref(null)
const opinionForForm = ref(null)
const sourceKind = ref('meeting')
const formRefresh = ref(0)
const activeImpact = ref(null)
const impactFocus = ref(props.impactId)
const form = ref('')
const editingAsset = ref(null)
const origin = ref(null)
const busy = ref(false)
const feedback = ref('')
const needsRefresh = ref(false)
watch(form, () => { needsRefresh.value = false }, { flush: 'sync' })
const reviewForm = reactive({ decision: '', reason: '', conclusion: '' })
const targetKind = ref('case')
const targetId = ref('')
const conflictIds = ref([])
const rationale = ref('')
const resolution = ref('')
const assetCategory = ref('')
const assetScope = ref('all')
const assetQuery = ref('')
const impactQuery = ref('')
const impactStatus = ref('pending')
let operation = 0

const lists = useExpertLoad(() => tab.value === 'opinions' && props.project && [props.project, {
  q: materialQuery.value, status: materialStatus.value, page: materialPage.value,
  ...(locateOpinion.value ? { opinion: locateOpinion.value } : {}),
}, props.materialRefresh], (project, params, _, signal) => api.listMaterials(project, params, signal), '无法读取来源资料')
const { data: capability, loading: loadingList, error: listError, reload: loadList } = lists
const materialRows = computed(() => capability.value?.results || [])
const material = computed(() => {
  if (locateOpinion.value && !materialKey.value) return materialRows.value.find(row => row.opinions.some(item => item.id === locateOpinion.value))
  return materialRows.value.find(row => row.key === materialKey.value) || materialRows.value[0]
})
const canWrite = computed(() => !!capability.value?.can_write && !capability.value.read_only)
const currentAccess = computed(() => tab.value === 'assets' ? assets.value : tab.value === 'impacts' ? impacts.value : capability.value)
const writableProject = computed(() => !!currentAccess.value && !currentAccess.value.read_only)
const manager = computed(() => writableProject.value && currentAccess.value.can_manage)
const canSaveAsset = computed(() => origin.value
  ? writableProject.value && (origin.value.can_derive_asset || origin.value.can_derive_checklist)
  : manager.value)
const conflicts = useExpertLoad(() => form.value === 'conflict' && [props.project], api.listOpinions, '无法读取分组意见')
const { data: conflictData, loading: loadingConflict, error: conflictError, reload: loadConflict } = conflicts
const opinionRows = computed(() => conflictData.value?.results || [])
const opinions = useExpertLoad(
  () => tab.value === 'opinions' && selection.value && [props.project, selection.value.id, selection.value.revision],
  api.getOpinion, '无法读取意见详情',
)
const { data: opinion, loading: loadingOpinion, error: opinionError, reload: loadOpinion } = opinions
const actions = useExpertLoad(
  () => form.value === 'link' ? [props.project, targetKind.value] : null,
  api.listTargets, '无法读取项目测试行动',
)
const { data: targetData, loading: loadingTargets, error: targetError, reload: loadTargets } = actions
const availableTargets = computed(() => (targetData.value?.results || []).filter(item =>
  !opinion.value?.links.some(link => link.kind === item.kind && link.target_id === item.id && link.target_version === item.version)))
const assetList = useExpertLoad(
  () => tab.value === 'assets' && [props.project, { scope: assetScope.value, category: assetCategory.value || undefined }],
  api.listAssets, '无法读取测试资产',
)
const { data: assets, loading: loadingAssets, error: assetListError, reload: loadAssets } = assetList
function matches(query, fields) {
  const keyword = query.trim().toLocaleLowerCase()
  return !keyword || fields.some(value => String(value || '').toLocaleLowerCase().includes(keyword))
}
const assetRows = computed(() => (assets.value?.results || []).filter(row =>
  matches(assetQuery.value, [row.title, row.summary, row.product, row.version_scope, row.module, ...Object.values(row.details || {})])))
const assetDetail = useExpertLoad(
  () => tab.value === 'assets' && assetSelection.value && [props.project, assetSelection.value.id, assetSelection.value.revision],
  api.getAsset, '无法读取资产版本',
)
const { data: asset, loading: loadingAsset, error: assetError, reload: loadAsset } = assetDetail
const impactList = useExpertLoad(() => tab.value === 'impacts' && [props.project], api.listImpacts, '无法读取复核待办')
const { data: impacts, loading: loadingImpacts, error: impactError, reload: loadImpacts } = impactList
const impactRows = computed(() => (impacts.value?.results || []).filter(row =>
  (impactStatus.value === 'all' || (impactStatus.value === 'done') === row.resolved) &&
  matches(impactQuery.value, [row.case_code, row.case_title, impactCauses[row.cause], row.change_note, row.resolution, row.owner?.name]))
  .sort((a, b) => Number(b.id === impactFocus.value) - Number(a.id === impactFocus.value)))
const pendingImpacts = computed(() => impacts.value?.results.filter(row => !row.resolved).length || 0)
const focusedImpactMissing = computed(() => impactFocus.value && impacts.value && !impacts.value.results.some(row => row.id === impactFocus.value))
watch(impacts, data => {
  const focused = data?.results.find(row => row.id === impactFocus.value)
  if (focused) impactStatus.value = focused.resolved ? 'done' : 'pending'
})
const reviewable = computed(() => canWrite.value && opinion.value && !opinion.value.source_changed)
const maySign = computed(() => reviewable.value && opinion.value.can_review && opinion.value.review_eligibility?.candidates?.length > 0)

function changeTab(next) {
  if (busy.value) return
  tab.value = next
  form.value = feedback.value = ''
  editingAsset.value = origin.value = activeImpact.value = materialForForm.value = opinionForForm.value = null
}

function resetMaterialPosition() {
  materialKey.value = locateOpinion.value = null
  materialPage.value = 1
  selection.value = null
}
watch([materialQuery, materialStatus], resetMaterialPosition, { flush: 'sync' })
watch(() => [props.project, props.initialTab, props.opinionId, props.assetId, props.impactId, props.selectedVersion], () => {
  operation++
  busy.value = false
  changeTab(normalizeTab(props.initialTab))
  materialQuery.value = assetQuery.value = impactQuery.value = ''
  materialStatus.value = assetScope.value = 'all'
  assetCategory.value = ''
  impactStatus.value = 'pending'
  resetMaterialPosition()
  locateOpinion.value = props.opinionId
  impactFocus.value = props.impactId
  selection.value = routeSelection(props.opinionId)
  assetSelection.value = routeSelection(props.assetId)
})
onBeforeUnmount(() => operation++)

function selectMaterial(row) {
  if (busy.value) return
  materialKey.value = row.key
  selection.value = null
  form.value = feedback.value = ''
}
function turnPage(page) {
  if (busy.value) return
  resetMaterialPosition()
  materialPage.value = page
}
function refreshMaterials() {
  loadList()
  if (selection.value) loadOpinion()
}
watch(() => props.materialRefresh, () => {
  if (selection.value) loadOpinion()
  formRefresh.value++
})
function openOpinion(id, revision) {
  if (busy.value) return
  form.value = feedback.value = ''
  if (!material.value?.opinions.some(row => row.id === id)) {
    materialQuery.value = ''
    materialStatus.value = 'all'
    materialKey.value = null
    locateOpinion.value = id
  }
  selection.value = { id, revision }
}

function startOpinion(row, kind = row?.kind || 'meeting') {
  if (!canWrite.value || busy.value || (row && !row.review_eligibility?.candidates?.length)) return
  materialForForm.value = row
  sourceKind.value = kind
  showForm('create')
}
function showForm(name) {
  if (busy.value) return
  feedback.value = ''
  form.value = name
  if (name === 'revision') opinionForForm.value = opinion.value
  if (name === 'review') Object.assign(reviewForm, { decision: '', reason: '', conclusion: '' })
  if (name === 'link') { targetKind.value = 'case'; targetId.value = '' }
  if (name === 'conflict') { conflictIds.value = []; rationale.value = '' }
}

async function submit(request, success, permitted = canWrite.value) {
  if (busy.value || needsRefresh.value || !permitted) return
  const current = ++operation
  busy.value = true
  feedback.value = ''
  try {
    const result = await request()
    if (current !== operation) return
    const previousForm = form.value
    form.value = ''
    if (result?.already_saved) {
      if (previousForm === 'resolve') { impactFocus.value = activeImpact.value; impactStatus.value = 'done' }
      if (tab.value === 'assets') loadAssets()
      if (tab.value === 'impacts') loadImpacts()
      if (tab.value === 'opinions') refreshMaterials()
      feedback.value = '已核对保存回执，当前列表已刷新。'
    } else {
      success(result)
    }
  } catch (error) {
    if (current === operation) {
      feedback.value = requestMessage(error, '提交失败，请核对输入后重试')
      needsRefresh.value = error.response?.status === 409
    }
  } finally {
    if (current === operation) busy.value = false
  }
}

async function refreshBasis() {
  if (busy.value || !needsRefresh.value) return
  const current = ++operation
  const project = props.project
  busy.value = true
  try {
    if (form.value === 'create' && materialForForm.value) {
      const key = materialForForm.value.key
      const result = await api.listMaterials(project, { key })
      if (current !== operation) return
      const found = result.results.find(row => row.key === key)
      if (!found) throw Error('来源不存在或已无权查看。可取消办理并返回资料列表。')
      materialForForm.value = found
    } else if (['revision', 'review', 'link'].includes(form.value) || form.value === 'asset' && origin.value) {
      const id = form.value === 'asset' ? origin.value.id : selection.value.id
      const latest = await api.getOpinion(project, id)
      if (current !== operation) return
      if (form.value === 'asset') origin.value = latest
      else opinions.data.value = latest
      if (form.value === 'revision') opinionForForm.value = latest
      if (form.value === 'link') loadTargets()
    } else if (form.value === 'asset' && editingAsset.value) {
      const latest = await api.getAsset(project, editingAsset.value.id)
      if (current !== operation) return
      editingAsset.value = latest
    } else if (form.value === 'resolve') loadImpacts()
    else if (form.value === 'conflict') loadConflict()
    formRefresh.value++
    needsRefresh.value = false
    feedback.value = '已读取当前依据。请核对版本和已填写的内容后再提交。'
  } catch (error) {
    if (current === operation) feedback.value = requestMessage(error, '读取当前依据失败，请重试')
  } finally {
    if (current === operation) busy.value = false
  }
}

function useOpinion(result) {
  opinions.data.value = result
  if (selection.value?.id !== result.id || selection.value?.revision) openCurrentRevision(result.id)
  else loadList()
}

function openCurrentRevision(id) {
  materialQuery.value = ''
  materialStatus.value = 'all'
  materialKey.value = null
  locateOpinion.value = id
  selection.value = { id }
  loadList()
}

function saveOpinion(body) {
  const prior = form.value === 'revision' ? opinionForForm.value : null
  const project = props.project
  const { kind, id, version } = body.source
  submit(async () => {
    const eligibility = await api.getReviewEligibility(project, {
      source_kind: kind, source_id: id, source_version: version, visibility: body.visibility,
      ...(prior ? { opinion: prior.id } : {}), ...(body.source.opinion ? { origin_opinion: body.source.opinion } : {}),
    })
    if (!eligibility?.candidates?.length) {
      formRefresh.value++
      throw Error(eligibilityMessage(eligibility))
    }
    if (project !== props.project) throw Error('项目已切换')
    return prior ? api.reviseOpinion(project, prior.id, body) : api.createOpinion(project, body)
  }, useOpinion)
}

function saveReview() {
  if (!maySign.value || !Object.hasOwn(decisions, reviewForm.decision) ||
    !reviewForm.reason.trim() || !reviewForm.conclusion.trim()) return
  const { id, revision } = opinion.value
  submit(() => api.reviewOpinion(props.project, id, { revision, ...reviewForm }), useOpinion)
}

function saveLink() {
  const target = availableTargets.value.find(item => item.id === targetId.value)
  if (!reviewable.value || !opinion.value.can_link || !target) return
  const { id, revision } = opinion.value
  submit(() => api.linkAction(props.project, id, { revision, target: { kind: target.kind, id: target.id, version: target.version } }), result => {
    opinion.value.links.push(result)
  })
}

function saveConflict() {
  if (!manager.value || conflictIds.value.length < 2) return
  submit(() => api.groupOpinions(props.project, { opinions: conflictIds.value, rationale: rationale.value }), () => {
    loadList()
    if (selection.value) loadOpinion()
  }, manager.value)
}

function showAssetForm(editing = null, fromOpinion = null) {
  if (busy.value) return
  changeTab('assets')
  editingAsset.value = editing
  origin.value = fromOpinion
  showForm('asset')
}

function openAsset(id, revision) {
  if (busy.value) return
  form.value = feedback.value = ''
  assetSelection.value = { id, revision }
}

function cancelAsset() {
  if (origin.value) changeTab('opinions')
  else showForm('')
}

function inspectEvidence(record) {
  if (!record || busy.value) return
  changeTab('opinions')
  openOpinion(record.id, record.revision)
}

function saveAsset(body) {
  const id = editingAsset.value?.id
  submit(() => id ? api.reviseAsset(props.project, id, body) : api.createAsset(props.project, body), result => {
    assetSelection.value = { id: result.id }
    editingAsset.value = origin.value = null
    loadAssets()
  }, canSaveAsset.value && (manager.value || body.category === 'checklist' && body.visibility === 'project'))
}

function openImpact(row) {
  if (busy.value) return
  activeImpact.value = row.id
  resolution.value = feedback.value = ''
  form.value = 'resolve'
}

function resolveImpact() {
  if (!resolution.value.trim() || !impacts.value?.results.find(row => row.id === activeImpact.value && row.can_resolve && !row.resolved)) return
  submit(() => api.resolveImpact(props.project, activeImpact.value, { resolution: resolution.value }), result => {
    const index = impacts.value.results.findIndex(row => row.id === result.id)
    if (index >= 0) impacts.value.results[index] = result
    impactFocus.value = result.id
    impactStatus.value = 'done'
    activeImpact.value = null
  }, writableProject.value)
}
</script>

<template>
  <div class="expert-workspace" aria-label="专家评审与测试资产">
    <nav class="expert-actions" aria-label="专家工作区">
      <button v-for="(label, key) in tabs" :key="key" type="button" class="wb-button" :class="{ 'wb-primary': tab === key }"
        :aria-pressed="tab === key" :disabled="busy" @click="changeTab(key)"><component :is="tabIcons[key]" />{{ label }}</button>
    </nav>
    <p v-if="currentAccess?.read_only" class="wb-callout">项目已归档，业务记录只读。</p>
    <p v-if="feedback" class="wb-callout" role="alert">{{ feedback }}
      <button v-if="needsRefresh" type="button" class="wb-text" :disabled="busy" @click="refreshBasis">重新读取办理依据</button>
    </p>

    <template v-if="tab === 'opinions'">
      <section v-if="form === 'choose'" class="wb-panel expert-panel" aria-label="新增来源">
        <h3>新增来源</h3>
        <p>知识文章可先存入目录。会议和项目文档可直接登记其中的一条意见。</p>
        <div class="expert-actions">
          <button v-if="articleEditable && !capability?.read_only" type="button" class="wb-button" @click="showForm(''); emit('create-article')">知识文章</button>
          <button v-if="canWrite" type="button" class="wb-button" @click="startOpinion(null, 'meeting')">会议意见</button>
          <button v-if="canWrite" type="button" class="wb-button" @click="startOpinion(null, 'pm_document')">项目文档意见</button>
          <button type="button" class="wb-text" @click="showForm('')">返回列表</button>
        </div>
      </section>
      <ExpertOpinionForm v-else-if="form === 'create' || form === 'revision'" :key="form" :project="project"
        :opinion="form === 'revision' ? opinionForForm : null" :material="form === 'create' ? materialForForm : null"
        :initial-kind="sourceKind" :busy="busy" :read-only="!canWrite || needsRefresh" :refresh="formRefresh"
        @save="saveOpinion" @cancel="showForm('')" />
      <form v-else-if="form === 'conflict'" class="wb-panel expert-form" aria-label="冲突意见分组" @submit.prevent="saveConflict">
        <h3>记录冲突与取舍</h3>
        <p v-if="loadingConflict" role="status">正在读取可见意见…</p>
        <p v-else-if="conflictError" role="alert">{{ conflictError }} <button type="button" class="wb-text" @click="loadConflict">重试</button></p>
        <p v-else-if="opinionRows.length < 2" class="wb-muted">至少需要两条可见意见才能建立冲突分组。</p>
        <fieldset v-if="opinionRows.length"><legend>选择意见</legend>
          <label v-for="row in opinionRows" :key="row.id" class="expert-choice">
            <input v-model="conflictIds" type="checkbox" :value="row.id">{{ row.title }} · {{ row.visibility === 'restricted' ? '受限' : '项目' }}
          </label>
        </fieldset>
        <label>取舍理由<textarea v-model="rationale" required maxlength="4000" rows="3"></textarea></label>
        <div class="expert-actions">
          <button type="submit" class="wb-button wb-primary" :disabled="busy || needsRefresh || conflictIds.length < 2">保存冲突分组</button>
          <button type="button" class="wb-button" :disabled="busy" @click="showForm('')">取消</button>
        </div>
      </form>
      <template v-else>
        <ExpertMaterialBrowser v-model:query="materialQuery" v-model:status="materialStatus" :data="capability" :material="material"
          :selected-opinion="selection?.id" :loading="loadingList" :error="listError" :busy="busy" :can-write="canWrite"
          :manager="manager" :article-editable="articleEditable" :read-only="!capability || capability.read_only"
          @select="selectMaterial" @page="turnPage" @refresh="refreshMaterials" @open-opinion="openOpinion"
          @choose="showForm('choose')" @create="startOpinion" @conflict="showForm('conflict')"
          @view-article="emit('view-article', $event)" @edit-article="emit('edit-article', $event)"
          @delete-article="emit('delete-article', $event)" @export-articles="emit('export-articles')" />
        <div v-if="loadingOpinion" class="wb-panel expert-panel" role="status">读取意见版本中…</div>
        <div v-else-if="opinionError" class="wb-panel expert-panel" role="alert">{{ opinionError }} <button class="wb-text" type="button" @click="loadOpinion">重试</button></div>
        <article v-else-if="opinion" class="wb-panel expert-panel" aria-label="意见版本详情">
          <header class="expert-actions">
            <h3>{{ opinion.title }}</h3>
            <label>查看意见版本<select :value="opinion.revision" :disabled="busy" @change="openOpinion(opinion.id, Number($event.target.value))">
              <option v-for="version in opinion.versions" :key="version.revision" :value="version.revision">v{{ version.revision }}</option>
            </select></label>
          </header>
          <p class="wb-muted">{{ opinion.version_ref }} · {{ opinion.visibility === 'restricted' ? '受限范围' : '项目内可见' }}</p>
          <dl class="expert-facts">
            <div><dt>专家角色</dt><dd>{{ opinion.expert_role }}</dd></div>
            <div><dt>来源与章节</dt><dd>{{ sources[opinion.source.kind] }} · {{ opinion.source.title || opinion.source.id }} {{ opinion.source.section }}</dd></div>
            <div v-if="opinion.source.version"><dt>本版意见引用的来源版本</dt><dd><code :title="opinion.source.version">{{ sourceVersion(opinion.source.version) }}</code></dd></div>
            <div><dt>原登记人</dt><dd>{{ opinion.registrar?.name || '未留存' }}</dd></div>
            <div><dt>本版作者</dt><dd>{{ opinion.version_author?.name || '未留存' }}</dd></div>
            <div><dt>关联需求</dt><dd>{{ opinion.requirement }}</dd></div>
            <div><dt>适用范围</dt><dd>{{ [opinion.product, opinion.version_scope, opinion.module].filter(Boolean).join(' · ') }}</dd></div>
          </dl>
          <p v-if="opinion.source_changed" class="wb-callout">来源已变更，请核对最新版本并登记修订。历史版本和评审仍可查阅。</p>
          <h4>专家原话</h4><blockquote>{{ opinion.original_text }}</blockquote>
          <p v-if="opinion.change_note" class="wb-muted">修订说明 · {{ opinion.change_note }}</p>
          <h4>项目组处理结论</h4>
          <template v-if="opinion.review">
            <p><strong>{{ decisions[opinion.review.decision] }}</strong> · {{ opinion.review.conclusion }}</p>
            <p>评审理由 · {{ opinion.review.reason }}</p>
            <p class="wb-muted">签署人 · {{ opinion.review.reviewer?.name || '未留存' }}<template v-if="opinion.review.reviewer_role === 'supervisor'"> · 测试主管</template><template v-if="opinion.review.reviewed_at"> · {{ dateLabel(opinion.review.reviewed_at) }}</template></p>
            <p v-if="opinion.review.decision === 'clarify'" class="wb-muted">补充原话与修订理由后，新版本重新送交独立评审。</p>
          </template>
          <p v-else class="wb-callout">{{ candidateNames(opinion.review_eligibility) ? '待独立评审 · 可办理的测试主管：' + candidateNames(opinion.review_eligibility) : eligibilityMessage(opinion.review_eligibility) }}</p>
          <template v-if="opinion.conflict">
            <h4>并列冲突意见</h4>
            <div class="expert-conflict">
              <section v-for="row in opinion.conflict.opinions" :key="row.id">
                <button type="button" class="wb-text" :disabled="busy" @click="openOpinion(row.id, row.revision)">{{ row.title }} · v{{ row.revision }}</button>
                <blockquote v-if="row.original_text">{{ row.original_text }}</blockquote>
                <p>{{ decisions[row.decision] || '待评审' }}</p>
              </section>
            </div>
            <p>评审取舍 · {{ opinion.conflict.rationale }}</p>
          </template>
          <template v-if="opinion.links.length">
            <h4>已关联的测试行动</h4>
            <ul><li v-for="link in opinion.links" :key="link.id">
              <a v-if="link.kind === 'case'" :href="casePath(project, link.target_id)">{{ targetKinds[link.kind] }} #{{ link.target_id }}</a>
              <button v-else-if="['risk', 'checklist'].includes(link.kind)" type="button" class="wb-text" :disabled="busy"
                @click="changeTab('assets'); openAsset(link.target_id, Number(link.target_version))">{{ targetKinds[link.kind] }} #{{ link.target_id }}</button>
              <span v-else>{{ targetKinds[link.kind] }} #{{ link.target_id }}</span>
              · 引用版本 <code :title="link.target_version">{{ String(link.target_version).slice(0, 12) }}</code>
            </li></ul>
          </template>
          <div class="expert-actions">
            <button v-if="canWrite && opinion.can_revise" type="button" class="wb-button" :disabled="busy" @click="showForm('revision')">{{ opinion.review?.decision === 'clarify' ? '补充意见修订' : '登记新版意见' }}</button>
            <button v-if="maySign" type="button" class="wb-button wb-primary" :disabled="busy" @click="showForm('review')">填写评审决定</button>
            <button v-if="reviewable && opinion.can_link" type="button" class="wb-button" :disabled="busy" @click="showForm('link')">关联测试行动</button>
            <button v-if="manager && opinion.can_derive_asset" type="button" class="wb-button" :disabled="busy" @click="showAssetForm(null, opinion)">提炼复用资产</button>
            <button v-else-if="reviewable && opinion.can_derive_checklist" type="button" class="wb-button" :disabled="busy" @click="showAssetForm(null, opinion)">提炼项目检查清单</button>
          </div>
          <form v-if="form === 'review'" class="expert-form" aria-label="评审专家意见" @submit.prevent="saveReview">
            <label>评审决定<select v-model="reviewForm.decision" aria-label="评审决定" required>
              <option disabled value="">选择评审决定</option>
              <option v-for="(label, key) in decisions" :key="key" :value="key">{{ label }}</option>
            </select></label>
            <label>{{ reviewForm.decision === 'partial' ? '处理结论（写明采纳范围和暂缓内容）' : '处理结论' }}<textarea v-model="reviewForm.conclusion" aria-label="处理结论" required rows="2" maxlength="4000"></textarea></label>
            <label>评审理由<textarea v-model="reviewForm.reason" aria-label="评审理由" required rows="2" maxlength="4000"></textarea></label>
            <div class="expert-actions"><button type="submit" class="wb-button wb-primary" :disabled="busy || needsRefresh || !maySign || !reviewForm.decision || !reviewForm.reason.trim() || !reviewForm.conclusion.trim()">保存评审</button>
              <button type="button" class="wb-button" :disabled="busy" @click="showForm('')">取消</button></div>
          </form>
          <form v-else-if="form === 'link'" class="expert-form" aria-label="关联测试行动" @submit.prevent="saveLink">
            <label>行动类型<select v-model="targetKind" aria-label="行动类型" @change="targetId = ''">
              <option v-for="(label, key) in targetKinds" :key="key" :value="key">{{ label }}</option>
            </select></label>
            <label>测试行动<select v-model="targetId" aria-label="测试行动" required :disabled="loadingTargets || !!targetError">
              <option value="">{{ loadingTargets ? '正在读取…' : '选择未关联的当前版本' }}</option>
              <option v-for="item in availableTargets" :key="item.id" :value="item.id">{{ item.title }} · {{ sourceVersion(String(item.version)) }}</option>
            </select></label>
            <p v-if="targetError" role="alert">{{ targetError }} <button type="button" class="wb-text" @click="loadTargets">重试</button></p>
            <div class="expert-actions"><button type="submit" class="wb-button wb-primary" :disabled="busy || needsRefresh || !targetId">保存版本关联</button>
              <button type="button" class="wb-button" :disabled="busy" @click="showForm('')">取消</button></div>
          </form>
        </article>
      </template>
    </template>

    <template v-else-if="tab === 'assets'">
      <div v-if="form !== 'asset'" class="expert-actions">
        <label>搜索资产<input v-model.trim="assetQuery" type="search" aria-label="搜索资产" placeholder="搜索资产标题、摘要或检查项"></label>
        <label>资产类别<select v-model="assetCategory" aria-label="筛选资产类别">
          <option value="">全部类别</option><option v-for="(label, key) in categories" :key="key" :value="key">{{ label }}</option>
        </select></label>
        <label>共享范围<select v-model="assetScope" aria-label="筛选共享范围">
          <option value="all">全部可见资产</option><option value="project">本项目</option><option value="public">平台共享</option>
        </select></label>
        <button v-if="manager" type="button" class="wb-button wb-primary" :disabled="busy" @click="showAssetForm()">登记复用资产</button>
      </div>
      <ExpertAssetForm v-if="form === 'asset'" :key="editingAsset?.id || origin?.id || 'new'" :project="project"
        :origin="origin" :asset="editingAsset" :checklist-only="!!origin && !origin.can_derive_asset" :busy="busy" :read-only="!canSaveAsset || needsRefresh" :refresh="formRefresh" @save="saveAsset" @cancel="cancelAsset" />
      <div v-else class="expert-split">
        <section class="wb-panel expert-panel" aria-label="资产列表">
          <p v-if="loadingAssets" role="status">正在读取资产…</p>
          <p v-else-if="assetListError" role="alert">{{ assetListError }} <button type="button" class="wb-text" @click="loadAssets">重试</button></p>
          <p v-else-if="!assetRows.length" class="wb-muted">{{ assetQuery || assetCategory || assetScope !== 'all' ? '没有匹配的资产。' : '尚无测试资产，可独立登记或从已采纳意见提炼。' }}</p>
          <p v-if="assets" class="wb-muted"><template v-if="assets.asset_count != null">共 {{ assets.asset_count }} 项可见资产 · </template>{{ assetRows.length }} 项匹配资产</p>
          <ul v-if="assetRows.length" class="expert-list">
            <li v-for="row in assetRows" :key="row.version_ref">
              <button type="button" class="wb-text" :disabled="busy" @click="openAsset(row.id)">{{ row.title }}</button>
              <small>{{ categories[row.category] }} · v{{ row.version }} · {{ row.visibility === 'public' ? '平台共享' : '项目内' }}</small>
              <small v-if="row.product || row.version_scope">{{ [row.product, row.version_scope].filter(Boolean).join(' · ') }}</small>
              <small v-if="row.origin">依据 · {{ row.origin.title }} · v{{ row.origin.revision }}</small>
            </li>
          </ul>
        </section>
        <section v-if="loadingAsset || assetError || asset" class="wb-panel expert-panel" aria-label="资产版本详情">
          <p v-if="loadingAsset" role="status">正在读取资产版本…</p>
          <p v-else-if="assetError" role="alert">{{ assetError }} <button type="button" class="wb-text" @click="loadAsset">重试</button></p>
          <template v-else-if="asset">
            <header class="expert-actions"><h3>{{ asset.title }}</h3>
              <label>资产版本<select :value="asset.version" @change="openAsset(asset.id, Number($event.target.value))">
                <option v-for="version in asset.versions" :key="version" :value="version">v{{ version }}</option>
              </select></label>
            </header>
            <p class="wb-muted">{{ categories[asset.category] }} · {{ asset.version_ref }} · {{ asset.visibility === 'public' ? '平台共享' : '项目内' }}</p>
            <p v-if="asset.module || asset.product || asset.version_scope">{{ [asset.module, asset.product, asset.version_scope].filter(Boolean).join(' · ') }}</p>
            <p>{{ asset.summary }}</p>
            <button v-if="asset.origin" type="button" class="wb-text" @click="inspectEvidence(asset.origin)">查看依据意见 · {{ asset.origin.title }} · v{{ asset.origin.revision }}</button>
            <dl class="expert-facts"><div v-for="(value, key) in asset.details" :key="key">
              <dt>{{ categoryFields[asset.category]?.[key] || key }}</dt><dd>{{ value }}</dd>
            </div></dl>
            <button v-if="manager && asset.can_revise" type="button" class="wb-button" @click="showAssetForm(asset)">登记资产新版本</button>
          </template>
        </section>
      </div>
    </template>

    <template v-else-if="tab === 'impacts'">
      <div class="expert-actions">
        <label>搜索复核<input v-model.trim="impactQuery" type="search" aria-label="搜索复核" placeholder="搜索用例、原因或复核结果" :disabled="busy"></label>
        <label>复核状态<select v-model="impactStatus" aria-label="筛选复核状态" :disabled="busy">
          <option value="pending">待复核</option><option value="done">已复核</option><option value="all">全部状态</option>
        </select></label>
        <button type="button" class="wb-button" :disabled="busy || loadingImpacts" @click="loadImpacts">刷新复核</button>
      </div>
      <section class="wb-panel expert-panel" aria-label="影响复核列表">
        <p v-if="loadingImpacts" role="status">正在读取复核待办…</p>
        <p v-else-if="impactError" role="alert">{{ impactError }} <button type="button" class="wb-text" @click="loadImpacts">重试</button></p>
        <p v-else-if="focusedImpactMissing" role="alert">该复核记录不存在或不可见。<button class="wb-text" type="button" @click="impactFocus = null">返回可见列表</button></p>
        <p v-else-if="!impacts?.results.length" class="wb-muted">尚无已关联用例的变更。</p>
        <p v-else-if="!impactRows.length" class="wb-muted">{{ impactQuery ? '没有匹配的复核记录。' : impactStatus === 'pending' ? '当前没有待复核的事项。' : '当前没有已复核的记录。' }}</p>
        <p v-if="impacts" class="wb-muted">共 {{ impacts.results.length }} 项复核 · {{ pendingImpacts }} 项待复核 · {{ impactRows.length }} 项匹配记录</p>
        <ul v-if="impactRows.length" class="expert-list">
          <li v-for="row in impactRows" :key="row.id" :class="{ 'expert-selected': row.id === impactFocus }">
            <strong>{{ row.case_code }} {{ row.case_title }}</strong>
            <small>{{ impactCauses[row.cause] }} · {{ row.resolved ? '已复核' : '待复核' }}<template v-if="row.owner"> · 负责人 {{ row.owner.name }}</template></small>
            <span v-if="row.change_note">变化说明 · {{ row.change_note }}</span>
            <small v-if="row.case_version">关联时的用例版本 · <code :title="row.case_version">{{ sourceVersion(row.case_version) }}</code></small>
            <div class="expert-actions">
              <a v-if="row.case_code" :href="casePath(project, row.case_id)">查看受影响用例</a>
              <button v-if="row.opinion" type="button" class="wb-text" :disabled="busy"
                @click="inspectEvidence(row.opinion)">当时依据 · {{ row.opinion.title }} · v{{ row.opinion.revision }}</button>
              <button v-if="row.trigger_opinion && !sameRevision(row.trigger_opinion, row.opinion)" type="button" class="wb-text" :disabled="busy"
                @click="inspectEvidence(row.trigger_opinion)">触发复核的版本 · {{ row.trigger_opinion.title }} · v{{ row.trigger_opinion.revision }}</button>
              <button v-if="row.current_opinion && !sameRevision(row.current_opinion, row.trigger_opinion) && !sameRevision(row.current_opinion, row.opinion)" type="button" class="wb-text"
                :disabled="busy" @click="inspectEvidence(row.current_opinion)">当前依据 · {{ row.current_opinion.title }} · v{{ row.current_opinion.revision }}</button>
            </div>
            <p v-if="row.resolved && row.resolution">{{ row.resolution }}</p>
            <small v-if="row.resolved && (row.resolved_by || row.resolved_at)">{{ row.resolved_by?.name }} <time v-if="row.resolved_at">{{ dateLabel(row.resolved_at) }}</time></small>
            <button v-if="!row.resolved && writableProject && row.can_resolve" type="button" class="wb-button" :disabled="busy" @click="openImpact(row)">处理复核</button>
            <small v-else-if="!row.resolved && writableProject && !row.opinion">来源已受限，请由项目负责人办理。</small>
            <form v-if="form === 'resolve' && activeImpact === row.id" class="expert-form" aria-label="处理复核待办" @submit.prevent="resolveImpact">
              <label>复核结果与行动<textarea v-model="resolution" aria-label="复核结果与行动" required rows="2" maxlength="2000"></textarea></label>
              <button type="submit" class="wb-button wb-primary" :disabled="busy || needsRefresh || !resolution.trim()">完成复核</button>
              <button type="button" class="wb-button" :disabled="busy" @click="showForm('')">取消</button>
            </form>
          </li>
        </ul>
      </section>
    </template>
  </div>
</template>

<style scoped>
.expert-workspace { display: grid; gap: 14px; }
.expert-workspace :deep(.expert-actions) { display: flex; align-items: center; flex-wrap: wrap; gap: 8px; }
.expert-split { display: grid; grid-template-columns: minmax(185px, 1fr) minmax(0, 2.6fr); gap: 14px; align-items: start; }
.expert-panel, .expert-workspace :deep(.wb-panel.expert-form) { padding: 16px; overflow-wrap: anywhere; }
.expert-panel h3 { margin: 0; flex: 1; }
.expert-list { list-style: none; margin: 0; padding: 0; }
.expert-list > li { display: grid; gap: 5px; padding: 10px 0; border-top: 1px solid var(--wb-line); }
.expert-list > li:first-child { border-top: 0; padding-top: 0; }
.expert-list .expert-selected { border-inline-start: 3px solid var(--wb-accent); padding-inline-start: 8px; }
.expert-list small, .expert-facts dt { color: var(--wb-muted); }
.expert-list button { justify-self: start; text-align: left; }
.expert-facts, .expert-conflict, .expert-workspace :deep(.expert-fields) { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(100%, 200px), 1fr)); gap: 10px; }
.expert-facts dd { margin: 3px 0 0; }
.expert-panel :is(p, blockquote, dd) { white-space: pre-wrap; }
.expert-panel blockquote { padding: 8px 12px; margin: 0; border-inline-start: 3px solid var(--wb-line); background: var(--wb-soft); }
.expert-conflict > section { border: 1px solid var(--wb-line); padding: 10px; border-radius: 8px; }
.expert-workspace :deep(.expert-form) { display: grid; gap: 10px; }
.expert-panel .expert-form { border-top: 1px solid var(--wb-line); margin-top: 10px; padding-top: 10px; }
.expert-form > button { justify-self: start; }
.expert-workspace :deep(label) { display: grid; gap: 4px; font-size: 13px; }
.expert-workspace :deep(label.expert-choice) { display: flex; align-items: center; }
.expert-workspace :deep(:is(input:not([type=checkbox]), select, textarea)) { box-sizing: border-box; width: 100%; min-height: 32px; padding: 5px 8px; border: 1px solid var(--ui-control-line); border-radius: var(--ui-input-radius); background: var(--wb-surface); color: var(--el-text-color-primary); font: inherit; }
.expert-workspace :deep(textarea) { resize: vertical; }
@media (max-width: 680px) { .expert-split { grid-template-columns: minmax(0, 1fr); } }
</style>
