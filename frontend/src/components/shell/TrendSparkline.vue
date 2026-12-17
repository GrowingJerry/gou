<template>
  <svg
    class="trend-sparkline"
    viewBox="0 0 240 72"
    role="img"
    :aria-label="summaryText"
  >
    <title>{{ summaryText }}</title>
    <template v-if="days.length">
      <g v-for="day in bars" :key="`b-${day.key}`" class="spark-day">
        <title>{{ day.title }}</title>
        <rect
          class="spark-bar"
          :x="day.x"
          :y="day.y"
          :width="BAR_WIDTH"
          :height="day.height"
          rx="1.5"
        />
      </g>
      <polyline
        v-for="(segment, index) in lineSegments"
        :key="`l-${index}`"
        class="spark-line"
        :points="segment"
      />
      <circle
        v-for="day in dots"
        :key="`d-${day.key}`"
        class="spark-dot"
        :cx="day.x"
        :cy="day.y"
        r="2"
      />
    </template>
    <text v-else class="spark-empty" x="120" y="40" text-anchor="middle">暂无趋势数据</text>
  </svg>
</template>

<script setup>
import { computed } from 'vue'

const props = defineProps({
  points: { type: Array, default: () => [] },
})

const WIDTH = 240
const PAD_X = 6
const TOP = 10
const BASELINE = 62
const BAR_WIDTH = 12

const num = (value) => {
  const parsed = Number(value)
  return Number.isFinite(parsed) ? parsed : 0
}

const days = computed(() => props.points.map((point, index) => ({
  key: `${point?.date || index}-${index}`,
  date: point?.date || '',
  pass: num(point?.pass_count),
  total: num(point?.total_count),
  activity: num(point?.activity_count),
})))

const totals = computed(() => days.value.reduce((sum, day) => ({
  activity: sum.activity + day.activity,
  pass: sum.pass + day.pass,
  total: sum.total + day.total,
}), { activity: 0, pass: 0, total: 0 }))

const summaryText = computed(() => {
  const { activity, pass, total } = totals.value
  if (!days.value.length || !activity) return '近 7 天暂无执行'
  if (!total) return `近 7 天执行 ${activity} 次，暂无终态结果`
  return `近 7 天执行 ${activity} 次，通过率 ${Math.round((pass / total) * 100)}%`
})

const slotWidth = computed(() => (WIDTH - PAD_X * 2) / Math.max(days.value.length, 1))
const centerX = (index) => PAD_X + slotWidth.value * (index + 0.5)
const rateY = (day) => BASELINE - (day.total > 0 ? (day.pass / day.total) * (BASELINE - TOP) : 0)

const maxActivity = computed(() => Math.max(1, ...days.value.map((day) => day.activity)))

const bars = computed(() => days.value.map((day, index) => {
  const height = day.activity > 0
    ? Math.max(2, (day.activity / maxActivity.value) * (BASELINE - TOP))
    : 0
  return {
    key: day.key,
    x: Number((centerX(index) - BAR_WIDTH / 2).toFixed(2)),
    y: Number((BASELINE - height).toFixed(2)),
    height: Number(height.toFixed(2)),
    title: `${day.date || '当日'} 执行 ${day.activity} 次${day.total > 0 ? `，通过 ${day.pass}/${day.total}` : '，无终态结果'}`,
  }
}))

const dots = computed(() => days.value
  .map((day, index) => ({
    ...day,
    x: Number(centerX(index).toFixed(2)),
    y: Number(rateY(day).toFixed(2)),
  }))
  .filter((day) => day.total > 0))

// 无终态结果的日期不连线，避免把「未知」画成 0%
const lineSegments = computed(() => {
  const segments = []
  let current = []
  days.value.forEach((day, index) => {
    if (day.total > 0) {
      current.push(`${centerX(index).toFixed(2)},${rateY(day).toFixed(2)}`)
      return
    }
    if (current.length) segments.push(current)
    current = []
  })
  if (current.length) segments.push(current)
  return segments
    .filter((segment) => segment.length > 1)
    .map((segment) => segment.join(' '))
})
</script>

<style scoped>
.trend-sparkline {
  display: block;
  width: 240px;
  max-width: 100%;
  height: 72px;
}

.spark-bar {
  fill: var(--accent);
  fill-opacity: 0.18;
}

.spark-line {
  fill: none;
  stroke: var(--accent);
  stroke-width: 2;
  stroke-linecap: round;
  stroke-linejoin: round;
}

.spark-dot {
  fill: var(--fg);
}

.spark-empty {
  fill: var(--muted);
  font-size: 12px;
}
</style>
