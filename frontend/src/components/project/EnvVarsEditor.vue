<template>
  <div class="env-vars">
    <div v-if="!envList.length" class="switch-hint">先填写环境地址，再按环境配置键值</div>
    <div v-for="env in envList" :key="env" class="env-vars-group">
      <div class="env-vars-title">{{ env }}</div>
      <div v-for="(pair, idx) in envVarsMap[env]" :key="idx" class="env-var-row">
        <el-input v-model="pair.key" placeholder="变量名，如 主机" />
        <span class="env-var-sep">=</span>
        <el-input v-model="pair.value" placeholder="变量值，如 http://192.168.1.10" />
        <el-button link type="danger" @click="removeEnvVar(env, idx)">移除</el-button>
      </div>
      <el-button link type="primary" size="small" @click="addEnvVar(env)">添加变量</el-button>
      <el-button link type="danger" size="small" @click="removeEnvGroup(env)">移除分组</el-button>
    </div>
    <div v-if="envList.length" class="switch-hint" v-pre>
      执行时按所选环境下发，脚本中用 {{env.主机}} 引用（键名即环境变量名）
    </div>
  </div>
</template>

<script setup>
import { computed, reactive, watch } from 'vue'

const props = defineProps({
  environments: { type: Array, default: () => [] },
})

const envVarsMap = reactive({})
const envList = computed(() => props.environments.map((env) => String(env).trim()).filter((env) => env))

const syncEnvVars = () => {
  const keep = new Set(envList.value)
  Object.keys(envVarsMap).forEach((url) => {
    if (!keep.has(url)) delete envVarsMap[url]
  })
  envList.value.forEach((url) => {
    if (!envVarsMap[url]) envVarsMap[url] = []
  })
}
watch(() => props.environments, syncEnvVars, { immediate: true, deep: true })

const addEnvVar = (env) => {
  if (!envVarsMap[env]) envVarsMap[env] = []
  envVarsMap[env].push({ key: '', value: '' })
}
const removeEnvVar = (env, idx) => {
  envVarsMap[env]?.splice(idx, 1)
}
const removeEnvGroup = (env) => {
  envVarsMap[env] = []
}
const resetEnvVars = () => Object.keys(envVarsMap).forEach((url) => delete envVarsMap[url])

const fillEnvVars = (envVars) => {
  resetEnvVars()
  Object.entries(envVars || {}).forEach(([url, pairs]) => {
    envVarsMap[url] = Object.entries(pairs || {}).map(([key, value]) => ({
      key, value: String(value ?? ''),
    }))
  })
}

const collectEnvVars = () => {
  const payload = {}
  envList.value.forEach((url) => {
    const pairs = {}
    ;(envVarsMap[url] || []).forEach(({ key, value }) => {
      const name = String(key || '').trim()
      if (name) pairs[name] = String(value ?? '')
    })
    if (Object.keys(pairs).length) payload[url] = pairs
  })
  return payload
}

defineExpose({ collectEnvVars, fillEnvVars, resetEnvVars })
</script>

<style scoped>
.env-vars {
  width: 100%;
}

.env-vars-group {
  margin-bottom: 10px;
}

.env-vars-title {
  margin-bottom: 4px;
  font-size: 12px;
  color: var(--fg-2);
  word-break: break-all;
}

.env-var-row {
  display: flex;
  align-items: center;
  gap: 6px;
  margin-bottom: 6px;
}

.env-var-sep {
  color: var(--fg-2);
}
</style>
