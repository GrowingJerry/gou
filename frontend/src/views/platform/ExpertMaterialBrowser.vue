<script setup>
import { computed } from 'vue'
import { Document, Plus, Refresh } from '@element-plus/icons-vue'
import { candidateNames, dateLabel, decisions, eligibilityMessage, materialStatuses, sources, sourceVersion } from './ExpertLabels'

const props = defineProps({
  data: Object, material: Object, selectedOpinion: Number, loading: Boolean, error: String, busy: Boolean,
  canWrite: Boolean, manager: Boolean, articleEditable: Boolean, readOnly: Boolean,
})
const query = defineModel('query', { type: String })
const status = defineModel('status', { type: String })
const emit = defineEmits(['choose', 'select', 'open-opinion', 'create', 'conflict', 'page', 'refresh', 'view-article', 'edit-article', 'delete-article', 'export-articles'])
const filtered = computed(() => !!query.value || status.value !== 'all')
const pages = computed(() => props.data ? Math.ceil(props.data.total / props.data.page_size) : 0)
const editableArticle = computed(() => props.articleEditable && !props.readOnly && props.material?.article_id &&
  props.material.can_edit_article !== false && !props.material.source_ref)
const allowed = computed(() => props.canWrite && props.material?.review_eligibility?.candidates?.length > 0)
function progress(row) {
  if (row.pending_count === 1) {
    const pending = row.opinions.find(opinion => !opinion.decision)
    const names = candidateNames(pending?.review_eligibility)
    return names ? `待 ${names} 评审` : pending?.review_eligibility?.reason || '等待合资格主管'
  }
  return row.pending_count > 1 ? `${row.pending_count} 条待评意见` : `${row.opinions.length} 条意见`
}
function clear() {
  query.value = ''
  status.value = 'all'
}
</script>

<template>
  <div class="wb-panel expert-material-filters">
    <label>搜索资料<input v-model.trim="query" type="search" aria-label="搜索资料" placeholder="搜索资料标题、原文或意见" :disabled="busy"></label>
    <label>办理状态<select v-model="status" aria-label="筛选资料状态" :disabled="busy">
      <option value="all">全部状态</option>
      <option v-for="(label, key) in materialStatuses" :key="key" :value="key">{{ label }}</option>
    </select></label>
    <button v-if="canWrite || articleEditable && !readOnly" class="wb-button wb-primary" type="button" :disabled="busy" @click="emit('choose')"><Plus />新增来源</button>
    <button class="wb-button" type="button" :disabled="busy || loading" @click="emit('refresh')"><Refresh />刷新</button>
  </div>
  <section class="wb-panel expert-material-list" aria-label="来源资料列表">
    <p v-if="loading" role="status">正在读取来源资料…</p>
    <p v-else-if="error" role="alert">{{ error }} <button class="wb-text" type="button" @click="emit('refresh')">重试</button></p>
    <template v-else-if="data">
      <header class="expert-material-count" aria-live="polite">
        <span><strong>{{ data.source_count }} 份来源资料</strong> · {{ data.pending_count }} 条待评意见<template v-if="filtered"> · {{ data.total }} 份匹配资料</template></span>
        <button v-if="filtered" type="button" class="wb-text" :disabled="busy" @click="clear">清除筛选</button>
      </header>
      <ul v-if="data.results.length" class="expert-material-rows">
        <li v-for="row in data.results" :key="row.key">
          <button class="expert-material-row" type="button" :aria-pressed="row.key === material?.key" :disabled="busy" @click="emit('select', row)">
            <span class="expert-row-title"><Document /><span><strong>{{ row.title }}</strong><small>{{ sources[row.kind] }} · {{ row.visibility === 'restricted' ? '受限来源' : '项目可见' }}</small></span></span>
            <span class="expert-badge" :data-status="row.status">{{ materialStatuses[row.status] }}</span>
            <small class="expert-progress">{{ progress(row) }}</small>
          </button>
        </li>
      </ul>
      <div v-else class="wb-empty"><h3>{{ filtered ? '没有匹配的资料' : '尚无可见来源资料' }}</h3>
        <p>{{ filtered ? '调整关键词或办理状态后重试。' : '登记知识文章，或从会议和项目文档提取第一条意见。' }}</p>
      </div>
      <footer class="expert-list-actions">
        <button v-if="manager" type="button" class="wb-text" :disabled="busy" @click="emit('conflict')">合并为冲突组</button>
        <button v-if="data.source_count" type="button" class="wb-text" :disabled="busy" @click="emit('export-articles')">导出本分类文章</button>
        <template v-if="pages > 1">
          <span>第 {{ data.page }} / {{ pages }} 页</span>
          <button type="button" class="wb-text" :disabled="busy || data.page === 1" @click="emit('page', data.page - 1)">上一页</button>
          <button type="button" class="wb-text" :disabled="busy || data.page >= pages" @click="emit('page', data.page + 1)">下一页</button>
        </template>
      </footer>
    </template>
  </section>
  <article v-if="material" class="wb-panel expert-material-detail" aria-label="来源资料详情">
    <header><div><small>{{ sources[material.kind] }}</small><h3>{{ material.title }}</h3></div>
      <span class="expert-badge">{{ material.visibility === 'restricted' ? '受限来源' : '项目内可见' }}</span>
    </header>
    <div class="expert-source-columns">
      <section>
        <h4>{{ material.original_text_kind === 'opinion_excerpt' ? '已登记意见中的原文摘录' : material.kind === 'pm_document' ? '文档依据' : '来源原文' }}</h4>
        <blockquote v-if="material.original_text">{{ material.original_text }}</blockquote>
        <p v-else class="wb-muted">{{ material.kind === 'pm_document' ? '请从项目阶段关联的文档修订中摘录本条意见的原文。' : '请在来源详情中核对原文。' }}</p>
        <dl class="expert-source-facts">
          <template v-if="material.version"><dt>来源版本</dt><dd><code :title="material.version">{{ material.version_label || sourceVersion(material.version) }}</code></dd></template>
          <template v-if="material.source_updated_at"><dt>来源更新时间</dt><dd>{{ dateLabel(material.source_updated_at) }}</dd></template>
          <template v-if="material.section"><dt>章节或议题</dt><dd>{{ material.section }}</dd></template>
          <template v-if="material.expert_name"><dt>专家姓名</dt><dd>{{ material.expert_name }}</dd></template>
          <template v-if="material.client_name"><dt>甲方名称</dt><dd>{{ material.client_name }}</dd></template>
        </dl>
        <div v-if="material.article_id" class="expert-actions">
          <button type="button" class="wb-text" :disabled="busy" @click="emit('view-article', material.article_id)">查看文章详情</button>
          <template v-if="editableArticle">
            <button type="button" class="wb-text" :disabled="busy" @click="emit('edit-article', material.article_id)">编辑文章</button>
            <button type="button" class="wb-text" :disabled="busy" @click="emit('delete-article', material.article_id)">删除文章</button>
          </template>
        </div>
      </section>
      <section>
        <h4>{{ material.opinions.length ? '源自这份资料的意见' : '这份资料尚未发起评审' }}</h4>
        <ul v-if="material.opinions.length" class="expert-source-opinions">
          <li v-for="row in material.opinions" :key="row.id">
            <button type="button" class="wb-text" :aria-current="row.id === selectedOpinion || undefined" :disabled="busy" @click="emit('open-opinion', row.id)">{{ row.title }}</button>
            <small>{{ decisions[row.decision] || '待独立评审' }} · v{{ row.revision }}</small>
          </li>
        </ul>
        <p v-if="allowed" class="wb-muted">可办理新意见的测试主管 · {{ candidateNames(material.review_eligibility) }}</p>
        <p v-else-if="!readOnly" class="wb-callout">{{ material.review_eligibility?.reason || (canWrite ? eligibilityMessage(material.review_eligibility) : '当前账号在本项目仅可查看资料。') }}</p>
        <button type="button" class="wb-button" :class="{ 'wb-primary': !material.opinions.length }" :disabled="busy || !allowed" @click="emit('create', material)">
          {{ material.opinions.length ? '另提一条意见' : '从此资料发起评审' }}
        </button>
      </section>
    </div>
  </article>
