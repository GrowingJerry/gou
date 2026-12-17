<script setup>
import WorkspaceIcon from '@/components/WorkspaceIcon.vue'
import WorkspaceTabs from '@/components/WorkspaceTabs.vue'
import { format } from './catalog'

const props = defineProps({ project: Number, section: String, tabs: Array, rows: Array, page: Number, total: Number,
  loading: Boolean, error: String, reportType: String })
const emit = defineEmits(['navigate', 'page', 'refresh', 'filter'])
const tasks = [
  ['cases', 'clipboard-list', '用例与录制', '维护步骤，录制浏览器操作'],
  ['plans', 'route', '执行计划', '编排测试集，跟踪执行进度'],
  ['reports', 'file-chart-column', '全部报告', '查看运行明细与原始证据'],
]
const settings = [
  ['elements', 'scan-line', '页面元素', '查找与维护页面定位信息'],
  ['suites', 'folders', '测试集', '组合用例，管理执行顺序'],
  ['settings', 'sliders-horizontal', '项目执行设置', '管理环境和执行参数'],
]
const types = [['all', '全部'], ['case', '单用例'], ['suite', '测试集'], ['plan', '测试计划']]
const tones = { passed: 'success', success: 'success', failed: 'danger', blocked: 'danger', timeout: 'warning',
  partial: 'warning', conditional: 'warning', paused: 'warning', running: 'info', queued: 'info' }
const link = segment => '/ui-auto/projects/' + props.project + '/' + segment
const reportTarget = row => /^\/ui-auto\//.test(row.url || '') ? row.url : link('reports')
const formatter = new Intl.DateTimeFormat('zh-CN', { year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hour12: false })
function timeLabel(value) {
  if (!value) return '—'
  const date = new Date(value)
  return Number.isNaN(date.getTime()) ? '—' : formatter.format(date)
}
</script>

<template>
  <div class="wb ui-tool">
    <nav class="task-grid" aria-label="UI 自动化快捷入口">
      <router-link v-for="[path, glyph, label, hint] in tasks" :key="path" class="task-tile" :to="link(path)">
        <span class="task-icon"><WorkspaceIcon :name="glyph" /></span>
        <span><strong>{{ label }}</strong><small>前往原系统 · {{ hint }}</small></span>
        <WorkspaceIcon class="task-arrow" name="arrow-up-right" />
      </router-link>
    </nav>
    <section class="wb-panel">
      <WorkspaceTabs id-prefix="ui-tool" label="工具工作区" :items="tabs" :selected="section" @select="emit('navigate', $event)" />
      <div id="ui-tool-panel" role="tabpanel" :aria-labelledby="'ui-tool-tab-' + section" tabindex="0">
        <template v-if="section === 'config'">
          <header class="wb-panel-head"><div><h2>场景与配置</h2><p>平台提供只读入口，配置和执行在原系统办理。</p></div></header>
          <div class="tool-links task-grid">
            <router-link v-for="[path, glyph, label, hint] in settings" :key="path" class="task-tile" :to="link(path)">
              <WorkspaceIcon :name="glyph" /><span><strong>{{ label }}</strong><small>前往原系统 · {{ hint }}</small></span>
            </router-link>
          </div>
        </template>
        <template v-else>
          <header class="wb-panel-head"><div><h2>{{ section === 'evidence' ? '原始证据' : '最近运行' }}</h2>
            <p>{{ section === 'evidence' ? '按运行打开原始报告，核对通过数和失败数。' : '按时间查看当前项目的用例、测试集与计划。' }}</p></div>
            <button class="wb-button" type="button" :disabled="loading" @click="emit('refresh')"><WorkspaceIcon name="refresh-cw" />刷新</button>
          </header>
          <div class="report-filters" role="group" aria-label="报告类型">
            <button v-for="[key, label] in types" :key="key" type="button" class="filter-chip" :aria-pressed="key === reportType"
              @click="emit('filter', key)">{{ label }}</button>
          </div>
          <p v-if="loading" class="work-state" role="status">正在读取运行记录…</p>
          <div v-else-if="error" class="work-state" role="alert"><WorkspaceIcon name="circle-alert" /><h3>运行记录暂时不可用</h3><p>{{ error }}</p><button class="wb-button" @click="emit('refresh')">重试</button></div>
          <div v-else-if="!rows.length" class="work-state" role="status">
            <WorkspaceIcon name="inbox" /><h3>暂无运行记录</h3>
            <p>{{ reportType === 'all' ? '完成一次用例、测试集或计划运行后，可在这里查看结果。' : '当前类型暂无报告，可以查看其他类型。' }}</p>
            <router-link v-if="reportType === 'all'" class="wb-button" :to="link('cases')">前往用例列表</router-link>
            <button v-else class="wb-button" @click="emit('filter', 'all')">查看全部类型</button>
          </div>
          <template v-else>
            <div class="wb-table-scroll" tabindex="0" aria-label="运行报告表">
              <table class="wb-table run-table"><thead><tr><th scope="col">运行名称</th><th scope="col">状态</th>
                <template v-if="section === 'evidence'"><th scope="col" class="numeric">总数</th><th scope="col" class="numeric">通过</th><th scope="col" class="numeric">失败</th></template>
                <th scope="col" class="numeric">运行时间</th><th scope="col">操作</th>
              </tr></thead><tbody>
                <tr v-for="row in rows" :key="row.type + ':' + row.id"><td><strong>{{ row.name || 'UI 自动化报告' }}</strong><small>{{ row.type_label || '运行' }} · #{{ row.id }}</small></td>
                  <td><span class="work-badge" :data-tone="tones[row.status]">{{ row.status_label || format(row.status || row.result) }}</span></td>
                  <template v-if="section === 'evidence'"><td class="numeric">{{ row.total ?? '—' }}</td><td class="numeric">{{ row.passed ?? '—' }}</td><td class="numeric">{{ row.failed ?? '—' }}</td></template>
                  <td class="numeric"><time :datetime="row.time || undefined">{{ timeLabel(row.time) }}</time></td>
                  <td><router-link class="wb-text" :to="reportTarget(row)" :aria-label="'查看证据 · ' + (row.name || row.id)">查看证据</router-link></td>
                </tr>
              </tbody></table>
            </div>
          </template>
          <footer v-if="!loading && !error && (total || page > 1)" class="wb-panel-foot"><span>共 {{ total }} 条 · 第 {{ page }} 页</span>
            <div><button class="wb-button" :disabled="page <= 1" @click="emit('page', page - 1)">上一页</button>
              <button class="wb-button" :disabled="page * 25 >= total" @click="emit('page', page + 1)">下一页</button></div>
          </footer>
        </template>
      </div>
    </section>
  </div>
