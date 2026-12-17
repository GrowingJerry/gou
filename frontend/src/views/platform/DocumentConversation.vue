<script setup>
import { computed, nextTick, onBeforeUnmount, ref, watch } from 'vue'
import { integrationList, integrationRevision } from '@/api/platform'
import WorkspaceIcon from '@/components/WorkspaceIcon.vue'

const props = defineProps({ project: Number })
const emit = defineEmits(['open'])
const turns = ref([])
const draft = ref('')
const documentScope = ref(null)
const composer = ref(null)
const transcript = ref(null)
const busy = ref(false)
let request
let sequence = 0
const sourceName = row => row.title || row.name
const prompt = computed(() => documentScope.value ? '输入正文字段或关键词' : '输入文档名称、编号或模板关键词')

function reset() {
  request?.abort()
  request = null
  busy.value = false
  turns.value = []
  draft.value = ''
  documentScope.value = null
}
watch(() => props.project, reset)
onBeforeUnmount(reset)

function scopeTo(row) {
  documentScope.value = row
  nextTick(() => composer.value?.focus())
}

function revealLatest() {
  nextTick(() => { if (transcript.value) transcript.value.scrollTop = transcript.value.scrollHeight })
}

async function read(turn, page = 1) {
  if (busy.value || !props.project) return
  const controller = new AbortController()
  request = controller
  busy.value = turn.loading = true
  turn.error = ''
  turn.attemptedPage = page
  try {
    if (turn.row) {
      const revision = await integrationRevision(props.project, turn.row.id, turn.revisionId, controller.signal)
      if (controller.signal.aborted) return
      turn.revisionId = revision.selected
      turn.version = revision.revisions.find(item => item.id === revision.selected)?.label || String(revision.selected)
      const keyword = turn.query.toLocaleLowerCase()
      const fields = revision.fields.map(field => ({
        label: field.label || '未命名字段',
        text: typeof field.value === 'object' && field.value !== null ? JSON.stringify(field.value, null, 2) : String(field.value ?? ''),
      }))
      turn.fields = turn.kind === 'version' ? [] : fields.filter(field => (field.label + ' ' + field.text).toLocaleLowerCase().includes(keyword))
      turn.versions = revision.revisions
    } else {
      const result = await integrationList(props.project, 'tdsp', { page, q: turn.query }, controller.signal)
      if (controller.signal.aborted) return
      turn.rows = result.results
      turn.total = result.total
      turn.page = page
      turn.pageSize = result.page_size || 25
      turn.expanded = false
    }
  } catch (error) {
    if (!controller.signal.aborted) turn.error = error?.response?.data?.message || '读取失败，请检查连接后重试。'
  } finally {
    if (!controller.signal.aborted) {
      busy.value = turn.loading = false
      if (turn.id === turns.value.at(-1)?.id) revealLatest()
    }
  }
}

function send(kind = 'query') {
  if (busy.value || !props.project) return
  const query = kind === 'query' ? draft.value.trim() : ''
  if (kind === 'query' && !query) return
  const row = documentScope.value
  turns.value.push({ id: ++sequence, query, kind, row, revisionId: undefined,
    question: query || (kind === 'browse' ? '浏览项目文档' : '查看文档版本'), rows: [], fields: [],
    page: 1, total: 0, pageSize: 25, expanded: false, loading: false, error: '' })
  if (kind === 'query') draft.value = ''
  read(turns.value.at(-1))
  revealLatest()
}
</script>

