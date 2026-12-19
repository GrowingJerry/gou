<script setup>
import { computed, useId } from 'vue'

const props = defineProps({ value: { type:Number, required:true }, total: { type:Number, required:true } })
const id = useId()
const percent = computed(() => props.total > 0 ? Math.max(0, Math.min(100, 100 * props.value / props.total)) : 0)
</script>

<template>
  <span class="metric-dial">
    <svg viewBox="0 0 100 100" aria-hidden="true">
      <defs>
        <linearGradient :id="id" x1="0" y1=".1" x2="1" y2=".85">
          <stop stop-color="var(--dial-start,#51bcee)"/>
          <stop offset=".55" stop-color="var(--dial-mid,#175be5)"/>
          <stop offset="1" stop-color="var(--dial-end,#8451ee)"/>
        </linearGradient>
      </defs>
      <circle cx="50" cy="50" r="39" stroke="var(--ui-line)" stroke-width="9"/>
      <circle v-if="percent" class="metric-fill" cx="50" cy="50" r="39" transform="rotate(-90 50 50)"
        pathLength="100" :stroke="'url(#' + id + ')'" stroke-width="9" stroke-dasharray="100"
        :stroke-dashoffset="100 - percent" stroke-linecap="round"/>
    </svg>
    <b :key="value">{{ value }}</b>
  </span>
</template>

<style scoped>
.metric-dial { display:grid; place-items:center; width:var(--dial-size,82px); aspect-ratio:1; position:relative; flex:none; }
.metric-dial svg { position:absolute; width:100%; height:100%; inset:0; fill:none; }
.metric-dial b { position:relative; font:660 var(--dial-font,19px)/1 var(--ui-font); color:var(--ui-text); }
@media(prefers-reduced-motion:no-preference) {
  .metric-fill { animation:dial .72s var(--ui-ease); transition:stroke-dashoffset .48s var(--ui-ease); }
  b { animation:count-in .36s var(--ui-ease); }
}
@keyframes dial { from { stroke-dashoffset:100; } }
@keyframes count-in { from { transform:translateY(5px); opacity:.35; } }
</style>
