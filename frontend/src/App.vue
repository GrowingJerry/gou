<template>
  <ElConfigProvider :locale="zhCn">
    <div class="app-content">
      <router-view />
    </div>
    <!-- US-GUIDE-01：帮助中心抽屉全局单例（顶栏/工作台入口共用） -->
    <HelpDrawer />
  </ElConfigProvider>
</template>

<script setup>
import { watch } from 'vue'
import { useRoute } from 'vue-router'
import { ElConfigProvider } from 'element-plus'
import zhCn from 'element-plus/es/locale/lang/zh-cn'
import HelpDrawer from '@/components/HelpDrawer.vue'

const route = useRoute()
watch(() => route.path, () => {
  document.querySelector('#platform-main, #shell-main')?.focus({ preventScroll: true })
}, { flush: 'post' })
</script>

<style scoped>
.app-content {
  position: relative;
  z-index: 1;
}
</style>
