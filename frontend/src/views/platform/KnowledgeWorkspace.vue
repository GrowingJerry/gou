<script setup>
import { computed, nextTick, onBeforeUnmount, ref, watch } from 'vue'
import { Collection, Document, FolderOpened, Plus, Refresh, Search, Upload } from '@element-plus/icons-vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { useRoute, useRouter } from 'vue-router'
import * as api from '@/api/platform'
import RecordEditor from './RecordEditor.vue'
import ContentRecordDetail from './ContentRecordDetail.vue'
import KnowledgeImport from './KnowledgeImport.vue'
import ExpertWorkspace from './ExpertWorkspace.vue'
import { contentTags, exportContent, useContentWorkspace } from './useContentWorkspace'
import { format, labels } from './catalog'
import './workbench.css'
const props = defineProps({ project: Number, manage: Boolean, record: [String, Array] })
const route = useRoute(), router = useRouter()
const expertTab = computed(() => route?.query?.expert)
const asPositiveId = value => typeof value === 'string' && /^[1-9]\d*$/.test(value) && Number.isSafeInteger(Number(value)) ? Number(value) : undefined
const { rows, loading, error, canEdit, query, category, status, tag, page, filtered, visible, categories, tags, statuses,
  detail, detailLoading, detailError, openDetail, closeDetail, load, resetFilters } = useContentWorkspace(props, () => 'knowledge')
