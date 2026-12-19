<script setup>
import { useId } from 'vue'

defineProps({ icon: String })
const id = useId()
const paint = key => 'url(#' + id + '-' + key + ')'
</script>

<template>
  <svg class="mini" viewBox="0 0 144 108" aria-hidden="true" stroke-linejoin="round" stroke-linecap="round">
    <defs>
      <linearGradient :id="id+'-face'" x1="0" x2=".75" y2="1">
        <stop stop-color="white"/>
        <stop offset=".32" stop-color="currentColor" stop-opacity=".24"/>
        <stop offset=".8" stop-color="currentColor" stop-opacity=".68"/>
        <stop offset="1" stop-color="currentColor"/>
      </linearGradient>
      <linearGradient :id="id+'-inner'" x1=".8" x2=".25" y2=".9">
        <stop stop-color="#89f8ff"/><stop offset=".47" stop-color="currentColor"/>
        <stop offset="1" stop-color="currentColor" stop-opacity=".48"/>
      </linearGradient>
      <linearGradient :id="id+'-rim'" y2=".3">
        <stop stop-color="currentColor"/><stop offset=".12" stop-color="white"/>
        <stop offset=".55" stop-color="currentColor"/><stop offset=".8" stop-color="white"/>
        <stop offset="1" stop-color="currentColor"/>
      </linearGradient>
      <g :id="id+'-tile'">
        <path d="M19 52L67 36Q73 34 80 36L126 52V59Q126 62 120 65L79 84Q72 87 65 84L24 65Q19 63 19 59Z" :fill="paint('rim')" />
        <path d="M23 48L65 29Q72 26 79 29L121 48Q131 53 121 57L79 76Q72 79 65 76L23 57Q14 53 23 48Z" fill="white" />
        <path d="M23 48L65 29Q72 26 79 29L121 48Q131 53 121 57L79 76Q72 79 65 76L23 57Q14 53 23 48Z"
          :fill="paint('face')" stroke="#fff" />
      </g>
    </defs>
    <g v-if="icon === 'monitor-check'" transform="matrix(1 -.24 0 1 -4 15)">
      <rect x="43" y="19" width="77" height="61" rx="11" :fill="paint('inner')" />
      <rect x="33" y="24" width="77" height="61" rx="11" :fill="paint('rim')" stroke="#fff" />
      <g class="top">
        <rect x="22" y="29" width="79" height="61" rx="11" fill="#f2faff" fill-opacity=".64"/>
        <rect x="22" y="29" width="79" height="61" rx="11" :fill="paint('face')" stroke="white" stroke-width="1.7"/>
        <path d="M24 44H100" stroke="#ffffffad"/>
        <path d="M33 37h.1m6 0h.1m6 0h.1" stroke="white" stroke-width="3.4"/>
        <path d="M55 54L75 66L55 77Z" fill="#283bd3" stroke="#283bd3" stroke-width="4"/>
        <path d="M53 52L73 64L53 75Z" fill="white" stroke="#fff" stroke-width="4"/>
      </g>
    </g>
    <g v-else-if="icon === 'braces'">
      <use :href="'#'+id+'-tile'" transform="translate(0,18)" opacity=".8"/>
      <g class="top" transform="translate(0,-2)">
        <path d="M42 16L55 10L98 20L104 74L91 80L44 67Z" :fill="paint('rim')"/>
        <path d="M42 16L91 26V80L42 68Z" :fill="paint('inner')" stroke="#fff"/>
        <path d="M44 16L55 10L102 19L91 26Z" fill="#c5e8ff" stroke="white"/>
        <path d="M64 34L58 59M48 36L39 44L48 55M75 40L84 51L75 59" transform="translate(4 1)" stroke="white" stroke-width="4.6" fill="none"/>
      </g>
    </g>
    <g v-else-if="icon === 'gauge'">
      <use :href="'#'+id+'-tile'" transform="translate(0,19)" opacity=".76"/>
      <g class="top">
        <g v-for="(h,i) in [22,42,60]" :key="h" :transform="'translate('+(31+i*26)+','+(h===42?84:73)+')'">
          <path :d="'M0 0V-'+h+'l13 -6 13 6V0L13 6Z'" :fill="paint('inner')" stroke="white" />
          <path :d="'M0 0L13 6V'+(6-h)+'L0 -'+h+'Z'" :fill="paint('face')" stroke="white"/>
          <path :d="'M0 -'+h+'l13 -6 13 6 -13 6Z'" fill="#beffff" stroke="white"/>
        </g>
      </g>
    </g>
    <g v-else>
      <use :href="'#'+id+'-tile'" transform="translate(0,17)"/>
      <use :href="'#'+id+'-tile'"/>
      <g class="top">
        <use :href="'#'+id+'-tile'" y="-18"/>
        <path d="M52 33L68 41L93 28" stroke="white" stroke-width="5" fill="none"/>
      </g>
    </g>
  </svg>
</template>

<style scoped>
.mini { width:124px; height:auto; display:block; color:var(--tone); margin-left:-10px; overflow:visible;
  filter:drop-shadow(0 10px 8px color-mix(in srgb,var(--tone) 22%,transparent)); }
@media(prefers-reduced-motion:no-preference) {
  .top { transition:translate .42s cubic-bezier(.2,.85,.18,1.45); }
  :is(a:hover,a:focus-visible) .top { translate:0 -7px; }
}
@media(max-width:600px) { .mini { width:min(90%,94px); margin-left:-6px; } }
</style>
