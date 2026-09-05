"""Run 维度的流水标准化应用服务。"""

from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterable, Mapping
import hashlib
import os
import shutil
import tempfile
from dataclasses import dataclass

from runtime.failure_policy import DEFAULT_RETRY_POLICY
from runtime.input_hints import consume_file_password_hints
from runtime.input_snapshot import collect_input_files, prepare_input_snapshot, is_token_vault_secret_artifact
from runtime import result_store as RS
from runtime.models import PipelineExecutionResult
from runtime.models.execution_options import PipelineOptions
from runtime.models import skill_result as R
from runtime.runner import PipelineRunner, load_parent_run_context, public_result
from runtime.result_store import atomic_write_json
from harness.repair_handoff import (
    accept_repair_result,
    prepare_repair_handoff,
    read_object,
    sha256,
)

from .models import (
    InputFile,
    StandardizationRequest,
    StandardizationResult,
)
from .result_mapper import build_standardization_result
from ymb_standardization_core.readers.routing.rule_loader import RoutingRulesSnapshot


@dataclass(frozen=True)
class ServiceExecutionOptions:
    """应用入口传给 Runner 的执行控制项，不参与业务请求建模。"""

    run_id: str = ""
    error_bundle_mode: str = "full"
    account_type: str | None = None
    file_sleep_seconds: float = 0
    verbose: bool = False


class NoProcessableInputError(ValueError):
    """目录快照中没有可提交给流水线的文件。"""


def _md5(path: Path) -> str:
    digest = hashlib.md5()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return "md5:" + digest.hexdigest()


