<template>
  <!-- US-VIEW-03：试定位命中详情抽屉（零请求纯呈现；probe.detail 为体检时刻快照） -->
  <el-drawer
    :model-value="visible"
    title="命中详情"
    direction="rtl"
    size="480px"
    @update:model-value="emit('update:visible', $event)"
  >
    <div v-if="step && probe" class="hit-detail">
      <!-- 头部摘要 -->
      <div class="hit-summary">
        <div class="hit-summary-row">
          <span class="hit-action">{{ actionText(step.action) }}</span>
          <span class="mono hit-locator">{{ step.method }}={{ step.value }}</span>
        </div>
        <div class="hit-summary-row">
          <el-tag :type="probe.hit_count === 1 ? 'success' : 'warning'" size="small">
            {{ probe.hit_count === 1 ? '唯一命中' : `命中 ${probe.hit_count} 个` }}
          </el-tag>
        </div>
        <div class="hit-summary-row hit-page-url">体检页：{{ probe.page_url || '-' }}</div>
        <div class="hit-snapshot-tip">详情为体检时刻快照，页面刷新后需重新体检</div>
      </div>

      <!-- detail 缺失：红态（hit_count=0）或采集失败（元素 probe 时已 detached 等） -->
      <el-alert
        v-if="!probe.detail"
        class="hit-detail-empty"
        type="warning"
        :closable="false"
        show-icon
        title="命中已失效或详情获取失败，请重新体检"
      />

      <template v-else>
        <!-- 多命中列表：点击切换下方详情；回放实际取用项标注 -->
        <div v-if="isMulti" class="hit-list">
          <div
            v-for="(hit, i) in hits"
            :key="i"
            class="hit-list-item"
            :class="{ 'is-active': i === selectedIndex }"
            @click="selectedIndex = i"
          >
            <span class="mono hit-list-summary">{{ hitSummary(hit) }}</span>
            <el-tag
              v-if="i === replayIndex"
              class="hit-replay-tag"
              type="warning"
              size="small"
            >回放取这个</el-tag>
          </div>
          <div v-if="probe.detail.truncated" class="hit-truncated-tip">
            共 {{ probe.detail.total }} 个，仅列前 {{ hits.length }} 个
          </div>
        </div>

        <!-- 单元素详情区（选中 hit） -->
        <div v-if="currentHit" class="hit-detail-body">
          <div class="section-title">属性树</div>
          <div class="attr-tree">
            <div v-for="row in attrRows" :key="row.key" class="attr-row">
              <label>{{ row.key }}</label>
              <span class="mono attr-value">{{ row.value }}</span>
            </div>
          </div>
          <div class="section-title">祖先链</div>
          <div v-if="(currentHit.ancestors || []).length" class="ancestor-chain">
            <div v-for="(a, i) in currentHit.ancestors" :key="i" class="ancestor-node">
              <span class="mono ancestor-summary">{{ ancestorSummary(a) }}</span>
              <el-tag
                v-if="a.stable_kind"
                class="ancestor-stable-tag"
                type="success"
                size="small"
                effect="plain"
              >{{ stableText(a.stable_kind) }}</el-tag>
            </div>
          </div>
          <div v-else class="ancestor-empty">无（已接近页面根节点）</div>
        </div>
        <el-empty v-else description="无命中元素明细" :image-size="60" />
      </template>
    </div>
  </el-drawer>
</template>

<script setup>
import { computed, ref, watch } from 'vue'
import { actionText } from './actionText'

const props = defineProps({
  visible: { type: Boolean, default: false },
  step: { type: Object, default: null },    // 步骤行
  // probeMap 项：{hit_count, elem_index, page_url, detail|null}
  probe: { type: Object, default: null },
})

const emit = defineEmits(['update:visible'])

const hits = computed(() => props.probe?.detail?.hits || [])
const isMulti = computed(() => (props.probe?.detail?.total ?? 0) > 1)
const replayIndex = computed(() => props.probe?.elem_index ?? 0)

// 打开时默认选中回放取用项（越界收敛到 0）
const selectedIndex = ref(0)
watch(
  () => [props.visible, props.step, props.probe],
  () => {
    if (!props.visible) return
    const n = hits.value.length
    const idx = replayIndex.value
    selectedIndex.value = n ? Math.min(Math.max(idx, 0), n - 1) : 0
  },
  { immediate: true },
)

const currentHit = computed(() => hits.value[selectedIndex.value] || null)

const truncate = (s, n) => {
  const str = String(s ?? '')
  return str.length > n ? `${str.slice(0, n)}…` : str
}

