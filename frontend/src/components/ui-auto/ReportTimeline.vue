<template>
  <!-- US-REPORT-01 只读时间线：左轴节点（ok 绿 / fail 红）+ 行摘要 + hover 快速预览 + 点选详情 + 关键词过滤 -->
  <div class="report-timeline">
    <!-- 过滤工具条：action+target+result 大小写不敏感包含匹配；未命中保留全貌不删数据 -->
    <div class="timeline-toolbar">
      <el-input
        v-model="keyword"
        class="filter-input"
        size="small"
        clearable
        placeholder="过滤：动作 / 目标 / 结果"
      >
        <template #prefix><el-icon><Search /></el-icon></template>
      </el-input>
      <template v-if="keyword">
        <span v-if="hits.length" class="hit-counter">{{ hitCursor + 1 }}/{{ hits.length }}</span>
        <span v-else class="no-hit-tip">无命中</span>
        <el-button size="small" :disabled="!hits.length" @click="jumpHit(-1)">上一个</el-button>
        <el-button size="small" :disabled="!hits.length" @click="jumpHit(1)">下一个</el-button>
      </template>
    </div>

    <!-- 垂直时间线 -->
    <div ref="bodyRef" class="timeline-body">
      <div
        v-for="(step, i) in steps"
        :key="step.seq"
        class="timeline-row"
        :class="{
          'is-hit': hitSet.has(i),
          'is-active-hit': hits.length > 0 && hits[hitCursor] === i,
          'is-selected': selectedIndex === i,
        }"
      >
        <div
          class="node-cell"
          @mouseenter="hoverIndex = i"
          @mouseleave="hoverIndex = null"
          @click="selectStep(i)"
        >
          <span class="node-dot" :class="step.ok ? 'dot-ok' : 'dot-fail'"></span>
          <span v-if="i < steps.length - 1" class="node-line"></span>
          <!-- hover 快速预览：result 全文 + 该步截图缩略图（无图不显示） -->
          <div v-if="hoverIndex === i" class="node-popover" @click.stop>
            <div class="popover-result">{{ step.result || '（无结果）' }}</div>
            <!-- #91-C：组内非首行默认折叠，标「同上」后可点行内标签展开 -->
            <div v-if="isCollapsedSame(step)" class="popover-same">同上 ⤴（组内同画面，已折叠）</div>
            <!-- #78 BR-10：缩略图 hover 放大浮层（.zoom-clone fixed 视口定位脱流，不挤压布局、不被滚容裁剪） -->
            <div
              v-else-if="step.screenshot"
              class="zoom-wrap"
              :class="{ 'is-zoomed': zoomKey === 'popover' }"
              @mouseenter="openZoom('popover', $event.currentTarget)"
              @mouseleave="closeZoom"
            >
              <img
                :src="shotUrl(step.screenshot)"
                class="popover-shot"
                loading="lazy"
                alt="步骤截图"
                title="点击放大查看"
                tabindex="0"
                @click.stop="openShotViewer(shotUrl(step.screenshot))"
                @keydown.enter.stop="openShotViewer(shotUrl(step.screenshot))"
              />
              <div
                class="zoom-clone"
                :style="{ backgroundImage: `url('${shotUrl(step.screenshot)}')`, ...zoomCloneStyle }"
                aria-hidden="true"
              ></div>
            </div>
          </div>
        </div>
        <div class="row-content" @click="selectStep(i)">
          <span class="step-seq">#{{ step.seq }}</span>
          <el-tag
            v-if="step.group && step.group.head && !isFailureStep(step)"
            size="small"
            type="info"
            effect="plain"
            class="group-tag"
            :title="groupTip(step)"
          >同画面 ×{{ step.group.size }}</el-tag>
          <span
            v-else-if="step.group && !isFailureStep(step)"
            class="group-tag same-tag"
            role="button"
            tabindex="0"
            title="与组内首步同一画面，点击展开截图"
            @click.stop="toggleExpanded(step)"
          >同上 ⤴</span>
          <el-tag size="small" effect="plain" class="action-tag" :title="step.action_label || step.action">{{ step.action_label || step.action }}</el-tag>
          <!-- US-ELEM-04 V2：人话描述优先（locator_desc 与步骤编辑器同源于 report_labels），
               「自定义定位」降级回原始 target（open 步 URL 直读更可读），title 保留技术值 -->
          <span class="step-target" :title="step.target">{{ truncate(targetDisplay(step), 32) }}</span>
          <span class="step-result" :class="resultClass(step)" :title="step.result">
            {{ truncate(step.result, 32) }}
          </span>
          <span class="step-time">{{ step.time || '-' }}</span>
          <span v-if="i > 0 && deltaSeconds(i) !== null" class="step-delta">+{{ deltaSeconds(i) }}s</span>
        </div>
      </div>
    </div>

    <!-- 点选详情面板：前后截图对照（上一步=执行前 / 本步=执行后）+ 全字段 -->
    <div v-if="selectedStep" class="step-detail">
      <div class="detail-shots">
        <div class="shot-box">
          <div class="shot-label">执行前</div>
          <!-- #78 BR-10：.shot-img hover 放大浮层（同 .zoom-wrap 机制） -->
          <div
            v-if="prevScreenshot"
            class="zoom-wrap"
            :class="{ 'is-zoomed': zoomKey === 'before' }"
            @mouseenter="openZoom('before', $event.currentTarget)"
            @mouseleave="closeZoom"
          >
            <img
              :src="shotUrl(prevScreenshot)"
              class="shot-img"
              loading="lazy"
              alt="执行前截图"
              title="点击放大查看"
              tabindex="0"
              @click.stop="openShotViewer(shotUrl(prevScreenshot))"
              @keydown.enter.stop="openShotViewer(shotUrl(prevScreenshot))"
            />
            <div
              class="zoom-clone"
              :style="{ backgroundImage: `url('${shotUrl(prevScreenshot)}')`, ...zoomCloneStyle }"
              aria-hidden="true"
            ></div>
          </div>
          <div v-else class="shot-placeholder">无截图</div>
        </div>
        <div class="shot-box">
          <div class="shot-label">执行后</div>
          <div v-if="selectedSameCollapsed" class="shot-placeholder same-placeholder">
            <span>同上 ⤴</span>
            <el-button link type="primary" size="small" @click="toggleExpanded(selectedStep)">
              展开截图
            </el-button>
          </div>
          <div
            v-else-if="selectedStep.screenshot"
            class="zoom-wrap"
            :class="{ 'is-zoomed': zoomKey === 'after' }"
            @mouseenter="openZoom('after', $event.currentTarget)"
            @mouseleave="closeZoom"
          >
            <img
              :src="shotUrl(selectedStep.screenshot)"
              class="shot-img"
              loading="lazy"
              alt="执行后截图"
              title="点击放大查看"
              tabindex="0"
              @click.stop="openShotViewer(shotUrl(selectedStep.screenshot))"
              @keydown.enter.stop="openShotViewer(shotUrl(selectedStep.screenshot))"
            />
            <div
              class="zoom-clone"
              :style="{ backgroundImage: `url('${shotUrl(selectedStep.screenshot)}')`, ...zoomCloneStyle }"
              aria-hidden="true"
            ></div>
          </div>
          <div v-else class="shot-placeholder">无截图</div>
        </div>
      </div>
      <div class="detail-fields">
        <div class="detail-row"><label>动作</label><span>{{ selectedStep.action_label || selectedStep.action || '-' }}</span></div>
        <!-- US-ELEM-04 V2：元素名/人话描述行（report_labels enrich 同源字段，无则回退 '-'） -->
        <div class="detail-row"><label>元素</label><span>{{ selectedStep.locator_desc || '-' }}</span></div>
        <div class="detail-row"><label>目标</label><span class="mono">{{ selectedStep.target || '-' }}</span></div>
        <div class="detail-row"><label>结果</label><span>{{ selectedStep.result || '-' }}</span></div>
        <div class="detail-row"><label>时间</label><span>{{ selectedStep.time || '-' }}</span></div>
      </div>
    </div>
    <teleport to="body">
      <el-image-viewer
        v-if="shotViewerUrl"
        :url-list="[shotViewerUrl]"
        @close="shotViewerUrl = ''"
      />
    </teleport>
  </div>
