<template>
  <div class="ai-provider-page">
      <!-- 当前配置 -->
      <el-card class="panel-card">
        <template #header>
          <div class="card-header">
            <span>当前配置</span>
            <el-button text type="primary" :loading="loading" @click="fetchAll">刷新</el-button>
          </div>
        </template>
        <el-descriptions :column="2" border>
          <el-descriptions-item label="当前 Provider">{{ current.current_provider || '-' }}</el-descriptions-item>
          <el-descriptions-item label="模型">{{ current.model || '-' }}</el-descriptions-item>
          <el-descriptions-item label="base_url">{{ current.base_url || '-' }}</el-descriptions-item>
          <el-descriptions-item label="更新时间">{{ formatTime(current.updated_at) }}</el-descriptions-item>
          <el-descriptions-item label="扩展参数（extra）" :span="2">
            <code>{{ JSON.stringify(current.extra || {}) }}</code>
          </el-descriptions-item>
        </el-descriptions>

        <div class="provider-badges">
          <span
            v-for="p in providers"
            :key="p.name"
            class="provider-badge"
            :class="{ unavailable: !p.available }"
          >
            <el-tag :type="p.available ? 'success' : 'danger'" size="small">{{ p.name }}</el-tag>
            <span class="badge-reason">{{ p.available ? '可用' : (p.reason || '不可用') }}</span>
          </span>
        </div>
      </el-card>

      <!-- 切换表单 -->
      <el-card class="panel-card">
        <template #header><span>切换 Provider</span></template>

        <div class="preset-row">
          <span class="preset-label">预设一键填充：</span>
          <el-button size="small" @click="applyPreset('ollama')">本地 Ollama</el-button>
          <el-button size="small" @click="applyPreset('kimi')">Kimi Code（在线）</el-button>
          <el-button size="small" @click="applyPreset('deepseek')">DeepSeek（在线）</el-button>
        </div>

        <el-alert
          v-if="form.current_provider === 'openai_compat'"
          type="warning"
          :closable="false"
          class="key-alert"
          title="在线模型需运维先在 backend/.env 配置 AI_ONLINE_API_KEY（密钥不落库、本页不显示）；Kimi Code 模型仅允许 temperature=1"
        />

        <el-form label-width="130px" class="switch-form">
          <el-form-item label="Provider">
            <el-select v-model="form.current_provider" style="width: 260px">
              <el-option label="ollama（本地）" value="ollama" />
              <el-option label="openai_compat（在线）" value="openai_compat" />
            </el-select>
          </el-form-item>
          <el-form-item label="模型名">
            <el-input v-model="form.model" placeholder="如 qwen3:28b / kimi-for-coding / deepseek-chat" style="width: 420px" />
          </el-form-item>
          <el-form-item label="base_url">
            <el-input v-model="form.base_url" placeholder="http(s):// 服务地址" style="width: 420px" />
          </el-form-item>
          <template v-if="form.current_provider === 'openai_compat'">
            <el-form-item label="temperature">
              <el-input-number v-model="form.temperature" :min="0" :max="2" :step="0.1" />
            </el-form-item>
            <el-form-item label="max_tokens">
              <el-input-number v-model="form.max_tokens" :min="256" :max="128000" :step="1024" />
            </el-form-item>
          </template>
          <el-form-item>
            <el-button type="primary" :loading="submitting" @click="handleSubmit">确认切换</el-button>
            <el-button @click="fillFromCurrent">还原为当前配置</el-button>
          </el-form-item>
        </el-form>
      </el-card>
  </div>
</template>

<script setup>
import { onMounted, reactive, ref } from 'vue'
import { ElMessage } from 'element-plus'

import { getAIProviders, switchAIProvider } from '@/api/uiAuto'

const loading = ref(false)
const submitting = ref(false)
const providers = ref([])
const current = ref({})

const form = reactive({
  current_provider: 'ollama',
  model: '',
  base_url: '',
  temperature: 0.2,
  max_tokens: 4096,
})

// 预设与《部署运维手册》4.1 表格同款；Kimi Code 仅允许 temperature=1
const PRESETS = {
  ollama: { current_provider: 'ollama', model: 'qwen3:28b', base_url: 'http://127.0.0.1:11434' },
  kimi: {
    current_provider: 'openai_compat', model: 'kimi-for-coding',
    base_url: 'https://api.kimi.com/coding/v1', temperature: 1, max_tokens: 16384,
  },
  deepseek: {
    current_provider: 'openai_compat', model: 'deepseek-chat',
    base_url: 'https://api.deepseek.com', temperature: 0.2, max_tokens: 4096,
  },
}

const applyPreset = (key) => {
  Object.assign(form, PRESETS[key])
  if (form.current_provider === 'ollama') {
    form.temperature = 0.2
    form.max_tokens = 4096
  }
}

const fillFromCurrent = () => {
  form.current_provider = current.value.current_provider || 'ollama'
  form.model = current.value.model || ''
  form.base_url = current.value.base_url || ''
  const extra = current.value.extra || {}
  form.temperature = extra.temperature ?? 0.2
  form.max_tokens = extra.max_tokens ?? 4096
}

const fetchAll = async () => {
  loading.value = true
  try {
    const res = await getAIProviders()
    providers.value = res.data.providers || []
    current.value = res.data.current || {}
    fillFromCurrent()
  } finally {
    loading.value = false
  }
}

const handleSubmit = async () => {
  if (!form.model.trim()) {
    ElMessage.warning('请填写模型名')
    return
  }
  submitting.value = true
  try {
    const payload = {
      current_provider: form.current_provider,
      model: form.model.trim(),
      base_url: form.base_url.trim(),
      // extra 透传为模型请求参数；ollama 不需要，给空对象保持配置行干净
      extra: form.current_provider === 'openai_compat'
        ? { temperature: form.temperature, max_tokens: form.max_tokens }
        : {},
    }
    await switchAIProvider(payload)
    ElMessage.success('Provider 已切换')
    await fetchAll()
  } finally {
    submitting.value = false
  }
}

const formatTime = (t) => (t ? t.replace('T', ' ').slice(0, 19) : '-')

onMounted(fetchAll)
</script>

<style scoped>
.ai-provider-page {
  width: 100%;
  max-width: none;
}

.panel-card {
  margin-bottom: 20px;
  border-radius: var(--radius-lg);
  border: 1px solid var(--glass-border);
  background: linear-gradient(152deg, var(--glass-bg) 0%, var(--glass-bg-2) 100%);
  backdrop-filter: blur(var(--glass-blur)) saturate(170%);
  -webkit-backdrop-filter: blur(var(--glass-blur)) saturate(170%);
  box-shadow: 0 18px 44px -28px rgba(23, 74, 178, 0.28), inset 0 1px 0 rgba(255, 255, 255, 0.9);
}

.panel-card :deep(.el-card__header) {
  border-bottom-color: var(--glass-border);
  background: transparent;
}

.panel-card :deep(.el-descriptions__body),
.panel-card :deep(.el-descriptions__label),
.panel-card :deep(.el-descriptions__content) {
  background: transparent;
}

.card-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
}

.provider-badges {
  display: flex;
  gap: 20px;
  margin-top: 14px;
}

.provider-badge {
  display: flex;
  align-items: center;
  gap: 8px;
}

.badge-reason {
  font-size: 12px;
  color: var(--ui-success);
}

.provider-badge.unavailable .badge-reason {
  color: var(--ui-danger);
}

.preset-row {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 16px;
}

.preset-label {
  font-size: 13px;
  color: var(--ui-muted);
}

.key-alert {
  margin-bottom: 16px;
}
</style>
