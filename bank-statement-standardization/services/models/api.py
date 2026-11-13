"""流水标准化 Service 对外请求与结果 DTO。"""

from __future__ import annotations

from dataclasses import dataclass, field, fields, is_dataclass
from datetime import date, datetime
from decimal import Decimal
import io
import json
import os
from pathlib import Path
import tempfile
from typing import Any, Mapping
import zipfile

from runtime.models.skill_result import RunStatus

from .dataset import DatasetTableDTO, StandardizationDatasetDTO


@dataclass(frozen=True)
class ServiceError:
    code: str
    message: str
    details: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class InputFile:
    """标准化服务可读取的单个输入文件。"""

    file_name: str
    file_path: str
    file_md5: str = ""
    open_password: str | None = field(
        default=None,
        repr=False,
        compare=False,
    )


@dataclass(frozen=True)
class StandardizationRequest:
    """同步标准化请求；Run ID 仍由 Python Runner 生成。"""

    client_name: str | None
    files: tuple[InputFile, ...]
    parent_run_id: str | None = None
    remove_file_ids: tuple[str, ...] = ()


@dataclass(frozen=True)
class FileResultDTO:
    """一个输入文件的公开结果；摘要与 QC 明细分开，账号始终保留为字符串。"""

    file_id: str  # 输入文件内容标识，关联原始文件。
    file_name: str  # 原始输入文件名。
    status: str  # 文件处理状态：PENDING / DONE / BLOCKED / ERROR。
    message: str = ""  # 中文摘要；旧报文缺失时为空，不推测历史结论。
    reason_code: str = ""  # 机器可读原因码，正常完成时为空。
    record_count: int = 0  # 该文件解析出的交易笔数。
    owner_name: str | None = None  # 本方名称；缺失或不唯一时为空。
    owner_account: str | None = None  # 本方账号；保留前导零及掩码。
    route: Mapping[str, Any] = field(default_factory=dict)  # 已识别模板、Reader、银行和账户类型。
    qc_file: Mapping[str, Any] = field(default_factory=dict)  # 文件 QC 状态、计数及逐规则明细。

    @classmethod
    def from_mapping(cls, value: Mapping[str, Any]) -> FileResultDTO:
        """从 JSON 文件对象恢复 DTO；兼容旧报文缺少可选字段及未来扩展字段。"""
        if not isinstance(value, Mapping):
            raise ValueError("file_results 元素必须是对象")
        return cls(**{item.name: value[item.name] for item in fields(cls) if item.name in value})


