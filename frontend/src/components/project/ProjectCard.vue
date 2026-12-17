<template>
  <div
    class="project-card"
    :class="{ 'is-degraded': !project.hasMetrics }"
    :data-project-id="project.id"
    tabindex="0"
    :aria-label="`${project.name}，进入项目概览`"
    @click="emit('open')"
    @keydown.enter.self="emit('open')"
  >
    <!-- US-NAV-02 B2：大屏项目卡片（指标由 dashboardMerge 归并；缺指标走降级态） -->
    <div class="card-head">
      <span class="card-name" :title="project.name">{{ project.name }}</span>
      <span v-if="running" class="running-badge">运行中</span>
      <!-- 下拉不 teleport 到 body：菜单项点击必须阻止冒泡，否则会触发卡片「进入项目」 -->
      <el-dropdown
        v-if="project.canManage"
        trigger="click"
        :teleported="false"
        @click.stop
        @command="onCommand"
      >
        <span class="card-menu-trigger" title="更多操作" @click.stop>
          <el-icon><MoreFilled /></el-icon>
        </span>
        <template #dropdown>
          <el-dropdown-menu>
            <el-dropdown-item command="edit" @click.stop>编辑</el-dropdown-item>
            <el-dropdown-item command="delete" class="card-delete-item" divided @click.stop>删除</el-dropdown-item>
          </el-dropdown-menu>
        </template>
      </el-dropdown>
    </div>

    <div v-if="!project.hasMetrics" class="card-degraded">
      <el-icon><WarningFilled /></el-icon>
      <span>指标暂不可用</span>
    </div>

    <div v-else class="card-body">
      <PassRateRing
        :pass-count="project.passCount"
        :total-count="project.totalCount"
        :activity-count="project.activityCount"
      />
      <div class="card-side">
        <div class="card-activity">
          <span class="activity-label">最近活动</span>
          <template v-if="project.lastActivityAt">
            <el-tag :type="statusTagType" size="small">{{ statusLabel }}</el-tag>
            <span class="activity-time">{{ activityText }}</span>
          </template>
          <span v-else class="activity-none">暂无活动</span>
        </div>
        <div class="card-trend">
          <TrendSparkline v-if="!project.trendOmitted" :points="project.trend" />
          <div v-else class="trend-omitted" role="img" aria-label="近 7 天趋势数据暂不可用">
            <span v-for="index in 7" :key="index" class="omitted-dot" />
            <span class="omitted-text">趋势数据暂不可用</span>
          </div>
        </div>
      </div>
    </div>

    <div class="card-foot">
      <el-button
        v-if="project.canDownload"
        class="card-download"
        size="small"
        text
        :loading="downloading"
        @click.stop="emit('download')"
      >
        <el-icon><Download /></el-icon>
        客户端下载
      </el-button>
      <span v-if="!project.hasMetrics && metricsPending" class="card-foot-note">数据加载中</span>
      <span v-else-if="!project.hasMetrics" class="card-foot-note">指标暂不可用</span>
      <span v-else-if="!project.totalCount" class="card-foot-note">暂无运行</span>
      <span v-else class="card-foot-note">{{ project.passCount }}/{{ project.totalCount }} 通过</span>
    </div>
  </div>
</template>

<script setup>
import { computed } from 'vue'
import dayjs from 'dayjs'
import { Download, MoreFilled, WarningFilled } from '@element-plus/icons-vue'

import PassRateRing from '@/components/shell/PassRateRing.vue'
import TrendSparkline from '@/components/shell/TrendSparkline.vue'

const props = defineProps({
  project: { type: Object, required: true },
  downloading: { type: Boolean, default: false },
  // 指标请求是否仍在途：区分「加载中」与「加载失败/缺失」两种页脚文案
  metricsPending: { type: Boolean, default: false },
})

const emit = defineEmits(['open', 'edit', 'delete', 'download'])

const STATUS_LABEL = {
  queued: '排队中',
  running: '执行中',
  success: '成功',
  failed: '失败',
  timeout: '超时',
  blocked: '前置失败',
}
const STATUS_TAG = {
  queued: 'primary',
  running: 'primary',
  success: 'success',
  failed: 'danger',
  timeout: 'danger',
  blocked: 'warning',
}

