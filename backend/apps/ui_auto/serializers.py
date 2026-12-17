from django.utils import timezone
from rest_framework import serializers

from apps.core.utils.validators import is_valid_host
from apps.ui_auto.models import (
    Agent, AuthProfile, Element, HealCandidate, PlanRun, PlanStage, RecordSession,
    RecordStep, SuiteRun, TestPlan, TestSuite, TestCase, TestReport,
)
from apps.ui_auto.services import locator_describe, prep_attempt as prep_attempt_service


def success_duration_map(case_ids):
    """各用例最近一次 status='success' 报告（finished_at 最新）的耗时毫秒值映射。

    一次 grouped 查询（filter case_id__in + 按 case 取首个命中即最新）；无成功记录/
    缺时间戳的用例不出现在结果里（调用侧 .get() 得 None）。
    列表端批量预取与 serializer 行级兜底共用同一实现。
    """
    duration_map = {}
    ids = list(case_ids or [])
    if not ids:
        return duration_map
    reports = (
        TestReport.objects
        .filter(case_id__in=ids, status='success',
                started_at__isnull=False, finished_at__isnull=False)
        .order_by('case_id', '-finished_at')
        .values('case_id', 'started_at', 'finished_at')
    )
    for r in reports:  # 已按 case_id + finished_at 倒序，首个命中即最近一次
        if r['case_id'] not in duration_map:
            delta = r['finished_at'] - r['started_at']
            duration_map[r['case_id']] = int(delta.total_seconds() * 1000)
    return duration_map


