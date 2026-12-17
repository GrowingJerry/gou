<template>
  <!-- US-SESSION-01 PBI-04-FE：验证面板（右面板 Tab①）——三模式互斥（连续跑默认/只探测/逐步跑），
       失败卡片类型化引导修复闭环；own props/events 由壳转接，不 inject 会话上下文（#119 衔接缝） -->
  <div class="verify-panel">
    <!-- 模式组：三单选 + 副标题（切换有确认防误触；修复闭环自动切换不经确认） -->
    <el-radio-group :model-value="mode" class="verify-mode-group" @change="requestMode">
      <el-radio
        v-for="m in VERIFY_MODES"
        :key="m.value"
        :value="m.value"
        class="verify-mode-radio"
      >
        <span class="verify-mode-text">
          <span class="verify-mode-label">{{ m.label }}</span>
          <span class="verify-mode-sub">{{ m.subtitle }}</span>
        </span>
      </el-radio>
    </el-radio-group>

    <!-- 连续跑（F2）：一键 dry-run + 步骤状态流/失败截图/前置 blocked 留痕 + 失败卡片 -->
    <div v-show="mode === 'continuous'" class="verify-section verify-section-continuous">
      <div class="verify-actions">
        <el-button
          type="primary"
          class="run-start-btn"
          :loading="run.running.value"
          :disabled="stepList.length === 0"
          @click="run.start"
        >{{ run.started.value ? '再次连续跑' : '开始连续跑' }}</el-button>
        <span class="verify-hint">后台启动 Chromium 真实执行完整流程（不弹窗）</span>
      </div>
      <div v-if="run.started.value" class="verify-run-result">
        <div class="verify-run-header">
          <span>试跑 #{{ run.runId.value }}</span>
          <el-tag :type="run.tagType.value" size="small">{{ run.statusText.value }}</el-tag>
        </div>
        <!-- 前置 blocked 留痕（US-REUSE-01：前置未通过本用例未执行即终态） -->
        <el-alert
          v-if="run.status.value === 'blocked'"
          class="verify-blocked-alert"
          type="warning"
          :closable="false"
          show-icon
          title="前置用例未通过，本次未执行（blocked）；前置执行留痕见报告详情"
        />
        <div class="verify-run-steps">
          <div
            v-for="s in run.steps.value"
            :key="s.seq"
            class="verify-run-step"
            :class="{ failed: !s.ok, continued: isContinuedResult(s.result) }"
          >
            <span class="verify-run-seq">#{{ s.seq }}</span>
            <!-- #91-C：组头角标 / 组内非首行折叠「同上 ⤴」（失败行永不折叠） -->
            <el-tag
              v-if="s.group && s.group.head && !isDryFailure(s)"
              size="small"
              type="info"
              effect="plain"
              class="dryrun-group-tag"
              :title="dryGroupTip(s)"
            >同画面 ×{{ s.group.size }}</el-tag>
            <span
              v-else-if="s.group && !isDryFailure(s)"
              class="dryrun-group-tag same-tag"
              role="button"
              tabindex="0"
              title="与组内首步同一画面，点击展开该步"
              @click.stop="toggleDryExpand(s)"
            >同上 ⤴</span>
            <template v-if="!isDryCollapsed(s)">
              <span class="verify-run-action">
                <!-- US-ASSERT-02：断言步骤醒目标识，其余动作显示中文句式 -->
                <el-tag v-if="s.action && s.action.startsWith('assert')" type="primary" size="small">断言</el-tag>
                <template v-else>{{ s.action_label || s.action }}</template>
              </span>
              <span class="verify-run-target" :title="s.target">{{ s.target }}</span>
              <span class="verify-run-result">{{ s.result }}</span>
            </template>
          </div>
          <div v-if="run.running.value && run.steps.value.length === 0" class="verify-run-empty">
            执行中，等待步骤回传（每 2 秒刷新）...
          </div>
        </div>
        <el-alert
          v-if="run.error.value"
          type="error"
          :title="run.error.value"
          :closable="false"
          show-icon
        />
        <div v-if="run.shot.value" class="verify-run-shot">
          <div class="verify-shot-label">失败截图：</div>
          <el-image
            :src="run.shot.value"
            fit="contain"
            class="verify-shot-img"
            :preview-src-list="[run.shot.value]"
          />
        </div>
        <!-- 失败卡片（类型化引导，F1） -->
        <FailCards :cards="continuousFailCards" :acting="actingNow" @repair="handleRepair" @edit="gotoEditExpect" @rerun="handleRerun" />
      </div>
    </div>

    <!-- 只探测（F4）：单步/全部 → 行红绿黄 + 体检详情抽屉（默认收起）；只读，不进闭环 -->
    <div v-show="mode === 'probe'" class="verify-section verify-section-probe">
      <div class="verify-actions">
        <el-button
          type="warning"
          class="probe-all-btn"
          :loading="probingAll"
          :disabled="probeRows.length === 0 || batchBusy"
          @click="emit('probe-all')"
        >全部体检</el-button>
        <span class="verify-hint">逐条试定位（结果不落库），不进入修复闭环</span>
      </div>
      <div class="probe-rows">
        <div
          v-for="row in probeRows"
          :key="row.id"
          class="probe-row"
          :class="`probe-${probeStateOf(row).cls}`"
        >
          <span class="probe-dot" />
          <span class="probe-seq">#{{ row.seq }}</span>
          <span class="probe-target" :title="row.value">{{ row.value || row.action }}</span>
          <span class="probe-state-text">{{ probeStateOf(row).text }}</span>
          <el-button
            link
            type="primary"
            size="small"
            class="probe-step-btn"
            :loading="probingId === row.id"
            :disabled="probingAll"
            @click="emit('probe-step', row)"
          >体检</el-button>
        </div>
        <el-empty v-if="!probeRows.length" description="无可体检的定位步骤" :image-size="60" />
      </div>
      <!-- 体检详情抽屉（默认收起，F12） -->
      <div class="probe-detail-drawer">
        <div class="probe-detail-toggle" tabindex="0" @click="probeDetailOpen = !probeDetailOpen" @keydown.enter="probeDetailOpen = !probeDetailOpen">
          体检详情 {{ probeDetailOpen ? '收起' : '展开' }}
        </div>
        <div v-if="probeDetailOpen" class="probe-detail-body">
          <div v-for="row in probedRows" :key="row.id" class="probe-detail-item">
            <div class="probe-detail-head">
              #{{ row.seq }}：{{ probeStateOf(row).text }}（校验于 {{ probeMap[row.id].page_url || '-' }}）
            </div>
            <template v-if="probeMap[row.id].detail && probeMap[row.id].detail.hits">
              <div
                v-for="(hit, i) in probeMap[row.id].detail.hits"
                :key="i"
                class="probe-detail-hit"
              >
                {{ hit.tag }}<template v-if="hit.id">#{{ hit.id }}</template>
                <template v-if="hit.text">「{{ hit.text }}」</template>
                <template v-if="i === (probeMap[row.id].elem_index ?? 0)">（回放取这个）</template>
              </div>
            </template>
          </div>
          <el-empty v-if="!probedRows.length" description="暂无体检结果" :image-size="60" />
        </div>
      </div>
    </div>

    <!-- 逐步跑（F3）：debug 控制组（主按钮 + 折叠更多）+ picking/pick_result 卡片 + 失败卡片 -->
    <div v-show="mode === 'stepwise'" class="verify-section verify-section-stepwise">
      <!-- debug 不存在/已结束：引导开启/重开（E2：不残留半态） -->
      <template v-if="repair.debugEnded.value">
        <div class="verify-actions">
          <el-button
            type="danger"
            class="stepwise-start-btn"
            :loading="debugStarting"
            :disabled="stepList.length === 0"
            @click="emit('start-debug')"
          >{{ debugSnap && ['ended', 'recycled'].includes(debugSnap.status) ? '重新开启单步 debug' : '开启单步 debug' }}</el-button>
        </div>
        <p v-if="debugSnap && ['ended', 'recycled'].includes(debugSnap.status)" class="verify-hint stepwise-ended-hint">
          上一次 debug 已结束，点击重新开启
        </p>
        <p v-else class="verify-hint">逐步执行会话步骤，失败步可就地修复</p>
      </template>
      <template v-else>
        <div class="debug-status-line">
          <el-tag type="danger" size="small">DEBUG</el-tag>
          <span class="debug-status-text">
            当前页：{{ debugSnap?.page_url || '-' }}
            <template v-if="stepList.length">　|　{{ debugProgressText }}</template>
            <template v-if="debugSnap?.running_continuous">（连续执行中…）</template>
          </span>
        </div>

        <div v-if="!repair.picking.value" class="debug-live-shot">
          <div class="debug-live-label">
            <span>实时画面<span v-if="debugSnap?.running_continuous">（每步完成后刷新）</span></span>
            <el-button
              size="small"
              link
              type="primary"
              class="live-float-toggle"
              @click="emit('toggle-live-float')"
            >{{ liveFloatEnabled ? '收起浮窗' : '⛶ 浮窗' }}</el-button>
          </div>
          <el-image
            v-if="pickShot"
            :src="pickShot"
            fit="contain"
            class="debug-live-img"
            :preview-src-list="[pickShot]"
          />
          <p v-else class="verify-hint">
            {{ debugSnap?.running_continuous ? '等待本步执行完成后刷新画面' : '实时画面加载中…' }}
          </p>
        </div>

        <!-- picking 态卡片（点选回写前）：debug 浏览器为服务端 headless 无窗口——
             实时画面截图点选（BR-7 截图回传口径），坐标换算回传服务端 mouse.click -->
        <div v-if="repair.picking.value" class="picking-card">
          <el-alert type="warning" :closable="false" show-icon>
            <template #title>
              拾取中：在下方实时画面中点击新元素（步骤 #{{ pickingSeqText }}）
            </template>
          </el-alert>
          <div v-if="pickShot" class="pick-shot-box">
            <img
              :src="pickShot"
              class="pick-shot-img"
              alt="debug 实时画面"
              @click="handlePickShotClick"
            />
          </div>
          <p v-else class="verify-hint">实时画面加载中…</p>
          <el-button size="small" class="cancel-pick-btn" @click="emit('cancel-pick')">取消拾取</el-button>
        </div>

        <!-- pick_result 卡片（回写后呈现，四态：回写失败 / 409 冲突对比 / 改库影响 N 步 / 未绑回填） -->
        <div v-if="repair.pickResult.value" class="pick-result-card">
          <el-alert
            v-if="repair.pickResult.value.error"
            class="pick-error"
            type="error"
            :closable="false"
            show-icon
            :title="`拾取回写失败：${repair.pickResult.value.error}（已退出拾取，可重新发起）`"
          />
          <el-alert
            v-else-if="repair.pickResult.value.conflict"
            class="pick-conflict"
            type="error"
            :closable="false"
            show-icon
          >
            <template #title>
              元素库定位已被他人修改（409 冲突），本次未回填。最新定位：
              <code>{{ repair.pickResult.value.locator?.method }}={{ repair.pickResult.value.locator?.value }}</code>
              ，请刷新对比后再试
            </template>
          </el-alert>
          <el-alert
            v-else-if="repair.pickResult.value.updated === 'element'"
            class="pick-element"
            type="success"
            :closable="false"
            show-icon
            :title="`已更新元素库定位，影响 ${(repair.pickResult.value.affected_steps || []).length} 步`"
          />
          <el-alert
            v-else
            class="pick-step"
            type="success"
            :closable="false"
            show-icon
            :title="repair.pickResult.value.bound ? '已回填该步定位并绑定元素库' : '已回填该步定位（未绑定元素库）'"
          />
          <div class="pick-result-actions">
            <el-button
              size="small"
              type="warning"
              class="pick-rerun-btn"
              :disabled="debugActing || debugSnap?.status !== 'ready'"
              @click="repair.rerunPickedStep"
            >重跑该步</el-button>
            <el-button size="small" link class="pick-dismiss-btn" @click="repair.dismissPickResult">知道了</el-button>
          </div>
        </div>

        <!-- 主按钮组 -->
        <div class="stepwise-main">
          <el-button
            size="small"
            type="primary"
            :loading="debugActing"
            :disabled="debugSnap?.running_continuous || debugSnap?.status !== 'ready'"
            @click="emit('debug-step')"
          >单步前进</el-button>
          <el-button
            size="small"
            type="success"
            :disabled="debugSnap?.running_continuous || debugSnap?.status !== 'ready'"
            @click="emit('debug-run')"
          >连续执行</el-button>
          <el-button size="small" type="danger" @click="emit('debug-stop')">结束 debug</el-button>
        </div>
        <!-- 折叠：更多控制（默认收起，F11） -->
        <div class="stepwise-more-toggle" tabindex="0" @click="moreOpen = !moreOpen" @keydown.enter="moreOpen = !moreOpen">
          更多控制 {{ moreOpen ? '收起' : '展开' }}
        </div>
        <div v-if="moreOpen" class="stepwise-more">
          <el-button
            size="small"
            :disabled="!debugSnap?.running_continuous"
            @click="emit('debug-pause')"
          >暂停</el-button>
          <el-button
            size="small"
            type="warning"
            :disabled="debugSnap?.status !== 'ready'"
            @click="emit('debug-restart')"
          >从头重跑</el-button>
          <el-button
            size="small"
            type="warning"
            :disabled="!cursorRow || debugSnap?.running_continuous || debugSnap?.status !== 'ready'"
            @click="emit('debug-rerun', cursorRow?.id)"
          >重跑该步</el-button>
          <el-button
            size="small"
            type="warning"
            :disabled="!cursorRow || debugSnap?.running_continuous || debugSnap?.status !== 'ready'"
            @click="emit('debug-resume', cursorRow?.id)"
          >从该步继续</el-button>
        </div>

        <!-- 逐步跑失败卡片（debug 结果流） -->
        <FailCards :cards="debugFailCards" :acting="actingNow" @repair="handleRepair" @edit="gotoEditExpect" @rerun="handleRerun" />
      </template>
    </div>
  </div>
