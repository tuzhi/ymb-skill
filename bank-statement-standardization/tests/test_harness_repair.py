import hashlib
import csv
import json
import tempfile
import unittest
from pathlib import Path
import sys
from unittest import mock


SKILL_ROOT = Path(__file__).resolve().parents[1]
CORE_PACKAGE = SKILL_ROOT.parent / "ymb-standardization-core" / "src"
for path in (SKILL_ROOT, CORE_PACKAGE):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from harness.repair_handoff import accept_repair_result, prepare_repair_handoff, sha256
from runtime.models.skill_result import NextAction
from services.models import StandardizationResult
from services.statement_service import StatementService


class HarnessRepairTests(unittest.TestCase):
    @staticmethod
    def _prepare(run):
        handoff = prepare_repair_handoff(run)
        return handoff, handoff.request.to_dict()

    def _run(self, root: Path, *, attempt: int = 0) -> Path:
        run = root / f"run-{attempt + 1}"
        source = run / "input" / "流水.pdf"
        source.parent.mkdir(parents=True)
        source.write_bytes(b"%PDF-1.4\n")
        file_id = "md5:" + hashlib.md5(source.read_bytes()).hexdigest()
        run_result = {
            "contract_version": 1,
            "run_id": run.name,
            "status": "ERROR",
            "next_action": "NEED_REPAIR",
            "reason_code": "ROUTE_UNMATCHED",
            "artifact_refs": ["pipeline_result.json"],
            "context_ref": "pipeline_result.json",
        }
        (run / "pipeline_result.json").write_text(json.dumps({
            **run_result,
            "attempts": {"password": 0, "ai_repair": attempt},
            "stages": {"stage_1_standardize": {"status": "ERROR"}},
            "file_results": {"files": {
                file_id: {
                    "name": source.name,
                    "relative_path": source.name,
                    "status": "ERROR",
                    "reason_code": "ROUTE_UNMATCHED",
                    "message": "未唯一命中 YAML",
                }
            }},
            "qc": {"status": "RUNNING", "files": {}, "customer": {}},
        }), encoding="utf-8")
        return run

    @staticmethod
    def _write_repair_csv(path: Path, source_name="流水.pdf") -> tuple[int, str]:
        path.parent.mkdir(parents=True, exist_ok=True)
        columns = [
            "交易唯一编号", "交易时间", "本方账户", "收入金额", "支出金额",
            "交易金额", "账户余额", "来源文件名", "来源行号",
        ]
        with path.open("w", encoding="utf-8-sig", newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=columns)
            writer.writeheader()
            writer.writerow({
                "交易唯一编号": "TX-1",
                "交易时间": "2026-01-01",
                "本方账户": "62170001",
                "收入金额": "1",
                "支出金额": "",
                "交易金额": "1",
                "账户余额": "10",
                "来源文件名": source_name,
                "来源行号": "1",
            })
        return 1, hashlib.sha256(path.read_bytes()).hexdigest()

    @classmethod
    def _payload(cls, request, status="REPAIRED", message=""):
        outputs = []
        if status == "REPAIRED":
            failed = request["failed_files"][0]
            relative = "standardized/流水__standardized.csv"
            rows, checksum = cls._write_repair_csv(Path(request["repair_dir"]) / relative)
            outputs = [{
                "file_id": failed["file_id"],
                "source_md5": failed["source_md5"],
                "standardized_csv": relative,
                "row_count": rows,
                "sha256": checksum,
            }]
        next_action = {
            "REPAIRED": "RESUME",
            "REQUEST_USER": "REQUEST_USER",
            "MAINTAINER_REQUIRED": "REPORT_ERROR",
        }[status]
        payload = {
            "contract_version": 1,
            "run_id": request["run_id"],
            "status": "DONE" if status == "REPAIRED" else "ERROR",
            "next_action": next_action,
            "reason_code": "",
            "artifact_refs": [],
            "context_ref": "",
            "message": message,
        }
        if status == "REPAIRED":
            payload["result"] = {
                "type": "REPAIR_RESULT",
                "attempt": request["attempt"],
                "stage_id": "stage_1_standardize",
                "role": "repair",
                "outputs": outputs,
            }
        return payload

    def test_request_points_to_stage_results_raw_file_and_repair_prompt(self):
        with tempfile.TemporaryDirectory() as tmp:
            run = self._run(Path(tmp))
            handoff, request = self._prepare(run)

            self.assertEqual(request["input_refs"], ["input/流水.pdf"])
            self.assertTrue(request["role_prompt_ref"].endswith("/roles/repair.md"))
            self.assertNotIn("output_contract_ref", request)
            self.assertEqual(request["repair_dir"], (run / "repair" / "attempt-01").resolve().as_posix())
            self.assertEqual(request["failed_files"][0]["file_id"], request["failed_files"][0]["source_md5"])
            self.assertTrue((run / "repair" / "attempt-01" / "repair_request.json").is_file())
            self.assertNotIn("routing_rules_ref", request)
            self.assertFalse((run / "fallback").exists())
            self.assertFalse((run / "evidence_bundle.json").exists())

    def test_failed_file_must_have_resolvable_relative_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            run = self._run(Path(tmp))
            path = run / "pipeline_result.json"
            data = json.loads(path.read_text(encoding="utf-8"))
            next(iter(data["file_results"]["files"].values())).pop("relative_path")
            path.write_text(json.dumps(data), encoding="utf-8")

            with self.assertRaisesRegex(ValueError, "relative_path"):
                prepare_repair_handoff(run)

    def test_repaired_result_uses_fixed_attempt_directory(self):
        with tempfile.TemporaryDirectory() as tmp:
            run = self._run(Path(tmp))
            handoff, request = self._prepare(run)
            repair_dir = Path(request["repair_dir"])

            outcome = accept_repair_result(
                handoff,
                request_id=request["request_id"],
                session_id="repair-session-1",
                payload=self._payload(request),
                usage={"input_tokens": 100, "output_tokens": 20, "cached_input_tokens": 80},
            )

            self.assertEqual(outcome.next_action, NextAction.RESUME)
            self.assertTrue(handoff.result_path.is_file())
            self.assertTrue(sha256(handoff.result_path))
            receipt = json.loads((repair_dir / "session-receipt.json").read_text(encoding="utf-8"))
            self.assertEqual(receipt["session_id"], "repair-session-1")
            self.assertEqual(receipt["measurement_status"], "available")
            self.assertEqual(receipt["usage"]["cached_input_tokens"], 80)
            usage = json.loads((run / "token_usage.json").read_text(encoding="utf-8"))
            self.assertEqual(usage["measurement_scope"], "repair_sessions_only")
            self.assertEqual(usage["measurement_status"], "available")
            self.assertEqual(usage["ai_session_count"], 1)
            self.assertEqual(usage["input_tokens"], 100)
            self.assertEqual(usage["output_tokens"], 20)
            self.assertEqual(usage["cached_input_tokens"], 80)

    def test_resume_recovers_immutable_request_without_file_results(self):
        with tempfile.TemporaryDirectory() as tmp:
            run = self._run(Path(tmp))
            handoff, request = self._prepare(run)
            path = run / "pipeline_result.json"
            data = json.loads(path.read_text(encoding="utf-8"))
            data.pop("file_results")
            path.write_text(json.dumps(data), encoding="utf-8")

            outcome = accept_repair_result(
                handoff,
                request_id=request["request_id"],
                session_id="repair-session-restored-request",
                payload=self._payload(request),
            )

            self.assertEqual(outcome.next_action, NextAction.RESUME)

    def test_partial_usage_is_not_treated_as_complete(self):
        with tempfile.TemporaryDirectory() as tmp:
            run = self._run(Path(tmp))
            handoff, request = self._prepare(run)

            accept_repair_result(
                handoff,
                request_id=request["request_id"],
                session_id="repair-session-with-partial-usage",
                payload=self._payload(request),
                usage={"input_tokens": 100, "output_tokens": 20},
            )

            usage = json.loads((run / "token_usage.json").read_text(encoding="utf-8"))
            self.assertEqual(usage["measurement_status"], "partial")
            self.assertEqual(usage["input_tokens"], 100)
            self.assertEqual(usage["output_tokens"], 20)
            self.assertIsNone(usage["cached_input_tokens"])

    def test_missing_usage_is_recorded_as_unavailable_not_zero(self):
        with tempfile.TemporaryDirectory() as tmp:
            run = self._run(Path(tmp))
            handoff, request = self._prepare(run)

            accept_repair_result(
                handoff,
                request_id=request["request_id"],
                session_id="repair-session-without-usage",
                payload=self._payload(request),
            )

            receipt = json.loads(
                (Path(request["repair_dir"]) / "session-receipt.json").read_text(encoding="utf-8")
            )
            self.assertEqual(receipt["measurement_status"], "unavailable")
            self.assertTrue(all(value is None for value in receipt["usage"].values()))
            usage = json.loads((run / "token_usage.json").read_text(encoding="utf-8"))
            self.assertEqual(usage["measurement_status"], "unavailable")
            self.assertIsNone(usage["input_tokens"])
            self.assertIsNone(usage["output_tokens"])
            self.assertIsNone(usage["cached_input_tokens"])

    def test_repaired_result_requires_all_failed_csv_outputs(self):
        with tempfile.TemporaryDirectory() as tmp:
            run = self._run(Path(tmp))
            handoff, request = self._prepare(run)
            payload = self._payload(request)
            payload["result"]["outputs"] = []
            with self.assertRaisesRegex(ValueError, "标准化 CSV"):
                accept_repair_result(
                    handoff,
                    request_id=request["request_id"],
                    session_id="repair-session-1",
                    payload=payload,
                )

    def test_request_user_and_maintainer_stop_without_child_run(self):
        with tempfile.TemporaryDirectory() as tmp:
            for status, expected in (
                ("REQUEST_USER", NextAction.REQUEST_USER),
                ("MAINTAINER_REQUIRED", NextAction.REPORT_ERROR),
            ):
                run = self._run(Path(tmp) / status)
                handoff, request = self._prepare(run)
                outcome = accept_repair_result(
                    handoff,
                    request_id=request["request_id"],
                    session_id=f"session-{status}",
                    payload=self._payload(request, status=status, message="需要处理"),
                )
                self.assertEqual(outcome.status, "ERROR")
                self.assertEqual(outcome.next_action, expected)
                self.assertEqual(outcome.message, "需要处理")

    def test_request_id_ignores_absolute_run_path(self):
        with tempfile.TemporaryDirectory() as first_tmp, tempfile.TemporaryDirectory() as second_tmp:
            _, first = self._prepare(self._run(Path(first_tmp)))
            _, second = self._prepare(self._run(Path(second_tmp)))
            self.assertNotEqual(first["run_dir"], second["run_dir"])
            self.assertEqual(first["request_id"], second["request_id"])

    def test_attempt_limit_is_enforced(self):
        with tempfile.TemporaryDirectory() as tmp:
            run = self._run(Path(tmp), attempt=2)
            with self.assertRaisesRegex(RuntimeError, "次数已达上限"):
                prepare_repair_handoff(run)

    def test_protocol_rejects_unknown_fields(self):
        payload = {
            "contract_version": 1,
            "run_id": "run-1",
            "status": "BLOCKED",
            "next_action": "REQUEST_USER",
            "reason_code": "",
            "artifact_refs": [],
            "context_ref": "",
            "message": "",
            "unexpected": True,
        }
        with self.assertRaisesRegex(ValueError, "协议外字段"):
            with tempfile.TemporaryDirectory() as tmp:
                run = self._run(Path(tmp))
                handoff, request = self._prepare(run)
                payload["run_id"] = request["run_id"]
                accept_repair_result(
                    handoff,
                    request_id=request["request_id"],
                    session_id="repair-session-extra-field",
                    payload=payload,
                )

    def test_repair_result_rejects_mismatched_request_identity(self):
        with tempfile.TemporaryDirectory() as tmp:
            run = self._run(Path(tmp))
            handoff, request = self._prepare(run)
            payload = self._payload(request)
            payload["run_id"] = "another-run"

            with self.assertRaisesRegex(ValueError, "契约身份"):
                accept_repair_result(
                    handoff,
                    request_id=request["request_id"],
                    session_id="repair-session-wrong-run",
                    payload=payload,
                )

    def test_repair_result_has_no_unsupported_action(self):
        with tempfile.TemporaryDirectory() as tmp:
            run = self._run(Path(tmp))
            handoff, request = self._prepare(run)

            payload = self._payload(request)
            payload["status"] = "DONE"
            payload["next_action"] = "DELIVER"
            with self.assertRaisesRegex(ValueError, "next_action 无效"):
                accept_repair_result(
                    handoff,
                    request_id=request["request_id"],
                    session_id="repair-session-unsupported",
                    payload=payload,
                )

    def test_statement_service_resume_is_idempotent(self):
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp) / "workspace"
            service = StatementService(workspace)
            run = self._run(service.run_root)
            handoff, request = self._prepare(run)
            child_dir = service.run_root / "child-run"
            child_dir.mkdir()
            child_result = StandardizationResult(
                run_id="child-run",
                status="DONE",
                next_action="DELIVER",
                message="完成",
                client={"client_name": "客户甲"},
                rule_snapshot={"version": "rules-v1"},
                summary={},
                file_results=[],
                stages={},
                qc_client={},
                business_summary={},
                dataset={},
                deliverable={},
            )
            payload = self._payload(request)

            with mock.patch.object(
                service,
                "execute_standardization",
                return_value=child_result,
            ) as execute:
                first = service.resume_repair(
                    run,
                    request_id=request["request_id"],
                    session_id="repair-session-service",
                    payload=payload,
                    rules=mock.sentinel.rules,
                )
                second = service.resume_repair(
                    run,
                    request_id=request["request_id"],
                    session_id="repair-session-service",
                    payload=payload,
                    rules=mock.sentinel.rules,
                )

            self.assertEqual(first["next_action"], "DELIVER")
            self.assertEqual(second["run_id"], first["run_id"])
            execute.assert_called_once()
            self.assertTrue(handoff.launch_path.is_file())


if __name__ == "__main__":
    unittest.main()