class TestCaseSerializer(serializers.ModelSerializer):
    # 最近执行信息（列表视图 Subquery 注解提供；create/detail 等未注解场景返回 None）
    last_run_status = serializers.SerializerMethodField()
    last_run_id = serializers.SerializerMethodField()
    last_run_at = serializers.SerializerMethodField()
    # 来源录制会话（US-ENTRY-01 AC-4 双向溯源；同为列表 Subquery 注解）
    source_session_id = serializers.SerializerMethodField()
    source_session_name = serializers.SerializerMethodField()
    # 敏感值键名（US-SECRET-01 BR-2：序列化剔除值——任何响应仅含键名列表，绝不含真实值）
    secret_keys = serializers.SerializerMethodField()
    # 前置用例名称（US-REUSE-01：按 pre_cases id 顺序查名，供编辑对话框已选列表回显）
    pre_case_names = serializers.SerializerMethodField()
    # 前置链路可视（#74）：[{id, name, last_duration_ms}] 按 pre_cases id 序透出
    # 各前置名称 + 最近一次成功执行的耗时（毫秒，无成功记录 None）
    pre_case_items = serializers.SerializerMethodField()
    # 行自身最近一次成功执行耗时（毫秒，None=无记录）——列表端随 context 预取透出，
    # 供编辑对话框新勾选前置（不在本行 pre_case_items）取耗时（P7）
    last_duration_ms = serializers.SerializerMethodField()
    # US-RECORD-05：可作录制前置（有来源录制会话且该会话有步骤的录制形态用例）
    is_pre_recordable = serializers.SerializerMethodField()
    # #126：前置软失效标记（只读透出；由删除置标 / 执行确认或编辑重绑清标）
    pre_case_stale = serializers.BooleanField(read_only=True)
    # 前置执行后导出会话登录态（#41）：模型字段 default=False，随 ModelSerializer 自动透出+可写；
    # 编排消费（前置成功后导出 storage_state 供主用例注入）由执行链路负责

    class Meta:
        model = TestCase
        fields = [
            'id', 'name', 'script_name', 'retry_counts',
            'join_concurrency', 'join_monitor', 'screenshot_all', 'created_at',
            'last_run_status', 'last_run_id', 'last_run_at', 'last_duration_ms',
            'source_session_id', 'source_session_name', 'secret_keys', 'auth_mode', 'auth_profile',
            'pre_cases', 'pre_case_names', 'pre_case_items', 'export_session_state',
            'pre_case_stale',
            'is_pre_recordable',
            'data_sheet',
            'viewport',  # US-ENV-02：用例产物内嵌录制视口（NULL=执行端回退 1920x1080 现状）
        ]

    @staticmethod
    def _annotated(obj, name):
        return getattr(obj, name, None)

    def validate(self, attrs):
        mode = attrs.get('auth_mode', serializers.empty)
        profile = attrs.get('auth_profile', serializers.empty)
        if mode is serializers.empty:
            if profile is not serializers.empty:
                attrs['auth_mode'] = 'profile' if profile is not None else 'inherit'
            return attrs
        if mode == 'anonymous':
            if profile is not serializers.empty and profile is not None:
                raise serializers.ValidationError({
                    'auth_profile': '明确不注入时不能同时指定登录态'})
            attrs['auth_profile'] = None
        elif mode == 'inherit':
            if profile is not serializers.empty and profile is not None:
                raise serializers.ValidationError({
                    'auth_profile': '跟随环境/测试集时不能同时指定登录态'})
            attrs['auth_profile'] = None
        else:
            if profile is not serializers.empty and profile is None:
                raise serializers.ValidationError({
                    'auth_profile': '指定登录态策略需要选择档案'})
            if (profile is serializers.empty
                    and (self.instance is None or self.instance.auth_profile_id is None)
                    and (self.instance is None or self.instance.auth_mode != 'profile')):
                raise serializers.ValidationError({
                    'auth_profile': '指定登录态策略需要选择档案'})
        return attrs

    def validate_viewport(self, value):
        """US-ENV-02：{'width','height'} 或 'WxH' 形态+范围校验——委托服务层
        parse_viewport（审核微项：与会话创建/重录/转正同口径，单一实现）。"""
        if value is None:
            return value
        from apps.ui_auto.services.recorder_service import parse_viewport
        parsed, err = parse_viewport(value)
        if err:
            raise serializers.ValidationError(err)
        return parsed

    def get_last_run_status(self, obj):
        return self._annotated(obj, 'last_run_status')

    def get_last_run_id(self, obj):
        return self._annotated(obj, 'last_run_id')

    def get_last_run_at(self, obj):
        return self._annotated(obj, 'last_run_at')
        read_only_fields = ['id', 'created_at']

    def get_source_session_id(self, obj):
        return self._annotated(obj, 'source_session_id')

    def get_source_session_name(self, obj):
        return self._annotated(obj, 'source_session_name')

    def get_secret_keys(self, obj):
        return sorted((obj.secrets or {}).keys())

    def get_pre_case_names(self, obj):
        ids = obj.pre_cases or []
        if not ids:
            return []
        # 列表端经 context 预取（与 pre_case_items 同一 pre_case_name_map，P6 消逐行查询）；
        # 详情端等无预取场景走 in 查询兜底
        name_map = self.context.get('pre_case_name_map')
        if name_map is None:
            name_map = dict(
                TestCase.objects.filter(id__in=ids).values_list('id', 'name'))
        return [name_map.get(pid, f'用例#{pid}') for pid in ids]

    def get_pre_case_items(self, obj):
        """#74：前置链路可视——按 pre_cases id 序返回 [{id, name, last_duration_ms}]。

        last_duration_ms = 该前置最近一次 status='success' 报告（finished_at 最新）
        的 finished_at - started_at 毫秒值；无成功记录/缺时间戳则 None。
        列表端经 context 预取（pre_case_name_map / success_duration_map）零逐行查询（P6）；
        详情端等无预取场景走现有两次 in 查询兜底（无逐 id 的 N+1）。
        """
        ids = obj.pre_cases or []
        if not ids:
            return []
        name_map = self.context.get('pre_case_name_map')
        if name_map is None:
            name_map = dict(
                TestCase.objects.filter(id__in=ids).values_list('id', 'name'))
        duration_map = self.context.get('success_duration_map')
        if duration_map is None:
            duration_map = success_duration_map(ids)
        return [
            {'id': pid,
             'name': name_map.get(pid, f'用例#{pid}'),
             'last_duration_ms': duration_map.get(pid)}
            for pid in ids
        ]

    def get_last_duration_ms(self, obj):
        """行自身最近一次成功执行耗时（毫秒）。context 预取优先（列表端同一次
        grouped 查询顺带）；无预取（详情端等）行级查询兜底。"""
        duration_map = self.context.get('success_duration_map')
        if duration_map is not None:
            return duration_map.get(obj.id)
        return success_duration_map([obj.id]).get(obj.id)

    def get_is_pre_recordable(self, obj):
        """US-RECORD-05：有来源录制会话且有步骤 → 可作录制前置。

        列表端由视图 Exists 注解直出（相关子查询，零额外查询）；详情/回包等
        未注解场景行级 exists 兜底。
        """
        annotated = getattr(obj, 'pre_recordable_annot', None)
        if annotated is not None:
            return bool(annotated)
        return RecordSession.objects.filter(
            bound_case_id=obj.id, steps__isnull=False).exists()