</template>

<script setup>
// US-SESSION-01 PBI-04-FE：验证面板。own props/events（壳转接 ctx），不 inject SESSION_CTX；
// 连续跑 dry-run 为面板自有数据流（useVerifyRun），debug/体检动作经事件回壳复用既有处理器。
import { computed, ref } from 'vue'

import { MATCHABLE_ACTIONS } from '@/views/ui-auto/matchBadge'
import FailCards from './FailCards.vue'
import { useVerifyModes, VERIFY_MODES } from '../composables/useVerifyModes'
import { useVerifyRun } from '../composables/useVerifyRun'
import { useVerifyRepair, classifyFailure, FAILURE_TYPES } from '../composables/useVerifyRepair'

const props = defineProps({
  sessionId: { type: Number, required: true },
  stepList: { type: Array, default: () => [] },
  debugActive: { type: Boolean, default: false },
  debugSnap: { type: Object, default: null },
  debugActing: { type: Boolean, default: false },
  debugStarting: { type: Boolean, default: false },
  probeMap: { type: Object, default: () => ({}) },
  probingId: { type: Number, default: null },
  probingAll: { type: Boolean, default: false },
  batchBusy: { type: Boolean, default: false },
  // debug 实时画面（停驻主动取帧；连续执行复用状态快照中的逐步截图）
  pickShot: { type: String, default: '' },
  // #125：实时画面悬浮浮窗偏好（壳持久化；面板提供切换入口）
  liveFloatEnabled: { type: Boolean, default: false },
  // 可选：壳提升的共享连续跑状态（保存面板读同一份试跑结果做软提醒/失败跳转）；
  // 缺省回退面板自建（独立挂载/既有测试不受影响）
  run: { type: Object, default: null },
})

