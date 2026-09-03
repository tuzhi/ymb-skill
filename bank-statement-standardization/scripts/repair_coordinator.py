#!/usr/bin/env python3
"""单 Repair Agent 的确定性 Coordinator 命令行入口。"""

from __future__ import annotations

from pathlib import Path
import argparse
import json
import sys


SKILL_ROOT = Path(__file__).resolve().parents[1]
if str(SKILL_ROOT) not in sys.path:
    sys.path.insert(0, str(SKILL_ROOT))

from harness.coordinator import RepairCoordinator  # noqa: E402
from runtime import runner as runner_runtime  # noqa: E402
from runtime.models.run_result import RunResult  # noqa: E402
from runtime.result_store import (  # noqa: E402
    CLI_RESULT_FILENAME,
    atomic_write_json,
    load_pipeline_result,
    read_json,
)
from services.models import InputFile, StandardizationRequest  # noqa: E402
from services.statement_service import StatementService  # noqa: E402
from ymb_standardization_core.readers.routing.rule_loader import (  # noqa: E402
    load_routing_rules_snapshot,
)


def _read_object(path: str) -> dict:
    value = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError("输入必须是 JSON object")
    return value


def _workspace_from_run_dir(run_dir: Path) -> Path:
    """由 `<workspace>/runs/<run_id>` 反向定位任务 Workspace。"""
    resolved = run_dir.resolve()
    if resolved.parent.name != "runs":
        raise ValueError("run_dir 必须位于任务 Workspace 的 runs/ 下")
    return resolved.parent.parent


def _start_child_run(coordinator: RepairCoordinator, outcome: dict) -> dict:
    """幂等创建 Child Run，并返回 Child Run 的紧凑 RunResult。"""
    snapshot_ref = str(outcome.get("repair_result_ref") or "")
    snapshot = (coordinator.run_dir / snapshot_ref).resolve()
    checksum = str(outcome.get("repair_result_sha256") or "")
    launch_path = coordinator.repair_root / "child_run_launch.json"
    service = StatementService(_workspace_from_run_dir(coordinator.run_dir))
    if launch_path.is_file():
        launch = _read_object(str(launch_path))
        if launch.get("parent_run_id") != coordinator.run_id:
            raise RuntimeError("child_run_launch parent_run_id 不匹配")
        if launch.get("repair_result_sha256") != checksum:
            raise RuntimeError("child_run_launch Repair checksum 不匹配")
        child_run_id = str(launch.get("child_run_id") or "")
        if not child_run_id:
            raise RuntimeError("child_run_launch 缺少 child_run_id")
        child_dir = coordinator.run_dir.parent / child_run_id
        result = read_json(child_dir / CLI_RESULT_FILENAME, None)
        if result is None:
            # 兼容本次升级前已经启动但尚未落盘 cli_result 的 Child Run。
            result = RunResult.from_pipeline_result(
                load_pipeline_result(child_dir)
            ).to_dict()
    else:
        service_result = service.execute_standardization(
            StandardizationRequest(
                client_name=None,
                files=(),
                parent_run_id=coordinator.run_id,
            ),
            load_routing_rules_snapshot(),
            repair_result_snapshot=snapshot,
            repair_result_sha256=checksum,
        )
        child_run_id = service_result.run_id
        result = service_result.to_summary_dict()
        atomic_write_json(
            coordinator.run_dir.parent / child_run_id / CLI_RESULT_FILENAME,
            result,
        )
        atomic_write_json(launch_path, {
            "contract_version": 1,
            "parent_run_id": coordinator.run_id,
            "repair_result_ref": snapshot_ref,
            "repair_result_sha256": checksum,
            "child_run_id": child_run_id,
        })
    child_dir = coordinator.run_dir.parent / child_run_id
    return runner_runtime.public_result(result, child_dir)


def main() -> int:
    parser = argparse.ArgumentParser(description="Stage 1 Repair 确定性协调器")
    subparsers = parser.add_subparsers(dest="command", required=True)
    submit_parser = subparsers.add_parser("submit")
    submit_parser.add_argument("--run-dir", required=True)
    submit_parser.add_argument("--request-id", required=True)
    submit_parser.add_argument("--session-id", required=True)
    submit_parser.add_argument("--result", required=True)
    submit_parser.add_argument("--usage")
    password_parser = subparsers.add_parser("retry-password")
    password_parser.add_argument("--run-dir", required=True)
    password_parser.add_argument("--file", required=True, help="Run input 内的相对路径")
    password_parser.add_argument(
        "--password-stdin",
        action="store_true",
        required=True,
        help="从 stdin 读取一行密码，避免密码出现在命令行",
    )
    args = parser.parse_args()

    if args.command == "submit":
        coordinator = RepairCoordinator(args.run_dir)
        result_path = Path(args.result).resolve()
        if coordinator.run_dir in result_path.parents:
            raise ValueError("--result 必须位于 Run 目录外")
        outcome = coordinator.submit(
            request_id=args.request_id,
            session_id=args.session_id,
            payload=_read_object(str(result_path)),
            usage=_read_object(args.usage) if args.usage else {},
        )
        if "repair_result_ref" in outcome:
            print(
                f"[COORDINATOR][SUBMIT] run_id={coordinator.run_id} "
                f"attempt={coordinator.attempt} status=REPAIRED",
                file=sys.stderr,
            )
            result = _start_child_run(coordinator, outcome)
        else:
            print(
                f"[COORDINATOR][SUBMIT] run_id={coordinator.run_id} "
                f"attempt={coordinator.attempt} status={outcome['status']}",
                file=sys.stderr,
            )
            result = outcome
    else:
        password = sys.stdin.readline().rstrip("\r\n")
        if not password:
            raise ValueError("密码不能为空")
        run_dir = Path(args.run_dir).resolve()
        source = run_dir / "input" / args.file
        service = StatementService(_workspace_from_run_dir(run_dir))
        service_result = service.execute_standardization(
            StandardizationRequest(
                client_name=None,
                files=(InputFile(
                    file_name=args.file,
                    file_path=str(source),
                    open_password=password,
                ),),
                parent_run_id=run_dir.name,
            ),
            load_routing_rules_snapshot(),
        )
        result = service_result.to_summary_dict()
        atomic_write_json(
            run_dir.parent / service_result.run_id / CLI_RESULT_FILENAME,
            result,
        )
        result = runner_runtime.public_result(
            result,
            run_dir.parent / service_result.run_id,
        )
    print(json.dumps(result, ensure_ascii=False, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
