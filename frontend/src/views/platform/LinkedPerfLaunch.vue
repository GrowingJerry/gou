<script setup>
import { computed, ref, watch } from 'vue'
import { optionsAll, run as runAction } from '@/api/platform'
import { contractError, toId } from './ContractState'
import { format } from './catalog'

const props = defineProps({ project: Number, manage: Boolean, run: Object, kind: String })
const runId = computed(() => toId(props.run?.id))
const eligible = computed(() => props.manage && !!toId(props.project) && !!runId.value &&
  ['manual', 'contract'].includes(props.kind) && props.run.status === 'passed' && props.run.perf_eligible === true)
const phase = ref('closed'), choices = ref([]), selected = ref(''), error = ref(''), receipt = ref(null), resultId = ref(null)
let generation = 0
watch([() => props.project, () => props.kind, runId, eligible], (_, __, onCleanup) => {
  close()
  onCleanup(() => generation++)
}, { immediate: true, flush: 'sync' })
function close() {
  generation++; phase.value = 'closed'; choices.value = []; selected.value = ''; error.value = ''; receipt.value = null; resultId.value = null
}
async function readScenarios() {
  if (!eligible.value || !['closed', 'read-error'].includes(phase.value)) return
  const token = ++generation
  phase.value = 'loading'; error.value = ''
  try {
    const rows = await optionsAll(props.project, 'scenarios')
    if (token !== generation) return
    choices.value = rows.filter(row => toId(row.id))
    phase.value = 'ready'
  } catch (e) {
    if (token !== generation) return
    error.value = contractError(e, '无法读取当前项目的冒烟负载场景'); phase.value = 'read-error'
  }
}
async function launch() {
  const id = toId(selected.value)
  if (!eligible.value || phase.value !== 'ready' || !id || !choices.value.some(row => toId(row.id) === id)) return
  const token = generation
  phase.value = 'submitting'; error.value = ''
  try {
    const { data } = await runAction(props.project, 'perf', { id, upstream: { kind: props.kind, id: runId.value } })
    if (token !== generation) return
    resultId.value = toId(data?.run_id)
    if (typeof data?.status !== 'string' || !data.status) {
      phase.value = 'unknown'; error.value = '回执未提供性能运行状态，请先核对性能运行记录。'; return
    }
    receipt.value = data; phase.value = 'received'
  } catch (e) {
    if (token !== generation) return
    const status = e.response?.status, state = e.response?.data?.data?.state
    phase.value = !status || status >= 500 || state ? 'unknown' : 'ready'
    if (phase.value === 'unknown') resultId.value = toId(e.response?.data?.data?.run_id)
    error.value = contractError(e, '未收到冒烟负载回执')
  }
}
</script>

<template>
  <div v-if="eligible" class="linked-perf">
    <button v-if="phase === 'closed'" type="button" class="wb-text" @click="readScenarios">选择冒烟负载场景</button>
    <template v-else>
      <p v-if="phase === 'loading'" role="status">正在读取当前项目的冒烟负载场景…</p>
      <template v-if="['ready', 'submitting'].includes(phase)">
        <template v-if="choices.length">
          <label>当前项目冒烟负载场景<select v-model="selected" aria-label="当前项目冒烟负载场景" :disabled="phase === 'submitting'" @change="error = ''">
            <option disabled value="">请选择场景</option>
            <option v-for="row in choices" :key="row.id" :value="row.id">{{ row.name }} (#{{ row.id }})</option>
          </select></label>
          <small>核对目标授权与环境容量后启动；仅采样服务端允许的只读请求。</small>
          <button type="button" class="wb-button" :disabled="phase !== 'ready' || !selected" @click="launch">{{ phase === 'submitting' ? '正在等待服务端回执…' : '启动冒烟负载' }}</button>
        </template>
        <p v-else role="status">当前项目暂无冒烟负载场景。<router-link :to="{ path: '/perf-test', query: { project, section: 'config' } }">配置冒烟负载场景</router-link></p>
      </template>
      <p v-if="error" class="wb-error" role="alert">{{ error }}</p>
      <button v-if="phase === 'read-error'" type="button" class="wb-text" @click="readScenarios">重新读取场景</button>
      <p v-if="receipt" role="status" aria-label="冒烟负载回执">冒烟负载：{{ format(receipt.status) }}
        <router-link v-if="toId(receipt.report_id)" :to="{ path: '/test-reports', query: { project, record: receipt.report_id } }">查看报告 #{{ receipt.report_id }}</router-link>
      </p>
      <router-link v-if="phase === 'unknown' || phase === 'received'" :to="{ path: '/perf-test', query: { project, section: 'runs', ...(resultId ? { record: resultId } : {}) } }">{{ phase === 'unknown' ? '先核对性能运行记录，请勿重复启动' : '查看性能运行记录' }}</router-link>
      <button v-else-if="phase !== 'submitting'" type="button" class="wb-text" @click="close">取消</button>
    </template>
  </div>
</template>

<style scoped>
.linked-perf { display: grid; justify-items: start; gap: 6px; margin-top: 6px; }
.linked-perf label { display: grid; gap: 4px; max-width: 100%; }
.linked-perf select { max-width: 100%; }
.linked-perf p { margin: 0; }
.linked-perf small { color: var(--wb-muted); }
</style>
