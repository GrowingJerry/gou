<script setup>
defineProps({ value: { type: Number, default: null } })
</script>

<template>
  <svg class="layers" viewBox="0 0 360 320" aria-hidden="true">
    <defs>
      <linearGradient id="edge" x1="0" y1="0" x2="1" y2=".1">
        <stop stop-color="#174ece"/><stop offset=".08" stop-color="#e8ffff"/>
        <stop offset=".19" stop-color="#72c1ff"/><stop offset=".45" stop-color="#2763e5"/>
        <stop offset=".51" stop-color="#e2faff"/><stop offset=".55" stop-color="#8264fe"/>
        <stop offset=".92" stop-color="#464dde"/><stop offset="1" stop-color="#d0b4ff"/>
      </linearGradient>
      <linearGradient id="crystal" x2=".73" y2="1">
        <stop stop-color="#fff"/><stop offset=".35" stop-color="#96dfff"/>
        <stop offset=".69" stop-color="#5083fa"/><stop offset="1" stop-color="#c3aeff"/>
      </linearGradient>
      <linearGradient id="frost" x2=".76" y2="1">
        <stop stop-color="#d8f9ff"/><stop offset=".5" stop-color="#ffffff"/>
        <stop offset=".51" stop-color="#ecf8ff"/><stop offset="1" stop-color="#bfd9ff"/>
      </linearGradient>
      <radialGradient id="shade"><stop stop-color="#274ad4" stop-opacity=".45"/><stop offset="1" stop-color="#275dd4" stop-opacity="0"/></radialGradient>
      <path id="plate" d="M158 30 Q180 19 202 30 L307 85 Q332 98 307 112 L202 170 Q180 182 158 170 L53 112 Q28 98 53 85Z"/>
      <g id="glass">
        <path fill="url(#edge)" stroke="#fff" d="M40.5 98 V112 Q41 119 53 126 L158 184 Q180 196 202 184 L307 126 Q319 119 319.5 112 V98Z"/>
        <use href="#plate" fill="url(#crystal)" stroke="#fff" stroke-width="2"/>
        <use href="#plate" fill="none" stroke="#fff" transform="translate(10.8 6) scale(.94)" opacity=".7"/>
      </g>
    </defs>
    <ellipse cx="180" cy="253" rx="180" ry="62" fill="url(#shade)"/>
    <use href="#glass" y="95"/>
    <use href="#glass" y="48" opacity=".89"/>
    <use href="#glass"/>
    <use href="#plate" fill="url(#frost)" opacity=".91"/>
    <g transform="translate(180 100) scale(1 .56)">
      <circle r="74" fill="none" stroke="#b2cdf8" stroke-width="10"/>
      <circle r="74" fill="none" stroke="url(#edge)" stroke-width="10" stroke-linecap="round"
        transform="rotate(-90)" pathLength="100" :stroke-dasharray="(value || 0) + ' 100'"/>
      <path v-if="value != null" d="M-32 0 L-9 21 L33 -21" fill="none" stroke="#3769e9" stroke-width="13" stroke-linecap="round" stroke-linejoin="round"/>
    </g>
  </svg>
</template>
