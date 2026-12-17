<script setup>
import { computed, reactive, watch } from 'vue'
import { getReviewEligibility, listSources } from '@/api/expert'
import { candidateNames, eligibilityMessage, sources, sourceVersion } from './ExpertLabels'
import { useExpertLoad } from './ExpertLoad'

const props = defineProps({ project: Number, opinion: Object, material: Object, initialKind: String, busy: Boolean, readOnly: Boolean, refresh: Number })
const emit = defineEmits(['save', 'cancel'])
const fields = {
  title: ['意见标题', 200], expert_role: ['专家角色', 100], requirement: ['关联需求', 200],
  product: ['适用产品', 100], version_scope: ['适用版本', 100], module: ['业务模块', 100],
}
const existing = props.opinion
const source = props.material || existing?.source
const frozen = computed(() => props.material)
const boundSource = computed(() => frozen.value || props.opinion?.current_source)
const initialQuote = frozen.value?.original_text || ''
const form = reactive({
  ...Object.fromEntries(Object.keys(fields).map(key => [key, existing?.[key] || ''])),
  title: existing?.title || frozen.value?.title || '',
  original_text: existing?.original_text || (initialQuote.length <= 10000 ? initialQuote : ''),
  visibility: existing?.visibility || frozen.value?.visibility || 'project', change_note: '',
  kind: source?.kind || props.initialKind || 'meeting', source_id: source?.id || '', section: source?.section || '',
  meeting_version: source?.kind === 'meeting' ? source.version || '' : '',
})
watch(() => props.opinion, (next, previous) => {
  if (!next || !previous) return
  for (const key of [...Object.keys(fields), 'original_text', 'visibility']) {
    if (form[key] === previous[key]) form[key] = next[key]
  }
  if (form.section === previous.source.section) form.section = next.source.section
  if (form.source_id === previous.source.id) form.source_id = next.source.id
  if (form.meeting_version === previous.source.version) form.meeting_version = next.source.version
})
const { data, loading, error, reload } = useExpertLoad(
  () => boundSource.value || form.kind === 'meeting' ? null : [props.project, props.refresh],
  (project, _, signal) => listSources(project, signal), '无法读取可见来源',
)
const choices = computed(() => (data.value?.results || []).filter(item => item.kind === form.kind))
const selected = computed(() => boundSource.value || choices.value.find(item => item.id === form.source_id))
const restricted = computed(() => props.opinion?.visibility === 'restricted' || selected.value?.visibility === 'restricted')
const sourceId = computed(() => boundSource.value?.id || form.source_id.trim())
const originId = computed(() => frozen.value?.origin_opinion || props.opinion?.current_source?.opinion)
const version = computed(() => boundSource.value?.version ?? (form.kind === 'meeting' ? form.meeting_version.trim() : selected.value?.version))
const sourceChanged = computed(() => props.opinion && selected.value && selected.value.version !== props.opinion.source.version)
const preflightParams = computed(() => ({
  source_kind: form.kind, source_id: sourceId.value, visibility: restricted.value ? 'restricted' : form.visibility,
  ...(version.value ? { source_version: version.value } : {}),
  ...(existing ? { opinion: existing.id } : {}),
  ...(originId.value ? { origin_opinion: originId.value } : {}),
}))
const eligibility = useExpertLoad(
  () => !props.readOnly && (form.kind === 'meeting' || selected.value) && [props.project, preflightParams.value, props.refresh],
  (project, params, _, signal) => getReviewEligibility(project, params, signal), '无法核验独立评审资格',
)
const { data: assessment, loading: checking, error: checkError, reload: recheck } = eligibility
const allowed = computed(() => !props.readOnly && !checking.value && !checkError.value && assessment.value?.candidates?.length > 0)

function submit() {
  if (props.busy || !allowed.value || (form.kind !== 'meeting' && !selected.value)) return
  emit('save', {
    ...Object.fromEntries(Object.keys(fields).map(key => [key, form[key].trim()])),
    original_text: form.original_text, visibility: restricted.value ? 'restricted' : form.visibility,
    source: {
      kind: form.kind, id: sourceId.value, section: form.section.trim(), version: version.value || '',
      ...(originId.value ? { opinion: originId.value } : {}),
    },
    ...(existing ? { revision: props.opinion.revision, change_note: form.change_note.trim() } : {}),
  })
}
</script>

