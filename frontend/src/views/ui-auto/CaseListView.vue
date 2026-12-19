<template>
  <div class="case-list">
    <!-- 顶部操作栏（flex 单行：搜索定宽 + 按钮组紧凑右对齐，防按钮换行孤悬） -->
    <el-card class="toolbar-card">
      <div class="toolbar-row">
        <el-input
          v-model="searchKeyword"
          class="search-input"
          aria-label="搜索用例名称"
          placeholder="搜索用例名称"
          clearable
          @input="handleSearch"
        >
          <template #prefix>
            <el-icon><Search /></el-icon>
          </template>
        </el-input>
        <div class="toolbar-actions">
          <el-button @click="openRunDialog('batch')">
            <el-icon><VideoPlay /></el-icon>
            批量执行
          </el-button>
          <el-button type="primary" @click="openRecordDialog('manual')">
            <el-icon><VideoCamera /></el-icon>
            人工录制
          </el-button>
          <!-- #73：AI 不可用引导——原因 + 管理员可点「前往 AI 设置」；非管理员提示需管理员配置 -->
          <el-tooltip
            :disabled="aiAvailable"
            placement="top"
          >
            <template #content>
              <div>{{ aiReason || 'AI Provider 不可用' }}</div>
              <div v-if="!isStaff" class="ai-tip-admin">需管理员配置</div>
              <!-- #66：el-link 渲染无 href 的 a，补 tabindex+Enter 使其键盘可达 -->
              <el-link
                v-else
                type="warning"
                class="ai-settings-link"
                tabindex="0"
                @click="goAISettings"
                @keydown.enter="goAISettings"
              >
                前往 AI 设置
              </el-link>
            </template>
            <span>
              <el-button
                :disabled="!aiAvailable"
                @click="openRecordDialog('ai')"
              >
                <el-icon><MagicStick /></el-icon>
                AI 录制
              </el-button>
            </span>
          </el-tooltip>
          <!-- US-AI-01：意图生成步骤草稿入口（不录制，审阅后转正入会话；tooltip 语义区别于 AI 录制） -->
          <!-- #73：不可用态同 AI 录制——原因 + 前往设置引导 -->
          <el-tooltip placement="top">
            <template #content>
              <template v-if="aiAvailable">一句话描述意图，AI 生成步骤草稿（审阅后入会话）</template>
              <template v-else>
                <div>{{ aiReason || 'AI Provider 不可用' }}</div>
                <div v-if="!isStaff" class="ai-tip-admin">需管理员配置</div>
                <el-link
                  v-else
                  type="warning"
                  class="ai-settings-link"
                  tabindex="0"
                  @click="goAISettings"
                  @keydown.enter="goAISettings"
                >
                  前往 AI 设置
                </el-link>
              </template>
            </template>
            <span>
              <el-button
                type="primary"
                plain
                :disabled="!aiAvailable"
                @click="aiStepsDialogVisible = true"
              >
                <el-icon><ChatLineSquare /></el-icon>
                AI 生成步骤
              </el-button>
            </span>
          </el-tooltip>
          <el-button @click="goSessionList">
            <el-icon><VideoCamera /></el-icon>
            录制会话
          </el-button>
          <!-- US-ENTRY-01 BR-7：手建/上传脚本降级为高级入口（录制即所得为主路径，功能不删） -->
          <el-dropdown trigger="click" @command="handleAdvancedCommand">
            <el-button text type="primary" title="高级操作 · 手动新建用例">
              高级<el-icon><ArrowDown /></el-icon>
            </el-button>
            <template #dropdown>
              <el-dropdown-menu>
                <el-dropdown-item command="create">新建用例（手建）</el-dropdown-item>
              </el-dropdown-menu>
            </template>
          </el-dropdown>
        </div>
      </div>
    </el-card>

    <!-- 用例列表 -->
    <el-card class="list-card">
      <el-table v-loading="loading" :data="caseList" stripe style="width: 100%">
        <el-table-column prop="id" label="ID" width="80" />
        <el-table-column label="用例名称" min-width="200">
          <template #default="{ row }">
            <span>{{ row.name }}</span>
            <el-tooltip
              v-if="row.pre_case_stale"
              content="绑定的前置用例已删除，执行链可能不完整（执行确认或编辑后清除）"
              placement="top"
            >
              <el-tag type="danger" size="small" class="pre-stale-tag">前置曾失效</el-tag>
            </el-tooltip>
          </template>
        </el-table-column>
        <el-table-column prop="script_name" label="脚本文件" min-width="150" />
        <!-- US-ENTRY-01 AC-4：来源录制会话（保存为用例的绑定溯源） -->
        <el-table-column label="来源" width="150">
          <template #default="{ row }">
            <!-- #66：来源溯源链接补 tabindex+Enter（el-link 无 href 原生不可聚焦） -->
            <el-link
              v-if="row.source_session_id"
              type="primary"
              tabindex="0"
              @click="goRecordSession(row.source_session_id)"
              @keydown.enter="goRecordSession(row.source_session_id)"
            >
              录制 #{{ row.source_session_id }}
            </el-link>
            <span v-else class="source-empty">-</span>
          </template>
        </el-table-column>
        <el-table-column prop="retry_counts" label="重试次数" width="100" align="center" />
        <el-table-column label="并发" width="80" align="center">
          <template #default="{ row }">
            <el-tag :type="row.join_concurrency ? 'success' : 'info'" size="small">
              {{ row.join_concurrency ? '开启' : '关闭' }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column label="监控" width="80" align="center">
          <template #default="{ row }">
            <el-tag :type="row.join_monitor ? 'warning' : 'info'" size="small">
              {{ row.join_monitor ? '开启' : '关闭' }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column label="逐步截图" width="100" align="center">
          <template #default="{ row }">
            <el-tag :type="row.screenshot_all ? 'primary' : 'info'" size="small">
              {{ row.screenshot_all ? '开启' : '关闭' }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column prop="created_at" label="创建时间" width="180">
          <template #default="{ row }">
            {{ formatDate(row.created_at) }}
          </template>
        </el-table-column>
        <el-table-column label="执行状态" width="110" align="center">
          <template #default="{ row }">
            <el-tooltip
              v-if="runStatusMap[row.id]"
              :content="row.last_run_at ? `最近执行：${formatDate(row.last_run_at)}` : '当前会话触发的执行'"
              placement="top"
            >
              <el-tag :type="statusTagType(runStatusMap[row.id])" size="small">
                {{ statusLabel(runStatusMap[row.id]) }}
              </el-tag>
            </el-tooltip>
            <span v-else style="color: var(--ui-muted)">-</span>
          </template>
        </el-table-column>
        <el-table-column label="操作" :width="compact ? 92 : 350" fixed="right">
          <template #default="{ row }">
            <el-dropdown v-if="compact" trigger="click" @command="cmd => rowAction(cmd, row)">
              <el-button :aria-label="'操作 ' + row.name">操作 ▾</el-button>
              <template #dropdown>
                <el-dropdown-menu>
                  <el-dropdown-item command="run">执行</el-dropdown-item>
                  <el-dropdown-item command="edit">编辑</el-dropdown-item>
                  <el-dropdown-item command="record">重新录制</el-dropdown-item>
                  <el-dropdown-item command="upload">上传脚本</el-dropdown-item>
                  <el-dropdown-item command="delete" divided class="element-delete">删除</el-dropdown-item>
                </el-dropdown-menu>
              </template>
            </el-dropdown>
            <div v-else class="case-row-actions">
              <el-button type="warning" link @click="openRunDialog('single', row)">执行</el-button>
              <el-button type="primary" link @click="openEditDialog(row)">编辑</el-button>
              <!-- US-ENTRY-02 BR-1：迭代正门——继承属性开新会话并绑定本用例 -->
              <!-- #71：术语 tooltip——「重新录制」一句话说明 -->
              <el-tooltip
                content="开启新录制会话并绑定本用例，保存时覆盖本用例脚本（用例数不增、名称不变）"
                placement="top"
              >
                <el-button type="primary" link @click="openRerecordDialog(row)">重新录制</el-button>
              </el-tooltip>
              <el-button type="success" link @click="openUploadDialog(row)">上传脚本</el-button>
              <el-button type="danger" link @click="handleDelete(row)">删除</el-button>
            </div>
          </template>
        </el-table-column>
      </el-table>

      <!-- 分页 -->
      <div class="pagination-container">
        <el-pagination
          v-model:current-page="pagination.page"
          v-model:page-size="pagination.pageSize"
          :page-sizes="[10, 20, 50, 100]"
          :total="pagination.total"
          layout="total, sizes, prev, pager, next, jumper"
          @size-change="handleSizeChange"
          @current-change="fetchCases"
        />
      </div>
    </el-card>

    <!-- 新建/编辑对话框 -->
    <el-dialog
      v-model="showDialog"
      class="case-work-dialog"
      :before-close="done => closeDraft('case', done)"
      :title="dialogMode === 'create' ? '新建用例' : '编辑用例'"
      width="min(620px, calc(100vw - 24px))"
      :close-on-click-modal="false"
    >
      <el-form ref="formRef" :model="formData" :rules="formRules" label-width="100px" scroll-to-error>
        <el-form-item label="用例名称" prop="name">
          <!-- #66：主对话框首个输入框 autofocus（EP focus-trap/Esc 既有） -->
          <el-input v-model="formData.name" placeholder="请输入用例名称" autofocus />
        </el-form-item>
        <el-form-item label="重试次数" prop="retry_counts">
          <el-input-number v-model="formData.retry_counts" :min="0" :max="10" />
        </el-form-item>
        <el-form-item label="参与并发">
          <el-switch v-model="formData.join_concurrency" />
        </el-form-item>
        <el-form-item label="参与监控">
          <el-switch v-model="formData.join_monitor" />
        </el-form-item>
        <el-form-item label="逐步截图">
          <el-switch v-model="formData.screenshot_all" />
          <span class="switch-hint">开启后平台执行时每步记录截图（报告体积增大，建议排障/验收时开启）</span>
        </el-form-item>
        <el-form-item label="登录态策略">
          <el-select v-model="formData.auth_mode" style="width: 100%" @change="handleAuthModeChange">
            <el-option label="跟随环境/测试集（默认）" value="inherit" />
            <el-option label="指定登录态" value="profile" />
            <el-option label="明确不注入（匿名执行）" value="anonymous" />
          </el-select>
          <span v-if="formData.auth_mode === 'anonymous'" class="switch-hint">
            不注入用例、测试集、环境默认或前置导出的登录态，适用于登录、注册用例
          </span>
          <span v-else-if="formData.auth_mode === 'inherit'" class="switch-hint">
            按用例 → 测试集 → 环境默认顺序解析；保持原有行为
          </span>
        </el-form-item>
        <el-form-item v-if="formData.auth_mode === 'profile'" label="登录态档案" required>
          <el-select
            v-model="formData.auth_profile"
            clearable
            placeholder="请选择登录态档案"
            style="width: 100%"
          >
            <el-option
              v-for="p in authProfiles"
              :key="p.id"
              :label="`${p.name}（${p.host}）${p.is_default ? ' [环境默认]' : ''}`"
              :value="p.id"
            />
          </el-select>
          <span class="switch-hint">执行/试跑时注入所选登录态，优先级高于测试集与环境默认</span>
        </el-form-item>
        <!-- US-REUSE-01：前置用例绑定（同项目、有序执行；一层/自引用由后端校验提示） -->
        <el-form-item label="前置用例">
          <div class="pre-case-config">
            <el-select
              v-model="formData.pre_cases"
              multiple
              filterable
              placeholder="选择同项目用例（按列表顺序依次执行）"
              style="width: 100%"
            >
              <el-option
                v-for="c in preCaseOptions"
                :key="c.id"
                :label="c.name"
                :value="c.id"
              />
            </el-select>
            <!-- #74：前置链路可视——执行计划汇总（名称按序拼接箭头） -->
            <div v-if="formData.pre_cases.length" class="pre-case-plan">
              将依次执行：{{ preCasePlanText }}
            </div>
            <div v-if="formData.pre_cases.length" class="pre-case-list">
              <div v-for="(pid, idx) in formData.pre_cases" :key="pid" class="pre-case-item">
                <span class="pre-case-order">{{ idx + 1 }}.</span>
                <span class="pre-case-name">{{ preCaseName(pid) }}</span>
                <!-- #74：名称旁耗时小字（最近一次成功执行；无数据显示「无记录」） -->
                <span class="pre-case-duration">{{ preCaseDurationText(pid) }}</span>
                <el-button link type="primary" :disabled="idx === 0" @click="movePreCase(idx, -1)">上移</el-button>
                <el-button
                  link
                  type="primary"
                  :disabled="idx === formData.pre_cases.length - 1"
                  @click="movePreCase(idx, 1)"
                >下移</el-button>
                <el-button link type="danger" @click="removePreCase(idx)">移除</el-button>
              </div>
            </div>
            <span class="switch-hint" v-pre>执行本用例前按顺序先跑前置用例，任一失败则本用例不执行（前置失败）；前置步骤用 {{chain.名}} 生成唯一值，本用例同引用可拿到同值</span>
          </div>
        </el-form-item>
        <!-- #41：导出会话登录态是用例自身属性（本用例作为前置时生效），与是否已绑前置无关，开关恒可用 -->
        <el-form-item label="导出会话登录态">
          <el-switch v-model="formData.export_session_state" />
          <span class="switch-hint">本用例作为前置执行成功后，导出登录态供后续主用例免登（凭据仅当次执行有效）</span>
        </el-form-item>
        <!-- US-REUSE-02：数据表（数据驱动参数化；参数列=来源会话「标记为参数」集合，可手输补列） -->
        <el-form-item label="数据表">
          <div class="data-sheet-config">
            <div class="data-sheet-cols">
              <el-tag
                v-for="col in sheetColumns"
                :key="col"
                size="small"
                closable
                class="data-sheet-col-tag"
                @close="removeSheetColumn(col)"
              >{{ col }}</el-tag>
              <el-input
                v-model="newColumnName"
                size="small"
                class="data-sheet-col-input"
                placeholder="加参数列名"
                maxlength="50"
                @keyup.enter="addSheetColumn"
              />
              <el-button size="small" @click="addSheetColumn">添加列</el-button>
            </div>
            <span class="switch-hint">{{ dataSheetHint }}</span>
            <el-table
              v-if="sheetColumns.length"
              :data="formData.data_sheet"
              size="small"
              border
              class="data-sheet-table"
            >
              <el-table-column v-for="col in sheetColumns" :key="col" :label="col" min-width="110">
                <template #default="{ row }">
                  <el-input v-model="row[col]" size="small" />
                </template>
              </el-table-column>
              <el-table-column label="操作" width="64" align="center">
                <template #default="{ $index }">
                  <el-button link type="danger" @click="removeSheetRow($index)">删除</el-button>
                </template>
              </el-table-column>
            </el-table>
            <div v-if="sheetColumns.length" class="data-sheet-actions">
              <el-button
                size="small"
                :disabled="formData.data_sheet.length >= SHEET_MAX_ROWS"
                @click="addSheetRow"
              >添加行</el-button>
              <!-- #75：批量粘贴导入（Excel TSV）/ CSV 导出，与加行同排 -->
              <el-button
                size="small"
                :disabled="formData.data_sheet.length >= SHEET_MAX_ROWS"
                @click="openPasteDialog"
              >粘贴多行</el-button>
              <el-button
                size="small"
                :disabled="!formData.data_sheet.length"
                @click="exportSheetCsv"
              >导出 CSV</el-button>
              <span v-if="formData.data_sheet.length >= SHEET_MAX_ROWS" class="data-sheet-limit">
                已达 50 行上限
              </span>
            </div>
          </div>
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="closeDraft('case')">取消</el-button>
        <el-button type="primary" :loading="submitting" @click="handleSubmit">确定</el-button>
      </template>
    </el-dialog>

    <!-- #75：粘贴多行对话框（从 Excel 复制 TSV：tab 分列、换行分行） -->
    <el-dialog
      v-model="pasteDialogVisible"
      class="case-work-dialog"
      :before-close="done => closeDraft('paste', done)"
      title="粘贴多行"
      width="min(520px, calc(100vw - 24px))"
      :close-on-click-modal="false"
    >
      <el-input
        v-model="pasteText"
        type="textarea"
        :rows="10"
        placeholder="从 Excel 复制后粘贴到此处：Tab 分列、换行分行。首行若与参数列完全同名（顺序无关）按表头映射，否则全部行当数据、按列顺序映射；含 Tab/换行的单元格 Excel 会自动加引号，可直接粘贴"
      />
      <template #footer>
        <el-button @click="closeDraft('paste')">取消</el-button>
        <el-button type="primary" :disabled="!pasteText.trim()" @click="importPasteRows">导入</el-button>
      </template>
    </el-dialog>

    <!-- 上传脚本对话框 -->
    <el-dialog
      v-model="uploadDialogVisible"
      class="case-work-dialog"
      :before-close="done => closeDraft('upload', done)"
      title="上传脚本"
      width="min(500px, calc(100vw - 24px))"
      :close-on-click-modal="false"
    >
      <el-form label-width="80px">
        <el-form-item label="用例名称">
          <span>{{ currentCase?.name }}</span>
        </el-form-item>
        <el-form-item label="当前脚本">
          <span>{{ currentCase?.script_name || '无' }}</span>
        </el-form-item>
        <el-form-item label="选择文件">
          <el-upload
            v-model:file-list="uploadFileList"
            :auto-upload="false"
            :limit="1"
            :on-change="handleFileChange"
            :on-remove="() => { uploadFile = null }"
            accept=".py,.xlsx"
          >
            <el-button type="primary">选择文件</el-button>
            <template #tip>
              <div class="el-upload__tip">
                仅支持 .py 和 .xlsx 文件，大小不超过 10MB
              </div>
            </template>
          </el-upload>
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="closeDraft('upload')">取消</el-button>
        <el-button type="primary" :loading="uploadLoading" @click="handleUpload">
          确认上传
        </el-button>
      </template>
    </el-dialog>

    <!-- 执行环境选择对话框 -->
    <el-dialog
      v-model="runDialogVisible"
      class="case-work-dialog"
      :before-close="done => closeDraft('run', done)"
      :title="runMode === 'batch' ? '批量执行' : `执行用例：${execCase?.name || ''}`"
      width="min(500px, calc(100vw - 24px))"
      :close-on-click-modal="false"
    >
      <el-form label-width="80px">
        <!-- #74：单个执行且有前置时透出执行计划（前置A → 前置B → 本用例） -->
        <el-form-item v-if="runPlanText" label="执行计划">
          <span class="run-plan-text">{{ runPlanText }}</span>
        </el-form-item>
        <!-- #126：前置曾失效提醒（单次执行；确认执行即视为知情并清标） -->
        <el-alert
          v-if="runMode === 'single' && execCase?.pre_case_stale"
          class="pre-stale-alert"
          type="warning"
          :closable="false"
          show-icon
          title="该用例绑定的前置用例曾被删除，执行链可能不完整；确认执行后本提醒不再出现"
        />
        <el-form-item
          label="执行环境"
          :error="runHost && !runHostValid ? '环境地址格式不正确（需 http(s):// 完整 URL，如 https://example.com）' : ''"
        >
          <el-select
            v-model="runHost"
            filterable
            allow-create
            default-first-option
            placeholder="选择或输入环境地址"
            style="width: 100%"
          >
            <el-option v-for="env in projectEnvs" :key="env" :label="env" :value="env" />
          </el-select>
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="closeDraft('run')">取消</el-button>
        <el-button type="warning" :loading="runLoading" :disabled="!runHostValid" @click="handleRunConfirm">确认执行</el-button>
      </template>
    </el-dialog>

    <!-- 录制对话框（v1.1 1.7.1 人工 / 2.5.1 AI，按 recordMode 区分） -->
    <el-dialog
      v-model="recordDialogVisible"
      class="case-work-dialog"
      :before-close="done => closeDraft('record', done)"
      :title="recordMode === 'ai' ? '开始 AI 录制' : '开始人工录制'"
      width="min(500px, calc(100vw - 24px))"
      :close-on-click-modal="false"
    >
      <el-alert type="info" :closable="false" show-icon style="margin-bottom: 16px">
        <template #title>
          <span v-if="recordMode === 'ai'">
            录制启动后会在服务端打开浏览器。操作完成后停止录制，系统将自动调用 AI 生成脚本。
          </span>
          <span v-else>
            在打开的浏览器中操作被测系统，步骤将自动记录。
          </span>
        </template>
      </el-alert>
      <el-form
        ref="recordFormRef"
        :model="recordForm"
        :rules="recordFormRules"
        label-position="top"
        scroll-to-error
      >
        <el-form-item label="会话名称" prop="name">
          <el-input v-model="recordForm.name" placeholder="如：登录流程录制" maxlength="100" />
        </el-form-item>
        <el-form-item label="目标环境" prop="host">
          <el-select
            v-model="recordForm.host"
            placeholder="请选择或输入环境地址"
            allow-create
            filterable
            default-first-option
            style="width: 100%"
          >
            <el-option v-for="env in projectEnvs" :key="env" :label="env" :value="env" />
          </el-select>
        </el-form-item>
        <el-collapse v-model="recordOptions" class="advanced-collapse">
          <el-collapse-item title="设备与录制选项" name="options">
            <!-- US-AGENT-03：执行设备（默认服务器本地；在线 Agent 可选，浏览器在对应设备打开） -->
            <el-form-item label="执行设备">
              <el-select
                v-model="recordForm.agent"
                clearable
                :placeholder="recordAgents.length ? '服务器本地（默认）' : '暂无在线 Agent'"
                :disabled="!recordAgents.length"
                style="width: 100%"
              >
                <el-option
                  v-for="agent in recordAgents"
                  :key="agent.id"
                  :label="recordAgentLabel(agent)"
                  :value="agent.id"
                />
              </el-select>
              <span class="form-hint">{{ recordDeviceHint }}</span>
            </el-form-item>
            <!-- US-AUTH-02 B1/BR-3：启动登录态（默认=该环境默认项，可改选/清空） -->
            <el-form-item label="启动登录态">
              <el-select
                v-model="recordForm.auth_profile"
                clearable
                placeholder="不注入（从登录页开始录制）"
                style="width: 100%"
              >
                <el-option
                  v-for="p in authOptionsForHost(recordForm.host)"
                  :key="p.id"
                  :label="`${p.name}${p.is_default ? ' [环境默认]' : ''}`"
                  :value="p.id"
                />
              </el-select>
              <span class="form-hint">选择后浏览器打开即已登录，从业务页直接开录，登录步骤不被录制</span>
            </el-form-item>
            <!-- US-RECORD-05：前置用例（录制前先跑前置，候选仅 is_pre_recordable；有序可调） -->
            <el-form-item label="前置用例">
              <div class="pre-case-config">
                <el-select
                  v-model="recordForm.pre_cases"
                  multiple
                  filterable
                  placeholder="选择同项目可录制用例（按列表顺序依次执行）"
                  style="width: 100%"
                >
                  <el-option
                    v-for="c in recordPreCaseOptions"
                    :key="c.id"
                    :label="c.name"
                    :value="c.id"
                  />
                </el-select>
                <div v-if="recordForm.pre_cases.length" class="pre-case-plan">
                  将依次执行：{{ recordPreCasePlanText }}
                </div>
                <div v-if="recordForm.pre_cases.length" class="pre-case-list">
                  <div v-for="(pid, idx) in recordForm.pre_cases" :key="pid" class="pre-case-item">
                    <span class="pre-case-order">{{ idx + 1 }}.</span>
                    <span class="pre-case-name">{{ preCaseName(pid) }}</span>
                    <span class="pre-case-duration">{{ recordPreCaseDurationText(pid) }}</span>
                    <el-button link type="primary" :disabled="idx === 0" @click="moveRecordPreCase(idx, -1)">上移</el-button>
                    <el-button
                      link
                      type="primary"
                      :disabled="idx === recordForm.pre_cases.length - 1"
                      @click="moveRecordPreCase(idx, 1)"
                    >下移</el-button>
                    <el-button link type="danger" @click="removeRecordPreCase(idx)">移除</el-button>
                  </div>
                  <div class="pre-case-total">合计预计耗时：{{ recordPreCaseTotalText }}</div>
                </div>
                <!-- US-RECORD-05：前置终点态优先于登录态（后端按此口径执行） -->
                <span
                  v-if="recordForm.pre_cases.length && recordForm.auth_profile"
                  class="form-hint pre-case-priority-hint"
                >前置终点态优先，登录态仅当前置未改变登录状态时保留</span>
                <!-- WP5 5.7：人工/AI 共用同一 Agent 与前置声明；门禁关闭时提示互斥，WP6 验收通过置 true 后消失 -->
                <span
                  v-if="recordAgentPreCaseConflict"
                  class="form-hint pre-case-agent-hint"
                >Agent 执行暂不支持前置链（后端仍返回 400）：请改用服务器本地，或移除前置用例</span>
                <span v-else class="form-hint">前置任一失败则本次录制不启动；仅可选择有来源会话且有步骤的用例</span>
              </div>
            </el-form-item>
            <!-- US-ENTRY-01 BR-1/BR-10：录制要素一次收集，保存为用例时透传属性 -->
            <el-form-item label="逐步截图">
              <el-switch v-model="recordForm.screenshot_all" />
              <span class="form-hint">执行时逐步记录截图（默认开，排查更直观）</span>
            </el-form-item>
            <!-- US-ENV-01 BR-3 会话级入口：预填项目级取值，单次覆盖 -->
            <el-form-item label="HTTPS 证书放行">
              <el-switch v-model="recordForm.ignore_https_errors" />
              <span class="form-hint">自签证书环境开启（预填项目级取值，仅本会话生效）</span>
            </el-form-item>
            <el-form-item label="重试次数" label-width="100px">
              <el-input-number v-model="recordForm.retry_count" :min="1" :max="5" />
            </el-form-item>
            <!-- US-ENV-02：会话级 viewport（创建后不可改，回放恒定取录制时取值） -->
            <el-form-item label="分辨率" label-width="100px" :error="recordViewportError">
              <el-input-number
                v-model="recordForm.viewport_width"
                :step="10"
                controls-position="right"
                style="width: 130px"
                placeholder="宽"
              />
              <span class="viewport-sep">×</span>
              <el-input-number
                v-model="recordForm.viewport_height"
                :step="10"
                controls-position="right"
                style="width: 130px"
                placeholder="高"
              />
              <div class="form-hint viewport-hint">
                录制与回放将保持一致分辨率；创建后不可修改，变更请重录
              </div>
            </el-form-item>
          </el-collapse-item>
        </el-collapse>
      </el-form>
      <template #footer>
        <el-button @click="closeDraft('record')">取消</el-button>
        <el-button
          type="primary"
          :loading="recordSubmitting"
          :disabled="!recordViewportValid || recordAgentPreCaseConflict"
          @click="handleStartRecord"
        >
          开始录制
        </el-button>
      </template>
    </el-dialog>

    <!-- US-AI-01：AI 生成步骤（意图 → 草稿审阅 → 转正跳会话页，不带 ?mode=ai） -->
    <AIStepsDialog
      v-model:visible="aiStepsDialogVisible"
      :project-id="projectId"
      :environments="projectEnvs"
      @confirmed="handleAIStepsConfirmed"
    />

    <!-- 重新录制对话框（US-ENTRY-02：迭代正门，继承用例属性 + 绑定本用例） -->
    <el-dialog
      v-model="rerecordDialogVisible"
      class="case-work-dialog"
      :before-close="done => closeDraft('rerecord', done)"
      :title="`重新录制：${rerecordTarget?.name || ''}`"
      width="min(500px, calc(100vw - 24px))"
      :close-on-click-modal="false"
    >
      <el-alert type="info" :closable="false" show-icon style="margin-bottom: 16px">
        <template #title>
          将开启新录制会话并绑定本用例；保存时直接覆盖本用例脚本，用例数不增、名称不变。
          逐步截图（{{ rerecordTarget?.screenshot_all ? '开启' : '关闭' }}）、
          重试次数（{{ rerecordTarget?.retry_counts }}）继承用例现值。
        </template>
      </el-alert>
      <el-form label-width="100px">
        <el-form-item
          label="目标环境"
          :error="rerecordHost && !rerecordHostValid ? '环境地址格式不正确（需 http(s):// 完整 URL）' : ''"
        >
          <el-select
            v-model="rerecordHost"
            placeholder="选择或输入环境地址"
            allow-create
            filterable
            default-first-option
            style="width: 100%"
          >
            <el-option v-for="env in projectEnvs" :key="env" :label="env" :value="env" />
          </el-select>
        </el-form-item>
        <!-- US-ENV-01：预填来源会话取值 ?? 项目级取值 -->
        <el-form-item label="HTTPS 证书放行">
          <el-switch v-model="rerecordIgnoreHttpsErrors" />
          <span class="form-hint">自签证书环境开启（仅本次重录会话生效）</span>
        </el-form-item>
        <!-- US-AUTH-02 B2：重录同享启动登录态（默认=用例覆盖 ?? 环境默认） -->
        <el-form-item label="启动登录态">
          <el-select
            v-model="rerecordAuthProfile"
            clearable
            placeholder="不注入（从登录页开始录制）"
            style="width: 100%"
          >
            <el-option
              v-for="p in authOptionsForHost(rerecordHost)"
              :key="p.id"
              :label="`${p.name}${p.is_default ? ' [环境默认]' : ''}`"
              :value="p.id"
            />
          </el-select>
        </el-form-item>
        <!-- US-RECORD-05：重录自动继承用例前置绑定，此处只读展示（后端继承，无需重复提交） -->
        <el-form-item v-if="rerecordPreCaseText" label="前置用例">
          <div class="pre-case-config">
            <div class="pre-case-plan">将依次执行：{{ rerecordPreCaseText }}</div>
            <span class="form-hint">重录会话自动继承该用例前置绑定，保存时沿用，无需在此修改</span>
          </div>
        </el-form-item>
        <!-- US-ENV-02 审核：「变更请重录」落到实处——默认继承用例视口，勾选才可改 -->
        <el-form-item label="分辨率">
          <div style="width: 100%">
            <el-checkbox v-model="rerecordViewportOverride">本次修改分辨率</el-checkbox>
            <div v-if="rerecordViewportOverride" style="margin-top: 6px">
              <el-input-number
                v-model="rerecordViewportWidth"
                :step="10"
                controls-position="right"
                style="width: 130px"
                placeholder="宽"
              />
              <span class="viewport-sep">×</span>
              <el-input-number
                v-model="rerecordViewportHeight"
                :step="10"
                controls-position="right"
                style="width: 130px"
                placeholder="高"
              />
            </div>
            <div class="form-hint">
              {{ rerecordViewportOverride
                ? '新会话将按此分辨率录制，回放恒定取录制时取值'
                : `默认继承用例录制分辨率（${rerecordViewportText}）` }}
            </div>
            <div v-if="rerecordViewportOverride && rerecordViewportError" class="form-hint" style="color: var(--el-color-danger)">
              {{ rerecordViewportError }}
            </div>
          </div>
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="closeDraft('rerecord')">取消</el-button>
        <el-button
          type="primary"
          :loading="rerecordSubmitting"
          :disabled="!rerecordHostValid || (rerecordViewportOverride && !!rerecordViewportError)"
          @click="handleRerecordConfirm"
        >
          开始录制
        </el-button>
      </template>
    </el-dialog>
  </div>
</template>

<script setup>
import { computed, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import { useCompactRows } from './useCompactRows'
import { onBeforeRouteLeave, useRoute, useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import { ArrowDown, ChatLineSquare, Plus, Search, VideoCamera, VideoPlay, MagicStick } from '@element-plus/icons-vue'
import dayjs from 'dayjs'

import AIStepsDialog from '@/components/ui-auto/AIStepsDialog.vue'
import { useUserStore } from '@/stores/user'
import { isValidHost } from '@/utils/validators'
import { getListPref, setListPref } from '@/utils/listPrefs'  // #64：本页偏好持久化（localStorage）
import { createCase, createRecordSession, deleteCase, getAuthProfiles, getCases, getRecordSession, getRecordSteps, rerecordCase, updateCase, uploadScript, ackPreCaseStale } from '@/api/uiAuto'
import { listAgents } from '@/api/agent'
import { runCase, runBatch, getRunStatus, getAIProviders } from '@/api/uiAuto'
import { getProjectMeta } from '@/api/project'
import { usePageLifecycle } from '@/composables/usePageLifecycle'
import { useShellStore } from '@/stores/shell'
import { useRecordOperation } from './composables/useRecordOperation'

const route = useRoute()
const router = useRouter()
const projectId = computed(() => parseInt(route.params.projectId))
const shellStore = useShellStore()

const life = usePageLifecycle()

// 录制创建编排（#128 D1 批二）：operation_id 生成/指纹 409 换 id 重交/离页补偿；
// 迟到 201 禁路由（pageLeft 驱动）。表单编辑换新 operation 的 watch 见下方录制表单区。
const recordOp = useRecordOperation()
onBeforeRouteLeave(() => {
  recordOp.handleLeave()  // 离页补偿（local 已回包）；未回包交服务端截止扫描
})
onBeforeUnmount(() => {
  recordOp.handleLeave()
})

const goSessionList = () => {
  router.push(`/ui-auto/projects/${projectId.value}/record-sessions`)
}

// US-ENTRY-01 AC-4：用例 → 来源会话跳转
const goRecordSession = (sessionId) => {
  router.push(`/ui-auto/projects/${projectId.value}/record-sessions/${sessionId}`)
}

const caseList = ref([])
const loading = ref(false)
// #64：pageSize/搜索词从本页偏好恢复，变化时写回（localStorage，重挂载生效）
const searchKeyword = ref(getListPref('cases', `keyword:${projectId.value}`, ''))  // #64 P3：搜索词按项目隔离
const pagination = reactive({ page: 1, pageSize: getListPref('cases', 'pageSize', 10), total: 0 })
watch(searchKeyword, (v) => setListPref('cases', `keyword:${projectId.value}`, v))

const showDialog = ref(false)
const dialogMode = ref('create')
const submitting = ref(false)
const formRef = ref(null)
const formData = reactive({
  id: null,
  name: '',
  retry_counts: 1,
  join_concurrency: false,
  join_monitor: false,
  screenshot_all: false,
  auth_mode: 'inherit',
  auth_profile: null,
  pre_cases: [],  // US-REUSE-01：有序前置用例 id 列表
  export_session_state: false,  // #41：前置执行后导出会话登录态（仅前置非空时可用）
  data_sheet: [], // US-REUSE-02：数据驱动参数表（[{列名: 值}, ...]，行上限 50）
})

const formRules = {
  name: [{ required: true, message: '请输入用例名称', trigger: 'blur' }],
}
const handleAuthModeChange = (mode) => {
  if (mode !== 'profile') formData.auth_profile = null
}

// 搜索防抖
let searchTimer = null
const handleSearch = () => {
  clearTimeout(searchTimer)
  searchTimer = setTimeout(() => {
    pagination.page = 1
    fetchCases()
  }, 300)
}
life.onDispose(() => clearTimeout(searchTimer))

// #64：每页条数变化写回本页偏好（v-model 已同步 pagination.pageSize）
const handleSizeChange = (size) => {
  setListPref('cases', 'pageSize', size)
  fetchCases()
}

const fetchCases = async () => {
  const gen = life.begin()
  const { signal } = life.newController()
  loading.value = true
  try {
    const res = await getCases(projectId.value, {
      page: pagination.page,
      page_size: pagination.pageSize,
      keyword: searchKeyword.value || undefined,
    }, { signal })
    if (life.isStale(gen)) return
    caseList.value = res.data.results || []
    pagination.total = res.data.total || 0
    // BUG-017 状态列持久化：DB 最近 run 回填内存态；queued/running 的活动 run 续上轮询
    for (const row of caseList.value) {
      if (row.last_run_status) runStatusMap[row.id] = row.last_run_status
      if (['queued', 'running'].includes(row.last_run_status) && row.last_run_id && !pollTimers[row.last_run_id]) {
        startPolling(row.last_run_id, row.id)
        runStatusMap[row.id] = row.last_run_status  // startPolling 会先置 queued，恢复为 DB 实际状态
      }
    }
  } catch (error) {
    if (life.isStale(gen)) return
    if (!error?.__handled) ElMessage.error('获取用例列表失败')
  } finally {
    if (!life.isStale(gen)) loading.value = false
  }
}

const openCreateDialog = () => {
  dialogMode.value = 'create'
  Object.assign(formData, {
    id: null, name: '', retry_counts: 1, join_concurrency: false,
    join_monitor: false, screenshot_all: false, auth_mode: 'inherit', auth_profile: null, pre_cases: [],
    export_session_state: false,
    data_sheet: [],
  })
  editPreCaseItems.value = []  // #74：新建无已存前置条目
  resetSheetState()  // US-REUSE-02：手建无来源会话，参数列从空起步（手输补列）
  fetchCaseOptions()  // US-REUSE-01：前置用例候选
  showDialog.value = true
}

const openEditDialog = async (row) => {
  dialogMode.value = 'edit'
  Object.assign(formData, {
    id: row.id,
    name: row.name,
    retry_counts: row.retry_counts,
    join_concurrency: row.join_concurrency,
    join_monitor: row.join_monitor,
    screenshot_all: row.screenshot_all ?? false,
    auth_mode: row.auth_mode || (row.auth_profile ? 'profile' : 'inherit'),
    auth_profile: row.auth_profile ?? null,
    pre_cases: [...(row.pre_cases || [])],  // US-REUSE-01：回填已绑前置（保序）
    export_session_state: row.export_session_state ?? false,  // #41：回填导出开关
    data_sheet: (row.data_sheet || []).map((r) => ({ ...r })),  // US-REUSE-02：回填已存数据表
  })
  editPreCaseItems.value = row.pre_case_items || []  // #74：已存前置的名称/耗时条目
  // US-REUSE-02：参数列=已存数据行键 ∪ 来源会话标记的 param_name 集合
  resetSheetState()
  for (const r of formData.data_sheet) {
    for (const k of Object.keys(r)) if (!sheetColumns.value.includes(k)) sheetColumns.value.push(k)
  }
  await fetchSheetColumns(row)
  fetchCaseOptions()
  // #126：打开编辑对话框即展示前置绑定区，视为知情 → 清软失效标记（失败不阻塞编辑）
  if (row.pre_case_stale) {
    try {
      await ackPreCaseStale(row.id)
      row.pre_case_stale = false
    } catch (e) {
      // 拦截器统一提示；保留标记可重试
    }
  }
  showDialog.value = true
}

// ---- 前置用例（US-REUSE-01：同项目有序绑定，一层无环由后端校验） ----
const caseOptions = ref([])  // 同项目用例候选（前置绑定数据源）
const fetchCaseOptions = async () => {
  try {
    const res = await getCases(projectId.value, { page_size: 500 })
    caseOptions.value = res.data.results || []
  } catch (e) { /* 候选拉取失败：保留空候选，不阻塞对话框 */ }
}
// 编辑态排除自身（BR-3：不含自身，后端同口径校验）
const preCaseOptions = computed(() => caseOptions.value.filter((c) => c.id !== formData.id))
const preCaseName = (id) => caseOptions.value.find((c) => c.id === id)?.name || `用例 #${id}`

// ---- #74 前置链路可视：名称 + 最近一次成功耗时 ----
// 编辑行自带的 pre_case_items（已绑前置条目）为主数据源；候选列表各用例的
// pre_case_items 作补充（新勾选的前置若在别处被绑过也能拿到耗时）
const editPreCaseItems = ref([])
const preCaseMeta = computed(() => {
  const map = {}
  for (const c of caseOptions.value) {
    for (const it of c.pre_case_items || []) {
      if (map[it.id] === undefined) map[it.id] = it
    }
  }
  for (const it of editPreCaseItems.value) map[it.id] = it
  return map
})
// 耗时格式化：约 xs（<1 分）/ 约 x.x 分；无成功记录显示「无记录」
const formatDuration = (ms) => {
  if (ms === null || ms === undefined) return '无记录'
  if (ms < 60000) return `约 ${Math.max(1, Math.round(ms / 1000))}s`
  return `约 ${Math.round(ms / 6000) / 10} 分`
}
const preCaseDurationText = (id) => {
  const item = preCaseMeta.value[id]
  if (item) return formatDuration(item.last_duration_ms)
  // 新勾选、不在本行 pre_case_items 里的前置：从用例选项行自身的 last_duration_ms 取
  const opt = caseOptions.value.find((c) => c.id === id)
  return formatDuration(opt ? opt.last_duration_ms : null)
}
// 执行计划汇总：前置A → 前置B → 本用例（编辑对话框 + 执行确认同口径）
const preCasePlanText = computed(() =>
  [...formData.pre_cases.map(preCaseName), formData.name || '本用例'].join(' → '))

const movePreCase = (idx, dir) => {
  const arr = formData.pre_cases
  const target = idx + dir
  if (target < 0 || target >= arr.length) return
  ;[arr[idx], arr[target]] = [arr[target], arr[idx]]
}
const removePreCase = (idx) => {
  formData.pre_cases.splice(idx, 1)
}

// ---- 数据表（US-REUSE-02：数据驱动参数化；参数列=来源会话标记集合，可手输补列） ----
const SHEET_MAX_ROWS = 50
const sheetColumns = ref([])   // 参数列名（有序）
const newColumnName = ref('')
const dataSheetHint = '参数列自动取来源会话的「标记为参数」集合，取不到可手输补列；每行一组数据，执行时逐组渲染 {{param.列名}}，留空 = 单跑（行上限 50）；跳过列写作「跳过.标签名=true」'

const resetSheetState = () => {
  sheetColumns.value = []
  newColumnName.value = ''
}

// 参数列取数：该用例来源会话标记的 param_name 集合（无来源会话/拉取失败 → 保留现列，手输兜底）
const fetchSheetColumns = async (row) => {
  if (!row?.source_session_id) return
  try {
    const res = await getRecordSteps(row.source_session_id)
    const names = (res.data.results || []).map((s) => (s.extra || {}).param_name).filter(Boolean)
    for (const n of new Set(names)) {
      if (!sheetColumns.value.includes(n)) sheetColumns.value.push(n)
    }
  } catch (e) { /* 会话已删/无权限：手输补列兜底，不阻塞对话框 */ }
}

// #87 收窄（审核 P1 放宽）：列名与执行端占位匹配 [^}]+ 同口径——非空且不含
// {}、空白、控制字符即合法（中文参数名「账号」合法；录制端 param_name 同口径不冲突）
const SHEET_COL_INVALID_RE = /[{}\s\x00-\x1f\x7f]/

const addSheetColumn = () => {
  const name = newColumnName.value.trim()
  if (!name) return
  if (SHEET_COL_INVALID_RE.test(name)) {
    ElMessage.error('列名不能包含 {}、空格等空白或控制字符')
    return
  }
  if (sheetColumns.value.includes(name)) {
    ElMessage.warning('参数列已存在')
    return
  }
  sheetColumns.value.push(name)
  for (const r of formData.data_sheet) if (!(name in r)) r[name] = ''
  newColumnName.value = ''
}

// #80：删列二次确认——该列在任一数据行有非空值时先确认（取消不动；列全空直删）
const removeSheetColumn = async (col) => {
  const affected = formData.data_sheet.filter((r) => (r[col] ?? '') !== '').length
  if (affected > 0) {
    try {
      await ElMessageBox.confirm(
        `删除参数列「${col}」将清空该列在 ${affected} 行数据中的全部值，确定删除？`,
        '警告',
        { confirmButtonClass: 'ui-danger-confirm', confirmButtonText: '删除用例', closeOnClickModal: false, cancelButtonText: '取消', type: 'warning' },
      )
    } catch {
      return  // 取消：列与数据保留
    }
  }
  sheetColumns.value = sheetColumns.value.filter((c) => c !== col)
  for (const r of formData.data_sheet) delete r[col]
}

const addSheetRow = () => {
  if (formData.data_sheet.length >= SHEET_MAX_ROWS) {
    ElMessage.warning(`数据表最多 ${SHEET_MAX_ROWS} 行`)
    return
  }
  const row = {}
  for (const c of sheetColumns.value) row[c] = ''
  formData.data_sheet.push(row)
}

const removeSheetRow = (idx) => {
  formData.data_sheet.splice(idx, 1)
}

// ---- #75 数据表批量：粘贴多行（Excel TSV）/ 导出 CSV ----
const pasteDialogVisible = ref(false)
const pasteText = ref('')

// TSV 网格解析：tab 分列、\n 分行；支持 Excel 引号包裹单元格
// （"..." 内嵌 tab/换行保留、"" 转义为 "，#75 P3）
const parseTsvGrid = (text) => {
  const rows = []
  let row = []
  let cell = ''
  let inQuotes = false
  const pushCell = () => { row.push(cell.trim()); cell = '' }
  const pushRow = () => { pushCell(); rows.push(row); row = [] }
  for (let i = 0; i < text.length; i += 1) {
    const c = text[i]
    if (inQuotes) {
      if (c === '"') {
        if (text[i + 1] === '"') { cell += '"'; i += 1 } else { inQuotes = false }
      } else { cell += c }
      continue
    }
    if (c === '"' && cell.trim() === '') { inQuotes = true; cell = ''; continue }
    if (c === '\t') { pushCell(); continue }
    if (c === '\n') { pushRow(); continue }
    if (c === '\r') { continue }
    cell += c
  }
  pushRow()
  return rows.filter((r) => r.some((c) => c !== ''))
}

const openPasteDialog = () => {
  pasteText.value = ''
  pasteDialogVisible.value = true
}

// TSV 解析并追加：tab 分列、换行分行（兼容 \r\n，空行忽略，单元格去首尾空白）；
// 首行与参数列完全同名（顺序无关、无重名）→ 表头映射，否则全部行当数据、按列顺序映射；
// 超出参数列的部分丢弃，触碰 SHEET_MAX_ROWS 截断
const importPasteRows = () => {
  const grid = parseTsvGrid(pasteText.value)
  if (!grid.length) {
    ElMessage.warning('未解析到有效数据行')
    return
  }
  const cols = sheetColumns.value
  const first = grid[0]
  const headerMatch = first.length === cols.length
    && new Set(first).size === first.length
    && first.every((c) => cols.includes(c))
  const order = headerMatch ? first : cols
  const dataRows = headerMatch ? grid.slice(1) : grid
  if (!dataRows.length) {
    ElMessage.warning('仅识别到表头行，无数据可导入')
    return
  }
  const extraCols = Math.max(0, ...dataRows.map((r) => r.length - order.length))
  const capacity = Math.max(SHEET_MAX_ROWS - formData.data_sheet.length, 0)
  const accepted = dataRows.slice(0, capacity)
  for (const cells of accepted) {
    const row = {}
    for (const c of cols) row[c] = ''
    order.forEach((col, i) => { row[col] = cells[i] ?? '' })
    formData.data_sheet.push(row)
  }
  const dropped = dataRows.length - accepted.length
  let msg = `已导入 ${accepted.length} 行`
  if (extraCols) msg += `，已忽略 ${extraCols} 列`
  if (dropped) msg += `，已达 ${SHEET_MAX_ROWS} 行上限，截断 ${dropped} 行`
  ElMessage[dropped ? 'warning' : 'success'](msg)
  pasteDialogVisible.value = false
}

// RFC4180：含逗号/引号/换行的值双引号包裹、内部引号双写；行尾 \r\n；带 BOM 便于 Excel 直开不乱码
const csvEscape = (v) => {
  const s = String(v ?? '')
  return /[",\r\n]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s
}

const exportSheetCsv = () => {
  if (!formData.data_sheet.length) return
  const cols = sheetColumns.value
  const lines = [cols.map(csvEscape).join(',')]
  for (const r of formData.data_sheet) {
    lines.push(cols.map((c) => csvEscape(r[c])).join(','))
  }
  const blob = new Blob(['\ufeff' + lines.join('\r\n')], { type: 'text/csv;charset=utf-8' })
  const url = URL.createObjectURL(blob)
  const a = document.createElement('a')
  a.href = url
  a.download = `数据表_${formData.name || '未命名'}.csv`
  document.body.appendChild(a)
  a.click()
  document.body.removeChild(a)
  URL.revokeObjectURL(url)
}

const handleSubmit = async () => {
  try {
    await formRef.value.validate()
    submitting.value = true
    const payload = {
      name: formData.name,
      retry_counts: formData.retry_counts,
      join_concurrency: formData.join_concurrency,
      join_monitor: formData.join_monitor,
      screenshot_all: formData.screenshot_all,
      auth_mode: formData.auth_mode,
      auth_profile: formData.auth_profile ?? null,
      pre_cases: [...formData.pre_cases],  // US-REUSE-01：有序前置绑定（空数组=解绑全部）
      export_session_state: formData.export_session_state,  // #41：前置执行后导出会话登录态
      // US-REUSE-02：数据表随保存入 payload（按当前参数列对齐，缺列补空串；后端 50 行 400 兜底）
      data_sheet: formData.data_sheet.map((r) => {
        const row = {}
        for (const c of sheetColumns.value) row[c] = r[c] ?? ''
        return row
      }),
    }
    if (dialogMode.value === 'create') {
      await createCase(projectId.value, payload)
      ElMessage.success('用例创建成功')
    } else {
      await updateCase(formData.id, payload)
      ElMessage.success('用例更新成功')
    }
    showDialog.value = false
    fetchCases()
  } catch (error) {
    if (error !== 'cancel' && !error?.__handled) {
      ElMessage.error(error.message || '操作失败')
    }
  } finally {
    submitting.value = false
  }
}

const handleDelete = (row) => {
  ElMessageBox.confirm('删除后无法恢复此用例。', `删除用例「${row.name}」？`, {
    confirmButtonClass: 'ui-danger-confirm', confirmButtonText: '删除用例', closeOnClickModal: false,
    cancelButtonText: '取消',
    type: 'warning',
  })
    .then(async () => {
      try {
        await deleteCase(row.id)
        ElMessage.success('删除成功')
        fetchCases()
      } catch (error) {
        // US-REUSE-01：被其他用例绑定为前置（400 + bound_count）→ 二次确认后 force 强删并自动解绑
        const errData = error?.response?.data?.data ?? error?.response?.data ?? {}
        const boundCount = errData.bound_count
        if (error?.response?.status === 400 && boundCount > 0) {
          // #85 收窄：确认框列出受影响用例名单，超 5 个折叠为「等 N 个用例」（基数取 boundCount 与后端口径一致）
          const names = (errData.bound_cases || []).map((c) => `「${c.name}」`)
          const nameList = boundCount > 5 ? `${names.slice(0, 5).join('、')} 等 ${boundCount} 个用例` : names.join('、')
          try {
            await ElMessageBox.confirm(
              `该用例被 ${boundCount} 个用例绑定为前置${nameList ? `：${nameList}` : ''}，删除后自动解除绑定`,
              `删除用例「${row.name}」并解除绑定？`,
              { confirmButtonClass: 'ui-danger-confirm', confirmButtonText: '删除用例', closeOnClickModal: false, cancelButtonText: '取消', type: 'warning' },
            )
          } catch {
            return  // 取消强删：保留用例与绑定
          }
          try {
            await deleteCase(row.id, { force: 1 })
            ElMessage.success('删除成功')
            fetchCases()
          } catch (e) {
            if (!e?.__handled) ElMessage.error(e.message || '删除失败')
          }
          return
        }
        if (!error?.__handled) ElMessage.error(error.message || '删除失败')
      }
    })
    .catch(() => {})
}

// ===================== 上传脚本 =====================
const uploadDialogVisible = ref(false)
const currentCase = ref(null)
const uploadFile = ref(null)
// el-dialog 关闭不销毁内容，el-upload 内部列表会残留上一用例的文件；
// 改由 v-model 接管并在每次打开时清空，避免把别的脚本传到当前用例
const uploadFileList = ref([])
const uploadLoading = ref(false)

const openUploadDialog = (row) => {
  currentCase.value = row
  uploadFile.value = null
  uploadFileList.value = []
  uploadDialogVisible.value = true
}

const handleFileChange = (file) => {
  uploadFile.value = file.raw
}

const handleUpload = async () => {
  if (!uploadFile.value) {
    ElMessage.warning('请选择文件')
    return
  }
  uploadLoading.value = true
  try {
    await uploadScript(currentCase.value.id, uploadFile.value)
    ElMessage.success('上传成功')
    uploadDialogVisible.value = false
    fetchCases()  // 刷新列表
  } catch (error) {
    if (!error?.__handled) ElMessage.error(error.message || '上传失败')
  } finally {
    uploadLoading.value = false
  }
}

const formatDate = (date) => dayjs(date).format('YYYY-MM-DD HH:mm:ss')

// ===================== 执行引擎集成（P4-H4） =====================
const runDialogVisible = ref(false)
const runMode = ref('single')  // single | batch
const execCase = ref(null)
const runHost = ref('')
const runLoading = ref(false)
const projectEnvs = ref([])
const projectIgnoreHttpsErrors = ref(false)  // US-ENV-01：项目级取值（会话/重录表单预填来源）
const runStatusMap = reactive({})  // caseId → status
const pollTimers = {}              // runId → timer
const pollFailCounts = {}          // runId → 连续失败次数（成功一次即清零）

// BUG-023：环境地址格式校验（共享口径见 utils/validators）
const runHostValid = computed(() => isValidHost(runHost.value))

// US-REUSE-01：blocked（前置失败未执行本用例）同为终态，轮询须收停
const TERMINAL = ['success', 'failed', 'timeout', 'blocked']
const statusLabel = (s) => ({ queued: '排队中', running: '执行中', success: '成功', failed: '失败', timeout: '超时', blocked: '前置失败' }[s] || s)
const statusTagType = (s) => ({ queued: 'info', running: 'warning', success: 'success', failed: 'danger', timeout: 'danger', blocked: 'danger' }[s] || 'info')

const openRunDialog = (mode, row = null) => {
  runMode.value = mode
  execCase.value = row
  runHost.value = projectEnvs.value[0] || ''
  runDialogVisible.value = true
}

// #74：执行确认计划文案——单个执行且绑前置时透出「前置A → 前置B → 本用例」
// 名称取列表行自带的 pre_case_items（后端按 pre_cases id 序透出，无需再拉候选）
const runPlanText = computed(() => {
  if (runMode.value !== 'single' || !execCase.value) return ''
  const items = execCase.value.pre_case_items || []
  if (!items.length) return ''
  return `将依次执行：${[...items.map((it) => it.name), execCase.value.name].join(' → ')}`
})

// 轮询单个运行直到终态；silent 抖动不打扰，404 立即停表对账，其它错误连续 ≥3 次才判追踪中断
const MAX_POLL_FAILS = 3
const stopPolling = (runId) => {
  clearInterval(pollTimers[runId])
  delete pollTimers[runId]
  delete pollFailCounts[runId]
}

const startPolling = (runId, caseId) => {
  if (caseId) runStatusMap[caseId] = 'queued'
  pollFailCounts[runId] = 0
  let lastCaseId = caseId  // 批量模式 caseId 为 null，由成功响应的 case 字段回填
  pollTimers[runId] = setInterval(async () => {
    // 卸载后定时器可能已排队进入本轮：先停表再退出，不越过卸载写状态
    if (life.isDisposed()) {
      stopPolling(runId)
      return
    }
    try {
      // silent：抖动 1-2 次不弹全局 toast，由下方计数容错收口
      const res = await getRunStatus(runId, { silent: true })
      if (life.isDisposed()) return
      pollFailCounts[runId] = 0
      // 批量模式下 caseId 为 null，用报告里的 case 字段回填
      const cid = caseId ?? res.data.case
      lastCaseId = cid ?? lastCaseId
      if (cid) runStatusMap[cid] = res.data.status
      if (TERMINAL.includes(res.data.status)) {
        stopPolling(runId)
        ElMessage({
          type: res.data.status === 'success' ? 'success' : 'error',
          message: `用例执行${statusLabel(res.data.status)}`,
        })
        fetchCases()
      }
    } catch (err) {
      if (life.isDisposed()) return
      // 404：run 已被删/不存在——立即停表 + 列表对账，不计入失败次数、不弹错
      if (err?.response?.status === 404) {
        stopPolling(runId)
        fetchCases()
        return
      }
      pollFailCounts[runId] += 1
      if (pollFailCounts[runId] >= MAX_POLL_FAILS) {
        stopPolling(runId)
        // 以 DB 真实状态对账（run 可能已 success），不本地误标 failed
        fetchCases()
        ElMessage.error('状态追踪中断，已为您刷新列表')
      }
    }
  }, 2000)
}

const handleRunConfirm = async () => {
  if (!runHost.value) {
    ElMessage.warning('请选择或输入环境地址')
    return
  }
  if (!runHostValid.value) {
    ElMessage.warning('环境地址格式不正确（需 http(s):// 完整 URL）')
    return
  }
  runLoading.value = true
  try {
    if (runMode.value === 'single') {
      const res = await runCase(execCase.value.id, runHost.value)
      ElMessage.success('任务已提交')
      startPolling(res.data.run_id, execCase.value.id)
      // #126：执行确认即清标（后端已清），刷新列表移除「前置曾失效」标记
      execCase.value.pre_case_stale = false
      fetchCases()
    } else {
      const res = await runBatch(projectId.value, runHost.value)
      ElMessage.success(`已提交 ${res.data.run_ids.length} 个任务`)
      // 批量：每个 runId 独立轮询（run_id → case 映射用报告数据里的 case 字段回填）
      res.data.run_ids.forEach((id) => startPolling(id, null))
    }
    runDialogVisible.value = false
  } catch (error) {
    // 409 幂等冲突等由拦截器提示
  } finally {
    runLoading.value = false
  }
}

// 组件卸载时清理所有轮询定时器（与搜索防抖同走页面生命周期收口）
life.onDispose(() => {
  Object.values(pollTimers).forEach(clearInterval)
})

// ---- 录制（v1.1 1.7.1 人工 / 2.5.1 AI） ----

const recordDialogVisible = ref(false)
const recordOptions = ref([])
const recordSubmitting = ref(false)
const recordFormRef = ref(null)
const recordForm = reactive({
  name: '', host: '', screenshot_all: true, retry_count: 1, ignore_https_errors: false, auth_profile: null,
  agent: null,  // US-AGENT-03：执行设备（null=服务器本地）
  pre_cases: [],  // US-RECORD-05：录制前先跑的前置用例 id（有序）
  viewport_width: 1280, viewport_height: 720,  // US-ENV-02：录制分辨率（默认 1280x720，创建后不可改）
})
const recordMode = ref('manual')  // 'manual' | 'ai'

// US-AGENT-03：项目内在线 Agent（执行设备候选；无可用时仍可服务器本地录制）
const recordAgents = ref([])
const recordAgentLabel = (agent) => (
  agent.host_info?.device_name ? `${agent.name}（${agent.host_info.device_name}）` : agent.name
)
const recordDeviceHint = computed(() => {
  if (recordForm.agent) return '浏览器将在所选设备上打开，录制步骤实时回传'
  return recordAgents.value.length ? '默认使用服务器本地浏览器' : '暂无在线 Agent，仍可使用服务器本地录制'
})

// US-RECORD-05：录制对话框前置候选——仅 is_pre_recordable（有来源会话且有步骤）
const recordPreCaseOptions = computed(() => caseOptions.value.filter((c) => c.is_pre_recordable))
const recordPreCaseMeta = computed(() => {
  const map = {}
  for (const c of caseOptions.value) {
    for (const it of c.pre_case_items || []) if (map[it.id] === undefined) map[it.id] = it
  }
  return map
})
const recordPreCaseDuration = (pid) => {
  const item = recordPreCaseMeta.value[pid]
  if (item) return item.last_duration_ms
  const opt = caseOptions.value.find((c) => c.id === pid)
  return opt ? opt.last_duration_ms : null
}
const recordPreCaseDurationText = (pid) => formatDuration(recordPreCaseDuration(pid))
const recordPreCaseTotalText = computed(() => {
  const ids = recordForm.pre_cases
  if (!ids.length) return '无记录'
  const known = ids.map(recordPreCaseDuration).filter((ms) => ms !== null && ms !== undefined)
  if (!known.length) return '无历史记录'
  const missing = ids.length - known.length
  return `${formatDuration(known.reduce((a, b) => a + b, 0))}${missing ? `（${missing} 项无记录）` : ''}`
})
const recordPreCasePlanText = computed(() =>
  [...recordForm.pre_cases.map(preCaseName), recordForm.name || '本用例'].join(' → '))
// US-RECORD-05/WP5 5.7：人工与 AI 共用同一「执行设备 + 前置用例」声明。
// WP6 唯一前端开通点（任务书 0.2：WP6 本机端到端验收全部满足后才放开，当前保持
// 关闭）：与后端 recorder_views.AGENT_PRE_CHAIN_ENABLED 同口径，两侧缺一不可；
// 置 true 放行 Agent＋前置同时提交，置 false 恢复互斥提示与提交禁用。
const AGENT_PRE_CASE_ENABLED = false
const recordAgentPreCaseConflict = computed(() => !AGENT_PRE_CASE_ENABLED
  && !!(recordForm.agent && recordForm.pre_cases.length))
const moveRecordPreCase = (idx, dir) => {
  const arr = recordForm.pre_cases
  const target = idx + dir
  if (target < 0 || target >= arr.length) return
  ;[arr[idx], arr[target]] = [arr[target], arr[idx]]
}
const removeRecordPreCase = (idx) => recordForm.pre_cases.splice(idx, 1)
const fetchRecordAgents = async () => {
  try {
    const res = await listAgents(projectId.value, { page_size: 100 }, { silent: true })
    recordAgents.value = (res.data?.results || []).filter((agent) => agent.status === 'online')
  } catch {
    recordAgents.value = []  // 拉取失败按无 Agent 处理，不阻塞本地录制
  }
}

// AI Provider 可用性（2.5.1：不可用则按钮置灰 + tooltip 原因）
const aiAvailable = ref(false)
const aiReason = ref('')

// #73：AI 不可用引导——管理员可跳 AI Provider 设置页；非管理员仅提示需管理员配置
const userStore = useUserStore()
const isStaff = computed(() => !!userStore.user?.is_staff)
const goAISettings = () => {
  router.push('/settings/ai-provider')
}

const checkAIProvider = async () => {
  try {
    const res = await getAIProviders()
    const providers = res.data.providers || []
    const current = res.data.current || {}
    const currentProvider = providers.find((p) => p.name === current.current_provider)
    if (currentProvider && currentProvider.available && current.model) {
      aiAvailable.value = true
      aiReason.value = ''
    } else {
      aiAvailable.value = false
      aiReason.value = currentProvider?.reason || '当前 Provider 不可用或模型未配置'
    }
  } catch {
    aiAvailable.value = false
    aiReason.value = '无法获取 AI Provider 状态'
  }
}

const recordFormRules = {
  name: [{ required: true, message: '请输入会话名称', trigger: 'blur' }],
  host: [{ required: true, message: '请选择或输入目标环境', trigger: 'change' }],
}

// US-ENV-02：viewport 即时校验（与后端同口径：宽 320~3840、高 240~2160 整数）
const recordViewportError = computed(() => {
  const w = recordForm.viewport_width
  const h = recordForm.viewport_height
  if (!Number.isInteger(w) || w < 320 || w > 3840) return '宽度需为 320~3840 的整数'
  if (!Number.isInteger(h) || h < 240 || h > 2160) return '高度需为 240~2160 的整数'
  return ''
})
const recordViewportValid = computed(() => recordViewportError.value === '')

// ---- AI 生成步骤（US-AI-01：意图 → 草稿审阅 → 转正跳会话页） ----
const aiStepsDialogVisible = ref(false)

// 转正成功：跳会话页（非录制链路，不带 ?mode=ai）
const handleAIStepsConfirmed = (sessionId) => {
  aiStepsDialogVisible.value = false
  router.push(`/ui-auto/projects/${projectId.value}/record-sessions/${sessionId}`)
}

const openRecordDialog = (mode = 'manual') => {
  recordMode.value = mode
  recordOptions.value = []
  recordForm.name = ''
  recordForm.host = projectEnvs.value.length > 0 ? projectEnvs.value[0] : ''
  recordForm.screenshot_all = true
  recordForm.retry_count = 1
  recordForm.ignore_https_errors = projectIgnoreHttpsErrors.value  // US-ENV-01：预填项目级取值
  recordForm.auth_profile = defaultAuthForHost(recordForm.host)  // US-AUTH-02 BR-3：默认=环境默认
  recordForm.viewport_width = 1280   // US-ENV-02：默认分辨率
  recordForm.viewport_height = 720
  recordForm.agent = null  // US-AGENT-03：默认服务器本地
  recordForm.pre_cases = []  // US-RECORD-05：默认不跑前置
  fetchRecordAgents()
  fetchCaseOptions()  // US-RECORD-05：前置候选（含 is_pre_recordable 标记）
  recordDialogVisible.value = true
}

// 「高级 ▾」下拉命令（BR-7：手建用例降级入口）
const compact = useCompactRows()
function rowAction(command, row) {
  if (command === 'run') openRunDialog('single', row)
  if (command === 'edit') openEditDialog(row)
  if (command === 'record') openRerecordDialog(row)
  if (command === 'upload') openUploadDialog(row)
  if (command === 'delete') handleDelete(row)
}

const handleAdvancedCommand = (cmd) => {
  if (cmd === 'create') openCreateDialog()
}

const handleStartRecord = async () => {
  try {
    await recordFormRef.value.validate()
  } catch {
    return
  }
  if (!recordViewportValid.value) return  // US-ENV-02：非法分辨率兜底拦截（按钮已禁用，双保险）
  if (recordAgentPreCaseConflict.value) {  // US-RECORD-05/WP5：门禁关闭时命中（后端同口径 400）
    ElMessage.warning('Agent 执行暂不支持前置链（后端仍返回 400），请改用服务器本地或移除前置用例')
    return
  }
  recordSubmitting.value = true
  try {
    const res = await recordOp.submitWithOperation((operationId) =>
      createRecordSession(projectId.value, {
        operation_id: operationId,  // #128 D1 批二：创建编排幂等/指纹（编辑后换新 id）
        name: recordForm.name,
        host: recordForm.host,
        mode: recordMode.value,  // 录制模式落库（列表/进入可还原，修复 ?mode=ai 丢失）
        screenshot_all: recordForm.screenshot_all,  // US-ENTRY-01 录制要素入库
        retry_count: recordForm.retry_count,
        ignore_https_errors: recordForm.ignore_https_errors,  // US-ENV-01 会话级覆盖（显式值）
        viewport: { width: recordForm.viewport_width, height: recordForm.viewport_height },  // US-ENV-02
        auth_mode: recordForm.auth_profile ? 'profile' : 'anonymous',
        ...(recordForm.auth_profile ? { auth_profile: recordForm.auth_profile } : {}),
        ...(recordForm.agent ? { agent: recordForm.agent } : {}),  // US-AGENT-03：指定执行设备（缺省=服务器本地）
        pre_cases: [...recordForm.pre_cases],  // US-RECORD-05：录制前先跑前置（有序，空数组=直接开录）
      }))
    const modeLabel = recordMode.value === 'ai' ? 'AI 录制' : '录制'
    recordOp.markCreated(res.data.id, recordForm.agent ? 'agent' : 'local')
    if (!recordOp.pageLeft.value) {
      // 迟到 201（离页后回包）只更新内存，禁路由跳转（#128 D1 §五.3）；补偿由 handleLeave 驱动
      ElMessage.success(`${modeLabel}已启动，浏览器即将打开`)
      recordDialogVisible.value = false
      recordOp.markHandedOff()
      router.push(
        `/ui-auto/projects/${projectId.value}/record-sessions/${res.data.id}?mode=${recordMode.value}`,
      )
    }
  } catch (error) {
    // 拦截器已统一提示；此处兜底（启动失败 500 会走到这；指纹 409 重交后仍冲突也到这）
    if (!error?.__handled) ElMessage.error('启动录制失败，请检查服务端日志')
  } finally {
    recordSubmitting.value = false
  }
}

// ---- 登录态（US-AUTH-02） ----
const authProfiles = ref([])
const fetchAuthProfiles = async () => {
  try {
    const res = await getAuthProfiles(projectId.value, { page_size: 100 })
    authProfiles.value = res.data.results || []
  } catch (e) { /* 无登录态时列表为空 */ }
}
const _normHost = (h) => (h || '').trim().replace(/\/+$/, '').toLowerCase()
// 环境默认解析（BR-2/D11：host 匹配 + is_default 标记；录制表单默认值走同一解析）
const defaultAuthForHost = (host) => {
  const t = _normHost(host)
  const hit = authProfiles.value.find((p) => p.is_default && _normHost(p.host) === t)
  return hit ? hit.id : null
}
const authOptionsForHost = (host) => {
  const t = _normHost(host)
  return authProfiles.value.filter((p) => _normHost(p.host) === t)
}
watch(() => recordForm.host, (h) => {
  recordForm.auth_profile = defaultAuthForHost(h)  // 改环境重取环境默认（AC-1 可再改选）
})

// ---- 重新录制（US-ENTRY-02 迭代正门：继承用例属性开新会话 + bound_case 绑定） ----

const rerecordDialogVisible = ref(false)
const rerecordSubmitting = ref(false)
const rerecordTarget = ref(null)
const rerecordHost = ref('')
const rerecordIgnoreHttpsErrors = ref(false)  // US-ENV-01：重录会话级覆盖
const rerecordAuthProfile = ref(null)  // US-AUTH-02 B2：重录启动登录态
// US-ENV-02 审核：重录分辨率覆盖（默认继承用例视口，勾选才可改——「变更请重录」落到实处）
const rerecordViewportOverride = ref(false)
const rerecordViewportWidth = ref(1280)
const rerecordViewportHeight = ref(720)

const rerecordHostValid = computed(() => isValidHost(rerecordHost.value))
// #128 D1 批二：用户任何编辑后视为新 operation（换新 id；提交失败自动重试仍复用同 id）
watch(
  () => [recordForm, rerecordHost, rerecordIgnoreHttpsErrors, rerecordAuthProfile,
    rerecordViewportOverride, rerecordViewportWidth, rerecordViewportHeight],
  () => recordOp.resetOperation(),
  { deep: true },
)
const rerecordViewportError = computed(() => {  // 与后端同口径：宽 320~3840、高 240~2160 整数
  const w = rerecordViewportWidth.value
  const h = rerecordViewportHeight.value
  if (!Number.isInteger(w) || w < 320 || w > 3840) return '宽度需为 320~3840 的整数'
  if (!Number.isInteger(h) || h < 240 || h > 2160) return '高度需为 240~2160 的整数'
  return ''
})
const rerecordViewportText = computed(() => {
  const vp = rerecordTarget.value?.viewport
  return vp ? `${vp.width}×${vp.height}` : '1280×720（默认）'
})
// US-RECORD-05：重录只读展示目标用例的前置链路（后端自动继承，不在此修改/重复提交）
const rerecordPreCaseText = computed(() => {
  const ids = rerecordTarget.value?.pre_cases || []
  if (!ids.length) return ''
  const items = rerecordTarget.value?.pre_case_items || []
  const nameOf = (id) => items.find((it) => it.id === id)?.name || preCaseName(id)
  return [...ids.map(nameOf), rerecordTarget.value?.name || '本用例'].join(' → ')
})

const openRerecordDialog = async (row) => {
  rerecordTarget.value = row
  rerecordHost.value = projectEnvs.value[0] || ''
  rerecordIgnoreHttpsErrors.value = projectIgnoreHttpsErrors.value  // 默认项目级取值
  // 匿名用例明确从登录页开始；其余按用例覆盖 ?? 环境默认预填
  rerecordAuthProfile.value = row.auth_mode === 'anonymous'
    ? null
    : (row.auth_profile ?? defaultAuthForHost(projectEnvs.value[0] || ''))
  // US-ENV-02：默认继承用例视口（无则 1280×720），勾选「修改」才可编辑
  rerecordViewportOverride.value = false
  rerecordViewportWidth.value = row.viewport?.width ?? 1280
  rerecordViewportHeight.value = row.viewport?.height ?? 720
  rerecordDialogVisible.value = true
  // BR-2 环境继承：优先预填该用例最近来源会话的 host（无则项目首个环境）
  if (row.source_session_id) {
    try {
      const requested = row.id
      const res = await getRecordSession(row.source_session_id)
      if (!rerecordDialogVisible.value || rerecordTarget.value?.id !== requested || drafts.rerecord[1]() !== initialDrafts.rerecord) return
      if (res.data?.host) rerecordHost.value = res.data.host
      // US-ENV-01：来源会话有显式取值时以它为准（可空继承语义）
      if (res.data?.ignore_https_errors !== null && res.data?.ignore_https_errors !== undefined) {
        rerecordIgnoreHttpsErrors.value = res.data.ignore_https_errors
      }
      initialDrafts.rerecord = drafts.rerecord[1]()
    } catch { /* 会话已删除等异常：保持默认环境预填（AC-边界 6 降级） */ }
  }
}

const handleRerecordConfirm = async () => {
  if (!rerecordHostValid.value) {
    ElMessage.warning('环境地址格式不正确（需 http(s):// 完整 URL）')
    return
  }
  rerecordSubmitting.value = true
  try {
    const res = await recordOp.submitWithOperation((operationId) =>
      rerecordCase(rerecordTarget.value.id, {
        operation_id: operationId,  // #128 D1 批二：创建编排幂等/指纹（编辑后换新 id）
        host: rerecordHost.value,
        ignore_https_errors: rerecordIgnoreHttpsErrors.value,  // US-ENV-01 显式值
        auth_mode: rerecordAuthProfile.value ? 'profile' : 'anonymous',
        ...(rerecordAuthProfile.value ? { auth_profile: rerecordAuthProfile.value } : {}),
        // US-ENV-02 审核：勾选覆盖时才下发新视口（缺省继承用例值，后端同口径）
        ...(rerecordViewportOverride.value
          ? { viewport: { width: rerecordViewportWidth.value, height: rerecordViewportHeight.value } }
          : {}),
      }))
    recordOp.markCreated(res.data.id, res.data.agent ? 'agent' : 'local')
    if (!recordOp.pageLeft.value) {
      // 迟到 201 只更新内存，禁路由跳转（#128 D1 §五.3）
      ElMessage.success('已开启重新录制，浏览器即将打开')
      rerecordDialogVisible.value = false
      recordOp.markHandedOff()
      const mode = res.data.mode || 'manual'
      router.push(`/ui-auto/projects/${projectId.value}/record-sessions/${res.data.id}?mode=${mode}`)
    }
  } catch (error) {
    if (!error?.__handled) ElMessage.error('开启重新录制失败，请检查服务端日志')
  } finally {
    rerecordSubmitting.value = false
  }
}

const drafts = {
  case: [showDialog, () => JSON.stringify([formData, sheetColumns.value, newColumnName.value])],
  record: [recordDialogVisible, () => JSON.stringify(recordForm)],
  rerecord: [rerecordDialogVisible, () => JSON.stringify([rerecordHost.value, rerecordAuthProfile.value, rerecordIgnoreHttpsErrors.value,
    rerecordViewportOverride.value, rerecordViewportWidth.value, rerecordViewportHeight.value])],
  run: [runDialogVisible, () => runHost.value],
  paste: [pasteDialogVisible, () => pasteText.value],
  upload: [uploadDialogVisible, () => uploadFile.value],
}
const initialDrafts = {}
for (const [key, [visible, read]] of Object.entries(drafts)) {
  watch(visible, open => { if (open) initialDrafts[key] = read() }, { flush: 'sync' })
}

async function closeDraft(key, done) {
  const [visible, read] = drafts[key]
  if (read() !== initialDrafts[key]) {
    try {
      await ElMessageBox.confirm('已填写的内容将丢失。', '放弃本次填写？', {
        confirmButtonText: '放弃填写', cancelButtonText: '继续填写', closeOnClickModal: false,
      })
    } catch { return }
  }
  if (done) done()
  else visible.value = false
}

// 项目元数据（环境下拉 + HTTPS 放行预填）：壳已缓存时直接复用，避免绕过壳的 403/404 分流
const loadProjectMeta = async () => {
  const cachedMeta = shellStore.metaOf(projectId.value)
  if (cachedMeta) {
    projectEnvs.value = cachedMeta.environments || []
    projectIgnoreHttpsErrors.value = cachedMeta.ignore_https_errors ?? false
    return
  }
  try {
    const res = await getProjectMeta(projectId.value)
    if (life.isDisposed()) return
    projectEnvs.value = res.data?.environments || []
    projectIgnoreHttpsErrors.value = res.data?.ignore_https_errors ?? false  // US-ENV-01 会话表单预填来源
  } catch {
    // 失败保持默认环境预填
  }
}

onMounted(() => {
  fetchCases()
  fetchAuthProfiles()  // US-AUTH-02：登录态选择器数据源
  checkAIProvider()
  loadProjectMeta()
})
</script>

<style scoped>
.case-list {
  padding: 0;
}

.toolbar-card {
  margin-bottom: 20px;
}

/* 工具栏单行布局：搜索定宽 + 按钮组紧凑右对齐（1920 下 5 个按钮一行放下） */
.toolbar-row {
  display: flex;
  align-items: center;
  gap: 16px;
}

.form-hint {
  margin-left: var(--space-2);
  font-size: var(--ui-caption);
  color: var(--ui-muted);
}

/* US-ENV-02：分辨率行——宽×高紧凑排列 + 灰字说明独占一行 */
.viewport-sep {
  margin: 0 6px;
  color: var(--ui-muted);
}

.viewport-hint {
  margin-left: 0;
  width: 100%;
  line-height: 1.4;
}

.advanced-collapse {
  width: 100%;
  border: none;
}

.advanced-collapse :deep(.el-collapse-item__header) {
  font-size: 13px;
  color: var(--ui-muted);
  border: none;
}

.advanced-collapse :deep(.el-collapse-item__wrap) {
  border: none;
}

.source-empty {
  color: var(--ui-muted);
}

.search-input {
  width: min(100%, 320px);
  flex-shrink: 1;
}

.toolbar-actions {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-left: auto;
  flex-wrap: nowrap;
}
/* 抵消 EP 按钮默认间距，由 gap 统一控制 */
.toolbar-actions .el-button {
  margin-left: 0;
}

@media (max-width: 700px) {
  .case-list .toolbar-actions { width: 100%; justify-content: flex-start; }
  .case-list :deep(.el-card__body) { padding: var(--space-3); }
  .case-list .pagination-container { max-width: 100%; overflow-x: auto; justify-content: flex-start; }
}

@media (max-width: 1280px) {
  .toolbar-row {
    flex-wrap: wrap;
  }
  .toolbar-actions {
    flex-wrap: wrap;
    justify-content: flex-end;
  }
}

.list-card {
  min-height: 400px;
}

.pagination-container {
  margin-top: 20px;
  display: flex;
  justify-content: flex-end;
}

.switch-hint {
  margin-left: 10px;
  font-size: 12px;
  color: var(--ui-muted);
}

/* #67：校验错误红字前加警示图标（伪元素轻量实现，本页所有表单统一生效） */
:deep(.el-form-item__error)::before {
  content: '⚠';
  margin-right: 4px;
}

/* #73：AI 不可用 tooltip 内非管理员提示小字 / 设置链接 */
.ai-tip-admin {
  font-size: 12px;
  color: inherit;
}

.ai-settings-link {
  font-size: 12px;
  color: inherit;
  text-decoration: underline;
}

/* 前置用例已选列表（US-REUSE-01：有序，支持上下移/移除） */
.pre-case-config {
  width: 100%;
}

.pre-case-config .switch-hint {
  margin-left: 0;
  display: inline-block;
  margin-top: 6px;
}

.pre-case-list {
  width: 100%;
  margin-top: 8px;
  border: 1px solid var(--ui-line);
  border-radius: 6px;
  background: var(--ui-subtle);
}

.pre-case-item {
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 4px 10px;
  border-bottom: 1px dashed var(--ui-line);
  font-size: 13px;
}

.pre-case-item:last-child {
  border-bottom: none;
}

.pre-case-order {
  color: var(--ui-muted);
  flex-shrink: 0;
}

.pre-case-name {
  color: var(--ui-text);
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

/* #74：前置项耗时小字 + 执行计划汇总行 */
.pre-case-duration {
  color: var(--ui-muted);
  font-size: 12px;
  flex-shrink: 0;
}

.pre-case-plan {
  margin-top: 8px;
  font-size: 12px;
  color: var(--ui-muted);
}

/* US-RECORD-05：合计预估耗时 / 优先级与 Agent 互斥提示 */
.pre-case-total {
  padding: 4px 10px;
  font-size: 12px;
  color: var(--ui-muted);
  border-top: 1px dashed var(--ui-line);
}

.pre-case-priority-hint {
  color: var(--ui-warning) !important;
}

.pre-case-agent-hint {
  color: var(--el-color-danger) !important;
}

.run-plan-text {
  font-size: 13px;
  color: var(--ui-muted);
  line-height: 1.5;
}

.pre-stale-tag {
  margin-left: 6px;
}

/* 数据表（US-REUSE-02：参数列 chips + 动态行编辑） */
.data-sheet-config {
  width: 100%;
}

.data-sheet-config .switch-hint {
  margin-left: 0;
  display: inline-block;
  margin-top: 6px;
}

.data-sheet-cols {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
}

.data-sheet-col-input {
  width: 120px;
}

.data-sheet-table {
  margin-top: 8px;
}

.data-sheet-actions {
  margin-top: 8px;
}

.data-sheet-limit {
  margin-left: 8px;
  font-size: 12px;
  color: var(--ui-warning);
}

/* ══ 深色覆盖（html.dark，方案 B：仅追加覆盖段，浅色零改动；颜色一律走 glass token） ══ */
html.dark .form-hint,
html.dark .viewport-sep {
  color: var(--muted);
}

html.dark .advanced-collapse :deep(.el-collapse-item__header) {
  color: var(--fg-2);
}

html.dark .source-empty {
  color: var(--muted);
}

html.dark .switch-hint {
  color: var(--muted);
}

/* 前置用例已选列表：浅蓝底/浅蓝边 → 深色面 + token 边 */
html.dark .pre-case-list {
  border-color: var(--border);
  background: var(--surface);
}

html.dark .pre-case-item {
  border-bottom-color: var(--border-soft);
}

html.dark .pre-case-order,
html.dark .pre-case-duration {
  color: var(--muted);
}

html.dark .pre-case-name {
  color: var(--fg);
}

html.dark .pre-case-plan,
html.dark .run-plan-text {
  color: var(--fg-2);
}

html.dark .data-sheet-limit {
  color: var(--warn);
}
</style>
