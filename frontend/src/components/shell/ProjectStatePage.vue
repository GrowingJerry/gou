<template>
  <!-- US-NAV-01 F1：项目不可用两态（访问检查分流后的落地页，不做登录跳转） -->
  <div class="project-state">
    <div class="state-card glass-card">
      <div class="state-icon" :class="`is-${state}`">
        <el-icon :size="30">
          <Lock v-if="state === 'forbidden'" />
          <DocumentDelete v-else />
        </el-icon>
      </div>
      <h2 class="state-title">{{ title }}</h2>
      <p class="state-desc">{{ description }}</p>
      <div class="state-actions">
        <el-button @click="goGlobal">返回大屏</el-button>
        <el-button type="primary" @click="emit('switch-project')">切换项目</el-button>
      </div>
    </div>
  </div>
</template>

<script setup>
import { computed } from 'vue'
import { useRouter } from 'vue-router'
import { DocumentDelete, Lock } from '@element-plus/icons-vue'

import { RETURN_TARGET } from '@/router/nav'

const props = defineProps({
  state: { type: String, default: 'not-found' },   // not-found | forbidden
  projectName: { type: String, default: '' },
})

const emit = defineEmits(['switch-project'])

const router = useRouter()

const title = computed(() => (props.state === 'forbidden' ? '无权访问该项目' : '项目不存在'))
const description = computed(() => {
  const name = props.projectName ? `「${props.projectName}」` : '该项目'
  return props.state === 'forbidden'
    ? `你当前账号不是${name}的成员，可切换其他项目或返回大屏。`
    : `${name}可能已被删除，或链接有误。可切换其他项目或返回大屏。`
})

const goGlobal = () => {
  router.push(RETURN_TARGET)
}
</script>

<style scoped>
.project-state {
  display: flex;
  align-items: center;
  justify-content: center;
  min-height: 60vh;
  padding: 24px;
}

.state-card {
  width: min(520px, 100%);
  padding: 36px 32px 30px;
  text-align: center;
}

.state-icon {
  width: 64px;
  height: 64px;
  margin: 0 auto 18px;
  border-radius: 20px;
  display: flex;
  align-items: center;
  justify-content: center;
  color: var(--ui-primary);
  background: var(--ui-tint);
  box-shadow: var(--ui-shadow);
}

.state-icon.is-forbidden {
  color: var(--ui-warning);
  background: var(--ui-warning-bg);
}

.state-title {
  margin: 0 0 10px;
  font-size: 20px;
  font-weight: 700;
  color: var(--ink-navy);
}

.state-desc {
  margin: 0 0 24px;
  font-size: 14px;
  line-height: 1.6;
  color: var(--ink-navy-3);
}

.state-actions {
  display: flex;
  justify-content: center;
  gap: 12px;
}

html.dark .state-title {
  color: var(--fg);
}

html.dark .state-desc {
  color: var(--fg-2);
}
</style>
