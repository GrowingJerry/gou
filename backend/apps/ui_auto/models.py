import uuid

from django.db import models
from django.db.models import Q

from apps.core.models import BaseModel


AUTH_MODE_CHOICES = [
    ('inherit', '跟随环境/测试集'),
    ('profile', '指定登录态'),
    ('anonymous', '明确不注入'),
]


class ProjectConfig(BaseModel):
    """UI 子系统的项目专属配置（OneToOne→core.Project；共享字段在 core_project）。"""

    project = models.OneToOneField(
        'core.Project', on_delete=models.CASCADE, related_name='ui_config'
    )
    max_concurrency = models.IntegerField(default=5)  # 并发执行最大线程数
    monitor_host = models.CharField(max_length=500, blank=True, default='')
    monitor_interval_minutes = models.IntegerField(default=30)  # 监控间隔（分钟）
    monitor_email = models.CharField(max_length=500, blank=True, default='')  # 逗号分隔多个收件人
    monitor_enabled = models.BooleanField(default=False)  # 监控开关，供调度器对账
    # #54 起废弃：连续失败计数下沉到 TestCase.consecutive_failures（保留列兼容运维脚本，后续批次删除）
    monitor_consecutive_failures = models.IntegerField(default=0)

    class Meta:
        db_table = 'ui_projectconfig'


class SchedulerHeartbeat(BaseModel):
    """调度进程心跳（run_scheduler 每 30s 写一次，web 侧读它判断调度器存活）。

    不用 cache：项目未配 CACHES 时 locmem 是进程内私有，跨进程（web/调度）不可见。
    """

    key = models.CharField(max_length=50, unique=True, default='scheduler')
    last_beat = models.DateTimeField()
    job_count = models.IntegerField(default=0)  # 当前在册监控任务数（观测用）

    class Meta:
        db_table = 'ui_schedulerheartbeat'


class TestCase(BaseModel):
    """UI 测试用例。"""

    project = models.ForeignKey(
        'core.Project', on_delete=models.CASCADE, related_name='ui_cases'
    )
    name = models.CharField(max_length=100, default='-')
    script_name = models.CharField(max_length=200, blank=True, default='')  # 脚本文件名
    retry_counts = models.IntegerField(default=1)  # 失败重试次数
    join_concurrency = models.BooleanField(default=False)  # 参与并发执行（原 BF）
    join_monitor = models.BooleanField(default=False)  # 参与监控巡检（原 JK）
    # 监控连续失败计数（#54 告警防抖下沉到用例级）：仅 trigger_type='scheduler' 的报告推进，DB 存储跨进程共享
    consecutive_failures = models.IntegerField(default=0)
    screenshot_all = models.BooleanField(default=False)  # 逐步截图（开启后平台执行按 --screenshot-mode all 每步记录截图）
    # 敏感值受控存储（US-SECRET-01）：{键名: 真实值}；脚本文件只写占位符 {{SECRET:键名}}，
    # 值仅经保存端点写入、仅经客户端 Token 通道下发执行器，Web API 响应序列化剔除（BR-2/BR-6）
    secrets = models.JSONField(default=dict, blank=True)
    # 试跑临时用例（US-VERIFY-01 BR-8）：对用户不可见（列表/报告过滤），每会话一个
    # `_dryrun_s<sid>`，承载试跑 run；正式用例恒为 False
    is_temp = models.BooleanField(default=False)
    auth_mode = models.CharField(
        max_length=10, choices=AUTH_MODE_CHOICES, default='inherit',
        help_text='登录态策略：继承 / 指定 / 明确不注入')
    # 执行解析链=明确匿名 → 用例覆盖 → 测试集 → 环境默认 → 自然匿名；
    # SET_NULL=覆盖随登录态删除自动解除（profile + NULL 回落继承，边界 2）
    auth_profile = models.ForeignKey(
        'AuthProfile', on_delete=models.SET_NULL, null=True, blank=True,
        related_name='covered_cases', help_text='用例覆盖绑定的登录态（可空=走环境默认）')
    # 前置用例绑定（US-REUSE-01）：有序前置用例 id 列表（同项目；仅一层无环），
    # 跑本用例前由 pre_case_runner 按序逐个执行，全部成功才跑本用例，否则本用例 blocked
    pre_cases = models.JSONField(default=list, blank=True)
    # 前置软失效（#126）：绑定的前置被 force 删除并自动解绑时置 True；列表展示提醒，
    # 单次执行确认/编辑时清标（知情即消），不做批量逐个弹窗
    pre_case_stale = models.BooleanField(
        default=False, help_text='绑定的前置曾被删除（执行链可能不完整，知情后清标）')
    # 数据驱动参数表（US-REUSE-02）：[{参数列名: 值}, ...] 每组一行；
    # 执行端按组循环渲染 {{param.x}} 占位，行上限 50（PATCH 校验）
    data_sheet = models.JSONField(default=list, blank=True)
    # 视口分辨率（US-ENV-02）：{'width': int, 'height': int}；保存/重录时由来源
    # 会话定型，创建后不可改；NULL=执行端回退现状 {'width':1920,'height':1080}
    # （存量用例零回归；与录制端默认 1280x720 不同是有意的——老用例行为不变）
    viewport = models.JSONField(
        null=True, blank=True, default=None,
        help_text='视口分辨率（宽 320~3840 / 高 240~2160；NULL=执行端回退 1920x1080）')
    # 登录态导出开关（#41 前置会话继承）：仅前置角色生效——编排链中作为前置执行
    # 成功后导出 storage_state 供主用例注入；主用例角色下该开关不产生导出（无消费者）
    export_session_state = models.BooleanField(
        default=False, help_text='作为前置执行成功后导出登录态会话供主用例继承（仅前置角色生效）')

    class Meta:
        db_table = 'ui_testcase'
        indexes = [models.Index(fields=['project', 'name'])]

    def __str__(self):
        return self.name


