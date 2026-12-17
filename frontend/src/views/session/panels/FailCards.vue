<template>
  <!-- US-SESSION-01 PBI-04-FE：失败卡片（F1 类型化引导）——定位失败→就地修复 /
       断言失败→去改期望值 / 超时→再跑一次该步；连续跑与逐步跑两区共用（纯呈现组件） -->
  <div v-if="cards.length" class="fail-cards">
    <div
      v-for="card in cards"
      :key="card.key"
      class="fail-card"
      :class="`fail-${card.type}`"
    >
      <div class="fail-card-head">
        <el-tag :type="card.tagType" size="small">{{ card.label }}</el-tag>
        <span class="fail-card-title">第 {{ card.seq }} 步</span>
      </div>
      <div class="fail-card-error" :title="card.text">{{ card.text }}</div>
      <el-image
        v-if="card.screenshot"
        :src="card.screenshot"
        fit="contain"
        class="fail-card-shot"
        :preview-src-list="[card.screenshot]"
      />
      <div class="fail-card-actions">
        <el-button
          v-if="card.type === 'locator'"
          size="small"
          type="warning"
          class="fail-repair-btn"
          :disabled="acting || !card.row"
          @click="emit('repair', card)"
        >🔍 就地修复</el-button>
        <el-button
          v-else-if="card.type === 'assert'"
          size="small"
          type="primary"
          class="fail-edit-btn"
          :disabled="!card.row"
          @click="emit('edit', card)"
        >去改期望值</el-button>
        <el-button
          v-else
          size="small"
          type="warning"
          class="fail-rerun-btn"
          :disabled="acting || !card.row"
          @click="emit('rerun', card)"
        >再跑一次该步</el-button>
      </div>
    </div>
  </div>
</template>

<script setup>
defineProps({
  cards: { type: Array, default: () => [] },
  acting: { type: Boolean, default: false },
})
const emit = defineEmits(['repair', 'edit', 'rerun'])
</script>

<style scoped>
.fail-cards { display: flex; flex-direction: column; gap: 8px; }
.fail-card {
  border: 1px solid color-mix(in srgb, var(--ui-danger) 35%, var(--ui-surface)); border-radius: 6px; padding: 8px 10px;
  background: var(--ui-danger-bg); display: flex; flex-direction: column; gap: 6px;
}
.fail-card-head { display: flex; align-items: center; gap: 8px; }
.fail-card-title { font-size: 13px; font-weight: 600; color: var(--ui-text); }
.fail-card-error {
  font-size: 12px; color: var(--ui-danger); word-break: break-all;
  max-height: 60px; overflow-y: auto;
}
.fail-card-shot { max-height: 160px; border: 1px solid var(--ui-line); border-radius: 4px; }
.fail-card-actions .el-button { margin-left: 0; }

html.dark .fail-card {
  border-color: color-mix(in srgb, var(--danger) 35%, transparent);
  background: color-mix(in srgb, var(--danger) 10%, transparent);
}
html.dark .fail-card-title { color: var(--fg-2); }
html.dark .fail-card-error { color: var(--danger); }
html.dark .fail-card-shot { border-color: var(--border); }
</style>