class ElementSerializer(serializers.ModelSerializer):
    # US-ELEM-01：来源枚举的中文展示（前端来源列直读，免维护枚举映射）
    source_display = serializers.CharField(source='get_source_display', read_only=True)
    # US-ELEM-02：元素库列表治理列——绑定用例数/绑定步骤数/失效待处理状态。
    # 列表视图用注解直出（零 N+1）；未注解场景（详情/新建回包）行级兜底查询。
    bound_case_count = serializers.SerializerMethodField()
    bound_step_count = serializers.SerializerMethodField()
    status = serializers.SerializerMethodField()
    status_display = serializers.SerializerMethodField()

    class Meta:
        model = Element
        fields = [
            'id', 'name', 'page', 'method', 'value',
            'tag_html', 'elem_index', 'locators', 'locators_version', 'created_at',
            # US-ELEM-01 M3 扩展列：来源列展示与孤儿治理消费方（US-ELEM-02）
            'auto_created', 'source', 'source_display',
            # US-ELEM-02 治理列
            'bound_case_count', 'bound_step_count', 'status', 'status_display',
            # US-ELEM-04：停用态（N1 写入口；执行链消费阻断）
            'disabled',
        ]
        # auto_created/source 由服务端决定（录制自动建库=record/True，手动入库=manual/False）
        read_only_fields = [
            'id', 'created_at', 'locators_version', 'auto_created', 'source',
            'bound_case_count', 'bound_step_count', 'status', 'status_display',
        ]

    def get_bound_case_count(self, obj):
        annotated = getattr(obj, 'bound_case_count', None)
        if annotated is not None:
            return annotated
        return (RecordStep.objects
                .filter(element=obj, session__bound_case__isnull=False,
                        session__bound_case__is_temp=False)
                .values('session__bound_case_id').distinct().count())

    def get_bound_step_count(self, obj):
        annotated = getattr(obj, 'bound_step_count', None)
        if annotated is not None:
            return annotated
        return RecordStep.objects.filter(element=obj).count()

    def get_status(self, obj):
        annotated = getattr(obj, 'pending_stale', None)
        if annotated is None:
            annotated = HealCandidate.objects.filter(
                element=obj, applied_at__isnull=True).exists()
        return 'stale' if annotated else 'normal'

    def get_status_display(self, obj):
        return '待处理' if self.get_status(obj) == 'stale' else '正常'


class TestReportSerializer(serializers.ModelSerializer):
    case_name = serializers.CharField(source='case.name', read_only=True, default='')
    project_id = serializers.IntegerField(source='project.id', read_only=True)

    class Meta:
        model = TestReport
        fields = [
            'id', 'project', 'project_id', 'case', 'case_name',
            'host', 'status', 'run_pid', 'total', 'passed', 'failed',
            'html_path', 'started_at', 'finished_at', 'created_at', 'pre_runs',
            'aborted',  # #50 审核：用户主动终止标记透出（报告页「用户终止」标签）
            # 失败原因（结构化）：报告详情页在无 HTML 报告时仍可展示原因
            'error_info',
        ]
        read_only_fields = ['id', 'created_at', 'started_at', 'finished_at']


class AgentSerializer(serializers.ModelSerializer):
    """Agent 对外口径（US-AGENT-03 API-4/5）：不含令牌任何形态。"""

    project_id = serializers.IntegerField(source='project.id', read_only=True)
    user_name = serializers.CharField(source='user.username', read_only=True, default='')

    class Meta:
        model = Agent
        fields = [
            'id', 'project', 'project_id', 'name', 'status', 'mode',
            'last_heartbeat_at', 'host_info', 'token_expires_at',
            'user', 'user_name', 'created_at', 'updated_at',
        ]
        read_only_fields = fields  # 全只读：Agent 仅经注册/吊销通道变更，无 PATCH 入口


