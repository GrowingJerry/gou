<template>
  <!-- US-GUIDE-01 V-2：帮助中心右侧抽屉（顶栏 + 工作台双入口共用同一个实例）。
       内容为静态前端资产，无网络依赖；关闭仅收起抽屉，不写任何偏好。 -->
  <el-drawer
    :model-value="help.visible"
    title="帮助中心"
    size="520px"
    direction="rtl"
    class="help-drawer"
    @update:model-value="onVisibleChange"
  >
    <div class="help-body">
      <section class="help-section">
        <h3 class="help-heading"><span class="help-num">①</span>核心概念</h3>
        <div class="concept-list">
          <div v-for="item in concepts" :key="item.name" class="concept-item">
            <span class="concept-name">{{ item.name }}</span>
            <span class="concept-desc">{{ item.desc }}</span>
          </div>
        </div>
        <pre class="relation-map" aria-label="概念关系图">{{ relationMap }}</pre>
      </section>

      <section class="help-section">
        <h3 class="help-heading"><span class="help-num">②</span>操作指南</h3>
        <div v-for="guide in guides" :key="guide.key" class="guide-item">
          <h4 class="guide-title">{{ guide.title }}</h4>
          <ol class="guide-steps">
            <li v-for="(step, i) in guide.steps" :key="i">{{ step }}</li>
          </ol>
        </div>
      </section>

      <section class="help-section">
        <h3 class="help-heading"><span class="help-num">③</span>常见问题</h3>
        <div v-for="faq in faqs" :key="faq.q" class="faq-item">
          <p class="faq-q">{{ faq.q }}</p>
          <p class="faq-a">{{ faq.a }}</p>
        </div>
      </section>

      <p class="help-foot">内容版本 {{ version }} · 随平台迭代更新</p>
    </div>
  </el-drawer>
</template>

<script setup>
import { useHelpStore } from '@/stores/help'
import {
  HELP_CONTENT_VERSION as version, concepts, faqs, guides, relationMap,
} from '@/content/help_content'

const help = useHelpStore()

const onVisibleChange = (visible) => {
  if (!visible) help.close()
}
</script>

<style scoped>
.help-body {
  display: flex;
  flex-direction: column;
  gap: 22px;
  color: var(--fg);
}

.help-section {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.help-heading {
  display: flex;
  align-items: center;
  gap: 8px;
  margin: 0;
  font-size: 15px;
  font-weight: 600;
  color: var(--fg);
}

.help-num {
  color: var(--accent);
  font-family: var(--font-display, inherit);
}

.concept-list {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.concept-item {
  display: flex;
  flex-direction: column;
  gap: 4px;
  padding: 10px 12px;
  border-radius: var(--radius-md);
  background: var(--glass-bg-2);
  border: 1px solid var(--glass-border);
}

.concept-name {
  font-size: 13px;
  font-weight: 600;
  color: var(--fg);
}

.concept-desc {
  font-size: 13px;
  line-height: 1.6;
  color: var(--muted);
}

.relation-map {
  margin: 0;
  padding: 12px 14px;
  border-radius: var(--radius-md);
  background: var(--glass-bg-2);
  border: 1px solid var(--glass-border);
  color: var(--fg-2);
  font-family: var(--font-mono, ui-monospace, SFMono-Regular, Consolas, monospace);
  font-size: 12px;
  line-height: 1.8;
  white-space: pre-wrap;
  overflow-x: auto;
}

.guide-item {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.guide-title {
  margin: 0;
  font-size: 13px;
  font-weight: 600;
  color: var(--fg-2);
}

.guide-steps {
  margin: 0;
  padding-left: 20px;
  display: flex;
  flex-direction: column;
  gap: 4px;
  font-size: 13px;
  line-height: 1.7;
  color: var(--muted);
}

.faq-item {
  padding: 10px 12px;
  border-radius: var(--radius-md);
  background: var(--glass-bg-2);
  border: 1px solid var(--glass-border);
}

.faq-q {
  margin: 0;
  font-size: 13px;
  font-weight: 600;
  color: var(--fg);
}

.faq-a {
  margin: 6px 0 0;
  font-size: 13px;
  line-height: 1.7;
  color: var(--muted);
}

.help-foot {
  margin: 0;
  font-size: 12px;
  color: var(--muted);
}
</style>
