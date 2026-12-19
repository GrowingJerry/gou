<script setup>
import { computed, ref, watch, onUnmounted, nextTick } from 'vue'
import { Search } from '@element-plus/icons-vue'
import { projects, summary } from './projects'
import Trend from './Trend.vue'
import Ribbon from '@/components/SpectrumRibbon.vue'
import Layers from './Layers.vue'
import ProjectInfo from './ProjectInfo.vue'

const variants = { A: '发布会', B: '生产力', C: '融合' }
const readVariant = () => Object.hasOwn(variants, location.hash.slice(1)) ? location.hash.slice(1) : 'C'
const style = ref(readVariant())
const page = ref('all')
const filter = ref('all')
const query = ref('')
const grid = ref(style.value === 'A')
const expanded = ref('')
const selected = ref(projects[0])
const panel = ref('')
const mobileMenu = ref(false)
const wide = window.matchMedia('(min-width: 1101px)')
const dock = ref(wide.matches)
const narrow = window.matchMedia('(max-width: 800px)')
const updateDock = () => {
  dock.value = wide.matches
  if (!narrow.matches) mobileMenu.value = false
}
const onHash = () => {
  style.value = readVariant()
  grid.value = style.value === 'A'
  panel.value = ''
  expanded.value = ''
}
window.addEventListener('hashchange', onHash)
wide.addEventListener('change', updateDock)
narrow.addEventListener('change', updateDock)
watch(mobileMenu, async open => {
  await nextTick()
  document.querySelector(open ? '.brand .phone' : 'header .phone')?.focus()
})
const navigation = [
  { key: 'all', title: '项目管理', icon: 'layout-dashboard' },
  { key: 'risk', title: '风险项目', icon: 'circle-alert' },
  { key: 'calendar', title: '节点日历', icon: 'calendar-days' },
]
const heading = computed(() => navigation.find(n => n.key === page.value).title)
const overall = summary(projects)
const scope = computed(() => page.value === 'risk' ? projects.filter(p => p.tone !== 'success') : projects)
const visible = computed(() => scope.value.filter(p =>
  (filter.value === 'all' || p.tone === filter.value) &&
  [p.name, p.code, p.owner].join(' ').toLowerCase().includes(query.value.trim().toLowerCase())))
const metrics = computed(() => summary(visible.value))
const inspector = computed(() => style.value === 'B' && dock.value && !grid.value && page.value !== 'calendar')
watch(visible, rows => {
  if (!rows.includes(selected.value) && rows.length) selected.value = rows[0]
  expanded.value = ''
})
function reset() {
  query.value = ''
  filter.value = 'all'
}
function navigate(key) {
  page.value = key
  reset()
  mobileMenu.value = false
  expanded.value = ''
  window.scrollTo(0, 0)
}
function details(p, force = false) {
  selected.value = p
  if (!inspector.value || force) panel.value = 'detail'
}
const step = ref(0)
const analysisRows = ref([])
let timer
function analyze() {
  analysisRows.value = [...visible.value]
  step.value = 0
  panel.value = 'analysis'
  clearInterval(timer)
  if (matchMedia('(prefers-reduced-motion: reduce)').matches) {
    step.value = 3
    return
  }
  timer = setInterval(() => {
    if (++step.value === 3) clearInterval(timer)
  }, 460)
}
const steps = ['汇总项目任务', '对照节点期限', '整理风险与下一步', '摘要已生成']
const analysis = computed(() => summary(analysisRows.value))
const opened = computed({
  get: () => Boolean(panel.value),
  set: value => { if (!value) panel.value = '' },
})
watch(panel, value => { if (value !== 'analysis') clearInterval(timer) })
const drawerTitle = computed(() => panel.value === 'analysis' ? 'AI 项目简报' : '项目详情')
const percent = ref(metrics.value.percent)
let frame
watch(() => metrics.value.percent, (value, start) => {
  cancelAnimationFrame(frame)
  if (value == null || start == null || matchMedia('(prefers-reduced-motion: reduce)').matches) {
    percent.value = value
    return
  }
  const begin = performance.now()
  function animate(now) {
    const t = Math.min(1, (now - begin) / 360)
    percent.value = Math.round(start + (value - start) * (1 - (1-t)**3))
    if (t < 1) frame = requestAnimationFrame(animate)
  }
  frame = requestAnimationFrame(animate)
})
const search = ref()
function shortcut(event) {
  if (event.key === 'Escape') mobileMenu.value = false
  if (event.key === '/' && !panel.value && !mobileMenu.value && event.target.tagName !== 'INPUT') {
    event.preventDefault()
    nextTick(() => search.value?.focus())
  }
}
window.addEventListener('keydown', shortcut)
onUnmounted(() => {
  clearInterval(timer)
  cancelAnimationFrame(frame)
  window.removeEventListener('hashchange', onHash)
  window.removeEventListener('keydown', shortcut)
  wide.removeEventListener('change', updateDock)
  narrow.removeEventListener('change', updateDock)
})
</script>