// 列表行摘要：<tag>#id.class 文本…
const hitSummary = (hit) => {
  const sel = ancestorSummary(hit)
  const text = hit.text ? ` ${truncate(hit.text, 30)}` : ''
  return `<${sel}>${text}`
}

// 节点签名：tag#id.class（id/classes 缺省不拼）
const ancestorSummary = (node) => {
  let s = node.tag || ''
  if (node.id) s += `#${node.id}`
  if ((node.classes || []).length) s += `.${node.classes.join('.')}`
  return s
}

const STABLE_TEXT = { id: '稳定 id', container_class: '容器', role: '语义 role' }
const stableText = (kind) => STABLE_TEXT[kind] || kind

// 属性树行：基础键 + attrs 白名单逐键（空值统一 '-'）
const attrRows = computed(() => {
  const hit = currentHit.value
  if (!hit) return []
  const base = [
    { key: 'tag', value: hit.tag || '-' },
    { key: 'id', value: hit.id || '-' },
    { key: 'classes', value: (hit.classes || []).length ? hit.classes.join(' ') : '-' },
    { key: 'role', value: hit.role || '-' },
    { key: 'text', value: hit.text || '-' },
  ]
  const attrs = Object.entries(hit.attrs || {}).map(([k, v]) => ({ key: k, value: v || '-' }))
  return [...base, ...attrs]
})
</script>

<style scoped>
.hit-summary { padding-bottom: 12px; border-bottom: 1px solid var(--ui-line); }
.hit-summary-row { display: flex; align-items: center; gap: 8px; padding: 2px 0; font-size: 13px; }
.hit-action { font-weight: 600; color: var(--ui-text); flex-shrink: 0; }
.hit-locator { color: var(--ui-muted); word-break: break-all; }
.hit-page-url { color: var(--ui-muted); font-size: 12px; word-break: break-all; }
.hit-snapshot-tip { margin-top: 6px; font-size: 12px; color: var(--ui-muted); }
.hit-detail-empty { margin-top: 12px; }

.hit-list { margin-top: 12px; }
.hit-list-item {
  display: flex; align-items: center; gap: 8px;
  padding: 6px 8px; border: 1px solid var(--ui-line); border-radius: 4px;
  cursor: pointer; font-size: 13px;
}
.hit-list-item + .hit-list-item { margin-top: 6px; }
.hit-list-item:hover { border-color: var(--ui-primary); }
.hit-list-item.is-active { border-color: var(--ui-primary); background: var(--ui-tint); }
.hit-list-summary { flex: 1; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.hit-replay-tag { flex-shrink: 0; }
.hit-truncated-tip { margin-top: 6px; font-size: 12px; color: var(--ui-muted); }

.hit-detail-body { margin-top: 12px; }
.section-title { font-size: 13px; font-weight: 600; color: var(--ui-text); margin: 10px 0 4px; }
.attr-row { display: flex; gap: 12px; padding: 3px 0; font-size: 13px; }
.attr-row label { width: 96px; flex-shrink: 0; color: var(--ui-muted); text-align: right; }
.attr-value { color: var(--ui-text); word-break: break-all; }
.ancestor-node {
  display: flex; align-items: center; gap: 8px;
  padding: 4px 8px; font-size: 13px;
  border-left: 2px solid var(--ui-line); margin-left: 4px;
}
.ancestor-summary { word-break: break-all; }
.ancestor-stable-tag { flex-shrink: 0; }
.ancestor-empty { font-size: 12px; color: var(--ui-muted); padding: 4px 0; }
.mono { font-family: Consolas, Monaco, monospace; }

/* ── 深色覆盖（html.dark）：抽屉底色由 EP dark 接管，此处只覆盖硬编码面/字/边 ── */
html.dark .hit-summary { border-bottom-color: var(--border-soft); }
html.dark .hit-action { color: var(--fg); }
html.dark .hit-locator { color: var(--muted); }
html.dark .hit-page-url { color: var(--meta); }
html.dark .hit-snapshot-tip { color: var(--meta); }
html.dark .hit-list-item { border-color: var(--border); }
html.dark .hit-list-item:hover { border-color: var(--accent); }
html.dark .hit-list-item.is-active {
  border-color: var(--accent);
  background: color-mix(in srgb, var(--accent) 14%, transparent);
}
html.dark .hit-truncated-tip { color: var(--meta); }
html.dark .section-title { color: var(--fg); }
html.dark .attr-row label { color: var(--meta); }
html.dark .attr-value { color: var(--fg); }
html.dark .ancestor-node { border-left-color: var(--border); }
html.dark .ancestor-empty { color: var(--meta); }
</style>
