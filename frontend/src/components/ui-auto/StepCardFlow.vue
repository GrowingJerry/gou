<template>
  <!-- US-VIEW-01 拍板 a：卡片 = 只读理解视图，不承载任何写操作（编辑/删除/重排/断言/debug 全部留在表格） -->
  <div class="step-card-flow">
    <el-empty v-if="!steps || steps.length === 0" description="暂无步骤" />
    <div v-else class="step-cards">
      <div
        v-for="step in steps"
        :key="step.id"
        class="step-card"
        :class="{ 'is-cursor': step.id === debugCursorId, 'is-selected': step.id === selectedStepId }"
        :data-step-id="step.id"
        @click="handleCardClick(step)"
      >
        <div class="step-card-head">
          <span class="step-seq">#{{ step.seq }}</span>
          <el-icon class="step-action-icon"><component :is="iconOf(step.action)" /></el-icon>
          <span class="step-action-name">{{ actionText(step.action) }}</span>
          <el-button
            class="goto-btn"
            type="primary"
            link
            size="small"
            @click.stop="emit('goto-step', step)"
          >去处理</el-button>
        </div>
        <div class="step-summary" :title="summaryOf(step)">{{ summaryOf(step) }}</div>
        <!-- 角标区：渐进呈现，有数据才渲染（全空时 :empty 收起不占位） -->
        <div class="step-badges">
          <!-- 元素匹配（与表格列同口径；null = 无定位语义动作不挂角标） -->
          <el-tag v-if="badgeOfStep(step) === 'linked'" type="success" size="small">
            {{ step.element_name || step.element }}
          </el-tag>
          <el-tag v-else-if="badgeOfStep(step) === 'pending'" type="info" size="small" effect="plain">
            待定
          </el-tag>
          <el-tag v-else-if="badgeOfStep(step) === 'suggested'" type="warning" size="small">
            {{ suggestionText(step) }}
          </el-tag>
          <el-tag v-else-if="badgeOfStep(step) === 'none'" type="info" size="small">未匹配</el-tag>
          <!-- 定位体检（probeMap 原样消费 RecordSessionView 的 {hit_count, elem_index, page_url} 结构） -->
          <template v-if="probeMap && probeMap[step.id]">
            <el-tag
              v-if="probeMap[step.id].hit_count === 1"
              type="success" size="small" :title="`校验于 ${probeMap[step.id].page_url || '-'}`"
            >唯一命中</el-tag>
            <el-tag
              v-else-if="probeMap[step.id].hit_count === 0"
              type="danger" size="small" :title="`校验于 ${probeMap[step.id].page_url || '-'}`"
            >定位失效</el-tag>
            <el-tag
              v-else
              type="warning" size="small" :title="`校验于 ${probeMap[step.id].page_url || '-'}`"
            >命中 {{ probeMap[step.id].hit_count }} 个（取第 {{ (probeMap[step.id].elem_index ?? 0) + 1 }} 个）</el-tag>
            <!-- US-VIEW-03：命中详情入口（与表格列同显隐规则；detail 为 null 也可点，由抽屉呈现失效提示） -->
            <el-button
              v-if="probeMap[step.id].hit_count >= 1"
              class="hit-detail-link"
              type="primary"
              link
              size="small"
              @click.stop="emit('show-detail', step)"
            >详情</el-button>
          </template>
          <!-- debug 态：ok=绿勾 / fail=红叉 / stale=已修改未重跑；游标步挂橙点 -->
          <el-icon v-if="debugStateOf(step)?.ok" class="debug-ok-icon" title="成功"><CircleCheckFilled /></el-icon>
          <el-icon
            v-else-if="debugStateOf(step) && !debugStateOf(step).ok"
            class="debug-fail-icon" title="失败"
          ><CircleCloseFilled /></el-icon>
          <el-tag v-if="debugStateOf(step)?.stale" size="small" type="info">已修改未重跑</el-tag>
          <span v-if="step.id === debugCursorId" class="debug-cursor-dot" title="当前执行步"></span>
          <!-- 候选定位数 -->
          <el-tag v-if="(step.locators || []).length > 0" size="small" type="info">
            候选 {{ step.locators.length }}
          </el-tag>
        </div>
        <slot name="actions"><!-- US-VIEW-01 拍板 a：a→b 升级槽位预留 --></slot>
      </div>
    </div>

    <!-- 只读详情浮层：全字段展示，无任何操作按钮 -->
    <el-dialog v-model="detailVisible" title="步骤详情" width="560px">
      <div v-if="detailStep" class="detail-grid">
        <div class="detail-row">
          <label>动作</label>
          <span>{{ actionText(detailStep.action) }}（{{ detailStep.action }}）</span>
        </div>
        <div class="detail-row">
          <label>定位方式</label>
          <span>{{ detailStep.method || '-' }}</span>
        </div>
        <div class="detail-row">
          <label>定位值</label>
          <span class="mono">{{ detailStep.value || '-' }}</span>
        </div>
        <div class="detail-row">
          <label>输入值</label>
          <span>{{ displayStepInputValue(detailStep) || '-' }}</span>
        </div>
        <div class="detail-row">
          <label>元素名</label>
          <span>{{ detailStep.element_name || '-' }}</span>
        </div>
        <!-- #76：技术字段收进折叠区（默认收起，简洁视图只留业务字段） -->
        <el-collapse v-model="techOpen" class="tech-collapse">
          <el-collapse-item title="技术细节" name="tech">
            <div class="detail-row">
              <label>容器内序号</label>
              <span>{{ detailStep.elem_index ?? 0 }}</span>
            </div>
            <div class="detail-row">
              <label>tab_id</label>
              <span>{{ detailStep.extra?.tab_id || '-' }}</span>
            </div>
            <div class="detail-row">
              <label>frame 链</label>
              <span>{{ (detailStep.extra?.frame_chain || []).join(' → ') || '-' }}</span>
            </div>
            <div class="detail-row">
              <label>locators 候选</label>
              <div class="locator-list">
                <template v-if="(detailStep.locators || []).length">
                  <div v-for="(loc, i) in detailStep.locators" :key="i" class="locator-item mono">
                    {{ loc.method }}={{ loc.value }}
                  </div>
                </template>
                <span v-else>-</span>
              </div>
            </div>
            <div class="detail-row">
              <label>extra</label>
              <span class="mono">{{ extraSummary(detailStep) }}</span>
            </div>
          </el-collapse-item>
        </el-collapse>
      </div>
    </el-dialog>
  </div>
