<template>
  <!-- US-VIEW-05 三态主题切换：图标反映当前解析态，菜单反映当前模式 -->
  <el-dropdown class="theme-switcher" trigger="click" @command="onCommand">
    <button type="button" class="theme-btn" aria-label="切换主题">
      <el-icon :size="17"><component :is="resolvedMode === 'dark' ? Moon : Sunny" /></el-icon>
    </button>
    <template #dropdown>
      <el-dropdown-menu>
        <el-dropdown-item
          v-for="opt in OPTIONS"
          :key="opt.value"
          :command="opt.value"
          :class="{ 'is-checked': mode === opt.value }"
          :aria-current="mode === opt.value ? 'true' : undefined"
        >
          <el-icon class="check-icon" :style="{ visibility: mode === opt.value ? 'visible' : 'hidden' }">
            <Check />
          </el-icon>
          {{ opt.label }}
        </el-dropdown-item>
      </el-dropdown-menu>
    </template>
  </el-dropdown>
</template>

<script setup>
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { Check, Moon, Sunny } from '@element-plus/icons-vue'

import { getThemeMode, setThemeMode } from '@/utils/theme'

const OPTIONS = [
  { value: 'light', label: '浅色' },
  { value: 'dark', label: '深色' },
  { value: 'system', label: '跟随系统' },
]

const mode = ref(getThemeMode())

// system 模式下图标跟随系统外观实时翻转
const systemDark = ref(false)
let media = null
const syncSystem = () => {
  systemDark.value = !!media?.matches
}

const resolvedMode = computed(() =>
  mode.value === 'system' ? (systemDark.value ? 'dark' : 'light') : mode.value,
)

const onCommand = (m) => {
  setThemeMode(m)
  mode.value = m
}

onMounted(() => {
  media = window.matchMedia?.('(prefers-color-scheme: dark)') ?? null
  syncSystem()
  if (media?.addEventListener) media.addEventListener('change', syncSystem)
  else media?.addListener?.(syncSystem)
})
onBeforeUnmount(() => {
  if (media?.removeEventListener) media.removeEventListener('change', syncSystem)
  else media?.removeListener?.(syncSystem)
})
</script>

<style scoped>
.theme-btn {
  display: flex;
  align-items: center;
  justify-content: center;
  width: 34px;
  height: 34px;
  border: none;
  border-radius: var(--ui-radius);
  cursor: pointer;
  color: var(--ui-muted);
  background: transparent;
  transition: background 0.15s, color 0.15s;
}

.theme-btn:hover {
  background: var(--ui-tint);
  color: var(--ui-primary);
}

html.dark .theme-btn {
  color: var(--muted);
}


.check-icon {
  margin-right: 6px;
}
</style>
