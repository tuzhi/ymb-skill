"""Skill 统一返回结果及失败路由模型。"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field, fields, replace
from enum import StrEnum
from typing import Any, Mapping


CONTRACT_VERSION = 1


class RunStatus(StrEnum):
    """一次 Skill 执行的运行状态。"""

    RUNNING = "RUNNING"
    DONE = "DONE"
    ERROR = "ERROR"
    BLOCKED = "BLOCKED"


class NextAction(StrEnum):
    """SkillResult 的唯一后续动作定义。"""

    DELIVER = "DELIVER"  # 全部处理及验收通过，交付结果
    REQUEST_USER = "REQUEST_USER"  # 需要用户补充密码、文件或参数
    EXECUTE_PIPELINE = "EXECUTE_PIPELINE"  # 执行确定性流水线
    NEED_REPAIR = "NEED_REPAIR"  # Stage 1 可修复失败，进入隔离 Repair
    RESUME = "RESUME"  # 当前角色已完成，把 result 提交回原 Skill 继续
    REPORT_ERROR = "REPORT_ERROR"  # 不可恢复的程序错误或下游阶段错误


class ReasonCode(StrEnum):
    """SkillResult 的唯一失败原因定义。"""

    NONE = ""  # 无失败原因
    INPUT_PASSWORD_REQUIRED = "INPUT_PASSWORD_REQUIRED"  # 文件需要密码
    INPUT_PASSWORD_INVALID = "INPUT_PASSWORD_INVALID"  # 密码错误
    INPUT_SOURCE_INVALID = "INPUT_SOURCE_INVALID"  # 输入路径或格式无效
    ZERO_TRANSACTION_STATEMENT = "ZERO_TRANSACTION_STATEMENT"  # 已识别但本期无交易
    ROUTE_UNMATCHED = "ROUTE_UNMATCHED"  # 未命中解析规则
    ROUTE_AMBIGUOUS = "ROUTE_AMBIGUOUS"  # 同时命中多个解析规则
    READER_FAILED = "READER_FAILED"  # 文件读取或版式解析失败
    TRANSFORM_FAILED = "TRANSFORM_FAILED"  # 数据转换失败
    MAPPING_FAILED = "MAPPING_FAILED"  # 标准字段映射失败
    VALIDATION_FAILED = "VALIDATION_FAILED"  # Validator 验收失败
    QC_HARD_FAILURE = "QC_HARD_FAILURE"  # 硬性质量门禁失败
    EXECUTION_PLAN_INVALID = "EXECUTION_PLAN_INVALID"  # 执行计划无法创建或恢复
    PIPELINE_ALREADY_RUNNING = "PIPELINE_ALREADY_RUNNING"  # 同一输入已有运行中的任务
    UNKNOWN = "UNKNOWN"  # 未归类异常
    DOWNSTREAM_STAGE_FAILURE = "DOWNSTREAM_STAGE_FAILURE"  # Stage 2～4 失败


NEXT_ACTIONS = frozenset(NextAction)
PUBLIC_NEXT_ACTIONS = frozenset({
    NextAction.DELIVER,
    NextAction.REQUEST_USER,
    NextAction.NEED_REPAIR,
    NextAction.RESUME,
    NextAction.REPORT_ERROR,
})
REASON_CODES = frozenset(ReasonCode)
RUN_STATUSES = frozenset(RunStatus)
SKILL_RESULT_REQUIRED_FIELDS = frozenset({
    "contract_version",
    "run_id",
    "status",
    "next_action",
    "reason_code",
    "artifact_refs",
    "context_ref",
    "message",
})

# 公开协议允许的 status / next_action 组合。状态描述当前 Run，动作描述调用方
# 下一步怎么做；二者含义独立，但不能任意组合。
ALLOWED_STATUSES_BY_ACTION = {
    NextAction.DELIVER: frozenset({RunStatus.DONE}),
    NextAction.REQUEST_USER: frozenset({RunStatus.ERROR, RunStatus.BLOCKED}),
    NextAction.EXECUTE_PIPELINE: frozenset({RunStatus.RUNNING}),
    NextAction.NEED_REPAIR: frozenset({RunStatus.ERROR}),
    NextAction.RESUME: frozenset({RunStatus.DONE}),
    # attach 等待超时时，原 Run 仍为 RUNNING，但当前调用方需要报告并停止。
    NextAction.REPORT_ERROR: frozenset({RunStatus.ERROR, RunStatus.RUNNING}),
}


@dataclass(frozen=True)
class RunDecision:
    """确定性策略给出的动作、原因和默认中文提示。"""

    next_action: NextAction
    reason_code: ReasonCode
    message: str

    def with_message(self, message: str) -> "RunDecision":
        return replace(self, message=message)


@dataclass(frozen=True)
class SkillResult:
    run_id: str
    status: RunStatus
    next_action: NextAction
    reason_code: ReasonCode = ReasonCode.NONE
    artifact_refs: tuple[str, ...] = field(default_factory=tuple)
    context_ref: str = ""
    message: str = ""
    action: Mapping[str, Any] = field(default_factory=dict)
    summary: Mapping[str, Any] = field(default_factory=dict)
    result: Mapping[str, Any] = field(default_factory=dict)
    contract_version: int = CONTRACT_VERSION

    def __post_init__(self) -> None:
        object.__setattr__(self, "status", RunStatus(self.status))
        object.__setattr__(self, "next_action", NextAction(self.next_action))
        object.__setattr__(self, "reason_code", ReasonCode(self.reason_code))
        if self.status not in ALLOWED_STATUSES_BY_ACTION[self.next_action]:
            raise ValueError(
                "SkillResult status/next_action 组合无效："
                f"{self.status.value}/{self.next_action.value}"
            )
        if self.contract_version != CONTRACT_VERSION:
            raise ValueError("SkillResult contract_version 无效")
        if not isinstance(self.action, Mapping):
            raise ValueError("action 必须是 object")
        if not isinstance(self.summary, Mapping):
            raise ValueError("summary 必须是 object")
        if not isinstance(self.result, Mapping):
            raise ValueError("result 必须是 object")
        if self.next_action is NextAction.RESUME and not self.result:
            raise ValueError("RESUME 必须包含 result")

    def to_dict(self) -> dict[str, Any]:
        value = asdict(self)
        value["artifact_refs"] = list(self.artifact_refs)
        if not self.action:
            value.pop("action")
        if not self.summary:
            value.pop("summary")
        if not self.result:
            value.pop("result")
        return value

    @classmethod
    def from_mapping(
        cls,
        value: Mapping[str, Any],
        *,
        strict: bool = False,
    ) -> "SkillResult":
        """从 Skill 对外返回的 JSON object 恢复统一结果。"""
        if not isinstance(value, Mapping):
            raise ValueError("SkillResult 必须是 JSON object")
        if strict:
            provided = set(value)
            unknown = sorted(provided - {item.name for item in fields(cls)})
            missing = sorted(SKILL_RESULT_REQUIRED_FIELDS - provided)
            if unknown:
                raise ValueError(f"SkillResult 包含协议外字段：{unknown}")
            if missing:
                raise ValueError(f"SkillResult 缺少协议字段：{missing}")
        return cls(
            run_id=str(value.get("run_id") or ""),
            status=RunStatus(value.get("status")),
            next_action=NextAction(value.get("next_action")),
            reason_code=ReasonCode(value.get("reason_code") or ""),
            artifact_refs=tuple(str(item) for item in value.get("artifact_refs") or ()),
            context_ref=str(value.get("context_ref") or ""),
            message=str(value.get("message") or ""),
            action=dict(value.get("action") or {}),
            summary=dict(value.get("summary") or {}),
            result=dict(value.get("result") or {}),
            contract_version=int(value.get("contract_version") or CONTRACT_VERSION),
        )

    @classmethod
    def from_pipeline_result(cls, value: Mapping[str, Any]) -> "SkillResult":
        """从 pipeline_result.json 的顶层控制字段恢复 SkillResult。"""
        deliverables = value.get("deliverables")
        artifact_refs = value.get("artifact_refs")
        refs = deliverables if isinstance(deliverables, list) else artifact_refs
        return cls(
            run_id=str(value.get("run_id") or ""),
            status=RunStatus(value.get("status")),
            next_action=NextAction(value.get("next_action")),
            reason_code=ReasonCode(value.get("reason_code") or ""),
            artifact_refs=tuple(str(item) for item in refs or ()),
            context_ref=str(value.get("context_ref") or ""),
            message=str(value.get("message") or ""),
            action=dict(value.get("action") or {}),
            summary=dict(value.get("summary") or {}),
            result=dict(value.get("result") or {}),
            contract_version=int(value.get("schema_version") or CONTRACT_VERSION),
        )
