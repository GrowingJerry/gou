<script setup>
import { computed, ref } from 'vue'
import { ArrowRight, FolderOpened, Search } from '@element-plus/icons-vue'

const props = defineProps({ projects: { type:Array, required:true }, title: { type:String, required:true } })
const emit = defineEmits(['select'])
const search = ref('')
const term = computed(() => search.value.trim().toLowerCase())
const matches = computed(() => term.value
  ? props.projects.filter(p => p.name.toLowerCase().includes(term.value) || String(p.id) === term.value.replace(/^#/, ''))
  : props.projects)
function choose(project) {
  emit('select', String(project.id))
}
</script>

<template>
  <section class="project-start" aria-label="选择工作项目">
    <header>
      <div>
        <h2>选择项目</h2>
        <p role="status">{{ term ? '找到 ' + matches.length + ' 个项目' : '有 ' + projects.length + ' 个可访问项目' }} · 选择后进入{{ title }}</p>
      </div>
      <label><Search aria-hidden="true"/>
        <input v-model="search" type="search" placeholder="搜索项目名称或 ID" aria-label="搜索项目名称或 ID"
          @keydown.esc="search = ''"
          @keydown.enter="!$event.isComposing && matches.length === 1 && choose(matches[0])" />
      </label>
    </header>
    <ul v-if="matches.length">
      <li v-for="p in matches" :key="p.id">
        <button type="button" @click="choose(p)">
          <span class="folder"><FolderOpened aria-hidden="true" /></span>
          <strong>{{ p.name }}</strong>
          <span class="number">ID {{ p.id }}</span>
          <ArrowRight class="forward" aria-hidden="true" />
        </button>
      </li>
    </ul>
    <div v-else class="no-result">没有符合条件的项目。<button type="button" @click="search = ''">清除搜索</button></div>
  </section>
</template>

<style scoped>
.project-start { background:var(--ui-surface); border-radius:18px; box-shadow:var(--module-elevation); padding:6px 24px 14px; }
header { display:flex; gap:14px; align-items:center; flex-wrap:wrap; justify-content:space-between; padding:16px 0; }
.project-start h2 { font-size:20px; font-weight:650; margin:0; }
p { margin:6px 0 0; color:var(--ui-muted); font-size:14px; }
label { display:flex; align-items:center; position:relative; width:min(320px,100%); }
label svg { width:17px; height:17px; position:absolute; left:12px; color:var(--ui-muted); z-index:1; pointer-events:none; }
.project-start label input { width:100%; padding:0 12px 0 38px; font:inherit; min-height:42px; border:1px solid var(--ui-control-line); border-radius:10px; color:var(--ui-text); background:var(--ui-surface); }
ul { padding:0; list-style:none; margin:0; max-height:60vh; overflow-y:auto; }
li { border-top:1px solid var(--ui-line); }
button { background:transparent; border:0; cursor:pointer; font:inherit; color:var(--ui-primary); }
li button { display:flex; width:100%; text-align:left; min-height:76px; gap:16px; align-items:center; padding:12px; color:var(--ui-text); border-radius:12px; outline-offset:-2px; }
li strong { overflow-wrap:anywhere; font-size:16px; }
.number { margin-left:auto; font-size:13px; color:var(--ui-muted); white-space:nowrap; }
.folder { display:grid; place-items:center; flex:none; background:var(--ui-tint); width:42px; height:42px; border-radius:13px; color:var(--ui-primary); }
li:nth-child(3n+2) .folder { color:var(--ui-violet); }
li:nth-child(3n) .folder { color:var(--ui-success); background:var(--ui-success-bg); }
.folder svg { width:22px; height:22px; }
.forward { width:16px; height:16px; flex:none; }
li button:is(:hover,:focus-visible) { background:var(--ui-subtle); color:var(--ui-primary); }
.no-result { text-align:center; padding:26px 0; color:var(--ui-muted); }
@media(prefers-reduced-motion:no-preference) {
  .forward { transition:transform .2s var(--ui-ease); }
  li button:is(:focus-visible,:hover) .forward { transform:translateX(4px); }
}
@media(max-width:720px) {
  .project-start { padding:2px 14px 12px; }
  label { width:100%; }
  li button { gap:10px; padding:10px 4px; }
  li strong { font-size:14px; }
}
</style>
