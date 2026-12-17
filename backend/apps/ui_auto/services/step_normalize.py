"""步骤归一化公共服务（US-PIPELINE-01：人工/AI 链路同一入口调用）。

确定性规则集（只维护一份）：
- 聚焦 click：click 后紧跟同 value 的 input → 丢弃该 click
- 上传触发 click：upload 前连续 click 链丢弃（US-RECORD-03 BR-7）
- 双击配对 click：dblclick 前同目标 click 丢弃（US-RECORD-04）
- 同目标连续 input（action='input' 且 value 相同）→ 只留最后一条（保留最终值）
- 重试折叠（US-PIPELINE-02）：屏障切段后，同目标（复合键）多次 input 留最后一次，
  重试区内同按钮重复 click 只留最后一次；穿插非 click 动作则放弃该组（BR-8/9/10）

口径（story R-2）：**生成期内存合并，DB 步骤原样保留**——会话页步骤列表不变，
只有生成产物（脚本/提示词）是合并后视图。

入参双态（duck-typing）：payload dict（AI 链路）与 RecordStep ORM 实例（人工链路）
均可直接传入，返回原类型对象列表（element FK/敏感标记/extra 随实例保留）。
"""


def _get(step, key):
    """dict / ORM 双态取值。"""
    if isinstance(step, dict):
        return step.get(key)
    return getattr(step, key, None)


# 屏障动作（US-PIPELINE-02 BR-8 拍板清单）：阻断折叠窗口——页面跳转/状态变化后
# "最终值=最后一次"语义不成立，屏障两侧的同目标 input 不跨屏障折叠。
# click/input 不阻断；其余动作（scroll/drag/key_press/wait 等）不阻断窗口，
# 但出现在组跨度内即放弃该组折叠（BR-10 保守口径）。
_BARRIER_ACTIONS = frozenset({
    'open', 'switch_tab', 'assert', 'assert_text', 'assert_visible', 'assert_count',
    'assert_attribute', 'assert_url', 'assert_title', 'assert_hidden',
    'dialog', 'upload', 'download',
})


def _target_key(step):
    """"同一目标"判定复合键（BR-9 拍板）：method+value+elem_index+frame_chain+tab_id
    全等才算同一目标——同名多实例（elem_index 区分）与 frame/tab 边界不越。"""
    extra = _get(step, 'extra') or {}
    fc = extra.get('frame_chain')
    return (_get(step, 'method'), _get(step, 'value'), _get(step, 'elem_index') or 0,
            tuple(fc) if isinstance(fc, list) else fc, extra.get('tab_id'))


def _collapse_retries(steps: list) -> list:
    """重试折叠（US-PIPELINE-02 BR-1/BR-8/BR-9/BR-10）：确定性纯函数，list→list。

    算法：屏障切段 → 段内 input 按复合键分组 → 组首末条之间仅允许 click（否则放弃
    该组）→ 可折叠组把最后一次 input 的值前置到组首次位置（BR-1 修订，issue #21：
    穿插 click 可能依赖"已填充"状态，留最后位置会让其悬空）；重试区（组跨度 +
    末条后连续 click 段）内同键 click 只留最后一次。保序输出。
    """
    n = len(steps)
    drop = set()
    replace_at = {}  # 折叠组首次位置 → 末次位置（值前置，issue #21）
    # 屏障切段（屏障步本身始终保留）
    win_start = 0
    bounds = []
    for idx, s in enumerate(steps):
        if _get(s, 'action') in _BARRIER_ACTIONS:
            bounds.append(idx)
    segments = []  # [start, end) 非屏障步区间
    prev = 0
    for b in bounds:
        if b > prev:
            segments.append((prev, b))
        prev = b + 1
    if prev < n:
        segments.append((prev, n))

    for lo, hi in segments:
        # 段内 input 按复合键分组（保首次出现序）
        groups = {}
        for i in range(lo, hi):
            if _get(steps[i], 'action') == 'input':
                groups.setdefault(_target_key(steps[i]), []).append(i)
        for positions in groups.values():
            if len(positions) < 2:
                continue
            first, last = positions[0], positions[-1]
            # 组跨度内仅允许 click 与自身 input；其它动作类型 → 放弃该组（BR-10）
            foldable = all(
                _get(steps[k], 'action') == 'click' or k in positions
                for k in range(first + 1, last))
            if not foldable:
                continue
            # 折叠：最后一次 input 的"值"前置到该组首次位置（BR-1 修订，issue #21：
            # 穿插 click 可能依赖"已发生过填充"的页面状态——如密码可见性眼睛图标
            # 需框内有值才渲染；留最后位置会让它悬在唯一填充之前，回放必挂。
            # 最终值=最后一次的覆盖语义不变；保留行的掩码/element FK 随行）
            drop.update(positions[:-1])
            replace_at[first] = last
            drop.add(last)  # 原最后位置改为由 replace_at 迁出（防重复保留）
            # 重试区 = [first..last] + last 之后连续 click 段；区内同键 click 留最后
            region_end = last + 1
            while region_end < hi and _get(steps[region_end], 'action') == 'click':
                region_end += 1
            clicks = {}
            for k in range(first, region_end):
                if _get(steps[k], 'action') == 'click':
                    clicks.setdefault(_target_key(steps[k]), []).append(k)
            for cpos in clicks.values():
                if len(cpos) >= 2:
                    drop.update(cpos[:-1])

    out = []
    for i, s in enumerate(steps):
        if i in replace_at:
            out.append(steps[replace_at[i]])  # 首次位置放最后一次（值前置）
        elif i not in drop:
            out.append(s)
    return out