</template>

<script setup>
import { ref } from 'vue'
import {
  Bell, CircleCheckFilled, CircleCloseFilled, CopyDocument, Document, Download,
  EditPen, Hide, Key, Link, Mouse, Pointer, Position, Rank, Sort, Switch, Timer, Upload,
  VideoPause, View,
} from '@element-plus/icons-vue'
import { displayStepInputValue } from '@/utils/stepSensitive'
import { actionText } from './actionText'

const props = defineProps({
  steps: { type: Array, default: () => [] },
  badgeOf: { type: Function, default: null },          // row → linked/pending/suggested/none/null
  probeMap: { type: Object, default: () => ({}) },     // row.id → {hit_count, elem_index, page_url, detail}
  debugRowState: { type: Function, default: null },    // row → {ok, error, screenshot, stale} | null
  debugCursorId: { type: [Number, String], default: null },
  // US-VIEW-02：源码对照选中步骤（命中卡片加浅蓝选中高亮，观感同表格选中行）
  selectedStepId: { type: [Number, String], default: null },
  // US-VIEW-02：对照面板开着时，卡片点击只联动选中不开详情弹窗（详情走角标区「详情」按钮）；
  // 关闭时保持既有行为（点卡片开只读详情）
  selectOnly: { type: Boolean, default: false },
  // 黄标建议数数据源（可选；与表格列的 suggestionsMap 同口径，缺省显示「有建议」）
  suggestionCountOf: { type: Function, default: null },
})

const emit = defineEmits(['goto-step', 'show-detail', 'select-step'])

// 动作图标映射（@element-plus/icons-vue 2.3.2 已逐一核对存在）
const ACTION_ICONS = {
  open: Position, click: Pointer, input: EditPen,
  assert_text: View, assert_visible: View, assert_count: View,
  assert_attribute: View, assert_url: Link, assert_title: Document, assert_hidden: Hide,
  skip: VideoPause,
  wait: Timer, sleep: Timer,
  switch_tab: Switch, scroll: Sort, drag: Rank,
  contextmenu: Mouse, dblclick: CopyDocument, dialog: Bell,
  key_press: Key, upload: Upload, download: Download,
}
const iconOf = (a) => ACTION_ICONS[a] || Document

const badgeOfStep = (step) => (props.badgeOf ? props.badgeOf(step) : null)
const debugStateOf = (step) => (props.debugRowState ? props.debugRowState(step) : null)
const suggestionText = (step) => {
  const n = props.suggestionCountOf ? props.suggestionCountOf(step) : null
  return n != null ? `有 ${n} 个建议` : '有建议'
}

const truncate = (s, n) => {
  const str = String(s ?? '')
  return str.length > n ? `${str.slice(0, n)}…` : str
}

