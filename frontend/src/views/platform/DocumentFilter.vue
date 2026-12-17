<script setup>
import { computed, ref, watch } from 'vue'
import { format } from './catalog'

const props = defineProps({ label: String, items: Array, allLabel: String })
const model = defineModel({ type: String })
const search = ref('')
watch(() => props.items, () => { search.value = '' })
const options = computed(() => {
  const query = search.value.trim().toLocaleLowerCase()
  return props.items.filter(value => value === model.value || format(value).toLocaleLowerCase().includes(query))
})
</script>

<template>
  <div v-if="items.length" class="doc-filter">
    <span>{{ label }}</span>
    <div v-if="items.length < 5" class="doc-choices" role="group" :aria-label="label + '筛选'">
      <button v-for="value in ['', ...items]" :key="value" type="button" :aria-pressed="model === value"
        @click="model = value">{{ value ? format(value) : allLabel }}</button>
    </div>
    <template v-else>
      <input v-if="items.length > 9" v-model="search" type="search" :aria-label="'搜索' + label" :placeholder="'搜索' + label">
      <select v-model="model" :aria-label="label + '筛选'">
        <option value="">{{ allLabel }}</option>
        <option v-for="value in options" :key="value" :value="value">{{ format(value) }}</option>
      </select>
    </template>
  </div>
</template>

<style scoped>
.doc-filter, .doc-choices { display: flex; align-items: center; flex-wrap: wrap; gap: var(--space-1); min-width: 0; }
.doc-filter > span { margin-inline-end: var(--space-1); color: var(--ui-muted); font-size: var(--ui-caption); }
.doc-filter { max-width: 100%; }
.doc-filter :is(input, select) { width: 11rem; max-width: 100%; flex: none; }
.doc-choices button { padding: var(--space-1) var(--space-2); min-height: 32px; border: 1px solid transparent; border-radius: var(--ui-radius); font: inherit; color: var(--ui-muted); background: transparent; cursor: pointer; }
.doc-choices button[aria-pressed=true] { color: var(--ui-primary); background: var(--ui-tint); border-color: var(--ui-hairline); font-weight: 600; }
@media (pointer:coarse) { .doc-choices button { min-height: var(--ui-control); } }
</style>