</template>

<script setup>
import { computed, ref, watch } from 'vue'
import { Search } from '@element-plus/icons-vue'

const props = defineProps({
  steps: { type: Array, default: () => [] },
  reportId: { type: [Number, String], required: true },
})

// 截图 URL：服务端落盘路径只取 basename 拼只读端点（后端再校验防目录穿越）
const basename = (p) => String(p || '').split(/[\\/]/).pop()
const shotUrl = (p) => `/api/v1/ui/reports/${props.reportId}/screenshots/${basename(p)}`
const shotViewerUrl = ref('')
const openShotViewer = (url) => { shotViewerUrl.value = url }

const truncate = (s, n) => {
  const str = String(s ?? '')
  return str.length > n ? `${str.slice(0, n)}…` : str
}

// US-ELEM-04 V2：行内目标位优先显示人话描述（report_labels enrich 的 locator_desc）；
// 规则覆盖不了的「自定义定位」（locator_describe.FALLBACK 口径）降级回原始 target
const LOCATOR_DESC_FALLBACK = '自定义定位'
const targetDisplay = (step) => {
  const desc = String(step?.locator_desc || '').trim()
  return desc && desc !== LOCATOR_DESC_FALLBACK ? desc : step?.target
}

// US-FAULT-01：「失败-已继续」前缀 = 失败但已续跑 → 橙色第三类（与红色 result-fail 互斥）
const isContinuedResult = (r) => String(r || '').startsWith('失败-已继续')
const resultClass = (step) => ({
  'result-continued': isContinuedResult(step.result),
  'result-fail': !step.ok && !isContinuedResult(step.result),
})