<template>
  <div class="studio" :class="['mode-' + style, { menu: mobileMenu }]">
    <aside class="rail" aria-label="侧边导航">
      <div class="brand">
        <span class="logo"><LabIcon name="layers-2"/></span>
        <div>测试管理平台<small>TESTHUB</small></div>
        <button class="phone" aria-label="关闭导航" @click="mobileMenu=false"><LabIcon name="x"/></button>
      </div>
      <nav aria-label="项目视图">
        <small>工作空间</small>
        <button v-for="n in navigation" :key="n.key" :title="n.title" :aria-label="n.title"
          :aria-current="page === n.key ? 'page' : undefined" @click="navigate(n.key)">
          <LabIcon :name="n.icon"/><span>{{ n.title }}</span>
          <b v-if="n.key === 'risk'">{{ overall.delayed }}</b>
        </button>
      </nav>
      <nav class="quick" aria-label="项目快捷入口">
        <small>项目快捷入口</small>
        <button v-for="p in projects.slice(0, 3)" :key="p.code" :title="p.name"
          @click="mobileMenu=false; details(p, true)">
          <span :class="p.color"><LabIcon :name="p.icon"/></span>{{ p.name }}
        </button>
      </nav>
      <div class="account"><span class="avatar">林</span><div>林澈<small>测试主管 · 演示</small></div></div>
    </aside>
    <div class="body" :inert="mobileMenu">
      <header>
        <button class="phone" aria-label="打开导航" @click="mobileMenu=true"><LabIcon name="menu"/></button>
        <span class="crumb"><LabIcon name="layers-2"/> 工作空间 <i>/</i> <b>{{ heading }}</b></span>
        <div class="switch" aria-label="切换设计方案">
          <span>Design Lab</span>
            <a href="./prism.html">光域 3D</a>
          <a v-for="(title, key) in variants" :key="key" :href="'#'+key" :aria-current="style === key ? 'true' : undefined">
            {{ key }} <span>{{ title }}</span>
          </a>
        </div>
        <small class="demo">演示数据</small>
      </header>
      <main :key="style + page">
        <div class="between titlebar">
          <h1>{{ heading }}</h1>
          <div class="actions">
            <span class="date"><LabIcon name="calendar-days"/>2026 年 12 月 18 日</span>
            <el-button type="primary" :disabled="!visible.length" @click="analyze"><LabIcon name="sparkles"/> AI 简报</el-button>
          </div>
        </div>

        <div class="overview">
          <section class="hero">
            <Ribbon v-if="style !== 'B'"/>
            <Layers v-if="style === 'A'" :value="metrics.percent"/>
            <div class="stats">
              <div class="primary-stat">
                <span>任务完成率</span>
                <strong>{{ percent == null ? '—' : percent }}<em v-if="percent != null">%</em></strong>
                <span class="fraction">已完成 {{ metrics.done }} / {{ metrics.total }} 项任务</span>
              </div>
              <div><span>当前项目</span><strong>{{ visible.length }}</strong></div>
              <div><span>延期项目</span><strong>{{ metrics.delayed }}</strong></div>
            </div>
            <button v-if="metrics.delayed" class="focus" @click="details(visible[0], true)">
              <LabIcon name="circle-alert"/>{{ visible[0].name }} · {{ visible[0].node }}已延期 {{ 18 - visible[0].date }} 天
              <LabIcon name="arrow-right"/>
            </button>
            <span v-else class="focus">{{ visible.length ? '当前范围内无延期项目' : '当前筛选无数据' }}</span>
          </section>
          <Trend v-if="visible.length" :key="metrics.days.join()" :days="metrics.days"/>
          <section v-else class="trend empty">暂无趋势数据</section>
        </div>

        <div class="content" :class="{ split: inspector && visible.length }">
          <section class="surface">
            <div class="tools">
              <h2>{{ page === 'calendar' ? '12 月节点' : '项目列表' }} <small aria-live="polite">{{ visible.length }}</small></h2>
              <el-input ref="search" v-model="query" :prefix-icon="Search" clearable placeholder="搜索项目、编号或负责人" aria-label="搜索项目、编号或负责人"/>
              <select v-model="filter" aria-label="按风险筛选">
                <option value="all">全部风险</option><option value="danger">延期升级</option>
                <option value="warning">延期提醒</option><option v-if="page !== 'risk'" value="success">正常</option>
              </select>
              <div v-if="page !== 'calendar'" class="toggle">
                <button aria-label="列表视图" :aria-pressed="!grid" @click="grid=false"><LabIcon name="list"/></button>
                <button aria-label="卡片视图" :aria-pressed="grid" @click="grid=true"><LabIcon name="layout-grid"/></button>
              </div>
            </div>
            <div v-if="!visible.length" class="empty">
              没有符合条件的项目 <el-button @click="reset">清除筛选</el-button>
            </div>
            <div v-else-if="page === 'calendar'" class="timeline">
              <button v-for="p in visible" :key="p.code" @click="details(p)">
                <b>12 月 {{ p.date }} 日</b><span class="tile" :class="p.color"><LabIcon :name="p.icon"/></span>
                <strong>{{ p.name }}</strong><span>{{ p.node }}</span><span class="badge" :class="p.tone">{{ p.risk }}</span>
              </button>
            </div>
            <div v-else :class="grid ? 'cards' : 'rows'" :key="String(grid)">
              <div v-if="!grid" class="columns" aria-hidden="true">
                <span>项目名称</span><span>测试负责人</span><span>测试阶段</span><span>任务完成率</span><span>关键节点 / 期限</span><span>风险状态</span>
              </div>
              <article v-for="p in visible" :key="p.code" :class="{ current: inspector && p === selected }">
                <button class="project" @click="details(p)" :aria-label="'查看项目 '+p.name">
                  <span class="tile" :class="p.color"><LabIcon :name="p.icon"/></span>
                  <span><strong>{{ p.name }}</strong><small>{{ p.code }}</small></span>
                </button>
                <span class="owner"><span class="avatar" :class="p.color">{{ p.owner[0] }}</span>{{ p.owner }}</span>
                <span class="stage">{{ p.stage }}</span>
                <div class="progress">
                  <el-progress :percentage="p.percent" :show-text="false" :stroke-width="6"/>
                  <b>{{ p.percent }}%</b>
                </div>
                <span class="node">{{ p.node }}<small>12 月 {{ p.date }} 日</small></span>
                <span class="badge" :class="p.tone">{{ p.risk }}</span>
                <button class="expand" :aria-expanded="expanded===p.code" :aria-label="'展开下一步 '+p.name"
                  @click="expanded=expanded===p.code ? '' : p.code"><LabIcon name="chevron-down"/></button>
                <div class="reveal" :aria-hidden="expanded!==p.code"><div>
                  <div class="extra">
                    <span><b>下一步</b>　{{ p.next }}</span>
                    <button @click="details(p,true)" :tabindex="expanded===p.code ? 0 : -1">查看详情 <LabIcon name="arrow-right"/></button>
                  </div>
                </div></div>
              </article>
            </div>
          </section>
          <aside v-if="inspector && visible.length" class="inspector">
            <div class="between"><strong>项目详情</strong><button aria-label="打开详情抽屉" @click="details(selected,true)"><LabIcon name="arrow-up-right"/></button></div>
            <ProjectInfo :key="selected.code" :project="selected"/>
          </aside>
        </div>
      </main>
    </div>
    <button v-if="mobileMenu" class="scrim" aria-label="收起菜单" @click="mobileMenu=false"/>
    <el-drawer v-model="opened" :title="drawerTitle" size="min(480px,100%)" destroy-on-close>
      <ProjectInfo v-if="panel==='detail'" :project="selected"/>
      <section v-else-if="panel==='analysis'" class="analysis">
        <small>本地模拟 · 依据当前筛选的 {{ analysisRows.length }} 个项目</small>
        <h2 aria-live="polite"><LabIcon name="sparkles"/> {{ steps[step] }}</h2>
        <el-progress :percentage="[12,45,78,100][step]" :stroke-width="6"/>
        <div v-if="step===3" class="results">
          <p>共完成 {{ analysis.done }} / {{ analysis.total }} 项任务，完成率 {{ analysis.percent }}%。当前有 {{ analysis.delayed }} 个项目延期。</p>
          <h3>{{ analysis.delayed ? '优先跟进延期节点' : '按到期时间跟进' }}</h3>
          <button v-for="p in analysisRows.filter(p => !analysis.delayed || p.tone!=='success')" :key="p.code" @click="details(p,true)">
            <strong>{{ p.name }} <LabIcon name="arrow-up-right"/></strong>
            <p>{{ p.node }} · 12 月 {{ p.date }} 日 · {{ p.risk }}</p>{{ p.next }}
          </button>
        </div>
      </section>
    </el-drawer>
  </div>
</template>
