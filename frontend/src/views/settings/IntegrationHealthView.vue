<template>
  <section class="health-page" aria-labelledby="health-title">
    <header class="health-header">
      <div>
        <h1 id="health-title">接入状态</h1>
        <p>集中检查接口、性能、送测、文档助手、禅道、AI 与执行器的配置门禁。</p>
      </div>
      <el-button :loading="loading" @click="load">刷新</el-button>
    </header>

    <p v-if="loading" class="state" role="status">正在检查配置…</p>
    <div v-else-if="error" class="state error" role="alert">
      {{ error }} <el-button plain @click="load">重试</el-button>
    </div>
    <template v-else>
      <div class="summary" role="status">
        <span class="chip" :class="{ bad: summary.errors }">错误 {{ summary.errors }}</span>
        <span class="chip" :class="{ warn: summary.warnings }">警告 {{ summary.warnings }}</span>
        <span class="chip">共 {{ summary.total }} 项</span>
      </div>
      <div class="health-list">
        <article v-for="item in items" :key="item.key" class="health-item" :data-level="item.level">
          <div class="health-head">
            <strong>{{ item.label }}</strong>
            <span class="status" :data-level="item.level">{{ item.ok ? '已就绪' : item.level === 'warn' ? '待配置' : '不可用' }}</span>
          </div>
          <p class="detail">{{ item.detail }}</p>
          <p v-if="item.hint" class="hint">{{ item.hint }}</p>
          <code>{{ item.key }}</code>
        </article>
      </div>
    </template>
  </section>
</template>

<script setup>
import { computed, onMounted, ref } from 'vue'
import { getConfigHealth } from '@/api/platform'

const items = ref([])
const loading = ref(false)
const error = ref('')
const summary = computed(() => {
  const result = { total: items.value.length, errors: 0, warnings: 0 }
  for (const item of items.value) {
    if (item.ok) continue
    if (item.level === 'warn') result.warnings++
    else result.errors++
  }
  return result
})

async function load() {
  if (loading.value) return
  loading.value = true
  error.value = ''
  try {
    const data = await getConfigHealth()
    items.value = Array.isArray(data?.items) ? data.items : []
  } catch (e) {
    items.value = []
    error.value = e?.response?.data?.message || e?.message || '接入状态读取失败'
  } finally {
    loading.value = false
  }
}

onMounted(load)
</script>

<style scoped>
.health-page { max-width: 1080px; margin: 0 auto; color: var(--ui-text); }
.health-header { display: flex; align-items: flex-start; justify-content: space-between; gap: var(--space-4); margin-bottom: var(--space-5); }
.health-header h1 { margin: 0; font-size: var(--ui-title); }
.health-header p { margin: var(--space-2) 0 0; color: var(--ui-muted); }
.state { padding: var(--space-5); margin: 0; }
.state.error { color: var(--ui-danger); }
.summary { display: flex; gap: var(--space-2); margin-bottom: var(--space-4); }
.chip { padding: 4px 10px; border-radius: 999px; background: var(--ui-subtle); color: var(--ui-muted); font-size: var(--ui-caption); }
.chip.bad { background: var(--ui-danger-bg); color: var(--ui-danger); }
.chip.warn { background: var(--ui-warning-bg); color: var(--ui-warning); }
.health-list { display: grid; grid-template-columns: repeat(auto-fit, minmax(280px, 1fr)); gap: var(--space-4); }
.health-item { padding: var(--space-4); border: 1px solid var(--ui-hairline); border-radius: var(--ui-radius); background: var(--ui-surface); }
.health-item[data-level="error"] { border-color: var(--ui-danger); }
.health-item[data-level="warn"] { border-color: var(--ui-warning); }
.health-head { display: flex; align-items: center; justify-content: space-between; gap: var(--space-2); }
.status { font-size: var(--ui-caption); padding: 2px 8px; border-radius: 999px; background: var(--ui-success-bg); color: var(--ui-success); }
.status[data-level="warn"] { background: var(--ui-warning-bg); color: var(--ui-warning); }
.status[data-level="error"] { background: var(--ui-danger-bg); color: var(--ui-danger); }
.detail { margin: var(--space-2) 0 0; font-size: var(--ui-body); overflow-wrap: anywhere; }
.hint { margin: var(--space-2) 0 0; color: var(--ui-muted); font-size: var(--ui-caption); line-height: 1.7; }
code { display: block; margin-top: var(--space-2); color: var(--ui-muted); font-size: 11px; overflow-wrap: anywhere; }
</style>