class RecordSessionSerializer(serializers.ModelSerializer):
    project_name = serializers.CharField(source='project.name', read_only=True)
    created_by_name = serializers.CharField(source='created_by.username', read_only=True, default='')
    step_count = serializers.SerializerMethodField()
    bound_case_name = serializers.CharField(source='bound_case.name', read_only=True, default='')
    agent_name = serializers.CharField(source='agent.name', read_only=True, default='')
    # US-RECORD-05：前置链路可视 [{id,name,last_duration_ms}]（与用例端同口径耗时）
    pre_case_items = serializers.SerializerMethodField()
    # US-RECORD-05：预备进度（从 prep_state 安全派生；不含任何凭证/storage_state）
    prep_progress = serializers.SerializerMethodField()
    # WP5.6：Agent attempt 白名单派生（执行位置/阶段/断线可恢复/清理状态）
    prep_attempt = serializers.SerializerMethodField()

    class Meta:
        model = RecordSession
        fields = [
            'id', 'project', 'project_name', 'name', 'host',
            'status', 'session_type', 'mode', 'created_by', 'created_by_name',
            'step_count', 'screenshot_all', 'retry_count', 'ignore_https_errors',
            'bound_case', 'bound_case_name', 'auth_mode', 'auth_profile', 'auth_status',
            'viewport',  # US-ENV-02：视口分辨率透出（NULL=录制端回退 1280x720）
            'agent', 'agent_name',  # US-AGENT-03：执行会话的 Agent（NULL=平台自建/存量）
            # US-RECORD-05：录制前置链声明 + 链变量 + 派生进度
            # WP5.6：prep_attempt 白名单派生 attempt/执行位置/阶段/恢复清理状态
            'pre_cases', 'pre_case_items', 'pre_chain_vars', 'prep_progress',
            'prep_attempt',
            'created_at', 'updated_at',
        ]
        read_only_fields = ['id', 'project', 'status', 'auth_status', 'created_by',
                            'pre_chain_vars', 'created_at', 'updated_at']

    def get_step_count(self, obj):
        return obj.steps.count()

    def get_pre_case_items(self, obj):
        """US-RECORD-05：按 pre_cases 顺序返回 [{id, name, last_duration_ms}]。"""
        ids = list(obj.pre_cases or [])
        if not ids:
            return []
        name_map = self.context.get('pre_case_name_map')
        if name_map is None:
            name_map = dict(
                TestCase.objects.filter(id__in=ids).values_list('id', 'name'))
        duration_map = self.context.get('success_duration_map')
        if duration_map is None:
            duration_map = success_duration_map(ids)
        return [
            {'id': pid,
             'name': name_map.get(pid, f'用例#{pid}'),
             'last_duration_ms': duration_map.get(pid)}
            for pid in ids
        ]

    # prep_state 内允许外发的错误字段白名单（其余键一律丢弃，防凭证/内部态外泄）
    PREP_ERROR_KEYS = ('case_id', 'case_name', 'step_seq', 'step_action', 'error', 'screenshot')
    # 结构化错误增量键：仅在 prep_state 实际带该键时外发（旧会话保持原响应形状）
    PREP_ERROR_EXTRA_KEYS = ('code', 'category', 'message')
    # H5 漂移信息白名单：只透出 id/计数/文案，不含步骤明文或凭证
    PREP_DRIFT_KEYS = ('case_id', 'case_name', 'source_deleted', 'old_source_session_id',
                       'new_source_session_id', 'old_step_count', 'new_step_count', 'message')
    # WP5.6：attempt 外发白名单（阶段/执行位置与协议 session_state 同词表）
    PREP_PHASES = (
        prep_attempt_service.PHASE_DISPATCHED,
        prep_attempt_service.PHASE_RUNNING,
        prep_attempt_service.PHASE_SUCCEEDED_PENDING_ARM,
        prep_attempt_service.PHASE_ARMING,
        prep_attempt_service.PHASE_CLEANUP_PENDING,
        prep_attempt_service.PHASE_FINISHED,
    )
    PREP_EXECUTIONS = (prep_attempt_service.EXECUTION_LOCAL,
                       prep_attempt_service.EXECUTION_AGENT)

    def get_prep_progress(self, obj):
        """US-RECORD-05：由 prep_state/pre_chain_vars 安全派生预备进度对象。

        缺省（无前置/存量会话）返回全零进度；错误/漂移对象仅透出白名单字段。
        """
        state = obj.prep_state if isinstance(obj.prep_state, dict) else {}
        total = state.get('total')
        if not isinstance(total, int):
            total = len(obj.pre_cases or [])
        completed = state.get('completed')
        if not isinstance(completed, list):
            completed = []
        completed = [cid for cid in completed if isinstance(cid, int)]
        current_index = state.get('current_index')
        if not isinstance(current_index, int):
            current_index = len(completed)
        current_case_id = state.get('current_case_id')
        if not isinstance(current_case_id, int):
            current_case_id = None
        current_case_name = state.get('current_case_name')
        if not isinstance(current_case_name, str):
            current_case_name = ''
        estimated_ms = state.get('estimated_ms')
        if isinstance(estimated_ms, bool) or not isinstance(estimated_ms, int):
            estimated_ms = None
        error = state.get('error')
        if isinstance(error, dict):
            # 旧 6 键始终外发（前端旧卡片口径）；结构化增量键仅在存在时追加
            sanitized = {k: error.get(k) for k in self.PREP_ERROR_KEYS}
            sanitized.update({k: error[k] for k in self.PREP_ERROR_EXTRA_KEYS
                              if k in error})
            error = sanitized
        else:
            error = None
        drift = state.get('drift')
        if isinstance(drift, dict):
            drift = {k: drift.get(k) for k in self.PREP_DRIFT_KEYS}
        else:
            drift = None
        return {
            'current_index': current_index,
            'current_case_id': current_case_id,
            'current_case_name': current_case_name,
            'completed': completed,
            'total': total,
            'estimated_ms': estimated_ms,
            'error': error,
            'drift': drift,
        }

    def get_prep_attempt(self, obj):
        """WP5.6：从 prep_state 白名单派生 attempt/执行位置/阶段/恢复清理状态。

        无 attempt（无前置/存量/旧口径）返回 None。只透出协议已公开的非敏感身份与
        阶段：attempt_id、execution、phase、progress_seq、deadline_at、result_pending、
        cleanup_state、recoverable（Agent 截止前且未清理=断线可重连）。不含计划指纹、
        完整计划、secrets/storage_state/变量、取消原因或清理内部细节。
        """
        state = obj.prep_state if isinstance(obj.prep_state, dict) else {}
        attempt_id = state.get('attempt_id')
        if (not isinstance(attempt_id, str) or not 8 <= len(attempt_id) <= 64
                or not all(ch.isalnum() or ch in '-_' for ch in attempt_id)):
            return None
        execution = state.get('execution')
        execution = execution if execution in self.PREP_EXECUTIONS else None
        phase = state.get('internal_phase')
        phase = phase if phase in self.PREP_PHASES else None
        progress_seq = state.get('progress_seq')
        if isinstance(progress_seq, bool) or not isinstance(progress_seq, int):
            progress_seq = 0
        cleanup_state = state.get('cleanup_state')
        cleanup_state = (cleanup_state
                         if cleanup_state in prep_attempt_service.CLEANUP_STATES else None)
        deadline = prep_attempt_service.deadline_of(state)
        recoverable = bool(
            execution == prep_attempt_service.EXECUTION_AGENT
            and phase != prep_attempt_service.PHASE_FINISHED
            and cleanup_state is None
            and deadline is not None and timezone.now() < deadline)
        return {
            'attempt_id': attempt_id,
            'execution': execution,
            'phase': phase,
            'progress_seq': progress_seq,
            'deadline_at': deadline.isoformat() if deadline is not None else None,
            'result_pending': bool(state.get('result_pending')),
            'cleanup_state': cleanup_state,
            'recoverable': recoverable,
        }


