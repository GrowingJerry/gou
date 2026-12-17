<script setup>
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import * as api from '@/api/platform'
import { assignmentOptions, assignmentConsent } from '@/utils/confirmImpact'
import { getProjectMembers } from '@/api/project'
import { columns, format, labels } from './catalog'
import RecordEditor from './RecordEditor.vue'
const props = defineProps({ project: Number, kind: String, manage: Boolean, progress: Boolean, detailOnly: Boolean, source: String, record: [String, Array] })
const emit = defineEmits(['closed','changed'])
const route = useRoute(), router = useRouter()
let active = true, detailGeneration = 0, openedFromList = ''
const reportLink = (id) => ({ path: '/test-reports', query: { project: props.project, record: id } })
function todoSubjectLink(subject) {
  if (!subject) return null
  const project = String(props.project), id = String(subject.id)
  if (subject.kind === 'submission') return { label: '查看送测单', path: '/deployments', query: { project, delivery: 'app', submission: id } }
  if (subject.kind === 'factory-run') return { label: '定位配方运行', path: '/data-factory', query: { project, run: id,
    ...(subject.step == null ? {} : { step: String(subject.step) }), ...(subject.row ? { row: subject.row } : {}) } }
  if (subject.kind === 'expert-impact') return { label: '打开知识变更复核', path: '/knowledge', query: { project, expert: 'impacts', impact: id } }
  return null
}
const feedback = ref(''), report = ref(null), detailError = ref(''), detailLoading = ref(false)
const rows = ref([]),
  total = ref(0),
  page = ref(1),
  query = ref(''),
  search = ref(''),
  error = ref(''),
  loading = ref(false),
  busy = ref(false)
const detail = ref(null),
  editing = ref(false),
  selected = ref(null),
  serverEditable = ref(false),
  execution = ref(null),
  env = ref(null),
  dataset = ref(null),
  background = ref(false)
const subjectLink = computed(() => props.kind === 'todos' ? todoSubjectLink(detail.value?.subject) : null)
const assignees = ref([]), transferRow = ref(null), transferOwner = ref(null), transferBusy = ref(false), transferError = ref('')
const planPreview = ref(null), planResults = ref({}), planBusy = ref(false)
async function openPlan(row) {
  if (busy.value) return
  busy.value = true
  feedback.value = ''
  try {
    const res = await api.run(props.project, 'plan-preview', { id: row.id })
    const cases = res.data?.cases || []
    planResults.value = Object.fromEntries(cases.map(item => [
      item.id,
      item.suggested || '',
    ]))
    planPreview.value = { row, cases, confirmation: res.data.confirmation, version: res.data.plan.version }
  } catch (e) {
    if (active) feedback.value = e.response?.data?.message || '读取执行证据失败，请稍后重试'
  } finally {
    busy.value = false
  }
}
async function submitPlan() {
  const cases = planPreview.value?.cases || []
  if (!cases.length || cases.some(item => !planResults.value[item.id])) {
    feedback.value = '请为每个用例选择执行结果'
    return
  }
  if (planBusy.value) return
  const id = planPreview.value.row.id
  planBusy.value = true
  try {
    const { confirmation, version } = planPreview.value
    const results = cases.map(item => ({ case_id: item.id, status: planResults.value[item.id],
      version: item.version, execution: item.execution }))
    await change(async () => {
      const response = await api.run(props.project, 'plan', { id, results, confirmation, plan_version: version })
      planPreview.value = null
      return response
    })
  } finally {
    planBusy.value = false
  }
}
async function openTransfer(row) {
  if (!canAssign(row)) return
  transferRow.value = row
  transferOwner.value = row.owner_id ?? null
  transferError.value = ''
  assignees.value = []
  try {
    const { data } = await getProjectMembers(props.project)
    assignees.value = assignmentOptions(data)
  } catch (e) {
    transferError.value = e.response?.data?.message || '无法读取项目成员，请稍后重试。'
  }
}
async function submitTransfer() {
  if (!canAssign(transferRow.value) || !transferOwner.value) {
    transferError.value = '请选择负责人'
    return
  }
  transferBusy.value = true
  transferError.value = ''
  try {
    const owner_id = transferOwner.value
    const consent = await assignmentConsent(assignees.value.find(person => person.id === owner_id))
    if (!consent) return
    await api.save(props.project, 'todos', transferRow.value.id, { owner_id, ...consent })
    const movedId = transferRow.value.id
    transferRow.value = null
    ElMessage.success('待办已转派')
    emit('changed')
    if (!props.detailOnly) await load()
    if (detail.value?.id === movedId) detail.value = await api.getRecord(props.project, 'todos', movedId)
  } catch (e) {
    transferError.value = e.response?.data?.message || '转派失败，请重试'
  } finally {
    transferBusy.value = false
  }
}
const editable = computed(() => !props.progress && !props.source && (props.detailOnly
  ? props.kind === 'todos'
  : (props.kind === 'todos' || props.manage) && serverEditable.value))
