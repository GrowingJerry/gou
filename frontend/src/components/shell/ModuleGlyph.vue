<script setup>
import glyphs from './pmGlyphs'

defineProps({ icon:{ type:String, required:true } })
const names = {
  DataBoard:'layout-dashboard', Grid:'panels-top-left', MessageBox:'inbox', EditPen:'file-pen-line',
  Clock:'history', Collection:'library-big', MagicStick:'sparkles', DocumentChecked:'scan-text',
  Monitor:'monitor-check', Connection:'braces', Odometer:'gauge', Coin:'database',
  Promotion:'rocket', Link:'plug-zap', DataAnalysis:'chart-no-axes-combined',
}
</script>

<template>
  <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75"
    stroke-linejoin="round" stroke-linecap="round" aria-hidden="true" v-html="glyphs[names[icon]]" />
</template>
