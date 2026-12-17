<template>
  <!-- US-SESSION-01 PBI-03-FE：会话工作台壳——顶部信息条（chips 全保留 + 停止/返回/放弃重录 + AI 状态卡 + 登录态失效条 + 工具栏）；
       主区左≈70% 步骤流（StepFlow）+ 右≈30% 工作面板（可开合/拖拽调宽/全屏，宽度记忆 localStorage）；
       录制中右区收起为「停止录制」聚焦态，步骤流实时流入与角标轮询照旧 -->
  <div class="session-workbench record-session-view">
    <!-- 顶部：会话信息（#63：名称/状态/环境/步骤数等收进一行 chips，不再多卡占屏） -->
    <el-card class="session-card" v-loading="loadingSession">
      <div class="session-chips">
        <span class="session-chip">
          <label>名称：</label>
          <span class="session-chip-value">{{ session?.name || '-' }}</span>
        </span>
        <span class="session-chip">
          <label>状态：</label>
          <el-tag :type="statusType(session?.status)" size="small">
            {{ statusText(session?.status) }}
          </el-tag>
          <!-- US-ENTRY-01 AC-4：已保存用例标记 + 跳用例管理页溯源 -->
          <!-- #66：el-link 无 href 原生不可聚焦，补 tabindex+Enter -->
          <el-link
            v-if="session?.bound_case"
            type="success"
            class="bound-case-link"
            tabindex="0"
            @click="goBoundCase"
            @keydown.enter="goBoundCase"
          >
            已保存为用例「{{ session.bound_case_name || session.bound_case }}」→
          </el-link>
          <!-- #33：绑定用例的会话提供「放弃重录」（解绑 + 清重录残留，用例来源回退历史有效会话） -->
          <el-button
            v-if="session?.bound_case"
            type="danger"
            link
            size="small"
            class="abandon-rerecord-btn"
            :loading="abandoning"
            @click="handleAbandonRerecord"
          >放弃重录</el-button>
        </span>
        <span class="session-chip">
          <label>环境：</label>
          <span class="session-chip-value">{{ session?.host || '-' }}</span>
        </span>
        <span class="session-chip">
          <label>步骤数：</label>
          <span class="session-chip-value">{{ stepList.length }}</span>
        </span>
        <!-- US-ENV-02：录制分辨率透出（null=默认 1280×720；回放恒定取此值） -->
        <span class="session-chip">
          <label>分辨率：</label>
          <span class="session-chip-value">{{ viewportText }}</span>
        </span>
        <span class="session-actions">
          <el-button
            v-if="session?.status === 'recording' || session?.status === 'preparing'"
            type="danger"
            :loading="stopping"
            @click="handleStopRecord"
          >
            <el-icon><VideoPause /></el-icon>
            {{ session?.status === 'preparing' ? '停止预备' : '停止录制' }}
          </el-button>
          <el-button v-else @click="goBack">返回用例</el-button>
        </span>
      </div>
    </el-card>

    <!-- 前置预备横幅（US-RECORD-05）：preparing 显示当前前置/进度/预计耗时；prep_failed 显示失败详情与重试 -->
    <el-card v-if="prepLocked" class="prep-card">
      <template v-if="session?.status === 'preparing'">
        <div class="prep-head">
          <el-tag type="warning" size="small">前置预备中</el-tag>
          <span v-if="prepProgress" class="prep-current">
            正在执行第 {{ prepCurrentSeq }}/{{ prepTotal }} 个前置：{{ prepProgress.current_case_name || '-' }}
          </span>
          <span v-else class="prep-current">正在执行前置用例…</span>
          <span v-if="prepEstimatedText" class="prep-estimate">预计耗时 {{ prepEstimatedText }}</span>
          <el-button
            type="danger"
            size="small"
            class="prep-stop-btn"
            :loading="stopping"
            @click="handleStopRecord"
          >停止</el-button>
        </div>
        <el-progress
          v-if="prepTotal"
          class="prep-progress"
          :percentage="prepPercent"
          :stroke-width="8"
        />
        <div v-if="prepCaseItems.length" class="prep-dots">
          <span
            v-for="(item, idx) in prepCaseItems"
            :key="item.id"
            class="prep-dot"
            :class="{
              'is-done': prepCompletedIds.includes(item.id),
              'is-current': prepProgress?.current_case_id === item.id,
            }"
          >{{ idx + 1 }}. {{ item.name }}</span>
        </div>
        <!-- WP5 5.9：当前 attempt 的执行位置与恢复/清理状态（后端白名单派生，缺省不占位） -->
        <div class="prep-attempt-line">
          <span class="prep-execution">执行位置：{{ prepExecutionLabel }}</span>
          <span v-if="prepAttemptShortId" class="prep-attempt-id">尝试：{{ prepAttemptShortId }}</span>
          <span v-if="prepPhaseLabel" class="prep-attempt-phase">{{ prepPhaseLabel }}</span>
          <el-tag
            v-if="prepRecoveryText"
            :type="prepRecoveryType"
            size="small"
            class="prep-recovery-tag"
          >{{ prepRecoveryText }}</el-tag>
        </div>
        <div v-if="sessionSyncFailed" class="prep-conn-hint">
          状态同步中断，正在自动重试（断线不等于前置失败）
        </div>
        <div v-if="prepPageUrl" class="prep-url">页面：{{ prepPageUrl }}</div>
      </template>
      <template v-else>
        <div class="prep-head">
          <el-tag type="danger" size="small">前置预备失败</el-tag>
          <span class="prep-current">录制未开始：前置用例执行失败，修复后重新发起预备</span>
        </div>
        <div
          v-if="prepError || prepAttemptShortId || prepCleanupPending || prepRecoveryText"
          class="prep-fail-body"
        >
          <div class="prep-attempt-line">
            <span class="prep-execution">执行位置：{{ prepExecutionLabel }}</span>
            <span v-if="prepAttemptShortId" class="prep-attempt-id">尝试：{{ prepAttemptShortId }}</span>
            <span v-if="prepPhaseLabel" class="prep-attempt-phase">{{ prepPhaseLabel }}</span>
            <el-tag
              v-if="prepRecoveryText"
              :type="prepRecoveryType"
              size="small"
              class="prep-recovery-tag"
            >{{ prepRecoveryText }}</el-tag>
          </div>
          <div v-if="sessionSyncFailed" class="prep-conn-hint">
            状态同步中断，正在自动重试（断线不等于前置失败）
          </div>
          <div v-if="prepError" class="prep-fail-line">
            前置用例：<strong>{{ prepError.case_name || '#' + prepError.case_id }}</strong>
          </div>
          <div v-if="prepError?.step_seq" class="prep-fail-line">
            失败步骤：第 {{ prepError.step_seq }} 步
            <template v-if="prepError.step_action">（{{ actionText(prepError.step_action) }}）</template>
          </div>
          <div v-if="prepErrorCategoryLabel || prepErrorCode" class="prep-fail-classification">
            错误分类：{{ prepErrorCategoryLabel || '未分类' }}
            <span v-if="prepErrorCode" class="prep-error-code">（{{ prepErrorCode }}）</span>
          </div>
          <div v-if="prepErrorMessage" class="prep-fail-reason">原因：{{ prepErrorMessage }}</div>
          <el-image
            v-if="prepError.screenshot"
            :src="prepError.screenshot"
            fit="contain"
            class="prep-fail-shot"
            :preview-src-list="[prepError.screenshot]"
          />
          <div v-if="prepDrift" class="prep-drift">
            <div class="prep-fail-line">
              前置来源已变更：<strong>{{ prepDrift.case_name || '#' + prepDrift.case_id }}</strong>
              <template v-if="prepDrift.old_step_count !== null && prepDrift.new_step_count !== null">
                （步骤 {{ prepDrift.old_step_count }} → {{ prepDrift.new_step_count }}）
              </template>
            </div>
            <div class="prep-fail-line">
              {{ prepDrift.source_deleted
                ? '来源会话已删除，需重新绑定或修改前置。'
                : '需确认使用最新前置步骤后才能继续。' }}
            </div>
          </div>
          <div class="prep-fail-actions">
            <el-button
              type="warning"
              class="prep-retry-btn"
              :loading="prepRetrying"
              :disabled="prepCleanupPending"
              @click="handlePrepRetry"
            >{{ prepCleanupPending ? '清理中…' : '重新发起预备' }}</el-button>
            <el-button
              v-if="prepDrift && !prepDrift.source_deleted"
              type="primary"
              class="prep-drift-accept-btn"
              :loading="prepRetrying"
              :disabled="prepCleanupPending"
              @click="handlePrepAcceptDrift"
            >使用最新前置步骤</el-button>
            <el-button
              class="prep-change-chain-btn"
              :disabled="prepCleanupPending"
              @click="openPrepChainDialog"
            >修改前置</el-button>
          </div>
        </div>
      </template>
    </el-card>

    <!-- AI 生成状态卡（2.5.1 占位轮询 / 2.5.2 成功开 diff 预览 + 可重新打开 + 失败重试） -->
    <el-card v-if="isAIMode" class="ai-status-card" style="margin-bottom: 16px">
      <el-alert
        :type="aiTaskStatus === 'success' ? 'success' : (['failed', 'timeout'].includes(aiTaskStatus) ? 'error' : 'info')"
        :closable="false"
        show-icon
      >
        <template #title>
          <span v-if="!aiTaskId">AI 录制模式：停止录制后自动调用 AI 生成脚本</span>
          <span v-else-if="aiTaskStatus === 'queued'">AI 任务已提交，排队中（任务 #{{ aiTaskId }}）...</span>
          <span v-else-if="aiTaskStatus === 'running'">AI 生成中（任务 #{{ aiTaskId }}）...</span>
          <span v-else-if="aiTaskStatus === 'success'">AI 生成完成（任务 #{{ aiTaskId }}）</span>
          <span v-else-if="aiTaskStatus === 'failed'">AI 生成失败（任务 #{{ aiTaskId }}）：{{ aiError }}</span>
          <span v-else-if="aiTaskStatus === 'timeout'">AI 生成超时（任务 #{{ aiTaskId }}）</span>
        </template>
        <!-- 成功：查看/重新打开 diff 对话框 -->
        <el-button
          v-if="aiTaskStatus === 'success' && lastSuccessTask"
          type="primary"
          size="small"
          style="margin-top: 8px"
          @click="diffDialogVisible = true"
        >
          查看 AI 生成结果
        </el-button>
        <!-- 失败/超时：重试 -->
        <el-button
          v-if="['failed', 'timeout'].includes(aiTaskStatus)"
          type="warning"
          size="small"
          style="margin-top: 8px"
          :loading="aiGenerating"
          @click="handleAIGenerate"
        >
          重试
        </el-button>
      </el-alert>
    </el-card>

    <!-- 登录态失效提示条（US-AUTH-02 AC-4：注入后首次导航被重定向回登录页） -->
    <el-card v-if="session?.auth_status === 'invalid'" class="auth-invalid-card">
      <el-alert type="error" :closable="false" show-icon>
        <template #title>
          登录态已失效：打开目标环境后被重定向回登录页。
          <el-button type="warning" size="small" style="margin-left: 8px"
                     @click="openAuthRefreshDialog">刷新登录态</el-button>
        </template>
      </el-alert>
    </el-card>

    <!-- 工具栏（#63：提示条默认收起为一行摘要；PBI-05 后次要操作直出） -->
    <el-card class="toolbar-card">
      <div class="toolbar-row">
        <div class="tip-collapse">
          <div class="tip-summary-row" :class="session?.status === 'recording' ? 'tip-warning' : 'tip-info'">
            <span class="tip-summary">{{ tipSummary }}</span>
            <el-button link type="primary" size="small" class="tip-toggle" @click="tipExpanded = !tipExpanded">
              {{ tipExpanded ? '收起' : '展开' }}
            </el-button>
          </div>
          <el-alert
            v-if="tipExpanded && session?.status === 'recording'"
            type="warning"
            :closable="false"
            show-icon
            title="录制中：请在服务端浏览器窗口中操作被测系统，步骤会实时回传（每 2 秒自动刷新）"
          />
          <el-alert
            v-else-if="tipExpanded && session?.status === 'preparing'"
            type="warning"
            :closable="false"
            show-icon
            title="前置预备中：正在按序执行前置用例，完成后自动进入录制（每 2 秒刷新进度）"
          />
          <el-alert
            v-else-if="tipExpanded && session?.status === 'prep_failed'"
            type="error"
            :closable="false"
            show-icon
            title="前置预备失败：修复后重新发起预备；失败的前置不会自动跳过"
          />
          <el-alert
            v-else-if="tipExpanded"
            type="info"
            :closable="false"
            show-icon
            title="录制已停止，可编辑步骤、匹配元素、生成脚本并回填到用例"
          />
        </div>
        <div class="toolbar-actions">
          <!-- 次要操作直出（PBI-05：批量匹配/生成脚本/源码对照/手动刷新/更多下拉已消亡，
               入口收进保存面板与步骤流既有位置） -->
          <span class="toolbar-secondary">
            <el-button
              v-if="['stopped', 'generated'].includes(session?.status)"
              type="warning"
              plain
              :loading="rerecordStarting"
              @click="handleRerecordSession"
            >重新录制</el-button>
            <el-button
              type="primary"
              plain
              :disabled="session?.status === 'recording' || prepLocked || isPicking"
              @click="openExtractDialog"
            >
              提取登录态
            </el-button>
            <!-- PR-3：会话文件产物（上传留存/下载记录，抽屉内查看） -->
            <el-button :disabled="isPicking" @click="openArtifactDrawer">
              <el-icon><Folder /></el-icon>
              文件产物
            </el-button>
          </span>
        </div>
      </div>
    </el-card>

    <!-- 主区：左步骤流 + 右工作面板 -->
    <div class="workbench-main" :class="{ 'is-fullscreen': panelFullscreen && !isRecording }">
      <div class="workbench-left">
        <StepFlow />
      </div>
      <template v-if="!isRecording && !prepLocked">
        <div
          v-if="panelOpen && !panelFullscreen"
          class="workbench-divider"
          title="拖拽调整面板宽度"
          @mousedown="startResize"
        ></div>
        <aside v-if="panelOpen" class="workbench-panel" :style="panelStyle">
          <div class="panel-header">
            <span class="panel-title">工作面板</span>
            <span class="panel-actions">
              <el-button link size="small" class="panel-fullscreen-btn" @click="toggleFullscreen">
                {{ panelFullscreen ? '还原' : '全屏' }}
              </el-button>
              <el-button link size="small" class="panel-collapse-btn" @click="togglePanel">收起</el-button>
            </span>
          </div>
          <div class="panel-body">
            <!-- 资产轻菜单：提取登录态 / 文件产物（既有弹窗/抽屉原样挂载于壳底部） -->
            <div class="asset-menu">
              <div class="panel-group-title">资产</div>
              <el-button plain size="small" class="asset-menu-btn" :disabled="isPicking" @click="openExtractDialog">提取登录态</el-button>
              <el-button plain size="small" class="asset-menu-btn" :disabled="isPicking" @click="openArtifactDrawer">文件产物</el-button>
            </div>
            <!-- PBI-04/05-FE：验证/保存双面板；连续跑状态壳级共享（verifyRun），保存面板读同一份试跑结果 -->
            <el-tabs v-model="panelTab" class="panel-tabs">
              <el-tab-pane label="验证" name="verify">
                <VerifyPanel
                  :session-id="sessionId"
                  :run="verifyRun"
                  :step-list="stepList"
                  :debug-active="debugActive"
                  :debug-snap="debugSnap"
                  :debug-acting="debugActing"
                  :debug-starting="debugStarting"
                  :probe-map="probeMap"
                  :probing-id="probingId"
                  :probing-all="probingAll"
                  :batch-busy="batchProgress.visible"
                  :pick-shot="pickShot"
                  :live-float-enabled="liveFloatEnabled"
                  @start-debug="startDebug"
                  @debug-step="handleDebugStep"
                  @debug-run="handleDebugRun"
                  @debug-pause="handleDebugPause"
                  @debug-restart="handleDebugRestart"
                  @debug-stop="handleDebugStop"
                  @debug-rerun="panelDebugRerun"
                  @debug-resume="panelDebugResume"
                  @enter-pick="handleDebugEnterPick"
                  @cancel-pick="handleDebugCancelPick"
                  @pick-at="handleDebugPickAt"
                  @probe-step="handleProbeStep"
                  @probe-all="handleProbeAll"
                  @edit-step="panelEditStep"
                  @toggle-live-float="toggleLiveFloat"
                />
              </el-tab-pane>
              <el-tab-pane label="保存" name="save">
                <SavePanel
                  :verify-status="verifyRun.status.value"
                  :verify-started="verifyRun.started.value"
                  :failed-steps="verifyRun.failedSteps.value"
                  @goto-verify="handleGotoVerify"
                  @start-verify="handleStartVerify"
                  @saved="fetchSession"
                />
              </el-tab-pane>
            </el-tabs>
          </div>
        </aside>
        <div v-else class="panel-expand-strip">
          <el-button link size="small" class="panel-expand-btn" @click="togglePanel">展开面板</el-button>
        </div>
      </template>
      <!-- 录制中聚焦态：不可用面板不呈现（不半灰），只保留「停止录制」聚焦卡 -->
      <div v-else-if="isRecording" class="workbench-focus">
        <el-button type="danger" :loading="stopping" @click="handleStopRecord">
          <el-icon><VideoPause /></el-icon>
          停止录制
        </el-button>
        <span class="workbench-focus-hint">录制中：步骤实时回传；停止后可编辑、匹配元素、生成脚本</span>
      </div>
      <!-- 前置预备/失败聚焦态（US-RECORD-05）：保存与验证面板不渲染，仅保留中止/重试出口 -->
      <div v-else class="workbench-focus prep-focus">
        <el-button
          v-if="session?.status === 'preparing'"
          type="danger"
          :loading="stopping"
          @click="handleStopRecord"
        >
          <el-icon><VideoPause /></el-icon>
          停止预备
        </el-button>
        <el-button
          v-else
          type="warning"
          class="prep-focus-retry-btn"
          :loading="prepRetrying"
          :disabled="prepCleanupPending"
          @click="handlePrepRetry"
        >{{ prepCleanupPending ? '清理中…' : '重新发起预备' }}</el-button>
        <el-button
          v-if="prepDrift && !prepDrift.source_deleted"
          type="primary"
          :loading="prepRetrying"
          :disabled="prepCleanupPending"
          @click="handlePrepAcceptDrift"
        >使用最新前置步骤</el-button>
        <el-button :disabled="prepCleanupPending" @click="openPrepChainDialog">修改前置</el-button>
        <span class="workbench-focus-hint">
          {{ session?.status === 'preparing'
            ? `前置预备中：${prepExecutionLabel} 正在执行；完成后自动进入录制；期间步骤编辑与保存/验证不可用`
            : prepCleanupPending
              ? '前置预备失败：前置现场清理中，完成后可重新发起；失败前置不可跳过'
              : '前置预备失败：修复后重新发起；失败前置不可跳过' }}
        </span>
      </div>
    </div>

    <!-- debug 敏感值弹窗（US-VERIFY-03 BR-5：一次提交内存持有、不落库、结束即弃） -->
    <el-dialog
      v-model="secretDialogVisible"
      title="debug 敏感值"
      width="440px"
      :close-on-click-modal="false"
    >
      <p class="suggest-hint">
        检测到掩码输入步骤；填写真实值后回放将使用该值（不落库，debug 结束即弃）。
        留空启动则掩码步骤将按失败呈现。
      </p>
      <el-input
        v-model="secretValue"
        type="password"
        show-password
        placeholder="登录密码"
      />
      <template #footer>
        <el-button @click="secretDialogVisible = false">取消</el-button>
        <el-button type="primary" @click="confirmSecretAndCreate">开始 debug</el-button>
      </template>
    </el-dialog>

    <!-- 提取登录态弹窗（US-AUTH-01 备选路径：停录后重放提取） -->
    <el-dialog
      v-model="extractDialogVisible"
      title="提取登录态"
      width="480px"
      :close-on-click-modal="false"
      @close="handleExtractDialogClose"
    >
      <template v-if="extractPhase === 'form'">
        <!-- #24：未检测到登录特征时的非阻断引导（仅提示，仍可提交） -->
        <el-alert
          v-if="extractLoginHint"
          type="warning"
          :closable="false"
          show-icon
          class="extract-login-hint"
          title="未在本会话步骤中检测到登录流程，提取可能拿不到有效登录态；建议改用登录态管理页的「新建捕获」半自动方式"
        />
        <el-form label-width="90px">
          <el-form-item label="名称" required>
            <el-input v-model="extractForm.name" placeholder="如：admin" />
          </el-form-item>
          <el-form-item v-if="!session?.bound_case" label="一次性密码">
            <el-input
              v-model="extractForm.password"
              type="password"
              show-password
              placeholder="该会话无绑定用例，请提供密码（即用即弃）"
            />
          </el-form-item>
        </el-form>
        <p class="suggest-hint">
          <template v-if="session?.bound_case">
            密码来源：将使用绑定用例「{{ session.bound_case_name }}」的敏感值渲染重放。
          </template>
          <template v-else>
            系统将重放本会话的登录步骤并导出登录态；一次性密码仅随请求一次使用，不落库不回显。
          </template>
        </p>
      </template>
      <template v-else>
        <el-alert
          :type="extractStatus === 'failed' ? 'error' : (extractStatus === 'success' ? 'success' : 'info')"
          :closable="false" show-icon
        >
          <template #title>
            <template v-if="extractStatus === 'running'">重放进行中……（通常几秒到十几秒）</template>
            <template v-else-if="extractStatus === 'success'">提取成功，登录态已保存到「登录态管理」</template>
            <!-- #24：失败包装——固定引导为标题，原始错误降级为下一行小字原因行 -->
            <template v-else>
              提取需完整重放会话，中途失败 = 步骤已漂移，建议先「试跑」验证会话可用后再提取
              <div v-if="extractError" class="extract-error-reason">原因：{{ extractError }}</div>
            </template>
          </template>
        </el-alert>
      </template>
      <template #footer>
        <template v-if="extractPhase === 'form'">
          <el-button @click="extractDialogVisible = false">取消</el-button>
          <el-button type="primary" :loading="extractSubmitting" @click="handleExtractSubmit">开始提取</el-button>
        </template>
        <template v-else>
          <el-button @click="extractDialogVisible = false">关闭</el-button>
        </template>
      </template>
    </el-dialog>

    <!-- 刷新登录态弹窗（US-AUTH-02：失效登录态一键重放刷新 / 引导手工重新捕获） -->
    <el-dialog
      v-model="authRefreshDialogVisible"
      title="刷新登录态"
      width="480px"
      :close-on-click-modal="false"
      @close="handleAuthRefreshDialogClose"
    >
      <template v-if="authRefreshPhase === 'requesting'">
        <el-alert type="info" :closable="false" show-icon title="正在发起刷新请求……" />
      </template>
      <template v-else-if="authRefreshPhase === 'replay'">
        <el-alert
          :type="authRefreshStatus === 'failed' ? 'error' : (authRefreshStatus === 'success' ? 'success' : 'info')"
          :closable="false" show-icon
        >
          <template #title>
            <template v-if="authRefreshStatus === 'running'">一键重放刷新进行中……（通常几秒到十几秒）</template>
            <template v-else-if="authRefreshStatus === 'success'">登录态已刷新，重新开录即可生效</template>
            <template v-else>刷新失败：{{ authRefreshError }}</template>
          </template>
        </el-alert>
      </template>
      <template v-else-if="authRefreshPhase === 'manual'">
        <el-alert
          type="warning" :closable="false" show-icon
          title="该登录态无来源会话，请前往登录态管理重新捕获"
        />
        <p v-if="authRefreshMessage" class="suggest-hint">{{ authRefreshMessage }}</p>
      </template>
      <template v-else>
        <el-alert type="error" :closable="false" show-icon :title="authRefreshError" />
      </template>
      <template #footer>
        <el-button
          v-if="authRefreshPhase === 'failed' || (authRefreshPhase === 'replay' && authRefreshStatus === 'failed')"
          type="warning"
          @click="requestAuthRefresh"
        >
          重试
        </el-button>
        <el-button v-if="authRefreshPhase === 'manual'" type="primary" @click="goAuthProfileManage">
          前往登录态管理
        </el-button>
        <el-button
          v-if="authRefreshPhase === 'replay' && authRefreshStatus === 'success'"
          type="primary"
          :loading="rerecordStarting"
          @click="handleRerecordSession"
        >重新录制</el-button>
        <el-button @click="authRefreshDialogVisible = false">关闭</el-button>
      </template>
    </el-dialog>

    <!-- AI 生成脚本 diff 预览对话框（2.5.2） -->
    <AIScriptDiffDialog
      v-model:visible="diffDialogVisible"
      :session-id="sessionId"
      :project-id="projectId"
      :steps="stepList"
      :generated-script="aiGeneratedScript"
      :attempts="aiAttempts"
      :task-id="aiTaskId || 0"
      :session-name="session?.name || ''"
      :bound-case-id="session?.bound_case || 0"
      :bound-case-name="session?.bound_case_name || ''"
      @applied="handleScriptApplied"
    />

    <!-- PR-3：文件产物抽屉（upload=上传记录；download=下载产物，点击走 410 过期提示） -->
    <el-drawer v-model="artifactDrawerVisible" title="文件产物" size="620px">
      <div v-loading="loadingArtifacts" class="artifact-body">
        <el-alert
          class="artifact-tip"
          type="info"
          :closable="false"
          show-icon
          title="上传=会话中的文件上传记录（文件名）；下载=会话中触发的下载产物，过期清理后链接会提示已过期"
        />
        <el-table v-if="sessionArtifacts.length" :data="sessionArtifacts" size="small" stripe style="width: 100%">
          <el-table-column label="动作" width="80">
            <template #default="{ row }">
              <el-tag :type="row.action === 'upload' ? 'success' : 'primary'" size="small">
                {{ row.action === 'upload' ? '上传' : '下载' }}
              </el-tag>
            </template>
          </el-table-column>
          <el-table-column prop="name" label="文件名" min-width="180" show-overflow-tooltip />
          <el-table-column label="大小" width="90">
            <template #default="{ row }">{{ formatArtifactSize(row.size) }}</template>
          </el-table-column>
          <el-table-column label="时间" width="160">
            <template #default="{ row }">{{ formatArtifactTime(row.created_at) }}</template>
          </el-table-column>
          <el-table-column label="操作" width="90">
            <template #default="{ row }">
              <!-- 下载记录给绝对路径链接；过期清理后服务端 410 → 「产物已过期清理」 -->
              <a
                v-if="row.action === 'download' && row.ref"
                class="artifact-link"
                :href="getArtifactUrl(projectId, row.ref)"
                @click.prevent="handleArtifactDownload(row)"
              >下载</a>
              <el-tooltip v-else-if="row.skipped" :content="row.reason || '产物未留存'" placement="top">
                <span class="badge-na">未留存</span>
              </el-tooltip>
              <span v-else class="badge-na">—</span>
            </template>
          </el-table-column>
        </el-table>
        <el-empty v-else-if="!loadingArtifacts" description="本次会话暂无文件产物" :image-size="80" />
      </div>
    </el-drawer>

    <!-- 批量任务进度浮层（#60：已处理/总数+百分比；「取消」置旗标中断剩余循环，未发出的请求不再发） -->
    <div v-if="batchProgress.visible" class="batch-progress-overlay">
      <div class="batch-progress-card">
        <div class="batch-progress-title">{{ batchProgress.title }}</div>
        <el-progress
          :percentage="batchProgress.indeterminate ? 50 : batchPercent"
          :indeterminate="batchProgress.indeterminate"
          :duration="2"
          :stroke-width="10"
        />
        <div class="batch-progress-text">
          <template v-if="batchProgress.indeterminate">请求处理中，已耗时 {{ batchElapsed }}s…</template>
          <template v-else>已处理 {{ batchProgress.done }}/{{ batchProgress.total }}（{{ batchPercent }}%）</template>
        </div>
        <el-button
          size="small"
          type="danger"
          plain
          class="batch-cancel-btn"
          :disabled="batchCancelFlag"
          @click="cancelBatch"
        >
          {{ batchCancelFlag ? '正在取消…' : '取消' }}
        </el-button>
      </div>
    </div>

    <!-- H6：修改前置后重发（候选与保存面板同口径；保存即改链并重建快照后重新预备） -->
    <el-dialog
      v-model="prepChainDialogVisible"
      title="修改前置用例"
      width="520px"
      class="prep-chain-dialog"
    >
      <div class="prep-chain-hint">
        按选择顺序执行；仅可选已生成来源录制会话的用例（与创建录制同口径）。
      </div>
      <el-select
        v-model="prepChainSelected"
        multiple
        filterable
        remote
        :remote-method="searchPrepCases"
        :loading="prepChainLoading"
        placeholder="搜索并选择前置用例"
        class="prep-chain-select"
        style="width: 100%"
      >
        <el-option
          v-for="c in prepChainVisibleOptions"
          :key="c.id"
          :label="c.name"
          :value="c.id"
        />
      </el-select>
      <div v-if="prepChainPlanText" class="prep-chain-plan">
        将依次执行：{{ prepChainPlanText }}
      </div>
      <template #footer>
        <el-button @click="prepChainDialogVisible = false">取消</el-button>
        <el-button
          type="primary"
          class="prep-chain-submit-btn"
          :loading="prepChainSubmitting"
          @click="submitPrepChain"
        >保存并重新预备</el-button>
      </template>
    </el-dialog>

    <!-- #125：debug 实时画面悬浮浮窗（拖拽/缩放大窗，拾取态窗内点选；不遮挡右面板控制） -->
    <LiveFloat
      v-if="liveFloatActive && liveFloatEnabled"
      :active="liveFloatActive"
      :shot="pickShot"
      :picking="isPicking"
      @pick-at="handleDebugPickAt"
      @close="toggleLiveFloat"
    />
  </div>