class RecordStepSerializer(serializers.ModelSerializer):
    element_name = serializers.CharField(source='element.name', read_only=True, default='')
    # US-ELEM-04 N3：定位人话描述（绑定态=元素名；未绑定=规则描述，降级「自定义定位」）
    locator_desc = serializers.SerializerMethodField()

    # US-FAULT-01：步骤级容错三元组 extra.fault 允许的键
    FAULT_KEYS = ('timeout', 'retry', 'continue_on_fail')

    class Meta:
        model = RecordStep
        fields = [
            'id', 'session', 'seq', 'action', 'label', 'method', 'value',
            'input_value', 'tag_html', 'element', 'element_name', 'locator_desc',
            'extra', 'locators', 'created_at',
        ]
        # seq 只读：重排序一律走 reorder 端点（两阶段提交避开 unique_together），
        # element 保持可写（1.5 元素匹配回填要用）
        read_only_fields = ['id', 'session', 'seq', 'created_at']

    def get_locator_desc(self, obj):
        """US-ELEM-04 N3：绑定=元素名；未绑定=locator_describe 规则描述（纯函数）。"""
        if obj.element_id:
            element = getattr(obj, 'element', None)
            if element is not None:
                return element.name
            # 时序窗口内元素刚被删（SET_NULL 落库前）：回退人话描述兜底
        return locator_describe.describe(obj.method, obj.value)

    def validate_extra(self, value):
        """US-FAULT-01：extra.fault 容错三元组校验（extra 为整体替换语义）。

        无 fault 键 / fault 为 None 或空 dict = 未配置，直接放行（零回归）。
        """
        if not isinstance(value, dict):
            return value
        fault = value.get('fault')
        if fault is None or (isinstance(fault, dict) and not fault):
            return value
        if not isinstance(fault, dict):
            raise serializers.ValidationError('容错配置需为对象')
        unknown = sorted(set(fault) - set(self.FAULT_KEYS))
        if unknown:
            raise serializers.ValidationError(
                f'容错配置含不支持的字段：{"、".join(unknown)}')
        if 'timeout' in fault:
            t = fault['timeout']
            if isinstance(t, bool) or not isinstance(t, (int, float)) or not 1 <= t <= 300:
                raise serializers.ValidationError('超时需在 1~300 秒之间')
        if 'retry' in fault:
            r = fault['retry']
            if isinstance(r, bool) or not isinstance(r, int) or not 0 <= r <= 5:
                raise serializers.ValidationError('重试次数需在 0~5 之间')
        if 'continue_on_fail' in fault and not isinstance(fault['continue_on_fail'], bool):
            raise serializers.ValidationError('失败继续需为布尔值')
        # 动作约束（PATCH 时 instance 存在；create 场景本 serializer 基本不走，instance 为 None 则跳过）
        action = getattr(self.instance, 'action', None)
        if action == 'dialog':
            raise serializers.ValidationError('对话框步骤无可执行动作，不能配置容错')
        if action in ('open', 'switch_tab') and fault.get('continue_on_fail') is True:
            # open/switch_tab 失败继续会让后续步骤悬空
            raise serializers.ValidationError('导航/页态承载步骤不允许失败继续')
        return value


