<script setup>
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { Connection, Monitor, Odometer, Link, Refresh, ArrowRight, Setting, VideoPlay } from '@element-plus/icons-vue'
import * as api from '@/api/platform'
import { getAggregatedReports } from '@/api/uiAuto'
import UiToolPanel from './UiToolPanel.vue'
import ContractWorkspace from './ContractWorkspace.vue'
import PerfProvenance from './PerfProvenance.vue'
import LinkedPerfLaunch from './LinkedPerfLaunch.vue'
import Records from './Records.vue'
import { format, labels } from './catalog'
import { performanceMetrics, zentaoMappings } from './toolDeployment'
import './workbench.css'

const props = defineProps({ project: Number, manage: Boolean, mode: { type: String, default: 'ui' } })
const route = useRoute(), router = useRouter()
const profiles = {
  ui: { icon: Monitor, engine: 'UI 自动化执行器', detail: '浏览器 / 页面对象 / 场景步骤 / 运行证据', note: '平台只读聚合运行报告；录制、配置与执行均在 UI 自动化原系统办理。', config: [] },
  api: { icon: Connection, engine: '内置 HTTP 接口执行器', detail: '送测契约 / 多步业务断言 / 手工请求集合', note: '仅向已授权测试环境发起有界请求；保留手工集合执行。', runs: 'api-runs', config: ['collections', 'environments', 'requests'] },
  performance: { icon: Odometer, engine: '轻量冒烟负载', detail: '内置 HTTP 执行器，仅对授权目标发起 GET 请求', note: '并发 1–4，采样时长 1–10 秒，升压 0–5 秒且不超过采样时长。每个并发用户最多采样 25 次。', runs: 'perf-runs', config: ['scenarios'] },
  zentao: { icon: Link, engine: '禅道只读聚合', detail: '上游用例 / 来源映射 / 只读分页 / 原始步骤', note: '通过只读接口获取禅道用例，短时缓存仅用于展示；业务操作在原系统办理。', config: [] },
}
const profile = computed(() => profiles[props.mode] || profiles.ui)
const tabs = computed(() => props.mode === 'zentao' ? [['runs', '用例数据'], ['config', '来源说明']] : [
  ['runs', '运行记录'], ...(props.mode === 'api' ? [['contracts', '送测契约与执行']] : []),
  ['config', '场景与配置'], ['evidence', props.mode === 'performance' ? '采样指标' : '原始证据'],
])
const submission = computed(() => typeof route.query.submission === 'string' ? route.query.submission : undefined)
const section = computed(() => tabs.value.some(([key]) => key === route.query.section) ? route.query.section
  : props.mode === 'api' && submission.value ? 'contracts' : 'runs')