// 与上一步耗时差（time 为 HH:MM:SS，差值秒数；首步/无法解析不显示）
const toSeconds = (t) => {
  const m = String(t || '').match(/(\d+):(\d+):(\d+)/)
  return m ? Number(m[1]) * 3600 + Number(m[2]) * 60 + Number(m[3]) : null
}
const deltaSeconds = (i) => {
  const cur = toSeconds(props.steps[i]?.time)
  const prev = toSeconds(props.steps[i - 1]?.time)
  return cur === null || prev === null ? null : Math.max(0, cur - prev)
}

// #91-C：同画面折叠（组内非首行默认「同上 ⤴」，点击标签展开该步截图）
// 失败行即使被错误标记也强制独立展示（失败证据零稀释，服务端已保证不标记）
const expandedSeq = ref(new Set())
const isFailureStep = (step) => String(step?.result || '').startsWith('失败')
const isCollapsedSame = (step) => !isFailureStep(step) && Boolean(step?.group)
  && !step.group.head && !expandedSeq.value.has(step.seq)
const toggleExpanded = (step) => {
  if (!step || !step.group || step.group.head) return
  const next = new Set(expandedSeq.value)
  if (next.has(step.seq)) next.delete(step.seq)
  else next.add(step.seq)
  expandedSeq.value = next
}
const groupTip = (step) => {
  const group = step?.group || {}
  return `步骤 ${group.start ?? step.seq}-${group.end ?? step.seq} 同画面（${group.size ?? 1} 步）`
}

// 关键词过滤：命中行高亮 + 计数（当前/总数）+ 上/下一个命中跳转（scrollIntoView 定位）
const keyword = ref('')
const hitCursor = ref(0)
const hits = computed(() => {
  const kw = keyword.value.trim().toLowerCase()
  if (!kw) return []
  return props.steps.flatMap((s, i) =>
    `${s.action ?? ''}\n${s.target ?? ''}\n${s.result ?? ''}`.toLowerCase().includes(kw) ? [i] : [])
})
const hitSet = computed(() => new Set(hits.value))
watch(hits, () => { hitCursor.value = 0 })

