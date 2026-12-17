<template>
  <svg
    class="pass-rate-ring"
    :class="`is-${state}`"
    viewBox="0 0 120 120"
    role="img"
    :aria-label="a11yText"
  >
    <title>{{ a11yText }}</title>
    <circle class="ring-track" cx="60" cy="60" :r="RADIUS" />
    <circle
      v-if="state === 'ready'"
      class="ring-value"
      cx="60"
      cy="60"
      :r="RADIUS"
      :stroke-dasharray="CIRCUMFERENCE"
      :stroke-dashoffset="dashOffset"
      transform="rotate(-90 60 60)"
    />
    <circle v-else-if="state === 'running'" class="ring-running" cx="60" cy="60" :r="RADIUS" />
    <text class="ring-text" x="60" y="66" text-anchor="middle">{{ centerText }}</text>
  </svg>
</template>

<script setup>
import { computed } from 'vue'

const props = defineProps({
  passCount: { type: Number, default: 0 },
  totalCount: { type: Number, default: 0 },
  activityCount: { type: Number, default: 0 },
})

const RADIUS = 52
const CIRCUMFERENCE = Number((2 * Math.PI * RADIUS).toFixed(2))

// 三态：有终态结果 → 通过率；仅有排队/执行中 → 运行中；两者皆无 → 暂无运行
const state = computed(() => {
  if (props.totalCount > 0) return 'ready'
  if (props.activityCount > 0) return 'running'
  return 'empty'
})

const percent = computed(() => (
  props.totalCount > 0 ? Math.round((props.passCount / props.totalCount) * 100) : 0
))

const centerText = computed(() => ({
  ready: `${percent.value}%`,
  running: '运行中',
  empty: '暂无运行',
}[state.value]))

const a11yText = computed(() => {
  if (state.value === 'ready') {
    return `近 7 天通过率 ${percent.value}%（${props.passCount}/${props.totalCount}）`
  }
  if (state.value === 'running') {
    return `近 7 天运行中 ${props.activityCount} 次，暂无终态结果`
  }
  return '近 7 天暂无运行'
})

const dashOffset = computed(() => Number((CIRCUMFERENCE * (1 - percent.value / 100)).toFixed(2)))
</script>

<style scoped>
.pass-rate-ring {
  display: block;
  width: 120px;
  height: 120px;
}

.ring-track {
  fill: none;
  stroke: var(--border-soft);
  stroke-width: 10;
}

.is-empty .ring-track {
  stroke: var(--border);
}

.ring-value {
  fill: none;
  stroke: var(--accent);
  stroke-width: 10;
  stroke-linecap: round;
  transition: stroke-dashoffset var(--motion-base) var(--ease-standard);
}

.ring-running {
  fill: none;
  stroke: var(--accent);
  stroke-width: 10;
  stroke-dasharray: 16 12;
  opacity: 0.55;
}

.ring-text {
  fill: var(--fg);
  font-family: var(--font-display, inherit);
  font-size: 26px;
  font-weight: 600;
}

.is-running .ring-text,
.is-empty .ring-text {
  fill: var(--muted);
  font-size: 15px;
}
</style>