</template>
<script setup>
import { computed, provide, ref } from 'vue'
import { ElMessageBox } from 'element-plus'
import { Folder, VideoPause } from '@element-plus/icons-vue'

import AIScriptDiffDialog from '@/components/AIScriptDiffDialog.vue'
import { countLoginPasswordLines } from '@/utils/stepSensitive'
import StepFlow from './StepFlow.vue'
import SavePanel from './panels/SavePanel.vue'
import VerifyPanel from './panels/VerifyPanel.vue'
import LiveFloat from './panels/LiveFloat.vue'
import { SESSION_CTX } from './composables/sessionContext'
import { useSessionPage } from './composables/useSessionPage'
import { usePanelLayout } from './composables/usePanelLayout'
import { useVerifyRun } from './composables/useVerifyRun'

// 会话页数据流：本壳创建唯一实例并 provide 给 StepFlow 与后续 panels/ 面板（零语义平移的承载机制）
const ctx = useSessionPage()
provide(SESSION_CTX, ctx)

// 壳模板用到的绑定（步骤流相关绑定由 StepFlow 自行 inject）
const {
    abandoning,
    actionText,
    aiAttempts,
    aiError,
    aiGeneratedScript,
    aiGenerating,
    aiTaskId,
    aiTaskStatus,
    artifactDrawerVisible,
    authRefreshDialogVisible,
    authRefreshError,
    authRefreshMessage,
    authRefreshPhase,
    authRefreshStatus,
    batchCancelFlag,
    batchElapsed,
    batchPercent,
    batchProgress,
    cancelBatch,
    confirmSecretAndCreate,
    debugActing,
    debugActive,
    debugSnap,
    debugStarting,
    diffDialogVisible,
    ensureScript,
    extractDialogVisible,
    extractError,
    extractForm,
    extractLoginHint,
    extractPhase,
    extractStatus,
    extractSubmitting,
    fetchSession,
    formatArtifactSize,
    formatArtifactTime,
    getArtifactUrl,
    goAuthProfileManage,
    goBack,
    goBoundCase,
    handleAIGenerate,
    handleAbandonRerecord,
    handleArtifactDownload,
    handleAuthRefreshDialogClose,
    handleDebugCancelPick,
    handleDebugEnterPick,
    handleDebugPause,
    handleDebugPickAt,
    handleDebugRerun,
    handleDebugRestart,
    handleDebugResume,
    handleDebugRun,
    handleDebugStep,
    handleDebugStop,
    handleExtractDialogClose,
    handleExtractSubmit,
    handleGotoStep,
    handlePrepAcceptDrift,
    handlePrepRetry,
    handleProbeAll,
    handleProbeStep,
    handleRerecordSession,
    handleScriptApplied,
    handleStopRecord,
    isAIMode,
    lastSuccessTask,
    loadingArtifacts,
    loadingSession,
    loadingSteps,
    openArtifactDrawer,
    openAssertDialog,
    openAuthRefreshDialog,
    openEditDialog,
    openExtractDialog,
    openPrepChainDialog,
    pickShot,
    rerecordStarting,
    prepAttemptShortId,
    prepCaseItems,
    prepChainDialogVisible,
    prepChainLoading,
    prepChainOptions,
    prepChainPlanText,
    prepChainSelected,
    prepChainSubmitting,
    prepChainVisibleOptions,
    prepCleanupPending,
    prepCompletedIds,
    prepCurrentSeq,
    prepDrift,
    prepError,
    prepErrorCategoryLabel,
    prepErrorCode,
    prepErrorMessage,
    prepEstimatedText,
    prepExecutionLabel,
    prepLocked,
    prepPageUrl,
    prepPercent,
    prepPhaseLabel,
    prepProgress,
    prepRecoveryText,
    prepRecoveryType,
    prepRetrying,
    prepTotal,
    probeMap,
    probingAll,
    probingId,
    projectId,
    requestAuthRefresh,
    scriptContent,
    searchPrepCases,
    secretDialogVisible,
    secretValue,
    session,
    sessionArtifacts,
    sessionId,
    sessionSyncFailed,
    startDebug,
    statusText,
    statusType,
    stepList,
    stopping,
    submitPrepChain,
    tipExpanded,
    tipSummary,
    viewportText,
} = ctx

