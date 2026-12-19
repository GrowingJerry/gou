<script setup>
import { computed, ref, onMounted } from 'vue'
import { createWorkLog, newRequestKey, updateWorkLog, workLog } from '@/api/platform'
import { parseWorkText, stages, taskStates } from './workbench'

const props = defineProps({ mode: String, entry: Object, projects: Array, tasks: Array, person: String,
  projectId: String, stage: String, today: String, day: String, draft: String, prefill: Object, loadingTasks: Boolean })
const emit = defineEmits(['close', 'saved', 'draft', 'change-mode', 'jump'])
const editing = props.mode === 'correct'
const entry = props.entry
const base = ref(entry), conflict = ref(null), needsRefresh = ref(false)
const taskOf = log => log?.pm_task_id ? {id:String(log.pm_task_id),pm:true,title:log.task}
  : log?.task_id ? {id:String(log.task_id),pm:false,title:log.task} : null
function fields(log) {
  const task = taskOf(log)
  return {projectId:log ? String(log.project_id) : props.projectId || '', stage:log?.stage || props.stage || 'project',
    taskId:task?.id || (log ? 'none' : ''), pmTask:!!task?.pm, work_date:log?.work_date || props.day || props.today,
    hours:log?.hours ?? '', content:log?.content || '', outcome:log?.outcome || '', original:log?.original || ''}
}
const form = ref({...fields(entry),...props.prefill})
const initial = JSON.stringify(form.value)
const step = ref(props.mode)
const recognized = ref(false), raw = ref(props.draft || ''), reason = ref(''), busy = ref(false), error = ref('')
const taskOptions = computed(() => {
  const rows = props.tasks.filter(task => String(task.project_id) === form.value.projectId && task.stage === form.value.stage)
  const originalTask = taskOf(base.value)
  if (editing && originalTask && String(entry.project_id) === form.value.projectId && base.value.stage === form.value.stage
      && !rows.some(t => String(t.id) === originalTask.id && !!t.pm === originalTask.pm)) rows.unshift(originalTask)
  const todoIds = new Set(rows.filter(task => !task.pm).map(task => String(task.id)))
  const pmIds = new Set(rows.filter(task => task.pm).map(task => String(task.id)))
  const usedValues = new Set([...todoIds, ...pmIds, '', 'none'])
  return rows.map(task => {
    const id = String(task.id), pm = !!task.pm
    const collision = todoIds.has(id) && pmIds.has(id)
    let value = id
    if (pm && (collision || id === 'none' || !id)) {
      do { value = `pm:${value}` } while (usedValues.has(value))
      usedValues.add(value)
    }
    return {id, pm, value, label:collision ? `${task.title}（${pm ? '交付任务' : '普通待办'}）` : task.title}
  })
})
const selectedTask = computed({
  get() {
    const {taskId, pmTask} = form.value
    if (!pmTask && taskId === 'none') return 'none'
    return taskOptions.value.find(task => task.id === taskId && task.pm === !!pmTask)?.value ?? ''
  },
  set(value) {
    const task = taskOptions.value.find(option => option.value === value)
    form.value.taskId = task?.id ?? value
    form.value.pmTask = !!task?.pm
  },
})
const linked = computed(() => props.prefill?.taskId && selectedTask.value && selectedTask.value !== 'none'
  ? taskOptions.value.find(task => task.value === selectedTask.value) : null)
const editLink = ref(false)
const title = computed(() => ({ natural: '自然语言记录工作', create: '确认工作记录', correct: '更正工作记录',
  detail: '工作记录详情', void: '作废工作记录' })[step.value])
let lastPayload = '', key = ''

function recognize() {
  if (props.loadingTasks) return
  if (!raw.value.trim()) { error.value = '请输入工作记录原文。'; return }
  form.value = parseWorkText(raw.value, props.projects, props.tasks, props.today)
  if (form.value.taskId === 'none') form.value.taskId = ''
  error.value = ''
  emit('draft', raw.value)
  recognized.value = true
  step.value = 'create'
}
onMounted(() => {
  if (props.mode === 'recognize') {
    step.value = 'natural'
    recognize()
  }
})

