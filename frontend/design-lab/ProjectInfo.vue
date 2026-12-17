<script setup>
import { computed, ref, onUnmounted } from 'vue'

const props = defineProps({ project: { type: Object, required: true } })
const day = ref(6)
const playing = ref(false)
const completed = computed(() => props.project.days.slice(0, day.value + 1).reduce((a, b) => a + b, 0))
let timer
function stop() {
  clearInterval(timer)
  playing.value = false
}
function replay() {
  if (playing.value) return stop()
  if (day.value === 6) day.value = 0
  if (matchMedia('(prefers-reduced-motion: reduce)').matches) {
    day.value = 6
    return
  }
  playing.value = true
  timer = setInterval(() => {
    if (++day.value === 6) stop()
  }, 540)
}
onUnmounted(stop)
</script>

<template>
  <section class="info">
    <div class="between">
      <span class="tile" :class="project.color"><LabIcon :name="project.icon"/></span>
      <span class="badge" :class="project.tone">{{ project.risk }}</span>
    </div>
    <h2>{{ project.name }}</h2>
    <small>{{ project.code }}　·　测试负责人 {{ project.owner }}</small>
    <div class="between data-line"><strong>任务完成率</strong><b>{{ Math.round(completed / project.total * 100) }}%</b></div>
    <el-progress :percentage="completed / project.total * 100" :show-text="false" :stroke-width="7"/>
    <p>12 月 {{ 12 + day }} 日 · 已完成 {{ completed }} / {{ project.total }} 项</p>
    <div class="replay">
      <button @click="replay"><LabIcon :name="playing ? 'pause' : 'play'"/>{{ playing ? '暂停' : '回放进度' }}</button>
      <input v-model.number="day" type="range" min="0" max="6" aria-label="回放日期" :aria-valuetext="'12月'+(12+day)+'日'" @input="stop">
    </div>
    <div class="milestone">
      <LabIcon name="git-branch"/>
      <div><strong>{{ project.stage }} · {{ project.node }}</strong><p>2026 年 12 月 {{ project.date }} 日到期</p></div>
    </div>
    <div class="advice">
      <strong><LabIcon name="clipboard-check"/> 下一步</strong>
      <p>{{ project.next }}</p>
    </div>
  </section>
</template>