class Element(BaseModel):
    """页面元素库（集中管理定位符，供客户端远程拉取/自愈回写）。"""

    project = models.ForeignKey(
        'core.Project', on_delete=models.CASCADE, related_name='ui_elements'
    )
    name = models.CharField(max_length=500)
    page = models.CharField(max_length=100, blank=True, default='')
    method = models.CharField(max_length=100, blank=True, default='')  # 定位方式：xpath / css selector / id 等
    value = models.CharField(max_length=400, blank=True, default='')  # 定位值
    tag_html = models.CharField(max_length=500, blank=True, default='')  # 元素 HTML 快照（自愈比对依据）
    elem_index = models.IntegerField(default=0)  # 定位到多个时取第几个
    locators = models.JSONField(default=list, blank=True, help_text='备用定位候选（US-REPAIR-01）')
    # US-SUITE-03 R-1：定位版本（乐观锁）。改库确认必须带 expected_version，不匹配
    # 返回 409 并回传最新快照；所有定位写入口在同一事务内自增
    locators_version = models.PositiveIntegerField(
        default=0, help_text='定位版本（并发改库乐观锁）')
    # frame 链等扩展协议（US-SELECTOR-03）：{"frame_chain": [...]}——frame 内元素回放
    # 需逐层 frame_locator 进入（find_element 消费；主文档元素为空 dict）
    extra = models.JSONField(default=dict, blank=True)
    # US-ELEM-01（M3 扩展）：录制自动建库标记——自动新建恒为 True/record；
    # 手工入库与存量元素为 False/manual（迁移默认值，零回填，不改既有绑定关系）
    auto_created = models.BooleanField(default=False, help_text='是否录制链路自动建库创建')
    source = models.CharField(
        max_length=10,
        choices=[('record', '录制'), ('scan', '扫描'), ('manual', '手动')],
        default='manual', help_text='元素来源（record=录制自动建库 / scan=扫描 / manual=手动）')
    # US-ELEM-04：停用态（执行前阻断，可再启用）；停用≠删除——库中保留，
    # 删除防呆/合并改绑/孤儿清理行为不变；default=False 存量零回填
    disabled = models.BooleanField(default=False, help_text='元素停用态（执行前阻断，可再启用）')
    merged_into = models.ForeignKey(
        'self', null=True, blank=True, on_delete=models.PROTECT,
        related_name='retired_sources', help_text='逻辑退役后指向的合并目标')
    retired_at = models.DateTimeField(null=True, blank=True)
    retired_by = models.ForeignKey(
        'auth.User', null=True, blank=True, on_delete=models.SET_NULL, related_name='+')

    class Meta:
        db_table = 'ui_element'
        indexes = [models.Index(fields=['project', 'page'])]
        # BUG-018：同一项目内元素名称唯一（名称是匹配/入库/自愈引用的人工标识，重复会造成歧义）
        constraints = [
            models.UniqueConstraint(fields=['project', 'name'], name='uq_element_project_name'),
            # US-ELEM-01：定位唯一（项目内 method+value 严格相等才复用，并发建库幂等兜底）；
            # 空定位不参与约束，避免手工空元素互撞；退役源不参与活跃定位约束
            models.UniqueConstraint(
                fields=['project', 'method', 'value'],
                condition=~Q(method='') & ~Q(value='') & Q(merged_into__isnull=True),
                name='uq_element_project_locator'),
        ]

    def __str__(self):
        return self.name


class ElementMergeOperation(BaseModel):
    """元素合并幂等编排与崩溃恢复记录（#128 D2）。"""

    STATUS_CHOICES = [
        ('pending', '待执行/执行中'),
        ('succeeded', '已成功'),
        ('blocked', '已阻断'),
        ('failed', '失败'),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    created_by = models.ForeignKey(
        'auth.User', null=True, on_delete=models.SET_NULL,
        related_name='element_merge_operations')
    project = models.ForeignKey(
        'core.Project', on_delete=models.CASCADE, related_name='element_merge_operations')
    source_element_id = models.BigIntegerField()
    target_element_id = models.BigIntegerField()
    source_version = models.PositiveIntegerField()
    target_version = models.PositiveIntegerField()
    request_fingerprint = models.CharField(max_length=64)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='pending')
    block_type = models.CharField(max_length=50, blank=True, default='')
    error_code = models.CharField(max_length=50, blank=True, default='')
    error_message = models.CharField(max_length=500, blank=True, default='')
    result = models.JSONField(default=dict, blank=True)
    lease_expires_at = models.DateTimeField(null=True, blank=True)
    lease_token = models.PositiveIntegerField(default=0)
    attempt_count = models.PositiveIntegerField(default=0)
    started_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = 'ui_elementmergeoperation'
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['project', 'status']),
            models.Index(fields=['created_by']),
            models.Index(fields=['status', 'lease_expires_at']),
            models.Index(fields=['source_element_id']),
            models.Index(fields=['target_element_id']),
        ]

    def __str__(self):
        return f'{self.id} ({self.status})'


class ElementChangeLog(BaseModel):
    """元素变更审计（自愈改库 + 合并/删除/孤儿清理，US-ELEM-02 扩展）。

    element 为 SET_NULL：删除元素后审计仍保留，靠 element_name/project 快照可查；
    存量日志 project 为 NULL（迁移不回填），按 action=update 归类。
    """

    element = models.ForeignKey(
        Element, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='change_logs')
    # 元素名称快照：元素被删除后审计仍能还原「是哪个元素」
    element_name = models.CharField(max_length=500, blank=True, default='')
    project = models.ForeignKey(
        'core.Project', on_delete=models.CASCADE, null=True, blank=True,
        related_name='element_change_logs', help_text='所属项目（存量日志为空）')
    action = models.CharField(
        max_length=20, default='update',
        choices=[('update', '改库'), ('merge', '合并'),
                 ('delete', '删除'), ('cleanup', '孤儿清理')])
    operator = models.ForeignKey(
        'auth.User', on_delete=models.SET_NULL, null=True, blank=True,
        related_name='element_change_ops', help_text='操作人（系统通道为空）')
    old_method = models.CharField(max_length=100, blank=True, default='')
    old_value = models.CharField(max_length=400, blank=True, default='')
    new_method = models.CharField(max_length=100, blank=True, default='')
    new_value = models.CharField(max_length=400, blank=True, default='')
    confidence = models.FloatField(default=0.0)  # 自愈匹配置信度
    run_id = models.IntegerField(null=True, blank=True)  # 触发来源 TestReport.id（松散关联）
    source = models.CharField(
        max_length=20, default='auto',
        help_text='变更来源：auto=执行期自愈/repick=人工拾取/report_manual=报告页闭环')
    # detail：合并源 id/名称与改绑步骤数、清理原因等（action=merge/cleanup 的结构化留痕）
    detail = models.JSONField(default=dict, blank=True)

    class Meta:
        db_table = 'ui_elementchangelog'
        indexes = [models.Index(fields=['element']),
                   models.Index(fields=['project', 'action'])]


