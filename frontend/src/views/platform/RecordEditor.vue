<script setup>
import { onMounted, reactive, ref } from 'vue'
import { optionsAll } from '@/api/platform'
import { assignmentOptions, assignmentConsent } from '@/utils/confirmImpact'
import { getProjectMembers } from '@/api/project'
import { labels, fields, jsonDefaults, choices, format } from './catalog'
import { knowledgeTagsText, parseKnowledgeTags, validateRecord } from './record-validation'
const props = defineProps({ project: Number, kind: String, row: Object, busy: Boolean, initialCategory: String, serverError: String, allowOwner: Boolean })
const emit = defineEmits(['save', 'close'])
const dialogOpen = ref(true), formElement = ref(null)
function focusTitle() {
  if (props.kind === 'knowledge') formElement.value?.$el?.querySelector('input')?.focus()
}
function beforeClose(done) { if (!props.busy) done() }

const form = reactive({}),
  error = ref(''), fieldErrors = ref({})
const options = (k) => choices[`${props.kind}.${k}`] || choices[k]
const nums = {
  users: 1,
  duration_seconds: 2,
  ramp_up_seconds: 0,
  expected_status: 200,
}
const relation = { plans: ['case_ids', 'cases'], requests: ['collection_id', 'collections'] }[props.kind]
const choicesInProject = ref([]), fetchingChoices = ref(false), choicesError = ref(false)
const owners = ref([]), owner = ref('')
const ownerEnabled = props.allowOwner && props.kind === 'todos'
async function loadOwners() {
  if (!ownerEnabled) return
  try {
    const { data } = await getProjectMembers(props.project)
    owners.value = assignmentOptions(data)
  } catch {
    owners.value = []
  }
}
async function loadChoices() {
  if (!relation) return
  fetchingChoices.value = true
  choicesError.value = false
  try {
    choicesInProject.value = await optionsAll(props.project, relation[1])
  } catch {
    choicesError.value = true
  } finally {
    fetchingChoices.value = false
  }
}
onMounted(() => {
  loadChoices()
  loadOwners()
  if (ownerEnabled && props.row?.owner_id) owner.value = props.row.owner_id
})
for (const k of fields[props.kind]) {
  if (props.kind === 'knowledge' && k === 'tags') {
    form[k] = knowledgeTagsText(props.row?.tags)
    continue
  }
  const raw =
    props.row?.[k] ??
    jsonDefaults[k] ??
    options(k)?.[0] ??
    nums[k] ??
    { enabled: true, version: 'v1.0', category: props.initialCategory || '测试实践', path: '/' }[k] ??
    ''
  form[k] = k in jsonDefaults && k !== relation?.[0] ? JSON.stringify(raw, null, 2) : raw
}
async function submit() {
  if (props.busy) return
  error.value = ''
  fieldErrors.value = {}
  const data = { ...form }
  for (const k of Object.keys(data)) {
    if (props.kind === 'knowledge' && k === 'tags') {
      data[k] = parseKnowledgeTags(data[k])
    } else if (k in jsonDefaults && k !== relation?.[0]) {
      try {
        data[k] = JSON.parse(data[k])
      } catch {
        error.value = `请检查「${labels[k]}」的 JSON 格式`
        return
      }
    }
    if (k.endsWith('_at')) data[k] = data[k] || null
  }
  if (!(data.name || data.title || '').trim()) {
    error.value = '请填写名称或标题'
    return
  }
  if (props.kind === 'requests' && !data.collection_id) {
    error.value = '请选择当前项目的请求集合'
    return
  }
  fieldErrors.value = validateRecord(props.kind, data)
  if (Object.keys(fieldErrors.value).length) {
    error.value = '请检查标记的字段，输入已保留'
    return
  }
  for (const key of ['name', 'title']) if (typeof data[key] === 'string') data[key] = data[key].trim()
  if (ownerEnabled && owner.value) {
    data.owner_id = owner.value
    const consent = await assignmentConsent(owners.value.find(person => person.id === owner.value))
    if (!consent) return
    Object.assign(data, consent)
  }
  emit('save', data)
}
</script>
<template>
  <el-dialog
    v-model="dialogOpen"
    :class="{ 'knowledge-dialog': kind === 'knowledge' }"
    :align-center="kind === 'knowledge'"
    destroy-on-close
    :title="(row ? '编辑' : '新建') + labels[kind]"
    width="min(560px, 92vw)"
    append-to-body
    :close-on-click-modal="kind === 'knowledge' && !busy"
    :close-on-press-escape="!busy" :show-close="!busy" :before-close="beforeClose"
    @opened="focusTitle"
    @closed="emit('close')"
    ><el-form ref="formElement" :class="{ 'knowledge-form': kind === 'knowledge' }" :disabled="kind === 'knowledge' && busy" label-position="top" @submit.prevent="submit"
      ><el-form-item v-if="ownerEnabled" label="负责人（留空默认本人）"
        ><el-select v-model="owner" clearable placeholder="默认本人"
          ><el-option
            v-for="person in owners"
            :key="person.id"
            :value="person.id"
            :label="`${person.username}${person.external ? '（项目外）' : person.role === 'supervisor' ? '（主管）' : ''}`" /></el-select></el-form-item
      ><el-form-item v-for="k in fields[kind]" :key="k" :class="`field-${k}`" :label="labels[k]" :error="fieldErrors[k]"
        ><template v-if="k === relation?.[0]">
          <el-select v-model="form[k]" :multiple="k === 'case_ids'" filterable
            :loading="fetchingChoices" :aria-label="labels[k]" placeholder="请选择"
            :no-data-text="k === 'case_ids' ? '当前项目还没有用例' : '请先在当前项目创建请求集合'">
            <el-option v-for="item in choicesInProject" :key="item.id" :value="item.id"
              :label="`${item.name} (#${item.id})`" />
          </el-select>
          <el-button v-if="choicesError" link @click="loadChoices">加载失败，重试</el-button>
        </template><el-select v-else-if="options(k)" v-model="form[k]"
          ><el-option
            v-for="v in options(k)"
            :key="v"
            :value="v"
            :label="format(v)" /></el-select
        ><el-switch
          v-else-if="k === 'enabled'"
          v-model="form[k]" /><el-input-number
          v-else-if="k in nums"
          v-model="form[k]"
          :min="k === 'ramp_up_seconds' ? 0 : k === 'expected_status' ? 100 : 1"
          :max="{ users: 4, duration_seconds: 10, ramp_up_seconds: 5, expected_status: 599 }[k]" /><el-date-picker
          v-else-if="k.endsWith('_at')"
          v-model="form[k]"
          type="datetime"
          value-format="YYYY-MM-DDTHH:mm:ssZ" /><el-input
          v-else-if="kind === 'knowledge' && k === 'tags'"
          v-model="form[k]" type="textarea" :rows="2" placeholder="可留空；多个标签用逗号、顿号或换行分隔" /><el-input
          v-else
          v-model="form[k]"
          :maxlength="['expert_name', 'client_name'].includes(k) ? 200 : undefined"
          :type="
            k in jsonDefaults ||
            ['content', 'description', 'expected'].includes(k)
              ? 'textarea'
              : 'text'
          "
          :rows="k === 'content' ? 7 : 3" /></el-form-item
    ></el-form>
    <div v-if="error || serverError" role="alert" class="record-error">{{ error || serverError }}</div>
    <template #footer
      ><el-button :disabled="busy" @click="dialogOpen = false">取消</el-button
      ><el-button type="primary" :loading="busy" :disabled="fetchingChoices || choicesError" @click="submit"
        >保存</el-button
      ></template
    ></el-dialog
  >
</template>
