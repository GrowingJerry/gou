<script setup>
// Two ruled surfaces. Moving the Bézier control points across the width
// turns the lines through the fold without animating a particle system.
const strands = Array.from({ length: 90 }, (_, i) => i / 89)
const sweep = t => `M -30 ${226 - 102*t} C 175 ${245 + 87*t} ${200+84*t} ${-85+190*t} 421 ${68+106*t} S 630 ${165-210*t} 755 ${-70+146*t}`
const fold = t => `M 5 ${248-53*t} C ${200-64*t} ${270-30*t} ${217+35*t} ${56+63*t} 385 ${126+89*t} S 578 ${262-270*t} 750 ${54+10*t}`
</script>

<template>
  <svg class="ribbon" viewBox="0 0 700 260" preserveAspectRatio="none" aria-hidden="true">
    <defs>
      <linearGradient id="spectrum" x1="0" x2="1" y1=".55" y2=".35">
        <stop stop-color="#87d9ff" stop-opacity="0"/>
        <stop offset=".24" stop-color="#4acaff"/>
        <stop offset=".43" stop-color="#2979f8"/>
        <stop offset=".58" stop-color="#7554ee"/>
        <stop offset=".72" stop-color="#a889ff"/>
        <stop offset=".84" stop-color="#fff"/>
        <stop offset="1" stop-color="#588bff"/>
      </linearGradient>
      <linearGradient id="reflection" x1="0" y1=".65" x2="1" y2=".25">
        <stop stop-color="white" stop-opacity="0"/>
        <stop offset=".35" stop-color="#fff"/>
        <stop offset=".57" stop-color="#60cdff"/>
        <stop offset=".79" stop-color="#2c5dee"/>
        <stop offset="1" stop-color="#bd9aff"/>
      </linearGradient>
    </defs>
    <g fill="none" stroke="url(#spectrum)">
      <path v-for="t in strands" :key="t" :d="sweep(t)" :opacity=".16 + .73 * (1-t)**3" :stroke-width="1.1 + t"/>
    </g>
    <g fill="none" stroke="url(#reflection)">
      <path v-for="t in strands" :key="t" :d="fold(t)" :opacity=".23 + .69 * t**2" stroke-width="1.5"/>
    </g>
    <g fill="none" stroke="white" opacity=".88">
      <path :d="sweep(0)" stroke-width="2"/>
      <path :d="fold(0)" stroke-width="2"/>
      <path :d="fold(.8)"/>
      <path :d="sweep(.95)" stroke-dasharray="1 5" stroke-width="2"/>
    </g>
  </svg>
</template>
