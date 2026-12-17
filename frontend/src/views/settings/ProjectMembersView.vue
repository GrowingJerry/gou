<template>
  <section class="members-page" aria-label="项目成员">
    <header v-if="!embedded" class="members-header">
      <div>
        <h1 id="members-title">项目成员</h1>
        <p>普通用户需要加入项目后才能参与任务和填报记录；主管默认可以查看全部项目。</p>
      </div>
    </header>

    <p v-if="!current" class="list-state" role="status">请先在右上角选择一个项目。</p>
    <template v-else>
      <div class="members-toolbar">
        <div class="members-project">
          <strong>{{ current.name }}</strong>
          <span>项目 #{{ current.id }}<template v-if="!loading && !error"> · {{ rows.length }} 位成员</template></span>
        </div>
        <div v-if="canManage" class="members-add">
          <input v-model="query" type="search" aria-label="搜索候选用户名" placeholder="搜索候选用户名" />
          <el-select v-model="selected" multiple collapse-tags collapse-tags-tooltip :multiple-limit="50"
            placeholder="选择要加入项目的普通用户" aria-label="选择要加入项目的普通用户"
            :loading="loading" :disabled="saving" class="members-select">
            <el-option v-for="user in options" :key="user.id" :label="user.username" :value="user.id" />
          </el-select>
          <el-pagination v-if="candidateTotal > pageSize" layout="prev, pager, next"
            :current-page="page" :page-size="pageSize" :total="candidateTotal" @current-change="changePage" />
          <el-button type="primary" :loading="saving" :disabled="!selected.length || saving" @click="add">添加成员</el-button>
        </div>
      </div>

      <div class="members-panel" :aria-busy="loading">
        <p v-if="loading && !rows.length" class="list-state" role="status">正在加载成员…</p>
        <div v-else-if="error" class="list-state" role="alert">
          {{ error }} <el-button plain @click="load">重试</el-button>
        </div>
        <table v-else aria-label="项目成员列表">
          <thead><tr><th scope="col">用户名</th><th scope="col">角色</th><th scope="col">项目身份</th><th scope="col">操作</th></tr></thead>
          <tbody>
            <tr v-for="row in rows" :key="row.id">
              <td>{{ row.username }}</td>
              <td>{{ row.role === 'supervisor' ? '测试主管' : '普通用户' }}</td>
              <td><el-tag v-if="row.is_owner" size="small" type="info">项目负责人</el-tag><span v-else>项目成员</span></td>
              <td>
                <template v-if="canManage && row.removable">
                  <el-button v-if="row.role === 'tester'" link :disabled="saving" @click="reset(row)">重置密码</el-button>
                  <el-button link type="danger" :disabled="saving"
                    :aria-label="`移除成员 ${row.username}`" @click="remove(row)">移除</el-button>
                </template>
                <span v-else aria-label="项目负责人不可移除">—</span>
              </td>
            </tr>
          </tbody>
        </table>
        <p v-if="!loading && !error && !rows.length" class="list-state" role="status">暂无成员</p>
      </div>
    </template>
  </section>
</template>

<script setup>
import { computed, ref, watch } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { addProjectMembers, getProjectMembers, removeProjectMember } from '@/api/project'
import { resetUserPassword } from '@/api/auth'

const props = defineProps({
  embedded: Boolean,
  projects: { type: Array, default: () => [] },
  current: Object,
  loading: Boolean,
  loadError: Boolean,
})

const emit = defineEmits(['changed'])
const rows = ref([])
const candidates = ref([])
const selected = ref([])
const retained = ref([])
const canManage = ref(false)
const query = ref('')
const page = ref(1)
const pageSize = 20
const candidateTotal = ref(0)
const options = computed(() => {
  const visible = new Map(candidates.value.map(user => [user.id, user]))
  for (const user of retained.value) {
    if (selected.value.includes(user.id)) visible.set(user.id, user)
  }
  return [...visible.values()]
})

function changePage(value) {
  page.value = value
  load()
}
const loading = ref(false)
const saving = ref(false)
const error = ref('')
let generation = 0

const projectId = computed(() => props.current?.id)
const messageOf = (e, fallback) => e?.response?.data?.message || e?.message || fallback