class TestReport(BaseModel):
    """执行记录（运行态状态机 + 统计入库，HTML 报告仅存附件路径）。"""

    STATUS_CHOICES = [
        ('queued', 'Queued'),
        ('running', 'Running'),
        ('success', 'Success'),
        ('failed', 'Failed'),
        ('timeout', 'Timeout'),
        ('blocked', 'Blocked'),  # US-REUSE-01：前置用例未通过，本用例未执行即终态
    ]

    TRIGGER_TYPE_CHOICES = [
        ('scheduler', '监控调度'),
        ('manual', '手动执行'),
        ('batch', '批量执行'),
    ]

    project = models.ForeignKey(
        'core.Project', on_delete=models.CASCADE, related_name='ui_reports'
    )
    case = models.ForeignKey(
        TestCase, on_delete=models.SET_NULL, null=True, blank=True, related_name='reports'
    )
    host = models.CharField(max_length=500, blank=True, default='')  # 执行时选择的环境地址
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='queued')
    # 触发来源（#54）：仅 scheduler 报告推进监控告警状态机，manual/batch 不影响连续失败计数与告警
    trigger_type = models.CharField(max_length=20, choices=TRIGGER_TYPE_CHOICES, default='manual')
    run_pid = models.IntegerField(null=True, blank=True)  # 执行进程 PID，供重启收割孤儿
    total = models.IntegerField(default=0)
    passed = models.IntegerField(default=0)
    failed = models.IntegerField(default=0)
    html_path = models.CharField(max_length=500, blank=True, default='')  # HTML 报告附件路径
    started_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)
    # 前置执行留痕（US-REUSE-01）：[{run_id, case_id, name, status, error}]，
    # 记录本 run 触发前各前置用例的执行结果；status='blocked' 时 error 含失败原因
    pre_runs = models.JSONField(default=list, blank=True)
    # US-REPAIR-04 审核：候选统计聚合幂等标记——report_result 重复回传不重计
    stats_aggregated_at = models.DateTimeField(null=True, blank=True)
    # 前置提取变量（#40）：report_result 回传的脚本 __vars 采集物（secrets 键名与
    # 不可 JSON 序列化值客户端已剔除）；编排链按 pre_cases 顺序合并注入主用例（同名后者覆盖）
    extracted_vars = models.JSONField(null=True, blank=True, default=None)
    # 前置登录态导出（#41）：含 cookies/localStorage 凭证（等同密码红线）——
    # 仅编排链消费（经 pre_context.json 临时文件注入主用例），主用例派发后立即清空（None 置回）；
    # Web 序列化永不透出（TestReportSerializer 不含该字段）
    session_state_export = models.JSONField(null=True, blank=True, default=None)
    # #50 审核 P7：用户主动终止标记（abort_run 落）——监控告警状态机跳过
    # 「自己终止却收告警」场景；报告页透出「用户终止」标签
    aborted = models.BooleanField(default=False)
    # US-SUITE-01：所属集运行（NULL=存量/单条执行）；Suite 删除时置 NULL 保留报告历史
    suite_run = models.ForeignKey(
        'SuiteRun', on_delete=models.SET_NULL, null=True, blank=True,
        related_name='reports', help_text='所属测试集运行（NULL=非集运行）')
    # US-SUITE-02：执行端回传的耗时与结构化失败信息（旧客户端缺省 NULL，服务端按
    # status + HealCandidate 降级分类；格式 {reason, message, failed_step:{action,target}}）
    duration_ms = models.IntegerField(null=True, blank=True, help_text='本次执行耗时（毫秒）')
    error_info = models.JSONField(null=True, blank=True, default=None,
                                  help_text='结构化失败信息（reason/message/failed_step）')

    class Meta:
        db_table = 'ui_testreport'
        indexes = [
            models.Index(fields=['project', 'status']),
            models.Index(fields=['project', 'started_at']),
        ]


class TestSuite(BaseModel):
    """测试集（US-SUITE-01）：项目内用例分组，无序纯并发执行。"""

    PURPOSE_CHOICES = [
        ('smoke', '冒烟'),
        ('regression', '回归'),
        ('acceptance', '验收'),
        ('custom', '自定义'),
    ]

    project = models.ForeignKey(
        'core.Project', on_delete=models.CASCADE, related_name='ui_suites')
    name = models.CharField(max_length=100)
    purpose_tag = models.CharField(
        max_length=20, choices=PURPOSE_CHOICES, default='custom')
    # BR-3：集级环境覆盖已激活环境；空=沿用发起时的已激活环境
    environment = models.CharField(max_length=500, blank=True, default='')
    # BR-4：登录态链 用例 > 集 > 环境默认 > 匿名
    auth_profile = models.ForeignKey(
        'AuthProfile', on_delete=models.SET_NULL, null=True, blank=True,
        related_name='suites')
    created_by = models.ForeignKey(
        'auth.User', on_delete=models.SET_NULL, null=True, blank=True,
        related_name='ui_suites')

    class Meta:
        db_table = 'ui_auto_test_suite'
        constraints = [
            models.UniqueConstraint(fields=['project', 'name'],
                                    name='uniq_suite_project_name'),
        ]


class SuiteCase(BaseModel):
    """测试集-用例中间表（US-SUITE-01 BR-2：无排序字段，无序纯并发）。"""

    suite = models.ForeignKey(
        TestSuite, on_delete=models.CASCADE, related_name='members')
    case = models.ForeignKey(
        TestCase, on_delete=models.CASCADE, related_name='suite_memberships')

    class Meta:
        db_table = 'ui_auto_suite_case'
        constraints = [
            models.UniqueConstraint(fields=['suite', 'case'],
                                    name='uniq_suite_case'),
        ]