class SuiteSerializer(serializers.ModelSerializer):
    """测试集（US-SUITE-01 A-1/A-2/A-3）：列表/创建/编辑共用。

    case_count 与最近一轮运行三项由视图注解提供（Count + Subquery，列表零 N+1）；
    未注解场景（创建响应等）按成员表计数兜底。
    """

    purpose_tag_display = serializers.CharField(source='get_purpose_tag_display', read_only=True)
    auth_profile_name = serializers.CharField(
        source='auth_profile.name', read_only=True, default='')
    case_count = serializers.SerializerMethodField()
    last_run_status = serializers.SerializerMethodField()
    last_run_id = serializers.SerializerMethodField()
    last_run_at = serializers.SerializerMethodField()
    last_run_pass = serializers.SerializerMethodField()
    last_run_fail = serializers.SerializerMethodField()
    last_run_blocked = serializers.SerializerMethodField()

    class Meta:
        model = TestSuite
        fields = [
            'id', 'project', 'name', 'purpose_tag', 'purpose_tag_display',
            'environment', 'auth_profile', 'auth_profile_name', 'created_by',
            'case_count', 'last_run_status', 'last_run_id', 'last_run_at',
            'last_run_pass', 'last_run_fail', 'last_run_blocked',
            'created_at', 'updated_at',
        ]
        read_only_fields = ['id', 'project', 'created_by', 'created_at', 'updated_at']

    @staticmethod
    def _annotated(obj, name):
        return getattr(obj, name, None)

    def get_case_count(self, obj):
        annotated = self._annotated(obj, 'case_count')
        return obj.members.count() if annotated is None else annotated

    def get_last_run_status(self, obj):
        return self._annotated(obj, 'last_run_status')

    def get_last_run_id(self, obj):
        return self._annotated(obj, 'last_run_id')

    def get_last_run_at(self, obj):
        return self._annotated(obj, 'last_run_at')

    def get_last_run_pass(self, obj):
        return self._annotated(obj, 'last_run_pass')

    def get_last_run_fail(self, obj):
        return self._annotated(obj, 'last_run_fail')

    def get_last_run_blocked(self, obj):
        return self._annotated(obj, 'last_run_blocked')

    def _project_id(self):
        if self.instance is not None:
            return self.instance.project_id
        return self.context.get('project_id')

    def validate_name(self, value):
        """名称必填 + 项目内唯一（UniqueConstraint(project,name) 的 400 前置校验）。"""
        name = (value or '').strip()
        if not name:
            raise serializers.ValidationError('测试集名称必填')
        project_id = self._project_id()
        duplicate = TestSuite.objects.filter(project_id=project_id, name=name)
        if self.instance is not None:
            duplicate = duplicate.exclude(pk=self.instance.pk)
        if project_id and duplicate.exists():
            raise serializers.ValidationError('同名测试集已存在')
        return name

    def validate_environment(self, value):
        """BR-3：集级环境为空=沿用发起时的已激活环境；非空时必须是合法 host。"""
        environment = (value or '').strip()
        if environment and not is_valid_host(environment):
            raise serializers.ValidationError(
                '环境地址格式不正确（需 http(s):// 完整 URL，如 https://example.com）')
        return environment

    def validate_auth_profile(self, value):
        """BR-4：集级登录态只能取本项目档案（跨项目一律 400）。"""
        if value is None:
            return value
        if value.project_id != self._project_id():
            raise serializers.ValidationError('登录态不属于该项目')
        return value


