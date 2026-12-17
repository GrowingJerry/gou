<script setup>
import { computed } from 'vue'
import { toId } from './ContractState'

const props = defineProps({ project: Number, provenance: Object, compact: Boolean })
const source = computed(() => props.provenance)
const upstream = computed(() => {
  const id = toId(source.value?.upstream_id), kind = source.value?.upstream_kind
  if (!id || !['manual', 'contract'].includes(kind)) return null
  const query = { project: props.project }, submission = toId(source.value.submission_id)
  return { label: `${kind === 'manual' ? '集合' : '契约'}运行 #${id}`, to: kind === 'manual'
    ? { path: '/api-test', query: { ...query, section: 'runs', record: id } }
    : submission ? { path: '/api-test', query: { ...query, section: 'contracts', submission, record: id } } : null }
})
const sample = computed(() => source.value?.sample)
</script>

<template>
  <div class="perf-source" aria-label="性能运行来源">
    来源：<router-link v-if="upstream?.to" :to="upstream.to">{{ upstream.label }}</router-link><span v-else-if="upstream">{{ upstream.label }}</span>
    <span v-else-if="source === null">无上游（独立运行或历史未记录）</span><span v-else>未记录上游</span>
    <template v-if="!compact && upstream">
      <span v-if="source.environment_id"> · 环境 #{{ source.environment_id }}</span>
      <span v-if="source.actual_sha"> · 实际版本 <code>{{ source.actual_sha }}</code></span>
      <span v-if="source.contract_version"> · 契约 v{{ source.contract_version }}</span>
      <span v-if="source.scenario_version"> · 接口场景 v{{ source.scenario_version }}</span>
      <div v-if="sample">
        <span v-if="sample.dataset_id">数据集 #{{ sample.dataset_id }} </span><span v-if="sample.template_id">模板 #{{ sample.template_id }} </span>
        <span v-if="sample.template_version">v{{ sample.template_version }} </span>
        <span v-if="sample.template_version_id">模板版本 #{{ sample.template_version_id }} </span>
        <span v-if="sample.digest">快照摘要 <code>{{ sample.digest }}</code></span>
        <div v-if="sample.row_ids?.length">样本行（{{ sample.row_ids.length }}）：{{ sample.row_ids.join('、') }}</div>
      </div>
    </template>
  </div>
</template>

<style scoped>
.perf-source { margin: 5px 0; font-size: 13px; overflow-wrap: anywhere; }
</style>
