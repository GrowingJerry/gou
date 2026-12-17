"""报告步骤中文口径服务（US-METRICS-03）：把 steps.jsonl / 报告步骤补 action_label。

单一事实源是 ``client_runtime.public.step_labels``（客户端同源分发）：句式组装与「值」
取法都在那里的 ``label_for_step``，本模块只做逐步骤贴标签，不另写上下文规则。

**不在服务端按定位值回查元素名**：HTML 报告由客户端离线渲染、拿不到元素库，若服务端
额外补名会导致同一报告 Web 与 HTML 文案不一致（AC-5 三面收敛优先）；内联定位步骤
统一回退定位摘要（AC-3）。

US-ELEM-04 N3：失败行附 ``locator_desc``（元素名取自 steps.jsonl 既有字段；未绑定
步骤由 ``locator_describe.describe_target`` 规则生成——纯函数、无 DB 回查，不破坏
AC-5 口径）。
"""
import logging

from apps.ui_auto.services import locator_describe
from client_runtime.public import step_labels

logger = logging.getLogger(__name__)


def enrich_steps(project_id, steps):  # project_id 预留：未来如做统一名称注入再启用
    """逐步骤附 ``action_label`` 与 ``locator_desc``（浅拷贝，不改入参）；空列表原样返回。"""
    if not steps:
        return []
    enriched = []
    for step in steps:
        item = dict(step)
        item['action_label'] = step_labels.label_for_step(item)
        # US-ELEM-04：元素名优先（steps.jsonl 既有字段），否则人话描述兜底
        item['locator_desc'] = (
            str(item.get('element_name') or '').strip()
            or locator_describe.describe_target(item.get('target'))
        )
        enriched.append(item)
    return enriched
