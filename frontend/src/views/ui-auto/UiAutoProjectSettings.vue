<template>
  <div v-loading="loading" class="project-settings">
    <el-alert
      v-if="loadError"
      title="项目信息加载失败，请重试"
      type="error"
      show-icon
      :closable="false"
    >
      <el-button link type="primary" @click="load">重试</el-button>
    </el-alert>

    <template v-if="meta">
      <el-card class="project-info">
        <template #header>项目信息</template>
        <dl class="info-grid">
          <dt>项目名称</dt><dd>{{ meta.name || '-' }}</dd>
          <dt>环境地址</dt><dd>{{ environmentSummary }}</dd>
          <dt>项目 ID</dt><dd>{{ meta.id }}</dd>
          <dt>创建时间</dt><dd>{{ formatTime(meta.created_at) }}</dd>
          <dt>负责人</dt><dd>{{ meta.owner_username || '-' }}
            <el-button v-if="canManageAccessConfig" link type="primary" :loading="transferring" @click="transfer">改派负责人</el-button>
          </dd>
        </dl>
      </el-card>

      <template v-if="meta.can_manage">
        <el-card v-if="detailReady || loadError" class="settings-form">
          <template #header>编辑项目</template>
          <el-form ref="formRef" :model="formData" :rules="formRules" label-width="120px">
            <el-form-item label="项目名称" prop="name">
              <el-input v-model="formData.name" placeholder="请输入项目名称" />
            </el-form-item>
            <template v-if="canManageAccessConfig">
              <el-form-item
                label="环境地址"
                prop="environments"
                :error="envsInvalid ? `环境地址格式不正确：${envsInvalid}（需 http(s):// 完整 URL）` : ''"
              >
                <el-input
                  v-model="environmentsText"
                  type="textarea"
                  :rows="3"
                  placeholder="多个环境用逗号分隔，例如：https://dev.example.com,https://test.example.com"
                />
              </el-form-item>
              <el-form-item label="环境变量">
                <EnvVarsEditor ref="envVarsEditorRef" :environments="envList" />
              </el-form-item>
              <el-form-item label="HTTPS 证书放行">
                <el-switch v-model="formData.ignore_https_errors" />
                <span class="switch-hint">自签证书的内网环境开启（默认关；开启后该项目录制/执行不再被证书拦截）</span>
              </el-form-item>
            </template>
            <el-alert v-if="saveError" class="form-error" :title="saveError" type="error" :closable="false" />
            <el-form-item>
              <el-button type="primary" :loading="saving" :disabled="!detailReady" @click="save">保存修改</el-button>
              <el-button :disabled="saving || !detailReady" @click="cancelEdit">取消</el-button>
            </el-form-item>
          </el-form>
        </el-card>
        <el-card v-else class="settings-form">
          <template #header>编辑项目</template>
          <div v-loading="detailLoading" class="detail-loading">正在读取项目配置…</div>
        </el-card>

        <el-card class="danger-section">
          <template #header>危险操作</template>
          <p class="danger-hint">删除项目将同时删除其用例、元素和报告，且不可恢复。</p>
          <el-button type="danger" :loading="deleting" @click="removeProject">删除项目</el-button>
        </el-card>
      </template>

      <el-card v-if="meta.can_download" class="download-section">
        <template #header>客户端下载</template>
        <p class="section-hint">下载当前项目对应的 UI 自动化客户端。</p>
        <el-alert v-if="downloadError" class="download-error" :title="downloadError" type="error" :closable="false" />
        <el-button type="primary" :loading="downloading" @click="download">下载客户端</el-button>
      </el-card>
    </template>
  </div>
</template>

