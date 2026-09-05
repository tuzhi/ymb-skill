"""隔离 Repair Agent 的请求模型。"""

from __future__ import annotations

from dataclasses import dataclass, fields
from typing import Any, Mapping

from runtime.models.skill_result import CONTRACT_VERSION


STAGE_ID = "stage_1_standardize"
REPAIR = "repair"
REPAIR_RESULT_TYPE = "REPAIR_RESULT"


def _declared_payload(model, payload: Mapping[str, Any], name: str) -> dict[str, Any]:
    """由强类型模型校验跨会话字段，不读取协议模板。"""
    if not isinstance(payload, Mapping):
        raise ValueError(f"{name} 必须是 JSON object")
    declared = {item.name for item in fields(model)}
    unknown = sorted(set(payload) - declared)
    missing = sorted(declared - set(payload))
    if unknown:
        raise ValueError(f"{name} 包含协议外字段：{unknown}")
    if missing:
        raise ValueError(f"{name} 缺少协议字段：{missing}")
    return dict(payload)


@dataclass(frozen=True)
class RepairRequest:
    request_id: str
    run_id: str
    run_dir: str
    attempt: int
    role_prompt_ref: str
    input_refs: tuple[str, ...]
    failed_files: tuple[Mapping[str, Any], ...]
    repair_dir: str
    fresh_session_required: bool = True
    inherit_chat_history: bool = False
    role: str = REPAIR
    stage_id: str = STAGE_ID
    contract_version: int = CONTRACT_VERSION

    @classmethod
    def from_mapping(cls, value: Mapping[str, Any]) -> "RepairRequest":
        """从已持久化的跨会话请求恢复，不回读 Stage 结果文件。"""
        value = _declared_payload(cls, value, "repair-request")
        return cls(
            request_id=str(value["request_id"]),
            run_id=str(value["run_id"]),
            run_dir=str(value["run_dir"]),
            attempt=int(value["attempt"]),
            role_prompt_ref=str(value["role_prompt_ref"]),
            input_refs=tuple(str(item) for item in value.get("input_refs") or ()),
            failed_files=tuple(dict(item) for item in value.get("failed_files") or ()),
            repair_dir=str(value["repair_dir"]),
            fresh_session_required=bool(value.get("fresh_session_required", True)),
            inherit_chat_history=bool(value.get("inherit_chat_history", False)),
            role=str(value.get("role") or REPAIR),
            stage_id=str(value.get("stage_id") or STAGE_ID),
            contract_version=int(value.get("contract_version") or CONTRACT_VERSION),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "request_id": self.request_id,
            "run_id": self.run_id,
            "run_dir": self.run_dir,
            "attempt": self.attempt,
            "role": self.role,
            "role_prompt_ref": self.role_prompt_ref,
            "input_refs": list(self.input_refs),
            "failed_files": [dict(item) for item in self.failed_files],
            "repair_dir": self.repair_dir,
            "fresh_session_required": self.fresh_session_required,
            "inherit_chat_history": self.inherit_chat_history,
            "stage_id": self.stage_id,
            "contract_version": self.contract_version,
        }


@dataclass(frozen=True)
class RepairResult:
    """SkillResult.result 内部的 Repair 成功数据。"""

    attempt: int
    outputs: tuple[Mapping[str, Any], ...]
    type: str = REPAIR_RESULT_TYPE
    role: str = REPAIR
    stage_id: str = STAGE_ID

    @classmethod
    def from_mapping(cls, payload: Mapping[str, Any]) -> "RepairResult":
        value = _declared_payload(cls, payload, REPAIR_RESULT_TYPE)
        if value.get("type") != REPAIR_RESULT_TYPE:
            raise ValueError("Repair result.type 无效")
        if value.get("role") != REPAIR or value.get("stage_id") != STAGE_ID:
            raise ValueError("Repair result 角色或阶段无效")
        outputs = value.get("outputs")
        if not isinstance(outputs, list):
            raise ValueError("Repair outputs 必须是 array")
        if not outputs:
            raise ValueError("Repair 完成必须提交标准化 CSV")
        return cls(
            attempt=int(value.get("attempt") or 0),
            outputs=tuple(dict(item) if isinstance(item, Mapping) else item for item in outputs),
            type=str(value.get("type") or ""),
            role=str(value.get("role") or ""),
            stage_id=str(value.get("stage_id") or ""),
        )

    def validate_for(self, request: RepairRequest) -> None:
        if (self.attempt, self.stage_id, self.role) != (
            request.attempt,
            request.stage_id,
            request.role,
        ):
            raise ValueError("Repair 输出契约身份与请求不一致")

        required = {"file_id", "source_md5", "standardized_csv", "row_count", "sha256"}
        expected = {
            str(item["file_id"]): str(item["source_md5"])
            for item in request.failed_files
        }
        actual = {}
        for output in self.outputs:
            if not isinstance(output, Mapping) or set(output) != required:
                raise ValueError("Repair output 字段无效")
            file_id = str(output.get("file_id") or "")
            if file_id in actual or file_id not in expected:
                raise ValueError(f"Repair output file_id 无效：{file_id}")
            source_md5 = str(output.get("source_md5") or "")
            if source_md5 != expected[file_id]:
                raise ValueError(f"Repair output source_md5 无效：{file_id}")
            actual[file_id] = source_md5
        if set(actual) != set(expected):
            missing = sorted(set(expected) - set(actual))
            raise ValueError(f"Repair outputs 未覆盖全部失败文件：{missing}")

    def to_dict(self) -> dict[str, Any]:
        return {
            "type": self.type,
            "attempt": self.attempt,
            "stage_id": self.stage_id,
            "role": self.role,
            "outputs": [dict(item) for item in self.outputs],
        }
