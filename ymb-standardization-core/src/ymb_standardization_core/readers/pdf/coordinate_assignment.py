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


def _column_candidates(word, spans, page_width):
    x0, x1 = float(word["x0"]), float(word["x1"])
    candidates = [i for i in range(len(spans))
                  if x0 >= (spans[i - 1][1] if i else 0) - _EPSILON
                  and x1 <= (spans[i + 1][0] if i + 1 < len(spans) else page_width) + _EPSILON
                  ] if x1 >= x0 else []
    hits = [i for i, (left, right) in enumerate(spans)
            if min(x1, right) - max(x0, left) > _EPSILON]
    return candidates, hits


def _joined_block(parts):
    return {**parts[0], "x1": parts[-1]["x1"],
            "bottom": max(float(w["bottom"]) for w in parts),
            "text": " ".join(str(w["text"]) for w in parts),
            "_coordinate_fragments": [f for w in parts for f in w.get("_coordinate_fragments", [w])]}


def _join_continuous_blocks(words, headers, spans, page_width, mapping):
    """同行相邻片段按边缘距离连接，底线和不同表头阻止跨列。

    正常空格上限取相邻较小字高的 0.6 倍；同距提案一起判断，避免抢占。
    每轮只合并双方最近的邻块；块数严格减少才继续，不回看其他物理行。
    """
    lines = []
    for word in sorted(words, key=lambda w: (float(w["top"]), float(w["x0"]))):
        if not lines or abs(float(word["top"]) - float(lines[-1][0]["top"])) > 1:
            lines.append([])
        lines[-1].append(word)

    def allowed(parts):
        candidates, hits = _column_candidates(_joined_block(parts), spans, page_width)
        if not candidates or len(hits) > 1 or (hits and hits[0] not in candidates):
            return False
        # 两个完整单值不能因为靠得近就合成一个数值。
        col = hits[0] if hits else candidates[0] if len(candidates) == 1 else None
        fragments = [f for w in parts for f in w.get("_coordinate_fragments", [w])]
        return col is None or sum(_complete_scalar(headers[col], [w], mapping) for w in fragments) <= 1

    result = []
    for line in lines:
        blocks = sorted(line, key=lambda w: float(w["x0"]))
        while len(blocks) > 1:
            gaps = []
            for left, right in zip(blocks, blocks[1:]):
                gap = float(right["x0"]) - float(left["x1"])
                space = 0.6 * min(float(w["bottom"]) - float(w["top"]) for w in (left, right))
                gaps.append(gap if -_EPSILON <= gap <= space + _EPSILON
                            and allowed([left, right]) else float("inf"))
            nearest = [min(gaps[i - 1] if i else float("inf"),
                           gaps[i] if i < len(gaps) else float("inf"))
                       for i in range(len(blocks))]
            merged = []
            start = 0
            for end in range(len(blocks)):
                if (end < len(gaps) and gaps[end] != float("inf")
                        and gaps[end] <= nearest[end] + _EPSILON
                        and gaps[end] <= nearest[end + 1] + _EPSILON):
                    continue
                parts = blocks[start:end + 1]
                # 等距连接若同时牵涉两列，整组保留，不能按左右遍历顺序裁决。
                merged.extend([_joined_block(parts)] if len(parts) > 1 and allowed(parts) else parts)
                start = end + 1
            if len(merged) == len(blocks):
                break
            blocks = merged
        result.extend(blocks)
    return result


def assign_coordinate_blocks(words, headers, spans, page_width, column_mapping=None):
    """连续文本/就近连接 -> 表头底线/唯一侵入 -> 整块中线兜底。

    中线仅处理连接完成后仍有相邻两列候选的块；不反向参与文字连接。
    """
    mapping = column_mapping or {}
    cells = [[] for _ in headers]
    unresolved = []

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

    for word in _join_continuous_blocks(words, headers, spans, page_width, mapping):
        candidates, hits = _column_candidates(word, spans, page_width)
        if len(hits) > 1:
            issue(word, candidates, "enters_multiple_headers")
            continue
        if not candidates or (hits and hits[0] not in candidates):
            issue(word, candidates, "violates_column_limits")
            continue
        if hits or len(candidates) == 1:
            col = hits[0] if hits else candidates[0]
        else:
            # 连续文字及就近连接已经结束；兜底结果不再传播或重新连接。
            if len(candidates) != 2 or candidates[1] != candidates[0] + 1:
                issue(word, candidates, "non_adjacent_candidates")
                continue
            left, right = candidates
            midpoint = (spans[left][1] + spans[right][0]) / 2
            if float(word["x1"]) <= midpoint:
                col = left
            elif float(word["x0"]) >= midpoint:
                col = right
            else:
                issue(word, candidates, "crosses_gap_midpoint")
                continue
        fragments = word.get("_coordinate_fragments", [word])
        if sum(_complete_scalar(headers[col], [f], mapping) for f in fragments) > 1:
            issue(word, candidates, "multiple_complete_scalar_values")
        else:
            cells[col].append(word)

    for col, blocks in enumerate(cells):
        if sum(_complete_scalar(headers[col], [word], mapping) for word in blocks) > 1:
            for word in blocks:
                issue(word, [col], "multiple_complete_scalar_values")
            cells[col] = []
    return cells, unresolved
