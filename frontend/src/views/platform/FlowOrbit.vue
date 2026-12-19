<script setup>
import { useId } from 'vue'

defineProps({ value: Number, text: String, label: String })
const id = useId()
</script>

<template>
  <svg viewBox="-60 -60 120 120" aria-hidden="true" class="flow-orbit">
    <defs>
      <linearGradient :id="id" x1="0" y1="0" x2=".7" y2="1">
        <stop stop-color="#445af0"/><stop offset=".6" stop-color="#182c87"/><stop offset="1" stop-color="#3632ab"/>
      </linearGradient>
    </defs>
    <g class="rings" fill="none" stroke="#77acff">
      <ellipse rx="59" ry="26" transform="rotate(-28)" />
      <ellipse rx="58" ry="30" transform="rotate(38)" />
      <circle cx="50" cy="-14" r="3" fill="#51f1fc"/>
      <circle cx="-42" cy="-30" r="3" fill="#6569ff"/>
    </g>
    <circle r="43" :fill="'url(#' + id + ')'" />
    <g transform="rotate(-90)">
      <circle r="37" fill="none" stroke="#ffffff44" stroke-width="4"/>
      <circle class="arc" r="37" fill="none" stroke="var(--signal,#52d9ff)" stroke-width="4" pathLength="100"
        stroke-dasharray="100" :style="{ strokeDashoffset:100-value }"/>
    </g>
    <g :key="text ?? value" class="digits" text-anchor="middle" fill="white">
      <text y="3" font-size="21" font-weight="650">{{ text ?? value + '%' }}</text>
      <text y="18" font-size="10" fill="#e2ecff">{{ label }}</text>
    </g>
  </svg>
</template>

<style scoped>
.flow-orbit { display:block; filter:drop-shadow(0 6px 7px #1e427524); }
@media(prefers-reduced-motion:no-preference) {
  .arc { animation:sweep .78s var(--ui-ease); transition:stroke-dashoffset .45s var(--ui-ease); }
  .rings { animation:lock .85s var(--ui-ease); }
  .digits { animation:ui-enter .35s var(--ui-ease); }
}
@keyframes sweep { from { stroke-dashoffset:100; } }
@keyframes lock { from { transform:rotate(-48deg); opacity:.2; } }
</style>