const expertDirectory = computed(() => category.value === '专家意见')
const materialRefresh = ref(0)
watch([expertTab, () => props.project], ([value]) => {
  if (['opinions', 'materials', 'assets', 'impacts'].includes(value)) category.value = '专家意见'
}, { immediate: true })
async function refreshKnowledge() {
  const project = props.project
  await load()
  if (props.project === project) materialRefresh.value++
}
function pickArticle(id, action) {
  const row = rows.value.find(item => item.id === id)
  if (row) action(row)
  else feedback.value = '这篇文章已更新或不可见，请刷新后再打开。'
}
function exportExpertArticles() {
  if (loading.value || error.value) return
  exportContent(rows.value.filter(row => row.category === '专家意见'), `expert-knowledge-${props.project}.json`)
}
function directory(item) {
  category.value = item
  if (item !== '专家意见' && expertTab.value) {
    const { expert, opinion, asset, impact, version, ...query } = route.query
    router.replace({ query })
  }
}
const importing = ref(false), registerButton = ref(null)
let opener
function closeEditor() {
  editing.value = importing.value = false
  nextTick(() => (opener?.isConnected && !opener.disabled ? opener : registerButton.value)?.focus())
}
function startImport(event) {
  if (!canEdit.value || editing.value || importing.value) return
  opener = event.currentTarget
  importing.value = true
}
const editing = ref(false), selected = ref(null), busy = ref(false), feedback = ref('')
const directories = computed(() => [...new Set(['用例库', '软测知识', '软测标准', '甲方意见', '专家意见', ...categories.value])])
const canEditRow = row => canEdit.value && !row?.source_ref
let generation = 0
watch(() => props.project, () => { generation++; importing.value = editing.value = busy.value = false; selected.value = null; feedback.value = '' })
onBeforeUnmount(() => generation++)
function edit(row, event) {
  if (!canEditRow(row) || editing.value || importing.value) return
  opener = event?.currentTarget || document.activeElement
  selected.value = row
  editing.value = true
  feedback.value = ''
}
async function save(data) {
  if (!canEditRow(selected.value) || busy.value) return
  const current = generation
  busy.value = true
  feedback.value = ''
  try {
    await api.save(props.project, 'knowledge', selected.value?.id, data)
    if (current !== generation) return
    await refreshKnowledge()
    if (current === generation) closeEditor()
  } catch (e) {
    if (current === generation) {
      feedback.value = e.response?.data?.message || '保存失败，请核对后重试。'
      ElMessage.error(feedback.value)
    }
  } finally {
    if (current === generation) busy.value = false
  }
}
async function remove(row) {
  if (!canEditRow(row) || busy.value) return
  const current = generation
  try {
    await ElMessageBox.confirm(`删除「${row.title}」？`, '确认删除', { type: 'warning', confirmButtonText: '删除', cancelButtonText: '取消' })
  } catch { return }
  if (current !== generation || !canEditRow(row)) return
  busy.value = true
  feedback.value = ''
  try {
    await api.remove(props.project, 'knowledge', row.id)
    if (current === generation) await refreshKnowledge()
  } catch (e) {
    if (current === generation) feedback.value = e.response?.data?.message || '删除失败，请重试。'
  } finally {
    if (current === generation) busy.value = false
  }
}
</script>
<template>
  <section class="wb knowledge-workspace" aria-label="知识工作区">
    <div class="knowledge-actions"><span class="wb-muted">项目知识 · 按最近更新时间排序</span><div><button class="wb-button" :disabled="loading" @click="refreshKnowledge"><Refresh />刷新</button><button v-if="canEdit" class="wb-button" :disabled="busy" @click="startImport"><Upload />导入文件</button><button v-if="canEdit && !expertDirectory" ref="registerButton" class="wb-button wb-primary" :disabled="busy" @click="edit(null, $event)"><Plus />登记知识</button></div></div>
    <p v-if="feedback" role="alert">{{ feedback }}</p>
    <div class="knowledge-layout">
      <aside class="wb-panel knowledge-directory">
        <h2><Collection />知识目录</h2>
        <button :aria-pressed="!category" @click="directory('')"><FolderOpened />全部知识<span>{{ loading || error ? '—' : rows.length + ' 篇' }}</span></button>
        <button v-for="item in directories" :key="item" :aria-pressed="category === item" @click="directory(item)"><Document />{{ item }}<span>{{ loading || error ? '—' : rows.filter(row => (row.category || '未分类') === item).length + ' 篇' }}</span></button>
        <div class="knowledge-directory-note"><h3>来源与适用范围</h3><p>当前项目内可见知识<br>保留实际来源标识<br>文档修订从来源读取</p></div>
      </aside>
      <div class="knowledge-main">
        <section v-if="expertDirectory" class="knowledge-reviews" aria-label="意见评审">
          <ExpertWorkspace :key="project" :project="project" :initial-tab="expertTab"
            :article-editable="canEdit && !busy" :material-refresh="materialRefresh"
            @create-article="edit(null)" @view-article="openDetail" @edit-article="id => pickArticle(id, edit)"
            @delete-article="id => pickArticle(id, remove)" @export-articles="exportExpertArticles"
            :opinion-id="asPositiveId(route?.query?.opinion)" :asset-id="asPositiveId(route?.query?.asset)"
            :impact-id="asPositiveId(route?.query?.impact)" :selected-version="asPositiveId(route?.query?.version)" />
        </section>
        <template v-else>
        <div class="wb-panel knowledge-toolbar">
          <label class="knowledge-search"><Search /><input v-model="query" type="search" aria-label="搜索知识" placeholder="搜索知识、正文、标签或来源…"></label>
          <select v-model="status" aria-label="状态筛选"><option value="">全部状态</option><option v-for="item in statuses" :key="item" :value="item">{{ format(item) }}</option></select>
          <select v-model="tag" aria-label="标签筛选"><option value="">全部标签</option><option v-for="item in tags" :key="item" :value="item">{{ item }}</option></select>
        </div>
        <div class="knowledge-section-title"><h2>{{ category || '全部知识' }}<small v-if="!loading && !error">{{ filtered.length }} 条知识</small></h2><button v-if="query || category || status || tag" class="wb-text" @click="resetFilters">清除筛选</button></div>
        <div v-if="loading" class="wb-panel wb-empty" role="status">正在加载知识条目…</div>
        <div v-else-if="error" class="wb-panel wb-empty" role="alert">{{ error }} <button class="wb-text" @click="load">重试</button></div>
        <div v-else-if="!filtered.length" class="wb-panel wb-empty knowledge-empty">
          <Collection aria-hidden="true" />
          <h3>{{ rows.length ? '没有匹配的知识' : '暂无知识条目' }}</h3>
          <p>{{ rows.length ? '调整关键词、目录或标签后查看。' : '当前项目尚无可见知识，可在有权限时登记文章。' }}</p>
          <button v-if="rows.length && (query || category || status || tag)" class="wb-button" @click="resetFilters">查看全部知识</button>
          <button v-else-if="!rows.length && canEdit && !expertDirectory" class="wb-button wb-primary" :disabled="busy" @click="edit(null, $event)"><Plus />登记第一条知识</button>
        </div>
        <div v-else class="knowledge-grid">
          <article v-for="row in visible" :key="row.id" class="wb-panel knowledge-card">
            <header><span class="knowledge-icon"><Document /></span><span>{{ row.category || '未分类' }}</span><span class="knowledge-status" :data-status="row.status">{{ format(row.status) }}</span></header>
            <button class="wb-text knowledge-title" @click="openDetail(row.id)"><h3>{{ row.title }}</h3></button>
            <p class="knowledge-excerpt">{{ row.content || '暂无正文。' }}</p>
            <div class="knowledge-tags"><button v-for="item in contentTags(row)" :key="item" :aria-pressed="tag === item" @click="tag = tag === item ? '' : item">{{ item }}</button></div>
            <footer>
              <span v-if="row.expert_name">{{ labels.expert_name }}：{{ row.expert_name }}</span>
              <span v-if="row.client_name">{{ labels.client_name }}：{{ row.client_name }}</span>
              <span>来源：{{ row.source_ref || '项目内登记' }}</span><time>{{ row.updated_at?.slice(0, 10) || '未提供更新时间' }}</time>
            </footer>
            <div class="knowledge-card-actions"><button class="wb-text" @click="openDetail(row.id)">{{ row.source_ref?.startsWith('tdsp:') ? '查看正文与版本' : '查看详情' }}</button><template v-if="canEditRow(row)"><button class="wb-text" :disabled="busy" @click="edit(row, $event)">编辑</button><button class="wb-text" :disabled="busy" @click="remove(row)">删除</button></template></div>
          </article>
        </div>
        <div v-if="!loading && !error && filtered.length" class="knowledge-pagination"><span class="wb-muted">共 {{ filtered.length }} 条 · 第 {{ page }} / {{ Math.ceil(filtered.length / 12) }} 页</span><button class="wb-button" :disabled="page === 1" @click="page--">上一页</button><button class="wb-button" :disabled="page * 12 >= filtered.length" @click="page++">下一页</button><button class="wb-text" @click="exportContent(filtered, `knowledge-${project}.json`)">导出筛选结果</button></div>
        </template>
        <p v-if="detailLoading" role="status">正在读取详情…</p><p v-if="detailError" role="alert">{{ detailError }}</p>
      </div>
    </div>
    <KnowledgeImport v-if="importing" :project="project" :category="category" @close="closeEditor" @imported="refreshKnowledge" />
    <RecordEditor v-if="editing" :initial-category="category" :server-error="feedback" :project="project" kind="knowledge" :row="selected" :busy="busy" @close="closeEditor" @save="save" />
    <ContentRecordDetail v-if="detail" :key="`${project}-${detail.id}`" :project="project" kind="knowledge" :row="detail" :manage="manage" @close="closeDetail" />
  </section>