const emit = defineEmits([
  'start-debug', 'debug-step', 'debug-run', 'debug-pause', 'debug-restart', 'debug-stop',
  'debug-rerun', 'debug-resume', 'enter-pick', 'cancel-pick', 'pick-at',
  'probe-step', 'probe-all', 'edit-step',
  'toggle-live-float',
])

// 数据流装配：连续跑 → 修复编排（读 props/发事件）→ 模式组（hasActivity 依赖前两者）
const run = props.run || useVerifyRun({ sessionId: computed(() => props.sessionId) })
const repair = useVerifyRepair({ props, emit })
const { mode, requestMode } = useVerifyModes({
  hasActivity: (m) =>
    (m === 'continuous' && run.started.value)
    || (m === 'probe' && props.probingAll)
    || (m === 'stepwise' && props.debugActive && !repair.debugEnded.value),
})

const moreOpen = ref(false)
const probeDetailOpen = ref(false)
const debugAtEnd = computed(() => props.stepList.length > 0
  && (props.debugSnap?.cursor ?? 0) >= props.stepList.length)
const debugProgressText = computed(() => debugAtEnd.value
  ? `已到最后一步：${props.stepList.length}/${props.stepList.length}`
  : `游标：${(props.debugSnap?.cursor ?? 0) + 1}/${props.stepList.length}`)