<script setup>
import { computed, nextTick, onMounted, reactive, ref } from 'vue'
import { onBeforeRouteLeave, useRoute, useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import dayjs from 'dayjs'

import { deleteProject, getProjectDetail, getProjectMeta, transferProjectOwner, updateProject } from '@/api/project'
import { downloadClient } from '@/api/uiAuto'
import EnvVarsEditor from '@/components/project/EnvVarsEditor.vue'
import { usePageLifecycle } from '@/composables/usePageLifecycle'
import { isValidHost } from '@/utils/validators'

defineOptions({ name: 'UiAutoProjectSettings' })

const route = useRoute()
const router = useRouter()
const life = usePageLifecycle()
const projectId = computed(() => Number(route.params.projectId))

const meta = ref(null)
const loading = ref(true)
const loadError = ref(false)
const detailLoading = ref(false)
const detailReady = ref(false)
const formRef = ref(null)
const envVarsEditorRef = ref(null)
const formData = reactive({ name: '', ignore_https_errors: false })
const environmentsText = ref('')
const initialPayload = ref(null)
const saving = ref(false)
const saveError = ref('')
const downloading = ref(false)
const downloadError = ref('')
const deleting = ref(false)
let allowLeave = false

const envList = computed(() => environmentsText.value
  .split(',').map((item) => item.trim()).filter((item) => item))
const environmentSummary = computed(() => (meta.value?.environments || []).join('、') || '-')
const canManageAccessConfig = computed(() => ['owner', 'supervisor'].includes(meta.value?.role))
const formatTime = (time) => (time ? dayjs(time).format('YYYY-MM-DD HH:mm:ss') : '-')
const envsInvalid = computed(() => envList.value.find((env) => !isValidHost(env)) || null)
const formRules = {
  name: [{ required: true, message: '请输入项目名称', trigger: 'blur' }],
}

const buildPayload = () => {
  const payload = { name: formData.name }
  if (canManageAccessConfig.value) Object.assign(payload, {
    environments: [...envList.value],
    env_vars: envVarsEditorRef.value?.collectEnvVars() || {},
    ignore_https_errors: formData.ignore_https_errors,
  })
  return payload
}
const dirty = computed(() => (
  detailReady.value && initialPayload.value && JSON.stringify(buildPayload()) !== JSON.stringify(initialPayload.value)
))

const applyPayload = (payload) => {
  formData.name = payload.name
  if (!canManageAccessConfig.value) return
  formData.ignore_https_errors = payload.ignore_https_errors === true
  environmentsText.value = (payload.environments || []).join(',')
  envVarsEditorRef.value?.fillEnvVars(payload.env_vars)
}

const load = async () => {
  const gen = life.begin('load')
  const controller = life.newController()
  loading.value = true
  loadError.value = false
  detailReady.value = false
  initialPayload.value = null
  meta.value = null
  try {
    const metaRes = await getProjectMeta(projectId.value, { signal: controller.signal })
    if (life.isStale(gen, 'load')) return
    meta.value = metaRes?.data || null
    if (meta.value?.can_manage && canManageAccessConfig.value) {
      detailLoading.value = true
      const detailRes = await getProjectDetail(projectId.value, { signal: controller.signal })
      if (life.isStale(gen, 'load')) return
      const detail = detailRes?.data || {}
      const payload = {
        name: detail.name || '',
        environments: detail.environments || [],
        env_vars: detail.env_vars || {},
        ignore_https_errors: detail.ignore_https_errors === true,
      }
      applyPayload(payload)
      detailReady.value = true
      await nextTick()
      if (life.isStale(gen, 'load')) return
      envVarsEditorRef.value?.fillEnvVars(payload.env_vars)
      initialPayload.value = payload
    } else if (meta.value?.can_manage) {
      applyPayload({ name: meta.value.name })
      detailReady.value = true
      initialPayload.value = buildPayload()
    }
  } catch (error) {
    if (life.isStale(gen, 'load')) return
    loadError.value = true
    if (!error?.__handled) ElMessage.error(error?.message || '获取项目信息失败')
  } finally {
    if (!life.isStale(gen, 'load')) {
      loading.value = false
      detailLoading.value = false
    }
  }
}

const save = async () => {
  try {
    await formRef.value.validate()
  } catch {
    return
  }
  if (canManageAccessConfig.value && envsInvalid.value) {
    saveError.value = `环境地址格式不正确：${envsInvalid.value}（需 http(s):// 完整 URL）`
    return
  }
  const gen = life.begin('save')
  saving.value = true
  saveError.value = ''
  const payload = buildPayload()
  try {
    await updateProject(projectId.value, payload)
    if (life.isStale(gen, 'save')) return
    initialPayload.value = payload
    meta.value = { ...meta.value, name: payload.name,
      ...(payload.environments ? { environments: payload.environments } : {}) }
    ElMessage.success('项目修改成功')
  } catch (error) {
    if (life.isStale(gen, 'save')) return
    if (error?.response?.status === 400) {
      saveError.value = error.response.data?.message || '项目信息校验失败'
    } else if (!error?.__handled) {
      ElMessage.error(error?.message || '保存失败')
    }
  } finally {
    if (!life.isStale(gen, 'save')) saving.value = false
  }
}

const transferring = ref(false)
const transfer = async () => {
  const id = projectId.value
  let username
  try {
    const input = await ElMessageBox.prompt('输入新负责人的平台用户名', '改派负责人', {
      confirmButtonText: '确认改派', cancelButtonText: '取消', inputPattern: /\S/, inputErrorMessage: '请输入用户名',
    })
    username = input.value.trim()
  } catch {
    return
  }
  if (projectId.value !== id) return
  transferring.value = true
  try {
    const { data } = await transferProjectOwner(id, username)
    if (projectId.value === id && meta.value) meta.value.owner_username = data.owner_username
    ElMessage.success('负责人已更新')
  } catch (error) {
    if (!error?.__handled) ElMessage.error(error?.response?.data?.message || '改派负责人失败')
  } finally {
    transferring.value = false
  }
}

const cancelEdit = () => {
  if (!initialPayload.value) return
  applyPayload(initialPayload.value)
  saveError.value = ''
  formRef.value?.clearValidate()
}

const download = async () => {
  if (downloading.value) return
  const gen = life.begin('download')
  downloading.value = true
  downloadError.value = ''
  try {
    const blob = await downloadClient(projectId.value)
    if (life.isStale(gen, 'download')) return
    const link = document.createElement('a')
    link.href = URL.createObjectURL(blob)
    link.download = `client_${projectId.value}.zip`
    document.body.appendChild(link)
    link.click()
    document.body.removeChild(link)
    URL.revokeObjectURL(link.href)
    ElMessage.success('客户端下载成功')
  } catch (error) {
    if (life.isStale(gen, 'download')) return
    downloadError.value = error?.message || '客户端下载失败，请重试'
    if (!error?.__handled) ElMessage.error(downloadError.value)
  } finally {
    if (!life.isStale(gen, 'download')) downloading.value = false
  }
}

const removeProject = async () => {
  try {
    await ElMessageBox.confirm(
      `确定要删除项目「${meta.value.name}」吗？此操作将同时删除该项目下的所有用例、元素和报告，且不可恢复！`,
      '警告',
      { confirmButtonClass: 'ui-danger-confirm', confirmButtonText: '确定删除', cancelButtonText: '取消', type: 'warning' },
    )
  } catch {
    return
  }
  const gen = life.begin('delete')
  deleting.value = true
  try {
    await deleteProject(projectId.value)
    if (life.isStale(gen, 'delete')) return
    allowLeave = true
    ElMessage.success('删除成功')
    await router.replace('/ui-auto/overview')
  } catch (error) {
    if (!life.isStale(gen, 'delete') && !error?.__handled) ElMessage.error(error?.message || '删除失败')
  } finally {
    if (!life.isStale(gen, 'delete')) deleting.value = false
  }
}

onBeforeRouteLeave(async () => {
  if (allowLeave || !dirty.value) return true
  try {
    await ElMessageBox.confirm(
      '项目信息有未保存修改，离开后将丢失这些修改。',
      '离开项目信息',
      { confirmButtonText: '离开', cancelButtonText: '继续编辑', type: 'warning' },
    )
    return true
  } catch {
    return false
  }
})

onMounted(load)
</script>

<style scoped>
.project-settings {
  display: flex;
  flex-direction: column;
  gap: 16px;
}

.info-grid {
  display: grid;
  grid-template-columns: 100px 1fr;
  gap: 12px 16px;
  margin: 0;
}

.info-grid dt {
  color: var(--fg-2);
}

.info-grid dd {
  margin: 0;
  word-break: break-all;
}

.settings-form :deep(.el-form) {
  max-width: 760px;
}

.switch-hint,
.section-hint {
  margin-left: 10px;
  color: var(--fg-2);
  font-size: 12px;
}

.section-hint {
  margin: 0 0 12px;
}

.form-error,
.download-error {
  margin-bottom: 16px;
}

.detail-loading {
  min-height: 80px;
  padding: 20px 0;
  color: var(--fg-2);
}

.danger-hint {
  color: var(--danger);
}
</style>
