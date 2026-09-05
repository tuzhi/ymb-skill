#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Deterministic validators for production pipeline artifacts."""
import glob
import json
import os

import pandas as pd
from .contracts import valid_yaml_route


STD_REQUIRED = {
    "交易唯一编号", "交易时间", "本方账户", "收入金额", "支出金额",
    "交易金额", "账户余额", "来源文件名", "来源行号",
}
TAG_REQUIRED = STD_REQUIRED | {"收支方向", "一级标签", "二级标签", "三级标签", "标签来源"}
FINAL_REQUIRED_SHEETS = {
    "封面与说明", "整合打标流水", "账户清单",
    "余额校验", "标签汇总", "人工复核事项",
}


class ValidationError(RuntimeError):
    pass


def _load_json(path):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception as exc:
        raise ValidationError(f"JSON 无法读取：{path}：{exc}")


def _load_csv(path):
    try:
        df = pd.read_csv(path, dtype=str)
    except Exception as exc:
        raise ValidationError(f"CSV 无法读取：{path}：{exc}")
    if df.empty:
        raise ValidationError(f"CSV 无交易数据：{path}")
    return df


def _require_columns(df, required, path):
    missing = sorted(required - set(df.columns))
    if missing:
        raise ValidationError(f"缺少必需字段：{path}：{', '.join(missing)}")


def _traceability(df, path):
    for col in ("交易唯一编号", "来源文件名", "来源行号"):
        empty = df[col].fillna("").astype(str).str.strip().isin(["", "nan", "None"])
        if empty.any():
            raise ValidationError(f"来源追溯字段存在空值：{path}：{col} 空值 {int(empty.sum())} 行")


def _transaction_times(df, path):
    values = df["交易时间"].fillna("").astype(str).str.strip()
    normalized = values.str.replace(r"\s+", " ", regex=True).str.lower()
    header_values = {
        "date", "transaction date", "transaction time", "记账日期", "交易日期", "交易时间",
    }
    invalid = normalized.isin(header_values)
    if invalid.any():
        samples = "、".join(values[invalid].drop_duplicates().head(3))
        raise ValidationError(
            f"交易时间存在无法解析的表头/噪声：{path}：{int(invalid.sum())} 行（{samples}）"
        )


def _file_version(path):
    stat = os.stat(path)
    return (stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)


def validate_standardized_file(path, *, cache=None):
    # 仅由本轮 Runner 传入内存缓存；独立 Validator 始终完整读取。
    key = os.path.abspath(path)
    signature = _file_version(key) if cache is not None else None
    if cache is not None and key in cache and cache[key][0] == signature:
        return dict(cache[key][1])
    df = _load_csv(path)
    _require_columns(df, STD_REQUIRED, path)
    _traceability(df, path)
    _transaction_times(df, path)
    result = {"standardized_rows": len(df), "standardized_csv": path}
    if cache is not None and signature == _file_version(key):
        cache[key] = (signature, dict(result))
    return result


def validate_standardize(
    work_dir,
    file_routes=None,
    stage_1_results=None,
    run_dir=None,
    validation_cache=None,
):
    if stage_1_results is not None:
        files = stage_1_results.get("files") if isinstance(stage_1_results, dict) else None
        if not isinstance(files, dict):
            raise ValidationError("pipeline_result.json 缺少 file_results.files 对象")
        failed = {
            file_id: record.get("status")
            for file_id, record in files.items()
            if record.get("status") != "DONE"
        }
        if failed:
            raise ValidationError(f"阶段一仍有未完成文件：{failed}")
        root = os.path.abspath(run_dir or os.path.dirname(work_dir))
        csvs = []
        for file_id, record in files.items():
            route = record.get("route")
            if not valid_yaml_route(route):
                raise ValidationError(f"阶段一文件路由字段不合法：{file_id}")
            status = route.get("yaml_match_status")
            source_name = str(record.get("name") or "")
            declared_standardized_input = source_name.lower().endswith("__standardized.csv")
            repaired_standardized_input = record.get("standardization_source") == "ai_repair"
            if declared_standardized_input and status not in {"matched", "unmatched"}:
                raise ValidationError(
                    f"已声明标准化输入的路由状态不合法：{source_name or file_id}：{status}"
                )
            if status != "matched" and not declared_standardized_input and not repaired_standardized_input:
                raise ValidationError(
                    f"阶段一原始文件未唯一命中 YAML，不得标记为 DONE："
                    f"{source_name or file_id}：{status}"
                )
            relpath = str(record.get("output") or "").strip()
            path = os.path.abspath(
                relpath if os.path.isabs(relpath) else os.path.join(root, relpath)
            )
            if os.path.commonpath([root, path]) != root:
                raise ValidationError(f"阶段一文件结果路径越界：{file_id}：{relpath}")
            if not path.endswith("__standardized.csv"):
                raise ValidationError(f"阶段一 DONE 产物命名不合法：{file_id}：{relpath}")
            if not os.path.isfile(path):
                raise ValidationError(f"阶段一 DONE 产物不存在：{file_id}：{relpath}")
            csvs.append(path)
        csvs.sort()
    else:
        csvs = sorted(glob.glob(os.path.join(work_dir, "*__standardized.csv")))
    reports = sorted(glob.glob(os.path.join(work_dir, "*__mapping.json")))
    if not csvs:
        raise ValidationError("阶段一未生成标准化 CSV")
    rows = 0
    for path in csvs:
        rows += validate_standardized_file(path, cache=validation_cache)["standardized_rows"]
    # mapping 已降级为可选单文件审计报告；阶段间路由事实由 pipeline_result.json 承载。
    for path in reports:
        _load_json(path)
    if file_routes is not None:
        expected = {os.path.basename(path) for path in csvs}
        actual = set(file_routes)
        if expected != actual:
            raise ValidationError(
                f"阶段一 manifest 文件路由与标准化 CSV 不一致：{sorted(expected - actual)} / {sorted(actual - expected)}"
            )
        for source, route in file_routes.items():
            if not valid_yaml_route(route):
                raise ValidationError(f"阶段一文件路由字段不合法：{source}")
    return {
        "standardized_files": len(csvs),
        "standardized_rows": rows,
    }


def validate_final(out_dir, client, tagged_rows=None, require_daily_balance=False):
    path = os.path.join(out_dir, f"{client}_已清洗_待分析.xlsx")
    if not os.path.isfile(path) or os.path.getsize(path) == 0:
        raise ValidationError(f"最终交付物不存在或为空：{path}")
    try:
        book = pd.ExcelFile(path)
    except Exception as exc:
        raise ValidationError(f"最终交付物无法打开：{path}：{exc}")
    required_sheets = set(FINAL_REQUIRED_SHEETS)
    if require_daily_balance:
        required_sheets.add("组合日余额(虚拟账户)")
    missing = sorted(required_sheets - set(book.sheet_names))
    if missing:
        raise ValidationError(f"最终交付物缺少 sheet：{', '.join(missing)}")
    flow = pd.read_excel(path, sheet_name="整合打标流水", dtype=str)
    _require_columns(flow, TAG_REQUIRED, path)
    _traceability(flow, path)
    if tagged_rows is not None and len(flow) != tagged_rows:
        raise ValidationError(f"最终交付物主表行数不一致：{tagged_rows} != {len(flow)}")
    return {"deliverable": path, "deliverable_rows": len(flow), "sheets": book.sheet_names}
