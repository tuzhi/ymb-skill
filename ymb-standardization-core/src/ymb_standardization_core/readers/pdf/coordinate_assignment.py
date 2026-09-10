"""无框线 PDF 的整块归列；不确定文字必须留痕，不能按左端强行落列。"""

import json
import re


class CoordinateAmbiguityError(ValueError):
    """保留原始块和已恢复行；正式读取失败，probe 仍可验证模板表头。"""

    def __init__(self, ambiguities, rows):
        self.ambiguities = ambiguities
        self.rows = rows
        super().__init__(
            "coordinate_column_ambiguity: "
            + json.dumps(ambiguities, ensure_ascii=False)
        )


# 只吸收 PDF 浮点定位误差，不把正文越界解释为可接受的版式偏移。
_EPSILON = 0.01
# 一位小数可能仍在换行（如 +1,000,000.0 / 0），不能提前占用金额列。
_AMOUNT = re.compile(r"[+-]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d{2})?")
_MONEY_FIELDS = {"交易金额", "收入金额", "支出金额", "账户余额"}
_CURRENCY_AFFIXES = {"RMB", "CNY", "USD", "HKD", "EUR", "JPY", "人民币", "元", "￥", "¥", "$", "€"}


def _field_name(header, mapping):
    field = mapping.get(header, header)
    return field.get("field") if isinstance(field, dict) else field


def _complete_scalar(header, blocks, column_mapping):
    """只有完整单值才占用字段；多块金额、名称和摘要不参与排除。"""
    if len(blocks) != 1:
        return False
    field = _field_name(header, column_mapping)
    text = str(blocks[0].get("text") or "").strip()
    if field in _MONEY_FIELDS:
        parts = text.split()
        if len(parts) == 2 and (parts[0] in _CURRENCY_AFFIXES or parts[1] in _CURRENCY_AFFIXES):
            text = parts[1] if parts[0] in _CURRENCY_AFFIXES else parts[0]
        return bool(_AMOUNT.fullmatch(text))
    if field == "交易日期":
        return bool(re.fullmatch(r"20\d{2}(?:[-/]\d{2}[-/]\d{2}|\d{4})", text))
    if field == "交易时间":
        return bool(re.fullmatch(
            r"(?:20\d{2}[-/]\d{2}[-/]\d{2}[ T])?\d{2}:\d{2}:\d{2}", text,
        ))
    if field in {"收支方向", "收支"}:
        return text in {"收", "支", "收入", "支出", "借", "贷", "D", "C"}
    return False


def _currency_can_extend(word, header, blocks, mapping):
    """已完整的数字仍可接收同一视觉行的币种前后缀，不能把币种挤到邻列。"""
    return (
        _field_name(header, mapping) in _MONEY_FIELDS
        and str(word.get("text") or "").strip() in _CURRENCY_AFFIXES
        and len(blocks) == 1
        and abs(float(word.get("top", 0)) - float(blocks[0].get("top", 0))) <= 1
    )


def split_merged_coordinate_block(word, chars, spans):
    """只对跨两个表头的异常块寻找唯一真实字符间隙，不按中线切字符。"""
    x0, x1 = float(word["x0"]), float(word["x1"])
    hits = [i for i, (left, right) in enumerate(spans)
            if min(x1, right) - max(x0, left) > _EPSILON]
    if len(hits) != 2 or hits[1] != hits[0] + 1:
        return None
    local = sorted((c for c in chars
                    if abs(float(c.get("top", 0)) - float(word.get("top", 0))) <= 1
                    and float(c.get("x0", 0)) >= x0 - _EPSILON
                    and float(c.get("x1", 0)) <= x1 + _EPSILON), key=lambda c: c["x0"])
    if "".join(c.get("text", "") for c in local) != word.get("text"):
        return None
    left, right = hits
    cuts = [i for i in range(1, len(local))
            if float(local[i]["x0"]) - float(local[i - 1]["x1"]) > _EPSILON
            and float(local[i - 1]["x1"]) >= spans[left][1]
            and float(local[i]["x0"]) <= spans[right][0]]
    if len(cuts) != 1:
        return None
    cut = cuts[0]
    return [{**word, "text": "".join(c["text"] for c in part),
             "x0": float(part[0]["x0"]), "x1": float(part[-1]["x1"])}
            for part in (local[:cut], local[cut:])]


def _join_currency_blocks(words, headers, spans, page_width, mapping):
    """把仅隔一个正常空格的币种和金额作为连续单值块，避免币种跨中线。

    合并块必须唯一进入一个金额列表头并满足底线；币种独立成列时不合并。
    """
    pairs = []
    for i, word in enumerate(words):
        if str(word.get("text") or "").strip() not in _CURRENCY_AFFIXES:
            continue
        width = (float(word.get("x1", 0)) - float(word.get("x0", 0))) / max(len(word["text"]), 1)
        possible = []
        for j, number in enumerate(words):
            if i == j or not _AMOUNT.fullmatch(str(number.get("text") or "").strip()):
                continue
            if abs(float(word.get("top", 0)) - float(number.get("top", 0))) > 1:
                continue
            first, second = sorted((word, number), key=lambda w: float(w["x0"]))
            gap = float(second["x0"]) - float(first.get("x1", first["x0"]))
            if not (-_EPSILON <= gap <= width + _EPSILON):
                continue
            x0, x1 = float(first["x0"]), float(second["x1"])
            hits = [k for k, (left, right) in enumerate(spans)
                    if min(x1, right) - max(x0, left) > _EPSILON]
            if len(hits) != 1:
                continue
            col = hits[0]
            if (_field_name(headers[col], mapping) not in _MONEY_FIELDS
                    or x0 < (spans[col - 1][1] if col else 0) - _EPSILON
                    or x1 > (spans[col + 1][0] if col + 1 < len(spans) else page_width) + _EPSILON):
                continue
            possible.append((j, {**first, "x1": x1,
                                 "text": first["text"] + " " + second["text"]}))
        if len(possible) == 1:
            pairs.append((i, *possible[0]))
    # 同一个数字若被两个币种竞争，不任选一个配对。
    used = [index for i, j, _ in pairs for index in (i, j)]
    replacements = {}
    removed = set()
    for i, j, joined in pairs:
        if used.count(i) == used.count(j) == 1:
            replacements[i] = joined
            removed.add(j)
    return [replacements.get(i, word) for i, word in enumerate(words) if i not in removed]


