"""PDF 模板路由决策。Reader 实现位于 readers.pdf。"""

from ymb_standardization_core.readers.registry import pdf_reader_registry
from ymb_standardization_core.readers.routing.evidence import build_pdf_routing_evidence
from ymb_standardization_core.readers.routing.rule_loader import load_pdf_route_rules


def _candidate_from_rule(rule, evidence, *, decision):
    return {
        "id": rule.id,
        "fingerprint_id": rule.id,
        "reader_id": rule.reader_id,
        "decision": decision,
        "file_type": rule.file_type,
        "bank": rule.bank,
        "account_type": rule.account_type,
        "series_family": rule.series_family,
        "column_mapping": rule.column_mapping,
        "identity_evidence": evidence["identity_evidence"],
        "columns_evidence": evidence["columns_evidence"],
        "required_columns_evidence": evidence.get("required_columns_evidence", []),
        "optional_columns_evidence": evidence.get("optional_columns_evidence", []),
        "missing_required_columns": evidence.get("missing_required_columns", []),
        "missing_hints": evidence.get("missing_hints", []),
        "required_reader_headers": rule.required_reader_headers,
        "reader_header_candidates": rule.column_markers
        + list(rule.required_reader_headers)
        + list(rule.optional_columns),
        "reader_probe_headers": list(dict.fromkeys(
            rule.column_markers + list(rule.required_reader_headers)
        )),
        "word_filters": rule.word_filters,
        "drop_chars": rule.drop_chars,
        "direction_from_column": rule.direction_from_column,
        "drop_rows": rule.drop_rows,
        "split_amount_balance": rule.split_amount_balance,
        "amount_columns": rule.amount_columns,
        "extract_patterns": rule.extract_patterns,
        "dedupe_chars": rule.dedupe_chars,
        "header_merge": rule.header_merge,
        "repeated_header": rule.repeated_header,
        "preamble_mapping": rule.preamble_mapping,
        "preamble_extractors": rule.preamble_extractors,
        "conditional_mapping": rule.conditional_mapping,
        "extract_mapping": rule.extract_mapping,
        "text_table": rule.text_table,
        "source_order": rule.source_order,
        "date_order": rule.date_order,
        "date_formats": rule.date_format_any,
        "require_monetary_value": rule.require_monetary_value,
        "row_anchor": rule.row_anchor,
        "metadata_evidence": evidence.get("metadata_evidence", {}),
        "style_evidence": evidence.get("style_evidence", []),
        "date_format_evidence": evidence.get("date_format_evidence", []),
    }


def _pdf_fallback(candidate_fingerprints=None, routing_evidence=None):
    return {
        "reader_id": "none",
        "decision": "unmatched",
        "file_type": "pdf",
        "fingerprint_id": "",
        "account_type": "",
        "series_family": "",
        "dedupe_chars": False,
        "drop_chars": [],
        "column_mapping": {},
        "candidate_fingerprints": candidate_fingerprints or [],
        "routing_evidence": routing_evidence or {},
    }


def _choose_specific_candidate(candidates):
    if not candidates:
        return None
    def score(item):
        return (
            1 if item.get("decision") == "matched" else 0,
            len(item.get("reader_header_evidence", [])),
            len(item.get("columns_evidence", []))
            + len(item.get("metadata_evidence", {})) * 2
            + len(item.get("style_evidence", []))
            + len(item.get("date_format_evidence", [])),
        )

    by_score = sorted(candidates, key=score, reverse=True)
    if len(by_score) == 1:
        return by_score[0]
    if score(by_score[0]) > score(by_score[1]):
        return by_score[0]

    identified = [item for item in candidates if item.get("bank") and item.get("bank") != "未识别"]
    unidentified = [item for item in candidates if not item.get("bank") or item.get("bank") == "未识别"]
    if len(identified) == 1 and unidentified:
        return identified[0]
    return None


def collect_pdf_route_candidates(
    text,
    context=None,
    rules=None,
):
    """用 Reader 之外的轻量证据收集 PDF 候选，不提前宣告命中。"""
    text = text or ""
    candidate_fingerprints = []
    candidates = []
    routing_evidence = build_pdf_routing_evidence(
        context=context,
        reader_id="none",
    )

    for rule in load_pdf_route_rules() if rules is None else rules:
        probe_evidence = rule.reader_probe_candidate(text, context=context)
        if probe_evidence:
            candidates.append(_candidate_from_rule(
                rule,
                probe_evidence,
                decision="candidate_probe",
            ))
        candidate = rule.fingerprint_candidate(text, context=context)
        if candidate:
            candidate_fingerprints.append(candidate)

    result = _pdf_fallback(
        candidate_fingerprints=candidate_fingerprints,
        routing_evidence=routing_evidence,
    )
    if candidates:
        result.update(decision="candidate_probe", candidates=candidates)
    return result


def decide_pdf_route(initial_route, candidates):
    """仅根据已经通过各自 YAML probe 校验的候选作最终路由决策。"""
    initial_route = dict(initial_route or {})
    initial_route.pop("candidates", None)
    routing_evidence = initial_route.get("routing_evidence") or {}
    if len(candidates) == 1:
        return {**candidates[0], "routing_evidence": routing_evidence}
    if not candidates:
        return {**initial_route, "decision": "unmatched"}
    specific = _choose_specific_candidate(candidates)
    if specific:
        return {**specific, "routing_evidence": routing_evidence}
    return {
        "reader_id": "none",
        "decision": "ambiguous",
        "file_type": "pdf",
        "fingerprint_id": "",
        "column_mapping": {},
        "candidates": candidates,
        "candidate_fingerprints": initial_route.get("candidate_fingerprints") or [],
        "routing_evidence": routing_evidence,
    }
