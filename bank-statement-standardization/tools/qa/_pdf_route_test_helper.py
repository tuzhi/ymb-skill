"""PDF YAML 静态规则测试辅助；生产路由必须经过 Reader probe。"""

from ymb_standardization_core.readers import router


def match_pdf_route(text, table_row_count=0, _page_count=0, context=None, rules=None):
    """保留规则级单测，不向生产 Router 暴露静态最终裁决入口。"""
    selected_rules = router.load_pdf_route_rules() if rules is None else rules
    state = router.collect_pdf_route_candidates(
        text,
        context=context,
        rules=selected_rules,
    )
    candidates = []
    for rule in selected_rules:
        match = rule.match(text, context=context)
        if match:
            candidates.append(router._candidate_from_rule(
                rule,
                match,
                decision=match["decision"],
            ))
    result = router.decide_pdf_route(state, candidates)
    if result.get("decision") == "unmatched" and table_row_count:
        result["reader_id"] = "pdfplumber_table"
    return result
