<template>
  <!-- US-SESSION-01 PBI-03-FE：步骤流容器（自 RecordSessionView 零语义平移）——
       ELEM-04 三态编辑器 / 表格卡片双视图 / 断言与入库等行级操作 原样挂载；
       录制链路（实时流入、角标轮询、WS 推送、拖拽排序）行为不变。
       PBI-05-FE：源码对照分屏已消亡，脚本源码区迁往保存面板折叠区；
       源码区打开时步骤行只读选中联动（select-only），点击仍挂 source-selected-row。 -->
  <div class="step-flow">
    <!-- debug 控制条（US-VERIFY-03：单步前进/连续/暂停/从头重跑/结束） -->
    <el-card v-if="debugActive" class="debug-panel">
      <div class="debug-bar">
        <el-tag type="danger" size="small">DEBUG</el-tag>
        <span class="debug-info">
          当前页：{{ debugSnap?.page_url || '-' }}
          <template v-if="stepList.length">　|　{{ debugProgressText }}</template>
          <template v-if="debugSnap?.running_continuous">（连续执行中…）</template>
          <template v-else-if="debugSnap?.status === 'ended'">（已结束）</template>
        </span>
        <span class="debug-actions">
          <el-button size="small" type="primary" :loading="debugActing"
                     :disabled="debugSnap?.running_continuous || debugSnap?.status !== 'ready'"
                     @click="handleDebugStep">单步前进</el-button>
          <el-button size="small" type="success"
                     :disabled="debugSnap?.running_continuous || debugSnap?.status !== 'ready'"
                     @click="handleDebugRun">连续执行</el-button>
          <el-button size="small" :disabled="!debugSnap?.running_continuous"
                     @click="handleDebugPause">暂停</el-button>
          <el-button size="small" type="warning" :disabled="debugSnap?.status !== 'ready'"
                     @click="handleDebugRestart">从头重跑</el-button>
          <el-button size="small" type="danger" @click="handleDebugStop">结束 debug</el-button>
        </span>
      </div>
    </el-card>

    <!-- 步骤列表 -->
    <el-card class="list-card">
      <!-- US-VIEW-01：表格/卡片双视图切换（卡片=只读理解视图，写操作全部留在表格） -->
      <div class="list-card-toolbar">
        <el-radio-group v-model="viewMode" size="small" class="view-mode-switch">
          <el-radio-button value="table">表格</el-radio-button>
          <el-radio-button value="card">卡片</el-radio-button>
        </el-radio-group>
      </div>
      <el-table
        v-if="viewMode === 'table'"
        :data="displayedSteps"
        v-loading="loadingSteps"
        stripe
        style="width: 100%"
        :row-key="(row) => row.id"
        :row-class-name="debugRowClass"
        @row-click="handleStepRowClick"
      >
        <el-table-column width="46" align="center" label="">
          <template #default>
            <el-icon class="drag-handle" :class="{ 'picking-frozen': picking || prepLocked }"><Rank /></el-icon>
          </template>
        </el-table-column>
        <el-table-column label="序号" width="90" align="center">
          <template #default="{ row }">
            <span class="seq-cell">
              <span v-if="isDebugCursorRow(row)" class="debug-cursor-dot" title="当前执行步"></span>
              {{ row.seq }}
              <el-icon v-if="debugRowState(row)?.ok" class="debug-ok-icon" title="成功"><CircleCheckFilled /></el-icon>
              <el-popover
                v-else-if="debugRowState(row) && !debugRowState(row).ok"
                placement="left" :width="480" trigger="click"
              >
                <template #reference>
                  <!-- #66：popover 点击触发源补键盘可达（Enter 等效点击开合） -->
                  <el-icon
                    class="debug-fail-icon"
                    style="cursor: pointer"
                    title="失败（点击看详情）"
                    tabindex="0"
                    @keydown.enter="$event.currentTarget.click()"
                  ><CircleCloseFilled /></el-icon>
                </template>
                <div>
                  <p class="debug-err-text">{{ debugRowState(row).error }}</p>
                  <img
                    v-if="debugRowState(row).screenshot"
                    :src="debugRowState(row).screenshot"
                    class="debug-shot"
                    alt="失败截图"
                  />
                </div>
              </el-popover>
              <el-tag v-if="debugRowState(row)?.stale" size="small" type="info" class="debug-stale-tag">
                已修改未重跑
              </el-tag>
            </span>
          </template>
        </el-table-column>
        <el-table-column label="动作" width="150">
          <template #default="{ row }">
            <el-tag :type="actionType(row.action)" size="small">{{ actionText(row.action) }}</el-tag>
            <!-- #114：步骤业务段标签（数据表「跳过.<标签>」控制列） -->
            <el-tag v-if="row.label" type="warning" size="small" class="step-label-tag">
              {{ row.label }}
            </el-tag>
            <!-- US-RECORD-01：多 tab 步骤标识（tab_1 主 tab 不显示） -->
            <el-tag
              v-if="row.extra && row.extra.tab_id && row.extra.tab_id !== 'tab_1'"
              type="info"
              size="small"
              class="tab-tag"
            >
              {{ row.extra.tab_id }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column label="定位方式" width="110">
          <template #default="{ row }">
            <!-- 容器识别标识（US-SELECTOR-01）：兜底回退优先于文本定位展示 -->
            <el-tag v-if="row.extra && row.extra.fallback === 'xpath'" type="warning" size="small">
              xpath 兜底
            </el-tag>
            <el-tag v-else-if="row.extra && row.extra.fallback === 'page-text'" type="warning" size="small">
              全页面文本
            </el-tag>
            <el-tag v-else-if="row.method === 'text'" type="success" size="small">文本定位</el-tag>
            <span v-else>{{ row.method }}</span>
          </template>
        </el-table-column>
        <el-table-column label="定位值" min-width="200">
          <template #default="{ row }">
            <span class="value-cell">
              <!-- US-SELECTOR-03 BR-8：frame 内步骤标识（tooltip 展示 frame 链） -->
              <el-tooltip
                v-if="row.extra && row.extra.frame_chain && row.extra.frame_chain.length"
                :content="(row.extra.frame_chain || []).join(' → ')"
                placement="top"
              >
                <el-tag type="info" size="small" class="frame-tag">iframe 内</el-tag>
              </el-tooltip>
              <span class="value-text" :title="row.value">{{ row.value }}</span>
            </span>
          </template>
        </el-table-column>
        <el-table-column label="输入值" min-width="160">
          <template #default="{ row }">
            <span class="input-value-cell">
              <span class="value-text" :title="displayStepInputValue(row)">{{ displayStepInputValue(row) }}</span>
              <!-- US-REUSE-02：已标记行的标记 chip（参数标记 / 变量提取） -->
              <el-tag v-if="row.extra && row.extra.param_name" type="warning" size="small" class="mark-chip">
                参数:{{ row.extra.param_name }}
              </el-tag>
              <el-tag v-if="row.extra && row.extra.extract_var" type="success" size="small" class="mark-chip">
                变量:{{ row.extra.extract_var }}
              </el-tag>
              <!-- US-FAULT-01：步骤级容错 chip（extra.fault 三元组摘要，只展示已配置的键） -->
              <el-tag v-if="row.extra && row.extra.fault" type="danger" size="small" class="mark-chip">
                容错:{{ faultChipText(row.extra.fault) }}
              </el-tag>
            </span>
          </template>
        </el-table-column>
        <el-table-column label="元素匹配" width="190">
          <template #default="{ row }">
            <!-- 精确匹配（绿：element FK 已关联，轮询不覆盖 BR-6） -->
            <el-tag v-if="badgeOf(row) === 'linked'" type="success" size="small">
              <el-icon><Link /></el-icon>
              {{ row.element_name || row.element }}
            </el-tag>
            <!-- 待定（录制中：匹配结果仅作参考，停录后固化 BR-4） -->
            <el-tag v-else-if="badgeOf(row) === 'pending'" type="info" size="small" effect="plain">
              待定
            </el-tag>
            <!-- 有相似建议（黄，点击展开候选） -->
            <el-popover
              v-else-if="badgeOf(row) === 'suggested'"
              placement="left"
              :width="360"
              trigger="click"
            >
              <template #reference>
                <!-- #66：建议 chip 为 popover 点击触发源，补 tabindex+Enter 键盘可达 -->
                <el-tag
                  type="warning"
                  size="small"
                  style="cursor: pointer"
                  tabindex="0"
                  @keydown.enter="$event.currentTarget.click()"
                >
                  <el-icon><MagicStick /></el-icon>
                  有 {{ suggestionsMap[row.id].length }} 个建议
                </el-tag>
              </template>
              <div>
                <p class="suggest-hint">点击候选可关联为该元素：</p>
                <!-- #66：建议项 div 按钮化（tabindex+Enter），鼠标点击行为不变 -->
                <div
                  v-for="sug in suggestionsMap[row.id]"
                  :key="sug.element_id"
                  class="suggest-item"
                  tabindex="0"
                  @click="handleApplySuggestion(row, sug)"
                  @keydown.enter="handleApplySuggestion(row, sug)"
                >
                  <div class="suggest-item-head">
                    <strong>{{ sug.element_name }}</strong>
                    <el-tag size="small" type="info">{{ (sug.similarity * 100).toFixed(0) }}%</el-tag>
                  </div>
                  <div class="suggest-item-loc">
                    {{ sug.method }}: {{ sug.value }}
                  </div>
                </div>
              </div>
            </el-popover>
            <!-- 未匹配（灰） -->
            <el-tag v-else-if="badgeOf(row) === 'none'" type="info" size="small">未匹配</el-tag>
            <!-- 无元素定位语义的动作不挂角标（BR-9） -->
            <span v-else class="badge-na">—</span>
          </template>
        </el-table-column>
        <!-- 定位体检（US-VERIFY-02：逐步试定位 + 三态染色；结论瞬态不落库） -->
        <el-table-column label="定位体检" width="210">
          <template #default="{ row }">
            <template v-if="isMatchableAction(row.action)">
              <el-button
                type="primary"
                link
                :loading="probingId === row.id"
                :disabled="probingAll || prepLocked"
                @click="handleProbeStep(row)"
              >试定位</el-button>
              <template v-if="probeMap[row.id]">
                <el-tag
                  v-if="probeMap[row.id].hit_count === 1"
                  type="success" size="small" :title="`校验于 ${probeMap[row.id].page_url || '-'}`"
                >唯一命中</el-tag>
                <el-tag
                  v-else-if="probeMap[row.id].hit_count === 0"
                  type="danger" size="small" :title="`校验于 ${probeMap[row.id].page_url || '-'}`"
                >定位失效</el-tag>
                <el-tag
                  v-else
                  type="warning" size="small" :title="`校验于 ${probeMap[row.id].page_url || '-'}`"
                >命中 {{ probeMap[row.id].hit_count }} 个（取第 {{ (probeMap[row.id].elem_index ?? 0) + 1 }} 个）</el-tag>
                <!-- US-VIEW-03：命中详情抽屉入口（detail 为 null 也可点，打开后显示失效提示） -->
                <el-button
                  v-if="probeMap[row.id].hit_count >= 1"
                  class="hit-detail-link"
                  type="primary"
                  link
                  size="small"
                  @click="openHitDetail(row)"
                >详情</el-button>
              </template>
            </template>
            <span v-else class="probe-na">—</span>
          </template>
        </el-table-column>
        <el-table-column label="操作" width="380" fixed="right">
          <template #default="{ row }">
            <!-- #76：步骤详情（简洁视图 + 技术细节折叠） -->
            <el-tooltip content="步骤详情" placement="top">
              <el-button
                link
                type="info"
                class="step-detail-btn"
                @click="openStepDetail(row)"
              >
                <el-icon><View /></el-icon>
              </el-button>
            </el-tooltip>
            <!-- #71：入库=把该步骤的定位保存进元素库，后续用例直接复用 -->
            <el-tooltip
              v-if="!row.element && row.method && row.value"
              content="入库=把该步骤的定位保存进元素库，后续用例直接复用"
              placement="top"
            >
              <el-button
                type="success"
                link
                :disabled="picking || prepLocked"
                @click="openSaveAsElementDialog(row)"
              >入库</el-button>
            </el-tooltip>
            <!-- US-REPAIR-02：停录后可对带定位语义的步骤点选式重新拾取（录制中/前置预备中不显示） -->
            <el-button
              v-if="session?.status !== 'recording' && !prepLocked && isMatchableAction(row.action)"
              type="warning"
              link
              :disabled="picking"
              @click="openRepick(row)"
            >重新拾取</el-button>
            <!-- US-REUSE-02：input 步参数标记（写入 extra.param_name），已标记再点取消 -->
            <el-button
              v-if="row.action === 'input'"
              type="primary"
              link
              :disabled="picking || prepLocked"
              @click="row.extra && row.extra.param_name ? handleUnmarkParam(row) : openParamMarkDialog(row)"
            >{{ row.extra && row.extra.param_name ? '取消参数' : '标记为参数' }}</el-button>
            <!-- US-REUSE-02：变量提取标记（写入 extra.extract_var），已标记再点取消。
                 入口仅 assert_text/assert_visible 纯读取步（验收修订）；存量已标记的非白名单
                 动作保留「取消提取」出口，避免标记卡死无法移除 -->
            <el-button
              v-if="(row.extra && row.extra.extract_var) || isExtractableAction(row.action)"
              type="success"
              link
              :disabled="picking || prepLocked"
              @click="row.extra && row.extra.extract_var ? handleUnmarkExtract(row) : openExtractVarDialog(row)"
            >{{ row.extra && row.extra.extract_var ? '取消提取' : '提取为变量' }}</el-button>
            <el-button type="primary" link :disabled="picking || prepLocked" @click="openEditDialog(row)">编辑</el-button>
            <el-button type="danger" link :disabled="picking || prepLocked" @click="handleDelete(row)">删除</el-button>
            <!-- debug 失败步当场处置（US-VERIFY-03 BR-3/BR-9：改完重跑该步/从该步继续） -->
            <template v-if="debugActive && debugRowState(row) && !debugRowState(row).ok">
              <el-button type="warning" link :disabled="debugActing || picking"
                         @click="handleDebugRerun(row)">重跑该步</el-button>
              <el-button type="warning" link :disabled="debugActing || picking"
                         @click="handleDebugResume(row)">从该步继续</el-button>
            </template>
            <el-button
              type="primary"
              link
              class="assert-row-btn"
              :disabled="session?.status === 'recording' || prepLocked || picking"
              :aria-label="`在第 ${row.seq} 步之后添加断言`"
              :title="`在第 ${row.seq} 步之后添加断言`"
              @click="openAssertDialog(row)"
            >+</el-button>
          </template>
        </el-table-column>
      </el-table>
      <!-- US-VIEW-01：卡片视图（只读理解视图；「去处理」切回表格定位行） -->
      <StepCardFlow
        v-else
        :steps="stepList"
        :badge-of="badgeOf"
        :probe-map="probeMap"
        :debug-row-state="debugRowState"
        :debug-cursor-id="debugCursorId"
        :suggestion-count-of="suggestionCountOf"
        :selected-step-id="selectedStepId"
        :select-only="sourceOpen"
        @goto-step="handleGotoStep"
        @show-detail="openHitDetail"
        @select-step="handleCardSelectStep"
      />
      <!-- #65：懒渲染兜底（>120 步启用）——初始 80 行，点击表尾条每次追加 40 行；
           置于 StepCardFlow 之后以免打断 el-table 的 v-if/v-else 链（lazyHasMore 自带 table 视图条件） -->
      <!-- #66：加载条为 div 按钮，补 tabindex+Enter 键盘可达 -->
      <div
        v-if="lazyHasMore"
        class="lazy-load-bar"
        tabindex="0"
        @click="loadMoreSteps"
        @keydown.enter="loadMoreSteps"
      >加载更多（已显 {{ displayedSteps.length }}/{{ stepList.length }}）</div>

      <el-empty
        v-if="viewMode === 'table' && !loadingSteps && stepList.length === 0"
        :description="emptyDescription"
      />
    </el-card>

    <!-- 步骤详情（#76：默认简洁视图只列动作/定位/输入值/元素名；
         frame 链/tab_id/extra/locators 候选等技术字段收进「技术细节」折叠区，默认收起） -->
    <el-dialog
      v-model="stepDetailVisible"
      title="步骤详情"
      width="560px"
      class="step-detail-dialog"
    >
      <div v-if="stepDetailRow" class="step-detail">
        <div class="step-detail-row">
          <label>动作</label>
          <span>{{ actionText(stepDetailRow.action) }}（{{ stepDetailRow.action }}）</span>
        </div>
        <div class="step-detail-row">
          <label>定位方式</label>
          <span>{{ stepDetailRow.method || '-' }}</span>
        </div>
        <div class="step-detail-row">
          <label>定位值</label>
          <span class="step-detail-mono">{{ stepDetailRow.value || '-' }}</span>
        </div>
        <div class="step-detail-row">
          <label>输入值</label>
          <span>{{ displayStepInputValue(stepDetailRow) || '-' }}</span>
        </div>
        <div class="step-detail-row">
          <label>元素名</label>
          <span>{{ stepDetailRow.element_name || '-' }}</span>
        </div>
        <el-collapse v-model="stepDetailTechOpen" class="tech-detail-collapse">
          <el-collapse-item title="技术细节" name="tech">
            <div class="step-detail-row">
              <label>tab_id</label>
              <span class="step-detail-mono">{{ stepDetailRow.extra?.tab_id || '-' }}</span>
            </div>
            <div class="step-detail-row">
              <label>frame 链</label>
              <span class="step-detail-mono">{{ (stepDetailRow.extra?.frame_chain || []).join(' → ') || '-' }}</span>
            </div>
            <div class="step-detail-row">
              <label>locators 候选</label>
              <div class="step-detail-locator-list">
                <template v-if="(stepDetailRow.locators || []).length">
                  <div v-for="(loc, i) in stepDetailRow.locators" :key="i" class="step-detail-locator-item step-detail-mono">
                    {{ loc.method }}={{ loc.value }}
                  </div>
                </template>
                <span v-else>-</span>
              </div>
            </div>
            <div class="step-detail-row">
              <label>extra</label>
              <span class="step-detail-mono">{{ stepDetailExtraSummary }}</span>
            </div>
          </el-collapse-item>
        </el-collapse>
      </div>
    </el-dialog>

    <!-- 编辑步骤对话框 -->
    <el-dialog
      v-model="editDialogVisible"
      title="编辑步骤"
      width="600px"
      :close-on-click-modal="false"
    >
      <el-form ref="editFormRef" :model="editForm" :rules="editRules" label-width="100px">
        <!-- US-ELEM-04 V1：动作中文下拉（label 中文展示 / value 英文存储红线；选项与后端
             RecordStep.ACTION_CHOICES 对齐，系统动作与 Playwright 别名不收录） -->
        <el-form-item label="动作">
          <el-select v-model="editForm.action" class="edit-action-select" style="width: 100%">
            <el-option
              v-for="opt in STEP_ACTION_OPTIONS"
              :key="opt.value"
              :label="opt.label"
              :value="opt.value"
            />
          </el-select>
        </el-form-item>
        <el-form-item label="业务段标签">
          <el-input v-model="editForm.label" placeholder="如：编辑段/删除段；数据表列「跳过.编辑段=true」可整段跳过" />
        </el-form-item>
        <!-- US-ELEM-04 V1 定位区三态：绑定态（元素名+换绑+重新点选）/ 未绑定（人话描述+
             绑定到元素库+歧义列表）；无定位语义动作（open/wait 等）不显示此区 -->
        <el-form-item v-if="isMatchableAction(editForm.action)" label="元素定位">
          <div class="locator-state">
            <template v-if="editForm.element">
              <el-tag type="success" size="small" class="locator-bound-tag">
                <el-icon><Link /></el-icon>
                {{ editForm.elementName }}
              </el-tag>
              <el-button link type="primary" size="small" class="rebind-btn" @click="openRebindDialog">换绑</el-button>
              <el-button
                v-if="session?.status !== 'recording'"
                link type="warning" size="small"
                @click="openRepick(editRow)"
              >📍 重新点选</el-button>
            </template>
            <template v-else>
              <span class="locator-desc" :title="`${editForm.method} ${editForm.value}`.trim()">{{ editForm.locatorDesc }}</span>
              <el-button
                link type="primary" size="small"
                class="bind-element-btn"
                :loading="bindMatching"
                @click="handleBindElement"
              >绑定到元素库</el-button>
              <el-button
                v-if="session?.status !== 'recording'"
                link type="warning" size="small"
                @click="openRepick(editRow)"
              >📍 重新点选</el-button>
            </template>
          </div>
          <!-- 歧义/建议列表：绑定尝试多命中或零命中转相似建议时展开（disabled 置灰「已停用」不可选，E3） -->
          <div v-if="bindCandidates.length" class="bind-candidates">
            <p class="suggest-hint">{{ bindCandidatesHint }}</p>
            <div
              v-for="cand in bindCandidates"
              :key="cand.id"
              class="suggest-item"
              :class="{ 'is-disabled': cand.disabled }"
              :tabindex="cand.disabled ? undefined : 0"
              @click="handlePickCandidate(cand)"
              @keydown.enter="handlePickCandidate(cand)"
            >
              <div class="suggest-item-head">
                <strong>{{ cand.name }}</strong>
                <el-tag v-if="cand.disabled" size="small" type="info">已停用</el-tag>
                <el-tag v-else-if="cand.similarity != null" size="small" type="info">{{ (cand.similarity * 100).toFixed(0) }}%</el-tag>
              </div>
              <div class="suggest-item-loc">{{ cand.method }}: {{ cand.value }}</div>
            </div>
          </div>
        </el-form-item>
        <!-- 无定位语义动作：定位方式/定位值保持平铺（open 的 URL、wait/sleep 的秒数即主内容） -->
        <template v-if="!isMatchableAction(editForm.action)">
          <el-form-item label="定位方式" prop="method">
            <el-select v-model="editForm.method" placeholder="选择定位方式" style="width: 100%">
              <el-option label="css selector" value="css selector" />
              <el-option label="xpath" value="xpath" />
              <el-option label="id" value="id" />
              <el-option label="name" value="name" />
              <el-option label="placeholder（输入框提示）" value="placeholder" />
              <el-option label="label（表单标签）" value="label" />
              <el-option label="class name" value="class name" />
              <el-option label="tag name" value="tag name" />
              <el-option label="text（文本定位）" value="text" />
            </el-select>
          </el-form-item>
          <el-form-item label="定位值" prop="value">
            <el-input v-model="editForm.value" placeholder="如：#login-btn 或 //button[@id='x']" />
          </el-form-item>
        </template>
        <!-- US-ELEM-04 V3 高级展开（默认折叠）：技术定位值透出——懂的人调试不断路；
             #51 已关联改定位二选一随之移入（仅与定位编辑相关） -->
        <el-collapse v-if="isMatchableAction(editForm.action)" v-model="editAdvanced" class="edit-advanced">
          <el-collapse-item title="高级（技术定位值）" name="tech">
            <el-form-item label="定位方式" prop="method">
              <el-select v-model="editForm.method" placeholder="选择定位方式" style="width: 100%">
                <el-option label="css selector" value="css selector" />
                <el-option label="xpath" value="xpath" />
                <el-option label="id" value="id" />
                <el-option label="name" value="name" />
              <el-option label="placeholder（输入框提示）" value="placeholder" />
              <el-option label="label（表单标签）" value="label" />
                <el-option label="class name" value="class name" />
                <el-option label="tag name" value="tag name" />
                <el-option label="text（文本定位）" value="text" />
              </el-select>
            </el-form-item>
            <el-form-item label="定位值" prop="value">
              <el-input v-model="editForm.value" placeholder="如：#login-btn 或 //button[@id='x']" />
            </el-form-item>
            <!-- #51：已关联元素库的步骤改定位需显式二选一（缺省后端 400，不再静默丢弃） -->
            <el-form-item v-if="editForm.element" label="元素库关联">
              <el-alert type="warning" :closable="false" show-icon class="sync-element-alert">
                <template #title>该步已关联元素库「{{ editForm.elementName }}」，修改定位请选择生效范围</template>
              </el-alert>
              <el-radio-group v-model="editForm.syncScope" class="sync-element-radios">
                <el-radio value="step">仅改本步（保存后解除与元素库的关联）</el-radio>
                <el-radio value="library">同步改库（更新元素库中该元素的定位）</el-radio>
              </el-radio-group>
            </el-form-item>
            <el-form-item v-if="editForm.locators && editForm.locators.length" label="候选链">
              <div class="locators-raw">{{ formatLocators(editForm.locators) }}</div>
            </el-form-item>
            <!-- frame 链只读透出（US-ELEM-04 审查修复：高级展开补齐 method/value/locators/frame_chain） -->
            <el-form-item v-if="editForm.frameChain && editForm.frameChain.length" label="frame 链">
              <div class="locators-raw">{{ editForm.frameChain.join(' → ') }}</div>
            </el-form-item>
          </el-collapse-item>
        </el-collapse>
        <el-form-item
          v-if="['input', 'select_option', 'assert_text', 'assert_count', 'assert_attribute', 'assert_url', 'assert_title'].includes(editForm.action)"
          :label="editForm.action === 'input' ? '输入值' : (editForm.action === 'select_option' ? '选中项' : (editForm.action === 'assert_count' ? '期望数量' : (editForm.action === 'assert_attribute' ? '期望属性值' : (editForm.action === 'assert_url' ? '期望 URL' : (editForm.action === 'assert_title' ? '期望标题' : '期望文本')))))"
        >
          <el-input
            v-model="editForm.input_value"
            :type="isSensitiveInputStep(editForm) ? 'password' : 'text'"
            :show-password="isSensitiveInputStep(editForm)"
            :placeholder="editForm.action === 'select_option' ? 'option 文本；同 label 重名时按录制值兜底' : '输入值；支持 {{param.名}}/{{var.名}}/{{chain.名}}/{{env.名}} 引用'"
          />
        </el-form-item>
        <el-form-item v-if="editForm.action === 'assert_attribute'" label="属性名">
          <el-input v-model="editForm.attribute" placeholder="如：disabled / checked / readonly / value" />
        </el-form-item>
        <el-form-item
          v-if="['assert_text', 'assert_count', 'assert_attribute', 'assert_url', 'assert_title'].includes(editForm.action)"
          label="操作符"
        >
          <el-select v-model="editForm.operator" clearable placeholder="默认（contains/eq）" style="width: 100%">
            <el-option label="包含 contains" value="contains" />
            <el-option label="不包含 not_contains" value="not_contains" />
            <el-option label="等于 eq" value="eq" />
            <el-option label="大于等于 ge" value="ge" />
            <el-option label="小于等于 le" value="le" />
            <el-option label="正则 regex" value="regex" />
          </el-select>
        </el-form-item>
        <el-form-item v-if="editForm.action === 'wait' || editForm.action === 'sleep'" label="等待秒数">
          <el-input v-model="editForm.value" placeholder="如：2" />
        </el-form-item>
        <!-- US-FAULT-01：步骤级容错（extra.fault 三元组；不用 el-input-number 的 :min/:max
             静默钳制，范围由自定义校验规则给中文提示并阻断提交） -->
        <template v-if="editForm.action !== 'dialog'">
          <el-form-item label="超时（秒）" prop="faultTimeout">
            <el-input v-model="editForm.faultTimeout" placeholder="留空 = 默认 30s" />
          </el-form-item>
          <el-form-item label="重试次数" prop="faultRetry">
            <el-input v-model="editForm.faultRetry" placeholder="留空或 0 = 不重试" />
          </el-form-item>
          <el-form-item label="失败后策略">
            <el-radio-group v-model="editForm.faultContinue">
              <el-radio :value="false">停止（默认）</el-radio>
              <!-- open/switch_tab 步不允许失败继续（与后端校验同口径） -->
              <el-radio :value="true" :disabled="!faultContinueAllowed">失败继续</el-radio>
            </el-radio-group>
            <span v-if="!faultContinueAllowed" class="fault-hint">打开/切换标签页步骤不允许失败继续</span>
          </el-form-item>
        </template>
        <el-form-item v-else label="容错配置">
          <span class="fault-hint">对话框步骤不可配置容错</span>
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="editDialogVisible = false">取消</el-button>
        <el-button type="primary" :loading="editSubmitting" @click="handleEditSubmit">保存</el-button>
      </template>
    </el-dialog>

    <!-- US-ELEM-04 V4：换绑元素选择器（A6 按名搜索；disabled 置灰「已停用」不可选，E3） -->
    <el-dialog
      v-model="rebindDialogVisible"
      title="换绑元素"
      width="520px"
      :close-on-click-modal="false"
      append-to-body
    >
      <el-input
        v-model="rebindKeyword"
        placeholder="按元素名搜索"
        clearable
        @input="handleRebindSearch"
      />
      <div v-loading="rebindLoading" class="rebind-list">
        <div
          v-for="el in rebindList"
          :key="el.id"
          class="suggest-item"
          :class="{ 'is-disabled': el.disabled }"
          :tabindex="el.disabled ? undefined : 0"
          @click="handleRebindPick(el)"
          @keydown.enter="handleRebindPick(el)"
        >
          <div class="suggest-item-head">
            <strong>{{ el.name }}</strong>
            <el-tag v-if="el.disabled" size="small" type="info">已停用</el-tag>
          </div>
          <div class="suggest-item-loc">{{ el.method }}: {{ el.value }}</div>
        </div>
        <el-empty v-if="!rebindLoading && !rebindList.length" description="无匹配元素" :image-size="60" />
      </div>
    </el-dialog>

    <!-- 参数/变量标记对话框（US-REUSE-02：标记写入步骤 extra.param_name / extra.extract_var） -->
    <el-dialog
      v-model="markDialogVisible"
      :title="markMode === 'param' ? '标记为参数' : '提取为变量'"
      width="440px"
      :close-on-click-modal="false"
    >
      <el-form label-width="90px">
        <el-form-item :label="markMode === 'param' ? '参数名' : '变量名'" required>
          <el-input
            v-model="markName"
            :placeholder="markMode === 'param' ? '如：username' : '如：order_no'"
            maxlength="50"
            @keyup.enter="handleMarkSubmit"
          />
        </el-form-item>
      </el-form>
      <p class="suggest-hint">{{ markHint }}</p>
      <template #footer>
        <el-button @click="markDialogVisible = false">取消</el-button>
        <el-button type="primary" :loading="markSubmitting" @click="handleMarkSubmit">确定</el-button>
      </template>
    </el-dialog>

    <!-- 添加断言对话框（US-ASSERT-02：停录后向步骤流追加/插入断言步骤） -->
    <el-dialog
      v-model="assertDialogVisible"
      title="添加断言"
      width="600px"
      :close-on-click-modal="false"
    >
      <el-form :model="assertForm" label-width="100px">
        <el-form-item label="断言类型" required>
          <el-select v-model="assertForm.action" style="width: 100%">
            <el-option label="文本断言" value="assert_text" />
            <el-option label="可见断言" value="assert_visible" />
            <el-option label="不可见断言" value="assert_hidden" />
            <el-option label="计数断言" value="assert_count" />
            <el-option label="属性断言" value="assert_attribute" />
            <el-option label="URL 断言" value="assert_url" />
            <el-option label="标题断言" value="assert_title" />
          </el-select>
        </el-form-item>
        <el-form-item v-if="!isPageAssert" label="关联元素库">
          <el-select
            v-model="assertForm.element"
            placeholder="可选：关联元素库元素（留空 = 纯内联定位）"
            filterable
            clearable
            :loading="assertElementLoading"
            style="width: 100%"
          >
            <el-option v-for="el in assertElementOptions" :key="el.id" :label="el.name" :value="el.id">
              <span>{{ el.name }}</span>
              <span class="assert-el-loc">{{ el.method }}: {{ el.value }}</span>
            </el-option>
          </el-select>
        </el-form-item>
        <el-form-item v-if="!isPageAssert" label="定位方式" required>
          <el-select v-model="assertForm.method" placeholder="选择定位方式" style="width: 100%">
            <el-option label="css selector" value="css selector" />
            <el-option label="xpath" value="xpath" />
            <el-option label="id" value="id" />
            <el-option label="name" value="name" />
            <el-option label="class name" value="class name" />
            <el-option label="tag name" value="tag name" />
            <el-option label="text（文本定位）" value="text" />
          </el-select>
        </el-form-item>
        <el-form-item v-if="!isPageAssert" label="定位值" required>
          <el-input v-model="assertForm.value" placeholder="如：#login-btn 或 //button[@id='x']" />
        </el-form-item>
        <el-form-item v-if="!isPageAssert" label="容器内序号">
          <el-input-number v-model="assertForm.elem_index" :min="0" :step="1" />
        </el-form-item>
        <el-form-item v-if="assertOperatorOptions.length" label="操作符">
          <el-select v-model="assertForm.operator" style="width: 100%">
            <el-option v-for="[val, text] in assertOperatorOptions" :key="val" :label="text" :value="val" />
          </el-select>
        </el-form-item>
        <el-form-item v-if="assertForm.action === 'assert_attribute'" label="属性名" required>
          <el-input v-model="assertForm.attribute" placeholder="如：disabled / checked / readonly / value" />
        </el-form-item>
        <el-form-item
          v-if="['assert_text', 'assert_attribute', 'assert_url', 'assert_title'].includes(assertForm.action)"
          :label="assertForm.action === 'assert_attribute' ? '期望属性值' : (assertForm.action === 'assert_url' ? '期望 URL' : (assertForm.action === 'assert_title' ? '期望标题' : '期望文本'))"
          required
        >
          <el-input
            v-model="assertForm.input_value"
            :placeholder="assertForm.action === 'assert_text' ? '期望包含的页面文本' : '期望值；支持 {{param.列名}} 期望列与 {{var.名}}/{{chain.名}}/{{env.名}} 引用'"
          />
        </el-form-item>
        <el-form-item v-else-if="assertForm.action === 'assert_count'" label="期望数量" required>
          <!-- 不加 :min——EP 会静默钳制回 1（验收实测：填 0 被改写而非拦截）；非法值交显式校验 -->
          <el-input-number v-model="assertForm.expect_count" :step="1" />
        </el-form-item>
        <el-form-item label="插入位置">
          <el-radio-group v-model="assertForm.position">
            <el-radio value="append">追加到末尾</el-radio>
            <el-radio value="after">插到第 N 步之后</el-radio>
          </el-radio-group>
          <el-input-number
            v-if="assertForm.position === 'after'"
            v-model="assertForm.after_seq"
            :min="1"
            :max="Math.max(stepList.length, 1)"
            :step="1"
            style="margin-left: 12px"
          />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="assertDialogVisible = false">取消</el-button>
        <el-button type="primary" :loading="assertSubmitting" @click="handleAssertSubmit">添加</el-button>
      </template>
    </el-dialog>

    <!-- 步骤入库对话框（1.7.3） -->
    <el-dialog
      v-model="saveAsElementDialogVisible"
      title="步骤入库为新元素"
      width="500px"
      :close-on-click-modal="false"
    >
      <el-form
        ref="saveAsElementFormRef"
        :model="saveAsElementForm"
        :rules="saveAsElementRules"
        label-width="100px"
      >
        <el-form-item label="元素名称" prop="name">
          <el-input v-model="saveAsElementForm.name" placeholder="如：login_submit" maxlength="100" />
        </el-form-item>
        <el-form-item label="所属页面" prop="page">
          <el-input v-model="saveAsElementForm.page" placeholder="如：login" maxlength="100" />
        </el-form-item>
        <el-form-item label="定位方式">
          <el-input :value="saveAsElementForm.method" disabled />
        </el-form-item>
        <el-form-item label="定位值">
          <el-input :value="saveAsElementForm.value" disabled />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="saveAsElementDialogVisible = false">取消</el-button>
        <el-button type="primary" :loading="saveAsElementSubmitting" @click="handleSaveAsElement">
          确认入库
        </el-button>
      </template>
    </el-dialog>

    <!-- 点选式重新拾取对话框（US-REPAIR-02：等待点选 / picked 预览 / 确认回填三态） -->
    <!-- before-close=用户主动关窗兜底（X/Esc，同步钩子不依赖过渡动画）；@close=生产环境双保险 -->
    <el-dialog
      v-model="repickDialogVisible"
      title="重新拾取元素定位"
      width="560px"
      :close-on-click-modal="false"
      :before-close="handleRepickBeforeClose"
      @close="handleRepickDialogClose"
    >
      <!-- 选择态：先选执行设备，再发起拾取 -->
      <template v-if="repickStatus === 'choose'">
        <el-form label-width="90px">
          <el-form-item label="执行设备">
            <el-select
              v-model="repickAgent"
              clearable
              :placeholder="repickAgents.length ? '服务器本地（默认）' : '暂无在线 Agent'"
              :disabled="!repickAgents.length"
              style="width: 100%"
            >
              <el-option
                v-for="agent in repickAgents"
                :key="agent.id"
                :label="repickAgentLabel(agent)"
                :value="agent.id"
              />
            </el-select>
            <span class="form-hint">{{ repickDeviceHint }}</span>
          </el-form-item>
        </el-form>
        <p class="repick-hint">浏览器打开后请在目标页面点选要重新定位的元素（步骤 #{{ repickRow?.seq }} {{ repickRow ? actionText(repickRow.action) : '' }}）。</p>
      </template>
      <!-- 等待态：干净浏览器已弹出，等用户点选 -->
      <template v-if="repickStatus === 'waiting'">
        <el-alert type="info" :closable="false" show-icon>
          <template #title>
            请在弹出的浏览器中点击目标元素（步骤 #{{ repickRow?.seq }} {{ repickRow ? actionText(repickRow.action) : '' }}）……
          </template>
        </el-alert>
        <p class="repick-hint">拾取模式：悬停高亮目标，点击即捕获；长时间未操作将自动超时取消。</p>
      </template>
      <!-- picked 预览态：新定位 + 候选链 + 文本摘要 + 所在页 URL -->
      <template v-else-if="repickStatus === 'picked' && repickPicked">
        <el-alert type="success" :closable="false" show-icon title="已捕获新元素，确认后回填定位" />
        <el-descriptions :column="1" border size="small" style="margin-top: 12px">
          <el-descriptions-item label="新定位">
            <code>{{ repickPicked.method }}={{ repickPicked.value }}</code>
          </el-descriptions-item>
          <el-descriptions-item v-if="repickPicked.elem_index" label="容器内序号">
            第 {{ repickPicked.elem_index + 1 }} 个
          </el-descriptions-item>
          <el-descriptions-item v-if="repickPicked.text" label="元素文本">
            {{ repickPicked.text }}
          </el-descriptions-item>
          <el-descriptions-item v-if="(repickPicked.frame_chain || []).length" label="frame 链">
            {{ repickPicked.frame_chain.join(' → ') }}
          </el-descriptions-item>
          <el-descriptions-item v-if="repickPicked.page_url" label="所在页面">
            {{ repickPicked.page_url }}
          </el-descriptions-item>
        </el-descriptions>
        <div v-if="(repickPicked.locators || []).length" class="repick-locators">
          <p class="repick-hint">候选定位链（回填后按序兜底）：</p>
          <div v-for="(loc, i) in repickPicked.locators" :key="i" class="repick-locator-item">
            <el-tag size="small" type="info">{{ loc.method }}</el-tag>
            <span class="repick-locator-value" :title="loc.value">{{ loc.value }}</span>
          </div>
        </div>
      </template>
      <template #footer>
        <template v-if="repickStatus === 'choose'">
          <el-button @click="repickDialogVisible = false">取消</el-button>
          <el-button type="primary" :loading="repickStarting" @click="startRepick">开始拾取</el-button>
        </template>
        <template v-else-if="repickStatus === 'waiting'">
          <el-button @click="handleRepickCancel">取消</el-button>
        </template>
        <template v-else-if="repickStatus === 'picked'">
          <el-button @click="handleRepickCancel">取消</el-button>
          <el-button @click="handleRepickAgain">重新拾取</el-button>
          <el-button type="primary" :loading="repickConfirming" @click="handleRepickConfirm">确认回填</el-button>
        </template>
      </template>
    </el-dialog>

    <!-- 命中详情抽屉（US-VIEW-03：表格/卡片双视图共用，纯呈现 probeMap 快照） -->
    <HitDetailDrawer
      v-model:visible="hitDetailVisible"
      :step="hitDetailStep"
      :probe="hitDetailProbe"
    />
  </div>
</template>

<script setup>
import { computed, inject } from 'vue'
import { CircleCheckFilled, CircleCloseFilled, Link, MagicStick, Rank, View } from '@element-plus/icons-vue'

import StepCardFlow from '@/components/ui-auto/StepCardFlow.vue'
import HitDetailDrawer from '@/components/ui-auto/HitDetailDrawer.vue'
import { displayStepInputValue, isSensitiveInputStep } from '@/utils/stepSensitive'
import { SESSION_CTX } from './composables/sessionContext'

// 数据流由壳（SessionWorkbench）创建并 provide；此处仅解构本组件模板用到的绑定
const {
    STEP_ACTION_OPTIONS,
    actionText,
    actionType,
    assertDialogVisible,
    assertElementLoading,
    assertElementOptions,
    assertForm,
    assertOperatorOptions,
    assertSubmitting,
    badgeOf,
    bindCandidates,
    bindCandidatesHint,
    bindMatching,
    debugActing,
    debugActive,
    debugCursorId,
    debugProgressText,
    debugRowClass,
    debugRowState,
    debugSnap,
    displayedSteps,
    editAdvanced,
    editDialogVisible,
    editForm,
    editFormRef,
    editRow,
    editRules,
    editSubmitting,
    faultChipText,
    faultContinueAllowed,
    formatLocators,
    handleApplySuggestion,
    handleAssertSubmit,
    handleBindElement,
    handleCardSelectStep,
    handleDebugPause,
    handleDebugRerun,
    handleDebugRestart,
    handleDebugResume,
    handleDebugRun,
    handleDebugStep,
    handleDebugStop,
    handleDelete,
    handleEditSubmit,
    handleGotoStep,
    handleMarkSubmit,
    handlePickCandidate,
    handleProbeStep,
    handleRebindPick,
    handleRebindSearch,
    handleRepickAgain,
    handleRepickBeforeClose,
    handleRepickCancel,
    handleRepickConfirm,
    handleRepickDialogClose,
    handleSaveAsElement,
    handleStepRowClick,
    handleUnmarkExtract,
    handleUnmarkParam,
    hitDetailProbe,
    hitDetailStep,
    hitDetailVisible,
    isDebugCursorRow,
    isExtractableAction,
    isMatchableAction,
    isPageAssert,
    lazyHasMore,
    loadMoreSteps,
    loadingSteps,
    markDialogVisible,
    markHint,
    markMode,
    markName,
    markSubmitting,
    mode,
    openAssertDialog,
    openEditDialog,
    openExtractVarDialog,
    openHitDetail,
    openParamMarkDialog,
    openRebindDialog,
    openRepick,
    openSaveAsElementDialog,
    openStepDetail,
    probeMap,
    probingAll,
    probingId,
    rebindDialogVisible,
    rebindKeyword,
    rebindList,
    rebindLoading,
    repickAgent,
    repickAgentLabel,
    repickAgents,
    repickConfirming,
    repickDeviceHint,
    repickDialogVisible,
    repickPicked,
    repickRow,
    repickStarting,
    repickStatus,
    saveAsElementDialogVisible,
    saveAsElementForm,
    saveAsElementFormRef,
    saveAsElementRules,
    saveAsElementSubmitting,
    selectedStepId,
    session,
    startRepick,
    stepDetailExtraSummary,
    stepDetailRow,
    stepDetailTechOpen,
    stepDetailVisible,
    stepList,
    suggestionCountOf,
    suggestionsMap,
    sourceOpen,
    viewMode,
} = inject(SESSION_CTX)

// US-SESSION-01 PBI-04：拾取中（debug picking）步骤流冻结为只读态（E1）——行编辑/删除/拖拽等
// 写操作禁用，后端同期拒绝执行类命令（「拾取中…」400），两侧同口径
const picking = computed(() => debugSnap.value?.status === 'picking')
// US-RECORD-05：前置预备/失败期间步骤流为只读（保存/验证面板不渲染），写操作与拖拽禁用
const prepLocked = computed(() => ['preparing', 'prep_failed'].includes(session.value?.status))
// WP5 5.9：预备期没有主用例步骤，空态文案按实际阶段说明，不误导用户去浏览器操作
const emptyDescription = computed(() => {
  const status = session.value?.status
  if (status === 'preparing') return '前置预备中：完成并进入录制后在此显示录制步骤'
  if (status === 'prep_failed') return '前置预备未完成，暂无录制步骤（失败前置不会跳过）'
  return '暂无步骤，请在浏览器中开始操作'
})
</script>
<style scoped>
.list-card { min-height: 400px; }
.list-card-toolbar { display: flex; justify-content: flex-end; margin-bottom: 12px; }
.drag-handle { cursor: move; color: var(--ui-muted); }
/* frame 内步骤标识（US-SELECTOR-03 BR-8） */
.value-cell { display: flex; align-items: center; gap: 6px; }
.frame-tag { flex-shrink: 0; }
.value-text { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
/* US-REUSE-02：输入值列标记 chip */
.input-value-cell { display: flex; align-items: center; gap: 6px; }
.mark-chip { flex-shrink: 0; }
/* US-FAULT-01：容错配置区小字提示（dialog 步禁用说明 / open·switch_tab 不可失败继续） */
.fault-hint { margin-left: 8px; font-size: 12px; color: var(--ui-muted); }
/* #51：编辑对话框「元素库关联」二选一（alert 与 radio 竖排） */
.sync-element-alert { margin-bottom: 8px; }
.sync-element-radios { flex-direction: column; align-items: flex-start; }
.sync-element-radios .el-radio { margin-right: 0; }
.tab-tag { margin-left: 6px; }  /* US-RECORD-01：tab 标识 */

html.dark .drag-handle {
  color: var(--muted);
}

html.dark .fault-hint {
  color: var(--muted);
}
</style>

<!-- el-popover/el-dialog 内容 teleport 到 body，scoped 样式够不到，建议项等样式单独非 scoped（类名带 suggest- 等前缀防碰撞） -->
<style>
.suggest-hint { font-size: 12px; color: var(--ui-muted); margin: 0 0 8px; }
/* #65：步骤表懒渲染「加载更多」表尾条 */
.lazy-load-bar {
  padding: 10px 0; text-align: center; font-size: 13px; color: var(--ui-primary);
  cursor: pointer; user-select: none; border-top: 1px solid var(--ui-line);
}
.lazy-load-bar:hover { background: var(--ui-subtle); }
/* US-ASSERT-02：关联元素库下拉的定位摘要（teleport 到 body，需非 scoped） */
.assert-el-loc { color: var(--ui-muted); font-size: 12px; margin-left: 8px; }
.suggest-item { cursor: pointer; padding: 6px 4px; border-bottom: 1px solid var(--ui-line); }
.suggest-item-head { display: flex; justify-content: space-between; align-items: center; }
.suggest-item-loc { font-size: 12px; color: var(--ui-muted); margin-top: 4px; }
/* US-ELEM-04：编辑器定位区三态 + 歧义列表/换绑选择器/高级展开（el-dialog teleport 到 body，需非 scoped） */
.locator-state { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.locator-desc { font-size: 13px; color: var(--ui-text); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; max-width: 280px; }
.locator-bound-tag { max-width: 220px; overflow: hidden; }
.bind-candidates { margin-top: 6px; border: 1px solid var(--ui-line); border-radius: 4px; padding: 6px 8px; max-height: 220px; overflow-y: auto; }
.suggest-item.is-disabled { cursor: not-allowed; opacity: 0.55; }
.rebind-list { margin-top: 10px; max-height: 320px; overflow-y: auto; }
.locators-raw { font-size: 12px; color: var(--ui-muted); word-break: break-all; white-space: pre-wrap; max-height: 120px; overflow-y: auto; }
.edit-advanced { margin-bottom: 18px; }
/* US-REPAIR-02：重新拾取对话框（teleport 到 body，需非 scoped） */
.repick-hint { font-size: 12px; color: var(--ui-muted); margin: 8px 0 0; }
.form-hint { margin-left: 10px; font-size: 12px; color: var(--ui-muted); }
.repick-locators { margin-top: 12px; }
.repick-locator-item { display: flex; align-items: center; gap: 8px; padding: 4px 0; border-bottom: 1px solid var(--ui-line); }
.repick-locator-value { font-size: 12px; color: var(--ui-muted); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
/* US-RECORDUX-01：无定位语义动作的角标空位 */
.badge-na { color: var(--ui-muted); font-size: 12px; }
/* US-VERIFY-02：体检列空位（与角标列分离，便于各自断言） */
.probe-na { color: var(--ui-muted); font-size: 12px; }
/* #76：步骤详情对话框（el-dialog teleport 到 body，需非 scoped；类名带 step-detail- 前缀防碰撞） */
.step-detail-row { display: flex; gap: 12px; padding: 4px 0; font-size: 13px; }
.step-detail-row label { width: 96px; flex-shrink: 0; color: var(--ui-muted); text-align: right; }
.step-detail-mono { font-family: Consolas, Monaco, monospace; word-break: break-all; }
.step-detail-locator-item { padding: 2px 0; }
.tech-detail-collapse { margin-top: 8px; }
/* #76：操作列详情入口图标按钮垂直居中 */
.step-detail-btn { vertical-align: middle; }

/* US-VERIFY-03：debug 控制条与步骤行状态 */
.debug-panel { margin-bottom: 12px; border: 1px solid color-mix(in srgb, var(--ui-danger) 35%, var(--ui-surface)); background: var(--ui-danger-bg); }
.debug-bar { display: flex; align-items: center; gap: 12px; flex-wrap: wrap; }
.debug-info { color: var(--ui-muted); font-size: 12px; flex: 1; min-width: 200px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.debug-actions { display: flex; gap: 8px; }
.seq-cell { display: inline-flex; align-items: center; gap: 4px; }
.debug-cursor-dot { width: 8px; height: 8px; border-radius: 50%; background: var(--ui-warning); box-shadow: 0 0 4px var(--ui-warning); }
.debug-ok-icon { color: var(--ui-success); }
.debug-fail-icon { color: var(--ui-danger); }
.debug-stale-tag { margin-left: 2px; }
.debug-err-text { color: var(--ui-danger); font-size: 12px; margin: 0 0 8px; word-break: break-all; }
.debug-shot { max-width: 100%; border: 1px solid var(--ui-line); border-radius: 4px; }
.el-table .debug-cursor-row { background: var(--ui-warning-bg) !important; }
.el-table .debug-fail-row { background: var(--ui-danger-bg) !important; }
/* US-AGENT-03：WS step_highlight 当前步骤行高亮（画在 td 上，压过斑马纹） */
.el-table .ws-highlight-row td.el-table__cell { background-color: var(--ui-success-bg) !important; }
/* US-VIEW-01：卡片「去处理」定位行 1.6s 渐隐（观感对齐 debug 游标行 #fdf6ec） */
/* US-VIEW-01：去处理定位行高亮——须画在 td 上：EP 斑马纹行的底色在 td（tr 上的背景会被盖住看不到） */
.el-table .goto-highlight td.el-table__cell { animation: goto-highlight-fade 3.2s ease-out; }
@keyframes goto-highlight-fade {
  0% { background: color-mix(in srgb, var(--ui-warning) 35%, var(--ui-surface)); }
  60% { background: var(--ui-warning-bg); }
  100% { background: transparent; }
}
/* US-VIEW-02：源码区选中行——常驻浅蓝底；!important 压过斑马纹 td 底色与 goto 渐隐动画（选中态优先于瞬态高亮） */
.el-table .source-selected-row td.el-table__cell { background-color: var(--ui-tint) !important; }

/* ══ 深色覆盖（html.dark，方案 B：仅追加覆盖段；teleport 到 body 的弹层仍在 html.dark 祖先链下，直接命中） ══ */
html.dark .suggest-hint,
html.dark .assert-el-loc,
html.dark .repick-hint { color: var(--muted); }
html.dark .form-hint { color: var(--muted); }
/* 懒渲染「加载更多」条：#409eff 链接蓝深浅均可读，仅翻边框与 hover 底 */
html.dark .lazy-load-bar { border-top-color: var(--border-soft); }
html.dark .lazy-load-bar:hover { background: var(--surface); }
html.dark .suggest-item,
html.dark .repick-locator-item { border-bottom-color: var(--border-soft); }
html.dark .bind-candidates { border-color: var(--border-soft); }
html.dark .locator-desc,
html.dark .locators-raw,
html.dark .suggest-item-loc,
html.dark .repick-locator-value { color: var(--fg-2); }
html.dark .badge-na,
html.dark .probe-na { color: var(--muted); }
html.dark .step-detail-row label { color: var(--muted); }
/* debug 面板：浅红底/浅红边 → danger 浅底变体 */
html.dark .debug-panel {
  border-color: color-mix(in srgb, var(--danger) 35%, transparent);
  background: color-mix(in srgb, var(--danger) 10%, transparent);
}
html.dark .debug-info { color: var(--muted); }
html.dark .debug-cursor-dot { background: var(--warn); box-shadow: 0 0 4px var(--warn); }
html.dark .debug-ok-icon { color: var(--success); }
html.dark .debug-fail-icon { color: var(--danger); }
html.dark .debug-err-text { color: var(--danger); }
html.dark .debug-shot { border-color: var(--border); }
html.dark .el-table .debug-cursor-row { background: color-mix(in srgb, var(--warn) 12%, transparent) !important; }
html.dark .el-table .debug-fail-row { background: color-mix(in srgb, var(--danger) 12%, transparent) !important; }
html.dark .el-table .ws-highlight-row td.el-table__cell {
  background-color: color-mix(in srgb, var(--success) 14%, transparent) !important;
}
/* goto 定位行渐隐：深色换用 warn 浅底变体的专用 keyframes */
html.dark .el-table .goto-highlight td.el-table__cell { animation-name: goto-highlight-fade-dark; }
@keyframes goto-highlight-fade-dark {
  0% { background: color-mix(in srgb, var(--warn) 26%, transparent); }
  60% { background: color-mix(in srgb, var(--warn) 14%, transparent); }
  100% { background: transparent; }
}
html.dark .el-table .source-selected-row td.el-table__cell {
  background-color: color-mix(in srgb, var(--accent) 18%, transparent) !important;
}
</style>