async function load() {
  if (!projectId.value) return
  const current = ++generation
  loading.value = true
  error.value = ''
  try {
    const { data } = await getProjectMembers(projectId.value, {
      params: { q: query.value, page: page.value, page_size: pageSize },
    })
    if (current !== generation) return
    retained.value = options.value.filter(user => selected.value.includes(user.id))
    canManage.value = data?.can_manage === true
    candidateTotal.value = data?.candidate_total || 0
    rows.value = Array.isArray(data?.results) ? data.results : []
    candidates.value = Array.isArray(data?.candidates) ? data.candidates : []
  } catch (e) {
    if (current !== generation) return
    rows.value = []
    candidates.value = []
    canManage.value = false
    error.value = messageOf(e, '成员列表加载失败')
  } finally {
    if (current === generation) loading.value = false
  }
}

watch(query, () => { changePage(1) }, { flush: 'sync' })
watch(projectId, () => {
  generation++
  selected.value = []
  retained.value = []
  rows.value = []
  candidates.value = []
  canManage.value = false
  page.value = 1
  if (query.value) query.value = ''
  else load()
}, { immediate: true })

async function add() {
  if (!projectId.value || !selected.value.length || saving.value) return
  saving.value = true
  try {
    await addProjectMembers(projectId.value, selected.value)
    ElMessage.success('成员已添加')
    emit('changed')
    selected.value = []
    await load()
  } catch (e) {
    ElMessage.error(messageOf(e, '添加成员失败'))
  } finally {
    saving.value = false
  }
}

async function reset(row) {
  if (!row.removable || row.role !== 'tester' || saving.value) return
  try {
    await ElMessageBox.confirm(`重置「${row.username}」的密码后，原密码立即失效。`, '重置密码', {
      type: 'warning', confirmButtonText: '重置', cancelButtonText: '取消',
    })
  } catch {
    return
  }
  saving.value = true
  try {
    const { data } = await resetUserPassword(row.id)
    await ElMessageBox.alert(`临时密码：${data.temporary_password}`, '密码已重置', { confirmButtonText: '我已记录' })
  } catch (e) {
    ElMessage.error(messageOf(e, '重置密码失败'))
  } finally {
    saving.value = false
  }
}

async function remove(row) {
  if (!projectId.value || saving.value) return
  try {
    await ElMessageBox.confirm(`移除「${row.username}」后，该用户将无法访问此项目。`, '移除项目成员', {
      type: 'warning', confirmButtonText: '移除', cancelButtonText: '取消',
    })
  } catch {
    return
  }
  saving.value = true
  try {
    await removeProjectMember(projectId.value, row.id)
    ElMessage.success('成员已移除')
    emit('changed')
    await load()
  } catch (e) {
    ElMessage.error(messageOf(e, '移除成员失败'))
  } finally {
    saving.value = false
  }
}
</script>

<style scoped>
.members-page { max-width: 960px; margin: 0 auto; color: var(--ui-text); }
.members-header { display: flex; align-items: flex-start; justify-content: space-between; gap: var(--space-4); margin-bottom: var(--space-5); }
.members-header h1 { margin: 0; font-size: var(--ui-title); }
.members-header p { margin: var(--space-2) 0 0; color: var(--ui-muted); }
.members-toolbar { display: flex; align-items: center; justify-content: space-between; gap: var(--space-4); flex-wrap: wrap; margin-bottom: var(--space-4); }
.members-project { display: flex; flex-direction: column; gap: 2px; }
.members-project span { color: var(--ui-muted); font-size: var(--ui-caption); }
.members-add { display: flex; flex-wrap: wrap; align-items: center; gap: var(--space-2); flex: 1; justify-content: flex-end; min-width: 280px; }
.members-select { width: min(100%, 22rem); }
.members-panel { border: 1px solid var(--ui-hairline); border-radius: var(--ui-radius); background: var(--ui-surface); overflow: hidden; }
table { width: 100%; border-collapse: collapse; font-size: var(--ui-body); }
th, td { padding: var(--space-3) var(--space-4); text-align: left; overflow-wrap: anywhere; }
th { color: var(--ui-muted); font-weight: 600; background: var(--ui-subtle); }
td { border-top: 1px solid var(--ui-hairline); }
th:last-child, td:last-child { text-align: right; white-space: nowrap; }
.list-state { padding: var(--space-5); margin: 0; }
@media (max-width: 700px) {
  .members-toolbar { align-items: stretch; }
  .members-add { flex-basis:100%; min-width:0; justify-content: flex-start; }
  .members-add input { width:100%; min-height:44px; }
  .members-panel { overflow-x:auto; }
  .members-panel th, .members-panel td { padding:8px; }
  .members-panel td:last-child { white-space: normal; }
  .members-panel td:last-child button { min-height:44px; margin:0 4px; }
  .members-select { width: 100%; }
}
</style>