</template>

<style scoped>
.expert-material-filters { display: flex; flex-wrap: wrap; gap: 10px; padding: 14px 16px; align-items: end; }
.expert-material-filters label:first-child { flex: 1 1 220px; }
.expert-material-count, .expert-list-actions, .expert-material-detail > header { display: flex; align-items: center; flex-wrap: wrap; gap: 12px; }
.expert-material-count { justify-content: space-between; padding: 14px 16px; }
.expert-material-list > p, .expert-material-list > .wb-empty { padding: 0 16px; }
.expert-material-rows, .expert-source-opinions { list-style: none; margin: 0; padding: 0; }
.expert-material-row { display: grid; grid-template-columns: minmax(0, 1.5fr) auto minmax(100px, 1fr); align-items: center; gap: 14px; text-align: left; border: 0; border-top: 1px solid var(--wb-line); background: transparent; padding: 13px 16px; width: 100%; color: inherit; font: inherit; cursor: pointer; overflow-wrap: anywhere; }
.expert-material-row[aria-pressed=true] { background: var(--wb-soft); box-shadow: inset 3px 0 var(--wb-accent); }
.expert-row-title { display: flex; align-items: center; gap: 10px; }
.expert-row-title > span { display: grid; gap: 4px; }
.expert-material-row small, .expert-material-detail small, .expert-source-facts dt, .expert-list-actions > span { color: var(--wb-muted); }
.expert-progress { text-align: right; }
.expert-badge { border-radius: 5px; width: fit-content; padding: 3px 7px; background: var(--el-fill-color-light); font-size: 12px; }
.expert-badge[data-status=pending] { color: var(--el-color-warning-dark-2); background: var(--el-color-warning-light-9); }
.expert-list-actions { padding: 10px 16px; font-size: 12px; }
.expert-list-actions:empty { display: none; }
.expert-list-actions > span { margin-inline-start: auto; }
.expert-material-detail { padding: 18px; overflow-wrap: anywhere; }
.expert-material-detail > header { justify-content: space-between; padding-bottom: 12px; border-bottom: 1px solid var(--wb-line); }
.expert-material-detail h3 { margin: 4px 0 0; }
.expert-source-columns { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 24px; }
.expert-source-columns blockquote { padding: 10px 12px; margin: 0; border-inline-start: 3px solid var(--wb-accent); background: var(--wb-soft); white-space: pre-wrap; max-height: 16em; overflow: auto; }
.expert-source-facts { display: grid; grid-template-columns: auto 1fr; gap: 4px 12px; font-size: 12px; }
.expert-source-facts dd { margin: 0; }
.expert-source-opinions li { display: flex; justify-content: space-between; gap: 10px; align-items: baseline; padding: 6px 0; }
.expert-source-opinions small { flex: none; }
.expert-source-opinions [aria-current=true] { font-weight: 650; text-decoration: underline; }
.expert-source-columns .wb-callout { margin: 9px 0; }
@media (max-width: 800px) {
  .expert-source-columns { grid-template-columns: minmax(0, 1fr); gap: 0; }
  .expert-material-row { grid-template-columns: minmax(0, 1fr) auto; gap: 5px 10px; }
  .expert-progress { grid-column: 1 / -1; text-align: left; }
}
</style>