class SuiteDetailSerializer(SuiteSerializer):
    """测试集详情（A-3）：额外透出成员用例 [{id,name,auth_profile,auth_profile_name}]。

    视图一次取回成员用例（suite_service.member_cases）经 context 传入，避免逐行查询。
    """

    cases = serializers.SerializerMethodField()

    class Meta(SuiteSerializer.Meta):
        fields = SuiteSerializer.Meta.fields + ['cases']

    def get_cases(self, obj):
        cases = self.context.get('member_cases')
        if cases is None:
            from apps.ui_auto.services.suite_service import member_cases
            cases = member_cases(obj)
        profile_ids = {c.auth_profile_id for c in cases if c.auth_profile_id}
        name_map = dict(
            AuthProfile.objects.filter(id__in=profile_ids).values_list('id', 'name'))
        return [
            {'id': c.id, 'name': c.name, 'auth_profile': c.auth_profile_id,
             'auth_profile_name': name_map.get(c.auth_profile_id, '')}
            for c in cases
        ]


class SuiteRunSerializer(serializers.ModelSerializer):
    """集运行聚合记录（A-7 运行历史 / A-8 详情轮询）：只读输出。"""

    status_display = serializers.CharField(source='get_status_display', read_only=True)
    trigger_source_display = serializers.CharField(
        source='get_trigger_source_display', read_only=True)
    # US-SUITE-02：相邻轮次 diff（视图批量挂载；首轮/详情端点无挂载时为 None）
    diff = serializers.SerializerMethodField()

    class Meta:
        model = SuiteRun
        fields = [
            'id', 'suite', 'run_no', 'status', 'status_display', 'total',
            'pass_count', 'fail_count', 'blocked_count', 'pass_rate', 'duration',
            'trigger_source', 'trigger_source_display', 'started_at', 'finished_at',
            'diff',
        ]
        read_only_fields = fields

    def get_diff(self, obj):
        return getattr(obj, 'diff', None)


class PlanStageSerializer(serializers.ModelSerializer):
    """计划阶段（US-PLAN-01）：卡片展示字段 + 门禁标签；用例数按集成员计数。"""

    gate_rule_display = serializers.CharField(source='get_gate_rule_display', read_only=True)
    suite_name = serializers.CharField(source='suite.name', read_only=True, default='')
    suite_case_count = serializers.SerializerMethodField()

    class Meta:
        model = PlanStage
        fields = [
            'id', 'plan', 'stage_no', 'name', 'suite', 'suite_name',
            'suite_case_count', 'gate_rule', 'gate_rule_display',
        ]
        read_only_fields = ['id', 'plan', 'stage_no']

    def get_suite_case_count(self, obj):
        if not obj.suite_id or obj.suite is None:
            return 0
        return obj.suite.members.filter(case__is_temp=False).count()


class PlanRunSerializer(serializers.ModelSerializer):
    """计划运行历史 / A-2 运行摘要（US-PLAN-02 增耗时与失败原因）。"""

    status_display = serializers.CharField(source='get_status_display', read_only=True)
    trigger_by_name = serializers.CharField(
        source='trigger_by.username', read_only=True, default='')
    duration_seconds = serializers.SerializerMethodField()

    class Meta:
        model = PlanRun
        fields = [
            'id', 'plan', 'run_no', 'status', 'status_display', 'current_stage_no',
            'trigger_by', 'trigger_by_name', 'started_at', 'finished_at',
            'duration_seconds', 'error', 'created_at',
        ]
        read_only_fields = fields

    def get_duration_seconds(self, obj):
        """运行耗时（秒）：终态 finished-started，running 取当前时间，paused 无耗时。"""
        if not obj.started_at or obj.status == 'paused':
            return None
        if obj.status == 'running':
            from django.utils import timezone
            end = timezone.now()
        else:
            end = obj.finished_at
        if end is None:
            return None
        return max(0, int((end - obj.started_at).total_seconds()))