@dataclass(frozen=True)
class StandardizationResult:
    """同步标准化的唯一公开结果；dataset 在进程内可直接持有 DataFrame。"""

    run_id: str
    status: RunStatus
    next_action: str
    message: str
    client: Mapping[str, Any]
    rule_snapshot: Mapping[str, Any]
    summary: Mapping[str, Any]
    file_results: list[FileResultDTO]
    stages: Mapping[str, Any]
    qc_client: Mapping[str, Any]
    business_summary: Mapping[str, Any]
    dataset: StandardizationDatasetDTO
    deliverable: Mapping[str, Any]
    action: Mapping[str, Any] = field(default_factory=dict)
    parent_run_id: str = ""
    reason_code: str = ""
    artifact_refs: tuple[str, ...] = ()
    context_ref: str = ""
    contract_version: int = 1
    error: str | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "status", RunStatus(self.status))
        if not isinstance(self.file_results, list):
            raise ValueError("file_results 必须是对象数组")
        object.__setattr__(self, "file_results", [
            item if isinstance(item, FileResultDTO) else FileResultDTO.from_mapping(item)
            for item in self.file_results
        ])
        if not isinstance(self.dataset, StandardizationDatasetDTO):
            object.__setattr__(
                self,
                "dataset",
                StandardizationDatasetDTO.from_mapping(self.dataset),
            )

    def to_summary_dict(self) -> dict[str, Any]:
        """返回不含 dataset 的轻量结果，供状态返回、日志和数据库主表使用。"""
        return {
            item.name: self._json_value(getattr(self, item.name))
            for item in fields(self)
            if item.name != "dataset"
        }

    @staticmethod
    def _json_scalar(value: Any) -> Any:
        """把单个 DataFrame 单元转换为标准 JSON 标量，不复制整张表。"""
        if value is None:
            return None
        try:
            import pandas as pd

            missing = pd.isna(value)
            if bool(missing):
                return None
        except (TypeError, ValueError):
            pass
        if isinstance(value, (datetime, date)):
            return value.isoformat()
        if isinstance(value, Decimal):
            return float(value)
        if isinstance(value, os.PathLike):
            return os.fspath(value)
        if hasattr(value, "item"):
            try:
                return value.item()
            except (TypeError, ValueError):
                pass
        return value

    @classmethod
    def _json_value(cls, value: Any) -> Any:
        """递归展开轻量 DTO；不会接触或复制 dataset DataFrame。"""
        if is_dataclass(value) and not isinstance(value, type):
            return {
                item.name: cls._json_value(getattr(value, item.name))
                for item in fields(value)
            }
        if isinstance(value, Mapping):
            return {key: cls._json_value(item) for key, item in value.items()}
        if isinstance(value, (list, tuple)):
            return [cls._json_value(item) for item in value]
        return cls._json_scalar(value)

    @classmethod
    def _json_default(cls, value: Any) -> Any:
        normalized = cls._json_value(value)
        if normalized is value:
            raise TypeError(f"Object of type {type(value).__name__} is not JSON serializable")
        return normalized

    @staticmethod
    def _write_chunks(stream: io.BufferedWriter, chunks: Any) -> None:
        for chunk in chunks:
            stream.write(chunk.encode("utf-8"))

    @classmethod
    def _write_dataset_table(
        cls,
        stream: io.BufferedWriter,
        table: DatasetTableDTO[Any],
        encoder: json.JSONEncoder,
    ) -> None:
        """逐行写入英文 DTO 字段；每次只创建当前行的轻量字典。"""
        stream.write(b"[")
        first = True
        for row in table:
            if first:
                first = False
            else:
                stream.write(b",")
            payload = {
                item.name: cls._json_value(getattr(row, item.name))
                for item in fields(row)
            }
            cls._write_chunks(stream, encoder.iterencode(payload))
        stream.write(b"]")

    def write_zip(
        self,
        path: str | os.PathLike[str],
        *,
        member_name: str = "standardization_result.json",
    ) -> str:
        """把完整 DTO 逐行编码并直接压缩到 ZIP，不创建完整 dict 或 JSON 字符串。"""
        return self._write_archive(path, member_name, self)

    def write_dataset(
        self, path: str | os.PathLike[str], *, member_name: str = "dataset.json",
    ) -> str:
        """仅将六张 dataset 表逐行写入 ZIP，不包含运行状态、汇总或交付信息。"""
        return self._write_archive(path, member_name, self.dataset)

    @classmethod
    def _write_object(cls, stream, value, encoder) -> None:
        """共享对象写入逻辑；数据表始终逐行编码，避免展开整份 DataFrame。"""
        stream.write(b"{")
        for index, item in enumerate(fields(value)):
            if index:
                stream.write(b",")
            cls._write_chunks(stream, encoder.iterencode(item.name))
            stream.write(b":")
            child = getattr(value, item.name)
            if isinstance(child, StandardizationDatasetDTO):
                cls._write_object(stream, child, encoder)
            elif isinstance(child, DatasetTableDTO):
                cls._write_dataset_table(stream, child, encoder)
            else:
                cls._write_chunks(stream, encoder.iterencode(child))
        stream.write(b"}")

    @classmethod
    def _write_archive(cls, path, member_name, value) -> str:
        """临时文件写完后原子替换目标；失败时不破坏已有 ZIP。"""
        if not member_name or Path(member_name).name != member_name:
            raise ValueError("member_name 必须是 ZIP 根目录下的单个文件名")
        destination = Path(path).expanduser().resolve()
        destination.parent.mkdir(parents=True, exist_ok=True)
        descriptor, temporary = tempfile.mkstemp(
            prefix=f".{destination.name}.",
            suffix=".tmp",
            dir=destination.parent,
        )
        os.close(descriptor)
        encoder = json.JSONEncoder(
            ensure_ascii=False,
            allow_nan=False,
            separators=(",", ":"),
            default=cls._json_default,
        )
        try:
            with zipfile.ZipFile(
                temporary,
                mode="w",
                compression=zipfile.ZIP_DEFLATED,
                allowZip64=True,
            ) as archive:
                with archive.open(member_name, mode="w", force_zip64=True) as raw:
                    with io.BufferedWriter(raw, buffer_size=1024 * 1024) as stream:
                        cls._write_object(stream, value, encoder)
            os.replace(temporary, destination)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)
        return str(destination)

    @staticmethod
    def _read_archive(path, member_name) -> dict[str, Any]:
        """直接读取指定 ZIP 成员，不解压到磁盘；读取端需要容纳完整 JSON。"""
        if not member_name or Path(member_name).name != member_name:
            raise ValueError("member_name 必须是 ZIP 根目录下的单个文件名")
        with zipfile.ZipFile(path) as archive:
            if archive.namelist().count(member_name) != 1:
                raise ValueError(f"ZIP 必须包含唯一的 {member_name}")
            with archive.open(member_name) as stream:
                payload = json.load(stream)
        if not isinstance(payload, dict):
            raise ValueError("JSON 根节点必须是对象")
        return payload

    @staticmethod
    def _read_dataset_payload(payload) -> StandardizationDatasetDTO:
        """还原英文行记录；不猜测日期类型，也不伪造原 DataFrame 的索引和 dtype。"""
        names = {item.name for item in fields(StandardizationDatasetDTO)}
        if not isinstance(payload, dict) or set(payload) != names:
            raise ValueError("dataset 必须包含完整的六张数据表")
        for name, rows in payload.items():
            if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
                raise ValueError(f"dataset.{name} 必须是对象数组")
        return StandardizationDatasetDTO.from_mapping(payload)

    @classmethod
    def read_zip(
        cls, path: str | os.PathLike[str], *, member_name: str = "standardization_result.json",
    ) -> StandardizationResult:
        """读取 write_zip 的完整结果；恢复状态枚举、引用元组及六张表的 DTO 包装。"""
        payload = cls._read_archive(path, member_name)
        payload["dataset"] = cls._read_dataset_payload(payload.get("dataset"))
        # JSON 没有元组类型，恢复结果模型声明的 artifact_refs 类型。
        refs = payload.get("artifact_refs", [])
        if not isinstance(refs, list) or any(not isinstance(ref, str) for ref in refs):
            raise ValueError("artifact_refs 必须是字符串数组")
        payload["artifact_refs"] = tuple(refs)
        return cls(**payload)

    @classmethod
    def read_dataset(
        cls, path: str | os.PathLike[str], *, member_name: str = "dataset.json",
    ) -> StandardizationDatasetDTO:
        """读取 write_dataset 的 ZIP，只返回 dataset，不构造缺少运行信息的结果对象。"""
        return cls._read_dataset_payload(cls._read_archive(path, member_name))
