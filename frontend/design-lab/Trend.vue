<script setup>
import { computed, ref } from 'vue'

const props = defineProps({ days: { type: Array, required: true } })
const active = ref(6)
const points = computed(() => props.days.map((n, i) => [i * 50 + 5, 94 - n * 8.6]))
const curve = computed(() => points.value.reduce((d, [x, y], i, arr) => {
  if (!i) return 'M' + x + ' ' + y
  return d + ' C' + (x - 25) + ' ' + arr[i-1][1] + ' ' + (x - 25) + ' ' + y + ' ' + x + ' ' + y
}, ''))
</script>

<template>
  <section class="trend" aria-label="近七日任务完成量">
    <div class="between">
      <strong>任务完成趋势</strong>
      <span class="readout">12/{{ 12 + active }}　<b>{{ days[active] }}</b> 项</span>
    </div>
    <div class="plot">
      <svg viewBox="0 0 310 96" preserveAspectRatio="none" aria-hidden="true">
        <defs>
          <linearGradient id="area" x2="0" y2="1">
            <stop stop-color="#5485ff" stop-opacity=".35"/>
            <stop offset="1" stop-color="#86baff" stop-opacity=".02"/>
          </linearGradient>
        </defs>
        <path d="M0 14H310 M0 54H310 M0 94H310" stroke="#dce5f4" stroke-dasharray="3 4"/>
        <path :d="curve + ' V96 H5 Z'" fill="url(#area)"/>
        <path class="curve" :d="curve" fill="none" stroke="#3769ed" stroke-width="3" pathLength="1"/>
      </svg>
      <button v-for="([x,y],i) in points" :key="i" :style="{ left: x/3.1 + '%', '--level': y/.96+'%' }"
        :class="{ chosen: active === i }" :aria-label="`12月${12+i}日完成${days[i]}项`"
        @focus="active=i" @pointerenter="active=i" @click="active=i">
        <span>12/{{ i+12 }}</span>
      </button>
    </div>
  </section>
</template>
