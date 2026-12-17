<template>
  <!-- US-NAV-02 B2：新建/编辑项目对话框（沿用原列表页字段与校验口径） -->
  <el-dialog
    v-model="visible"
    :title="mode === 'create' ? '新建项目' : '编辑项目'"
    width="500px"
    :close-on-click-modal="false"
  >
    <el-form ref="formRef" v-loading="detailLoading" :model="formData" :rules="formRules" label-width="100px">
      <el-form-item label="项目名称" prop="name">
        <el-input v-model="formData.name" placeholder="请输入项目名称" />
      </el-form-item>
      <template v-if="props.canManageAccessConfig">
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
        <!-- #114：环境键值（{{env.x}} 取值来源）——按环境地址分组配置，随执行环境下发 -->
        <el-form-item label="环境变量">
          <EnvVarsEditor ref="envVarsEditorRef" :environments="envList" />
        </el-form-item>
        <!-- US-ENV-01 BR-3 项目级入口：HTTPS 证书放行（自签证书内网环境开启） -->
        <el-form-item label="HTTPS 证书放行">
          <el-switch v-model="formData.ignore_https_errors" />
          <span class="switch-hint">自签证书的内网环境开启（默认关；开启后该项目录制/执行不再被证书拦截）</span>
        </el-form-item>
      </template>
    </el-form>
    <template #footer>
      <!-- 状态提示放页脚：表单被 v-loading 遮罩覆盖，放表单内会看不见 -->
      <div class="dialog-footer">
        <span v-if="detailStateVisible" class="detail-hint">
          <template v-if="detailLoading">正在读取环境变量…</template>
          <template v-else>
            <span class="detail-hint-error">环境变量读取失败，可重试</span>
            <el-button link type="primary" size="small" @click="retryDetail">重试</el-button>
          </template>
        </span>
        <span>
          <el-button @click="visible = false">取消</el-button>
          <el-button type="primary" :loading="submitting" :disabled="submitDisabled" @click="handleSubmit">确定</el-button>
        </span>
      </div>
    </template>
  </el-dialog>
</template>

<script setup>
import { computed, reactive, ref, watch } from 'vue'
import { ElMessage } from 'element-plus'

import { createProject, getProjectDetail, updateProject } from '@/api/project'
import EnvVarsEditor from '@/components/project/EnvVarsEditor.vue'
import { isValidHost } from '@/utils/validators'

const props = defineProps({
  canManageAccessConfig: { type: Boolean, default: false },
})
const emit = defineEmits(['saved'])

const visible = ref(false)
const mode = ref('create')
const submitting = ref(false)
const detailLoading = ref(false)
const formRef = ref(null)
const envVarsEditorRef = ref(null)
const formData = reactive({ id: null, name: '', ignore_https_errors: false })
const environmentsText = ref('')
const envList = computed(() => environmentsText.value
  .split(',').map((s) => s.trim()).filter((s) => s))

let pendingEnvVars = {}
const resetEnvVars = () => {
  pendingEnvVars = {}
  envVarsEditorRef.value?.resetEnvVars()
}
const fillEnvVars = (envVars) => {
  pendingEnvVars = envVars || {}
  envVarsEditorRef.value?.fillEnvVars(pendingEnvVars)
}
watch(envVarsEditorRef, (editor) => {
  if (editor) editor.fillEnvVars(pendingEnvVars)
})
const collectEnvVars = () => envVarsEditorRef.value?.collectEnvVars() || {}

// BUG-024：环境地址逐条格式校验（执行对话框预填来源，上游拦截）
const envsInvalid = computed(() => {
  const envs = environmentsText.value.split(',').map((s) => s.trim()).filter((s) => s)
  return envs.find((e) => !isValidHost(e)) || null
})

const formRules = {
  name: [{ required: true, message: '请输入项目名称', trigger: 'blur' }],
}

let openToken = 0
// 提交在途的代次：重开对话框时递增，旧提交的续段（visible/emit/finally）一律不得再执行
let submitSeq = 0

// 每次打开对话框递增：旧详情回来时 token 不匹配直接丢弃，避免回填到新对话框
const bumpToken = () => {
  openToken += 1
  return openToken
}

// 详情读取失败标记：编辑态取不到原值时禁止提交（payload 里的空 env_vars 会清空后端原值）
const detailError = ref(false)