class SuiteRun(BaseModel):
    """一轮测试集运行的聚合记录（US-SUITE-01 BR-1/BR-8）。"""

    STATUS_CHOICES = [
        ('queued', '排队中'),
        ('running', '执行中'),
        ('success', '全部通过'),
        ('failed', '全部失败'),
        ('partial', '部分通过'),
    ]
    TRIGGER_CHOICES = [
        ('single', '单次运行'),
        ('plan', '计划触发'),   # US-PLAN-02：计划阶段触发
        ('retry', '失败重试'),  # US-PLAN-03：计划阶段失败项重跑
    ]

    suite = models.ForeignKey(
        TestSuite, on_delete=models.CASCADE, related_name='runs')
    run_no = models.PositiveIntegerField(help_text='集内自增轮次')
    status = models.CharField(
        max_length=20, choices=STATUS_CHOICES, default='queued')
    total = models.IntegerField(default=0)
    pass_count = models.IntegerField(default=0)
    fail_count = models.IntegerField(default=0)
    blocked_count = models.IntegerField(default=0)
    pass_rate = models.FloatField(default=0.0, help_text='通过率（百分比，2 位小数）')
    duration = models.IntegerField(default=0, help_text='总耗时（秒）')
    trigger_source = models.CharField(
        max_length=10, choices=TRIGGER_CHOICES, default='single')
    # 计划运行关联（游离 int 是 US-PLAN-02 拍板口径：不改 FK，避免 SET_NULL 语义变化）
    plan_run_id = models.IntegerField(null=True, blank=True)
    stage_no = models.PositiveIntegerField(
        null=True, blank=True,
        help_text='计划阶段号（trigger_source=plan/retry 时写入）')
    started_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)
    created_by = models.ForeignKey(
        'auth.User', on_delete=models.SET_NULL, null=True, blank=True,
        related_name='suite_runs')

    class Meta:
        db_table = 'ui_auto_suite_run'
        constraints = [
            models.UniqueConstraint(fields=['suite', 'run_no'],
                                    name='uniq_suite_run_no'),
            # US-PLAN-03：计划阶段同时最多一轮失败重跑在跑（并发发起重跑的 DB 兜底）
            models.UniqueConstraint(
                fields=['plan_run_id', 'stage_no'],
                condition=Q(trigger_source='retry', status__in=['queued', 'running']),
                name='uniq_plan_stage_active_retry'),
        ]
        indexes = [
            models.Index(fields=['suite', 'status']),
            models.Index(fields=['plan_run_id', 'stage_no']),
        ]


class BatchPickTask(BaseModel):
    """批量拾取任务（US-SUITE-03 A-4/A-5/A-6）：勾选失败步骤 → 按登录态拆批 →
    Agent headed 逐项导航点选 → 确认回填元素库。

    pick 会话不落 RecordSession（避免污染录制会话列表），session_id 走负数命名空间
    ``-(task_id * 10000 + batch_no)``；断线/超时落 paused，已拾取结果保留供续跑。
    """

    STATUS_CHOICES = [
        ('queued', '排队中'),
        ('running', '执行中'),
        ('paused', '已暂停'),
        ('completed', '全部完成'),
        ('partial', '部分完成'),
        ('failed', '失败'),
        ('cancelled', '已取消'),
    ]

    project = models.ForeignKey(
        'core.Project', on_delete=models.CASCADE, related_name='batch_pick_tasks')
    suite_run = models.ForeignKey(
        SuiteRun, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='batch_pick_tasks')
    agent = models.ForeignKey(
        'Agent', on_delete=models.SET_NULL, null=True, blank=True,
        related_name='batch_pick_tasks')
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='queued')
    total = models.IntegerField(default=0)
    picked = models.IntegerField(default=0)
    failed = models.IntegerField(default=0)
    skipped = models.IntegerField(default=0)
    error = models.CharField(max_length=500, blank=True, default='')
    created_by = models.ForeignKey(
        'auth.User', on_delete=models.SET_NULL, null=True, blank=True,
        related_name='batch_pick_tasks')

    class Meta:
        db_table = 'ui_batchpicktask'
        indexes = [
            models.Index(fields=['project', 'status']),
            models.Index(fields=['suite_run']),
        ]

    def __str__(self):
        return f'批量拾取 #{self.id} ({self.get_status_display()})'


class BatchPickItem(BaseModel):
    """批量拾取单项（US-SUITE-03 P-4/P-5）：一条失败步骤 = 一项，按登录态分批串行。"""

    STATUS_CHOICES = [
        ('pending', '待拾取'),
        ('dispatching', '下发中'),
        ('waiting', '等待点选'),
        ('picked', '已拾取'),
        ('failed', '失败'),
        ('skipped', '已跳过'),
        ('timeout', '超时跳过'),
    ]

    task = models.ForeignKey(
        BatchPickTask, on_delete=models.CASCADE, related_name='items')
    run = models.ForeignKey(
        TestReport, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='batch_pick_items')
    case = models.ForeignKey(
        TestCase, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='batch_pick_items')
    record_step = models.ForeignKey(
        'RecordStep', on_delete=models.SET_NULL, null=True, blank=True,
        related_name='batch_pick_items')
    element = models.ForeignKey(
        Element, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='batch_pick_items')
    batch_key = models.IntegerField(default=0, help_text='登录态批次键（AuthProfile.id，0=无登录态）')
    batch_label = models.CharField(max_length=100, blank=True, default='')
    url = models.CharField(max_length=500, blank=True, default='')
    action = models.CharField(max_length=20, blank=True, default='')
    target = models.CharField(max_length=500, blank=True, default='')
    element_name = models.CharField(max_length=500, blank=True, default='')
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='pending')
    picked = models.JSONField(default=dict, blank=True)
    error = models.CharField(max_length=500, blank=True, default='')
    session_id = models.IntegerField(null=True, blank=True)
    started_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = 'ui_batchpickitem'
        ordering = ['task', 'id']
        indexes = [models.Index(fields=['task', 'status'])]

    def __str__(self):
        return f'批量拾取项 #{self.id} ({self.status})'


