<script setup>
import { computed, onBeforeUnmount, ref, shallowRef, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { loadWorkflow, sendWorkflow } from '@/api/projectWorkflow'
import { documentIntegrationEntry, newRequestKey } from '@/api/platform'
import WorkspaceIcon from '@/components/WorkspaceIcon.vue'
import WorkspaceTabs from '@/components/WorkspaceTabs.vue'
import DocumentConversation from './DocumentConversation.vue'
import DocumentFilter from './DocumentFilter.vue'
import { format } from './catalog'
import ContentRecordDetail from './ContentRecordDetail.vue'
import { exportContent, useContentWorkspace } from './useContentWorkspace'
import './workbench.css'
const props = defineProps({ project: Number, manage: Boolean, mode: { type: String, default: 'documents' }, record: [String, Array] })
const documents = computed(() => props.mode !== 'reports')
const view = ref('directory')
const autoRead = ref(false)
const initialRevision = ref()
const documentViews = [['directory', '文档目录'], ['conversation', '检索对话']]
watch([() => props.project, documents], () => { view.value = 'directory'; autoRead.value = false; initialRevision.value = undefined })
const entryUrl = ref(null), entryState = ref('loading'), entryAttempt = ref(0)
watch([documents, entryAttempt], async ([enabled], _, onCleanup) => {
  if (!enabled) return
  const controller = new AbortController()
  onCleanup(() => controller.abort())
  entryState.value = 'loading'
  try {
    const { url } = await documentIntegrationEntry(controller.signal)
    if (controller.signal.aborted) return
    entryUrl.value = url
    entryState.value = url ? 'ready' : 'unconfigured'
  } catch {
    if (!controller.signal.aborted) entryState.value = 'error'
  }
}, { immediate: true })
const { reportFilters, rows, loading, error, query, category, status, page, total, pageCount, submitSearch, filtered, visible, categories, statuses,
  detail, detailLoading, detailError, openDetail, closeDetail, load, resetFilters } = useContentWorkspace(props,
  () => documents.value ? 'knowledge' : 'reports', () => documents.value ? 'tdsp' : undefined, { serverPaging: true, liveSource: () => documents.value })
function showDirectoryRecord(row, read = false) {
  initialRevision.value = undefined
  autoRead.value = read
  openDetail(row.id)
}
function showConversationRecord(row, revision) {
  initialRevision.value = revision
  autoRead.value = true
  detailError.value = ''
  detail.value = row
}
const route = useRoute(), router = useRouter()
const linkTarget = shallowRef(null), linkBusy = ref(false), linkError = ref('')
const linkContext = computed(() => documents.value && route.query.project === String(props.project) &&
  typeof route.query.stage === 'string' && typeof route.query.type === 'string' ? [route.query.project, route.query.stage, route.query.type] : null)
let linkGeneration = 0, pendingLink = null
async function readTarget() {
  const generation = ++linkGeneration, context = linkContext.value
  linkTarget.value = null; pendingLink = null; linkError.value = ''; linkBusy.value = false
  if (!context) return
  const [project, stage, type] = context
  try {
    const { model } = await loadWorkflow()
    if (generation !== linkGeneration) return
    const p = model.projects.find(p => p.id === project), s = p?.stages.find(s => s.key === stage)
    if (p && !p.archived && p.classification !== 'CONTROLLED' && s?.applicable && s.status !== 'COMPLETED' && s.docs.some(d => d.type === type)) {
      linkTarget.value = { projectId: project, stageId: s.id, expectedRevision: p.revision, stage, type }
    } else linkError.value = '当前阶段不允许引用此类型的文档。'
  } catch (e) { if (generation === linkGeneration) linkError.value = e.message || '读取阶段信息失败。' }
}
watch(linkContext, readTarget, { immediate: true })
onBeforeUnmount(() => { linkGeneration++ })
async function linkRevision(revision) {
  const target = linkTarget.value, generation = linkGeneration
  if (!target || !detail.value || linkBusy.value || !Number.isSafeInteger(revision) || revision <= 0) return
  const data = { docType: target.type, documentId: String(detail.value.id), revisionId: String(revision) }
  const signature = JSON.stringify(data)
  if (pendingLink?.signature !== signature) pendingLink = { signature, id: newRequestKey() }
  linkBusy.value = true; linkError.value = ''
  try {
    await sendWorkflow({ id: pendingLink.id, type: 'DOC_LINK_SOURCE', projectId: target.projectId,
      stageId: target.stageId, expectedRevision: target.expectedRevision, data })
    if (generation === linkGeneration) await router.push({ path: '/project-management', query: { project: target.projectId, stage: target.stage, tab: 'documents' } })
  } catch (e) {
    if (generation !== linkGeneration) return
    if ([403, 404, 409].includes(e.response?.status)) linkTarget.value = null
    linkError.value = e.response?.data?.message || e.message || '引用尚未确认，请重试。'
  } finally { if (generation === linkGeneration) linkBusy.value = false }
}
const sources = computed(() => {
  const counts = new Map()
  for (const row of filtered.value) {
    const source = documents.value ? row.source_ref || '未提供来源' : format(row.source)
    counts.set(source, (counts.get(source) || 0) + 1)
  }
  return [...counts].slice(0, 6)
})
const totals = computed(() => filtered.value.reduce((result, row) => {
  for (const key of ['total', 'passed', 'failed']) result[key] += Number(row[key]) || 0
  return result
}, { total: 0, passed: 0, failed: 0 }))
</script>
<template>
  <section class="wb document-workspace" :aria-label="documents ? '文档工作区' : '报告工作区'">
    <section v-if="!documents" class="wb-panel document-banner">
      <span class="document-banner-icon"><WorkspaceIcon name="files" /></span>
      <div><h2>报告口径与执行证据</h2><p>查看实际执行结果、统计与原始明细，按来源追溯测试证据。</p></div>
      <div class="document-banner-actions"><div class="document-banner-status"><strong>{{ loading || error ? '—' : total }}</strong><span>执行报告</span></div></div>
    </section>
    <section class="wb-panel">
      <div v-if="documents" class="doc-workspace-head">
        <WorkspaceTabs id-prefix="document" label="文档助手视图" :items="documentViews" :selected="view" @select="view = $event" />
        <div class="doc-upstream">
          <a v-if="entryState === 'ready'" class="wb-button document-entry" :href="entryUrl" target="_blank" rel="noopener noreferrer"><WorkspaceIcon name="external-link" />打开文档助手原系统</a>
          <button v-else-if="entryState === 'error'" class="wb-button" @click="entryAttempt++">重试读取原系统入口</button>
          <span v-else role="status">{{ entryState === 'loading' ? '正在读取原系统入口…' : '未配置文档助手原系统地址' }}</span>
        </div>
      </div>
      <div :id="documents ? 'document-panel' : undefined" :role="documents ? 'tabpanel' : undefined" :tabindex="documents ? 0 : undefined" :aria-labelledby="documents ? 'document-tab-' + view : undefined">
        <DocumentConversation v-if="documents" v-show="view === 'conversation'" :key="project" :project="project" @open="showConversationRecord" />
        <div v-show="!documents || view === 'directory'">
          <form class="document-toolbar" @submit.prevent="submitSearch">
            <label class="document-search"><WorkspaceIcon name="search" /><input v-model="query" type="search" maxlength="200" :aria-label="documents ? '搜索文档' : '搜索报告'" :placeholder="documents ? '搜索名称、编号或模板…' : '搜索报告名称或来源…'"></label>
            <button type="submit" class="wb-button wb-primary" :disabled="loading">搜索</button>
            <button type="button" class="wb-button" :disabled="loading" @click="load"><WorkspaceIcon name="refresh-cw" />刷新</button>
            <button type="button" class="wb-button" :disabled="loading || !!error || !filtered.length" @click="exportContent(filtered, mode + '-' + project + '.json')"><WorkspaceIcon name="download" />导出本页 JSON</button>
          </form>
          <div class="doc-filters">
            <DocumentFilter v-model="category" :label="documents ? '分类' : '来源'" :all-label="documents ? '本页全部分类' : '全部来源'" :items="categories" />
            <DocumentFilter v-model="status" label="状态" :all-label="documents ? '本页全部状态' : '全部状态'" :items="statuses" />
            <template v-if="!documents">
              <label>起始日期<input type="date" v-model="reportFilters.from"></label>
              <label>截止日期<input type="date" v-model="reportFilters.to"></label>
              <label v-for="[key, text] in [['actor', '执行人编号'], ['environment', '环境编号'], ['submission', '送测单编号']]" :key="key">{{ text }}<input type="number" min="1" v-model="reportFilters[key]"></label>
              <label>保留期<select v-model="reportFilters.period"><option value="">全部</option><option value="hot">近 180 天</option><option value="archive">历史归档</option></select></label>
            </template>
          </div>
          <p class="document-filter-note">关键词搜索全部记录，{{ documents ? '分类和状态' : '状态' }}仅筛选当前页。导出与下方统计仅包含本页匹配记录。</p>
          <div class="document-table-head"><span>{{ documents ? '关联文档' : '测试报告' }}<small v-if="!loading && !error">本页 {{ filtered.length }} 条 / 共 {{ total }} 条</small></span><button v-if="query || category || status" class="wb-text" @click="resetFilters">清除筛选</button></div>
          <p v-if="loading" class="wb-empty" role="status">{{ documents ? '正在加载文档…' : '正在加载报告…' }}</p>
          <div v-else-if="error" class="wb-empty" role="alert">{{ error }} <button class="wb-text" @click="load">重试</button></div>
          <div v-else-if="!filtered.length" class="work-state" role="status"><WorkspaceIcon name="inbox" /><h3>{{ rows.length ? '本页没有匹配的记录' : query ? '没有匹配的记录' : documents ? '暂无关联文档' : '暂无测试报告' }}</h3><p>{{ (rows.length || query) ? '请调整关键词或清除筛选。' : documents ? '当前项目没有已关联的文档索引，文档业务请在原文档助手中办理。' : '完成接口、性能测试或计划汇总后，可在此查看实际报告。' }}</p></div>
          <div v-else class="wb-table-scroll" role="region" tabindex="0" :aria-label="documents ? '文档目录表' : '报告表'"><table class="wb-table document-table"><thead><tr><th scope="col">{{ documents ? '文档' : '报告' }}</th><th scope="col">{{ documents ? '分类 / 来源' : '执行来源' }}</th><template v-if="!documents"><th scope="col">总数</th><th scope="col">通过</th><th scope="col">失败</th></template><th scope="col">{{ documents ? '更新时间' : '报告时间' }}</th><th scope="col">状态</th><th scope="col">操作</th></tr></thead>
            <tbody><tr v-for="row in visible" :key="row.id"><td><div class="document-title"><span class="document-row-icon"><WorkspaceIcon name="file-text" /></span><div><button class="wb-text" @click="showDirectoryRecord(row)">{{ row.title || row.name }}</button><small>#{{ row.id }}</small></div></div></td><td><template v-if="documents">{{ row.category || '未分类' }}<small>{{ row.source_ref || '未提供来源' }}</small></template><template v-else>{{ format(row.source) }}</template></td><template v-if="!documents"><td>{{ row.total ?? '—' }}</td><td>{{ row.passed ?? '—' }}</td><td>{{ row.failed ?? '—' }}</td></template><td>{{ (row.reported_at || row.updated_at)?.slice(0, 10) || '—' }}</td><td><span class="work-badge" :data-tone="({ published: 'success', passed: 'success', failed: 'danger', pending: 'warning', draft: 'info' })[row.status]">{{ format(row.status) }}</span></td><td><button class="wb-text" @click="showDirectoryRecord(row, documents)">{{ documents ? '正文 / 版本' : '查看证据' }}</button></td></tr></tbody>
          </table></div>
          <footer v-if="!loading && !error && total" class="wb-panel-foot"><span>共 {{ total }} 条 · 第 {{ page }} / {{ pageCount }} 页 · 每页 25 条</span><div><button class="wb-button" :disabled="page === 1" @click="page--">上一页</button><button class="wb-button" :disabled="page >= pageCount" @click="page++">下一页</button></div></footer>
        </div>
      </div>
    </section>
    <p v-if="detailLoading" role="status">正在读取详情…</p><p v-if="detailError" role="alert">{{ detailError }}</p>
    <div v-if="!documents || view === 'directory'" class="document-bottom-grid">
      <section class="wb-panel"><header class="wb-panel-head"><div><h2>{{ documents ? '文档来源索引' : '执行证据来源' }}</h2><p>本页匹配记录 · 依据实际来源</p></div><WorkspaceIcon name="files" /></header><p v-if="loading" class="wb-empty">正在读取来源…</p><p v-else-if="error" class="wb-empty">来源尚未加载。</p><dl v-else-if="sources.length" class="document-source-list"><div v-for="[source, count] in sources" :key="source"><dt>{{ source }}</dt><dd>{{ count }} 条</dd></div></dl><p v-else class="wb-empty">当前范围没有来源记录。</p></section>
      <section class="wb-panel"><header class="wb-panel-head"><div><h2>{{ documents ? '模板与版本' : '本页统计' }}</h2><p>{{ documents ? '文档助手提供实际版本信息' : '本页匹配报告计数之和，可能包含重复执行' }}</p></div><WorkspaceIcon name="file-text" /></header>
        <div v-if="documents" class="document-guidance"><p>模板信息由文档助手维护，打开文档可核对来源修订。</p><p>编写、修订和审核请在原系统办理。</p></div>
        <div v-else class="document-summary"><div v-for="[key, label] in [['total', '执行总数'], ['passed', '通过'], ['failed', '失败']]" :key="key"><span>{{ label }}</span><strong>{{ loading || error ? '—' : totals[key] }}</strong></div></div>
      </section>
    </div>
    <p v-if="linkError && !detail" role="alert">{{ linkError }} <button class="wb-text" @click="readTarget">重新读取阶段</button></p>
    <ContentRecordDetail v-if="detail" :key="`${project}-${mode}-${detail.id}`" :project="project" :kind="documents ? 'knowledge' : 'reports'" :row="detail" :manage="manage" :live-source="documents" :auto-read="autoRead" :initial-revision="initialRevision" :can-link="!!linkTarget" :link-busy="linkBusy" :link-error="linkError" @link="linkRevision" @retry-context="readTarget" @close="closeDetail" />
  </section>
</template>
<style scoped>
.document-banner { display: flex; align-items: center; gap: 16px; padding: 22px 24px; background: var(--wb-soft); }
.document-filter-note { margin: 0; padding: 0 18px 14px; color: var(--wb-muted); font-size: 11px; line-height: 1.8; }
.document-banner-icon, .document-row-icon { display: grid; place-items: center; flex: none; color: var(--wb-accent); background: var(--wb-surface); border: 1px solid var(--wb-line); border-radius: 11px; width: 48px; height: 48px; }
.document-banner-icon svg { width: 23px; height: 23px; }
.document-banner h2 { font-size: 17px; margin: 0 0 8px; }.document-banner p { font-size: 12px; color: var(--wb-muted); margin: 0; line-height: 1.8; }
.document-banner-actions { margin-left: auto; display: flex; align-items: center; gap: 16px; flex-wrap: wrap; justify-content: flex-end; }
.document-banner-status { text-align: right; white-space: nowrap; display: grid; gap: 5px; color: var(--wb-muted); font-size: 11px; }.document-banner-status strong { color: var(--wb-accent); font-size: 27px; }
.document-entry { text-decoration: none; }.document-entry-note { color: var(--wb-muted); font-size: 11px; }
.document-toolbar { padding: 17px 18px; display: grid; grid-template-columns: minmax(190px, 1fr) 120px 110px auto auto auto; gap: 10px; align-items: center; }
.document-search { display: flex; align-items: center; position: relative; }.document-search svg { position: absolute; left: 10px; color: var(--wb-muted); }.document-search input { padding-left: 34px; }
.document-table-head { padding: 0 18px 14px; display: flex; justify-content: space-between; align-items: center; }.document-table-head > span { font-size: 14px; font-weight: 600; }.document-table-head small { margin-left: 9px; font-size: 11px; color: var(--wb-muted); font-weight: 400; }
.document-table th, .document-table td { padding: 15px 18px; }.document-table td:nth-child(2) { width: auto; }.document-table td:first-child { width: 27%; }.document-table td { font-size: 12px; vertical-align: middle; }.document-table td:nth-last-child(-n+3) { white-space: nowrap; }.document-table small { font-size: 10px; margin-top: 5px; overflow-wrap: anywhere; }
.document-title { display: flex; align-items: center; gap: 11px; }.document-row-icon { width: 34px; height: 38px; background: var(--el-fill-color-lighter); border-radius: 6px; }.document-title > div { min-width: 0; }
.wb-panel-foot { font-size: 11px; }.wb-panel-foot > div { display: flex; gap: 8px; }
.document-bottom-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 18px; align-items: start; }
.document-source-list { margin: 0; padding: 4px 20px; }.document-source-list > div { display: flex; justify-content: space-between; gap: 12px; border-bottom: 1px solid var(--wb-line); padding: 13px 0; font-size: 12px; }.document-source-list > div:last-child { border-bottom: 0; }.document-source-list dt { overflow-wrap: anywhere; }.document-source-list dd { margin: 0; color: var(--wb-muted); white-space: nowrap; }
.document-guidance { padding: 8px 20px 15px; font-size: 12px; color: var(--wb-muted); line-height: 1.9; }.document-summary { display: grid; grid-template-columns: repeat(3, 1fr); gap: 12px; padding: 25px 20px; }.document-summary > div { display: grid; gap: 12px; color: var(--wb-muted); font-size: 12px; }.document-summary strong { font-size: 28px; color: var(--wb-accent); }
[role=alert] { color: var(--el-color-danger); }
@media (max-width: 1050px) { .document-toolbar { grid-template-columns: 1fr 1fr auto auto; }.document-search { grid-column: 1 / -1; } }
@media (max-width: 700px) { .document-banner { padding: 18px; flex-wrap: wrap; }.document-banner > div:nth-child(2) { flex: 1; }.document-banner-actions { width: 100%; justify-content: space-between; gap: 10px; }.document-banner-status { text-align: left; display: flex; align-items: baseline; gap: 9px; }.document-bottom-grid { grid-template-columns: 1fr; }.document-toolbar { grid-template-columns: 1fr 1fr; }.wb-panel-foot { flex-wrap: wrap; } }
.doc-workspace-head { display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: var(--space-2); border-bottom: 1px solid var(--ui-hairline); }
.doc-workspace-head :deep(.workspace-tabs) { border: 0; }
.doc-upstream { padding: var(--space-2) var(--space-4); color: var(--ui-muted); font-size: var(--ui-caption); }
.document-toolbar { display: flex; flex-wrap: wrap; gap: var(--space-2); }
.document-search { flex: 1 1 16rem; }
.doc-filters { display: flex; flex-wrap: wrap; gap: var(--space-2) var(--space-5); padding: 0 var(--space-4) var(--space-3); }
.document-table td, .document-table-head > span { font-size: var(--ui-body); }
.document-table small, .document-filter-note, .document-table-head small, .wb-panel-foot { font-size: var(--ui-caption); }
.document-table :is(th, td):nth-last-child(3) { text-align: right; font-variant-numeric: tabular-nums; }
.document-table:has(th:nth-child(8)) :is(th,td):is(:nth-child(3), :nth-child(4), :nth-child(5)) { text-align: right; font-variant-numeric: tabular-nums; }
@media (max-width: 700px) { .doc-upstream { padding-top: 0; } .document-search { flex-basis: 100%; } .document-toolbar .wb-button { padding-inline: var(--space-2); } }
</style>
