"""元素匹配服务（1.5.1）：录制步骤 ↔ 项目元素库。

1. 精确匹配：method + value 完全相同
2. 相似度建议：tag_html 比对（复用自愈模块的分字段加权算法 element_similarity，
   不做整串比对——整串比对是 P4-F3 误拒的根因，见指令偏差清单）
3. 批量匹配：对会话全部步骤执行，精确命中自动回填 element 外键
"""
import logging
from typing import Any, Dict, List, Optional

from django.db import transaction

from apps.ui_auto.models import Element, RecordSession, RecordStep
from client_runtime.public.self_healing import element_similarity

logger = logging.getLogger(__name__)

# 相似度建议阈值（建议级，低于自愈回写的 0.7——建议仅提示，人工确认后才用）
SIMILARITY_SUGGEST_THRESHOLD = 0.5
# 单次建议返回的最大候选数
MAX_SUGGESTIONS = 5
# 参与匹配的动作类型（US-RECORDUX-01 BR-9 拍板扩展：纳入带定位新动作；
# open/wait/sleep/dialog/switch_tab/scroll 等无元素定位语义的动作不参与）
MATCHABLE_ACTIONS = ('click', 'input', 'select_option', 'assert_text', 'assert_visible',
                     'assert_count', 'assert_attribute', 'assert_hidden',
                     'key_press', 'dblclick', 'contextmenu', 'drag', 'upload',
                     'hover')


class ElementMatcher:
    """元素匹配器（全部静态方法，无状态）。"""

    @staticmethod
    def exact_match(project_id: int, method: str, value: str) -> Optional[Element]:
        """精确匹配：method + value 完全相同（项目内）。"""
        if not method or not value:
            return None
        return Element.objects.filter(
            project_id=project_id, method=method, value=value,
        ).first()

    @staticmethod
    def suggest_candidates(project_id: int, tag_html: str, limit: int = MAX_SUGGESTIONS) -> List[Dict]:
        """相似度建议：tag_html 与库中元素比对，返回按相似度降序的候选。"""
        if not tag_html:
            return []

        candidates = Element.objects.filter(project_id=project_id).exclude(tag_html='')
        scored = []
        for el in candidates:
            sim = element_similarity(el.tag_html, tag_html)
            if sim >= SIMILARITY_SUGGEST_THRESHOLD:
                scored.append({
                    'element': el,
                    'similarity': round(sim, 3),
                    'matched_by': 'tag_html',
                })

        scored.sort(key=lambda x: x['similarity'], reverse=True)
        return scored[:limit]

    @staticmethod
    def match_step(step: RecordStep) -> Dict[str, Any]:
        """单个步骤匹配：先精确，失败出相似建议。"""
        if step.action not in MATCHABLE_ACTIONS:
            return {'step_id': step.id, 'matched': False, 'element_id': None, 'suggestions': []}

        project_id = step.session.project_id

        element = ElementMatcher.exact_match(project_id, step.method, step.value)
        if element:
            return {
                'step_id': step.id,
                'matched': True,
                'element_id': element.id,
                'element_name': element.name,
                'suggestions': [],
            }

        suggestions = ElementMatcher.suggest_candidates(project_id, step.tag_html)
        return {
            'step_id': step.id,
            'matched': False,
            'element_id': None,
            'suggestions': [
                {
                    'element_id': s['element'].id,
                    'element_name': s['element'].name,
                    'method': s['element'].method,
                    'value': s['element'].value,
                    'similarity': s['similarity'],
                }
                for s in suggestions
            ],
        }

    @staticmethod
    @transaction.atomic
    def match_session_steps(session_id: int, auto_apply_exact: bool = True,
                            since_seq: int = None) -> Dict[str, Any]:
        """会话批量匹配：精确命中且 auto_apply_exact 时回填 step.element（建议不回填，人工确认）。

        since_seq（US-RECORDUX-01 BR-5）：仅对 seq > 水位的步骤跑匹配（增量轮询用，
        不全量重跑）；None=全量（既有手动批量匹配口径）。
        回填口径（BR-7 拍板）：仅填仍为空位的 element FK，不覆盖非空（手工确认不覆盖 BR-6）。
        """
        session = RecordSession.objects.get(id=session_id)
        steps = session.steps.all().order_by('seq')
        if since_seq is not None:
            steps = steps.filter(seq__gt=since_seq)

        total = exact_matched = has_suggestions = unmatched = 0
        details = []

        for step in steps:
            total += 1
            result = ElementMatcher.match_step(step)

            if result['matched']:
                exact_matched += 1
                if auto_apply_exact and step.element_id is None:
                    step.element_id = result['element_id']
                    step.save(update_fields=['element'])
            elif result['suggestions']:
                has_suggestions += 1
            else:
                unmatched += 1

            details.append(result)

        logger.info(
            f'会话 {session_id} 匹配完成: total={total}, exact={exact_matched}, '
            f'suggest={has_suggestions}, unmatched={unmatched}, since_seq={since_seq}'
        )
        return {
            'total': total,
            'exact_matched': exact_matched,
            'has_suggestions': has_suggestions,
            'unmatched': unmatched,
            'details': details,
        }
