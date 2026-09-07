#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""银行流水标准化的薄命令行入口。"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path


SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
SKILL_DIR = os.path.dirname(SCRIPT_DIR)
if SKILL_DIR not in sys.path:
    sys.path.insert(0, SKILL_DIR)

from runtime.models import skill_result as _skill_result  # noqa: E402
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
    value["exit_code"] = 0 if result.status == "DONE" else 1
    return _runner_runtime.compact_public_result(value)


def _read_object(path):
    value = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError("输入必须是 JSON object")
    return value


def _workspace_from_run_dir(run_dir):
    """由 `<workspace>/runs/<run_id>` 反向定位任务 Workspace。"""
    resolved = Path(run_dir).expanduser().resolve()
    if resolved.parent.name != "runs":
        raise ValueError("run_dir 必须位于任务 Workspace 的 runs/ 下")
    return resolved.parent.parent


def main(argv=None):
    _runner_runtime.configure_console()
    parser = argparse.ArgumentParser(description="银行流水标准化正式生产编排器")
    parser.add_argument(
        "command",
        choices=["run", "resume", "retry-password"],
        help="启动、恢复 Repair，或提交 PDF 密码",
    )
    parser.add_argument("--client", help="客户名称兼交付物归档名；未传时使用原始输入文件夹名称")
    parser.add_argument("--folder")
    parser.add_argument("--run-root", help="运行归档目录；源码仓库内默认同级 <仓库名>-data/runs，其他工作区默认 ./runs")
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
    parser.add_argument("--run-dir")
    parser.add_argument("--request-id")
    parser.add_argument("--session-id")
    parser.add_argument("--result")
    parser.add_argument("--usage")
    parser.add_argument("--file", help="父 Run input/ 内的相对路径")
    parser.add_argument(
        "--password-stdin",
        action="store_true",
        help="从 stdin 读取一行密码，避免密码出现在命令行",
    )
    args = parser.parse_args(argv)

    if args.command in {"resume", "retry-password"}:
        if not args.run_dir:
            parser.error(f"{args.command} 需要 --run-dir")
        run_dir = Path(args.run_dir).expanduser().resolve()
        service = StatementService(_workspace_from_run_dir(run_dir))
        if args.command == "resume":
            missing = [
                name
                for name, value in {
                    "--request-id": args.request_id,
                    "--session-id": args.session_id,
                    "--result": args.result,
                }.items()
                if not value
            ]
            if missing:
                parser.error("resume 缺少参数：" + "、".join(missing))
            result_path = Path(args.result).expanduser().resolve()
            if run_dir == result_path or run_dir in result_path.parents:
                raise ValueError("--result 必须位于 Run 目录外")
            result = service.resume_repair(
                run_dir,
                request_id=args.request_id,
                session_id=args.session_id,
                payload=_read_object(result_path),
                usage=_read_object(args.usage) if args.usage else {},
                rules=_routing_rules(args),
            )
        else:
            if not args.file or not args.password_stdin:
                parser.error("retry-password 需要 --file 和 --password-stdin")
            password = sys.stdin.readline().rstrip("\r\n")
            result = service.retry_password(
                run_dir,
                file_name=args.file,
                password=password,
                rules=_routing_rules(args),
            )
        print(json.dumps(result, ensure_ascii=False, separators=(",", ":")))
        return _runner_runtime.protocol_exit_status(result)

    if not args.folder:
        parser.error("run 需要 --folder")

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
                _skill_result.RunDecision(
                    _skill_result.NextAction.REPORT_ERROR,
                    _skill_result.ReasonCode.EXECUTION_PLAN_INVALID,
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
                "next_action": _skill_result.NextAction.REPORT_ERROR,
                "reason_code": _skill_result.ReasonCode.PIPELINE_ALREADY_RUNNING,
                "artifact_refs": [],
                "context_ref": "",
                "message": "同一执行计划仍在运行；未创建重复 Run",
                "contract_version": _skill_result.CONTRACT_VERSION,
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