// 实时画面点选：显示坐标 → 截图原始像素坐标换算回传（服务端 mouse.click 触发 picker 捕获）
const handlePickShotClick = (e) => {
  const img = e.currentTarget
  const rect = img.getBoundingClientRect()
  if (!rect.width || !rect.height || !img.naturalWidth || !img.naturalHeight) return
  const x = Math.round((e.clientX - rect.left) * (img.naturalWidth / rect.width))
  const y = Math.round((e.clientY - rect.top) * (img.naturalHeight / rect.height))
  emit('pick-at', { x, y })
}

// #91-C 同画面折叠 + continued 标识（旧版试跑步骤流口径平移：失败行永不折叠）
const expandedDrySeq = ref(new Set())
const isContinuedResult = (r) => String(r || '').startsWith('失败-已继续')
const isDryFailure = (step) => String(step?.result || '').startsWith('失败')
const isDryCollapsed = (step) => !isDryFailure(step) && Boolean(step?.group)
  && !step.group.head && !expandedDrySeq.value.has(step.seq)
const toggleDryExpand = (step) => {
  if (!step?.group || step.group.head) return
  const next = new Set(expandedDrySeq.value)
  if (next.has(step.seq)) next.delete(step.seq)
  else next.add(step.seq)
  expandedDrySeq.value = next
}
const dryGroupTip = (step) => {
  const group = step?.group || {}
  return `步骤 ${group.start ?? step.seq}-${group.end ?? step.seq} 同画面（${group.size ?? 1} 步）`
}