<template>
  <form class="wb-panel expert-form" aria-label="专家意见表单" @submit.prevent="submit">
    <h3>{{ existing ? '填写意见新修订' : '发起独立评审' }}</h3>
    <p v-if="boundSource" class="wb-muted">来源资料 · {{ sources[boundSource.kind] }} · {{ boundSource.title || boundSource.id }}<template v-if="boundSource.version"> · 版本 <code :title="boundSource.version">{{ boundSource.version_label || sourceVersion(boundSource.version) }}</code></template></p>
    <div class="expert-fields">
      <label v-for="([label, length], key) in fields" :key="key">
        {{ label }}<input v-model="form[key]" :aria-label="label" :maxlength="length" :required="key !== 'module'">
      </label>
      <label v-if="!boundSource">来源类型<select v-model="form.kind" aria-label="来源类型" :disabled="!!source && source.kind !== 'meeting'" @change="form.source_id = ''; form.meeting_version = ''">
        <option v-for="(label, key) in sources" :key="key" :value="key">{{ label }}</option>
      </select></label>
      <template v-if="!boundSource && form.kind === 'meeting'">
        <label>会议名称<input v-model="form.source_id" aria-label="会议名称" required maxlength="200"></label>
        <label>会议日期或版本<input v-model="form.meeting_version" aria-label="会议日期或版本" required maxlength="64"></label>
      </template>
      <label v-else-if="!boundSource">来源文档<select v-model="form.source_id" aria-label="来源文档" required :disabled="!!source && source.kind !== 'meeting' || loading || !!error">
        <option value="">{{ loading ? '读取来源中…' : '选择有权限的来源文档' }}</option>
        <option v-for="item in choices" :key="item.id" :value="item.id">{{ item.title }}{{ item.visibility === 'restricted' ? ' · 受限' : '' }}</option>
      </select></label>
      <label>会议议题 / 文档章节<input v-model="form.section" aria-label="会议议题 / 文档章节" required maxlength="200"></label>
      <label>可见范围<select aria-label="可见范围" :value="restricted ? 'restricted' : form.visibility" :disabled="restricted" @change="form.visibility = $event.target.value">
        <option value="project">当前项目</option><option value="restricted">受限来源 / 指定办理角色</option>
      </select></label>
    </div>
    <p v-if="error" role="alert">{{ error }} <button class="wb-text" type="button" @click="reload">重试</button></p>
    <p v-if="restricted" class="wb-muted">此意见须沿用受限范围。来源文档的阅读权限仍然适用。</p>
    <p v-if="sourceChanged" class="wb-callout">来源已有新版本。请核实本次意见与所填章节后再保存。</p>
    <p v-if="checking" class="wb-muted" role="status">正在核验可办理的测试主管…</p>
    <p v-else-if="checkError" role="alert">{{ checkError }} <button type="button" class="wb-text" @click="recheck">重试资格核验</button></p>
    <p v-else-if="assessment" class="wb-callout" role="status">
      <template v-if="allowed">可独立评审的测试主管 · {{ candidateNames(assessment) }}</template>
      <template v-else>{{ eligibilityMessage(assessment) }} <button type="button" class="wb-text" @click="recheck">重新核验</button></template>
    </p>
    <p v-if="!boundSource && version" class="wb-muted">本次来源版本 · <code :title="version">{{ sourceVersion(version) }}</code></p>
    <details v-if="frozen?.original_text && (initialQuote.length > 10000 || frozen.original_text !== initialQuote)" :open="frozen.original_text !== initialQuote"><summary>查看资料原文并摘录本条意见</summary><p>{{ frozen.original_text }}</p></details>
    <details v-if="existing && opinion.revision !== existing.revision" open><summary>当前意见 v{{ opinion.revision }} · {{ opinion.title }}</summary><p>{{ opinion.original_text }}</p><p>{{ opinion.change_note }}</p></details>
    <label>专家原话<textarea v-model="form.original_text" aria-label="专家原话" rows="4" required maxlength="10000"></textarea></label>
    <label v-if="existing">修订说明<textarea v-model="form.change_note" rows="2" required maxlength="2000"></textarea></label>
    <div class="expert-actions">
      <button type="submit" class="wb-button wb-primary" :disabled="busy || !allowed">保存意见版本</button>
      <button type="button" class="wb-button" :disabled="busy" @click="emit('cancel')">取消</button>
    </div>
  </form>
</template>
