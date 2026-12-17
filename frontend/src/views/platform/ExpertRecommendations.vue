<script setup>
import { computed } from 'vue'
import { getRecommendations } from '@/api/expert'
import { categories, categoryFields, knowledgeAssetPath } from './ExpertLabels'
import { useExpertLoad } from './ExpertLoad'

const props = defineProps({
  project: { type: Number, required: true },
  context: { type: String, required: true },
  module: String,
  product: String,
  version: String,
  selectable: Boolean,
})
const emit = defineEmits(['select-recipe'])
const { data, loading, error, reload } = useExpertLoad(
  () => props.project && [props.project, props.context, { module: props.module, product: props.product, version: props.version }],
  getRecommendations,
  '无法读取推荐资产',
)
const rows = computed(() => data.value?.results || [])
</script>

<template>
  <section class="wb-panel expert-recommendations" aria-label="知识资产推荐" v-if="loading || error || rows.length">
    <h3>可复用的测试经验</h3>
    <p v-if="loading" role="status">正在读取推荐资产…</p>
    <p v-else-if="error" role="alert">{{ error }} <button type="button" class="wb-text" @click="reload">重试</button></p>
    <ul v-else>
      <li v-for="row in rows" :key="row.version_ref">
        <a :href="knowledgeAssetPath(project, row)">{{ row.title }}</a>
        <span class="wb-muted"> {{ categories[row.category] }} · v{{ row.version }}</span>
        <p>{{ row.summary }}</p>
        <details v-if="Object.keys(row.details || {}).length">
          <summary>查看适用检查与经验</summary>
          <dl><template v-for="(value, key) in row.details" :key="key">
            <dt>{{ categoryFields[row.category]?.[key] || key }}</dt><dd>{{ value }}</dd>
          </template></dl>
        </details>
        <button v-if="selectable && row.recipe_id" type="button" class="wb-button"
          @click="emit('select-recipe', { recipe_id: row.recipe_id, recipe_version: row.recipe_version })">选择此配方</button>
      </li>
    </ul>
  </section>
</template>

<style scoped>
.expert-recommendations { padding: 14px 16px; overflow-wrap: anywhere; }
h3 { margin: 0 0 8px; }
ul { list-style: none; margin: 0; padding: 0; }
li { border-top: 1px solid var(--wb-line, var(--el-border-color)); padding: 8px 0; }
li a, summary { color: var(--wb-accent, var(--el-color-primary)); }
p, dl { margin: 6px 0; }
dd { margin: 0 0 8px; white-space: pre-wrap; }
button { margin-top: 8px; }
</style>
