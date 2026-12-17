<template>
  <div class="domain-page">
    <nav v-if="activeTab" class="domain-tabs" aria-label="二级导航">
      <button
        v-for="tab in tabs"
        :key="tab.segment"
        type="button"
        class="domain-tab"
        :class="{ 'is-active': tab.segment === activeTab.segment }"
        :aria-current="tab.segment === activeTab.segment ? 'page' : undefined"
        :data-tab="tab.segment"
        @click="goTab(tab)"
      >
        {{ tab.label }}
      </button>
    </nav>
    <div class="domain-body">
      <router-view />
    </div>
  </div>
</template>

<script setup>
import { computed } from 'vue'
import { useRoute, useRouter } from 'vue-router'

import { SECONDARY_TABS, projectPath, secondaryTabOfPath } from '@/router/nav'

const props = defineProps({
  domain: {
    type: String,
    required: true,
    validator: (value) => ['cases', 'runs', 'reports', 'settings'].includes(value),
  },
})

const route = useRoute()
const router = useRouter()

const tabs = computed(() => SECONDARY_TABS[props.domain] || [])
const activeTab = computed(() => secondaryTabOfPath(route.path))

const goTab = (tab) => {
  router.push({
    path: projectPath(route.params.projectId, tab.segment),
    query: route.query,
  })
}
</script>

<style scoped>
.domain-page {
  min-height: 100%;
  min-width: 0;
  display: flex;
  flex-direction: column;
}

.domain-tabs {
  flex: none;
  display: flex;
  flex-wrap: wrap;
  overflow-x: visible;
  gap: 18px;
  padding: 0 22px;
  min-height: 40px;
  background: var(--ui-surface);
  border-bottom: 1px solid var(--ui-hairline);
}

.domain-tab {
  position: relative;
  flex: none;
  padding: 10px 2px;
  border: none;
  background: transparent;
  color: var(--ui-muted);
  font-size: 13px;
  cursor: pointer;
  transition: color 0.15s;
}

.domain-tab:hover {
  color: var(--ui-primary);
}

.domain-tab.is-active {
  color: var(--ui-primary);
  font-weight: 600;
}

.domain-tab.is-active::after {
  content: '';
  position: absolute;
  left: 0;
  right: 0;
  bottom: 0;
  height: 2px;
  border-radius: 2px;
  background: var(--ui-primary);
}

.domain-body {
  flex: 1;
  min-height: 0;
  overflow: visible;
  padding: 0;
}

@media (max-width: 600px) {
  .domain-tabs { padding-inline: var(--space-2); gap: var(--space-3); }
  .domain-tab { min-height: var(--ui-control); }
}
</style>