def normalize_steps(steps: list) -> list:
    """录制步骤预合并（防机械转写击键分段与聚焦点击）。

    - 聚焦 click：后紧跟同 value input → 丢
    - 上传触发 click：upload 前连续 click 链丢弃（BR-7 归并——组件封装场景
      外层按钮 click → 隐藏 input click → upload，链上所有 click 对回放都冗余；
      留着会弹原生文件选择框卡死回放）
    - 双击配对 click：dblclick 前同目标 click 丢弃（US-RECORD-04 归并——浏览器
      双击天然伴随 1~2 次 click 事件，回放 dblclick 一步到位，单击步冗余）
    - 同目标连续 input（action='input' 且 value 相同）→ 只留最后一条（保留最终值）
    - 重试折叠（US-PIPELINE-02）：窗口级折叠最后执行（规则定序 R-4：
      相邻级规则先收敛，窗口级折叠兜底；同输入必同输出，无开关）
    - 其余步骤原样保留，输出顺序保持（seq 由调用方按需重排，不要求连续）
    """
    out = []
    i = 0
    n = len(steps)
    while i < n:
        step = steps[i]
        action = _get(step, 'action')
        value = _get(step, 'value')
        # 聚焦 click：后紧跟同 value input → 丢
        if (action == 'click' and i + 1 < n
                and _get(steps[i + 1], 'action') == 'input'
                and _get(steps[i + 1], 'value') == value):
            i += 1
            continue
        # 上传触发 click：upload 前连续的 click 链一并丢弃（BR-7 归并——组件封装场景
        # 外层按钮 click → 隐藏 input click → upload，链上所有 click 对回放都冗余；
        # 留着会弹原生文件选择框卡死回放）
        if action == 'upload':
            while out and _get(out[-1], 'action') == 'click':
                out.pop()
            out.append(step)
            i += 1
            continue
        # 双击配对 click：dblclick 前同目标 click 一并丢弃（US-RECORD-04 归并——浏览器
        # 双击天然伴随 1~2 次 click 事件，回放 dblclick 一步到位，单击步冗余）
        if action == 'dblclick':
            while out and _get(out[-1], 'action') == 'click' and _get(out[-1], 'value') == value:
                out.pop()
            out.append(step)
            i += 1
            continue
        # input 分段：向后扫描同目标连续 input，只留最后一条
        if action == 'input':
            j = i
            while (j + 1 < n
                   and _get(steps[j + 1], 'action') == 'input'
                   and _get(steps[j + 1], 'value') == value):
                j += 1
            out.append(steps[j])
            i = j + 1
            continue
        out.append(step)
        i += 1
    return _collapse_retries(out)