const loadDetail = async (id, token) => {
  detailLoading.value = true
  detailError.value = false
  try {
    const res = await getProjectDetail(id)
    if (token !== openToken) return
    const envVars = res?.data?.env_vars
    if (envVars && typeof envVars === 'object') {
      fillEnvVars(envVars)
    } else {
      // 响应缺 env_vars 时同样无法确认原值，按失败处理
      detailError.value = true
    }
  } catch (error) {
    if (token === openToken) detailError.value = true
  } finally {
    if (token === openToken) detailLoading.value = false
  }
}

const openCreate = () => {
  bumpToken()
  submitSeq += 1
  submitting.value = false
  mode.value = 'create'
  detailLoading.value = false
  detailError.value = false
  formData.id = null
  formData.name = ''
  formData.ignore_https_errors = false
  environmentsText.value = ''
  resetEnvVars()
  visible.value = true
}

const openEdit = (project) => {
  const token = bumpToken()
  submitSeq += 1
  submitting.value = false
  mode.value = 'edit'
  detailLoading.value = false
  detailError.value = false
  formData.id = project?.id ?? null
  formData.name = project?.name || ''
  formData.ignore_https_errors = project?.ignore_https_errors === true  // US-ENV-01 回填
  environmentsText.value = (project?.environments || []).join(',')
  fillEnvVars(project?.env_vars)
  visible.value = true
  if (!props.canManageAccessConfig || !project?.id || project.env_vars !== undefined) return
  // 导航栈可访问列表行不含 env_vars：补拉详情只回填环境键值，避免提交空对象清掉已有配置
  loadDetail(project.id, token)
}

const retryDetail = () => {
  if (mode.value !== 'edit' || detailLoading.value || !formData.id) return
  loadDetail(formData.id, bumpToken())
}

// 编辑态原值未确认（读取中/读取失败）时提交入口保持禁用
const detailStateVisible = computed(() => props.canManageAccessConfig && mode.value === 'edit'
  && (detailLoading.value || detailError.value))
const submitDisabled = computed(() => (props.canManageAccessConfig && !!envsInvalid.value) || detailStateVisible.value)

const handleSubmit = async () => {
  // 二次守卫：按钮禁用之外再拦住直接调用，防止空 env_vars 覆盖后端已有配置
  if (detailStateVisible.value) return
  const seq = ++submitSeq
  const idAtSubmit = formData.id
  const tokenAtSubmit = openToken
  const staleSubmit = () => seq !== submitSeq || tokenAtSubmit !== openToken
  try {
    await formRef.value.validate()
    submitting.value = true
    const payload = { name: formData.name }
    if (props.canManageAccessConfig) {
      const envs = environmentsText.value
        .split(',')
        .map((s) => s.trim())
        .filter((s) => s)
      const badEnv = envs.find((e) => !isValidHost(e))
      if (badEnv) {
        ElMessage.warning(`环境地址格式不正确：${badEnv}（需 http(s):// 完整 URL）`)
        return
      }
      Object.assign(payload, {
        environments: envs,
        env_vars: collectEnvVars(),  // #114：环境键值（{环境地址: {键: 值}}）
        ignore_https_errors: formData.ignore_https_errors,  // US-ENV-01 提交开关值
      })
    }
    if (mode.value === 'create') {
      const res = await createProject(payload)
      // 重开对话框/切到别的项目后，旧提交不得关闭新对话框、不得触发 saved 直进
      if (staleSubmit()) return
      ElMessage.success('项目创建成功')
      visible.value = false
      // 消耗 POST 响应 {id}：调用方据此直达新项目概览
      emit('saved', { mode: 'create', id: Number(res?.data?.id), name: payload.name })
    } else {
      await updateProject(idAtSubmit, payload)
      if (staleSubmit()) return
      ElMessage.success('项目修改成功')
      visible.value = false
      emit('saved', { mode: 'edit', id: idAtSubmit, name: payload.name })
    }
  } catch (error) {
    if (error !== 'cancel' && !error?.__handled) {
      ElMessage.error(error.message || '操作失败')
    }
  } finally {
    if (seq === submitSeq) submitting.value = false
  }
}

defineExpose({ openCreate, openEdit })
</script>

<style scoped>
/* US-NAV-02 B2：详情读取状态（编辑态原值未确认时提示 + 重试） */
.dialog-footer {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.detail-hint {
  font-size: 12px;
  color: var(--fg-2);
}

.detail-hint-error {
  color: var(--danger);
}
</style>