const reportType = computed(() => ['case', 'suite', 'plan'].includes(route.query.reportType) ? route.query.reportType : 'all')
function filterReports(type) {
  router.replace({ query: { ...route.query, reportType: type === 'all' ? undefined : type } })
}
const configKind = computed(() => profile.value.config.includes(route.query.tab) ? route.query.tab : profile.value.config[0])
const recordsRevision = ref(0), fetchedAt = ref(''), readOrigin = ref(''), pageSize = ref(25)
const page = ref(1), rows = ref([]), total = ref(0), loading = ref(false), error = ref(''), selected = ref(null)
let generation = 0, active = true, detailGeneration = 0
const linkedRecord = ref(null), detailError = ref(''), detailLoading = ref(false)
const rawRecord = computed(() => linkedRecord.value || rows.value.find(row => row.id === selected.value))
let zentaoDetailGeneration = 0
const zentaoListIssue = ref(null), zentaoDetailIssue = ref(null)
const zentaoDetail = ref(null), zentaoDetailLoading = ref(false)
const metricsRow = computed(() => rows.value.find(row => row.id === selected.value) || rows.value[0])
const metrics = computed(() => performanceMetrics(error.value || loading.value ? null : metricsRow.value))
const mappings = computed(() => zentaoMappings(rows.value))
const readState = computed(() => {
  if (loading.value) return '正在读取'
  if (props.mode !== 'zentao') return error.value ? '读取失败' : '已读取平台记录'
  if (zentaoListIssue.value) return zentaoListIssue.value.label
  if (!rows.value.length) return '当前页无用例'
  return readOrigin.value ? `已读取${readOrigin.value}` : '已读取用例列表'
})
const recordsKind = computed(() => props.mode === 'zentao' ? null : section.value === 'config' ? configKind.value : props.mode === 'api' && section.value === 'evidence' ? 'reports' : null)
function navigate(value, kind) {
  const { record, tab, ...query } = route.query
  router.replace({ query: { ...query, section: value, ...(kind ? { tab: kind } : {}) } })
}
function zentaoReadIssue(e, detail = false) {
  const status = e.response?.status
  if (status === 409) return {
    label: '来源待配置', role: 'status',
    message: '来源地址或项目映射未配置或无效。请联系管理员在服务端核对禅道 API 地址（QUALITY_ZENTAO_URL），并在 QUALITY_SOURCE_MAP 中将当前平台项目的 zentao 项设为禅道项目 ID。接口令牌仅在服务端配置，配置生效后请刷新。',
  }
  if (status === 401 || status === 403) return { label: '访问受限', message: '请确认登录状态和项目读取权限。受控项目仅展示目录。' }
  if (status === 404) return { label: '来源不可访问', message: detail ? '当前页找不到该禅道用例，请刷新列表。' : '项目来源不存在或无权访问，请核对当前项目。' }
  if (status === 503) return { label: '稍后重试', role: 'status', message: '暂时无法完成读取，请稍后重试。', retry: true }
  const subject = detail ? '禅道步骤' : '禅道'
  if (['ECONNABORTED', 'ETIMEDOUT'].includes(e.code)) return { label: '读取失败', message: `${subject}读取超时，请稍后重试。`, retry: true }
  return { label: '读取失败', message: status === 502 ? `${subject}读取失败：未取得有效的来源响应。` : `${subject}读取失败，请稍后重试。`, retry: true }
}
async function load() {
  const n = ++generation
  if (section.value === 'contracts' || (props.mode === 'ui' && section.value === 'config')) {
    loading.value = false
    error.value = ''
    return
  }
  if (props.mode === 'zentao') {
    selected.value = null
    zentaoListIssue.value = null
    resetZentaoDetail()
  }
  loading.value = true
  error.value = ''
  rows.value = []
  fetchedAt.value = ''
  readOrigin.value = ''
  try {
    let response
    if (props.mode === 'ui') response = (await getAggregatedReports(props.project, { page: page.value, page_size: 25, type: reportType.value }, { silent: true })).data
    else if (props.mode === 'zentao') response = await api.integrationList(props.project, 'zentao', { page: page.value })
    else response = await api.list(props.project, profile.value.runs, { page: page.value })
    if (n !== generation || !active) return
    if (props.mode === 'zentao' && (!Array.isArray(response?.results) || !Number.isSafeInteger(response.total) || response.total < 0)) throw new Error('无效的禅道列表响应')
    rows.value = response.results || []
    total.value = response.total || 0
    if (props.mode === 'ui' && page.value > 1 && !rows.value.length) {
      const lastPage = Math.max(1, Math.ceil(total.value / 25))
      if (page.value > lastPage) { changePage(lastPage); return }
    }
    fetchedAt.value = response.fetched_at || ''
    readOrigin.value = response.cached === true ? '缓存数据' : response.cached === false ? '上游数据' : ''
    pageSize.value = response.page_size || 25
  } catch (e) {
    if (n !== generation || !active) return
    if (props.mode === 'zentao') zentaoListIssue.value = zentaoReadIssue(e)
    else error.value = e.response?.data?.message || '运行数据加载失败，请重试'
  } finally {
    if (n === generation && active) loading.value = false
  }
}
watch([() => props.project, () => props.mode, section, reportType], () => {
  page.value = 1
  selected.value = null
  load()
}, { immediate: true })
function refresh() { recordsRevision.value++; load() }
function changePage(value) { page.value = value; selected.value = null; load() }
function resetZentaoDetail() {
  zentaoDetailGeneration++
  zentaoDetail.value = null
  zentaoDetailIssue.value = null
  zentaoDetailLoading.value = false
}
function selectZentaoCase(row) {
  resetZentaoDetail()
  selected.value = selected.value === row.id ? null : row.id
  if (selected.value !== null && row.steps == null) loadZentaoCase(row.id)
}
async function loadZentaoCase(id) {
  const n = ++zentaoDetailGeneration
  zentaoDetailIssue.value = null
  zentaoDetailLoading.value = true
  try {
    const result = await api.zentaoCase(props.project, id, page.value)
    if (!active || n !== zentaoDetailGeneration) return
    if (result?.steps == null) throw new Error('禅道详情未返回步骤')
    zentaoDetail.value = result
  } catch (e) {
    if (active && n === zentaoDetailGeneration) zentaoDetailIssue.value = zentaoReadIssue(e, true)
  } finally {
    if (active && n === zentaoDetailGeneration) zentaoDetailLoading.value = false
  }
}
async function loadRecord() {
  const n = ++detailGeneration
  linkedRecord.value = null
  detailError.value = ''
  detailLoading.value = false
  const record = route.query.record
  if (record == null || section.value === 'contracts' || recordsKind.value || ['ui', 'zentao'].includes(props.mode)) return
  if (typeof record !== 'string' || !/^[1-9]\d{0,15}$/.test(record)) { detailError.value = '运行记录编号无效'; return }
  detailLoading.value = true
  try {
    const result = await api.getRecord(props.project, profile.value.runs, record)
    if (active && n === detailGeneration) linkedRecord.value = result
  } catch (e) {
    if (active && n === detailGeneration) detailError.value = e.response?.data?.message || '运行记录加载失败'
  } finally {
    if (active && n === detailGeneration) detailLoading.value = false
  }
}
watch([() => route.query.record, () => props.project, () => props.mode, section], loadRecord, { immediate: true })
onBeforeUnmount(() => { active = false; generation++; detailGeneration++ })
const reportLink = row => ({ path: '/test-reports', query: { project: props.project, record: row.report_id } })
const title = row => row.name || (props.mode === 'api' ? `集合 #${row.collection_id}` : props.mode === 'performance' ? `场景 #${row.scenario_id}` : 'UI 自动化报告')
const state = row => row.status_label || format(row.status || row.result)
</script>
<template>
  <UiToolPanel v-if="mode === 'ui'" :project="project" :tabs="tabs" :section="section" :rows="rows" :total="total"
    :page="page" :report-type="reportType" :loading="loading" :error="error" @navigate="navigate" @filter="filterReports"
    @refresh="refresh" @page="changePage" />
  <div v-else class="wb tool-workspace">
    <section class="wb-panel tool-engine">
      <div class="tool-engine-icon"><component :is="profile.icon" /></div>
      <div><h2>{{ profile.engine }}</h2><p>{{ profile.detail }}</p></div>
      <div class="tool-engine-state"><span class="wb-pill">{{ readState }}</span><small>{{ profile.note }}</small></div>
      <div class="tool-actions">
        <button class="wb-button" @click="navigate('config')"><Setting />{{ mode === 'zentao' ? '来源说明' : '连接与配置' }}</button>
        <button v-if="mode === 'api' && manage" class="wb-button wb-primary" @click="navigate('contracts')"><VideoPlay />送测接口测试</button>
        <button v-else-if="mode === 'performance' && manage" class="wb-button wb-primary" @click="navigate('config')"><VideoPlay />新建运行任务</button>
      </div>
    </section>
    <section class="wb-panel tool-main">
      <div class="wb-tab-strip"><div role="tablist" aria-label="工具工作区">
        <button v-for="[key, label] in tabs" :id="`tool-tab-${key}`" :key="key" role="tab" :aria-selected="section === key" :aria-controls="`tool-panel-${key}`" @click="navigate(key)">{{ label }}</button>
      </div></div>
      <div :id="`tool-panel-${section}`" role="tabpanel" :aria-labelledby="`tool-tab-${section}`">
        <ContractWorkspace v-if="section === 'contracts'" :key="project" :project="project" :manage="manage" :initial-submission="submission" />
        <template v-else-if="mode === 'zentao'">
          <header class="wb-panel-head"><div><h2>{{ section === 'config' ? '来源与读取说明' : '禅道用例数据' }}</h2><p>只读展示上游返回的用例，不创建本地业务副本。</p></div><button class="wb-button" :disabled="loading" @click="load"><Refresh />刷新</button></header>
          <div v-if="zentaoListIssue" class="wb-feedback" :role="zentaoListIssue.role || 'alert'">{{ zentaoListIssue.message }} <button v-if="zentaoListIssue.retry" class="wb-text" @click="load">重试</button></div>
          <p v-else-if="loading" class="wb-empty" role="status">正在读取禅道数据…</p>
          <template v-else>
            <div v-if="section === 'config'" class="tool-mapping"><dl>
              <div><dt>数据来源</dt><dd>禅道只读接口 · {{ readOrigin || '未注明是否使用缓存' }}</dd></div>
              <div><dt>数据读取时间</dt><dd>{{ fetchedAt || '接口未提供读取时间' }}</dd></div>
              <div><dt>上游项目映射</dt><dd v-if="mappings.length"><span v-for="mapping in mappings" :key="mapping.project">禅道项目 #{{ mapping.project }} · 当前页 {{ mapping.count }} 条来源记录<br></span></dd><dd v-else>当前页暂无记录可核对来源映射</dd></div>
              <div><dt>缓存与分页</dt><dd>按页读取上游用例，短时缓存 30 秒；当前每页 {{ pageSize }} 条。持久增量水位未提供。</dd></div>
              <div><dt>业务办理</dt><dd>用例维护及其他业务操作请前往禅道原系统；当前接口未提供原系统地址。</dd></div>
            </dl></div>
            <template v-else>
              <p class="tool-read-time wb-muted">{{ readOrigin || '未注明是否使用缓存' }} · 读取时间 {{ fetchedAt || '未提供' }}</p>
              <div class="wb-table-scroll" tabindex="0" aria-label="禅道用例表"><table class="wb-table"><thead><tr><th scope="col">用例</th><th scope="col">优先级</th><th scope="col">原始状态</th><th scope="col">来源标识</th><th scope="col">更新时间</th><th scope="col">操作</th></tr></thead><tbody>
                <tr v-for="row in rows" :key="row.id"><td><strong>{{ row.name }}</strong><small>#{{ row.id }}</small></td><td>{{ row.priority ?? '—' }}</td><td>{{ row.status || '—' }}</td><td>{{ row.source_ref || '—' }}</td><td>{{ row.updated_at || '—' }}</td><td><button class="wb-text" :aria-expanded="selected === row.id" @click="selectZentaoCase(row)">查看用例</button></td></tr>
                <tr v-if="!rows.length"><td colspan="6" class="wb-empty">当前页暂无禅道用例</td></tr>
              </tbody></table></div>
              <details v-if="rawRecord" :key="rawRecord.id" open class="tool-raw">
                <summary>用例 #{{ rawRecord.id }} · {{ rawRecord.name }}</summary><h3>原始步骤</h3>
                <p v-if="zentaoDetailLoading" role="status">正在读取禅道步骤…</p>
                <div v-else-if="zentaoDetailIssue" class="wb-feedback" :role="zentaoDetailIssue.role || 'alert'"><strong>{{ zentaoDetailIssue.label }}</strong> · {{ zentaoDetailIssue.message }} <button v-if="zentaoDetailIssue.retry" class="wb-text" @click="loadZentaoCase(rawRecord.id)">重试</button></div>
                <pre v-else>{{ JSON.stringify(zentaoDetail?.steps ?? rawRecord.steps, null, 2) }}</pre>
                <p class="wb-muted">来源：{{ rawRecord.source_ref || '未提供' }} · 此处仅供查看，业务操作请在原系统办理。</p>
              </details>
              <footer class="wb-panel-foot"><span>共 {{ total }} 条 · 第 {{ page }} 页</span><div class="tool-actions"><button class="wb-button" :disabled="page === 1" @click="changePage(page - 1)">上一页</button><button class="wb-button" :disabled="page * pageSize >= total" @click="changePage(page + 1)">下一页</button></div></footer>
            </template>
          </template>
        </template>
        <template v-else>
          <header class="wb-panel-head"><div><h2>{{ section === 'config' ? '场景与连接配置' : section === 'evidence' ? mode === 'performance' ? '运行采样与指标' : '原始结果与证据' : '最近运行' }}</h2><p>取消、超时与未知结果保留原始状态；业务结论需另行审核</p></div><button class="wb-button" :disabled="loading" @click="refresh"><Refresh />刷新</button></header>
          <div v-if="error" class="wb-feedback" role="alert">{{ error }} <button class="wb-text" @click="load">重试</button></div>
          <div v-if="recordsKind" class="tool-records">
            <div v-if="profile.config.length > 1 && section === 'config'" class="wb-segmented" aria-label="配置类型"><button v-for="kind in profile.config" :key="kind" :aria-pressed="configKind === kind" @click="navigate('config', kind)">{{ labels[kind] }}</button></div>
            <p v-if="mode === 'performance'" class="wb-callout">运行前请核对目标授权。此工具仅用于短时冒烟检查，未接入 k6，也不支持可配置的停止阈值。</p>
            <Records :key="`${project}:${mode}:${recordsKind}:${section}:${recordsRevision}`" :project="project" :kind="recordsKind" :manage="manage" :record="route.query.record" :source="section === 'evidence' ? 'api' : undefined" />
          </div>
          <template v-else>
            <p v-if="detailError" class="wb-feedback" role="alert">{{ detailError }} <button class="wb-text" @click="loadRecord">重试记录</button></p>
            <p v-if="detailLoading" class="wb-empty" role="status">正在读取指定运行…</p>
            <p v-if="loading" class="wb-empty" role="status">正在读取运行记录…</p>
            <template v-else-if="!error">
              <div v-if="mode === 'performance' && section === 'evidence'" class="tool-metrics">
                <label v-if="rows.length">采样运行 <select v-model="selected" aria-label="采样运行"><option :value="null">当前页最新运行</option><option v-for="row in rows" :key="row.id" :value="row.id">#{{ row.id }} · 场景 #{{ row.scenario_id }} · {{ state(row) }}</option></select></label>
                <div class="tool-stats"><article v-for="metric in metrics" :key="metric.label" class="wb-panel wb-stat"><span>{{ metric.label }}</span><div><strong>{{ metric.value }}</strong> {{ metric.unit }}</div><small>{{ metricsRow ? `运行 #${metricsRow.id} · 原始采样` : '暂无运行采样' }}</small></article></div>
                <p class="wb-muted">指标仅对应所选运行的样本，不能作为容量评估结论。当前接口未提供时序曲线、停止保护阈值及人工确认结论。</p>
              </div>
              <div class="wb-table-scroll" tabindex="0" aria-label="运行记录表"><table class="wb-table"><thead><tr><th scope="col">任务</th><th scope="col">原始状态</th><th scope="col">原始结果</th><th scope="col">时间</th><th scope="col">操作</th></tr></thead><tbody>
                <tr v-for="row in rows" :key="`${row.type || mode}:${row.id}`"><td><strong>{{ title(row) }}</strong><small>#{{ row.id }}<template v-if="row.type_label"> · {{ row.type_label }}</template></small>
                  <PerfProvenance v-if="mode === 'performance'" :project="project" :provenance="row.provenance" compact />
                </td><td><span class="wb-pill">{{ state(row) }}</span></td><td><template v-if="mode === 'api'">总计 {{ row.total ?? '—' }} / 通过 {{ row.passed ?? '—' }} / 失败 {{ row.failed ?? '—' }}</template><template v-else-if="mode === 'performance'">P95 {{ performanceMetrics(row)[0].value }} ms</template><template v-else>导入 {{ row.detail?.count ?? '—' }} 条</template></td><td>{{ row.time || row.updated_at || '—' }}</td><td><router-link v-if="row.report_id" class="wb-text" :to="reportLink(row)">查看证据 <ArrowRight /></router-link><button v-if="mode === 'performance' || !row.report_id" type="button" class="wb-text" @click="linkedRecord = null; selected = selected === row.id ? null : row.id">查看原始记录</button>
                  <LinkedPerfLaunch v-if="mode === 'api'" :project="project" :manage="manage" kind="manual" :run="row" />
                </td></tr>
                <tr v-if="!rows.length"><td colspan="5" class="wb-empty">暂无运行记录</td></tr>
              </tbody></table></div>
              <details v-if="rawRecord" open class="tool-raw"><summary>运行 #{{ rawRecord.id }} 的原始记录</summary>
                <PerfProvenance v-if="mode === 'performance'" :project="project" :provenance="rawRecord.provenance" /><pre>{{ JSON.stringify(rawRecord, null, 2) }}</pre></details>
              <footer class="wb-panel-foot"><span>共 {{ total }} 条 · 第 {{ page }} 页</span><div class="tool-actions"><button class="wb-button" :disabled="page === 1" @click="changePage(page - 1)">上一页</button><button class="wb-button" :disabled="page * 25 >= total" @click="changePage(page + 1)">下一页</button></div></footer>
            </template>
          </template>
        </template>
      </div>
    </section>
    <p class="wb-callout">{{ mode === 'zentao' ? '只读边界：平台仅聚合展示禅道来源记录，不发起同步、导入或业务写入。用例维护、同步与其他业务操作请在禅道原系统办理；当前接口未提供原系统地址。' : mode === 'performance' ? '执行前须确认目标授权与环境容量；禁止默认向生产环境施压。原始采样不替代业务验收结论。' : '执行器原始成功不自动写为正式 PASS。结果未知时先核对记录与证据，避免盲目重试。' }}</p>
  </div>
