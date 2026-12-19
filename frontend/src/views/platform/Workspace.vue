<script setup>
import { computed, defineAsyncComponent, h, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import ModuleArt from '@/components/ModuleArt.vue'
import ProjectStart from './ProjectStart.vue'
import { labels, modules } from './catalog'
import { documentIntegrationEntry } from '@/api/platform'
const Records = defineAsyncComponent(() => import('./Records.vue'))
const AiDemo = defineAsyncComponent(() => import('./AiDemo.vue'))
const ProjectWorkbench = defineAsyncComponent({
  loader: () => import('./ProjectWorkbench.vue'),
  delay: 120,
  loadingComponent: () => h('div', { class: 'workspace-opening', role: 'status' }, '正在打开工作台…'),
})
const ProjectWorkspace = defineAsyncComponent(() => import('./ProjectWorkspace.vue'))
const KnowledgeWorkspace = defineAsyncComponent(() => import('./KnowledgeWorkspace.vue'))
const DocumentWorkspace = defineAsyncComponent(() => import('./DocumentWorkspace.vue'))
const DataFactory = defineAsyncComponent(() => import('./DataFactory.vue'))
const ToolWorkspace = defineAsyncComponent(() => import('./ToolWorkspace.vue'))
const DeploymentWorkspace = defineAsyncComponent(() => import('./DeploymentWorkspace.vue'))
const ApplicationDelivery = defineAsyncComponent(() => import('./ApplicationDelivery.vue'))
const pm = ref(null)
defineExpose({ pmAction: action => pm.value?.pmAction(action) })
import './workbench.css'
import './platform.css'
const props = defineProps({
  projects: { type: Array, default: () => [] },
  current: Object,
  loading: Boolean,
  loadError: Boolean,
  invalidProject: Boolean,
})
defineEmits(['retry-projects', 'select-project', 'refresh-projects', 'pm-shell'])
const router = useRouter(),
  route = useRoute(),
  mod = computed(
    () =>
      modules.find((m) => m.path === (route.path.replace(/\/$/, '') === '/test-mgmt'
        ? '/project-management' : route.path.replace(/\/$/, ''))) ||
      modules[0],
  )
const project = computed(() => props.current?.id)
const documentAssistantUrl = ref('')
const documentAssistantState = ref('idle')
const documentAssistantAttempt = ref(0)
watch([() => mod.value.path, project, documentAssistantAttempt], async ([path, projectId], _, onCleanup) => {
  if (path !== '/documents' || projectId) {
    documentAssistantUrl.value = ''
    documentAssistantState.value = 'idle'
    return
  }
  const controller = new AbortController()
  onCleanup(() => controller.abort())
  documentAssistantUrl.value = ''
  documentAssistantState.value = 'loading'
  try {
    const { url } = await documentIntegrationEntry(controller.signal)
    if (controller.signal.aborted) return
    documentAssistantUrl.value = url || ''
    documentAssistantState.value = url ? 'ready' : 'unconfigured'
  } catch {
    if (!controller.signal.aborted) documentAssistantState.value = 'error'
  }
}, { immediate: true })
function retryDocumentAssistant() { documentAssistantAttempt.value++ }
const businessWritable = computed(() => props.current?.can_operate ?? (!!props.current?.can_manage || props.current?.role === 'member'))
const applicationDelivery = computed(() => route.query.delivery === 'app')
function deliveryTab(app) {
  const { delivery, submission, ...query } = route.query
  return { path: route.path, query: app ? { ...query, delivery: 'app', ...(submission == null ? {} : { submission }) } : query, hash: route.hash }
}
const tools = {
  '/api-test': { runs: 'api-runs', config: ['collections', 'environments', 'requests'], evidence: 'reports', source: 'api' },
  '/perf-test': { runs: 'perf-runs', config: ['scenarios'], evidence: 'perf-runs' },
  '/zentao': { runs: 'activity', config: ['cases'], evidence: 'activity', source: 'zentao' },
  '/ui-testing': { runs: '', config: [], evidence: '' },
}
const tool = computed(() => tools[mod.value.path])
const kinds = computed(() => mod.value.tabs)
const tab = computed({
  get: () => kinds.value.includes(route.query.tab) ? route.query.tab : kinds.value[0],
  set: (value) => {
    const { record, ...query } = route.query
    router.replace({ query: { ...query, tab: value } })
  },
})
</script>
<template>
  <ProjectWorkbench v-if="mod.path === '/workspace'" :projects="projects" :loading="loading" :load-error="loadError"
    :invalid-project="invalidProject" @retry-projects="$emit('retry-projects')" />
  <ProjectWorkspace v-else-if="['/project-management', '/my-todos'].includes(mod.path)" ref="pm" @pm-shell="$emit('pm-shell',$event)" @refresh-projects="$emit('refresh-projects')" />
  <div v-else class="quality-page wb module-page" :data-module="mod.path.slice(1)">
    <header class="quality-heading">
      <ModuleArt :key="mod.path" :kind="mod.path.slice(1)" />
      <div>
        <h1>{{ mod.title }}</h1>
        <p>{{ mod.description }}</p>
      </div>
    </header>
    <section v-if="loadError" class="quality-card" role="alert">
      项目列表加载失败
      <el-button @click="$emit('retry-projects')">重试</el-button>
    </section>
    <el-skeleton v-else-if="loading" animated :rows="5" />
    <ProjectStart v-else-if="!project && projects.length && !invalidProject && mod.path !== '/documents'"
      :key="mod.path" :title="mod.title" :projects="projects" @select="$emit('select-project', $event)" />
    <el-empty v-else-if="!project && mod.path === '/documents'" description="文档业务可直接在原系统办理">
      <a v-if="documentAssistantState === 'ready'" :href="documentAssistantUrl" target="_blank" rel="noopener noreferrer">打开文档助手原系统</a>
      <span v-else-if="documentAssistantState === 'loading'" role="status">正在获取文档助手入口…</span>
      <div v-else-if="documentAssistantState === 'error'" role="status">文档助手入口暂不可用，请重试。</div>
      <div v-else role="status">文档助手入口尚未配置。</div>
      <el-button v-if="documentAssistantState === 'error'" @click="retryDocumentAssistant">重试</el-button>
    </el-empty>
    <el-empty v-else-if="!project" :description="invalidProject ? '项目不存在或你无权访问' : projects.length ? '请先选择项目' : '当前账号还没有可访问的项目'">
      <el-button v-if="invalidProject" @click="$emit('select-project', '')">清除项目选择</el-button>
      <router-link v-else-if="!projects.length" to="/ui-auto/overview">前往项目管理</router-link>
    </el-empty>
    <KnowledgeWorkspace v-else-if="mod.path === '/knowledge'" :key="`knowledge:${project}`" :project="project" :manage="businessWritable" :record="route.query.record" />
    <DocumentWorkspace v-else-if="['/documents', '/test-reports'].includes(mod.path)" :key="`${mod.path}:${project}`" :project="project" :manage="businessWritable" :mode="mod.path === '/documents' ? 'documents' : 'reports'" :record="route.query.record" />
    <DataFactory v-else-if="mod.path === '/data-factory'" :key="`factory:${project}`" :project="project" :manage="businessWritable" />
    <AiDemo v-else-if="mod.demo" :key="`${mod.demo}:${project}`" :project="project" :mode="mod.demo" :manage="businessWritable" />
    <ToolWorkspace v-else-if="tool" :key="`${mod.path}:${project}`" :project="project" :manage="businessWritable" :mode="({ '/ui-testing': 'ui', '/api-test': 'api', '/perf-test': 'performance', '/zentao': 'zentao' })[mod.path]" />
    <template v-else-if="mod.path === '/deployments'">
      <nav class="delivery-nav" aria-label="部署类型">
        <router-link :to="deliveryTab(false)" custom v-slot="{ href, navigate }">
          <a :href="href" :aria-current="applicationDelivery ? undefined : 'page'" @click="navigate">前端预发布</a>
        </router-link>
        <router-link :to="deliveryTab(true)" custom v-slot="{ href, navigate }">
          <a :href="href" :aria-current="applicationDelivery ? 'page' : undefined" @click="navigate">应用测试环境</a>
        </router-link>
      </nav>
      <ApplicationDelivery v-if="applicationDelivery" :key="`delivery:${project}`" :project="project" />
      <DeploymentWorkspace v-else :key="`deploy:${project}`" :project="project" :manage="!!current?.can_manage" />
    </template>
    <template v-else>
      <el-tabs v-if="kinds.length > 1" v-model="tab"
        ><el-tab-pane
          v-for="t in kinds"
          :key="t"
          :name="t"
          :label="labels[t]" /></el-tabs
      ><Records
        v-if="tab"
        :key="`${mod.path}:${project}:${tab}`"
        :project="project"
        :kind="tab"
        :record="route.query.record"
        :manage="businessWritable"
        :review="current?.role === 'supervisor'"
    /></template>
  </div>
</template>
<style scoped>
:global(.platform-main .workspace-opening) {
  display:flex; align-items:center; padding:24px; box-sizing:border-box;
  min-height:clamp(170px,16vw,240px); border-radius:22px; color:var(--ui-text);
  background:radial-gradient(ellipse 42% 110% at 78% 60%, #94b9fc6b, transparent),
    linear-gradient(115deg, var(--ui-surface) 27%, var(--ui-tint));
}
.delivery-nav { display: flex; gap: 22px; border-bottom: 1px solid var(--wb-line); }
.delivery-nav a { padding: 10px 4px 9px; border-bottom: 3px solid transparent; color: var(--wb-muted); text-decoration: none; }
.delivery-nav a:hover, .delivery-nav a[aria-current=page] { color: var(--wb-accent); }
.delivery-nav a[aria-current=page] { border-color: currentColor; font-weight: 650; }
</style>
