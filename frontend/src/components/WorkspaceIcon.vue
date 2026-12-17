<script setup>
import { shapes } from '@/views/platform/pm/icons'
import shellShapes from './shell/pmGlyphs'

defineProps({ name: { type: String, required: true } })
</script>

<template>
  <svg class="workspace-icon" xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none"
    stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"
    aria-hidden="true" focusable="false" v-html="shapes[name] || shellShapes[name]" />
</template>

<style scoped>
.workspace-icon { width: 1.15em; height: 1.15em; flex: none; vertical-align: -.13em; }
</style>