</template>
<style scoped>
.tool-actions { display: flex; flex-wrap: wrap; justify-content: flex-end; gap: 8px; }
.tool-engine { display: flex; align-items: center; gap: 17px; padding: 22px; }
.tool-engine-icon { display: grid; place-items: center; width: 54px; height: 54px; flex: none; border-radius: 14px; color: var(--wb-accent); background: var(--wb-soft); }
.tool-engine-icon svg { width: 27px; height: 27px; }
.tool-engine h2 { margin: 7px 0; font-size: 17px; }
.tool-engine p { margin: 0; color: var(--wb-muted); font-size: 12px; }
.tool-engine-state { margin-left: auto; max-width: 300px; display: grid; justify-items: end; gap: 8px; text-align: right; }
.tool-engine-state small { color: var(--wb-muted); line-height: 1.6; }
.tool-main > .wb-tab-strip { padding: 0 20px; margin: 0; }
.tool-records, .tool-mapping, .tool-metrics, .tool-raw { padding: 18px 20px; }
.tool-records :deep(.quality-card) { margin-top: 12px; box-shadow: none; }
.tool-stats { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 14px; margin-top: 15px; }
.tool-metrics label { display: flex; align-items: center; gap: 12px; max-width: 420px; white-space: nowrap; }
.tool-links { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 16px; padding: 24px; }
.tool-links a { display: flex; align-items: center; gap: 14px; padding: 25px; color: var(--wb-accent); text-decoration: none; }
.tool-read-time { padding: 0 20px; font-size: 12px; }
.tool-readonly { margin: 18px 24px 0; }
.tool-links small { display: block; margin-top: 6px; color: var(--wb-muted); font-weight: normal; }
.tool-links a svg:last-child { margin-left: auto; }
.tool-mapping dl { margin: 0; display: grid; gap: 15px; }
.tool-mapping dl > div { display: grid; grid-template-columns: 140px 1fr; gap: 10px; }
.tool-mapping dt { color: var(--wb-muted); }
.tool-mapping dd { margin: 0; line-height: 1.7; }
.wb-table small { display: block; margin-top: 5px; color: var(--wb-muted); }
.tool-raw pre { white-space: pre-wrap; overflow-wrap: anywhere; max-height: 320px; overflow: auto; }
.wb-feedback { padding: 16px 20px; }
@media (max-width: 850px) { .tool-engine { flex-wrap: wrap; } .tool-engine-state { margin-left: 0; max-width: none; justify-items: start; text-align: left; } .tool-links, .tool-stats { grid-template-columns: 1fr; } .tool-mapping dl > div { grid-template-columns: 1fr; } }
.tool-engine > .tool-actions { margin-left:auto; }
.tool-engine .tool-engine-state { align-items:flex-start; text-align:left; }
.tool-workspace .tool-main td.wb-empty { padding-block:36px; font-size:14px; }
@media(max-width:720px) {
  .tool-engine > .tool-actions { margin:0; width:100%; justify-content:flex-start; }
}
</style>
