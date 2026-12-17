<template>
  <!-- US-VIEW-02：源码对照面板——生成脚本只读逐行视图，与步骤列表双向联动 -->
  <div class="script-source-panel">
    <div class="panel-header">
      <span class="panel-title">源码对照</span>
      <span class="panel-stats">
        <el-tag size="small" type="info" effect="plain">总步骤 {{ stats?.step_count ?? '—' }}</el-tag>
        <el-tag size="small" type="success" effect="plain">已关联元素 {{ stats?.element_linked ?? '—' }}</el-tag>
        <el-tag size="small" :type="warningCount > 0 ? 'warning' : 'info'" effect="plain">
          警告 {{ warningCount }}
        </el-tag>
      </span>
      <span class="panel-actions">
        <el-button text size="small" :loading="loading" title="重新生成" @click="emit('refresh')">
          <el-icon v-if="!loading"><Refresh /></el-icon>
        </el-button>
        <el-button text size="small" title="关闭" @click="emit('close')">
          <el-icon><Close /></el-icon>
        </el-button>
      </span>
    </div>

    <!-- 生成失败：父级传错误文案，内联展示不阻断步骤区 -->
    <el-alert v-if="error" class="panel-alert" type="error" :title="error" :closable="false" show-icon />

    <!-- 代码区：容器单监听事件委托（不逐行绑） -->
    <div v-if="script" ref="codeRef" v-loading="loading" class="code-scroll" @click="onCodeClick">
      <div
        v-for="(line, idx) in codeLines"
        :key="idx"
        class="code-line"
        :class="{ 'is-selected': isLineSelected(idx + 1) }"
        :data-line="idx + 1"
      >
        <span class="line-gutter">
          <el-icon
            v-if="warnStepIdOf(idx + 1, line)"
            class="line-warn-icon"
            :data-step-id="warnStepIdOf(idx + 1, line)"
            title="未匹配元素库，点击定位对应步骤"
          ><WarningFilled /></el-icon>
          <span class="line-no">{{ idx + 1 }}</span>
        </span>
        <span class="line-text">{{ line || ' ' }}</span>
      </div>
    </div>
    <el-empty v-else-if="!loading && !error" class="panel-empty" description="暂无生成脚本" :image-size="60" />
    <div v-else-if="loading" v-loading="true" class="panel-loading"></div>
  </div>
</template>

<script setup>
import { computed, nextTick, ref, watch } from 'vue'
import { ElMessage } from 'element-plus'
import { Close, Refresh, WarningFilled } from '@element-plus/icons-vue'

const props = defineProps({
  script: { type: String, default: '' },
  // [{step_id, seq, start_line, end_line}]：1-based 行号区间（含头注释偏移）；被合并/丢弃的步骤无条目
  stepMap: { type: Array, default: () => [] },
  stats: { type: Object, default: null },  // {step_count, element_linked}
  warnings: { type: Array, default: () => [] },
  loading: { type: Boolean, default: false },
  selectedStepId: { type: [Number, String], default: null },
  error: { type: String, default: '' },    // 生成失败文案（父级传入）
})
const emit = defineEmits(['select-step', 'refresh', 'close'])

const warningCount = computed(() => (props.warnings || []).length)
const codeLines = computed(() => (props.script ? props.script.split('\n') : []))

// 行号 → step_id 反查索引（stepMap 量小，一次展开换取点击 O(1)）
const lineStepIndex = computed(() => {
  const idx = {}
  for (const m of props.stepMap || []) {
    for (let l = m.start_line; l <= m.end_line; l++) idx[l] = m.step_id
  }
  return idx
})
const stepIdAtLine = (line) => lineStepIndex.value[line] ?? null

const selectedRange = computed(() => {
  if (props.selectedStepId == null) return null
  return (props.stepMap || []).find((m) => m.step_id === props.selectedStepId) || null
})
const isLineSelected = (line) => {
  const r = selectedRange.value
  return !!r && line >= r.start_line && line <= r.end_line
}

// `# TODO 未匹配元素库` 行且落在某步骤区间内 → 行号槽挂 ⚠（点击直接定位该步骤）。
// P4 口径收窄：脱敏 TODO（`# TODO: 录制时已脱敏…`）不挂图标——warnings 计数只含未匹配，
// 图标与计数同口径，避免「警告 0 却有 ⚠」的观感矛盾
const warnStepIdOf = (line, text) =>
  (String(text).includes('# TODO 未匹配元素库') ? stepIdAtLine(line) : null)

const codeRef = ref(null)