// 参数摘要规则（拍板契约；密码输入按定位与敏感标记遮挡）
const summaryOf = (step) => {
  const v = step.value ?? ''
  switch (step.action) {
    case 'open': return truncate(v, 60)
    case 'click':
    case 'contextmenu':
    case 'dblclick': return v
    case 'input': return `${v} ← ${displayStepInputValue(step)}`
    case 'assert_text': return `期望包含「${step.input_value ?? ''}」`
    case 'assert_count': return `期望命中 ${step.input_value ?? ''} 个`
    case 'assert_visible': return `可见：${v}`
    case 'assert_hidden': return `不可见：${v}`
    case 'assert_attribute': return `属性 ${step.extra?.attribute || ''} 期望「${step.input_value ?? ''}」`
    case 'assert_url': return `URL 期望「${step.input_value ?? ''}」`
    case 'assert_title': return `标题期望「${step.input_value ?? ''}」`
    case 'skip': return '按数据表跳过'
    case 'scroll': return `滚动 ${v}`
    case 'drag': return `拖拽：${v}`
    case 'dialog': return `对话框 ${step.extra?.type || ''}`.trim()
    case 'key_press': return `按键 ${v}`
    case 'switch_tab': return `切到 ${step.extra?.tab_id || ''}`
    case 'wait':
    case 'sleep': return `等待 ${v}s`
    case 'upload':
    case 'download': return `文件：${v}`
    default: return v
  }
}

// 详情浮层（组件内自管，纯只读）
const detailVisible = ref(false)
const detailStep = ref(null)
const techOpen = ref([])  // #76：技术细节默认收起
const openDetail = (step) => {
  detailStep.value = step
  techOpen.value = []  // 每次打开复位为收起
  detailVisible.value = true
}

// 卡片主体点击：先 emit select-step（US-VIEW-02 源码对照联动）；
// 对照面板开着（selectOnly）时不再弹详情（避免遮挡联动），关闭时照旧开只读详情
const handleCardClick = (step) => {
  emit('select-step', step)
  if (!props.selectOnly) openDetail(step)
}

const extraSummary = (step) => {
  const extra = step.extra || {}
  const keys = Object.keys(extra)
  if (!keys.length) return '-'
  return keys
    .map((k) => `${k}: ${typeof extra[k] === 'object' ? JSON.stringify(extra[k]) : extra[k]}`)
    .join('，')
}
</script>

<style scoped>
.step-cards { display: grid; grid-template-columns: repeat(auto-fill, minmax(280px, 1fr)); gap: 12px; }
.step-card {
  border: 1px solid var(--ui-line); border-radius: 6px; padding: 10px 12px;
  cursor: pointer; background: var(--ui-surface);
  transition: border-color 0.2s, box-shadow 0.2s;
}
.step-card:hover { border-color: var(--ui-primary); box-shadow: 0 2px 8px color-mix(in srgb, var(--ui-primary) 15%, transparent); }
.step-card.is-cursor { border-color: var(--ui-warning); }
/* US-VIEW-02：源码对照选中卡片（浅蓝边 + 浅蓝底，与表格选中行同观感） */
.step-card.is-selected { border-color: var(--ui-primary); background: var(--ui-tint); }
.step-card-head { display: flex; align-items: center; gap: 6px; }
.step-seq { color: var(--ui-muted); font-size: 12px; }
.step-action-icon { color: var(--ui-primary); }
.step-action-name { flex: 1; font-weight: 600; font-size: 13px; color: var(--ui-text); }
.step-summary {
  margin-top: 6px; font-size: 12px; color: var(--ui-muted);
  overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
}
.step-badges { margin-top: 8px; display: flex; align-items: center; gap: 6px; flex-wrap: wrap; }
.step-badges:empty { display: none; }  /* 角标渐进呈现：无数据不占位 */
.debug-ok-icon { color: var(--ui-success); }
.debug-fail-icon { color: var(--ui-danger); }
.debug-cursor-dot { width: 8px; height: 8px; border-radius: 50%; background: var(--ui-warning); box-shadow: 0 0 4px var(--ui-warning); }
.detail-row { display: flex; gap: 12px; padding: 4px 0; font-size: 13px; }
.detail-row label { width: 96px; flex-shrink: 0; color: var(--ui-muted); text-align: right; }
.mono { font-family: Consolas, Monaco, monospace; word-break: break-all; }
.locator-item { padding: 2px 0; }

/* ── 深色覆盖（html.dark）：面/字/边走 glass token，半透明高亮用 token color-mix ── */
/* #409eff（EP primary）图标在深色下可读且与 EP dark 主色一致，不覆盖 */
html.dark .step-card { background: var(--surface); border-color: var(--border); }
html.dark .step-card:hover { border-color: var(--accent); box-shadow: 0 2px 8px rgba(0, 0, 0, 0.35); }
html.dark .step-card.is-cursor { border-color: var(--warn); }
html.dark .step-card.is-selected {
  border-color: var(--accent);
  background: color-mix(in srgb, var(--accent) 14%, transparent);
}
html.dark .step-seq { color: var(--meta); }
html.dark .step-action-name { color: var(--fg); }
html.dark .step-summary { color: var(--muted); }
html.dark .debug-ok-icon { color: var(--success); }
html.dark .debug-fail-icon { color: var(--danger); }
html.dark .debug-cursor-dot { background: var(--warn); box-shadow: 0 0 4px var(--warn); }
html.dark .detail-row label { color: var(--meta); }
</style>