</template>

<style scoped>
.task-grid { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: var(--space-3); }
.task-tile { display: flex; align-items: center; gap: var(--space-3); padding: var(--space-5); min-width: 0; border: 1px solid var(--ui-hairline); border-radius: var(--ui-panel-radius); background: var(--ui-surface); color: var(--ui-text); text-decoration: none; box-shadow: var(--ui-shadow); transition: border-color var(--motion-fast), background-color var(--motion-fast); }
.task-tile:first-child { background: var(--ui-tint); }
.task-tile:hover, .task-tile:focus-visible { border-color: var(--ui-primary); }
.task-icon { display: grid; place-items: center; width: 40px; height: 40px; flex: none; color: var(--ui-primary); background: var(--ui-subtle); border-radius: var(--ui-radius); }
.task-icon svg { width: 22px; height: 22px; }
.task-tile strong, .task-tile small { display: block; }
.task-tile strong { font-size: var(--ui-section); }
.task-tile small, .wb-panel-foot { color: var(--ui-muted); font-size: var(--ui-caption); }
.task-tile small { margin-top: var(--space-1); }
.task-arrow { margin-inline-start: auto; align-self: flex-start; color: var(--ui-primary); }
.tool-links, .report-filters { padding: var(--space-4); }
.report-filters { display: flex; align-items: center; flex-wrap: wrap; gap: var(--space-1); }
.filter-chip { font: inherit; min-height: var(--ui-control); padding: var(--space-1) var(--space-3); color: var(--ui-muted); background: transparent; border: 1px solid transparent; border-radius: var(--ui-radius); cursor: pointer; }
.filter-chip:hover, .filter-chip[aria-pressed=true] { color: var(--ui-primary); background: var(--ui-tint); }
.filter-chip[aria-pressed=true] { border-color: var(--ui-control-line); font-weight: 600; }
.run-table { min-width: 560px; }
.run-table td:nth-child(2) { width: auto; }
.run-table th, .run-table td { vertical-align: middle; }
.run-table .numeric { text-align: right; white-space: nowrap; font-variant-numeric: tabular-nums; }
.run-table td:first-child { min-width: 10ch; overflow-wrap: anywhere; }
.wb-panel-foot, .wb-panel-foot div { display: flex; flex-wrap: wrap; align-items: center; gap: var(--space-2); }
@media (max-width: 1100px) { .task-tile { padding: var(--space-3); } .task-tile small { line-height: 1.5; } }
@media (max-width: 760px) { .task-grid { grid-template-columns: minmax(0, 1fr); gap: var(--space-2); } .task-tile strong { font-size: var(--ui-body); } .task-icon { width: 32px; height: 32px; } }
</style>
