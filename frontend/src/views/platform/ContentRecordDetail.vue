<script setup>
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import * as api from '@/api/platform'
import PerfProvenance from './PerfProvenance.vue'
import { format, labels } from './catalog'
import { contentTags, exportContent } from './useContentWorkspace'
const props = defineProps({ project: Number, row: Object, kind: String, manage: Boolean, liveSource: Boolean, canLink: Boolean, linkBusy: Boolean, linkError: String, autoRead: Boolean, initialRevision: Number })
const emit = defineEmits(['close', 'link', 'retry-context'])
const doc = ref(null), loading = ref(false), error = ref('')
const requestedRevision = ref()
const copyState = ref('')
const citation = computed(() => {
  if (!doc.value) return ''
  const label = doc.value.revisions.find(item => item.id === doc.value.selected)?.label || doc.value.selected
  return [doc.value.name, label, props.row.source_ref || 'TDSP #' + props.row.id, '修订 #' + doc.value.selected].join(' · ')
})
const isDocument = computed(() => props.liveSource || props.row?.source_ref?.startsWith('tdsp:'))
const executionSummary = computed(() => props.row?.summary?.workflow === 'contract' ? props.row.summary : null)
const uiRunId = computed(() => {
  const runId = props.row?.source === 'ui' ? props.row?.summary?.run_id : null
  return Number.isInteger(runId) && runId > 0 ? runId : null
})
const originalRun = computed(() => {
  const { source, summary = {} } = props.row || {}
  if (!Number.isSafeInteger(summary?.run_id) || summary.run_id < 1) return null
  const query = { project: props.project, record: summary.run_id }
  if (source === 'plan') return { path: '/project-management', query: { ...query, tab: 'plans' } }
  if (source === 'perf') return { path: '/perf-test', query: { ...query, section: 'runs' } }
  if (source !== 'api') return null
  if (summary.workflow === 'contract') return summary.submission_id ? { path: '/api-test', query: { ...query, section: 'contracts', submission: summary.submission_id } } : null
  return { path: '/api-test', query: { ...query, section: 'runs' } }
})
const evidenceFields = computed(() => {
  const s = props.row?.summary || {}, p = s.provenance || {}, env = s.environment || {}
  return [['申请版本', env.requested_sha || p.requested_sha], ['实际版本', env.actual_sha || p.actual_sha],
    ['环境', env.name || env.id || s.environment_id || p.environment_id || s.host], ['样本', s.sample || p.sample],
    ['契约提交', s.contract?.commit_sha || (p.contract_revision_id ? p.actual_sha : null)], ['用例版本', s.case?.version]]
})
const knowledgeLinks = computed(() => (executionSummary.value?.knowledge || []).flatMap(value => {
  const match = /^expert-(opinion|asset):([1-9]\d{0,15}):([1-9]\d{0,8})$/.exec(value)
  if (!match) return []
  const [, kind, id, version] = match
  return [{ value, location: { path: '/knowledge', query: { project: props.project,
    expert: kind === 'opinion' ? 'opinions' : 'assets', [kind]: id, version } } }]
}))
const structured = value => typeof value === 'object' && value !== null ? JSON.stringify(value, null, 2) : format(value)
let generation = 0
watch([() => props.row, () => props.project, () => props.initialRevision], () => {
  generation++
  doc.value = null
  error.value = copyState.value = ''
  loading.value = false
  requestedRevision.value = props.initialRevision
  if (props.autoRead && isDocument.value) read(props.initialRevision)
}, { immediate: true })
onBeforeUnmount(() => generation++)
async function read(revision) {
  const current = ++generation
  requestedRevision.value = revision
  loading.value = true
  error.value = copyState.value = ''
  doc.value = null
  try {
    const result = await (props.liveSource ? api.integrationRevision : api.documentRevision)(props.project, props.row.id, revision)
    if (current === generation) doc.value = result
  } catch (e) {
    if (current === generation) error.value = e.response?.data?.message || '正文加载失败，请重新读取。'
  } finally {
    if (current === generation) loading.value = false
  }
}
async function copyCitation() {
  const current = generation
  try {
    await navigator.clipboard.writeText(citation.value)
    if (current === generation) copyState.value = 'copied'
  } catch {
    if (current === generation) copyState.value = 'manual'
  }
}
</script>
<template>
  <el-drawer :model-value="true" :title="row.title || row.name || '记录详情'" size="min(640px, 100vw)" class="wb-dialog content-detail" @close="emit('close')">
    <div class="content-detail-meta"><span>{{ format(row.status) }}</span><span>#{{ row.id }}</span><span>{{ row.reported_at || row.updated_at || '未提供时间' }}</span></div>
    <template v-if="kind === 'knowledge'">
      <p class="wb-muted">{{ row.category || '未分类' }} · 来源：{{ row.source_ref || '项目内登记' }}</p>
      <div v-if="row.expert_name || row.client_name" class="content-detail-meta">
        <span v-if="row.expert_name">{{ labels.expert_name }}：{{ row.expert_name }}</span>
        <span v-if="row.client_name">{{ labels.client_name }}：{{ row.client_name }}</span>
      </div>
      <div class="content-tags"><span v-for="item in contentTags(row)" :key="item">{{ item }}</span></div>
      <template v-if="!isDocument || row.content"><h3>{{ isDocument ? '索引摘要' : '正文' }}</h3><p class="content-body">{{ row.content || '暂无正文。' }}</p></template>
    </template>
    <template v-else>
      <div class="content-counts"><div v-for="key in ['total', 'passed', 'failed']" :key="key"><span>{{ labels[key] }}</span><strong>{{ row[key] ?? '—' }}</strong></div></div>
      <p>来源：{{ format(row.source) }} · 耗时：{{ row.duration_ms == null ? '未提供' : `${row.duration_ms} 毫秒` }}</p>
      <PerfProvenance v-if="row.source === 'perf'" :project="project" :provenance="row.provenance" />
      <p v-if="uiRunId"><router-link :to="`/ui-auto/projects/${project}/reports/${uiRunId}/detail`">查看 UI 自动化原始报告 #{{ uiRunId }}</router-link></p>
      <p v-if="originalRun"><router-link :to="originalRun">{{ row.source === 'plan' ? '查看测试计划' : '查看原始运行' }} #{{ row.summary.run_id }}</router-link></p>
      <dl class="report-versions"><template v-for="[label, value] in evidenceFields" :key="label"><dt>{{ label }}</dt><dd>{{ value == null || value === '' ? '未记录' : structured(value) }}</dd></template></dl>
      <template v-if="executionSummary">
        <h3>送测证据</h3>
        <p><router-link :to="{ path: '/deployments', query: { project, delivery: 'app', submission: executionSummary.submission_id } }">送测单 #{{ executionSummary.submission_id }}</router-link></p>
        <p v-if="knowledgeLinks.length" class="report-links" aria-label="知识版本">
          <router-link v-for="link in knowledgeLinks" :key="link.value" :to="link.location">{{ link.value }}</router-link>
        </p>
      </template>
      <h3>执行明细与证据</h3><pre class="content-body">{{ structured(row.summary) }}</pre>
    </template>
    <section v-if="isDocument" class="content-revisions">
      <h3>文档助手版本</h3>
      <p v-if="loading" role="status">正在读取文档正文…</p>
      <button v-else-if="!doc" class="wb-button" :disabled="linkBusy" @click="read(requestedRevision)">{{ error ? '重新读取正文' : '读取文档正文' }}</button>
      <p v-if="error" role="alert">{{ error }}</p>
      <p v-if="linkError" role="alert">{{ linkError }} <button v-if="!canLink" class="wb-text" @click="emit('retry-context')">重新读取阶段</button></p>
      <template v-if="doc">
        <label class="content-field">文档修订<select aria-label="文档修订" :value="doc.selected" :disabled="loading || linkBusy" @change="read(Number($event.target.value))"><option v-for="item in doc.revisions" :key="item.id" :value="item.id">{{ item.label }}</option></select></label>
        <button v-if="canLink && doc.revisions?.some(r => r.id === doc.selected)" class="wb-button" :disabled="linkBusy" @click="emit('link', doc.selected)">{{ linkBusy ? '正在引用…' : '引用此版本并返回' }}</button>
        <div class="citation-actions"><button type="button" class="wb-button" @click="copyCitation">复制版本引用</button>
          <span v-if="copyState" role="status">{{ copyState === 'copied' ? '版本引用已复制' : '请选中下方引用文本进行复制。' }}</span>
        </div>
        <p v-if="copyState === 'manual'" class="content-body">{{ citation }}</p>
        <h4>{{ doc.name }}</h4><p v-if="!doc.fields.length" class="wb-muted">此修订没有可展示的正文字段。</p>
        <dl><template v-for="(field, index) in doc.fields" :key="index"><dt>{{ field.label }}</dt><dd><pre class="content-body">{{ structured(field.value) }}</pre></dd></template></dl>
        <p class="wb-muted">当前文档仅可读取。编辑、修订与审核请在原文档助手中办理。</p>
      </template>
    </section>
    <template #footer><button class="wb-button" @click="exportContent({ ...row, ...(doc ? { document_revision: doc } : {}) }, `${kind}-${row.id}.json`)">导出 JSON</button><button class="wb-button" @click="emit('close')">关闭</button></template>
  </el-drawer>
