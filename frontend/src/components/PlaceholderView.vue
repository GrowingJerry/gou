<template>
  <div class="placeholder-container">
    <el-result
      icon="info"
      :title="`${subsystemName} · 规划中`"
      :sub-title="description"
    >
      <template #extra>
        <el-button type="primary" @click="goBackToPortal">
          <el-icon><ArrowLeft /></el-icon>
          返回门户
        </el-button>
      </template>
    </el-result>
  </div>
</template>

<script setup>
import { useRouter } from 'vue-router'
import { ArrowLeft } from '@element-plus/icons-vue'

defineProps({
  subsystemName: { type: String, required: true },
  description: { type: String, default: '该平台正在规划建设中，敬请期待...' },
})

const router = useRouter()
const goBackToPortal = () => router.push('/portal')
</script>

<style scoped>
.placeholder-container {
  display: flex;
  justify-content: center;
  align-items: center;
  height: 100%;
  min-height: 400px;
}
</style>
