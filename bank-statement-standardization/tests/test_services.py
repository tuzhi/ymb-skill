import io
import hashlib
import json
import shutil
import sys
import tempfile
import unittest
from dataclasses import fields
import pandas as pd
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest import mock


SKILL_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = SKILL_ROOT.parent
CORE_PACKAGE = REPO_ROOT / "ymb-standardization-core" / "src"
for path in (SKILL_ROOT, CORE_PACKAGE):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from services import (  # noqa: E402
    AccountBalanceDTO,
    AccountDTO,
    BalanceCheckDTO,
    DailyBalanceDTO,
    FieldDistributionDTO,
    FileResultDTO,
    InputFile,
    LabelDistributionDTO,
    ReviewItemDTO,
    StandardizationDatasetDTO,
    StandardizationRequest,
    StatementService,
    TagSummaryDTO,
    TransactionDTO,
    YamlRuleService,
)
from services.models import StandardizationResult  # noqa: E402
from services.result_mapper import build_standardization_result  # noqa: E402
from services.statement_service import (  # noqa: E402
    NoProcessableInputError,
    ServiceExecutionOptions,
)
from runtime.models import PipelineExecutionResult  # noqa: E402
from ymb_standardization_core.readers.routing.rule_loader import RoutingRulesSnapshot
from scripts import orchestrator as orchestrator_cli  # noqa: E402