<template>
  <section class="doc-chat" aria-label="文档检索对话">
    <div ref="transcript" class="chat-history" tabindex="0" aria-label="检索记录">
      <div v-if="!turns.length" class="chat-intro">
        <span class="chat-symbol"><WorkspaceIcon name="files" /></span>
        <h3>查找项目文档</h3><p>支持文档名称、编号、分类和模板关键词。</p>
        <button type="button" class="wb-button" @click="send('browse')"><WorkspaceIcon name="folder-open" />浏览项目文档</button>
      </div>
      <article v-for="turn in turns" :key="turn.id" class="chat-turn">
        <p class="chat-question"><span class="speaker">你</span>{{ turn.question }}</p>
        <div class="chat-answer">
          <strong class="speaker">{{ turn.row ? sourceName(turn.row) : '项目文档索引' }}</strong>
          <p v-if="turn.loading" role="status">正在读取{{ turn.row ? '来源修订' : '文档索引' }}…</p>
          <div v-else-if="turn.error" role="alert"><p>{{ turn.error }}</p><button class="wb-button" :disabled="busy" @click="read(turn, turn.attemptedPage)">重新读取</button></div>
          <template v-else-if="turn.row">
            <p v-if="turn.kind === 'version'">来源修订 {{ turn.version }} · 共 {{ turn.versions?.length || 0 }} 个版本</p>
            <p v-else>{{ turn.fields.length ? '匹配字段 ' + turn.fields.length + ' 项' : '该修订没有匹配的字段，可更换关键词或打开正文。' }} · {{ turn.version }}</p>
            <ul v-if="turn.kind === 'version'" class="chat-versions"><li v-for="version in turn.versions" :key="version.id">{{ version.label }}</li></ul>
            <dl v-else-if="turn.fields.length"><template v-for="(field, i) in turn.fields" :key="i"><dt>{{ field.label }}</dt><dd>{{ field.text || '未填写' }}</dd></template></dl>
            <button class="wb-text" @click="emit('open', turn.row, turn.revisionId)">打开引用版本 <WorkspaceIcon name="arrow-right" /></button>
          </template>
          <template v-else>
            <p>{{ turn.total ? '找到 ' + turn.total + ' 份文档。' : '没有找到匹配文档，可尝试更短的名称或文档编号。' }}</p>
            <ul v-if="turn.rows.length" class="chat-results">
              <li v-for="row in (turn.expanded ? turn.rows : turn.rows.slice(0, 4))" :key="row.id">
                <div><button class="wb-text" @click="emit('open', row)">{{ sourceName(row) }}</button><small>{{ row.category || '未分类' }} · {{ row.source_ref }}</small></div>
                <button class="wb-button" :aria-label="'在文档中查找 · ' + sourceName(row)" :disabled="busy" @click="scopeTo(row)">在此文档中查找</button>
              </li>
            </ul>
            <div v-if="turn.rows.length > 4 || turn.page > 1 || turn.total > turn.pageSize" class="chat-pages">
              <button v-if="turn.rows.length > 4" class="wb-text" :aria-expanded="turn.expanded" @click="turn.expanded = !turn.expanded">{{ turn.expanded ? '收起本页' : '展开本页 ' + turn.rows.length + ' 份文档' }}</button>
              <button v-if="turn.page > 1" class="wb-button" :disabled="busy" @click="read(turn, turn.page - 1)">上一页</button>
              <button v-if="turn.page * turn.pageSize < turn.total" class="wb-button" :disabled="busy" @click="read(turn, turn.page + 1)">下一页</button>
            </div>
          </template>
        </div>
      </article>
    </div>
    <span class="sr-message" role="status">{{ busy ? '正在检索' : turns.length ? '检索结束，请查看检索记录。' : '' }}</span>
    <form class="chat-composer" @submit.prevent="send()">
      <div class="chat-scope"><label for="document-query">{{ documentScope ? '在《' + sourceName(documentScope) + '》中查找' : '检索当前项目' }}</label>
        <template v-if="documentScope"><button type="button" class="wb-text" :disabled="busy" @click="send('version')">查看版本</button>
          <button type="button" class="wb-text" :disabled="busy" @click="scopeTo(null)">返回项目检索</button></template>
      </div>
      <div class="chat-entry"><input id="document-query" ref="composer" v-model="draft" type="text" maxlength="200" :placeholder="prompt" />
        <button type="submit" class="wb-button wb-primary" :disabled="busy || !draft.trim()"><WorkspaceIcon name="send" />检索</button></div>
    </form>
  </section>
</template>

<style scoped>
.doc-chat { min-width: 0; }
.chat-history { min-height: 160px; max-height: clamp(12rem, calc(100dvh - 25rem), 36rem); overflow-y: auto; overscroll-behavior: contain; padding: var(--space-4); }
.chat-intro { display: grid; justify-items: start; gap: var(--space-2); max-width: 38rem; margin-inline: auto; padding: var(--space-4); }
.chat-intro h3, .chat-intro p, .chat-answer p { margin: 0; }
.chat-intro p, .chat-results small, .speaker { color: var(--ui-muted); }
.chat-intro .wb-button { margin-top: var(--space-2); }
.chat-symbol { display: grid; place-items: center; width: 38px; height: 38px; border-radius: var(--ui-panel-radius); background: var(--ui-tint); color: var(--ui-primary); }
.chat-symbol svg { width: 21px; height: 21px; }
.chat-turn { display: grid; gap: var(--space-3); max-width: 48rem; margin: 0 auto var(--space-5); }
.chat-question, .chat-answer { display: grid; gap: var(--space-2); overflow-wrap: anywhere; }
.chat-question { justify-self: end; max-width: 85%; padding: var(--space-2) var(--space-4); margin: 0; border-radius: var(--ui-panel-radius); background: var(--ui-tint); }
.speaker, .chat-results small { display: block; font-size: var(--ui-caption); }
.chat-answer { justify-items: start; padding-inline-start: var(--space-3); border-inline-start: 2px solid var(--ui-line); }
.chat-results { width: 100%; list-style: none; padding: 0; margin: 0; }
.chat-results li { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: var(--space-2); padding-block: var(--space-2); border-bottom: 1px solid var(--ui-hairline); }
.chat-results li > div { flex: 1 1 14rem; }
.chat-versions, .chat-pages, .chat-scope, .chat-entry { display: flex; flex-wrap: wrap; align-items: center; gap: var(--space-2); }
.chat-versions, .chat-answer dl { padding: 0; margin: 0; }
.chat-versions { list-style: none; }
.chat-versions li { background: var(--ui-subtle); padding: var(--space-1) var(--space-2); border-radius: var(--ui-input-radius); }
.chat-answer dt { font-weight: 600; }
.chat-answer dd { margin: var(--space-1) 0 var(--space-2); white-space: pre-wrap; }
.chat-composer { display: grid; gap: var(--space-2); border-top: 1px solid var(--ui-hairline); padding: var(--space-4); }
.chat-scope label { margin-inline-end: auto; font-weight: 600; overflow-wrap: anywhere; }
.chat-entry { display: grid; grid-template-columns: minmax(0, 1fr) auto; }
@media (max-width: 680px) {
  .chat-history { max-height: clamp(10rem, calc(100dvh - 24rem), 28rem); padding: var(--space-3); }
  .chat-composer { padding: var(--space-3); }
}
.sr-message { position: absolute; height: 1px; width: 1px; overflow: hidden; clip-path: inset(50%); }
</style>