</template>
<style scoped>
.content-detail-meta, .content-tags { display: flex; flex-wrap: wrap; gap: 9px; color: var(--wb-muted); font-size: 12px; }
.content-tags span { padding: 4px 8px; border-radius: 5px; background: var(--wb-soft); color: var(--wb-accent); }
.content-body { font: inherit; white-space: pre-wrap; overflow-wrap: anywhere; line-height: 1.8; margin: 12px 0 22px; }
.content-counts { display: grid; grid-template-columns: repeat(3, 1fr); gap: 12px; margin: 20px 0; }
.content-counts div { background: var(--wb-soft); border-radius: 8px; padding: 16px; display: grid; gap: 9px; }
.content-counts strong { font-size: 24px; }
.report-versions { display: grid; grid-template-columns: auto minmax(0, 1fr); gap: 7px 14px; overflow-wrap: anywhere; }
.report-links { display: flex; flex-wrap: wrap; gap: 8px 14px; }
.content-revisions { border-top: 1px solid var(--wb-line); margin-top: 24px; }
.content-field { display: grid; gap: 7px; margin: 16px 0; }
.content-detail :deep(.el-drawer__footer) { display: flex; gap: 10px; justify-content: flex-end; }
dd { margin: 0; } dt { font-weight: 600; }
[role=alert] { color: var(--el-color-danger); }
.citation-actions { display: flex; align-items: center; flex-wrap: wrap; gap: var(--space-2); margin-block: var(--space-3); }
.content-revisions dl { padding: var(--space-4); border-radius: var(--ui-panel-radius); background: var(--ui-subtle); }
.content-revisions dt { color: var(--ui-muted); font-size: var(--ui-caption); }
.content-revisions dd:last-child pre { margin-bottom: 0; }
</style>
