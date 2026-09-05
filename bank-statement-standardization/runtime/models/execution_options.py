"""Service 与 PipelineRunner 的内部执行参数。"""

from dataclasses import dataclass, field
from typing import Any


@dataclass
class PipelineOptions:
    run_root: str
    folder: str
    client: str
    client_arg_provided: bool = False
    parent_run_id: str | None = None
    rerun_reason: str = ""
    run_id: str = ""
    error_bundle_mode: str = "none"
    account_type: str | None = None
    file_sleep_seconds: float = 0
    verbose: bool = False
    password_attempt_increment: int = 0
    ai_repair_attempt_increment: int = 0
    repair_result_snapshot: str = ""
    repair_result_sha256: str = ""
    routing_rules_snapshot: Any = None
    file_passwords: dict[str, str] = field(default_factory=dict, repr=False)
