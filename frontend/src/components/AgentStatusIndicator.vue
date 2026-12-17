<template>
  <el-tooltip v-if="projectId" placement="bottom">
    <template #content>
      <div v-if="wsDenied" class="agent-status-tips">无权查看 Agent 状态，请确认当前账号的项目权限</div>
      <div v-else-if="agentList.length" class="agent-status-tips">
        <div v-for="agent in agentList" :key="agent.id">{{ agent.name }}：{{ statusText(agent.status) }}</div>
      </div>
      <div v-else class="agent-status-tips">暂无 Agent</div>
    </template>
    <span
      class="agent-status"
      :class="`is-${aggregateStatus}`"
      :data-agent-status="aggregateStatus"
    >
      <span class="agent-dot" />
      <span v-if="hasBusy" class="agent-busy-badge" />
      <span class="agent-label">Agent</span>
    </span>
  </el-tooltip>
</template>

<script setup>
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'

import request from '@/api/request'
import { createWsClient, WS_CLOSE_FORBIDDEN, WS_FAIL_THRESHOLD } from '@/utils/wsClient'

// US-AGENT-03 PBI-05：导航栏 Agent 状态点。
// WS /ws/agents/ 为主数据源（agent_status 广播即时更新）；连续失败 3 次降级
// GET /api/agent/ 定时刷新，WS 恢复后停轮询并按快照对齐。
const props = defineProps({
  projectId: { type: [Number, String], default: null },
})

const HTTP_POLL_INTERVAL = 10000

const projectId = computed(() => {
  const id = Number(props.projectId)
  return Number.isFinite(id) && id > 0 ? id : null
})

// id -> { id, name, status, last_heartbeat_at }（广播只带增量字段，名称来自 HTTP 快照）
const agents = ref({})
// WS 鉴权被拒（4403）：HTTP 兜底同样无权限，转错误态且不轮询
const wsDenied = ref(false)
const agentList = computed(() => Object.values(agents.value))
const hasBusy = computed(() => agentList.value.some((a) => a.status === 'busy'))
// 聚合口径：任一 online=绿；无 online 但有 busy=黄；全 offline（或无 Agent）=灰；鉴权拒绝=红
const aggregateStatus = computed(() => {
  if (wsDenied.value) return 'error'
  if (agentList.value.some((a) => a.status === 'online')) return 'online'
  if (hasBusy.value) return 'busy'
  return 'offline'
})

const statusText = (status) => ({ online: '在线', busy: '忙碌', offline: '离线' }[status] || status || '-')

let wsClient = null
let httpTimer = null

const stopHttpPolling = () => {
  if (httpTimer) {
    clearInterval(httpTimer)
    httpTimer = null
  }
}

// 降级通道：WS 不可用时的状态来源；失败静默（下趟重试，不打扰用户）
const refreshFromHttp = async () => {
  if (!projectId.value) return
  try {
    // 任务契约参数为 project；后端 API-4 读取 project_id —— 双写兼容两端口径。
    // Agent 端点挂在 /api/agent/（不经 /api/v1 前缀），故按请求覆盖 baseURL。
    const res = await request.get('/api/agent/', {
      baseURL: '',
      params: { project: projectId.value, project_id: projectId.value, page_size: 100 },
      silent: true,
      // 状态点是旁路指示器：lastProjectId 权限失效时静默隐藏，不强制跳登录。
      skipAuthRedirect: true,
    })
    const list = res.data?.results || []
    const map = {}
    list.forEach((agent) => { map[agent.id] = agent })
    agents.value = map
  } catch {
    // 降级轮询失败静默
  }
}

const startHttpPolling = () => {
  if (httpTimer || !projectId.value) return
  refreshFromHttp()
  httpTimer = setInterval(refreshFromHttp, HTTP_POLL_INTERVAL)
}

const applyStatus = (payload) => {
  if (!payload || payload.agent_id == null) return
  const prev = agents.value[payload.agent_id] || { id: payload.agent_id, name: `Agent #${payload.agent_id}` }
  agents.value = {
    ...agents.value,
    [payload.agent_id]: {
      ...prev,
      name: payload.name || prev.name,
      status: payload.status || prev.status || 'offline',
      last_heartbeat_at: payload.last_heartbeat_at ?? prev.last_heartbeat_at ?? null,
    },
  }
}

const stopWs = () => {
  if (wsClient) {
    wsClient.close()
    wsClient = null
  }
}

const startWs = () => {
  if (!projectId.value || wsClient) return
  wsClient = createWsClient({
    // 契约 path 用 project；PBI-04 Channels Consumer 读取 project_id——双参数兼容两端契约
    path: `/ws/agents/?project=${projectId.value}&project_id=${projectId.value}`,
    onOpen: () => {
      wsDenied.value = false   // 建连成功：清掉鉴权拒绝态
      stopHttpPolling()   // WS 恢复：停降级轮询
      refreshFromHttp()   // 断线期间可能漏事件，重连后按快照对齐
    },
    onMessage: (message) => {
      if (message?.type === 'agent_status') applyStatus(message.payload)
    },
    onClose: ({ code, failCount }) => {
      // 4403 优先：鉴权拒绝时 HTTP 兜底同样无权限，停掉已跑的轮询且不再启动
      if (code === WS_CLOSE_FORBIDDEN) {
        stopHttpPolling()
        wsDenied.value = true
        return
      }
      if (failCount >= WS_FAIL_THRESHOLD) startHttpPolling()
    },
  })
  wsClient.connect()
}

const restart = () => {
  stopWs()
  stopHttpPolling()
  agents.value = {}
  wsDenied.value = false
  if (!projectId.value) return
  refreshFromHttp()   // 初始快照（WS 事件只带增量状态）
  startWs()
}

onMounted(restart)
watch(projectId, restart)
onBeforeUnmount(() => {
  stopWs()
  stopHttpPolling()
})
</script>

<style scoped>
.agent-status {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 4px 10px;
  border-radius: 8px;
  font-size: 12px;
  color: var(--ui-muted);
}

.agent-status-tips {
  line-height: 1.6;
  font-size: 12px;
}

.agent-dot {
  width: 8px;
  height: 8px;
  border-radius: 50%;
  background: var(--ui-muted);
}

.agent-status.is-online .agent-dot {
  background: var(--ui-success);
  box-shadow: 0 0 6px color-mix(in srgb, var(--ui-success) 60%, transparent);
}

.agent-status.is-busy .agent-dot {
  background: var(--ui-warning);
  box-shadow: 0 0 6px color-mix(in srgb, var(--ui-warning) 60%, transparent);
}

.agent-status.is-offline .agent-dot {
  background: var(--ui-muted);
}

.agent-status.is-error .agent-dot {
  background: var(--ui-danger);
  box-shadow: 0 0 6px color-mix(in srgb, var(--ui-danger) 60%, transparent);
}

.agent-busy-badge {
  width: 6px;
  height: 6px;
  margin-left: -4px;
  border-radius: 50%;
  background: var(--ui-warning);
}

html.dark .agent-status {
  color: var(--fg-2);
}
</style>
