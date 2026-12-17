<template>
  <!-- US-GUIDE-01 V-1：工作台前置「快速上手」引导区。
       显示/消退由宿主按「未手动收起且四步未全完成」控制；本组件只呈现与跳转。 -->
  <el-card class="guide-card" shadow="never">
    <template #header>
      <div class="guide-header">
        <div class="guide-headline">
          <span class="guide-title">快速上手</span>
          <span class="guide-sub">四步完成第一个用例</span>
        </div>
        <el-button link class="guide-dismiss" @click="emit('dismiss')">×收起</el-button>
      </div>
    </template>

    <ol class="guide-steps">
      <li
        v-for="(def, index) in STEP_DEFS"
        :key="def.key"
        class="guide-step"
        :class="{
          'is-done': stateOf(def.key) === 'done',
          'is-locked': isLocked(def),
          'is-error': stateOf(def.key) === 'error',
        }"
      >
        <span class="step-index" aria-hidden="true">
          {{ stateOf(def.key) === 'done' ? '✓' : index + 1 }}
        </span>

        <div class="step-body">
          <div class="step-title">{{ def.title }}</div>
          <div class="step-desc">{{ def.desc }}</div>
          <div v-if="def.key === 'agent' && stateOf('agent') === 'done'" class="step-connected">
            已连接（{{ progress.steps.agent.deviceName || '本机 Agent' }}）
          </div>
        </div>

        <div class="step-action">
          <template v-if="isLocked(def)">
            <span class="step-locked">🔒（{{ def.lockText }}）</span>
          </template>
          <template v-else-if="stateOf(def.key) === 'loading'">
            <span class="step-muted">检测中…</span>
          </template>
          <template v-else-if="stateOf(def.key) === 'error'">
            <span class="step-error">判定失败</span>
            <el-button link class="step-retry" @click="progress.retry(def.key)">重试</el-button>
          </template>
          <template v-else-if="stateOf(def.key) === 'done'">
            <el-button
              v-if="def.key === 'agent'"
              size="small"
              title="打开「添加 Agent」弹窗生成启动命令并复制（每次生成新绑定码）"
              @click="goAgentsAdd"
            >
              复制启动命令
            </el-button>
            <span v-else class="step-done">已完成</span>
          </template>
          <template v-else>
            <el-button size="small" type="primary" plain @click="def.action()">
              {{ def.actionText }}
            </el-button>
          </template>
        </div>
      </li>
    </ol>
  </el-card>
</template>

<script setup>
import { useRouter } from 'vue-router'

const props = defineProps({
  progress: { type: Object, required: true },
  projectId: { type: [Number, String], required: true },
})
const emit = defineEmits(['dismiss'])

const router = useRouter()

const projectParams = () => ({ projectId: props.projectId })
// 复用 US-AGENT-03 PBI-06「添加 Agent」弹窗：生成绑定码并展示启动命令
const goAgentsAdd = () => router.push({
  name: 'UiAutoAgents',
  params: projectParams(),
  query: { add: '1' },
})
const goAgentDownload = () => router.push({
  name: 'UiAutoAgents',
  params: projectParams(),
  query: { download: '1' },
})
const goCases = () => router.push({ name: 'UiAutoCases', params: projectParams() })
const goSuites = () => router.push({ name: 'UiAutoSuites', params: projectParams() })
// BR-14：P5 大报表上线前跳报告列表；按路由是否已注册自动切换，不做版本硬编码
const goReports = () => router.push(
  router.hasRoute('UiAutoMetrics')
    ? { name: 'UiAutoMetrics', params: projectParams() }
    : { name: 'UiAutoReports', params: projectParams() },
)

const STEP_DEFS = [
  {
    key: 'agent',
    title: '下载并启动 Agent',
    desc: 'Agent 在本机跑浏览器，录制/调试都靠它',
    actionText: '去下载 →',
    action: goAgentDownload,
  },
  {
    key: 'case',
    title: '录制你的第一个用例',
    desc: '从真实操作录出可回放的步骤',
    actionText: '去录制 →',
    action: goCases,
  },
  {
    key: 'suite',
    title: '创建测试集并跑一轮',
    desc: '把已录用例组集，一键并发运行',
    actionText: '去创建测试集 →',
    action: goSuites,
    lockAfter: 'case',
    lockText: '完成②后解锁',
  },
  {
    key: 'report',
    title: '查看报告与大报表',
    desc: '看通过率、失败聚合与修复入口',
    actionText: '去看报告 →',
    action: goReports,
    lockAfter: 'suite',
    lockText: '完成③后解锁',
  },
]

const stateOf = (key) => props.progress.steps[key]?.state || 'loading'
const isLocked = (def) => Boolean(def.lockAfter && stateOf(def.lockAfter) !== 'done')
</script>

<style scoped>
.guide-card {
  border-radius: var(--radius-lg);
  border: 1px solid var(--glass-border);
  background: linear-gradient(152deg, var(--glass-bg) 0%, var(--glass-bg-2) 100%);
}

.guide-header {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
}

.guide-headline {
  display: flex;
  align-items: baseline;
  gap: 10px;
  flex-wrap: wrap;
}

.guide-title {
  font-family: var(--font-display, inherit);
  font-size: 16px;
  font-weight: 600;
  color: var(--fg);
}

.guide-sub {
  font-size: 12px;
  color: var(--muted);
}

.guide-dismiss {
  color: var(--muted);
}

.guide-steps {
  margin: 0;
  padding: 0;
  list-style: none;
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.guide-step {
  display: flex;
  align-items: flex-start;
  gap: 12px;
  padding: 12px;
  border-radius: var(--radius-md);
  transition: background 0.15s;
}

.guide-step + .guide-step {
  border-top: 1px solid var(--glass-border);
}

.guide-step:hover {
  background: var(--glass-bg-2);
}

.step-index {
  flex: none;
  width: 24px;
  height: 24px;
  border-radius: 50%;
  display: grid;
  place-items: center;
  font-size: 12px;
  font-weight: 600;
  color: var(--accent);
  background: var(--glass-bg-2);
  border: 1px solid var(--glass-border);
}

.guide-step.is-done .step-index {
  color: var(--ui-on-primary);
  background: var(--ui-success);
  border-color: var(--ui-success);
}

.guide-step.is-locked .step-index {
  color: var(--muted);
}

.step-body {
  flex: 1;
  min-width: 0;
}

.step-title {
  font-size: 14px;
  font-weight: 600;
  color: var(--fg);
}

.step-desc {
  margin-top: 2px;
  font-size: 12px;
  color: var(--muted);
}

.step-connected {
  margin-top: 4px;
  font-size: 12px;
  color: var(--ui-success);
}

.step-action {
  flex: none;
  display: flex;
  align-items: center;
  gap: 6px;
  min-height: 24px;
}

.step-muted,
.step-locked {
  font-size: 12px;
  color: var(--muted);
}

.step-error {
  font-size: 12px;
  color: var(--ui-warning);
}

.step-done {
  font-size: 12px;
  color: var(--ui-success);
}

/* 深色覆盖：颜色均引 glass token，勾选/错误色沿用 EP 语义色 */
html.dark .guide-step.is-done .step-index {
  color: var(--ui-on-primary);
  background: var(--ui-success);
  border-color: var(--ui-success);
}

html.dark .step-connected,
html.dark .step-done {
  color: var(--ui-success);
}
</style>