class StatementServiceTests(unittest.TestCase):
    def test_sdk_input_is_copied_once_and_remains_independent(self):
        from runtime.models.execution_options import PipelineOptions
        with tempfile.TemporaryDirectory() as tmp:
            service = StatementService(Path(tmp) / "workspace")
            source = service.input_root / "流水.pdf"
            source.write_bytes(b"original")
            secret = service.input_root / "token_vault_manifest.json"
            secret.write_text("{}")
            request = StandardizationRequest(
                client_name="客户甲", files=(InputFile(source.name, str(source)), InputFile(secret.name, str(secret))),
            )
            with mock.patch.object(shutil, "copy2", wraps=shutil.copy2) as copy:
                pipeline = service._create_pipeline(request)
            self.assertEqual(copy.call_count, 1)
            self.assertIsInstance(pipeline.args, PipelineOptions)
            target = Path(pipeline.input_dir) / source.name
            self.assertFalse((Path(pipeline.input_dir) / secret.name).exists())
            self.assertEqual(target.read_bytes(), b"original")
            target.write_bytes(b"changed")
            self.assertEqual(source.read_bytes(), b"original")
            self.assertFalse(list(service.run_root.glob("statement-input-*")))

    def test_workspace_initialization_creates_fixed_directories(self):
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp) / "task-1"

            service = StatementService(workspace)

            self.assertEqual(service.workspace_path, workspace.resolve())
            self.assertEqual(service.run_root, workspace.resolve() / "runs")
            for name in ("input", "runs", "bi_output"):
                self.assertTrue((workspace / name).is_dir())

    def test_folder_transfers_prepared_snapshot_without_recopies(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "customer"
            source.mkdir()
            (source / "流水.pdf").write_bytes(b"original")
            service = StatementService(root / "workspace")
            with mock.patch.object(shutil, "copy2", wraps=shutil.copy2) as copy, mock.patch.object(
                service, "_execute_pipeline", side_effect=lambda pipeline, rules: pipeline,
            ):
                pipeline = service.execute_folder(source, "客户甲", mock.Mock(spec=RoutingRulesSnapshot, version="test"))
            self.assertEqual(copy.call_count, 1)
            self.assertEqual((Path(pipeline.input_dir) / "流水.pdf").read_bytes(), b"original")
            self.assertTrue((source / "流水.pdf").is_file())
            self.assertFalse(list(service.input_root.glob(".folder-*")))

    def test_workspace_path_must_be_absolute(self):
        with self.assertRaisesRegex(ValueError, "绝对路径"):
            StatementService("relative/task")

    def test_first_run_rejects_input_outside_workspace_input(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "outside.xlsx"
            source.write_bytes(b"excel")
            service = StatementService(root / "task-1")

            with self.assertRaisesRegex(ValueError, "Workspace input"):
                service._create_pipeline(StandardizationRequest(
                    client_name="客户甲",
                    files=(InputFile(source.name, str(source)),),
                ))

    def test_result_mapper_builds_public_summary_without_service_state(self):
        transactions = pd.DataFrame([{
            "分析收入金额": 120.0,
            "分析支出金额": 20.0,
        }])
        execution = PipelineExecutionResult(
            exit_code=0,
            run_id="run-mapped",
            client_name="客户甲",
            parent_run_id="",
            status="DONE",
            file_results={"files": {}},
            stages={"stage_3_tag": {"name": "打标", "status": "DONE"}},
            qc={"status": "PASS", "customer": {}},
            run_result={
                "next_action": "DELIVER",
                "action": {"handler": "test", "operation": "deliver"},
            },
            integration_report={
                "客户整合概览": {"整合交易数": 1, "整体质量评分": 98},
                "最终判断": {"是否可进入标签分析": True},
            },
            balance_report={
                "组合虚拟账户": {"期初合计余额": 100.0},
                "组合连续性校验": {"异常日数": 0, "结论": "通过"},
            },
            tag_report={
                "标签梳理概览": {
                    "规则命中数量": 1,
                    "兜底其他类数量": 0,
                    "命中字段分布": {"银行备注": 1},
                    "交易关系汇总": {"银行冲正": {"配对组数": 0}},
                },
                "一级标签分布": {"经营类": 1},
            },
            dataset={"transactions": transactions},
        )

        result = build_standardization_result(execution, "rules-v1")

        self.assertEqual(result.summary["net_amount"], 100.0)
        self.assertEqual(result.business_summary["integration"]["quality_score"], 98)
        tagging = result.business_summary["tagging"]
        self.assertEqual(
            tagging["level_1_distribution"],
            (LabelDistributionDTO(label="经营类", transaction_count=1),),
        )
        self.assertEqual(
            tagging["matched_field_distribution"],
            (FieldDistributionDTO(field="银行备注", transaction_count=1),),
        )
        summary = result.to_summary_dict()
        self.assertEqual(
            summary["business_summary"]["tagging"]["level_1_distribution"],
            [{"label": "经营类", "transaction_count": 1}],
        )
        self.assertEqual(result.stages["stage_3"]["status"], "DONE")
        self.assertEqual(result.action["operation"], "deliver")

    def test_execute_folder_preserves_relative_names_and_passwords(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "客户甲"
            nested = source / "nested"
            nested.mkdir(parents=True)
            statement = nested / "流水.pdf"
            statement.write_bytes(b"%PDF")
            hints = source / "_file_hints.yaml"
            hints.write_text(
                'file_info:\n  "nested/流水.pdf":\n    open_password: "secret"\n',
                encoding="utf-8",
            )

            service = StatementService(root / "workspace")
            sentinel = object()

            def execute(request, rules, *, execution_options=None, prepared_input=None):
                self.assertEqual(request.files[0].file_name, "nested/流水.pdf")
                self.assertEqual(request.files[0].open_password, "secret")
                self.assertTrue(Path(request.files[0].file_path).is_file())
                return sentinel

            with mock.patch.object(
                service,
                "_create_pipeline",
                side_effect=execute,
            ), mock.patch.object(service, "_execute_pipeline", return_value=sentinel):
                result = service.execute_folder(source, "客户甲", mock.Mock(spec=RoutingRulesSnapshot))

            self.assertIs(result, sentinel)
            self.assertTrue(hints.is_file())

    def test_execute_folder_raises_specific_error_for_empty_first_run(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "空客户目录"
            source.mkdir()
            service = StatementService(root / "workspace")

            with self.assertRaisesRegex(
                NoProcessableInputError,
                "无可处理的银行流水文件",
            ):
                service.execute_folder(source, "空客户目录", object())

    def test_standardization_result_streams_dataframe_directly_to_zip(self):
        transactions = pd.DataFrame([{
            "交易唯一编号": "TX-1",
            "收入金额": 1.0,
            "支出金额": float("nan"),
        }])
        result = StandardizationResult(
            run_id="run-1",
            status="DONE",
            next_action="DELIVER",
            message="完成",
            client={"client_name": "客户甲"},
            rule_snapshot={"version": "sha256-demo"},
            summary={},
            file_results=[],
            stages={},
            qc_client={},
            business_summary={},
            dataset={"transactions": transactions},
            deliverable={},
        )

        self.assertIs(result.dataset["transactions"], transactions)
        self.assertIs(result.dataset.get("transactions"), transactions)
        self.assertIsInstance(result.dataset, StandardizationDatasetDTO)
        self.assertIsInstance(next(iter(result.dataset.transactions)), TransactionDTO)
        self.assertNotIn("dataset", result.to_summary_dict())
        self.assertFalse(hasattr(result, "to_dict"))
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "result.zip"
            self.assertEqual(Path(result.write_zip(output)), output.resolve())
            with zipfile.ZipFile(output) as archive:
                payload = json.loads(
                    archive.read("standardization_result.json").decode("utf-8")
                )
        self.assertEqual(
            payload["dataset"]["transactions"][0]["transaction_id"],
            "TX-1",
        )
        self.assertIsNone(payload["dataset"]["transactions"][0]["expense_amount"])
        self.assertNotIn("交易唯一编号", payload["dataset"]["transactions"][0])
        self.assertFalse(self._contains_chinese_mapping_key(payload["dataset"]))

    @staticmethod
    def _contains_chinese_mapping_key(value):
        if isinstance(value, dict):
            return any(
                any("\u4e00" <= char <= "\u9fff" for char in str(key))
                or StatementServiceTests._contains_chinese_mapping_key(item)
                for key, item in value.items()
            )
        if isinstance(value, list):
            return any(
                StatementServiceTests._contains_chinese_mapping_key(item)
                for item in value
            )
        return False

    def test_standardization_dataset_defines_all_public_row_dtos(self):
        frames = {
            "transactions": pd.DataFrame([{"交易唯一编号": "TX-1"}]),
            "daily_balances": pd.DataFrame([{
                "日期": "2026-08-27",
                "62220001": 100.0,
                "合计余额": 100.0,
            }]),
            "accounts": pd.DataFrame([{"本方账户": "62220001"}]),
            "balance_checks": pd.DataFrame([{"账户": "62220001"}]),
            "tag_summaries": pd.DataFrame([{"一级标签": "经营类"}]),
            "review_items": pd.DataFrame([{"事项类型": "QC-SOFT"}]),
        }

        dataset = StandardizationDatasetDTO.from_mapping(frames)

        self.assertIs(dataset["transactions"], frames["transactions"])
        self.assertIsInstance(next(iter(dataset.transactions)), TransactionDTO)
        daily = next(iter(dataset.daily_balances))
        self.assertIsInstance(daily, DailyBalanceDTO)
        self.assertEqual(
            daily.accounts,
            (AccountBalanceDTO(account="62220001", balance=100.0),),
        )
        self.assertIsInstance(next(iter(dataset.accounts)), AccountDTO)
        self.assertIsInstance(next(iter(dataset.balance_checks)), BalanceCheckDTO)
        self.assertIsInstance(next(iter(dataset.tag_summaries)), TagSummaryDTO)
        self.assertIsInstance(next(iter(dataset.review_items)), ReviewItemDTO)

    def test_standardization_result_example_matches_dataset_dtos(self):
        payload = json.loads(
            (
                SKILL_ROOT
                / "services"
                / "examples"
                / "standardization_result.example.json"
            ).read_text(encoding="utf-8")
        )
        row_types = {
            "transactions": TransactionDTO,
            "daily_balances": DailyBalanceDTO,
            "accounts": AccountDTO,
            "balance_checks": BalanceCheckDTO,
            "tag_summaries": TagSummaryDTO,
            "review_items": ReviewItemDTO,
        }

        self.assertEqual(set(payload["dataset"]), set(row_types))
        for table_name, row_type in row_types.items():
            expected_keys = {item.name for item in fields(row_type)}
            for row in payload["dataset"][table_name]:
                self.assertEqual(set(row), expected_keys)
        tagging = payload["business_summary"]["tagging"]
        self.assertTrue(all(
            set(row) == {"field", "transaction_count"}
            for row in tagging["matched_field_distribution"]
        ))
        self.assertTrue(all(
            set(row) == {"label", "transaction_count"}
            for row in tagging["level_1_distribution"]
        ))
        self.assertFalse(self._contains_chinese_mapping_key(payload["dataset"]))

    def test_result_and_dataset_zip_round_trip(self):
        payload = json.loads((SKILL_ROOT / "services/examples/standardization_result.example.json").read_text())
        result = StandardizationResult(**payload, artifact_refs=("artifacts/demo.xlsx",))
        with tempfile.TemporaryDirectory() as tmp:
            full, again, data = (Path(tmp) / name for name in ("full.zip", "again.zip", "data.zip"))
            result.write_zip(full, member_name="custom.json")
            restored = StandardizationResult.read_zip(full, member_name="custom.json")
            self.assertEqual(restored.to_summary_dict(), result.to_summary_dict())
            self.assertEqual(restored.artifact_refs, result.artifact_refs)
            self.assertTrue(all(isinstance(item, FileResultDTO) for item in restored.file_results))
            self.assertEqual(restored.to_summary_dict()["file_results"], payload["file_results"])
            self.assertIs(type(restored.status), type(result.status))
            restored.write_zip(again)
            with zipfile.ZipFile(full) as a, zipfile.ZipFile(again) as b:
                self.assertEqual(json.loads(a.read("custom.json")), json.loads(b.read("standardization_result.json")))
            restored.write_dataset(data)
            dataset = StandardizationResult.read_dataset(data)
            self.assertIsInstance(dataset, StandardizationDatasetDTO)
            for name in dataset:
                self.assertEqual(list(dataset.table(name)), list(result.dataset.table(name)))
            self.assertIsInstance(next(iter(dataset.daily_balances)).accounts[0], AccountBalanceDTO)
            with zipfile.ZipFile(data) as archive:
                self.assertEqual(json.loads(archive.read("dataset.json")), payload["dataset"])

    def test_legacy_file_results_restore_typed_defaults(self):
        payload = json.loads((SKILL_ROOT / "services/examples/standardization_result.example.json").read_text())
        for item in payload["file_results"]:
            for name in ("message", "reason_code", "owner_name", "owner_account"):
                item.pop(name, None)
        payload["file_results"][0]["owner_account"] = "0012****3456"
        payload["file_results"][0]["future_field"] = "ignored"
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "legacy.zip"
            with zipfile.ZipFile(path, "w") as archive:
                archive.writestr("standardization_result.json", json.dumps(payload))
            result = StandardizationResult.read_zip(path)
            item = result.file_results[0]
            self.assertIsInstance(item, FileResultDTO)
            self.assertEqual(item.message, "")
            self.assertEqual(item.reason_code, "")
            self.assertIsNone(item.owner_name)
            self.assertEqual(item.owner_account, "0012****3456")
            self.assertEqual(item.qc_file, payload["file_results"][0]["qc_file"])
            self.assertEqual(set(result.to_summary_dict()["file_results"][0]), {f.name for f in fields(FileResultDTO)})
        for invalid in (None, {}, [None], ["file"]):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                StandardizationResult(**{**payload, "file_results": invalid})

    def test_dataframe_and_empty_dataset_zip_round_trip(self):
        from dataclasses import replace
        from datetime import datetime
        from decimal import Decimal

        payload = json.loads((SKILL_ROOT / "services/examples/standardization_result.example.json").read_text())
        frame = pd.DataFrame([{
            "交易唯一编号": "TX-test", "交易时间": datetime(2026, 9, 7, 12),
            "收入金额": Decimal("12.50"), "支出金额": float("nan"), "本方账户": "00123",
        }])
        result = StandardizationResult(**{**payload, "dataset": {"transactions": frame}})
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "dataset.zip"
            result.write_dataset(path, member_name="rows.json")
            dataset = StandardizationResult.read_dataset(path, member_name="rows.json")
            row = next(iter(dataset.transactions))
            self.assertEqual(row.transaction_time, "2026-09-07T12:00:00")
            self.assertEqual(row.income_amount, 12.5)
            self.assertIsNone(row.expense_amount)
            self.assertEqual(row.owner_account, "00123")
            self.assertIs(result.dataset["transactions"], frame)
            replace(result, dataset={}).write_dataset(path)
            self.assertFalse(StandardizationResult.read_dataset(path))

    def test_zip_read_rejects_wrong_member_and_dataset_shape(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "invalid.zip"
            for value in ([], {}, {"transactions": "not rows"}):
                with zipfile.ZipFile(path, "w") as archive:
                    archive.writestr("dataset.json", json.dumps(value))
                with self.assertRaises(ValueError):
                    StandardizationResult.read_dataset(path)
            with self.assertRaises(ValueError):
                StandardizationResult.read_zip(path)
            with self.assertRaises(ValueError):
                StandardizationResult.read_dataset(path, member_name="../dataset.json")

    def test_execute_standardization_uses_supplied_rule_snapshot_and_returns_dto(self):
        production = (
            CORE_PACKAGE
            / "ymb_standardization_core"
            / "config"
            / "routing"
            / "routing_rules.yaml"
        )
        with tempfile.TemporaryDirectory() as tmp:
            input_dir = Path(tmp) / "input"
            input_dir.mkdir()
            source = input_dir / "流水.xlsx"
            source.write_bytes(b"excel")
            rules = YamlRuleService.deserialize(production.read_text(encoding="utf-8"))
            service = StatementService(tmp)
            execution = PipelineExecutionResult(
                exit_code=0,
                run_id="run-1",
                client_name="客户甲",
                parent_run_id="",
                status="DONE",
                file_results={
                    "files": {
                        "md5:test": {
                            "name": "流水.xlsx",
                            "relative_path": "流水.xlsx",
                            "status": "DONE",
                            "record_count": 42,
                            "owner_name": "测试企业",
                            "owner_account": "0012345678",
                        },
                    },
                },
                stages={"stage_1_standardize": {"status": "DONE"}},
                qc={"status": "PASS"},
                run_result={"next_action": "DELIVER"},
            )
            pipeline = mock.Mock()
            pipeline.execute.return_value = execution
            with mock.patch.object(
                service,
                "_create_pipeline",
                return_value=pipeline,
            ) as create:
                result = service.execute_standardization(
                    StandardizationRequest(
                        client_name="客户甲",
                        files=(InputFile("流水.xlsx", str(source)),),
                    ),
                    rules,
                )

            self.assertEqual(result.status, "DONE")
            self.assertEqual(result.rule_snapshot["version"], rules.version)
            self.assertEqual(result.stages["stage_1"]["status"], "DONE")
            self.assertEqual(result.file_results[0].file_id, "md5:test")
            self.assertEqual(result.file_results[0].record_count, 42)
            self.assertEqual(result.file_results[0].owner_name, "测试企业")
            self.assertEqual(result.file_results[0].owner_account, "0012345678")
            self.assertEqual(result.qc_client["status"], "PASS")
            self.assertEqual(result.next_action, "DELIVER")
            self.assertFalse(result.dataset)
            self.assertIs(create.call_args.args[1], rules)
            pipeline.execute.assert_called_once_with()

    def test_execution_options_preserve_preallocated_run_id(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "input" / "流水.xlsx"
            source.parent.mkdir()
            source.write_bytes(b"excel")
            run_id = "20260804T155026+0800-3ab67cad"

            runner = StatementService(root)._create_pipeline(
                StandardizationRequest(
                    client_name="客户甲",
                    files=(InputFile("流水.xlsx", str(source)),),
                ),
                execution_options=ServiceExecutionOptions(run_id=run_id),
            )

            self.assertEqual(runner.run_id, run_id)

    @staticmethod
    def _finish_run(run_root, run_id):
        result_path = Path(run_root) / run_id / "pipeline_result.json"
        pipeline_result = json.loads(result_path.read_text(encoding="utf-8"))
        for spec in pipeline_result["stages"].values():
            if isinstance(spec, dict):
                spec["status"] = "DONE"
        pipeline_result["status"] = "DONE"
        pipeline_result["next_action"] = "DELIVER"
        result_path.write_text(
            json.dumps(pipeline_result, ensure_ascii=False),
            encoding="utf-8",
        )

    def test_create_pipeline_snapshots_input_without_async_service_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "input" / "source.xlsx"
            source.parent.mkdir()
            source.write_bytes(b"excel")
            service = StatementService(tmp)

            runner = service._create_pipeline(
                StandardizationRequest(
                    client_name="客户甲",
                    files=(InputFile("流水.xlsx", str(source)),),
                )
            )

            self.assertEqual(
                [path.name for path in Path(runner.input_dir).iterdir()],
                ["流水.xlsx"],
            )
            pipeline_result = json.loads(
                (Path(tmp) / "runs" / runner.run_id / "pipeline_result.json").read_text(encoding="utf-8")
            )
            self.assertTrue(pipeline_result["rules_version"].startswith("sha256-"))

    def test_incremental_run_inherits_parent_and_applies_remove_and_add(self):
        with tempfile.TemporaryDirectory() as tmp:
            input_dir = Path(tmp) / "input"
            input_dir.mkdir()
            old_source = input_dir / "source-old.xlsx"
            old_source.write_bytes(b"old")
            new_source = input_dir / "source-new.xlsx"
            new_source.write_bytes(b"new")
            service = StatementService(tmp)
            parent = service._create_pipeline(
                StandardizationRequest(
                    client_name="客户甲",
                    files=(InputFile("旧.xlsx", str(old_source)),),
                )
            )
            old_id = "md5:" + hashlib.md5(old_source.read_bytes()).hexdigest()
            self._finish_run(Path(tmp) / "runs", parent.run_id)

            child = service._create_pipeline(
                StandardizationRequest(
                    client_name=None,
                    files=(InputFile("新.xlsx", str(new_source)),),
                    parent_run_id=parent.run_id,
                    remove_file_ids=(old_id,),
                )
            )

            self.assertEqual(child.pipeline_state["parent_run_id"], parent.run_id)
            self.assertEqual(child.args.client, "客户甲")
            self.assertEqual(
                [path.name for path in Path(child.input_dir).iterdir()],
                ["新.xlsx"],
            )

    def test_input_file_password_is_available_on_first_run(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "input" / "加密流水.pdf"
            source.parent.mkdir()
            source.write_bytes(b"%PDF-1.4\n")
            request = StandardizationRequest(
                client_name="客户甲",
                files=(InputFile(
                    source.name,
                    str(source),
                    open_password="secret",
                ),),
            )

            runner = StatementService(root)._create_pipeline(request)

            self.assertEqual(runner.file_passwords, {source.name: "secret"})
            self.assertNotIn("secret", repr(request))
            self.assertNotIn("secret", repr(request.files[0]))

    def test_password_child_run_keeps_secret_in_memory_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            parent = root / "runs" / "parent-run"
            input_dir = parent / "input"
            input_dir.mkdir(parents=True)
            (input_dir / "加密流水.pdf").write_bytes(b"%PDF-1.4\n")
            (parent / "pipeline_result.json").write_text(json.dumps({
                "schema_version": 1,
                "run_id": "parent-run",
                "client_name": "客户甲",
                "status": "ERROR",
                "next_action": "REQUEST_USER",
                "reason_code": "INPUT_PASSWORD_REQUIRED",
                "attempts": {"password": 0, "ai_repair": 0},
                "stages": {"stage_1_standardize": {"status": "ERROR"}},
                "file_results": {"files": {}},
                "qc": {"status": "RUNNING", "files": {}, "customer": {}},
            }, ensure_ascii=False), encoding="utf-8")
            service = StatementService(root)

            request = StandardizationRequest(
                client_name=None,
                files=(InputFile(
                    "加密流水.pdf",
                    str(input_dir / "加密流水.pdf"),
                    open_password="secret",
                ),),
                parent_run_id="parent-run",
            )
            child = service._create_pipeline(request)

            child_dir = root / "runs" / child.run_id
            pipeline_result = json.loads(
                (child_dir / "pipeline_result.json").read_text(encoding="utf-8")
            )
            self.assertEqual(child.file_passwords, {"加密流水.pdf": "secret"})
            self.assertEqual(child.args.file_passwords, {})
            self.assertEqual(
                child.input_password(child_dir / "input" / "加密流水.pdf"),
                "secret",
            )
            self.assertFalse((child_dir / "input" / "_file_hints.yaml").exists())
            self.assertEqual(pipeline_result["attempts"]["password"], 1)
            self.assertEqual(pipeline_result["attempts"]["ai_repair"], 0)
            self.assertEqual(pipeline_result["rerun_reason"], "password_retry")
            self.assertNotIn(
                "secret",
                (child_dir / "pipeline_result.json").read_text(encoding="utf-8"),
            )
            self.assertNotIn("secret", repr(request))
            for path in child_dir.rglob("*"):
                if path.is_file() and path.suffix in {".json", ".jsonl", ".txt", ".yaml"}:
                    self.assertNotIn(
                        "secret",
                        path.read_text(encoding="utf-8", errors="replace"),
                    )

    def test_password_retry_cli_reads_secret_from_stdin_not_argv(self):
        with tempfile.TemporaryDirectory() as tmp:
            parent = Path(tmp) / "runs" / "parent-run"
            parent.mkdir(parents=True)
            service = mock.Mock()
            service.retry_password.return_value = {
                "contract_version": 1,
                "run_id": "child-run",
                "status": "DONE",
                "next_action": "DELIVER",
            }
            argv = [
                "orchestrator.py",
                "retry-password",
                "--run-dir",
                str(parent),
                "--file",
                "加密流水.pdf",
                "--password-stdin",
            ]
            output = io.StringIO()
            with (
                mock.patch.object(orchestrator_cli, "StatementService", return_value=service),
                mock.patch.object(orchestrator_cli, "_routing_rules", return_value=mock.sentinel.rules),
                mock.patch.object(sys, "argv", argv),
                mock.patch.object(sys, "stdin", io.StringIO("secret\n")),
                mock.patch.object(sys, "stdout", output),
            ):
                self.assertEqual(orchestrator_cli.main(), 0)

            self.assertNotIn("secret", argv)
            self.assertEqual(json.loads(output.getvalue())["next_action"], "DELIVER")
            kwargs = service.retry_password.call_args.kwargs
            self.assertEqual(kwargs["file_name"], "加密流水.pdf")
            self.assertEqual(kwargs["password"], "secret")
            self.assertIs(kwargs["rules"], mock.sentinel.rules)

    def test_orchestrator_resume_delegates_to_statement_service(self):
        with tempfile.TemporaryDirectory() as tmp:
            run = Path(tmp) / "runs" / "parent-run"
            run.mkdir(parents=True)
            service = mock.Mock()
            service.resume_repair.return_value = {
                "contract_version": 1,
                "run_id": "parent-run",
                "status": "ERROR",
                "next_action": "REQUEST_USER",
                "message": "需要补充信息",
            }
            argv = [
                "orchestrator.py",
                "resume",
                "--run-dir",
                str(run),
                "--request-id",
                "request-1",
                "--session-id",
                "repair-session",
                "--result",
                str(Path(tmp) / "result.json"),
            ]
            (Path(tmp) / "result.json").write_text("{}", encoding="utf-8")
            output = io.StringIO()
            with (
                mock.patch.object(orchestrator_cli, "StatementService", return_value=service),
                mock.patch.object(orchestrator_cli, "_routing_rules", return_value=mock.sentinel.rules),
                mock.patch.object(sys, "argv", argv),
                mock.patch.object(sys, "stdout", output),
            ):
                self.assertEqual(orchestrator_cli.main(), 0)

            service.resume_repair.assert_called_once()
            result = json.loads(output.getvalue())
            self.assertEqual(result["status"], "ERROR")
            self.assertEqual(result["next_action"], "REQUEST_USER")

    def test_orchestrator_resume_rejects_prewrite_inside_run(self):
        with tempfile.TemporaryDirectory() as tmp:
            run = Path(tmp) / "runs" / "parent-run"
            run.mkdir(parents=True)
            result_path = run / "repair" / "attempt-01" / "repair_result.json"
            result_path.parent.mkdir(parents=True)
            result_path.write_text("{}", encoding="utf-8")
            service = mock.Mock()
            argv = [
                "orchestrator.py",
                "resume",
                "--run-dir",
                str(run),
                "--request-id",
                "request-1",
                "--session-id",
                "repair-session",
                "--result",
                str(result_path),
            ]
            with (
                mock.patch.object(orchestrator_cli, "StatementService", return_value=service),
                mock.patch.object(sys, "argv", argv),
                self.assertRaisesRegex(ValueError, "Run 目录外"),
            ):
                orchestrator_cli.main()
            service.resume_repair.assert_not_called()

    def test_orchestrator_resume_returns_child_run_result(self):
        with tempfile.TemporaryDirectory() as tmp:
            run = Path(tmp) / "runs" / "parent-run"
            run.mkdir(parents=True)
            service = mock.Mock()
            service.resume_repair.return_value = {
                "contract_version": 1,
                "run_id": "child-run",
                "status": "DONE",
                "next_action": "DELIVER",
            }
            result_file = Path(tmp) / "result.json"
            result_file.write_text("{}", encoding="utf-8")
            argv = [
                "orchestrator.py", "resume", "--run-dir", str(run),
                "--request-id", "request-1", "--session-id", "repair-session",
                "--result", str(result_file),
            ]
            output = io.StringIO()
            with (
                mock.patch.object(orchestrator_cli, "StatementService", return_value=service),
                mock.patch.object(orchestrator_cli, "_routing_rules", return_value=mock.sentinel.rules),
                mock.patch.object(sys, "argv", argv),
                mock.patch.object(sys, "stdout", output),
            ):
                self.assertEqual(orchestrator_cli.main(), 0)

            result = json.loads(output.getvalue())
            self.assertEqual(result["next_action"], "DELIVER")
            service.resume_repair.assert_called_once()

    def test_repair_result_snapshot_creates_isolated_child_run(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            parent = root / "runs" / "parent-run"
            (parent / "input").mkdir(parents=True)
            source = parent / "input" / "流水.csv"
            source.write_text("raw", encoding="utf-8")
            file_id = "md5:" + hashlib.md5(source.read_bytes()).hexdigest()
            (parent / "pipeline_result.json").write_text(json.dumps({
                "schema_version": 1,
                "run_id": "parent-run",
                "client_name": "客户甲",
                "status": "ERROR",
                "next_action": "NEED_REPAIR",
                "reason_code": "READER_FAILED",
                "attempts": {"password": 0, "ai_repair": 0},
                "stages": {"stage_1_standardize": {"status": "ERROR"}},
                "file_results": {"files": {}},
                "qc": {"status": "RUNNING", "files": {}, "customer": {}},
            }, ensure_ascii=False), encoding="utf-8")
            attempt = parent / "repair" / "attempt-01"
            repaired = attempt / "standardized" / "流水__standardized.csv"
            repaired.parent.mkdir(parents=True)
            repaired.write_text(
                "交易唯一编号,交易时间,本方账户,收入金额,支出金额,交易金额,账户余额,来源文件名,来源行号\n"
                "TX-1,2026-01-01,62170001,1,,1,10,流水.csv,1\n",
                encoding="utf-8",
            )
            repaired_sha256 = hashlib.sha256(repaired.read_bytes()).hexdigest()
            snapshot = attempt / "repair_result.json"
            snapshot.write_text(json.dumps({
                "contract_version": 1,
                "run_id": "parent-run",
                "status": "DONE",
                "next_action": "RESUME",
                "reason_code": "",
                "artifact_refs": [],
                "context_ref": "",
                "message": "",
                "result": {
                    "type": "REPAIR_RESULT",
                    "attempt": 1,
                    "stage_id": "stage_1_standardize",
                    "role": "repair",
                    "outputs": [{
                        "file_id": file_id,
                        "source_md5": file_id,
                        "standardized_csv": "standardized/流水__standardized.csv",
                        "row_count": 1,
                        "sha256": repaired_sha256,
                    }],
                },
            }), encoding="utf-8")
            service = StatementService(root)
            child = service._create_pipeline(
                StandardizationRequest(
                    client_name=None,
                    files=(),
                    parent_run_id="parent-run",
                ),
                repair_result_snapshot=snapshot,
                repair_result_sha256=hashlib.sha256(snapshot.read_bytes()).hexdigest(),
            )

            child_result = json.loads(
                (root / "runs" / child.run_id / "pipeline_result.json").read_text(encoding="utf-8")
            )
            parent_result = json.loads((parent / "pipeline_result.json").read_text(encoding="utf-8"))
            self.assertEqual(child_result["parent_run_id"], "parent-run")
            self.assertEqual(child_result["attempts"]["ai_repair"], 1)
            self.assertEqual(child_result["repair_snapshot"]["scope"], "run_only")
            self.assertTrue(
                (root / "runs" / child.run_id / "repair" / "standardized" / repaired.name).is_file()
            )
            self.assertEqual(parent_result["stages"]["stage_1_standardize"]["status"], "ERROR")


class YamlRuleServiceTests(unittest.TestCase):
    def test_yaml_codec_round_trips_original_content(self):
        production = (
            CORE_PACKAGE
            / "ymb_standardization_core"
            / "config"
            / "routing"
            / "routing_rules.yaml"
        )
        content = production.read_text(encoding="utf-8")
        snapshot = YamlRuleService.deserialize(content)
        self.assertEqual(YamlRuleService.serialize(snapshot), content)
        self.assertTrue(snapshot.version.startswith("sha256-"))

if __name__ == "__main__":
    unittest.main()