class TestPlan(BaseModel):
    """测试计划（US-PLAN-01 / PR-C）：多个测试集的有序阶段编排。

    状态机单向 draft→active→archived（BR-1）；active 编排只读，修改走
    duplicate 复制为新草稿；删除规则见 BR-5。
    """

    STATUS_CHOICES = [
        ('draft', '草稿'),
        ('active', '进行中'),
        ('archived', '已归档'),
    ]

    project = models.ForeignKey(
        'core.Project', on_delete=models.CASCADE, related_name='ui_plans')
    name = models.CharField(max_length=100)
    goal = models.CharField(max_length=500, blank=True, default='')
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='draft')
    created_by = models.ForeignKey(
        'auth.User', on_delete=models.SET_NULL, null=True, blank=True,
        related_name='ui_plans')

    class Meta:
        db_table = 'ui_testplan'
        constraints = [
            models.UniqueConstraint(fields=['project', 'name'],
                                    name='uniq_plan_project_name'),
        ]
        indexes = [models.Index(fields=['project', 'status'])]

    def __str__(self):
        return f'{self.name} ({self.get_status_display()})'


class PlanStage(BaseModel):
    """计划阶段（US-PLAN-01）：有序绑定测试集 + 阶段级门禁三档。

    suite 置空策略：archived 计划允许删除被引测试集，阶段卡片显示「测试集已删除」，
    激活校验阻断；draft/active 引用由 suite_guard 删除保护阻断，正常不会为 NULL。
    """

    GATE_CHOICES = [
        ('strict', '严格阻断'),
        ('manual', '人工确认'),
        ('auto', '自动放行'),
    ]

    plan = models.ForeignKey(
        TestPlan, on_delete=models.CASCADE, related_name='stages')
    stage_no = models.PositiveIntegerField(help_text='阶段顺序（1 起）')
    name = models.CharField(max_length=100, blank=True, default='')
    suite = models.ForeignKey(
        TestSuite, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='plan_stages')
    gate_rule = models.CharField(max_length=20, choices=GATE_CHOICES, default='strict')

    class Meta:
        db_table = 'ui_planstage'
        ordering = ['stage_no']
        constraints = [
            models.UniqueConstraint(fields=['plan', 'stage_no'],
                                    name='uniq_plan_stage_no'),
        ]
        indexes = [models.Index(fields=['suite'])]

    def __str__(self):
        return f'阶段 {self.stage_no}: {self.name or "未命名"}'


class PlanRun(BaseModel):
    """计划运行实例（US-PLAN-01 建表 + 只读列表；US-PLAN-02 起由 plan_service 驱动状态机）。

    plan 置空策略：archived 计划删除时保留历史运行记录（BR-5），与
    TestReport.suite_run 同族口径。
    """

    STATUS_CHOICES = [
        ('running', '执行中'),
        ('paused', '已暂停'),
        ('passed', '已通过'),
        ('failed', '未通过'),
        ('conditional', '有条件通过'),
        ('aborted', '已终止'),
    ]

    plan = models.ForeignKey(
        TestPlan, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='runs')
    run_no = models.PositiveIntegerField(help_text='计划内自增轮次')
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='running')
    current_stage_no = models.PositiveIntegerField(null=True, blank=True)
    trigger_by = models.ForeignKey(
        'auth.User', on_delete=models.SET_NULL, null=True, blank=True,
        related_name='plan_runs')
    started_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)
    # US-PLAN-02：失败/终止原因留痕（进度页展示，超长由服务层截断到 500 字）
    error = models.CharField(max_length=500, blank=True, default='')
    # US-PLAN-03：已知问题清单（带条件继续时登记）——[{stage_no, case_id, case_name,
    # status, marked_by, marked_at}]，随 PlanRun 生命周期存在，不单独建审计表
    known_issues = models.JSONField(default=list, blank=True)
    # US-PLAN-03：终止操作人（running/paused → aborted 时记录，删号置空保留运行历史）
    aborted_by = models.ForeignKey(
        'auth.User', on_delete=models.SET_NULL, null=True, blank=True,
        related_name='aborted_plan_runs')

    class Meta:
        db_table = 'ui_planrun'
        ordering = ['-run_no']
        constraints = [
            models.UniqueConstraint(fields=['plan', 'run_no'],
                                    name='uniq_plan_run_no'),
            # US-PLAN-02 BR-2：同一计划同时最多一轮进行中，并发启动的 DB 级兜底
            models.UniqueConstraint(fields=['plan'],
                                    condition=Q(status__in=['running', 'paused']),
                                    name='uniq_plan_run_active'),
        ]
        indexes = [models.Index(fields=['plan', 'status'])]

    def __str__(self):
        return f'计划运行 #{self.run_no} ({self.get_status_display()})'


class HealCandidate(BaseModel):
    """自愈留痕（US-REPAIR-03）：执行期自愈未救回（healed=False）但有候选时，

    客户端每次失败尝试上报一行；报告详情页「自愈候选」卡展示并可一键改库。
    自动自愈成功 / fallback 救回的不留痕（零扰动存量）。
    同 (run, element) 幂等收敛为最新一条（#43：重试/参数化重复上报不堆叠卡片）；
    applied_at/applied_by（#44）：一键改库采纳后持久化标记，列表透出供前端灰显禁用。
    """

    run = models.ForeignKey(
        TestReport, on_delete=models.CASCADE, related_name='heal_candidates'
    )
    element = models.ForeignKey(
        Element, on_delete=models.SET_NULL, null=True, related_name='heal_candidates'
    )
    old_method = models.CharField(max_length=100, blank=True, default='')  # 失败时的原定位方式
    old_value = models.CharField(max_length=400, blank=True, default='')  # 失败时的原定位值
    candidates = models.JSONField(default=list)  # top5 候选 [{method, value, similarity}]
    confidence = models.FloatField(default=0.0)  # 最佳候选相似度
    screenshot_path = models.CharField(max_length=500, blank=True, default='')  # 失败现场图路径
    applied_at = models.DateTimeField(null=True, blank=True)  # 一键改库采纳时间（NULL=未采纳）
    applied_by = models.ForeignKey(
        'auth.User', on_delete=models.SET_NULL, null=True, blank=True,
        related_name='+', help_text='采纳操作人（客户端/系统通道为空）')

    class Meta:
        db_table = 'ui_healcandidate'
        indexes = [models.Index(fields=['run'])]
        # element 可空（元素删除 SET_NULL）：部分唯一约束只约束非空组合，NULL 组不参与去重
        constraints = [
            models.UniqueConstraint(
                fields=['run', 'element'], condition=Q(element__isnull=False),
                name='uq_healcandidate_run_element'),
        ]