// 游标步（逐步跑「重跑该步/从该步继续」的目标）
const cursorRow = computed(() => props.stepList[props.debugSnap?.cursor] || null)

const pickingSeqText = computed(() => {
  const row = props.stepList.find((s) => s.id === repair.pickingStep.value)
  return row?.seq ?? '-'
})

// 失败卡片：连续跑取 dry-run 步骤流（按 seq 回联步骤行）；逐步跑取 debug 结果流（step_id 直联）
const toCard = (key, seq, row, text, screenshot) => {
  const type = classifyFailure({ action: row?.action || '', text })
  return { key, seq, row, text, screenshot, type, ...FAILURE_TYPES[type] }
}
const continuousFailCards = computed(() =>
  run.failedSteps.value.map((s) => toCard(
    `dry-${s.seq}`, s.seq,
    props.stepList.find((x) => x.seq === s.seq) || null,
    s.result || '', null,
  )))
const debugFailCards = computed(() =>
  (props.debugSnap?.results || [])
    .filter((r) => r && r.ok === false)
    .map((r) => {
      const row = props.stepList.find((x) => x.id === r.step_id) || null
      return toCard(`dbg-${r.step_id}`, row?.seq ?? '-', row, r.error || '', r.screenshot || '')
    }))

const actingNow = computed(() => props.debugActing || repair.repairing.value)

