"""完整流水线执行的内存交接模型。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping

from .skill_result import RunStatus


@dataclass(frozen=True)
class PipelineExecutionResult:
    """一次完整流水线执行的内存聚合结果。

    轻量可序列化结果统一持久化到 pipeline_result.json；Service 路径
    直接使用这里的内存值，不回读独立的 Stage 1/QC 文件。
    """

    exit_code: int
    run_id: str
    client_name: str
    parent_run_id: str
    status: RunStatus
    file_results: Mapping[str, Any]
    stages: Mapping[str, Any]
    qc: Mapping[str, Any]
    run_result: Mapping[str, Any]
    error: str | None = None
    integration_report: Mapping[str, Any] = field(default_factory=dict)
    balance_report: Mapping[str, Any] = field(default_factory=dict)
    tag_report: Mapping[str, Any] = field(default_factory=dict)
    dataset: Mapping[str, Any] = field(default_factory=dict)
    deliverable: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(self, "status", RunStatus(self.status))
