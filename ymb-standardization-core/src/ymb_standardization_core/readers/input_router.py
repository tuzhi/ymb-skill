"""输入文件路由。

本模块只负责按文件类型选择 reader，并返回统一 ReadResult；
字段映射、金额方向、账户识别仍由 core.standardize 处理。
"""

import inspect
import os
import re
import tempfile
import zipfile
import xml.etree.ElementTree as ET

from ymb_standardization_core.readers.pdf_input import read_pdf_rows
from ymb_standardization_core.readers.routing.evidence import build_excel_routing_evidence
from ymb_standardization_core.readers.routing.rule_loader import (
    apply_required_reader_header_gate,
    load_excel_route_rules,
)
from ymb_standardization_core.models import RouteDecision
from ymb_standardization_core.models import ReadResult
from ymb_standardization_core.source_authenticity import pdf_to_wps_rejection_reason
from ymb_standardization_core.transforms import (
    annotate_payment_order_state,
    apply_reader_options,
    merge_configured_header,
)


SHEET_ERRORS = {
    "multiple_statement_sheets": "检测到多个流水工作表，当前模板不支持合并，请拆分后上传",
    "sheet_layout_mismatch": "流水工作表格式不一致或模板无法确认，请拆分后上传",
    "sheet_account_missing": "无法确认每个流水工作表的完整本方账号，请拆分后上传",
    "sheet_account_mismatch": "流水工作表的本方账号不一致，请按账户拆分后上传",
}

_excel_merger = None
_excel_reader = None
_unsupported_error = RuntimeError


def configure_readers(excel_reader, csv_reader=None, unsupported_error=RuntimeError, *, excel_merger=None):
    """注册 core 中已有的 reader，避免 router 反向依赖标准化主流程。"""
    global _excel_reader, _unsupported_error, _excel_merger
    _excel_merger = excel_merger
    _excel_reader = excel_reader
    _unsupported_error = unsupported_error


def _require_reader(reader, name):
    if reader is None:
        raise RuntimeError(f"{name} reader is not configured")
    return reader


def _excel_candidate(rule, match):
    return {
        "id": rule.id,
        "fingerprint_id": rule.id,
        "reader_id": rule.reader_id,
        "decision": match["decision"],
        "file_type": rule.file_type,
        "bank": rule.bank,
        "account_type": rule.account_type,
        "series_family": rule.series_family,
        "source_order": rule.source_order,
        "date_order": rule.date_order,
        "multi_sheet_same_layout": rule.multi_sheet_same_layout,
        "header_merge": rule.header_merge,
        "column_mapping": rule.column_mapping,
        "preamble_mapping": rule.preamble_mapping,
        "preamble_extractors": rule.preamble_extractors,
        "conditional_mapping": rule.conditional_mapping,
        "extract_mapping": rule.extract_mapping,
        "direction_from_column": rule.direction_from_column,
        "drop_rows": rule.drop_rows,
        "split_amount_balance": rule.split_amount_balance,
        "amount_columns": rule.amount_columns,
        "extract_patterns": rule.extract_patterns,
        "require_monetary_value": rule.require_monetary_value,
        "identity_evidence": match["identity_evidence"],
        "columns_evidence": match["columns_evidence"],
        "required_columns_evidence": match.get("required_columns_evidence", []),
        "optional_columns_evidence": match.get("optional_columns_evidence", []),
        "missing_required_columns": match.get("missing_required_columns", []),
        "missing_hints": match.get("missing_hints", []),
        "required_reader_headers": rule.required_reader_headers,
        "metadata_evidence": match.get("metadata_evidence", {}),
        "style_evidence": match.get("style_evidence", []),
        "date_format_evidence": match.get("date_format_evidence", []),
    }


def _excel_fallback(sheet, candidate_fingerprints=None, routing_evidence=None):
    return {
        "reader_id": "openpyxl_grid",
        "decision": "unmatched",
        "file_type": "excel",
        "fingerprint_id": "",
        "bank": "",
        "account_type": "",
        "column_mapping": {},
        "identity_evidence": [],
        "columns_evidence": [sheet],
        "candidate_fingerprints": candidate_fingerprints or [],
        "routing_evidence": routing_evidence or {},
    }


