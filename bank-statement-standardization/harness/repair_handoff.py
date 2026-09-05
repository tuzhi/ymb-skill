"""Repair 跨会话交接的持久化工具；不承担业务编排。"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping
import hashlib
import json

from runtime import failure_policy as F
from runtime.models import skill_result as R
from runtime import result_store as RS
from runtime.result_store import atomic_write_json

from .models import CONTRACT_VERSION, REPAIR, RepairRequest, RepairResult


SKILL_ROOT = Path(__file__).resolve().parents[1]
REPAIR_ROLE_PATH = SKILL_ROOT / "roles" / "repair.md"


def read_object(path: str | Path) -> dict[str, Any]:
    path = Path(path)
    if not path.is_file():
        raise FileNotFoundError(f"缺少文件：{path}")
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError(f"JSON 必须是 object：{path}")
    return value


def sha256(path: str | Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _canonical_hash(value: object) -> str:
    encoded = json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _normalize_token_usage(
    usage: Mapping[str, Any],
) -> tuple[dict[str, int | None], str]:
    keys = ("input_tokens", "output_tokens", "cached_input_tokens")
    normalized = {
        key: max(0, int(usage[key])) if usage.get(key) is not None else None
        for key in keys
    }
    known_count = sum(value is not None for value in normalized.values())
    if known_count == len(keys):
        status = "available"
    elif known_count == 0:
        status = "unavailable"
    else:
        status = "partial"
    return normalized, status


@dataclass(frozen=True)
class RepairHandoff:
    """一次已持久化 Repair 交接的位置和身份。"""

    run_dir: Path
    request: RepairRequest

    @property
    def repair_dir(self) -> Path:
        return self.run_dir / "repair" / f"attempt-{self.request.attempt:02d}"

    @property
    def request_path(self) -> Path:
        return self.repair_dir / "repair_request.json"

    @property
    def result_path(self) -> Path:
        return self.repair_dir / "repair_result.json"

    @property
    def receipt_path(self) -> Path:
        return self.repair_dir / "session-receipt.json"

    @property
    def launch_path(self) -> Path:
        return self.repair_dir / "child_run_launch.json"


def prepare_repair_handoff(
    run_dir: str | Path,
    *,
    run_result: Mapping[str, Any] | None = None,
    stage_results: Mapping[str, Any] | None = None,
    attempts: Mapping[str, Any] | None = None,
) -> RepairHandoff:
    """从 NEED_REPAIR Run 生成一次不可变 RepairRequest。"""
    run_dir = Path(run_dir).resolve()
    run_id = run_dir.name
    pipeline_result = (
        RS.load_pipeline_result(run_dir)
        if run_result is None or attempts is None
        else {}
    )
    public_result = (
        dict(run_result)
        if run_result is not None
        else R.SkillResult.from_pipeline_result(pipeline_result).to_dict()
    )
    if public_result.get("run_id") != run_id:
        raise ValueError("SkillResult 与 Run 目录不一致")
    if public_result.get("next_action") != R.NextAction.NEED_REPAIR:
        raise ValueError("当前 Run 不需要 AI Repair")
    attempt_state = dict(attempts or pipeline_result.get("attempts") or {})
    attempt = int(attempt_state.get("ai_repair") or 0) + 1
    if attempt > F.DEFAULT_RETRY_POLICY.max_repair_attempts:
        raise RuntimeError("AI 修复次数已达上限")
    input_root = (run_dir / "input").resolve()
    if not input_root.is_dir():
        raise FileNotFoundError("父 Run 缺少 input 快照")
    if not REPAIR_ROLE_PATH.is_file():
        raise FileNotFoundError(f"缺少 Repair 角色说明：{REPAIR_ROLE_PATH}")

    repair_dir = run_dir / "repair" / f"attempt-{attempt:02d}"
    request_path = repair_dir / "repair_request.json"
    if request_path.is_file():
        request = RepairRequest.from_mapping(read_object(request_path))
        if request.run_id != run_id or request.attempt != attempt:
            raise RuntimeError("repair_request.json 与当前 Run 不一致")
        return RepairHandoff(run_dir, request)

    files = dict(stage_results or pipeline_result.get("file_results") or {}).get("files")
    if not isinstance(files, dict):
        raise ValueError("pipeline_result.json 缺少 file_results.files 对象")
    failed_files = []
    for file_id, record in files.items():
        if not isinstance(record, Mapping) or record.get("status") not in {"ERROR", "BLOCKED"}:
            continue
        relative = str(record.get("relative_path") or "").strip()
        if not relative:
            raise ValueError(f"失败文件缺少 relative_path：{record.get('name') or ''}")
        path = (input_root / relative).resolve()
        if input_root not in path.parents or not path.is_file():
            raise ValueError(f"失败文件路径无效：{relative}")
        if not str(file_id).startswith("md5:"):
            raise ValueError(f"失败文件 file_id 无效：{relative}")
        failed_files.append({
            "file_id": file_id,
            "source_md5": file_id,
            "name": str(record.get("name") or path.name),
            "input_ref": path.relative_to(run_dir).as_posix(),
            "status": str(record.get("status") or ""),
            "reason_code": str(record.get("reason_code") or ""),
            "message": str(record.get("message") or ""),
        })
    if not failed_files:
        raise ValueError("Stage 1 没有可交给 Repair Agent 的失败文件")
    seed = {
        "run_id": run_id,
        "attempt": attempt,
        "failed_files": failed_files,
        "role_prompt_sha256": sha256(REPAIR_ROLE_PATH),
    }
    request = RepairRequest(
        request_id=f"{run_id}:{attempt}:repair:{_canonical_hash(seed)[:16]}",
        run_id=run_id,
        run_dir=run_dir.as_posix(),
        attempt=attempt,
        role_prompt_ref=REPAIR_ROLE_PATH.resolve().as_posix(),
        input_refs=tuple(item["input_ref"] for item in failed_files),
        failed_files=tuple(failed_files),
        repair_dir=repair_dir.resolve().as_posix(),
    )
    handoff = RepairHandoff(run_dir, request)
    repair_dir.mkdir(parents=True, exist_ok=True)
    atomic_write_json(request_path, request.to_dict())
    return handoff


def accept_repair_result(
    handoff: RepairHandoff,
    *,
    request_id: str,
    session_id: str,
    payload: Mapping[str, Any],
    usage: Mapping[str, Any] | None = None,
) -> R.SkillResult:
    """验收跨会话身份并保存结果；CSV 内容留给 Pipeline/Validator 校验。"""
    request = handoff.request
    if request_id != request.request_id:
        raise RuntimeError("repair request_id 与当前请求不匹配")
    if not str(session_id or "").strip():
        raise ValueError("session_id 不能为空")
    _assert_fresh_session(handoff, session_id)
    result = R.SkillResult.from_mapping(payload, strict=True)
    if result.run_id != request.run_id:
        raise ValueError("Repair 输出契约身份与请求不一致")
    if result.next_action not in {
        R.NextAction.RESUME,
        R.NextAction.REQUEST_USER,
        R.NextAction.REPORT_ERROR,
    }:
        raise ValueError("Repair SkillResult.next_action 无效")
    if result.next_action is R.NextAction.RESUME:
        RepairResult.from_mapping(result.result).validate_for(request)
    elif result.result:
        raise ValueError("未完成 Repair 时不得返回 result")

    value = result.to_dict()
    handoff.repair_dir.mkdir(parents=True, exist_ok=True)
    if handoff.result_path.is_file() and read_object(handoff.result_path) != value:
        raise RuntimeError("repair_result.json 不可覆盖")
    atomic_write_json(handoff.result_path, value)
    _write_receipt(handoff, session_id, usage or {})
    return result


def _assert_fresh_session(handoff: RepairHandoff, session_id: str) -> None:
    pattern = "*/repair/attempt-*/session-receipt.json"
    for receipt_path in handoff.run_dir.parent.glob(pattern):
        receipt = read_object(receipt_path)
        if (
            receipt.get("session_id") == session_id
            and receipt_path.resolve() != handoff.receipt_path.resolve()
        ):
            raise RuntimeError("每个 Repair attempt 必须使用不同的新会话")


def _write_receipt(
    handoff: RepairHandoff,
    session_id: str,
    usage: Mapping[str, Any],
) -> None:
    normalized_usage, measurement_status = _normalize_token_usage(usage)
    request = handoff.request
    receipt = {
        "contract_version": CONTRACT_VERSION,
        "run_id": request.run_id,
        "attempt": request.attempt,
        "role": REPAIR,
        "request_id": request.request_id,
        "session_id": session_id,
        "output_path": handoff.result_path.relative_to(handoff.run_dir).as_posix(),
        "output_sha256": sha256(handoff.result_path),
        "measurement_status": measurement_status,
        "usage": normalized_usage,
    }
    if handoff.receipt_path.is_file() and read_object(handoff.receipt_path) != receipt:
        raise RuntimeError("Repair session receipt 不可覆盖")
    atomic_write_json(handoff.receipt_path, receipt)
    _record_usage(handoff, session_id, normalized_usage, measurement_status)


def _record_usage(
    handoff: RepairHandoff,
    session_id: str,
    usage: Mapping[str, int | None],
    measurement_status: str,
) -> None:
    path = handoff.run_dir / "token_usage.json"
    data = read_object(path) if path.is_file() else {
        "contract_version": 1,
        "run_id": handoff.request.run_id,
        "measurement_scope": "repair_sessions_only",
        "measurement_status": "not_started",
        "ai_session_count": 0,
        "input_tokens": 0,
        "output_tokens": 0,
        "cached_input_tokens": 0,
        "sessions": [],
    }
    if any(item.get("session_id") == session_id for item in data.get("sessions", [])):
        return
    entry = {
        "session_id": session_id,
        "attempt": handoff.request.attempt,
        "role": REPAIR,
        "measurement_status": measurement_status,
        **usage,
    }
    data.setdefault("sessions", []).append(entry)
    data["measurement_scope"] = "repair_sessions_only"
    data["ai_session_count"] = len(data["sessions"])
    data["measurement_status"] = measurement_status
    data.update(usage)
    atomic_write_json(path, data)
