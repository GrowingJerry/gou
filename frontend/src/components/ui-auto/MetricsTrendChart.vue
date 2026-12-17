<template>
  <!-- US-METRICS-02：纯 SVG 通过率折线（不引图表库；x 轴按档位稀疏刻度，y 轴 0-100%） -->
  <div ref="wrapRef" class="metrics-trend-chart">
    <svg
      class="trend-svg"
      viewBox="0 0 720 240"
      preserveAspectRatio="none"
      role="img"
      aria-label="通过率趋势"
      @mousemove="handleMove"
      @mouseleave="hoverIndex = null"
    >
      <!-- 网格与 y 轴刻度 -->
      <g class="trend-grid">
        <line v-for="tick in yTicks" :key="`g${tick}`" x1="40" :y1="yOf(tick)" x2="712" :y2="yOf(tick)" />
        <text v-for="tick in yTicks" :key="`t${tick}`" x="34" :y="yOf(tick) + 4" text-anchor="end">
          {{ tick }}%
        </text>
      </g>
      <!-- 空数据基线 -->
      <line v-if="isEmpty" class="trend-empty-line" x1="40" y1="200" x2="712" y2="200" />
      <!-- 折线 -->
      <path v-if="!isEmpty" class="trend-line" :d="linePath" />
      <circle
        v-for="(point, i) in plotted"
        v-show="!isEmpty && i === hoverIndex"
        :key="`p${i}`"
        class="trend-dot"
        :cx="point.x"
        :cy="point.y"
        r="4"
      />
      <!-- x 轴稀疏刻度 -->
      <text
        v-for="label in xLabels"
        :key="label.date"
        class="trend-x-label"
        :x="label.x"
        y="232"
        :text-anchor="label.anchor"
      >{{ label.text }}</text>
    </svg>
    <div v-if="isEmpty" class="trend-empty-text">暂无数据</div>
    <div v-if="hoverPoint" class="trend-tooltip" :style="{ left: `${hoverPoint.leftPct}%` }">
      <div class="tooltip-date">{{ hoverPoint.date }}</div>
      <div class="tooltip-value">{{ hoverPoint.pass }} / {{ hoverPoint.total }}（{{ hoverPoint.rateText }}）</div>
    </div>
  </div>
</template>

<script setup>
import { computed, ref } from 'vue'

const props = defineProps({
  points: { type: Array, default: () => [] },
  days: { type: Number, default: 30 },
})

const wrapRef = ref(null)
const hoverIndex = ref(null)

const WIDTH = 720
const LEFT = 40
const RIGHT = 712
const TOP = 20
const BOTTOM = 200

const rateOf = (point) => {
  const total = Number(point?.total) || 0
  const pass = Number(point?.pass) || 0
  return total > 0 ? pass / total : 0
}

const isEmpty = computed(() => !props.points.length
  || props.points.every((point) => !(Number(point?.total) > 0)))

const yOf = (percent) => BOTTOM - (Number(percent) / 100) * (BOTTOM - TOP)

const xOf = (index) => {
  const count = props.points.length
  if (count <= 1) return (LEFT + RIGHT) / 2
  return LEFT + (index / (count - 1)) * (RIGHT - LEFT)
}

const plotted = computed(() => props.points.map((point, index) => {
  const rate = rateOf(point) * 100
  return {
    x: Number(xOf(index).toFixed(2)),
    y: Number(yOf(rate).toFixed(2)),
    rate,
    date: point.date,
    pass: Number(point.pass) || 0,
    total: Number(point.total) || 0,
  }
}))

const linePath = computed(() => plotted.value
  .map((point, index) => `${index === 0 ? 'M' : 'L'}${point.x},${point.y}`)
  .join(' '))

const yTicks = [0, 50, 100]
// 两端刻度改锚点，避免首/末日期文字超出 viewBox 被裁
const anchorOf = (x) => (x <= LEFT + 4 ? 'start' : (x >= RIGHT - 4 ? 'end' : 'middle'))
const xLabels = computed(() => {
  const count = props.points.length
  if (!count) return []
  const step = props.days >= 90 ? 15 : (props.days >= 30 ? 5 : 1)
  const labels = []
  for (let i = 0; i < count; i += step) {
    const x = Number(xOf(i).toFixed(2))
    labels.push({
      date: props.points[i].date,
      x,
      anchor: anchorOf(x),
      text: String(props.points[i].date || '').slice(5),
    })
  }
  if (labels[labels.length - 1]?.date !== props.points[count - 1].date) {
    const x = Number(xOf(count - 1).toFixed(2))
    labels.push({
      date: props.points[count - 1].date,
      x,
      anchor: 'end',
      text: String(props.points[count - 1].date || '').slice(5),
    })
  }
  return labels
})

const hoverPoint = computed(() => {
  const index = hoverIndex.value
  if (index === null) return null
  const point = plotted.value[index]
  if (!point) return null
  return {
    ...point,
    rateText: `${point.rate.toFixed(1)}%`,
    leftPct: ((point.x - LEFT) / (RIGHT - LEFT)) * 100,
  }
})

const handleMove = (event) => {
  const count = props.points.length
  if (!count) return
  const rect = event.currentTarget.getBoundingClientRect?.()
  if (!rect || !rect.width) return
  const ratio = Math.min(1, Math.max(0, (event.clientX - rect.left) / rect.width))
  const viewX = LEFT + ratio * (RIGHT - LEFT)
  let nearest = 0
  let best = Infinity
  plotted.value.forEach((point, index) => {
    const diff = Math.abs(point.x - viewX)
    if (diff < best) {
      best = diff
      nearest = index
    }
  })
  hoverIndex.value = nearest
}
</script>

<style scoped>
.metrics-trend-chart {
  position: relative;
  width: 100%;
}

.trend-svg {
  width: 100%;
  height: 240px;
  display: block;
}

.trend-grid line {
  stroke: var(--el-border-color-lighter, #ebeef5);
  stroke-width: 1;
}

.trend-grid text,
.trend-x-label {
  fill: var(--el-text-color-secondary, #909399);
  font-size: 11px;
}

.trend-line {
  fill: none;
  stroke: var(--el-color-primary, #409eff);
  stroke-width: 2;
  stroke-linejoin: round;
}

.trend-dot {
  fill: var(--el-color-primary, #409eff);
  stroke: #fff;
  stroke-width: 2;
}

.trend-empty-line {
  stroke: var(--el-border-color, #dcdfe6);
  stroke-dasharray: 6 4;
}

.trend-empty-text {
  position: absolute;
  left: 50%;
  top: 45%;
  transform: translate(-50%, -50%);
  color: var(--el-text-color-secondary, #909399);
  font-size: 13px;
}

.trend-tooltip {
  position: absolute;
  top: 8px;
  transform: translateX(-50%);
  background: var(--el-bg-color-overlay, rgba(255, 255, 255, 0.96));
  border: 1px solid var(--el-border-color-light, #e4e7ed);
  border-radius: 6px;
  padding: 6px 10px;
  font-size: 12px;
  pointer-events: none;
  box-shadow: 0 2px 8px rgba(0, 0, 0, 0.12);
  white-space: nowrap;
}

.tooltip-date {
  color: var(--el-text-color-secondary, #909399);
}

.tooltip-value {
  color: var(--el-text-color-primary, #303133);
  font-weight: 600;
}
</style>