// 右侧面板布局：开合 / 拖拽调宽 / 全屏 + 宽度记忆（usePanelLayout）
const { panelOpen, panelFullscreen, panelWidth, togglePanel, toggleFullscreen, startResize } = usePanelLayout()

// 录制中：右区收起为「停止录制」聚焦态（flow-spec F5 / story AC6）
const isRecording = computed(() => session.value?.status === 'recording')
const panelStyle = computed(() => (panelFullscreen.value ? {} : { width: `${panelWidth.value}px` }))

// PBI-04-FE：面板 Tab（验证默认）+ VerifyPanel 事件转接（面板 own props/events，按 id 找回行对象复用 ctx 行处理器）
const panelTab = ref('verify')
// PBI-05-FE：连续跑状态壳级共享——验证/保存两面板读同一份（保存面板软提醒/失败跳转依赖它）
// 试跑载荷（O10①/BR-6）：脚本随行（保存面板改过的源码参与试跑，试跑结论与保存脚本一致）
// 当前脚本含密码行时才取值，与保存面板共用暂存键。
const buildVerifyPayload = async () => {
  await ensureScript()
  const payload = { script: scriptContent.value }
  if (countLoginPasswordLines(payload.script)) {
    const key = `case_secret_${sessionId.value}`
    let pw = sessionStorage.getItem(key) || ''
    if (!pw) {
      try {
        const { value } = await ElMessageBox.prompt(
          '当前脚本含登录密码输入。填写的密码会暂存在本机当前标签页，并提交到平台供本次试跑使用。留空会以脚本现有内容试跑。',
          '试跑敏感值',
          { inputType: 'password', inputPlaceholder: '登录密码',
            confirmButtonText: '开始试跑', cancelButtonText: '取消' })
        pw = value || ''
      } catch (e) {
        return null  // 取消：不发起试跑
      }
      if (pw) sessionStorage.setItem(key, pw)
    }
    if (pw) payload.secrets = { 登录密码: pw }
  }
  return payload
}
const verifyRun = useVerifyRun({ sessionId, getPayload: buildVerifyPayload })
verifyRun.restore()  // 状态签持久口径：重进恢复本会话最近一次试跑结论
// 拾取中冻结（E1 补全）：顶部工具栏与面板资产菜单随行禁用
const isPicking = computed(() => debugSnap.value?.status === 'picking')
// #125：实时画面悬浮浮窗（偏好记忆；debug 结束自动隐藏，关闭回内嵌小图）
const LIVE_FLOAT_PREF = 'ui-auto.liveFloatEnabled'
const liveFloatEnabled = ref(false)
try {
  liveFloatEnabled.value = localStorage.getItem(LIVE_FLOAT_PREF) === '1'
} catch (e) {
  liveFloatEnabled.value = false
}
const liveFloatActive = computed(() => debugActive.value
  && !['ended', 'recycled'].includes(debugSnap.value?.status))