// 定位失败 → 就地修复：自动切逐步跑（force 不经确认）+ enter_pick 编排（debug 不存在/ended 先创建/重开）
const handleRepair = async (card) => {
  if (!card.row) return
  await requestMode('stepwise', { force: true })
  repair.startRepair(card.row)
}
// 断言失败 → 去改期望值：高亮跳步骤编辑器（经壳事件转接 StepFlow 行内编辑）
const gotoEditExpect = (card) => {
  if (card.row) emit('edit-step', card.row)
}
// 超时 → 再跑一次该步（既有 rerun 语义；连续跑发起时先切逐步跑并保证 debug）
const handleRerun = async (card) => {
  if (!card.row) return
  if (mode.value === 'stepwise' && !repair.debugEnded.value) {
    emit('debug-rerun', card.row.id)
    return
  }
  await requestMode('stepwise', { force: true })
  repair.startRerun(card.row)
}

// 只探测：行红绿黄（复用 StepFlow 体检列同口径文案）
const probeRows = computed(() => props.stepList.filter((s) => MATCHABLE_ACTIONS.includes(s.action)))
const probeStateOf = (row) => {
  const probe = props.probeMap[row.id]
  if (!probe) return { cls: 'none', text: '未体检' }
  if (probe.hit_count === 0) return { cls: 'fail', text: '定位失效' }
  if (probe.hit_count === 1) return { cls: 'ok', text: '唯一命中' }
  return { cls: 'multi', text: `命中 ${probe.hit_count} 个（取第 ${(probe.elem_index ?? 0) + 1} 个）` }
}
const probedRows = computed(() => probeRows.value.filter((r) => props.probeMap[r.id]))
</script>