class ElementCandidateStat(BaseModel):
    """候选定位历史成功统计（US-REPAIR-04）：按 (element, method, value) 聚合
    success/fail/manual 信号，weight 供读端点按 相似度×权重 排序候选。

    value 存归一化值（candidate_stats.norm_value：空白坍缩），与元素库原值解耦；
    consecutive_fails>=3 触发降权，success/manual 信号清零；>14 天无信号惰性减半。
    """

    element = models.ForeignKey(Element, on_delete=models.CASCADE, related_name='candidate_stats')
    method = models.CharField(max_length=100, blank=True, default='')
    value = models.CharField(max_length=400, blank=True, default='')  # 归一化后的定位值
    success_count = models.IntegerField(default=0)
    fail_count = models.IntegerField(default=0)
    manual_count = models.IntegerField(default=0)  # 人工采纳次数（强正信号，2 倍计入 rate）
    consecutive_fails = models.IntegerField(default=0)
    last_signal_at = models.DateTimeField(null=True, blank=True)
    last_success_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = 'ui_elementcandidatestat'
        indexes = [models.Index(fields=['element'])]
        constraints = [
            models.UniqueConstraint(fields=['element', 'method', 'value'], name='uq_candidate_stat'),
        ]


class Agent(BaseModel):
    """Agent 客户端注册实体（US-AGENT-03）：桌面端托管执行单元，凭一次性绑定码注册。

    token_hash 只存 SHA-256（明文仅注册响应下发一次），吊销即置空——可空唯一允许多条
    无令牌记录共存；status/last_heartbeat_at 由 WS 心跳与超时扫描任务维护；
    (project, name) 唯一：同项目内 Agent 名称是人工辨识标识。
    """

    STATUS_CHOICES = [
        ('online', '在线'),
        ('offline', '离线'),
        ('busy', '忙碌'),
    ]

    project = models.ForeignKey(
        'core.Project', on_delete=models.CASCADE, related_name='agents'
    )
    user = models.ForeignKey(
        'auth.User', on_delete=models.CASCADE, related_name='agents',
        help_text='Agent 绑定者（注册后固定，项目归属按此判定）')
    name = models.CharField(max_length=100)
    token_hash = models.CharField(
        max_length=64, unique=True, null=True, blank=True, default=None,
        help_text='回连令牌哈希（明文仅注册时下发一次；吊销后置空）')
    token_expires_at = models.DateTimeField(
        null=True, blank=True, default=None,
        help_text='令牌有效期（注册时 now+90d；NULL=无令牌）')
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='offline')
    last_heartbeat_at = models.DateTimeField(
        null=True, blank=True, default=None,
        help_text='最近心跳时间（NULL=从未连接；心跳超时扫描依据）')
    host_info = models.JSONField(
        default=dict, blank=True,
        help_text='客户端自报环境信息（version/os/browser/device_name）')
    mode = models.CharField(max_length=20, default='agent', help_text='Agent 运行模式')

    class Meta:
        db_table = 'ui_agent'
        indexes = [
            models.Index(fields=['last_heartbeat_at']),
            models.Index(fields=['project', 'user']),
        ]
        constraints = [
            models.UniqueConstraint(fields=['project', 'name'], name='uq_agent_project_name'),
        ]

    def __str__(self):
        return f'{self.name} ({self.status})'


class AgentBindCode(BaseModel):
    """一次性 Agent 关联码（US-AGENT-03）：Web 端生成，30 分钟 TTL，注册成功即记录消费。

    有效口径 = consumed_at IS NULL AND expires_at > now()；只存 code_hash，不落明文。
    created_by（BaseModel）即生成者，注册成功后转为对应 Agent.user。
    """

    project = models.ForeignKey(
        'core.Project', on_delete=models.CASCADE, related_name='agent_bind_codes'
    )
    code_hash = models.CharField(
        max_length=64, unique=True, help_text='关联码哈希（明文仅生成时展示一次）')
    expires_at = models.DateTimeField(help_text='过期时间（生成时 now+30min）')
    consumed_at = models.DateTimeField(
        null=True, blank=True, default=None, help_text='消费时间（NULL=未使用）')

    class Meta:
        db_table = 'ui_agentbindcode'
        indexes = [models.Index(fields=['expires_at'])]