const bodyRef = ref(null)
const jumpHit = (dir) => {
  if (!hits.value.length) return
  hitCursor.value = (hitCursor.value + dir + hits.value.length) % hits.value.length
  const el = bodyRef.value?.querySelectorAll('.timeline-row')[hits.value[hitCursor.value]]
  if (el) el.scrollIntoView({ block: 'nearest', behavior: 'smooth' })
}

// hover 快速预览 / 点选详情
const hoverIndex = ref(null)
const selectedIndex = ref(null)
// #78 BR-10：截图 hover 放大浮层开关（'popover' | 'before' | 'after'；null=无放大）
const zoomKey = ref(null)
// P2-2：.zoom-clone 改 fixed 视口定位——原 absolute 位于 .timeline-wrapper 等 overflow:auto
// 祖先内，scale 2.2 后边缘行被滚容裁剪。hover 时取 wrap 视口矩形，中心+尺寸内联注入副本；
// 关闭只清 zoomKey 保留 zoomRect，副本原地完成淡出，不跳变
const zoomRect = ref(null)
const zoomCloneStyle = computed(() => zoomRect.value || {})
const openZoom = (key, el) => {
  const rect = el?.getBoundingClientRect?.()
  if (rect) {
    zoomRect.value = {
      left: `${rect.left + rect.width / 2}px`,
      top: `${rect.top + rect.height / 2}px`,
      width: `${rect.width}px`,
      height: `${rect.height}px`,
    }
  }
  zoomKey.value = key
}
const closeZoom = () => { zoomKey.value = null }
const selectStep = (i) => { selectedIndex.value = i }
const selectedStep = computed(() =>
  (selectedIndex.value === null ? null : props.steps[selectedIndex.value] || null))
const selectedSameCollapsed = computed(() => isCollapsedSame(selectedStep.value))
const prevScreenshot = computed(() =>
  (selectedIndex.value > 0 ? props.steps[selectedIndex.value - 1]?.screenshot : ''))
</script>

