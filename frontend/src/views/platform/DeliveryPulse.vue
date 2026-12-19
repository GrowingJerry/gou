<script setup>
import { computed, ref } from 'vue'

const props = defineProps({ projects: Array, projectId: String })
const emit = defineEmits(['select'])
const hover = ref(null)
const rows = computed(() => props.projects.filter(p => p.delivery?.total > 0))
const overall = computed(() => rows.value.reduce((sum, p) => ({
  done: sum.done + p.delivery.done, total: sum.total + p.delivery.total,
}), { done:0, total:0 }))
const active = computed(() => rows.value.find(p => p.id === hover.value))
const value = computed(() => active.value?.delivery || overall.value)
function selectProject(id) {
  hover.value = null
  emit('select', String(id))
}
// A task has its own cell up to 100. For larger portfolios a cell is 1% of the total.
const scaled = computed(() => overall.value.total > 100)
const matrix = computed(() => {
  if (scaled.value) {
    return Array.from({ length:100 }, (_, i) => ({ done:i < percent.value, color:0 }))
  }
  return rows.value.flatMap((p, index) => Array.from({ length:p.delivery.total }, (_, i) =>
    ({ done:i < p.delivery.done, color:index % 3, id:p.id })))
})
const percent = computed(() => Math.round(100 * value.value.done / value.value.total))
</script>

<template>
  <section v-if="rows.length" class="pulse" aria-label="交付任务进度">
    <header>
      <h2>交付进度</h2>
      <button v-if="projectId" type="button" @click="selectProject('')">全部项目</button>
      <small v-else>按任务数加权</small>
    </header>
    <div class="dial">
      <div class="reading" aria-live="polite">
        <strong>{{ percent }}%</strong>
        <span>已验证 {{ value.done }} / {{ value.total }} 项</span>
        <small>{{ value.total - value.done }} 项待完成</small>
      </div>
      <div class="waffle">
        <div class="tiles" aria-hidden="true" :style="{ '--columns':Math.min(scaled ? 20 : 16, matrix.length) }">
          <i v-for="(cell,index) in matrix" :key="index" :data-color="cell.color"
            :class="{ done:cell.done, muted:!scaled && active && active.id !== cell.id }" />
        </div>
        <small>每格 {{ scaled ? '1%' : '1 项' }} · 实色已验证</small>
      </div>
    </div>
    <div class="breakdown">{{ active?.name || (projectId ? rows[0].name : rows.length + ' 个有交付任务的项目') }}</div>
    <div v-if="!projectId" class="project-lines" aria-label="按项目筛选工作台" @mouseleave="hover=null">
      <button v-for="p in rows" :key="p.id" type="button" :title="'筛选 ' + p.name"
        @mouseenter="hover=p.id" @focus="hover=p.id" @blur="hover=null" @click="selectProject(p.id)">
        <span>{{ p.name }}</span><small>{{ p.delivery.done }} / {{ p.delivery.total }} 项</small>
        <b>{{ p.delivery.percent }}%</b>
      </button>
    </div>
  </section>
</template>

<style scoped>
.pulse { min-width:0; padding:18px 21px 12px; color:var(--ui-text); font-variant-numeric:tabular-nums; }
header,.dial { display:flex; align-items:center; gap:10px; }
header { justify-content:space-between; }
h2 { margin:0; font-size:16px; font-weight:640; }
button { background:none; border:none; font:inherit; cursor:pointer; color:var(--ui-primary); }
small { font-size:12px; color:var(--ui-muted); }
.dial { gap:18px; margin:16px 0; }
.dial strong { font-size:36px; line-height:1.1; letter-spacing:-.045em; }
.reading { display:grid; gap:6px; font-weight:560; font-size:14px; }
.waffle { flex:1; display:grid; gap:8px; text-align:right; }
.tiles { display:grid; grid-template-columns:repeat(var(--columns),minmax(0,1fr)); gap:3px; justify-items:center; }
.tiles i { --ink:var(--ui-primary); width:100%; max-width:34px; height:12px; border-radius:3px;
  background:color-mix(in srgb,var(--ink) 22%,var(--ui-surface)); }
.tiles [data-color="1"] { --ink:#079abc; }
.tiles [data-color="2"] { --ink:#8865f6; }
.tiles .done { background:var(--ink); }
.tiles .muted { opacity:.2; }
.breakdown { overflow:hidden; text-overflow:ellipsis; white-space:nowrap; color:var(--ui-muted); font-size:13px; }
.project-lines { margin-top:6px; max-height:114px; overflow:auto; }
.project-lines button { display:grid; grid-template-columns:10px minmax(0,1fr) auto 44px; gap:8px; align-items:center;
  width:100%; min-height:38px; color:inherit; text-align:right; border-radius:8px; padding:0 6px 0 3px; font-size:14px; }
.project-lines button::before { content:''; width:7px; height:7px; background:var(--ui-primary); border-radius:50%; }
.project-lines button:nth-child(3n+2)::before { background:#149fc9; }
.project-lines button:nth-child(3n)::before { background:#8865f6; }
.project-lines span { white-space:nowrap; overflow:hidden; text-overflow:ellipsis; text-align:left; }
.project-lines button:is(:hover,:focus-visible) { background:var(--ui-tint); color:var(--ui-primary); outline-offset:-2px; }
@media(prefers-reduced-motion:no-preference) {
  .tiles i { transition:opacity .18s,background-color .24s; }
  .tiles { animation:reveal-matrix .62s var(--ui-ease); }
}
@keyframes reveal-matrix { from { clip-path:inset(0 100% 0 0); } to { clip-path:inset(0); } }
@media(max-width:720px) {
  .pulse { padding:16px; }
  .project-lines button { min-height:44px; }
  .project-lines { max-height:132px; }
}
@media(max-width:480px) {
  .tiles { gap:2px; }
  .dial { gap:10px; }
  .reading { font-size:13px; }
}
</style>