class PlanRunStageProgressSerializer(serializers.Serializer):
    """A-2 阶段进度行（US-PLAN-02）：纯输出，数据由 build_plan_run_payload 组装。

    US-PLAN-03：suite_run_id 语义为「该阶段最近一轮 SuiteRun」（单轮场景与现状一致），
    多轮时计数取全部轮次按用例合并的结果，retry_rounds/known_issue_count 供重跑与
    已知问题展示。
    """

    stage_no = serializers.IntegerField()
    name = serializers.CharField(allow_blank=True)
    suite = serializers.IntegerField(allow_null=True)
    suite_name = serializers.CharField(allow_blank=True)
    gate_rule = serializers.CharField()
    gate_rule_display = serializers.CharField()
    status = serializers.CharField()
    suite_run_id = serializers.IntegerField(allow_null=True)
    total = serializers.IntegerField()
    pass_count = serializers.IntegerField()
    fail_count = serializers.IntegerField()
    blocked_count = serializers.IntegerField()
    pass_rate = serializers.FloatField()
    duration = serializers.IntegerField()
    retry_rounds = serializers.IntegerField()
    known_issue_count = serializers.IntegerField()
    started_at = serializers.DateTimeField(allow_null=True)
    finished_at = serializers.DateTimeField(allow_null=True)


class PlanSerializer(serializers.ModelSerializer):
    """计划列表/创建/编辑（US-PLAN-01 A-1~A-3）。

    stage_count 与最近 PlanRun 四项由视图注解提供（Count + Subquery，列表零 N+1）；
    未注解场景（创建/详情）按 stages/runs 关系兜底。
    """

    status_display = serializers.CharField(source='get_status_display', read_only=True)
    created_by_name = serializers.CharField(
        source='created_by.username', read_only=True, default='')
    stage_count = serializers.SerializerMethodField()
    last_run_status = serializers.SerializerMethodField()
    last_run_id = serializers.SerializerMethodField()
    last_run_at = serializers.SerializerMethodField()
    last_run_current_stage_no = serializers.SerializerMethodField()

    class Meta:
        model = TestPlan
        fields = [
            'id', 'project', 'name', 'goal', 'status', 'status_display',
            'created_by', 'created_by_name', 'stage_count',
            'last_run_status', 'last_run_id', 'last_run_at', 'last_run_current_stage_no',
            'created_at', 'updated_at',
        ]
        read_only_fields = ['id', 'project', 'status', 'created_by', 'created_at', 'updated_at']

    @staticmethod
    def _annotated(obj, name):
        return getattr(obj, name, None)

    def get_stage_count(self, obj):
        annotated = self._annotated(obj, 'stage_count')
        return obj.stages.count() if annotated is None else annotated

    def get_last_run_status(self, obj):
        return self._annotated(obj, 'last_run_status')

    def get_last_run_id(self, obj):
        return self._annotated(obj, 'last_run_id')

    def get_last_run_at(self, obj):
        return self._annotated(obj, 'last_run_at')

    def get_last_run_current_stage_no(self, obj):
        return self._annotated(obj, 'last_run_current_stage_no')

    def _project_id(self):
        if self.instance is not None:
            return self.instance.project_id
        return self.context.get('project_id')

    def validate_name(self, value):
        """名称必填 + 项目内唯一（UniqueConstraint(project,name) 的 400 前置校验）。"""
        name = (value or '').strip()
        if not name:
            raise serializers.ValidationError('计划名称必填')
        project_id = self._project_id()
        duplicate = TestPlan.objects.filter(project_id=project_id, name=name)
        if self.instance is not None:
            duplicate = duplicate.exclude(pk=self.instance.pk)
        if project_id and duplicate.exists():
            raise serializers.ValidationError('同名计划已存在')
        return name

    def validate_goal(self, value):
        return (value or '').strip()[:500]


class PlanDetailSerializer(PlanSerializer):
    """计划详情（A-3）：额外透出有序阶段列表。"""

    stages = PlanStageSerializer(many=True, read_only=True)

    class Meta(PlanSerializer.Meta):
        fields = PlanSerializer.Meta.fields + ['stages']