def assign_coordinate_blocks(words, headers, spans, page_width, column_mapping=None):
    """同笔交易整体归列，返回每列原始 blocks 和未归属 blocks。

    表头侵入/唯一底线候选 -> 完整字段占用排除 -> 间隙中线 -> 歧义。
    所有排除同时计算，不能由遍历顺序产生先占先得；中线推测不传播占用。
    """
    mapping = column_mapping or {}
    cells = [[] for _ in headers]
    unresolved = []
    pending = []

    def issue(word, candidates, reason):
        unresolved.append({
            "text": str(word.get("text") or ""),
            "bbox": [float(word.get(k, word.get("top", 0) if k == "bottom" else 0))
                     for k in ("x0", "top", "x1", "bottom")],
            "candidate_columns": [headers[i] for i in candidates],
            "reason": reason,
        })

    valid_spans = (
        len(spans) == len(headers)
        and all(left <= right for left, right in spans)
        and all(a[1] <= b[0] + _EPSILON for a, b in zip(spans, spans[1:]))
    )
    if not valid_spans:
        for word in words:
            issue(word, [], "overlapping_or_invalid_headers")
        return cells, unresolved

    words = _join_currency_blocks(words, headers, spans, page_width, mapping)

    for word in words:
        x0 = float(word.get("x0", 0))
        x1 = float(word.get("x1", x0))
        candidates = [
            i for i in range(len(headers))
            if x0 >= (spans[i - 1][1] if i else 0) - _EPSILON
            and x1 <= (spans[i + 1][0] if i + 1 < len(headers) else page_width) + _EPSILON
        ] if x1 >= x0 else []
        hits = [
            i for i, (left, right) in enumerate(spans)
            if min(x1, right) - max(x0, left) > _EPSILON
        ]
        if len(hits) > 1:
            issue(word, candidates, "enters_multiple_headers")
        elif len(hits) == 1:
            if hits[0] in candidates:
                cells[hits[0]].append(word)
            else:
                issue(word, candidates, "violates_column_limits")
        elif len(candidates) == 1:
            cells[candidates[0]].append(word)
        elif candidates:
            pending.append((word, candidates))
        else:
            issue(word, [], "violates_column_limits")

    # 先计算一轮完整字段，再同时提交新唯一结果。每轮必须减少 pending。
    while pending:
        occupied = {
            i for i, blocks in enumerate(cells)
            if _complete_scalar(headers[i], blocks, mapping)
        }
        remaining = []
        proposals = {}
        for word, candidates in pending:
            eligible = [i for i in candidates if i not in occupied
                        or _currency_can_extend(word, headers[i], cells[i], mapping)]
            if len(eligible) == 1:
                proposals.setdefault(eligible[0], []).append((word, candidates))
            elif eligible:
                remaining.append((word, eligible))
            else:
                issue(word, candidates, "all_candidates_occupied")
        for col, entries in proposals.items():
            # 两个完整标量竞争同一单值列时不能依赖遍历顺序裁决。
            if sum(
                _complete_scalar(headers[col], [word], mapping) for word, _ in entries
            ) > 1:
                for word, candidates in entries:
                    issue(word, candidates, "competing_scalar_blocks")
            else:
                cells[col].extend(word for word, _ in entries)
        if len(remaining) == len(pending):
            pending = remaining
            break
        pending = remaining

    # 只有完全位于间隙中线一侧的块才兜底，跨线不看左端硬切。
    midpoint_proposals = {}
    for word, candidates in pending:
        if len(candidates) != 2 or candidates[1] != candidates[0] + 1:
            issue(word, candidates, "non_adjacent_candidates")
            continue
        left, right = candidates
        midpoint = (spans[left][1] + spans[right][0]) / 2
        x0 = float(word.get("x0", 0))
        x1 = float(word.get("x1", x0))
        col = left if x1 <= midpoint else right if x0 >= midpoint else None
        if col is None:
            issue(word, candidates, "crosses_gap_midpoint")
        else:
            midpoint_proposals.setdefault(col, []).append((word, candidates))
    for col, entries in midpoint_proposals.items():
        scalar_conflict = sum(
            _complete_scalar(headers[col], [word], mapping) for word, _ in entries
        ) > 1
        for word, candidates in entries:
            if scalar_conflict:
                issue(word, candidates, "competing_scalar_blocks")
            else:
                cells[col].append(word)
    # 同一单值列出现两个完整值时，即使均侵入表头也不能拼成一个数值。
    for col, blocks in enumerate(cells):
        if sum(_complete_scalar(headers[col], [word], mapping) for word in blocks) > 1:
            for word in blocks:
                issue(word, [col], "multiple_complete_scalar_values")
            cells[col] = []
    return cells, unresolved
