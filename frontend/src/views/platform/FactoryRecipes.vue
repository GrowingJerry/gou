<script setup>
import { computed, onMounted, ref, watch } from 'vue'
import { getRecipe, listPresets, listRecipes, saveRecipe } from '@/api/factory'
import FactoryBatch from './FactoryBatch.vue'
import FactoryRecipeEditor from './FactoryRecipeEditor.vue'
import FactoryRunHistory from './FactoryRunHistory.vue'
import { factoryMessage } from './factory'

const props = defineProps({ project: Number, manage: Boolean, linkedSubmission: Number, linkedRun: Object, recommendation: Object })
const recipes = ref([]), presets = ref([]), selected = ref(null), editing = ref(false), editingSource = ref(null), running = ref(null)
const error = ref(''), notice = ref(''), busy = ref(false), serverEditable = ref(false), page = ref(1), total = ref(0)
const editable = computed(() => props.manage && serverEditable.value)
async function perform(fn) {
  if (busy.value) return
  busy.value = true; error.value = ''; notice.value = ''
  try { await fn() } catch (e) { error.value = factoryMessage(e) }
  finally { busy.value = false }
}
async function refresh(next = page.value) {
  const data = await listRecipes(props.project, next)
  recipes.value = data.results; page.value = next; total.value = data.total; serverEditable.value = data.editable
}
function loadRecipes() { return perform(async () => {
  await refresh()
  if (props.recommendation) selected.value = await getRecipe(props.project, props.recommendation.id)
  if (editable.value) presets.value = await listPresets(props.project)
}) }
onMounted(loadRecipes)
function save(body) {
  if (!editable.value) return
  return perform(async () => {
    selected.value = await saveRecipe(props.project, body)
    editing.value = false
    await refresh(1)
    notice.value = '场景配方已保存'
  })
}
function open(id) { return perform(async () => { selected.value = await getRecipe(props.project, id); editing.value = false }) }
watch(() => props.recommendation, item => { if (item) open(item.id) })
function edit(source = null) { editingSource.value = source; editing.value = true; notice.value = '' }
</script>

<template>
  <div class="factory-recipes wb-log-form">
    <FactoryRunHistory v-if="linkedRun" :project="project" :editable="editable" :linked-run="linkedRun" />
    <section class="wb-panel">
      <header class="wb-panel-head"><div><h2>场景配方</h2><p>将业务前置状态和输入样本分开管理。每次运行绑定一个已就绪送测单。</p></div><button v-if="editable" class="wb-button wb-primary" :disabled="busy" @click="edit()">新建配方</button></header>
      <p v-if="error" class="wb-callout wb-error" role="alert">{{ error }} <button type="button" class="wb-text" @click="loadRecipes">重新读取配方</button></p><p v-if="notice" class="wb-callout" role="status">{{ notice }}</p>
      <p v-if="busy && !recipes.length && !editing" role="status">正在读取场景配方…</p>
      <ul v-if="recipes.length && !editing" class="wb-list"><li v-for="recipe in recipes" :key="recipe.id"><button class="wb-text" :disabled="busy" :aria-pressed="selected?.id === recipe.id" @click="open(recipe.id)">{{ recipe.name }}</button><span class="wb-muted"> · {{ recipe.step_count || recipe.steps?.length }} 步 · {{ recipe.expected }}</span></li></ul>
      <p v-else-if="!editing && !busy && !error" class="wb-empty" role="status">暂无场景配方。{{ editable ? '可使用“新建配方”添加第一条。' : '请联系项目维护者添加配方。' }}</p>
      <footer v-if="!editing && total > 25" class="wb-panel-foot"><button class="wb-button" :disabled="busy || page === 1" @click="perform(() => refresh(page - 1))">上一页配方</button><button class="wb-button" :disabled="busy || page * 25 >= total" @click="perform(() => refresh(page + 1))">下一页配方</button></footer>
      <fieldset v-if="editing && editable" class="factory-recipe-body" :disabled="busy"><FactoryRecipeEditor :presets="presets" :source="editingSource" @save="save" @cancel="editing = false" /></fieldset>
      <div v-else-if="selected" class="factory-recipe-body">
        <h3>{{ selected.name }}</h3><p v-if="selected.expected">{{ selected.expected }}</p>
        <ol><li v-for="(step, index) in selected.steps" :key="index">{{ step.name }} <code v-if="step.output">→ {{ step.output }}</code></li></ol>
        <button v-if="editable" class="wb-button" :disabled="busy" @click="edit(selected)">复制为新配方</button>
      </div>
    </section>
    <FactoryBatch v-if="!editing" :project="project" :recipe="selected" :editable="editable" :linked-submission="linkedSubmission" @prepared="running = $event" />
    <FactoryRunHistory v-if="!editing && !linkedRun" :project="project" :editable="editable" :latest="running" />
  </div>
</template>
<style scoped>
.factory-recipes { display: grid; gap: 20px; }
.factory-recipe-body { padding: 14px 20px 18px; margin: 0; min-width: 0; border: 0; overflow-wrap: anywhere; }
</style>