<style scoped>
.verify-panel { display: flex; flex-direction: column; gap: 12px; }
/* 模式组：三单选竖排 + 副标题 */
.verify-mode-group { display: flex; flex-direction: column; align-items: stretch; gap: 4px; }
.verify-mode-radio { margin-right: 0; height: auto; padding: 2px 0; }
.verify-mode-text { display: inline-flex; flex-direction: column; line-height: 1.3; vertical-align: middle; }
.verify-mode-label { font-size: 13px; }
.verify-mode-sub { font-size: 12px; color: var(--ui-muted); }
.verify-section { display: flex; flex-direction: column; gap: 8px; }
.verify-actions { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.verify-actions .el-button { margin-left: 0; }
.verify-hint { font-size: 12px; color: var(--ui-muted); }
/* 连续跑结果区 */
.verify-run-result { display: flex; flex-direction: column; gap: 8px; }
.verify-run-header { display: flex; align-items: center; gap: 8px; font-size: 13px; }
.verify-run-steps {
  max-height: 240px; overflow-y: auto;
  border: 1px solid var(--ui-line); border-radius: 4px; padding: 4px 8px;
}
.verify-run-step { display: flex; gap: 8px; font-size: 12px; padding: 2px 0; color: var(--ui-muted); }
.verify-run-step.failed { color: var(--ui-danger); }
/* 与浅色同理：.continued 写在 .failed 之后压过红（失败-已继续=重试兜底成功口径） */
.verify-run-step.continued { color: var(--ui-warning); }
.verify-run-seq { flex-shrink: 0; color: var(--ui-muted); }
.verify-run-action { flex-shrink: 0; }
.verify-run-target { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; color: var(--ui-muted); }
.verify-run-result { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.dryrun-group-tag { flex-shrink: 0; }
.dryrun-group-tag.same-tag { color: var(--ui-primary); cursor: pointer; font-size: 12px; user-select: none; }
.pick-shot-box { border: 1px solid var(--ui-warning); border-radius: 4px; overflow: hidden; }
.pick-shot-img { display: block; width: 100%; cursor: crosshair; }
.verify-run-empty { font-size: 12px; color: var(--ui-muted); padding: 4px 0; }
.verify-shot-label { font-size: 12px; color: var(--ui-muted); margin-bottom: 4px; }
.verify-shot-img { max-height: 200px; border: 1px solid var(--ui-danger); border-radius: 4px; }
/* 只探测 */
.probe-rows { display: flex; flex-direction: column; }
.probe-row { display: flex; align-items: center; gap: 6px; font-size: 12px; padding: 4px 0; border-bottom: 1px solid var(--ui-line); }
.probe-dot { width: 8px; height: 8px; border-radius: 50%; background: var(--ui-muted); flex-shrink: 0; }
.probe-ok .probe-dot { background: var(--ui-success); }
.probe-fail .probe-dot { background: var(--ui-danger); }
.probe-multi .probe-dot { background: var(--ui-warning); }
.probe-seq { color: var(--ui-muted); flex-shrink: 0; }
.probe-target { flex: 1; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.probe-state-text { flex-shrink: 0; color: var(--ui-muted); }
.probe-fail .probe-state-text { color: var(--ui-danger); }
.probe-multi .probe-state-text { color: var(--ui-warning); }
.probe-detail-drawer { border: 1px dashed var(--ui-line); border-radius: 6px; }
.probe-detail-toggle { padding: 6px 10px; font-size: 12px; color: var(--ui-primary); cursor: pointer; user-select: none; }
.probe-detail-body { padding: 0 10px 8px; }
.probe-detail-item { font-size: 12px; padding: 4px 0; border-top: 1px solid var(--ui-line); }
.probe-detail-head { color: var(--ui-text); }
.probe-detail-hit { color: var(--ui-muted); padding-left: 12px; }
/* 逐步跑 */
.debug-status-line { display: flex; align-items: center; gap: 8px; }
.debug-status-text {
  font-size: 12px; color: var(--ui-muted); flex: 1; min-width: 0;
  overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
}
.debug-live-shot { display: flex; flex-direction: column; gap: 4px; }
.debug-live-label { font-size: 12px; color: var(--ui-muted); display: flex; align-items: center; justify-content: space-between; gap: 8px; }
.debug-live-img { display: block; width: 100%; max-height: 320px; border: 1px solid var(--ui-line); border-radius: 4px; }
.stepwise-main { display: flex; gap: 8px; flex-wrap: wrap; }
.stepwise-main .el-button { margin-left: 0; }
.stepwise-more-toggle { font-size: 12px; color: var(--ui-primary); cursor: pointer; user-select: none; }
.stepwise-more { display: flex; gap: 8px; flex-wrap: wrap; }
.stepwise-more .el-button { margin-left: 0; }
.picking-card,
.pick-result-card { display: flex; flex-direction: column; gap: 8px; }
.picking-card .cancel-pick-btn { align-self: flex-start; }
.pick-result-actions { display: flex; gap: 8px; align-items: center; }
.pick-result-actions .el-button { margin-left: 0; }

html.dark .verify-mode-sub,
html.dark .verify-hint,
html.dark .debug-status-text,
html.dark .debug-live-label,
html.dark .probe-detail-hit { color: var(--muted); }
html.dark .verify-run-steps,
html.dark .probe-detail-item { border-color: var(--border-soft); }
html.dark .probe-row { border-bottom-color: var(--border-soft); }
html.dark .probe-detail-drawer { border-color: var(--border-soft); }
html.dark .probe-detail-head { color: var(--fg-2); }
</style>