// 事件委托入口：⚠ 图标优先（直取所属区间 step_id），否则按行号查 stepMap
const onCodeClick = (e) => {
  const warnIcon = e.target.closest?.('.line-warn-icon')
  if (warnIcon) {
    const id = Number(warnIcon.dataset.stepId)
    if (id) emit('select-step', id)
    return
  }
  const lineEl = e.target.closest?.('.code-line')
  if (!lineEl) return
  const id = stepIdAtLine(Number(lineEl.dataset.line))
  if (id) emit('select-step', id)
  else ElMessage.info('非步骤代码行，无对应步骤')
}

// 选中联动：命中区间滚动居中（仅区间不在视口内才滚动——P8 重生成/重选不打断浏览）；
// 查不到区间 = 该步骤生成时被合并/丢弃 → 轻提示，同步骤不重复弹
let mergedToastId = null
const syncSelection = async () => {
  const id = props.selectedStepId
  if (id == null) return
  await nextTick()
  const range = selectedRange.value
  if (range) {
    mergedToastId = null
    const el = codeRef.value?.querySelector(`[data-line="${range.start_line}"]`)
    const box = codeRef.value
    if (el && box && typeof el.scrollIntoView === 'function') {
      const er = el.getBoundingClientRect()
      const br = box.getBoundingClientRect()
      const endEl = box.querySelector(`[data-line="${range.end_line}"]`)
      const erBottom = endEl ? endEl.getBoundingClientRect().bottom : er.bottom
      // 区间完整可见（顶部不高于容器顶、底部不低于容器底）则不滚动；
      // jsdom 无布局（容器高 0）时按不可见处理照常滚动，保持测试行为
      const fullyVisible = br.height > 0 && er.top >= br.top && erBottom <= br.bottom
      if (!fullyVisible) el.scrollIntoView({ block: 'center', behavior: 'smooth' })
    }
  } else if (props.script && !props.loading && mergedToastId !== id) {
    mergedToastId = id
    ElMessage.info('该步骤在生成时已合并/丢弃，无对应代码行')
  }
}
// watch 仅响应变化：同值重选不重复滚动；stepMap 晚到（生成中先行点选）到达时补一次同步
watch(() => props.selectedStepId, syncSelection)
watch(() => props.stepMap, () => {
  if (props.selectedStepId != null) syncSelection()
})
</script>

<style scoped>
.script-source-panel {
  display: flex;
  flex-direction: column;
  background: var(--ui-surface);
  border: 1px solid var(--ui-line);
  border-radius: 8px;
  overflow: hidden;
}
.panel-header {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  padding: 8px 12px;
  border-bottom: 1px solid var(--ui-line);
  flex-shrink: 0;
}
.panel-title { font-size: 14px; font-weight: 600; color: var(--ui-text); }
.panel-stats { display: flex; align-items: center; gap: 6px; flex: 1; }
.panel-actions { display: flex; align-items: center; gap: 2px; }
.panel-alert { width: auto; margin: 8px 12px 0; }
.code-scroll {
  flex: 1;
  min-height: 0;
  overflow: auto;
  background: var(--ui-subtle);
  padding: 8px 0;
  font-family: Consolas, Monaco, Menlo, monospace;
  font-size: 12px;
  line-height: 1.7;
}
.code-line { display: flex; cursor: pointer; }
.code-line:hover { background: var(--ui-subtle); }
.code-line.is-selected,
.code-line.is-selected:hover { background: var(--ui-tint); }
.line-gutter {
  flex-shrink: 0;
  width: 56px;
  padding-right: 6px;
  margin-right: 10px;
  display: inline-flex;
  align-items: center;
  justify-content: flex-end;
  gap: 3px;
  border-right: 1px solid var(--ui-line);
  color: var(--ui-muted);
  user-select: none;
}
.line-warn-icon { color: var(--ui-warning); }
.line-text { flex: 1; white-space: pre; padding-right: 12px; color: var(--ui-text); }
.panel-empty { flex: 1; }
.panel-loading { flex: 1; min-height: 160px; }

/* ── 深色覆盖（html.dark）：代码区压成深色 inset，选中行用 accent 半透明 ── */
html.dark .script-source-panel { background: var(--surface); border-color: var(--border); }
html.dark .panel-header { border-bottom-color: var(--border-soft); }
html.dark .panel-title { color: var(--fg); }
html.dark .code-scroll { background: var(--bg); }
html.dark .code-line:hover { background: rgba(255, 255, 255, 0.06); }
html.dark .code-line.is-selected,
html.dark .code-line.is-selected:hover { background: color-mix(in srgb, var(--accent) 18%, transparent); }
html.dark .line-gutter { border-right-color: var(--border); color: var(--meta); }
html.dark .line-warn-icon { color: var(--warn); }
html.dark .line-text { color: var(--fg); }
</style>
