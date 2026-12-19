<script setup>
import { onMounted, onBeforeUnmount, ref, watch } from 'vue'
import { projects } from './projects'
const props = defineProps({ map:Boolean, selected:Number, zoom:Boolean, indices:Array })
defineEmits(['point','choose'])
const canvas=ref(), ready=ref(false), running=ref(false)
const reduced=matchMedia('(prefers-reduced-motion: reduce)')
const pins=[]
let engine, generation=0
function locate(i,pos) {
  if (pins[i]) {
    pins[i].style.left=(1+pos.x)*50+'%'
    pins[i].style.top=(1-pos.y)*50+'%'
  }
}
function sync() {
  engine?.select(props.map ? props.selected : -1,props.indices)
  engine?.focus(props.zoom)
}
watch(() => [props.map,props.selected,props.zoom,props.indices],sync)
function play() {
  running.value=true
  engine?.play(1900)
}
function disable() {
  generation++
  engine?.dispose()
  engine=null
  ready.value=false
  running.value=false
}
async function init() {
  disable()
  if (reduced.matches || navigator.deviceMemory<=2 || navigator.hardwareConcurrency<=2 ||
      new URLSearchParams(location.search).has('lite')) return
  const ticket=generation
  try {
    const { optics }=await import('./optics')
    if (ticket!==generation) return
    engine=optics(canvas.value,()=>{ running.value=false },locate)
    ready.value=true
    sync()
    play()
  } catch { disable() }
}
function move(e) {
  if (!engine || e.pointerType!=='mouse') return
  const box=e.currentTarget.getBoundingClientRect()
  engine.aim((e.clientX-box.left)/box.width-.5,(e.clientY-box.top)/box.height-.5)
}
onMounted(()=>{ reduced.addEventListener('change',init); init() })
onBeforeUnmount(()=>{ reduced.removeEventListener('change',init); disable() })
</script>

<template>
  <div class="optic" :class="{ ready }" @pointermove="move" @pointerleave="engine?.aim(0,0)">
    <div v-if="!ready" class="still" aria-hidden="true"><i v-for="n in 4" :key="n" :style="{bottom:n*13+'%'}"/></div>
    <canvas ref="canvas" aria-hidden="true" @webglcontextlost.prevent="disable" @webglcontextrestored="init" />
    <div v-if="map" class="pins">
      <button v-for="(p,i) in projects" v-show="indices.includes(i)" :key="p.code" :ref="el=>pins[i]=el" :aria-label="'查看'+p.name"
        :class="{ chosen:i===selected }" @focus="$emit('point',i)" @mouseenter="$emit('point',i)" @click="$emit('choose',i)">{{ p.code.slice(3) }}</button>
    </div>
    <button v-if="ready" class="replay" @click="running ? engine.play(0) : play()">
      <Glyph :name="running?'pause':'rotate-ccw'"/>{{ running?'跳过':'重播' }}
    </button>
  </div>
</template>