<style scoped>
.report-timeline {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

/* 过滤工具条 */
.timeline-toolbar {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}

.filter-input {
  width: 280px;
}

.hit-counter {
  font-size: 13px;
  color: var(--ui-text);
  font-weight: 600;
  font-variant-numeric: tabular-nums;
}

.no-hit-tip {
  font-size: 13px;
  color: var(--ui-muted);
}

/* 垂直时间线：左轴圆点 + 连接线 */
.timeline-body {
  display: flex;
  flex-direction: column;
}

.timeline-row {
  display: flex;
  align-items: stretch;
  gap: 12px;
}

.node-cell {
  position: relative;
  width: 20px;
  flex-shrink: 0;
  display: flex;
  flex-direction: column;
  align-items: center;
  padding-top: 8px;
  cursor: pointer;
}

.node-dot {
  width: 12px;
  height: 12px;
  border-radius: 50%;
  flex-shrink: 0;
  box-shadow: 0 0 0 3px var(--ui-surface);
}

.dot-ok {
  background: var(--ui-success);
}

.dot-fail {
  background: var(--ui-danger);
}

.node-line {
  width: 2px;
  flex: 1;
  background: var(--ui-line);
  margin: 2px 0;
}

/* 行内容卡 */
.row-content {
  flex: 1;
  min-width: 0;
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  padding: 6px 10px;
  margin-bottom: 8px;
  background: var(--ui-surface);
  border: 1px solid var(--ui-line);
  border-radius: 8px;
  cursor: pointer;
  transition: border-color 0.2s, box-shadow 0.2s, background 0.2s;
}

.row-content:hover {
  border-color: var(--ui-primary);
}

.timeline-row.is-selected .row-content {
  border-color: var(--ui-primary);
  box-shadow: 0 2px 8px color-mix(in srgb, var(--ui-primary) 12%, transparent);
}

/* 命中高亮：当前命中更深一档 */
.timeline-row.is-hit .row-content {
  background: var(--ui-warning-bg);
  border-color: color-mix(in srgb, var(--ui-warning) 55%, var(--ui-surface));
}

.timeline-row.is-active-hit .row-content {
  background: color-mix(in srgb, var(--ui-warning) 28%, var(--ui-warning-bg));
}

.step-seq {
  color: var(--ui-muted);
  font-size: 12px;
  font-weight: 600;
}

.action-tag {
  font-family: Consolas, Monaco, monospace;
}

/* #91-C 同画面折叠标记 */
.group-tag {
  flex-shrink: 0;
}

.group-tag.same-tag {
  cursor: pointer;
  color: var(--el-color-primary, #409eff);
  padding: 0 6px;
  border: 1px solid var(--el-border-color-light, #e4e7ed);
  border-radius: 4px;
  font-size: 12px;
  line-height: 20px;
}

.popover-same {
  color: var(--ui-muted);
  font-size: 12px;
  margin-top: 4px;
}

.same-placeholder {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 6px;
}

.step-target {
  color: var(--ui-text);
  font-size: 13px;
  font-family: Consolas, Monaco, monospace;
  word-break: break-all;
}

.step-result {
  color: var(--ui-muted);
  font-size: 13px;
  word-break: break-all;
}

.result-fail {
  color: var(--ui-danger);
}

/* US-FAULT-01：失败但已续跑（「失败-已继续」前缀）橙色系 */
.result-continued {
  color: var(--ui-warning);
}

.step-time {
  margin-left: auto;
  color: var(--ui-muted);
  font-size: 12px;
  font-variant-numeric: tabular-nums;
}

.step-delta {
  color: var(--ui-primary);
  font-size: 12px;
  font-weight: 600;
  font-variant-numeric: tabular-nums;
}

/* hover 快速预览卡 */
.node-popover {
  position: absolute;
  left: 24px;
  top: 0;
  z-index: 10;
  width: 300px;
  padding: 10px;
  background: var(--ui-surface);
  border: 1px solid var(--ui-line);
  border-radius: 8px;
  box-shadow: 0 8px 24px rgba(15, 35, 80, 0.12);
  cursor: default;
}

.popover-result {
  font-size: 12px;
  color: var(--ui-text);
  word-break: break-all;
}

.popover-result:not(:last-child) {
  margin-bottom: 8px;
}

.popover-shot {
  width: 100%;
  display: block;
  border: 1px solid var(--ui-line);
  border-radius: 4px;
}

/* 点选详情面板 */
.step-detail {
  padding: 12px;
  background: var(--ui-subtle);
  border: 1px solid var(--ui-line);
  border-radius: 8px;
}

.detail-shots {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 12px;
  margin-bottom: 10px;
}

.shot-box {
  padding: 8px;
  background: var(--ui-surface);
  border: 1px solid var(--ui-line);
  border-radius: 6px;
}

.shot-label {
  margin-bottom: 6px;
  font-size: 12px;
  color: var(--ui-muted);
}

.shot-img {
  width: 100%;
  max-height: 240px;
  object-fit: contain;
  display: block;
  border-radius: 4px;
}

/* #78 BR-10：hover 悬停放大——原图不动；.zoom-clone 为 bg 副本浮层，自中心 scale 2.2 放大，
   脱流不挤压布局；pointer-events:none 防浮层自遮挡闪烁。
   P2-2：fixed 视口定位（原 absolute 会被 .timeline-wrapper 等 overflow:auto 祖先裁剪）；
   left/top/width/height 由 JS 按 wrap 视口矩形内联注入，此处仅给隐藏态兜底值。
   截图保持原始浅色，不施加任何 filter/重着色（BR-5）。
   prefers-reduced-motion：glass.css 全局规则已把过渡压至 0.01ms，下方再显式兜底无过渡 */
.zoom-wrap {
  position: relative;
  cursor: zoom-in;
}

.zoom-clone {
  position: fixed;
  left: 0;
  top: 0;
  width: 0;
  height: 0;
  background-color: #fff;
  background-repeat: no-repeat;
  background-position: center;
  background-size: contain;
  border: 1px solid #d7e2f5;
  border-radius: 6px;
  box-shadow: 0 12px 32px rgba(15, 35, 80, 0.22);
  transform: translate(-50%, -50%) scale(1);
  opacity: 0;
  visibility: hidden;
  pointer-events: none;
  z-index: 60;
  transition: opacity 0.18s ease, transform 0.18s ease, visibility 0.18s;
}

.zoom-wrap.is-zoomed .zoom-clone {
  opacity: 1;
  visibility: visible;
  transform: translate(-50%, -50%) scale(2.2);
}

/* P2-2：reduced-motion 下放大无过渡（glass.css 全局压缩之外的显式兜底） */
@media (prefers-reduced-motion: reduce) {
  .zoom-clone {
    transition: none;
  }
}

.shot-placeholder {
  height: 120px;
  display: flex;
  align-items: center;
  justify-content: center;
  font-size: 13px;
  color: var(--ui-muted);
  background: var(--ui-subtle);
  border-radius: 4px;
}

.detail-fields .detail-row {
  display: flex;
  gap: 12px;
  padding: 3px 0;
  font-size: 13px;
}

.detail-row label {
  width: 48px;
  flex-shrink: 0;
  color: var(--ui-muted);
  text-align: right;
}

.mono {
  font-family: Consolas, Monaco, monospace;
  word-break: break-all;
}

/* ══════════════ 深色覆盖（W5 方案 B：仅追加 html.dark 段，浅色现状零改动；
   颜色一律引 glass token；命中高亮浅黄底用 --warn 半透明派生） ══════════════ */
html.dark .hit-counter {
  color: var(--fg);
}

html.dark .no-hit-tip {
  color: var(--muted);
}

/* 节点：白光圈 → 深色面圈（遮连线用）；ok/fail 圆点翻深色 token */
html.dark .node-dot {
  box-shadow: 0 0 0 3px var(--surface);
}

html.dark .dot-ok {
  background: var(--success);
}

html.dark .dot-fail {
  background: var(--danger);
}

html.dark .node-line {
  background: var(--border);
}

/* 行内容卡：白底浅边 → 深色面 */
html.dark .row-content {
  background: var(--surface);
  border-color: var(--border-soft);
}

html.dark .row-content:hover {
  border-color: color-mix(in oklab, var(--accent), transparent 40%);
}

html.dark .timeline-row.is-selected .row-content {
  border-color: var(--el-color-primary);
}

/* 命中高亮：浅黄底 → warn 深色半透明底（当前命中更深一档保持不变） */
html.dark .timeline-row.is-hit .row-content {
  background: color-mix(in oklab, var(--warn), transparent 88%);
  border-color: color-mix(in oklab, var(--warn), transparent 55%);
}

html.dark .timeline-row.is-active-hit .row-content {
  background: color-mix(in oklab, var(--warn), transparent 78%);
}

html.dark .step-seq,
html.dark .step-time,
html.dark .shot-label,
html.dark .detail-row label {
  color: var(--muted);
}

html.dark .step-target {
  color: var(--fg);
}

html.dark .step-result {
  color: var(--fg-2);
}

html.dark .result-fail {
  color: var(--danger);
}

html.dark .result-continued {
  color: var(--warn);
}

html.dark .step-delta {
  color: var(--el-color-primary);
}

/* hover 快速预览卡 / 点选详情面板 / 放大浮层 */
html.dark .node-popover {
  background: var(--surface);
  border-color: var(--border);
  box-shadow: var(--glass-shadow);
}

html.dark .popover-result {
  color: var(--fg);
}

html.dark .popover-shot {
  border-color: var(--border-soft);
}

html.dark .step-detail {
  background: var(--surface);
  border-color: var(--border);
}

html.dark .shot-box {
  background: var(--bg);
  border-color: var(--border-soft);
}

html.dark .zoom-clone {
  background-color: var(--surface);
  border-color: var(--border);
  box-shadow: var(--glass-shadow);
}

html.dark .shot-placeholder {
  color: var(--muted);
  background: var(--surface-warm);
}
</style>