def _choose_specific_candidate(candidates):
    if not candidates:
        return None
    def score(item):
        return (
            1 if item.get("decision") == "matched" else 0,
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


def route_excel(rows, sheet, context=None, rules=None):
    candidates = []
    candidate_fingerprints = []
    routing_evidence = build_excel_routing_evidence(rows, context=context, sheet=sheet)
    for rule in load_excel_route_rules() if rules is None else rules:
        candidate = rule.fingerprint_candidate(rows, context=context)
        if candidate:
            candidate_fingerprints.append(candidate)
        match = rule.match(rows, context=context)
        if match:
            candidates.append(_excel_candidate(rule, match))
    if len(candidates) == 1:
        return {**candidates[0], "routing_evidence": routing_evidence}
    if not candidates:
        return _excel_fallback(
            sheet,
            candidate_fingerprints=candidate_fingerprints,
            routing_evidence=routing_evidence,
        )
    specific = _choose_specific_candidate(candidates)
    if specific:
        return {**specific, "routing_evidence": routing_evidence}
    return {
        "reader_id": "none",
        "decision": "ambiguous",
        "file_type": "excel",
        "fingerprint_id": "",
        "column_mapping": {},
        "candidates": candidates,
        "candidate_fingerprints": candidate_fingerprints,
        "routing_evidence": routing_evidence,
    }


def _rows_lines(rows):
    return [" ".join(str(c or "") for c in row) for row in rows[:500]]


def _date_patterns_from_text(text):
    patterns = set()
    if re.search(r"\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}:\d{2}", text):
        patterns.add("yyyy-mm-dd hh:mm:ss")
    if re.search(r"\d{4}-\d{2}-\d{2}(?!\s+\d{2}:\d{2}:\d{2})", text):
        patterns.add("yyyy-mm-dd")
    if re.search(r"\d{8}", text):
        patterns.add("yyyymmdd")
    return sorted(patterns)


def _xlsx_application(path):
    try:
        with zipfile.ZipFile(path) as z:
            data = z.read("docProps/app.xml")
    except Exception:
        return ""
    try:
        root = ET.fromstring(data)
    except ET.ParseError:
        return ""
    for child in root:
        if child.tag.rsplit("}", 1)[-1] == "Application":
            return child.text or ""
    return ""


def _excel_context(path, rows, sheet, open_password=None, workbook=None, application=None):
    lines = _rows_lines(rows)
    text = "\n".join(lines)
    context = {
        "metadata": {"sheet": sheet},
        "styles": [],
        "lines": lines,
        "date_patterns": _date_patterns_from_text(text),
    }
    ext = os.path.splitext(path)[1].lower()
    if ext in (".xlsx", ".xlsm"):
        _add_xlsx_context(path, context, open_password=open_password,
                          workbook=workbook, application=application)
    elif ext == ".xls":
        _add_xls_context(path, context, open_password=open_password, workbook=workbook)
    return context


def _add_xlsx_context(path, context, open_password=None, workbook=None, application=None):
    if workbook is None:
        import openpyxl
        try:
            with _maybe_decrypted_office_file(path, open_password) as source:
                with_book = openpyxl.load_workbook(source, read_only=False, data_only=True)
                try:
                    _add_xlsx_context(source, context, workbook=with_book,
                                      application=_xlsx_application(source))
                finally:
                    with_book.close()
        except Exception:
            return
        return
    wb = workbook
    props = wb.properties
    context["metadata"].update({
        "creator": props.creator or "",
        "last_modified_by": props.lastModifiedBy or "",
        "application": application if application is not None else _xlsx_application(path),
    })
    ws = wb[context["metadata"]["sheet"]]
    for row in ws.iter_rows(min_row=1, max_row=min(ws.max_row or 60, 60), max_col=min(ws.max_column or 60, 60)):
        for cell in row:
            if cell.value in (None, ""):
                continue
            if isinstance(cell.value, (int, float)) and abs(cell.value) >= 10**15:
                context.setdefault("long_numeric_rows", set()).add(cell.row)
            context["styles"].append({
                "text": str(cell.value).strip(),
                "font": cell.font.name or "",
                "size": cell.font.sz,
                "bold": bool(cell.font.bold),
                "row": cell.row,
                "col": cell.column,
                "number_format": cell.number_format,
            })


def _add_xls_context(path, context, open_password=None, workbook=None):
    if workbook is None:
        import xlrd
        try:
            with _maybe_decrypted_office_file(path, open_password) as source:
                book = xlrd.open_workbook(source, formatting_info=True)
                try:
                    _add_xls_context(source, context, workbook=book)
                finally:
                    book.release_resources()
        except Exception:
            return
        return
    book = workbook
    context["metadata"].update({
        "creator": getattr(book, "user_name", "") or "",
        "application": "BIFF/XLS",
    })
    sheet = book.sheet_by_name(context["metadata"]["sheet"])
    for r in range(min(sheet.nrows, 60)):
        for c in range(min(sheet.ncols, 60)):
            value = sheet.cell_value(r, c)
            if value in (None, ""):
                continue
            if isinstance(value, (int, float)) and abs(value) >= 10**15:
                context.setdefault("long_numeric_rows", set()).add(r + 1)
            try:
                xf = book.xf_list[sheet.cell_xf_index(r, c)]
                font = book.font_list[xf.font_index]
                fmt = book.format_map.get(xf.format_key)
                font_name = font.name
                font_size = font.height / 20
                bold = bool(font.bold)
                number_format = fmt.format_str if fmt else str(xf.format_key)
            except Exception:
                font_name = ""
                font_size = None
                bold = False
                number_format = ""
            context["styles"].append({
                "text": str(value).strip(),
                "font": font_name,
                "size": font_size,
                "bold": bold,
                "row": r + 1,
                "col": c + 1,
                "number_format": number_format,
            })


class _OfficeSource:
    def __init__(self, path, open_password=None):
        self.path = path
        self.open_password = open_password
        self.tmp = None

    def __enter__(self):
        if not self.open_password:
            return self.path
        try:
            import msoffcrypto
        except ImportError as exc:
            raise RuntimeError("加密 Excel 需要安装 msoffcrypto-tool 才能使用 open_password") from exc
        self.tmp = tempfile.NamedTemporaryFile(delete=False, suffix=os.path.splitext(self.path)[1])
        self.tmp.close()
        with open(self.path, "rb") as src, open(self.tmp.name, "wb") as dst:
            office_file = msoffcrypto.OfficeFile(src)
            office_file.load_key(password=self.open_password)
            office_file.decrypt(dst)
        return self.tmp.name

    def __exit__(self, exc_type, exc, tb):
        if self.tmp:
            try:
                os.unlink(self.tmp.name)
            except OSError:
                pass
        return False


def _maybe_decrypted_office_file(path, open_password=None):
    return _OfficeSource(path, open_password=open_password)


def _call_excel_reader(path, open_password=None, all_sheets_same_layout=False,
                       all_sheets=False, selected_sheet=None, routing_contexts=None):
    reader = _require_reader(_excel_reader, "excel")
    try:
        params = inspect.signature(reader).parameters
    except (TypeError, ValueError):
        params = {}
    kwargs = {}
    if "open_password" in params:
        kwargs["open_password"] = open_password
    if "all_sheets_same_layout" in params:
        kwargs["all_sheets_same_layout"] = all_sheets_same_layout
    if "all_sheets" in params:
        kwargs["all_sheets"] = all_sheets
    if "selected_sheet" in params:
        kwargs["selected_sheet"] = selected_sheet
    if "routing_contexts" in params:
        kwargs["routing_contexts"] = routing_contexts
    result = reader(path, **kwargs)
    return [result] if all_sheets and "all_sheets" not in params else result


def _finalize_rows(rows, route_info, annotate_payment=False):
    """Reader 后统一执行表头、行变换和完整性门禁。"""
    rows, route_info = merge_configured_header(rows, route_info)
    rows = apply_reader_options(rows, route_info)
    route_info = apply_required_reader_header_gate(route_info, rows)
    if route_info.get("decision") == "matched_incomplete":
        return [], route_info
    return (
        annotate_payment_order_state(rows) if annotate_payment else rows,
        route_info,
    )


def read_rows(path, hints=None, route_rules=None):
    hints = hints or {}
    open_password = hints.get("open_password") or None
    ext = os.path.splitext(path)[1].lower()
    if ext in (".xlsx", ".xlsm", ".xls"):
        rejection_reason = pdf_to_wps_rejection_reason(path)
        if rejection_reason:
            raise _unsupported_error(rejection_reason)
        contexts = {}
        sheets = _call_excel_reader(path, open_password=open_password, all_sheets=True,
                                   routing_contexts=contexts)
        decisions = []
        for sheet, rows in sheets:
            context = contexts.get(sheet)
            if context is None:
                context = _excel_context(path, rows, sheet, open_password=open_password)
                contexts[sheet] = context
            route = route_excel(rows, sheet, context=context, rules=route_rules)
            decisions.append((sheet, rows, route))
        candidates = [item for item in decisions if item[2].get("decision") != "unmatched"]
        sheet, rows, route_info = (candidates or decisions)[0]
        if len(candidates) > 1 or (len(decisions) > 1 and route_info.get("multi_sheet_same_layout")):
            # 直接使用已裁决的网格，禁止二次按表头筛选后静默漏表、混表。
            fingerprint = route_info.get("fingerprint_id")
            if not fingerprint or any(
                d.get("decision") != "matched" or d.get("fingerprint_id") != fingerprint
                for _, _, d in decisions
            ):
                reason = "sheet_layout_mismatch"
            elif not all(d.get("multi_sheet_same_layout") for _, _, d in decisions):
                reason = "multiple_statement_sheets"
            else:
                reason, rows = _require_reader(_excel_merger, "excel merger")(decisions, contexts)
            if reason:
                return ReadResult(kind="excel", preamble="", rows=[], route_info=RouteDecision({
                    "decision": "ambiguous", "reader_id": "none", "file_type": "excel",
                    "fingerprint_id": "", "reason": reason,
                    "candidates": [{**route, "sheet": name} for name, _, route in decisions],
                }))
        rows, route_info = _finalize_rows(rows, route_info)
        return ReadResult(
            kind="excel",
            preamble="",
            rows=rows,
            route_info=RouteDecision.from_mapping(route_info),
        )
    if ext in (".csv", ".txt", ".tsv"):
        raise _unsupported_error("CSV/TXT/TSV 当前不作为原始流水支持格式")
    if ext == ".pdf":
        preamble, rows, route_info = read_pdf_rows(
            path,
            open_password=open_password,
            route_rules=route_rules,
        )
        rows, route_info = _finalize_rows(rows, route_info, annotate_payment=True)
        return ReadResult(
            kind="pdf",
            preamble=preamble,
            rows=rows,
            route_info=RouteDecision.from_mapping(route_info),
        )
    raise _unsupported_error(f"不支持的文件类型：{ext}")