const toggleLiveFloat = () => {
  liveFloatEnabled.value = !liveFloatEnabled.value
  try {
    localStorage.setItem(LIVE_FLOAT_PREF, liveFloatEnabled.value ? '1' : '0')
  } catch (e) {
    // 隐私模式仅内存生效
  }
}
const panelDebugRerun = (stepId) => {
  const row = stepList.value.find((s) => s.id === stepId)
  if (row) handleDebugRerun(row)
}
const panelDebugResume = (stepId) => {
  const row = stepList.value.find((s) => s.id === stepId)
  if (row) handleDebugResume(row)
}
const panelEditStep = (row) => {
  handleGotoStep(row)
  openEditDialog(row)
}
// 保存面板跨 Tab：看失败=切验证 Tab + 定位失败步；去试跑/重跑=切 Tab 并发起连续跑
const handleGotoVerify = (seq) => {
  panelTab.value = 'verify'
  const step = stepList.value.find((s) => s.seq === seq)
  if (step) handleGotoStep(step)
}
const handleStartVerify = () => {
  panelTab.value = 'verify'
  verifyRun.start()
}
</script>
<style scoped>
.record-session-view { padding: 0; }
.session-card { margin-bottom: 16px; }
/* US-RECORD-05：前置预备横幅（进度/预计耗时/失败卡片） */
.prep-card { margin-bottom: 16px; }
.prep-head { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }
.prep-current { font-size: 13px; color: var(--ui-text); }
.prep-estimate { font-size: 12px; color: var(--ui-muted); }
.prep-stop-btn { margin-left: auto; }
.prep-progress { margin-top: 10px; }
.prep-dots { display: flex; flex-wrap: wrap; gap: 8px; margin-top: 10px; }
.prep-dot {
  font-size: 12px; color: var(--ui-muted);
  background: var(--ui-subtle); border-radius: 10px; padding: 2px 10px;
}
.prep-dot.is-done { color: var(--ui-success); background: var(--ui-success-bg); }
.prep-dot.is-current { color: var(--ui-warning); background: var(--ui-warning-bg); font-weight: 600; }
.prep-url { font-size: 12px; color: var(--ui-muted); margin-top: 8px; word-break: break-all; }
/* WP5：attempt 执行位置/阶段/恢复与清理状态（只透出后端白名单字段） */
.prep-attempt-line {
  display: flex; align-items: center; gap: 10px; flex-wrap: wrap;
  margin-top: 8px; font-size: 12px; color: var(--ui-muted);
}
.prep-execution { color: var(--ui-text); }
.prep-attempt-id { font-family: Consolas, Monaco, Menlo, monospace; color: var(--ui-muted); }
.prep-attempt-phase { color: var(--ui-muted); }
.prep-recovery-tag { font-size: 12px; }
.prep-conn-hint { margin-top: 6px; font-size: 12px; color: var(--ui-warning); }
.prep-fail-body { margin-top: 10px; display: flex; flex-direction: column; gap: 6px; }
.prep-fail-line { font-size: 13px; color: var(--ui-text); }
.prep-fail-classification { font-size: 12px; color: var(--ui-muted); }
.prep-error-code { font-family: Consolas, Monaco, Menlo, monospace; color: var(--ui-muted); }
.prep-fail-reason { font-size: 12px; color: var(--ui-danger); word-break: break-all; }
.prep-fail-shot { max-height: 200px; border: 1px solid var(--ui-line); border-radius: 4px; }
.prep-fail-actions { margin-top: 4px; }
.prep-focus-retry-btn { margin-left: 0; }
.toolbar-card { margin-bottom: 16px; }
/* #63：会话信息 chips 行（一行横排，柔底小圆角徽章） */
.session-chips { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.session-chip {
  display: inline-flex; align-items: center; gap: 4px;
  font-size: 13px; color: var(--ui-text);
  background: var(--ui-subtle); border-radius: 12px; padding: 4px 12px;
}
.session-chip label { color: var(--ui-muted); font-weight: 400; }
.session-chip-value { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; max-width: 320px; }
.session-actions { margin-left: auto; }
/* #63：工具栏——flex 布局；次要操作直出（PBI-05 后「更多」下拉消亡） */
.toolbar-row { display: flex; align-items: flex-start; gap: 16px; flex-wrap: wrap; }
.toolbar-actions { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; justify-content: flex-end; margin-left: auto; }
.toolbar-actions .el-button { margin-left: 0; }
.toolbar-secondary { display: inline-flex; align-items: center; gap: 8px; }
.toolbar-secondary .el-button { margin-left: 0; }
/* #63：提示条默认收起为一行摘要（点击「展开」还原完整 alert） */
.tip-collapse { flex: 1; min-width: 260px; }
.tip-summary-row {
  display: flex; align-items: center; gap: 8px;
  font-size: 13px; padding: 6px 12px; border-radius: 4px;
}
.tip-summary-row.tip-warning { background: var(--ui-warning-bg); color: var(--ui-warning); }
.tip-summary-row.tip-info { background: var(--ui-subtle); color: var(--ui-muted); }
.tip-summary { flex: 1; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.tip-collapse .el-alert { margin-top: 8px; }
/* US-SESSION-01 PBI-03-FE：工作台主区——左步骤流自适应 + 右面板固定宽（拖拽调宽、宽度记忆） */
.workbench-main {
  display: flex;
  align-items: stretch;
  gap: 12px;
  height: max(480px, calc(100vh - 320px));
}
.workbench-left { flex: 1; min-width: 0; display: flex; }
.workbench-left :deep(.step-flow) { flex: 1; display: flex; flex-direction: column; min-width: 0; min-height: 0; }
.workbench-left :deep(.list-card) { flex: 1; min-height: 0; display: flex; flex-direction: column; }
.workbench-left :deep(.list-card > .el-card__body) { flex: 1; min-height: 0; overflow: auto; }
.workbench-panel {
  flex-shrink: 0;
  display: flex;
  flex-direction: column;
  min-width: 240px;
  min-height: 0;
  max-width: 720px;
  background: var(--ui-surface);
  border: 1px solid var(--ui-line);
  border-radius: 8px;
  padding: 12px 16px;
}
.workbench-main.is-fullscreen .workbench-left { display: none; }
.workbench-main.is-fullscreen .workbench-panel { flex: 1; width: auto !important; max-width: none; }
.workbench-divider {
  flex-shrink: 0;
  width: 6px;
  cursor: col-resize;
  align-self: stretch;
  border-radius: 3px;
}
.workbench-divider:hover { background: var(--ui-line); }
.panel-header { display: flex; align-items: center; justify-content: space-between; margin-bottom: 8px; flex-shrink: 0; }
.panel-title { font-size: 13px; font-weight: 600; color: var(--ui-text); }
.panel-actions .el-button { margin-left: 0; }
.panel-body { flex: 1; min-height: 0; overflow-y: auto; }
.panel-body .el-button { margin-left: 0; }
/* PBI-04-FE：面板 Tab（验证/保存）紧凑化 */
.panel-tabs :deep(.el-tabs__header) { margin-bottom: 8px; }
.panel-tabs :deep(.el-tabs__item) { font-size: 13px; height: 32px; }
.asset-menu { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; margin-bottom: 12px; }
.panel-group-title { width: 100%; font-size: 12px; color: var(--ui-muted); }
.panel-expand-strip {
  flex-shrink: 0;
  display: flex;
  align-items: center;
  justify-content: center;
  width: 36px;
  background: var(--surface, #fff);
  border: 1px solid var(--border, #e4e7ed);
  border-radius: 8px;
}
.panel-expand-btn { writing-mode: vertical-rl; letter-spacing: 2px; }
/* 录制中「停止录制」聚焦卡 */
.workbench-focus {
  flex-shrink: 0;
  width: 280px;
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: 8px;
  background: var(--ui-surface);
  border: 1px solid var(--ui-line);
  border-radius: 8px;
  padding: 16px;
}
.workbench-focus-hint { font-size: 12px; color: var(--ui-muted); }
/* #60：批量任务进度浮层 */
.batch-progress-overlay {
  position: fixed; inset: 0; z-index: 3000;
  background: rgba(0, 0, 0, 0.25);
  display: flex; align-items: center; justify-content: center;
}
.batch-progress-card {
  width: 360px; background: var(--ui-surface); border-radius: 8px;
  box-shadow: 0 8px 24px rgba(0, 0, 0, 0.12);
  padding: 20px 24px;
}
.batch-progress-title { font-size: 14px; font-weight: 600; color: var(--ui-text); margin-bottom: 12px; }
.batch-progress-text { margin-top: 8px; font-size: 12px; color: var(--ui-muted); }
.batch-cancel-btn { margin-top: 12px; }
.bound-case-link { margin-left: 8px; font-size: 12px; }

/* ══ 深色覆盖（html.dark，方案 B：仅追加覆盖段，浅色零改动；颜色一律走 glass token） ══ */
html.dark .session-chip {
  color: var(--fg);
  background: var(--surface);
}

html.dark .session-chip label {
  color: var(--muted);
}

/* US-RECORD-05：前置预备横幅深色覆盖 */
html.dark .prep-current,
html.dark .prep-fail-line {
  color: var(--fg);
}

html.dark .prep-estimate,
html.dark .prep-url,
html.dark .prep-attempt-id,
html.dark .prep-attempt-phase,
html.dark .prep-error-code {
  color: var(--muted);
}

html.dark .prep-attempt-line,
html.dark .prep-fail-classification {
  color: var(--fg-2);
}

html.dark .prep-execution {
  color: var(--fg);
}

html.dark .prep-conn-hint {
  color: var(--warn);
}

html.dark .prep-dot {
  background: var(--surface);
  color: var(--muted);
}

html.dark .prep-dot.is-done {
  background: color-mix(in srgb, var(--success) 14%, transparent);
  color: var(--success);
}

html.dark .prep-dot.is-current {
  background: color-mix(in srgb, var(--warn) 14%, transparent);
  color: var(--warn);
}

html.dark .prep-fail-shot {
  border-color: var(--border);
}

/* 提示条摘要：浅黄/浅灰底 → 状态色浅底变体 / 深色面 */
html.dark .tip-summary-row.tip-warning {
  background: color-mix(in srgb, var(--warn) 12%, transparent);
  color: var(--warn);
}

html.dark .tip-summary-row.tip-info {
  background: var(--surface);
  color: var(--fg-2);
}

/* 工作台面板/聚焦卡/分隔条：白卡 → 深色面 */
html.dark .workbench-panel,
html.dark .workbench-focus {
  background: var(--surface);
  border-color: var(--border);
}

html.dark .panel-title {
  color: var(--fg);
}

html.dark .panel-group-title,
html.dark .workbench-focus-hint {
  color: var(--muted);
}

html.dark .workbench-divider:hover {
  background: var(--border);
}

/* 批量任务进度浮层：遮罩走 EP token，白卡 → 深色面 */
html.dark .batch-progress-overlay {
  background: var(--el-overlay-color);
}

html.dark .batch-progress-card {
  background: var(--surface);
  border: 1px solid var(--border);
  box-shadow: 0 8px 24px rgba(0, 0, 0, 0.5);
}

html.dark .batch-progress-title {
  color: var(--fg);
}

html.dark .batch-progress-text {
  color: var(--muted);
}
</style>

<!-- #24：提取弹窗登录特征引导 + 失败原因行（el-dialog teleport 到 body，需非 scoped） -->
<style>
.extract-login-hint { margin-bottom: 12px; }
.extract-error-reason { margin-top: 6px; font-size: 12px; color: var(--ui-muted); line-height: 1.4; }
/* PR-3：文件产物抽屉（el-drawer teleport 到 body，需非 scoped） */
.artifact-body { min-height: 200px; }
.artifact-tip { margin-bottom: 12px; }
.artifact-link { color: var(--ui-primary); text-decoration: none; }
.artifact-link:hover { text-decoration: underline; }

html.dark .extract-error-reason { color: var(--muted); }
</style>