// total=0 但有活动 → 运行中（PassRateRing 同口径的虚线环）
const running = computed(() => props.project.totalCount === 0 && props.project.activityCount > 0)
const statusLabel = computed(() => (
  STATUS_LABEL[props.project.lastActivityStatus] || props.project.lastActivityStatus || '未知'
))
const statusTagType = computed(() => STATUS_TAG[props.project.lastActivityStatus] || 'info')
const activityText = computed(() => {
  const at = props.project.lastActivityAt
  return at && dayjs(at).isValid() ? dayjs(at).format('MM-DD HH:mm') : ''
})

const onCommand = (command) => {
  if (command === 'edit') emit('edit')
  else if (command === 'delete') emit('delete')
}
</script>

<style scoped>
.project-card {
  display: flex;
  flex-direction: column;
  gap: 12px;
  padding: 16px 18px;
  border-radius: var(--radius-lg);
  border: 1px solid var(--glass-border);
  background: linear-gradient(152deg, var(--glass-bg) 0%, var(--glass-bg-2) 100%);
  backdrop-filter: blur(var(--glass-blur)) saturate(170%);
  -webkit-backdrop-filter: blur(var(--glass-blur)) saturate(170%);
  box-shadow: 0 8px 24px -18px rgba(23, 74, 178, 0.35);
  cursor: pointer;
  transition: transform var(--motion-base) var(--ease-standard),
    box-shadow var(--motion-base) var(--ease-standard);
}

.project-card:hover {
  transform: translateY(-3px);
  box-shadow: 0 14px 32px -18px rgba(23, 74, 178, 0.45);
}

.project-card:focus-visible {
  outline: none;
  box-shadow: var(--focus-ring), 0 14px 32px -18px rgba(23, 74, 178, 0.45);
}

.card-head {
  display: flex;
  align-items: center;
  gap: 8px;
}

.card-name {
  flex: 1;
  min-width: 0;
  font-family: var(--font-display, inherit);
  font-size: 16px;
  font-weight: 600;
  color: var(--fg);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.running-badge {
  flex: none;
  padding: 2px 8px;
  border-radius: var(--radius-pill);
  background: color-mix(in srgb, var(--accent) 14%, transparent);
  color: var(--accent);
  font-size: 12px;
  font-weight: 600;
}

.card-menu-trigger {
  display: inline-flex;
  padding: 3px 4px;
  border-radius: 6px;
  color: var(--muted);
  cursor: pointer;
}

.card-menu-trigger:focus-visible {
  outline: none;
  box-shadow: var(--focus-ring);
}

.card-menu-trigger:hover {
  background: var(--surface);
  color: var(--fg);
}

.card-menu-trigger .el-icon {
  transform: rotate(90deg);
}

:deep(.card-delete-item) {
  color: var(--danger);
}

:deep(.card-delete-item):hover {
  background: color-mix(in srgb, var(--danger) 10%, transparent);
  color: var(--danger);
}

.card-body {
  display: flex;
  align-items: center;
  gap: 16px;
}

.card-body :deep(.pass-rate-ring) {
  flex: none;
  width: 92px;
  height: 92px;
}

.card-side {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.card-activity {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
  font-size: 12px;
  color: var(--muted);
}

.activity-time,
.activity-none {
  font-size: 12px;
  color: var(--muted);
}

.card-trend :deep(.trend-sparkline) {
  width: 100%;
  max-width: 240px;
  height: 56px;
}

.trend-omitted {
  display: flex;
  align-items: center;
  gap: 4px;
  min-height: 56px;
}

.omitted-dot {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: var(--border);
}

.omitted-text {
  margin-left: 4px;
  font-size: 12px;
  color: var(--muted);
}

.card-degraded {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 8px;
  min-height: 92px;
  border-radius: var(--radius-md);
  background: var(--surface);
  color: var(--muted);
  font-size: 13px;
}

.card-foot {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  border-top: 1px dashed var(--border-soft);
  padding-top: 10px;
  min-height: 32px;
}

.card-foot-note {
  font-size: 12px;
  color: var(--muted);
}

.card-download {
  color: var(--accent);
}
</style>