class RecordSession(BaseModel):
    """录制会话（模块一：人工录制；模块二 AI 录制复用）。"""

    STATUS_CHOICES = [
        ('preparing', '预备中'),
        ('prep_failed', '预备失败'),
        ('recording', '录制中'),
        ('stopped', '已停止'),
        ('generated', '已生成脚本'),
    ]
    SESSION_TYPE_CHOICES = [
        ('web', 'Web'),
        ('desktop_linux', '桌面Linux'),
        ('desktop_windows', '桌面Windows'),
    ]
    MODE_CHOICES = [
        ('manual', '人工录制'),
        ('ai', 'AI 录制'),
    ]

    project = models.ForeignKey(
        'core.Project', on_delete=models.CASCADE, related_name='record_sessions'
    )
    name = models.CharField(max_length=100, help_text='录制会话名称（通常对应用例名）')
    host = models.CharField(max_length=500, blank=True, help_text='被测环境地址')
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='recording')
    session_type = models.CharField(max_length=20, choices=SESSION_TYPE_CHOICES, default='web')
    # 录制模式（创建意图持久化）：此前只在前端 ?mode=ai 传递，退出/直链进入即丢失，
    # 导致 AI 会话停止后不自动提交生成任务——落库后列表/进入均可还原
    mode = models.CharField(max_length=10, choices=MODE_CHOICES, default='manual')
    # 录制要素入库（US-ENTRY-01，BR-10）：录制对话框收集，「保存为用例」时透传到用例属性
    screenshot_all = models.BooleanField(default=True, help_text='逐步截图（保存时透传到 TestCase.screenshot_all）')
    retry_count = models.IntegerField(default=1, help_text='重试次数（保存时透传到 TestCase.retry_counts）')
    # HTTPS 证书放行（US-ENV-01 会话级覆盖）：NULL=继承项目级取值；True/False=本会话
    # 显式覆盖（创建时定型，进行中会话不受项目级后续修改影响）
    ignore_https_errors = models.BooleanField(
        null=True, blank=True, default=None,
        help_text='HTTPS 证书放行（会话级覆盖；NULL=继承项目级）')
    # 双向绑定（US-ENTRY-01，BR-6）：「保存为用例」成功后写入，两侧列表互相跳转溯源
    bound_case = models.ForeignKey(
        'TestCase', on_delete=models.SET_NULL, null=True, blank=True,
        related_name='source_sessions', help_text='本会话保存到的用例')
    auth_mode = models.CharField(
        max_length=10, choices=AUTH_MODE_CHOICES, default='inherit',
        help_text='会话登录态策略：继承 / 指定 / 明确不注入')
    # 启动登录态按 auth_mode 解析；anonymous 时忽略此字段且不注入；
    # 服务端创建 context 时注入解析后的 storage_state，浏览器打开即已登录
    auth_profile = models.ForeignKey(
        'AuthProfile', on_delete=models.SET_NULL, null=True, blank=True,
        related_name='record_sessions', help_text='本会话启动注入的登录态')
    # 登录态注入后失效检测反馈（US-AUTH-02 BR-4/API-4）：normal=正常 / invalid=被
    # 重定向回登录页判定失效（会话侧提示刷新引导）
    auth_status = models.CharField(max_length=20, default='normal',
                                   help_text='登录态注入状态（normal/invalid）')
    # 视口分辨率（US-ENV-02）：{'width': int, 'height': int}；创建时确定不可改；
    # NULL=录制端回退现状 {'width':1280,'height':720}（服务侧各浏览器通道同走该有效值）
    viewport = models.JSONField(
        null=True, blank=True, default=None,
        help_text='视口分辨率（宽 320~3840 / 高 240~2160；NULL=录制端回退 1280x720）')
    # 执行本会话的 Agent（US-AGENT-03）：NULL=存量/平台自建会话（零回填）；
    # Agent 吊销/删除置空（会话留痕不随之消失）
    agent = models.ForeignKey(
        'Agent', on_delete=models.SET_NULL, null=True, blank=True,
        related_name='record_sessions', help_text='执行本会话的 Agent（NULL=平台自建/存量会话）')
    # 录制前置链（US-RECORD-05）：服务端录制浏览器先在同一 context/page 原地执行
    # 声明的录制形态前置用例，再注入 recorder.js 开录；空列表=无前置（零回归）
    pre_cases = models.JSONField(default=list, blank=True,
                                 help_text='录制前按序原地执行的前置用例 id 列表')
    # 前置链生成的 {{chain.x}} 变量（内存生成 → 逐步累积落库，供后续前置/录制复用）；
    # 仅业务变量，不含 storage_state/密码等任何凭证
    pre_chain_vars = models.JSONField(default=dict, blank=True,
                                      help_text='前置链已生成的链级变量')
    # 预备进度/失败留痕（US-RECORD-05）：跨进程/轮询持久化，序列化仅派生安全子集
    # （prep_progress），绝不回显 storage_state 或 secret
    prep_state = models.JSONField(default=dict, blank=True,
                                  help_text='前置预备进度与失败留痕（prep_progress 数据源）')
    # 前置来源快照（H5 漂移检测）：{case_id: {source_session_id, step_count,
    # steps_fingerprint}}；绑定时写入，每次预备前重算比对，不一致不跑并由用户确认
    pre_case_snapshot = models.JSONField(
        default=dict, blank=True,
        help_text='前置来源快照（漂移检测，不落凭证）')

    class Meta:
        db_table = 'ui_recordsession'
        ordering = ['-created_at']

    def __str__(self):
        return f'{self.name} ({self.get_status_display()})'


class RecordStep(BaseModel):
    """录制步骤（会话删除级联；seq 在会话内唯一）。"""

    # US-ELEM-04：动作中文下拉可编辑（步骤编辑器动作切换），choices 补齐录制器实际产出
    # 的动作族（dblclick/contextmenu/scroll/drag/upload/download/key_press/switch_tab），
    # 仅影响校验口径，DB 存储不变
    ACTION_CHOICES = [
        ('click', '点击'), ('input', '输入'), ('open', '打开URL'),
        ('select_option', '选择'),  # #109 原生 select
        ('assert_text', '文本断言'), ('assert_visible', '可见断言'),
        ('assert_count', '计数断言'),  # US-ASSERT-02
        ('assert_attribute', '属性断言'),  # #112
        ('assert_url', 'URL 断言'),  # #112
        ('assert_title', '标题断言'),  # #112
        ('assert_hidden', '不可见断言'),  # #112
        ('hover', '悬停'),  # #110 独立悬停步骤
        ('wait', '等待'), ('sleep', '休眠'),
        ('dblclick', '双击'), ('contextmenu', '右键'),  # US-ELEM-04
        ('scroll', '滚动'), ('drag', '拖拽'),  # US-ELEM-04
        ('upload', '上传'), ('download', '下载断言'),  # US-ELEM-04
        ('key_press', '按键'), ('switch_tab', '切换标签页'),  # US-ELEM-04
    ]

    session = models.ForeignKey(RecordSession, on_delete=models.CASCADE, related_name='steps')
    seq = models.PositiveIntegerField(help_text='执行顺序')
    action = models.CharField(max_length=20, choices=ACTION_CHOICES)
    label = models.CharField(max_length=50, blank=True, default='',
                             help_text='步骤业务段标签（#114 数据表「跳过.标签」控制列）')
    method = models.CharField(max_length=50, blank=True, help_text='定位方式')
    value = models.CharField(max_length=500, blank=True, help_text='定位值')
    input_value = models.CharField(max_length=500, blank=True, help_text='输入值（input动作时使用）')
    tag_html = models.TextField(blank=True, help_text='HTML快照（用于自愈匹配）')
    elem_index = models.IntegerField(default=0, help_text='定位到多个时取第几个（选项步骤为容器内序号，US-SELECTOR-01）')
    locators = models.JSONField(default=list, blank=True, help_text='备用定位候选（US-REPAIR-01）')
    element = models.ForeignKey(
        Element, on_delete=models.SET_NULL, null=True, blank=True, related_name='record_steps'
    )
    extra = models.JSONField(default=dict, blank=True, help_text='扩展信息（坐标、截图等）')

    class Meta:
        db_table = 'ui_recordstep'
        unique_together = [['session', 'seq']]
        ordering = ['seq']

    def __str__(self):
        return f'{self.session.name} - Step {self.seq}: {self.action}'