</template>
<style scoped>
.knowledge-actions, .knowledge-actions > div, .knowledge-section-title, .knowledge-pagination { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }
.knowledge-actions, .knowledge-section-title { justify-content: space-between; }
.knowledge-layout { display: grid; grid-template-columns: 210px minmax(0, 1fr); gap: 22px; align-items: start; }
.knowledge-directory { padding: 18px 10px; }
.knowledge-directory h2 { display: flex; align-items: center; gap: 8px; margin: 0 10px 16px; font-size: 14px; }
.knowledge-directory > button { width: 100%; display: flex; align-items: center; gap: 9px; padding: 12px 10px; margin: 3px 0; background: transparent; border: 0; border-radius: 7px; text-align: left; font: inherit; color: var(--wb-muted); cursor: pointer; }
.knowledge-directory > button[aria-pressed=true] { background: var(--wb-soft); color: var(--wb-accent); font-weight: 600; }
.knowledge-directory > button span { margin-left: auto; font-size: 11px; }
.knowledge-directory-note { margin: 18px 10px 0; border-top: 1px solid var(--wb-line); padding-top: 15px; }
.knowledge-directory-note h3 { font-size: 12px; margin: 0; }
.knowledge-directory-note p { font-size: 11px; line-height: 2.2; color: var(--wb-muted); }
.knowledge-main { min-width: 0; display: grid; gap: 16px; }
.knowledge-toolbar { padding: 12px; display: grid; grid-template-columns: minmax(0, 1fr) 120px 135px; gap: 10px; }
.knowledge-search { position: relative; display: flex; align-items: center; }
.knowledge-search svg { position: absolute; left: 10px; color: var(--wb-muted); }
.knowledge-search input { padding-left: 34px; }
.knowledge-section-title h2 { font-size: 15px; margin: 0; }
.knowledge-section-title small { font-size: 11px; font-weight: 400; color: var(--wb-muted); margin-left: 10px; }
.knowledge-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 16px; }
.knowledge-card { padding: 20px; min-width: 0; display: flex; flex-direction: column; }
.knowledge-card header { display: flex; gap: 8px; align-items: center; color: var(--wb-muted); font-size: 11px; }
.knowledge-icon { display: grid; place-items: center; width: 34px; height: 34px; border-radius: 9px; color: var(--wb-accent); background: var(--wb-soft); }
.knowledge-status { margin-left: auto; border-radius: 5px; padding: 4px 7px; background: var(--el-fill-color-light); }
.knowledge-status[data-status=published] { background: var(--wb-soft); color: var(--wb-accent); }
.knowledge-title h3 { font-size: 16px; line-height: 1.6; margin: 15px 0 8px; }
.knowledge-excerpt { margin: 0 0 16px; color: var(--wb-muted); font-size: 12px; line-height: 1.8; display: -webkit-box; -webkit-line-clamp: 3; -webkit-box-orient: vertical; overflow: hidden; overflow-wrap: anywhere; }
.knowledge-tags { display: flex; flex-wrap: wrap; gap: 6px; margin-top: auto; }
.knowledge-tags button { font: inherit; font-size: 12px; border: 1px solid var(--wb-line); background: var(--el-fill-color-lighter); color: var(--wb-muted); border-radius: 4px; padding: 4px 7px; cursor: pointer; }
.knowledge-tags button[aria-pressed=true] { background: var(--wb-soft); color: var(--wb-accent); }
.knowledge-card footer { margin-top: 18px; padding-top: 12px; border-top: 1px solid var(--wb-line); display: flex; flex-wrap: wrap; gap: 8px; justify-content: space-between; font-size: 12px; color: var(--wb-muted); overflow-wrap: anywhere; }
.knowledge-card-actions { display: flex; gap: 14px; margin-top: 12px; font-size: 11px; }
.knowledge-card-actions > :first-child { margin-right: auto; }
.knowledge-pagination { font-size: 11px; }
.knowledge-pagination > span { margin-right: auto; }
[role=alert] { color: var(--el-color-danger); }
@media (max-width: 1100px) { .knowledge-layout { grid-template-columns: 180px minmax(0, 1fr); gap: 14px; } .knowledge-toolbar { grid-template-columns: 1fr 1fr; } .knowledge-search { grid-column: 1 / -1; } }
@media (max-width: 760px) { .knowledge-layout, .knowledge-grid { grid-template-columns: 1fr; } .knowledge-directory { display: flex; flex-wrap: wrap; gap: 5px; padding: 12px; } .knowledge-directory h2 { width: 100%; margin-bottom: 6px; } .knowledge-directory > button { width: auto; padding: 8px; } .knowledge-directory-note { display: none; } .knowledge-pagination { justify-content: center; } }
.knowledge-main .knowledge-empty { padding:44px 16px; }
.knowledge-main .knowledge-empty > svg { width:46px; height:46px; color:var(--ui-primary); background:var(--ui-tint); border-radius:14px; padding:11px; }
.knowledge-main .knowledge-empty :is(h3,p) { margin:0; }
.knowledge-main .knowledge-empty h3 { font-size:18px; color:var(--ui-text); }
.knowledge-main .knowledge-empty .wb-button { margin-top:10px; }
</style>