function canLeave() {
  if (busy.value) return false
  return step.value === 'detail' || (initial === JSON.stringify(form.value) && !reason.value && raw.value === (props.draft || '')) ||
    window.confirm('工作记录尚未保存，确认放弃本次输入吗？')
}
function close() { if (canLeave()) emit('close') }
defineExpose({canLeave})
async function refreshConflict() {
  needsRefresh.value = true
  try { conflict.value = await workLog(entry.project_id,entry.id) }
  catch (e) { error.value = e.response?.data?.message || '无法读取最新记录，请重试。' }
}
function mergeLatest() {
  const latest = conflict.value
  if (!latest || !latest.can_edit || latest.voided_at) return
  const previous = fields(base.value), incoming = fields(latest)
  const keepLink = ['stage','taskId','pmTask'].some(key => form.value[key] !== previous[key])
  for (const key of Object.keys(incoming)) {
    if (keepLink && ['stage','taskId','pmTask'].includes(key)) continue
    if (form.value[key] === previous[key]) form.value[key] = incoming[key]
  }
  base.value = latest
  conflict.value = null
  needsRefresh.value = false
  error.value = ''
}
async function submit() {
  if (busy.value || needsRefresh.value) return
  if (step.value === 'natural') { recognize(); return }
  if (step.value !== 'void' && !selectedTask.value) { error.value = '请选择当前可关联的任务，或明确选择不关联任务。'; return }
  error.value = ''
  busy.value = true
  const { projectId, taskId, pmTask, hours, ...work } = form.value
  const payload = { ...work, task_id: taskId === 'none' || pmTask ? null : Number(taskId), ...(pmTask ? {pm_task_id:taskId} : {}), hours: hours === '' ? null : String(hours) }
  try {
    let result
    if (step.value === 'void') result = await updateWorkLog(entry.project_id, entry.id, { action: 'void', reason: reason.value, version: base.value.version })
    else if (editing) result = await updateWorkLog(entry.project_id, entry.id, { ...payload, action: 'correct', reason: reason.value, version: base.value.version })
    else {
      const signature = JSON.stringify([projectId, payload])
      if (signature !== lastPayload) {
        key = newRequestKey()
        lastPayload = signature
      }
      result = await createWorkLog(projectId, payload, key)
    }
    emit('saved', result, step.value)
  } catch (e) {
    error.value = e.response?.data?.message || '操作未确认，请检查网络后重试。'
    if (entry && e.response?.status === 409) await refreshConflict()
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <el-dialog :model-value="true" :title="title" :width="step === 'void' ? 'min(490px, 94vw)' : 'min(860px, 94vw)'"
    class="wb-dialog wb-log-dialog" top="5vh" :close-on-click-modal="false" :close-on-press-escape="!busy" :show-close="!busy" :before-close="close">
    <template v-if="step === 'detail'">
      <p class="wb-dialog-lede">{{ entry.project_name }} · {{ entry.voided_at ? '已作废' : '有效记录' }} · #{{ entry.id }}</p>
      <dl class="wb-detail">
        <div><dt>工作日期 / 记录人</dt><dd>{{ entry.work_date }} · {{ entry.person }}</dd></div>
        <div><dt>项目 / 阶段</dt><dd>{{ entry.project_name }} / {{ stages[entry.stage] }}</dd></div>
        <div class="wb-span"><dt>工作内容</dt><dd>{{ entry.content }}</dd></div>
        <div class="wb-span"><dt>成果说明</dt><dd>{{ entry.outcome }}</dd></div>
        <div><dt>关联任务</dt><dd>{{ entry.task || '不关联任务' }}<template v-if="entry.task_status"> · {{ taskStates[entry.task_status] }}</template></dd></div>
        <div><dt>实际工时</dt><dd>{{ entry.hours == null ? '未填写' : `${Number(entry.hours)} 小时` }}</dd></div>
        <div v-if="entry.original" class="wb-span"><dt>来源原文</dt><dd>{{ entry.original }}</dd></div>
        <div><dt>创建 / 更新</dt><dd>{{ entry.created_at?.slice(0, 16).replace('T', ' ') }} · {{ entry.corrections?.length || 0 }} 次更正</dd></div>
        <div v-if="entry.voided_at"><dt>作废原因</dt><dd>{{ entry.void_reason }}</dd></div>
      </dl>
      <details v-if="entry.corrections?.length" class="wb-history">
        <summary>查看更正历史</summary>
        <article v-for="item in entry.corrections" :key="item.version">
          <strong>{{ item.person }} · 第 {{ item.version }} 版</strong>
          <p>{{ item.reason }}</p><p>{{ item.before.work_date }} · {{ stages[item.before.stage] }} · {{ item.before.hours ?? '未填' }} 小时</p>
          <p>{{ item.before.content }}</p><p>{{ item.before.outcome }}</p><p v-if="item.before.original">{{ item.before.original }}</p>
        </article>
      </details>
      <div class="wb-dialog-actions">
        <button type="button" class="wb-button" @click="emit('jump', 'calendar')">查看日历</button>
        <button type="button" class="wb-button" @click="emit('jump', 'analytics')">查看统计</button>
        <button v-if="entry.task_id || entry.pm_task_id" type="button" class="wb-button" @click="emit('jump', 'task')">查看关联任务</button>
        <button v-if="entry.can_edit" type="button" class="wb-button" @click="emit('change-mode', 'correct')">更正记录</button>
        <button v-if="entry.can_edit" type="button" class="wb-button wb-danger" @click="emit('change-mode', 'void')">作废</button>
        <button type="button" class="wb-button wb-primary" @click="close">关闭</button>
      </div>
    </template>
    <form v-else id="wb-log-form" class="wb-log-form" @submit.prevent="submit">
      <p class="wb-dialog-lede">{{ step === 'natural' ? '写下项目、日期与工作内容；识别后核对，不会立即写入'
        : step === 'void' ? '原文及历史保留；日历和分析不再计入本条记录'
        : recognized ? '检查预填字段，确认后一次保存并同步关联视图' : '记录一次，任务、日历、项目概览与统计共同引用' }}</p>
      <template v-if="step === 'natural'">
        <label><span>工作记录原文*<small class="entry-counter" aria-hidden="true">{{ raw.length }} / 4000</small></span>
          <textarea v-model="raw" required maxlength="4000" rows="5" placeholder="例如，今天在项目中完成接口回归，整理了复核材料，用时 2 小时。" @input="emit('draft', raw)" /></label>
        <p class="wb-muted">支持今天、昨天、具体日期、项目名或编号、测试阶段、任务名称和工时。无法唯一识别时需手动选择。</p>
      </template>
      <template v-else-if="step === 'void'">
        <p>{{ entry.content }}</p>
        <label>作废原因*<textarea v-model="reason" required maxlength="500" rows="3" /></label>
      </template>
      <template v-else>
        <div v-if="recognized" class="wb-callout">请核对识别结果：{{ form.projectId ? '项目已预填。' : '项目未能唯一识别，请手动选择。' }} 未识别的必填项请补齐。保存只记录过程，不完成任务或生成测试结论。</div>
        <div v-if="linked && !editLink" class="wb-linked">
          <div><strong>{{ linked.label }}</strong><small>{{ projects.find(p => String(p.id) === form.projectId)?.name }} · {{ stages[form.stage] }} · {{ form.work_date }}</small></div>
          <button type="button" class="wb-text" @click="editLink = true">调整关联</button>
        </div>
        <div v-show="!linked || editLink" class="wb-form-grid entry-group">
          <h3 class="form-section">记录归属</h3>
          <label>工作日期*<input v-model="form.work_date" type="date" required :max="today" /></label>
          <label>记录人*<input :value="entry?.person || person" readonly /></label>
          <label>所属项目*<select v-model="form.projectId" required :disabled="editing" @change="selectedTask = ''">
            <option value="">请选择项目</option><option v-for="p in projects" :key="p.id" :value="String(p.id)">{{ p.name }}</option>
          </select></label>
          <label>所属阶段*<select v-model="form.stage" required @change="selectedTask = ''">
            <option value="">请选择阶段</option><option v-for="(label, value) in stages" :key="value" :value="value" :disabled="value !== 'project' && !form.projectId">{{ value === 'project' ? '项目级工作' : label }}</option>
          </select></label>
          <label class="wb-span">关联任务*<select v-model="selectedTask" required>
            <option value="">请选择任务或明确不关联</option><option value="none">不关联任务</option>
            <option v-for="task in taskOptions" :key="task.value" :value="task.value">{{ task.label }}</option>
          </select></label>
          <small v-if="selectedTask === 'none'" class="wb-muted wb-span">独立记录会计入日历和统计，不会产生任务待办。</small>
        </div>
        <div class="wb-form-grid entry-outcome">
          <h3 class="form-section">工作与成果</h3>
          <label class="wb-span"><span>工作内容*<small class="entry-counter" aria-hidden="true">{{ form.content.length }} / 4000</small></span>
            <textarea v-model="form.content" required maxlength="4000" rows="3" placeholder="记录今天具体完成了哪些工作" /></label>
          <label class="wb-span"><span>成果说明*<small class="entry-counter" aria-hidden="true">{{ form.outcome.length }} / 4000</small></span>
            <textarea v-model="form.outcome" required maxlength="4000" rows="3" placeholder="写明结果、交付物或仍待处理的问题" /></label>
          <label>实际工时（小时，可选）<input v-model="form.hours" type="number" step="0.01" min="0" max="24" /></label>
          <details class="wb-source" :open="!!entry?.original || recognized"><summary>来源原文（可选）</summary>
            <textarea v-model="form.original" aria-label="来源原文" maxlength="4000" rows="3" />
          </details>
          <label v-if="editing" class="wb-span">修改原因*<textarea v-model="reason" required maxlength="500" rows="3" /></label>
        </div>
        <p class="wb-muted">工时为 0–24 小时。更正保留旧值，作废保留原文。</p>
      </template>
      <p v-if="error" role="alert" class="wb-error">{{ error }}</p>
      <section v-if="needsRefresh" class="wb-callout" aria-label="最新工作记录">
        <template v-if="conflict">
          <h3>最新记录 · 第 {{ conflict.version }} 版</h3>
          <p>{{ conflict.work_date }} · {{ stages[conflict.stage] }} · {{ conflict.task || '未关联任务' }} · {{ conflict.hours ?? '未填' }} 小时</p>
          <p>工作内容：{{ conflict.content }}</p><p>成果：{{ conflict.outcome }}</p>
          <p v-if="conflict.original">来源原文：{{ conflict.original }}</p>
          <p v-if="conflict.voided_at || !conflict.can_edit">当前记录已无法更改。</p>
          <button v-else type="button" class="wb-button" @click="mergeLatest">保留本次修改，采用最新版本继续核对</button>
        </template>
        <button v-else type="button" class="wb-button" @click="refreshConflict">重新读取最新记录</button>
      </section>
    </form>
    <template v-if="step !== 'detail'" #footer>
      <div class="wb-dialog-actions">
        <span class="wb-muted">保存成功后追加操作记录</span>
        <button type="button" class="wb-button" :disabled="busy" @click="close">取消</button>
        <button type="submit" form="wb-log-form" class="wb-button wb-primary" :class="{ 'wb-danger':step==='void' }" :disabled="busy || needsRefresh || step === 'natural' && loadingTasks">{{ busy ? '正在保存…' : step === 'natural' ? '识别并预填' : step === 'void' ? '确认作废' : editing ? '保存更正并留痕' : '确认保存并同步' }}</button>
      </div>
    </template>
  </el-dialog>
</template>

<style scoped>
.wb-log-form, .wb-detail, .wb-callout, .wb-dialog-actions { min-width:0; overflow-wrap:anywhere; }
.wb-log-form :is(input,textarea,select) { max-width:100%; min-width:0; }
@media (max-width:720px) { .wb-dialog-actions button, .wb-history summary { min-height:44px; } }
</style>
