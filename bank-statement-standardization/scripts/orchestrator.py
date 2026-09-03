#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""银行流水标准化的薄命令行入口。"""

from __future__ import annotations

import argparse
import json
import os
import sys


SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
SKILL_DIR = os.path.dirname(SCRIPT_DIR)
if SKILL_DIR not in sys.path:
    sys.path.insert(0, SKILL_DIR)

from runtime.models import run_result as _run_result  # noqa: E402
from runtime import execution_plan as _execution_plan  # noqa: E402
from runtime import failure_policy as _failure_policy  # noqa: E402
from runtime import runner as _runner_runtime  # noqa: E402
from services.statement_service import (  # noqa: E402
    NoProcessableInputError,
    ServiceExecutionOptions,
    StatementService,
)
from services.yaml_rule_service import YamlRuleService  # noqa: E402
from ymb_standardization_core.readers.routing.rule_loader import (  # noqa: E402
    load_routing_rules_snapshot,
)


def _routing_rules(args):
    path_value = str(args.routing_rules_snapshot or "").strip()
    if not path_value:
        return load_routing_rules_snapshot()
    return YamlRuleService.load_file(path_value, args.routing_rules_sha256)


def _service_result(args, source, run_root):
    """把 CLI 输入适配到唯一的 StatementService 业务出口。"""
    with StatementService.temporary(run_root) as service:
        return service.execute_folder(
            source,
            client_name=None if args.parent_run_id else args.client,
            rules=_routing_rules(args),
            parent_run_id=args.parent_run_id,
            execution_options=ServiceExecutionOptions(
                run_id=args.run_id,
                error_bundle_mode=args.error_bundle_mode,
                account_type=args.account_type,
                file_sleep_seconds=args.file_sleep_seconds,
                verbose=args.verbose,
            ),
        )


def _cli_result(result):
    """在 CLI 边界裁剪 SDK 结果，不产生第二套业务状态。"""
    value = result.to_summary_dict()
    value["client_name"] = str(result.client.get("client_name") or "")
    value["rule_version"] = str(result.rule_snapshot.get("version") or "")
    value["qc"] = value.pop("qc_client")
    value["exit_code"] = 0 if result.status == "DONE" else 1
    for key in ("client", "rule_snapshot", "business_summary"):
        value.pop(key)
    return value


def main(argv=None):
    _runner_runtime.configure_console()
    parser = argparse.ArgumentParser(description="银行流水标准化正式生产编排器")
    parser.add_argument("command", choices=["run"], help="正式执行流水线")
    parser.add_argument("--client", help="客户名称兼交付物归档名；未传时使用原始输入文件夹名称")
    parser.add_argument("--folder", required=True)
    parser.add_argument("--run-root", help="每次运行的独立归档目录，默认 ./runs")
    parser.add_argument("--account-type", choices=["对公", "个人", "未知"])
    parser.add_argument(
        "--file-sleep-seconds",
        type=float,
        default=0,
        help="阶段一相邻原始文件之间的暂停秒数；默认不暂停",
    )
    parser.add_argument("--parent-run-id", help="可选：AI 兜底修复后重跑时，记录关联的上一轮失败 run_id")
    parser.add_argument(
        "--error-bundle-mode",
        choices=["none", "full", "safe"],
        default="none",
        help="诊断包模式；默认 none 不生成，full 包含原始输入，safe 仅包含诊断信息",
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="诊断模式：输出阶段事件并持久化 events/receipts",
    )
    parser.add_argument("--routing-rules-snapshot", help=argparse.SUPPRESS)
    parser.add_argument("--routing-rules-sha256", help=argparse.SUPPRESS)
    parser.add_argument("--run-id", help=argparse.SUPPRESS)
    parser.add_argument("--execution-plan-key", help=argparse.SUPPRESS)
    parser.add_argument("--attach-timeout-seconds", type=float, default=600, help=argparse.SUPPRESS)
    args = parser.parse_args(argv)

    source, input_result = _runner_runtime.validate_input_source(args.folder)
    if input_result:
        print(json.dumps(input_result, ensure_ascii=False, separators=(",", ":")))
        return 0
    run_root = _runner_runtime.resolve_run_root(args.run_root)
    if not args.client:
        args.client = os.path.basename(source.rstrip(os.sep)) or "未命名客户"
    if not args.run_id:
        try:
            args.run_id, args.execution_plan_key = _execution_plan.load_or_create_execution_plan(
                source,
                run_root,
            )
        except RuntimeError as exc:
            result = _runner_runtime.entry_result(
                _run_result.RunDecision(
                    _run_result.NextAction.REPORT_ERROR,
                    _run_result.ReasonCode.EXECUTION_PLAN_INVALID,
                    str(exc),
                ),
            )
            print(json.dumps(result, ensure_ascii=False, separators=(",", ":")))
            return 0
    run_dir, claimed = _execution_plan.claim_planned_run(run_root, args.run_id)
    if not claimed:
        result = _execution_plan.wait_for_run_result(run_dir, args.attach_timeout_seconds)
        if not result:
            result = {
                "run_id": args.run_id,
                "status": "RUNNING",
                "next_action": _run_result.NextAction.REPORT_ERROR,
                "reason_code": _run_result.ReasonCode.PIPELINE_ALREADY_RUNNING,
                "artifact_refs": [],
                "context_ref": "",
                "message": "同一执行计划仍在运行；未创建重复 Run",
                "contract_version": _run_result.CONTRACT_VERSION,
            }
        public = _runner_runtime.public_result(result, run_dir)
        print(json.dumps(public, ensure_ascii=False, separators=(",", ":")))
        return _runner_runtime.protocol_exit_status(public)

    try:
        service_result = _service_result(args, source, run_root)
        if service_result.run_id != args.run_id:
            raise RuntimeError("StatementService 返回的 run_id 与执行计划不一致")
        result = _cli_result(service_result)
    except NoProcessableInputError as exc:
        decision = _failure_policy.classify_failure("stage_1_standardize", exc)
        result = _runner_runtime.entry_result(decision)
        result.update({
            "run_id": args.run_id,
            "client_name": args.client,
            "exit_code": 1,
            "error": str(exc),
        })
    except Exception:
        _execution_plan.release_execution_plan(
            run_root, args.execution_plan_key, args.run_id
        )
        raise
    _execution_plan.complete_execution_plan(
        run_root, args.execution_plan_key, args.run_id, result
    )
    public = _runner_runtime.public_result(result, run_dir)
    print(json.dumps(public, ensure_ascii=False, separators=(",", ":")))
    return _runner_runtime.protocol_exit_status(
        public,
        int(result.get("exit_code", 1)),
    )


if __name__ == "__main__":
    sys.exit(main())