class StatementService:
    """使用显式规则快照同步执行标准化或草稿规则测试。"""

    def __init__(
        self,
        workspace_path: str | os.PathLike[str],
        *,
        run_root: str | os.PathLike[str] | None = None,
    ) -> None:
        self.workspace_path = self._initialize_workspace(workspace_path)
        self.input_root = self.workspace_path / "input"
        self.run_root = (
            Path(run_root).expanduser().resolve()
            if run_root
            else self.workspace_path / "runs"
        )
        self.run_root.mkdir(parents=True, exist_ok=True)
        self.bi_output_root = self.workspace_path / "bi_output"

    @classmethod
    @contextmanager
    def temporary(cls, run_root: str | os.PathLike[str]):
        """创建仅供同步目录输入使用的临时 Workspace。"""
        with tempfile.TemporaryDirectory(prefix="statement-service-") as workspace:
            yield cls(workspace, run_root=run_root)

    def _create_pipeline(
        self,
        request: StandardizationRequest,
        routing_rules_snapshot: RoutingRulesSnapshot | None = None,
        *,
        repair_result_snapshot: str | os.PathLike[str] | None = None,
        repair_result_sha256: str | None = None,
        execution_options: ServiceExecutionOptions | None = None,
        prepared_input: Path | None = None,
    ) -> PipelineRunner:
        """把公开请求转换为一次确定性 Pipeline；密码只保留在内存中。"""
        if not isinstance(request, StandardizationRequest):
            raise TypeError("request 必须是 StandardizationRequest")
        if routing_rules_snapshot is not None and not isinstance(
            routing_rules_snapshot,
            RoutingRulesSnapshot,
        ):
            raise TypeError("rules 必须是 RoutingRulesSnapshot")
        self._validate_input_files(request.files, parent_run_id=request.parent_run_id)
        options = execution_options or ServiceExecutionOptions()
        if not isinstance(options, ServiceExecutionOptions):
            raise TypeError("execution_options 必须是 ServiceExecutionOptions")
        uploads = list(request.files)
        removed = list(request.remove_file_ids)
        parent_run_id = request.parent_run_id
        if not parent_run_id and (
            not str(request.client_name or "").strip() or not uploads
        ):
            raise ValueError("首次运行必须提供 client_name 和至少一个文件")
        if not parent_run_id and removed:
            raise ValueError("remove_file_ids 只能用于增量运行")
        if parent_run_id and request.client_name:
            raise ValueError("增量运行的 client_name 必须从父 Run 继承")
        has_open_passwords = any(item.open_password is not None for item in uploads)
        if repair_result_snapshot and not parent_run_id:
            raise ValueError("Repair snapshot 只能用于显式 Child Run")

        if prepared_input is not None and parent_run_id:
            raise ValueError("已准备目录只用于首次运行")
        staging = prepared_input or Path(tempfile.mkdtemp(prefix="statement-input-", dir=self.run_root))
        try:
            if parent_run_id:
                parent = load_parent_run_context(str(self.run_root), parent_run_id)
                parent_result = RS.load_pipeline_result(parent["parent_run_dir"])
                if parent_result.get("status") == "RUNNING":
                    raise RuntimeError("RUNNING 状态的 Run 不能作为父运行")
                if (
                    has_open_passwords
                    and int(parent.get("password_attempt") or 0)
                    >= DEFAULT_RETRY_POLICY.max_password_attempts
                ):
                    raise RuntimeError("密码尝试次数已达上限")
                parent_input = Path(parent["parent_run_dir"]) / "input"
                if not parent_input.is_dir():
                    raise RuntimeError(f"父 Run 缺少输入快照：{parent_run_id}")
                shutil.copytree(parent_input, staging, dirs_exist_ok=True)
                self._remove_files(staging, removed)

            changed = self._copy_uploads(staging, [] if prepared_input is not None else uploads)
            file_passwords = self._file_passwords_from_inputs(staging, uploads)
            password_retry = bool(file_passwords)
            if not any(path.is_file() for path in staging.rglob("*")):
                raise ValueError("当前有效文件集合不能为空")

            args = PipelineOptions(
                run_root=str(self.run_root),
                folder=str(staging),
                client=str(request.client_name or ""),
                client_arg_provided=bool(request.client_name),
                error_bundle_mode=options.error_bundle_mode,
                parent_run_id=parent_run_id,
                rerun_reason=self._rerun_reason(
                    parent_run_id,
                    changed,
                    removed,
                    password_retry=password_retry,
                    ai_repair=bool(repair_result_snapshot),
                ),
                account_type=options.account_type,
                file_sleep_seconds=options.file_sleep_seconds,
                verbose=options.verbose,
                password_attempt_increment=1 if password_retry else 0,
                ai_repair_attempt_increment=1 if repair_result_snapshot else 0,
                repair_result_snapshot=str(repair_result_snapshot or ""),
                repair_result_sha256=str(repair_result_sha256 or ""),
                routing_rules_snapshot=routing_rules_snapshot,
                file_passwords=file_passwords,
                run_id=options.run_id,
            )
            return PipelineRunner(args, prepared_input=True)
        finally:
            shutil.rmtree(staging, ignore_errors=True)

    def execute_standardization(
        self,
        request: StandardizationRequest,
        rules: RoutingRulesSnapshot,
        *,
        execution_options: ServiceExecutionOptions | None = None,
        repair_result_snapshot: str | os.PathLike[str] | None = None,
        repair_result_sha256: str | None = None,
    ) -> StandardizationResult:
        """使用指定规则快照，同步执行完整流水标准化。

        参数：
            request: 客户、输入文件、父 Run 和密码提示等任务参数。
            rules: 本次 Run 独占使用的不可变 Router 规则快照。

        返回：
            可由上层直接入库的 ``StandardizationResult``，包含文件结果、
            Stage 状态、QC、分析摘要、产物引用和结构化错误。

        异常：
            TypeError: 请求或规则快照类型不正确。
            FileNotFoundError: 输入文件或父 Run 不存在。
            ValueError: 参数、文件 MD5 或增量文件快照不合法。

        方法会创建独立 Run 目录并同步等待 Stage 1～4、QC 和 Validator
        完成。Run 启动后固定使用 ``rules``，不会在文件之间重新加载 YAML。
        """
        if not isinstance(rules, RoutingRulesSnapshot):
            raise TypeError("rules 必须是 RoutingRulesSnapshot")
        pipeline = self._create_pipeline(
            request,
            rules,
            execution_options=execution_options,
            repair_result_snapshot=repair_result_snapshot,
            repair_result_sha256=repair_result_sha256,
        )
        return self._execute_pipeline(pipeline, rules)

    @staticmethod
    def _execute_pipeline(pipeline, rules):
        execution = pipeline.execute()
        if not isinstance(execution, PipelineExecutionResult):
            raise TypeError("PipelineRunner 必须返回 PipelineExecutionResult")
        return build_standardization_result(execution, rules.version)

    def execute_folder(
        self,
        source: str | os.PathLike[str],
        client_name: str | None,
        rules: RoutingRulesSnapshot,
        *,
        parent_run_id: str | None = None,
        execution_options: ServiceExecutionOptions | None = None,
    ) -> StandardizationResult:
        """将目录或 ZIP 转换为正式请求并同步执行。"""
        temporary = Path(tempfile.mkdtemp(prefix=".folder-", dir=self.input_root))
        try:
            snapshot, _ = prepare_input_snapshot(str(source), str(temporary))
            root = Path(snapshot).resolve()
            passwords = consume_file_password_hints(root)
            files = []
            for value in collect_input_files(root):
                path = Path(value).resolve()
                relative = path.relative_to(root).as_posix()
                files.append(InputFile(
                    file_name=relative,
                    file_path=str(path),
                    open_password=passwords.get(relative),
                ))
            if not files and not parent_run_id:
                raise NoProcessableInputError("无可处理的银行流水文件")
            if not isinstance(rules, RoutingRulesSnapshot):
                raise TypeError("rules 必须是 RoutingRulesSnapshot")
            request = StandardizationRequest(
                    client_name=client_name,
                    files=tuple(files),
                    parent_run_id=parent_run_id,
            )
            if parent_run_id:
                return self.execute_standardization(request, rules, execution_options=execution_options)
            pipeline = self._create_pipeline(
                request, rules, execution_options=execution_options, prepared_input=root,
            )
            return self._execute_pipeline(pipeline, rules)
        finally:
            shutil.rmtree(temporary, ignore_errors=True)

    def resume_repair(
        self,
        parent_run_dir: str | os.PathLike[str],
        *,
        request_id: str,
        session_id: str,
        payload: Mapping[str, Any],
        rules: RoutingRulesSnapshot,
        usage: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """接收 Repair SkillResult，并在成功时幂等启动 Child Run。"""
        run_dir = self._parent_run_dir(parent_run_dir)
        handoff = prepare_repair_handoff(run_dir)
        repair_result = accept_repair_result(
            handoff,
            request_id=request_id,
            session_id=session_id,
            payload=payload,
            usage=usage,
        )
        if repair_result.next_action is not R.NextAction.RESUME:
            return repair_result.to_dict()

        checksum = sha256(handoff.result_path)
        if handoff.launch_path.is_file():
            launch = read_object(handoff.launch_path)
            if launch.get("parent_run_id") != handoff.request.run_id:
                raise RuntimeError("child_run_launch parent_run_id 不匹配")
            if launch.get("repair_result_sha256") != checksum:
                raise RuntimeError("child_run_launch Repair checksum 不匹配")
            child_run_id = str(launch.get("child_run_id") or "")
            if not child_run_id:
                raise RuntimeError("child_run_launch 缺少 child_run_id")
            child_dir = self.run_root / child_run_id
            result = RS.read_json(child_dir / RS.CLI_RESULT_FILENAME, None)
            if result is None:
                result = R.SkillResult.from_pipeline_result(
                    RS.load_pipeline_result(child_dir)
                ).to_dict()
        else:
            service_result = self.execute_standardization(
                StandardizationRequest(
                    client_name=None,
                    files=(),
                    parent_run_id=handoff.request.run_id,
                ),
                rules,
                repair_result_snapshot=handoff.result_path,
                repair_result_sha256=checksum,
            )
            child_run_id = service_result.run_id
            child_dir = self.run_root / child_run_id
            result = service_result.to_summary_dict()
            atomic_write_json(child_dir / RS.CLI_RESULT_FILENAME, result)
            atomic_write_json(handoff.launch_path, {
                "contract_version": 1,
                "parent_run_id": handoff.request.run_id,
                "repair_result_ref": handoff.result_path.relative_to(run_dir).as_posix(),
                "repair_result_sha256": checksum,
                "child_run_id": child_run_id,
            })
        return public_result(result, child_dir)

    def retry_password(
        self,
        parent_run_dir: str | os.PathLike[str],
        *,
        file_name: str,
        password: str,
        rules: RoutingRulesSnapshot,
    ) -> dict[str, Any]:
        """用内存中的 PDF 密码启动确定性 Child Run。"""
        run_dir = self._parent_run_dir(parent_run_dir)
        if not password:
            raise ValueError("密码不能为空")
        relative = self._relative_upload_name(file_name)
        source = run_dir / "input" / relative
        service_result = self.execute_standardization(
            StandardizationRequest(
                client_name=None,
                files=(InputFile(
                    file_name=relative,
                    file_path=str(source),
                    open_password=password,
                ),),
                parent_run_id=run_dir.name,
            ),
            rules,
        )
        child_dir = self.run_root / service_result.run_id
        result = service_result.to_summary_dict()
        atomic_write_json(child_dir / RS.CLI_RESULT_FILENAME, result)
        return public_result(result, child_dir)

    def _parent_run_dir(self, value: str | os.PathLike[str]) -> Path:
        run_dir = Path(value).expanduser().resolve()
        if run_dir.parent != self.run_root.resolve():
            raise ValueError("run_dir 必须是当前 Workspace runs/ 下的直接子目录")
        if not run_dir.is_dir():
            raise FileNotFoundError(f"Run 目录不存在：{run_dir}")
        return run_dir

    @staticmethod
    def _copy_uploads(staging: Path, uploads: list[InputFile]) -> bool:
        changed = False
        hash_to_path = {}
        for path in sorted(staging.rglob("*")):
            if not path.is_file():
                continue
            file_id = _md5(path)
            if file_id in hash_to_path:
                path.unlink()
            else:
                hash_to_path[file_id] = path
        for upload in uploads:
            if not isinstance(upload, InputFile):
                raise TypeError("files 必须包含 InputFile")
            filename = StatementService._relative_upload_name(upload.file_name)
            # 输入准备不再依赖 Runner 二次快照，保留原快照的敏感文件过滤。
            if is_token_vault_secret_artifact(filename) or {".git", "__pycache__"}.intersection(Path(filename).parts[:-1]):
                continue
            source = Path(upload.file_path).resolve()
            if not filename or not source.is_file():
                raise ValueError("InputFile 必须包含有效的 file_name 和 file_path")
            target = staging / filename
            target.parent.mkdir(parents=True, exist_ok=True)
            incoming_hash = _md5(source)
            same_content = hash_to_path.get(incoming_hash)
            if same_content is not None and same_content != target and not target.is_file():
                continue
            if target.is_file():
                previous_hash = _md5(target)
                if hash_to_path.get(previous_hash) == target:
                    hash_to_path.pop(previous_hash, None)
            if same_content is not None and same_content != target:
                same_content.unlink()
            shutil.copy2(source, target)
            hash_to_path[incoming_hash] = target
            changed = True
        return changed

    @staticmethod
    def _remove_files(staging: Path, file_ids: Iterable[str]) -> None:
        targets = {
            value if str(value).startswith("md5:") else f"md5:{value}"
            for value in (str(item).strip() for item in file_ids)
            if value
        }
        if not targets:
            return
        found = set()
        for path in staging.rglob("*"):
            if path.is_file() and _md5(path) in targets:
                found.add(_md5(path))
                path.unlink()
        missing = targets - found
        if missing:
            raise ValueError(f"remove_file_ids 不存在：{sorted(missing)}")

    @staticmethod
    def _rerun_reason(
        parent_run_id: str | None,
        changed: bool,
        remove_file_ids: Iterable[str] | None,
        *,
        password_retry: bool = False,
        ai_repair: bool = False,
    ) -> str:
        if not parent_run_id:
            return ""
        if password_retry:
            return "password_retry"
        if ai_repair:
            return "ai_repair_after_stage_1_failure"
        if changed or list(remove_file_ids or []):
            return "incremental_input_changed"
        return "resume_parent_run"

    @staticmethod
    def _file_passwords_from_inputs(
        staging: Path,
        files: Iterable[InputFile],
    ) -> dict[str, str]:
        """把文件级打开密码转换为 Reader 使用的相对路径映射。"""
        normalized = {}
        for item in files:
            if item.open_password is None:
                continue
            relative = Path(StatementService._relative_upload_name(item.file_name))
            password = str(item.open_password)
            if not password:
                raise ValueError(f"文件打开密码不能为空：{item.file_name}")
            target = (staging / relative).resolve()
            if staging.resolve() not in target.parents or not target.is_file():
                raise FileNotFoundError(f"密码对应文件不存在：{relative.as_posix()}")
            normalized[relative.as_posix()] = password
        return normalized

    @staticmethod
    def _relative_upload_name(value: str) -> str:
        """保留合法相对目录，避免 CLI 文件夹适配时压平同名文件。"""
        text = str(value or "").replace("\\", "/").strip()
        relative = Path(text)
        if not text or relative.is_absolute() or ".." in relative.parts:
            raise ValueError(f"file_name 必须是安全相对路径：{value}")
        return relative.as_posix()

    @staticmethod
    def _initialize_workspace(workspace_path: str | os.PathLike[str]) -> Path:
        raw = Path(workspace_path).expanduser()
        if not raw.is_absolute():
            raise ValueError("workspace_path 必须是绝对路径")
        workspace = raw.resolve()
        workspace.mkdir(parents=True, exist_ok=True)
        for name in ("input", "runs", "bi_output"):
            child = workspace / name
            child.mkdir(parents=True, exist_ok=True)
            if child.resolve().parent != workspace:
                raise ValueError(f"Workspace 子目录不能通过软链接越界：{name}")
        return workspace

    def _validate_input_files(
        self,
        files: Iterable[InputFile],
        *,
        parent_run_id: str | None,
    ) -> None:
        allowed_roots = [self.input_root]
        if parent_run_id:
            allowed_roots.append(self.run_root / parent_run_id / "input")
        for item in files:
            if not isinstance(item, InputFile):
                raise TypeError("files 必须包含 InputFile")
            path = Path(item.file_path).resolve()
            if not path.is_file():
                raise FileNotFoundError(f"输入文件不存在：{path}")
            if not any(path == root or root in path.parents for root in allowed_roots):
                scope = (
                    "Workspace input/ 或父 Run input/"
                    if parent_run_id
                    else "Workspace input/"
                )
                raise ValueError(f"输入文件必须位于{scope}内：{path}")
            expected = str(item.file_md5 or "").strip()
            if expected:
                expected = expected if expected.startswith("md5:") else f"md5:{expected}"
                if _md5(path) != expected:
                    raise ValueError(f"输入文件 MD5 不一致：{item.file_name}")