class AuthProfile(BaseModel):
    """登录态档案（US-AUTH-01）：一次登录多处复用的存储载体。

    维度唯一 (project, host, name)：重复捕获=覆盖更新同一条（无历史版本，BR-1）。
    安全红线（BR-4）：storage_state 是会话凭证（等同密码）——序列化白名单永不回显、
    仅项目成员+staff、不进日志；下发端点属 US-AUTH-02。
    is_default：环境默认标记（每 project+host 至多一个，条件唯一约束；解析语义归 AUTH-02）。
    source_session（US-AUTH-02 BR-5）：重放提取创建时记录来源登录会话，供一键重放刷新；
    半自动手工捕获来源为空（此类 profile 刷新只能回退手工重新捕获）。
    """

    project = models.ForeignKey(
        'core.Project', on_delete=models.CASCADE, related_name='auth_profiles')
    host = models.CharField(max_length=500, help_text='目标环境地址')
    name = models.CharField(max_length=100, help_text='登录态名称')
    storage_state = models.JSONField(default=dict, help_text='Playwright storage_state 导出物（cookies+localStorage；永不回显）')
    last_refreshed_at = models.DateTimeField(help_text='最近刷新时间（重复捕获覆盖时刷新）')
    is_default = models.BooleanField(default=False, help_text='环境默认标记（每环境至多一个）')
    source_session = models.ForeignKey(
        'RecordSession', on_delete=models.SET_NULL, null=True, blank=True,
        related_name='derived_auth_profiles',
        help_text='重放提取来源登录会话（供一键重放刷新；手工捕获为空）')

    class Meta:
        db_table = 'ui_authprofile'
        unique_together = [['project', 'host', 'name']]
        ordering = ['-last_refreshed_at']
        constraints = [
            models.UniqueConstraint(
                fields=['project', 'host'], condition=Q(is_default=True),
                name='ui_authprofile_default_per_env'),
        ]

    def __str__(self):
        return f'{self.name} ({self.host})'


class AgentFileArtifact(BaseModel):
    """Agent 文件通道产物元数据（#96）：action_result 的 uploaded/artifact 落库。

    只记元数据不存文件本体：upload 记平台素材文件名；download 记产物句柄
    ``artifact_ref = downloads/<session_id>/<filename>``，文件本体由 7 天清理任务回收。
    """

    ACTION_CHOICES = [
        ('upload', '上传'),
        ('download', '下载'),
    ]

    session = models.ForeignKey(
        RecordSession, on_delete=models.CASCADE, related_name='file_artifacts')
    step_id = models.IntegerField(
        null=True, blank=True, help_text='关联录制步骤（预留，可为空）')
    action = models.CharField(max_length=20, choices=ACTION_CHOICES)
    filename = models.CharField(max_length=255)
    size = models.BigIntegerField(default=0)
    sha256 = models.CharField(max_length=64, blank=True, default='')
    artifact_ref = models.CharField(
        max_length=500, blank=True, default='',
        help_text='产物引用 downloads/<session_id>/<filename>')
    skipped = models.BooleanField(default=False)
    reason = models.CharField(max_length=50, blank=True, default='')
    meta = models.JSONField(default=dict, blank=True)

    class Meta:
        db_table = 'ui_agentfileartifact'
        ordering = ['-id']
        indexes = [models.Index(fields=['session', 'action'])]

    def __str__(self):
        return f'{self.action}:{self.filename} ({self.session_id})'


class RecordSessionOperation(BaseModel):
    """录制创建编排 operation（#128 D1，批二）：创建请求的幂等/补偿/清理留痕载体。

    边界（设计 record-create-operation-2026-10-28 §三/§四）：operation 只管「创建编排
    生命周期」，attempt 管「前置执行生命周期」；收口只看会话终态，attempt 内部迁移
    （含 cleaned/lost）不改 operation（D-6）。executor 创建后不可变（不存在 Agent 失败
    转本地重试）。红线：存量 RecordSession 不回填本表；storage_state/secrets 不得进入
    任何字段或日志；仅终态（closed/abandoned/failed）参与 7 天滚动清理。
    C-16 影响面：纯新增表，零回填、不触碰存量表数据；回滚=删除本迁移（无数据迁移）。
    """

    STATUS_CHOICES = [
        ('pending', '待派发'),
        ('dispatched', '已派发'),
        ('started', '已启动'),
        ('compensating', '补偿清理中'),
        ('closed', '已收口'),
        ('abandoned', '已放弃'),
        ('failed', '失败'),
    ]
    EXECUTOR_CHOICES = [
        ('local', '平台本地'),
        ('agent', 'Agent 执行'),
    ]

    operation_id = models.UUIDField(
        unique=True, help_text='前端每次提交生成（uuid）；重试复用同值，编辑后换新')
    project = models.ForeignKey(
        'core.Project', on_delete=models.CASCADE, related_name='record_operations')
    executor = models.CharField(
        max_length=10, choices=EXECUTOR_CHOICES,
        help_text='创建时由请求是否携带 agent 决定；创建后不可变')
    agent = models.ForeignKey(
        Agent, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='record_operations', help_text='agent 路径记录目标 Agent')
    request_fingerprint = models.CharField(
        max_length=64, help_text='创建参数规范化 JSON 的 sha256（剔除 operation_id 本身）')
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='pending')
    session = models.ForeignKey(
        RecordSession, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='operations',
        help_text='关联会话；会话删除后保留本表清理结果（SET_NULL）')
    cleanup_result = models.JSONField(
        null=True, blank=True, default=None,
        help_text='{stop_ok, resource_cleaned, attempts, last_error, finished_at}')

    class Meta:
        db_table = 'ui_recordsessionoperation'
        ordering = ['-created_at']

    def __str__(self):
        return f'{str(self.operation_id)[:8]} ({self.get_status_display()})'
