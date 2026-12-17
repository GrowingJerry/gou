<script setup>
import { computed, reactive, watch } from 'vue'
import { listTargets } from '@/api/expert'
import { categories, categoryFields } from './ExpertLabels'
import { useExpertLoad } from './ExpertLoad'

const props = defineProps({ project: Number, asset: Object, origin: Object, busy: Boolean, readOnly: Boolean, checklistOnly: Boolean, refresh: Number })
const emit = defineEmits(['save', 'cancel'])
const initial = props.asset
const form = reactive({
  category: initial?.category || (props.checklistOnly ? 'checklist' : 'defect'), title: initial?.title || '', summary: initial?.summary || '',
  module: initial?.module || '', product: initial?.product || '', version_scope: initial?.version_scope || '',
  visibility: initial?.visibility || 'project', details: { ...initial?.details }, recipeId: initial?.target?.id || '', confirmPublic: false,
})
watch(() => props.asset, (next, previous) => {
  if (!next || !previous) return
  for (const key of ['title', 'summary', 'module', 'product', 'version_scope', 'visibility']) {
    if (form[key] === previous[key]) form[key] = next[key]
  }
  for (const key of Object.keys(categoryFields[form.category])) {
    if (form.details[key] === previous.details?.[key]) form.details[key] = next.details?.[key]
  }
  if (form.recipeId === previous.target?.id) form.recipeId = next.target?.id || ''
  form.confirmPublic = false
})
const localOnly = computed(() => ['risk', 'checklist'].includes(form.category))
const isPublic = computed(() => !localOnly.value && form.visibility === 'public')
const { data, loading, error, reload } = useExpertLoad(
  () => form.category === 'recipe' ? [props.project, props.refresh] : null,
  (project, _, signal) => listTargets(project, 'recipe', signal), '无法读取项目数据配方',
)
const recipes = computed(() => data.value?.results || [])
const recipe = computed(() => recipes.value.find(item => item.id === form.recipeId))

function submit() {
  if (props.busy || props.readOnly || (form.category === 'recipe' && !recipe.value) || (isPublic.value && !form.confirmPublic)) return
  const { category, title, summary, module, product, version_scope, visibility, details } = form
  const value = recipe.value
  emit('save', {
    category, title, summary, module, product, version_scope, visibility: localOnly.value ? 'project' : visibility,
    details: Object.fromEntries(Object.keys(categoryFields[category]).map(key => [key, details[key] || ''])),
    ...(category === 'recipe' ? { target: { kind: 'recipe', id: value.id, version: value.version } } : {}),
    ...(props.origin ? { origin: { id: props.origin.id, revision: props.origin.revision } } : {}),
    ...(isPublic.value ? { confirm_public: form.confirmPublic } : {}),
    ...(initial ? { version: props.asset.version } : {}),
  })
}
</script>

<template>
  <form class="wb-panel expert-form" aria-label="复用资产表单" @submit.prevent="submit">
    <details v-if="initial && asset.version !== initial.version" open><summary>当前资产 v{{ asset.version }} · {{ asset.title }}</summary><p>{{ asset.summary }}</p></details>
    <h3>{{ initial ? '登记资产新版本' : checklistOnly ? '提炼项目检查清单' : '登记复用资产' }}</h3>
    <p v-if="origin" class="wb-muted">依据意见 · {{ origin.title }} · v{{ origin.revision }}。请另行撰写可在所选范围共享的摘要和通过标准。</p>
    <div class="expert-fields">
      <label>资产类别<select v-model="form.category" aria-label="资产类别" :disabled="!!initial || checklistOnly" @change="form.details = {}">
        <option v-for="(label, key) in categories" :key="key" :value="key">{{ label }}</option>
      </select></label>
      <label>资产标题<input v-model="form.title" required maxlength="200"></label>
      <label>业务模块<input v-model="form.module" maxlength="100"></label>
      <label>适用产品<input v-model="form.product" maxlength="100"></label>
      <label>适用版本<input v-model="form.version_scope" maxlength="100"></label>
      <label>共享范围<select :value="localOnly ? 'project' : form.visibility" :disabled="localOnly" @change="form.visibility = $event.target.value">
        <option value="project">当前项目</option><option value="public">平台项目间共享（经脱敏）</option>
      </select></label>
      <label v-if="form.category === 'recipe'">项目场景配方<select v-model="form.recipeId" required :disabled="loading || !!error">
        <option value="">{{ loading ? '读取数据配方中…' : '选择已有数据配方' }}</option>
        <option v-for="item in recipes" :key="item.id" :value="item.id">{{ item.title }}</option>
      </select></label>
    </div>
    <p v-if="error" role="alert">{{ error }} <button class="wb-text" type="button" @click="reload">重试</button></p>
    <label>整理后的摘要<textarea v-model="form.summary" aria-label="整理后的摘要" required rows="2" maxlength="2000"></textarea></label>
    <label v-for="(label, key) in categoryFields[form.category]" :key="key">
      {{ label }}<textarea v-model="form.details[key]" required rows="2" maxlength="3000"></textarea>
    </label>
    <label v-if="isPublic" class="expert-choice"><input v-model="form.confirmPublic" type="checkbox" required>
      已确认不含专家原话、客户资料、内部链接或凭据。
    </label>
    <div class="expert-actions">
      <button type="submit" class="wb-button wb-primary" :disabled="busy || readOnly || (form.category === 'recipe' && !recipe) || (isPublic && !form.confirmPublic)">保存资产版本</button>
      <button type="button" class="wb-button" :disabled="busy" @click="emit('cancel')">取消</button>
    </div>
  </form>
</template>