const canEditRow = row => editable.value && (props.kind === 'todos' ? row?.can_edit === true :
  !row?.source_ref || props.kind === 'cases' && row.source_ref.startsWith('ai:'))
const canPerform = row => props.kind === 'todos'
  ? editable.value && row.status !== 'done' && (row.can_handle === true || row.can_review === true)
  : canEditRow(row)
const canAssign = row => editable.value && props.kind === 'todos' && row?.can_assign === true
const canDelete = row => props.kind === 'todos' ? editable.value && row?.can_delete === true : canEditRow(row)
const todoActionLabel = row => row.requires_review ? '完成核对' : row.can_review ? '独立验证' : '标为完成'
const todoFields = computed(() => {
  const row = detail.value
  if (!row) return []
  return [['负责人',row.owner_name || '待分派'],['状态',format(row.status)],['优先级',format(row.priority)],
    ['计划完成',row.due_at ? format(row.due_at) : '期限未设置'],...(row.review_note ? [['核对结论',row.review_note]] : [])]
})
const environments = ref([]),
  datasets = ref([])
const doc = ref(null),
  documentLoading = ref(false), documentError = ref('')
let docGeneration = 0
watch(detail, () => {
  docGeneration++
  doc.value = null
  documentError.value = ''
  documentLoading.value = false
})
async function readDocument(revision) {
  const n = ++docGeneration
  documentLoading.value = true
  documentError.value = ''
  try {
    const result = await api.documentRevision(
      props.project,
      detail.value.id,
      revision,
    )
    if (n === docGeneration) doc.value = result
  } catch (e) {
    if (n === docGeneration) documentError.value = e.response?.data?.message || '正文加载失败，请重新读取'
  } finally {
    if (n === docGeneration) documentLoading.value = false
  }
}
let generation = 0
async function load() {
  if (props.detailOnly) return
  const current = ++generation
  loading.value = true
  error.value = ''
  try {
    const response = await api.list(props.project, props.kind, {
      page: page.value,
      q: search.value,
      source: props.source,
      ...(props.progress ? {scope:'progress'} : {}),
    })
    if (current !== generation) return
    rows.value = response.results
    total.value = response.total
    serverEditable.value = response.editable
    if (page.value > Math.max(1, Math.ceil(total.value / 25)))
      page.value = Math.max(1, Math.ceil(total.value / 25))
  } catch (e) {
    if (current === generation)
      error.value = e.response?.data?.message || '加载失败，请重试'
  } finally {
    if (current === generation) loading.value = false
  }
}
watch([page, search], load, { immediate: true })
async function loadDetail(record = props.record) {
  const version = ++detailGeneration
  detail.value = null
  detailError.value = ''
  detailLoading.value = false
  if (record == null) return
  if (typeof record !== 'string' || !/^[1-9]\d{0,15}$/.test(record)) {
    detailError.value = '记录编号无效'
    return
  }
  detailLoading.value = true
  try {
    const row = await api.getRecord(props.project, props.kind, record, { source: props.source, ...(props.progress ? {scope:'progress'} : {}) })
    if (active && version === detailGeneration) detail.value = row
  } catch (e) {
    if (active && version === detailGeneration) detailError.value = e.response?.data?.message || '记录加载失败'
  } finally {
    if (active && version === detailGeneration) detailLoading.value = false
  }
}
watch(() => props.record, loadDetail, { immediate:true })
onBeforeUnmount(() => {
  active = false
  generation++
  docGeneration++
})
function openDetail(row) {
  if (['/my-todos','/project-management','/test-mgmt'].includes(route.path)) {
    const dest = {path:route.path,query:{...route.query,record:String(row.id)}}
    openedFromList = router.resolve(dest).fullPath
    router.push(dest)
  } else detail.value = row
}
function closeDetail() {
  detail.value = null
  if (props.detailOnly) { emit('closed'); return }
  if (openedFromList && openedFromList === route.fullPath) {
    openedFromList = ''
    return router.back()
  }
  if (props.record != null) {
    const { record, ...query } = route.query
    router.replace({ query })
  }
}
function filter() {
  const next = query.value.trim()
  if (page.value === 1 && search.value === next) load()
  else { page.value = 1; search.value = next }
}
function edit(row = null) {
  if (!canEditRow(row)) return
  selected.value = row
  editing.value = true
}
async function change(fn) {
  if (!active || busy.value || !editable.value) return
  busy.value = true
  feedback.value = ''
  report.value = null
  try {
    const res = await fn()
    if (!active) return
    report.value = res.data?.report_id ? res.data : null
    if (!report.value) ElMessage.success(res.message === 'ok' ? '已保存' : res.message)
    editing.value = false
    execution.value = null
    if (props.kind === 'todos') emit('changed')
    await load()
  } catch (e) {
    if (active) {
      feedback.value = e.response?.data?.message || (e.response || Number.isInteger(e.code)
        ? e.message || '操作失败，请检查后重试' : '未收到服务端回执，请先查看记录；重复提交将核对原操作')
      if (props.kind === 'deployments') await load()
    }
  } finally {
    busy.value = false
  }
}
async function confirmed(message) {
  try {
    await ElMessageBox.confirm(message, '确认操作', { type: 'warning', confirmButtonText: '确认', cancelButtonText: '取消' })
    return true
  } catch {
    return false
  }
}
async function del(row) {
  if (!canDelete(row)) return
  if (await confirmed(`删除「${row.name || row.title || row.id}」？`))
    await change(() => api.remove(props.project, props.kind, row.id))
}
const actions = {
  collections: ['api', '执行集合'],
  scenarios: ['perf', '运行冒烟负载'],
  deployments: ['deploy', '发布'],
  plans: ['plan', '汇总结果'],
  todos: ['complete', '标为完成'],
}
async function completeTodo(row, reviewNote) {
  await change(async () => {
    const result = await api.run(props.project, 'complete', { id: row.id, ...(reviewNote ? { review_note: reviewNote } : {}) })
    if (active && detail.value?.id === row.id && ['done','verified'].includes(result.data?.status)) {
      detail.value = { ...detail.value, status: result.data.status, can_edit:false, can_assign:false, can_handle:false, can_review:false, can_delete:false, ...(reviewNote ? { review_note: reviewNote } : {}) }
    }
    return result
  })
}
async function perform(row) {
  if (!canPerform(row)) return
  const [action, label] = actions[props.kind]
  if (action === 'api') {
    if (busy.value) return
    busy.value = true
    feedback.value = ''
    try {
      const [available, saved] = await Promise.all([
        api.optionsAll(props.project, 'environments'),
        api.optionsAll(props.project, 'datasets'),
      ])
      if (!active || !canEditRow(row)) return
      environments.value = available.filter(e => e.enabled)
      datasets.value = saved
      env.value = null
      dataset.value = null
      background.value = false
      execution.value = row
    } catch (e) {
      if (active) feedback.value = e.response?.data?.message || e.message || '测试环境或数据集加载失败，请重新打开执行窗口'
    } finally { busy.value = false }
  } else if (action === 'plan') {
    await openPlan(row)
  } else if (action === 'complete' && row.requires_review) {
    let note
    try {
      const answer = await ElMessageBox.prompt('请在上游核对实际写入，再记录核对结果。', '完成核对', {
        inputType: 'textarea',
        confirmButtonText: '确定',
        cancelButtonText: '取消',
        inputValidator: value => (value?.trim().length > 0 && value.trim().length <= 500) || '请输入 1 至 500 字',
      })
      note = answer.value.trim()
    } catch {
      return
    }
    await completeTodo(row, note)
  } else if (await confirmed(`${label}「${row.name || row.title}」？`)) {
    if (action === 'complete') await completeTodo(row)
    else await change(() => api.run(props.project, action, { id: row.id }))
  }
}
async function release(row, action, label) {
  if (!canEditRow(row)) return
  if (await confirmed(`${label}「${row.name}」？`))
    await change(() => api.run(props.project, action, { id: row.id }))
}
const selectedTodos = ref([])
function batchEligible(row) {
  return canPerform(row) && row.can_handle === true && !row.can_review && row.status !== 'done' && !row.requires_review && row.todo_type !== 'expert_review'
}
async function completeBatch() {
  const ids = selectedTodos.value.filter(row => rows.value.includes(row) && batchEligible(row)).map(row => row.id)
  if (ids.length) await change(() => api.run(props.project, 'complete-batch', { ids }))
}
function exportDetail() {
  const blob = new Blob([JSON.stringify(detail.value, null, 2)], {
    type: 'application/json',
  })
  const link = document.createElement('a')
  link.href = URL.createObjectURL(blob)
  link.download = `${props.kind}-${detail.value.id}.json`
  link.click()
  setTimeout(() => URL.revokeObjectURL(link.href), 1000)
}
</script>
<template>
  <section :class="detailOnly ? 'record-detail-container' : 'quality-card record-resource'">
    <template v-if="!detailOnly">
    <div class="quality-tools">
      <form @submit.prevent="filter">
        <el-input
          v-model="query"
          clearable
          placeholder="搜索记录"
          aria-label="搜索记录"
          @clear="filter"
        /><el-button native-type="submit">搜索</el-button>
      </form>
      <el-button v-if="kind === 'todos' && editable" :disabled="!selectedTodos.length || busy" @click="completeBatch">批量完成（{{ selectedTodos.length }}）</el-button>
      <el-button v-if="editable && !source && kind !== 'todos'" type="primary" @click="edit()"
        >新建{{ labels[kind] }}</el-button
      >
    </div>
    <el-alert v-if="feedback || detailError" type="warning" :title="feedback || detailError" :closable="false" />
    <div v-if="detailError" class="wb-row-actions"><el-button @click="loadDetail()">重试读取详情</el-button><el-button @click="closeDetail">返回列表</el-button></div>
    <div v-if="detailLoading" role="status">正在读取记录…</div>
    <div v-if="kind === 'deployments' && rows.some(row => row.target === 'production')" role="status">生产发布暂未启用独立审批。</div>
    <div v-if="report" role="status">
      {{ format(report.status) }} · <router-link :to="reportLink(report.report_id)">查看报告 #{{ report.report_id }}</router-link>
    </div>
    <el-alert
      v-if="error"
      type="error"
      :title="error"
      :closable="false"
    /><el-button v-if="error" @click="load">重试</el-button>
    <el-table
      v-else
      v-loading="loading"
      :data="rows"
      row-key="id"
      @selection-change="selectedTodos = $event"
      :empty-text="search ? '没有匹配记录，请调整搜索条件' : '暂无记录'"
      stripe
    >
      <el-table-column v-if="kind === 'todos' && editable" type="selection" :selectable="batchEligible" width="48" />
      <el-table-column prop="id" label="ID" width="74" />
      <el-table-column
        v-for="k in columns[kind]"
        :key="k"
        :label="labels[k]"
        min-width="110"
        show-overflow-tooltip
        ><template #default="{ row }">{{
          format(row[k])
        }}</template></el-table-column
      >
      <el-table-column label="操作" min-width="205"
        ><template #default="{ row }"
          ><el-button link type="primary" @click="openDetail(row)">详情</el-button
          ><router-link v-if="row.report_id" :to="reportLink(row.report_id)">查看报告</router-link
          ><el-button v-if="canEditRow(row)" link @click="edit(row)">编辑</el-button
          ><el-button
            v-if="
              canPerform(row) &&
              actions[kind] &&
              !(kind === 'deployments' && (row.target === 'production' || Object.keys(row.pending_change || {}).length)) &&
              !(kind === 'todos' && row.status === 'done')
            "
            link
            type="primary"
            :disabled="busy"
            @click="perform(row)"
            >{{ kind === 'todos' ? todoActionLabel(row) : actions[kind][1] }}</el-button
          ><el-button
            v-if="canAssign(row)"
            link
            :disabled="busy"
            @click="openTransfer(row)"
            >转派</el-button
          ><el-button
            v-if="canEditRow(row) && kind === 'deployments' && Object.keys(row.pending_change || {}).length"
            link :disabled="busy" @click="release(row, 'reconcile-deploy', '核对发布')">核对发布</el-button
          ><el-button
            v-else-if="canEditRow(row) && kind === 'deployments' && row.target !== 'production' && row.previous_release"
            link :disabled="busy" @click="release(row, 'rollback-deploy', '回滚至上一版本')">回滚</el-button
          ><el-button
            v-if="canDelete(row) && !((row.report_id || row.subject?.kind === 'factory-run') && row.status !== 'done')"
            link
            type="danger"
            :disabled="busy"
            @click="del(row)"
            >删除</el-button
          ></template
        ></el-table-column
      > </el-table
    ><el-pagination
      v-if="total"
      v-model:current-page="page"
      :total="total"
      :page-size="25"
      :pager-count="5"
      layout="total, prev, pager, next"
    />
    </template>
    <div v-if="detailOnly && (detailError || detailLoading)" class="wb-panel pm-message" :role="detailError ? 'alert' : 'status'">
      <p>{{ detailError || '正在读取待办详情…' }}</p>
      <el-button v-if="detailError" @click="loadDetail()">重试</el-button><el-button @click="closeDetail">返回待办</el-button>
    </div>
    <RecordEditor
      v-if="editing"
      :project="project"
      :kind="kind"
      :row="selected"
      :busy="busy"
      :allow-owner="canAssign(selected)"
      @close="editing = false"
      @save="
        (data) => canEditRow(selected) && change(() => api.save(project, kind, selected?.id, data))
      "
    />
    <el-drawer
      :model-value="!!detail"
      :title="kind === 'todos' ? detail?.title || '待办详情' : '记录详情'"
      size="min(600px, 95vw)"
      :before-close="closeDetail"
      ><template v-if="detail"
        ><section v-if="detail.source_ref?.startsWith('tdsp:')">
          <el-button :loading="documentLoading" :disabled="documentLoading" @click="readDocument()"
            >读取文档助手正文</el-button
          ><p v-if="documentError" role="alert">{{ documentError }}</p><template v-if="doc"
            ><el-select
              :model-value="doc.selected"
              aria-label="文档修订"
              :disabled="documentLoading"
              @change="readDocument"
              ><el-option
                v-for="r in doc.revisions"
                :key="r.id"
                :value="r.id"
                :label="r.label"
            /></el-select>
            <h3>{{ doc.name }}</h3>
            <dl>
              <template v-for="(f, i) in doc.fields" :key="i"
                ><dt>{{ f.label }}</dt>
                <dd>
                  <pre>{{ format(f.value) }}</pre>
                </dd></template
              >
            </dl>
            <p>文档只读展示；编辑、修订与审核请在原文档助手办理。</p></template
          >
        </section>
        <dl v-if="kind === 'todos'" class="todo-record-fields">
          <div v-for="[label,value] in todoFields" :key="label"><dt>{{ label }}</dt><dd>{{ value }}</dd></div>
        </dl>
        <dl v-else>
          <template v-for="(v, k) in detail" :key="k"
            ><dt>{{ labels[k] || k }}</dt>
            <dd>
              <pre>{{
                typeof v === 'object' && v !== null
                  ? JSON.stringify(v, null, 2)
                  : format(v)
              }}</pre>
            </dd></template
          >
        </dl>
        <div v-if="kind === 'todos'" class="wb-row-actions">
          <el-button v-if="canPerform(detail) && detail.status !== 'done'" :disabled="busy" @click="perform(detail)">
            {{ todoActionLabel(detail) }}
          </el-button>
          <el-button v-if="canAssign(detail)" :disabled="busy" @click="openTransfer(detail)">转派</el-button>
          <el-button v-if="canEditRow(detail)" @click="edit(detail)">编辑待办</el-button>
          <p v-if="feedback" role="alert">{{ feedback }}</p>
          <router-link v-if="subjectLink && !progress" :to="{ path: subjectLink.path, query: subjectLink.query }">{{ subjectLink.label }}</router-link>
          <router-link v-if="detail.report_id && !progress" :to="reportLink(detail.report_id)">查看关联报告</router-link>
          <router-link v-if="detail.source_id" :to="{ path: '/workspace', query: { project: String(project), tab: 'records', record: String(detail.source_id) } }">查看来源记录</router-link>
          <span v-else>来源未登记</span>
          <router-link :to="{ path: '/workspace', query: { project: String(project), tab: 'records', task: String(detail.id) } }">查看任务关联的工作记录</router-link>
        </div>
        <el-button @click="exportDetail">导出 JSON</el-button></template
      ></el-drawer
    >
    <el-dialog
      :model-value="!!execution && editable"
      title="执行接口集合"
      width="min(480px, 92vw)"
      @close="execution = null"
      ><el-form label-position="top"
        ><el-form-item label="测试环境"
          ><el-select v-model="env" aria-label="测试环境" placeholder="请选择已启用的环境"
            ><el-option
              v-for="e in environments"
              :key="e.id"
              :value="e.id"
              :label="e.name" /></el-select><p v-if="!environments.length">当前项目没有已启用的测试环境，无法执行集合。</p></el-form-item
        ><el-form-item label="数据工厂数据集（可选）"
          ><el-select v-model="dataset" aria-label="数据工厂数据集" clearable placeholder="仅使用环境变量"
            ><el-option
              v-for="d in datasets"
              :key="d.id"
              :value="d.id"
              :label="d.name" /></el-select><p v-if="!datasets.length">当前项目还没有已保存的数据集，可仅使用环境变量或<router-link :to="{ path: '/data-factory', query: { project } }">前往数据工厂</router-link>。</p></el-form-item
        ><el-form-item label="执行方式"
          ><el-checkbox v-model="background">后台执行（提交后继续处理其他事项，稍后查看结果）</el-checkbox></el-form-item
        ></el-form
      ><template #footer
        ><el-button
          type="primary"
          :disabled="!env"
          :loading="busy"
          @click="
            change(() =>
              api.run(project, 'api', {
                id: execution.id,
                environment_id: env,
                dataset_id: dataset,
                ...(background ? { background: true } : {}),
              }),
            )
          "
          >开始执行</el-button
        ></template
      ></el-dialog
    >
    <el-dialog
      :model-value="!!transferRow"
      title="转派待办"
      width="min(420px, 92vw)"
      @close="transferRow = null"
      ><p v-if="transferRow">待办：{{ transferRow.title }}</p>
      <el-select v-model="transferOwner" aria-label="负责人" placeholder="请选择负责人" style="width: 100%">
        <el-option
          v-for="person in assignees"
          :key="person.id"
          :value="person.id"
          :label="`${person.username}${person.external ? '（项目外）' : person.role === 'supervisor' ? '（主管）' : ''}`" />
      </el-select>
      <p v-if="transferError" role="alert">{{ transferError }}</p>
      <template #footer
        ><el-button :disabled="transferBusy" @click="transferRow = null">取消</el-button
        ><el-button type="primary" :loading="transferBusy" :disabled="!transferOwner" @click="submitTransfer"
          >确认转派</el-button
        ></template
      ></el-dialog
    >
    <el-dialog
      :model-value="!!planPreview"
      title="回填计划执行结果"
      width="min(760px, 94vw)"
      @close="planPreview = null"
      ><p>请核对当前计划版本的执行证据。缺少证据的用例需手工登记。</p>
      <el-table :data="planPreview?.cases || []" size="small" max-height="420">
        <el-table-column prop="name" label="用例" min-width="150" show-overflow-tooltip />
        <el-table-column label="类型" width="80"
          ><template #default="{ row }">{{ format(row.case_type) }}</template></el-table-column
        >
        <el-table-column label="执行证据" min-width="170" show-overflow-tooltip
          ><template #default="{ row }">{{ row.evidence || '未找到执行证据' }}</template></el-table-column
        >
        <el-table-column label="当前结果" width="100"
          ><template #default="{ row }">{{ format(row.current) }}</template></el-table-column
        >
        <el-table-column label="确认结果" width="130"
          ><template #default="{ row }"
            ><el-select v-model="planResults[row.id]" aria-label="执行结果" placeholder="请选择"
              ><el-option value="passed" label="通过" /><el-option value="failed" label="失败" /></el-select></template
          ></el-table-column
        >
      </el-table>
      <p v-if="feedback" role="alert">{{ feedback }}</p>
      <template #footer
        ><el-button :disabled="planBusy" @click="planPreview = null">取消</el-button
        ><el-button :disabled="planBusy || busy" @click="openPlan(planPreview.row)">刷新执行证据</el-button
        ><el-button type="primary" :disabled="busy" :loading="planBusy" @click="submitPlan">确认汇总</el-button></template
      ></el-dialog
    >
  </section>
</template>

<style scoped>
.record-resource { min-width:0; max-width:100%; overflow-wrap:anywhere; }
.record-resource .quality-tools, .record-resource .quality-tools form { flex-wrap:wrap; min-width:0; }
.todo-record-fields { display:grid; grid-template-columns:repeat(auto-fit,minmax(min(150px,100%),1fr)); gap:12px; }
.todo-record-fields dd { margin:2px 0; overflow-wrap:anywhere; }
@media (max-width:720px) {
  .record-resource :deep(.el-table .el-button), .record-resource :deep(.el-pager li) { min-height:32px; }
  .record-resource :deep(.el-pagination) { max-width:100%; overflow-x:auto; }
}
</style>
