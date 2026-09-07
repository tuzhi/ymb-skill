import importlib.util
import hashlib
import json
import os
import sys
import tempfile
import unittest
import zipfile
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch


SKILL_ROOT = Path(__file__).resolve().parents[1]
ORCHESTRATOR_SCRIPT = SKILL_ROOT / "scripts" / "orchestrator.py"
if str(SKILL_ROOT) not in sys.path:
    sys.path.insert(0, str(SKILL_ROOT))

from runtime import execution_plan  # noqa: E402
from runtime.models import PipelineExecutionResult  # noqa: E402
from runtime.runner import protocol_exit_status, resolve_run_root  # noqa: E402
from services.models import StandardizationResult  # noqa: E402


class ExecutionPlanTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        spec = importlib.util.spec_from_file_location(
            "execution_plan_orchestrator",
            ORCHESTRATOR_SCRIPT,
        )
        cls.orchestrator = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.orchestrator)

    def test_planned_run_is_claimed_only_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            run_root = Path(tmp) / "runs"
            run_id = "20260804T155026+0800-3ab67cad"

            first_dir, first_claimed = execution_plan.claim_planned_run(
                str(run_root), run_id
            )
            second_dir, second_claimed = execution_plan.claim_planned_run(
                str(run_root), run_id
            )

            self.assertTrue(first_claimed)
            self.assertFalse(second_claimed)
            self.assertEqual(first_dir, second_dir)

    def test_default_run_root_uses_working_directory(self):
        with tempfile.TemporaryDirectory() as tmp:
            expected = Path(os.path.abspath(os.path.join(tmp, "runs")))

            actual = Path(resolve_run_root(None, cwd=tmp))

            self.assertEqual(actual, expected)
            self.assertNotEqual(actual.parent, SKILL_ROOT)

    def test_source_checkout_runs_are_outside_repository(self):
        from unittest.mock import patch
        repo = SKILL_ROOT.parent
        with patch.dict(os.environ, {}, clear=True):
            for directory in (repo, SKILL_ROOT, SKILL_ROOT / "scripts"):
                self.assertEqual(
                    Path(resolve_run_root(None, cwd=str(directory))),
                    repo.parent / (repo.name + "-data") / "runs",
                )
        with tempfile.TemporaryDirectory() as tmp, patch.dict(
            os.environ, {"YMB_STANDARDIZATION_DATA_ROOT": tmp}
        ):
            self.assertEqual(Path(resolve_run_root(None, cwd=str(repo))), Path(tmp) / "runs")
            explicit = str(Path(tmp) / "explicit")
            self.assertEqual(resolve_run_root(explicit, cwd=str(repo)), explicit)

    def test_same_input_reuses_active_execution_plan(self):
        with tempfile.TemporaryDirectory() as tmp:
            input_path = Path(tmp) / "input"
            input_path.mkdir()
            run_root = Path(tmp) / "runs"

            first = execution_plan.load_or_create_execution_plan(
                str(input_path), str(run_root)
            )
            second = execution_plan.load_or_create_execution_plan(
                str(input_path), str(run_root)
            )

            self.assertEqual(first, second)
            self.assertFalse((run_root / first[0]).exists())

    def test_duplicate_execution_attaches_to_existing_result(self):
        with tempfile.TemporaryDirectory() as tmp:
            run_root = Path(tmp) / "runs"
            run_id = "20260804T155026+0800-3ab67cad"
            run_dir, _ = execution_plan.claim_planned_run(str(run_root), run_id)
            expected = {
                "run_id": run_id,
                "status": "DONE",
                "next_action": "DELIVER",
            }
            (Path(run_dir) / "cli_result.json").write_text(
                json.dumps(expected),
                encoding="utf-8",
            )

            actual = execution_plan.wait_for_run_result(run_dir, 0.1)

            self.assertEqual(
                {key: actual[key] for key in expected},
                expected,
            )

    def test_routing_rules_sha_uses_original_crlf_bytes(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "rules.yaml"
            raw = b"version: test\r\nrules: []\r\n"
            path.write_bytes(raw)
            args = SimpleNamespace(
                routing_rules_snapshot=str(path),
                routing_rules_sha256=hashlib.sha256(raw).hexdigest(),
            )
            sentinel = object()

            with patch.object(
                self.orchestrator.YamlRuleService,
                "deserialize",
                return_value=sentinel,
            ) as deserialize:
                actual = self.orchestrator._routing_rules(args)

            self.assertIs(actual, sentinel)
            deserialize.assert_called_once_with(raw.decode("utf-8"))

    def test_release_only_removes_matching_plan(self):
        with tempfile.TemporaryDirectory() as tmp:
            run_root = Path(tmp) / "runs"
            plan_dir = run_root / ".harness-plans"
            plan_dir.mkdir(parents=True)
            plan_key = "a" * 64
            plan_path = plan_dir / f"{plan_key}.json"
            plan_path.write_text(
                json.dumps({"run_id": "20260804T155026+0800-3ab67cad"}),
                encoding="utf-8",
            )

            execution_plan.release_execution_plan(
                str(run_root), plan_key, "different-run"
            )
            self.assertTrue(plan_path.exists())

            execution_plan.release_execution_plan(
                str(run_root), plan_key, "20260804T155026+0800-3ab67cad"
            )
            self.assertFalse(plan_path.exists())

    def test_invalid_input_returns_request_user_without_creating_run(self):
        with tempfile.TemporaryDirectory() as tmp:
            run_root = Path(tmp) / "runs"
            output = StringIO()
            with redirect_stdout(output):
                status = self.orchestrator.main([
                    "run",
                    "--folder", str(Path(tmp) / "missing"),
                    "--run-root", str(run_root),
                ])

            result = json.loads(output.getvalue())
            self.assertEqual(status, 0)
            self.assertEqual(result["next_action"], "REQUEST_USER")
            self.assertEqual(result["reason_code"], "INPUT_SOURCE_INVALID")
            self.assertFalse(run_root.exists())

    def test_wps_pdf_conversion_returns_input_source_invalid_without_repair(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "source"
            source.mkdir()
            converted = source / "转换流水.xlsx"
            with zipfile.ZipFile(converted, "w") as archive:
                archive.writestr(
                    "docProps/custom.xml",
                    """<?xml version="1.0" encoding="UTF-8"?>
<Properties xmlns="http://schemas.openxmlformats.org/officeDocument/2006/custom-properties"
 xmlns:vt="http://schemas.openxmlformats.org/officeDocument/2006/docPropsVTypes">
  <property fmtid="{D5CDD505-2E9C-101B-9397-08002B2CF9AE}" pid="2" name="CRO">
    <vt:lpwstr>wqlLaW5nc29mdCBQREYgdG8gV1BTIDEyMA</vt:lpwstr>
  </property>
</Properties>""",
                )
            output = StringIO()
            with redirect_stdout(output):
                status = self.orchestrator.main([
                    "run",
                    "--folder", str(source),
                    "--run-root", str(Path(tmp) / "runs"),
                ])

            result = json.loads(output.getvalue())
            self.assertEqual(status, 0)
            self.assertEqual(result["next_action"], "REQUEST_USER")
            self.assertEqual(result["reason_code"], "INPUT_SOURCE_INVALID")
            self.assertNotEqual(result["next_action"], "NEED_REPAIR")
            self.assertIn("银行原始", result["message"])

    def test_empty_snapshot_returns_and_persists_structured_input_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "空客户目录"
            source.mkdir()
            run_root = Path(tmp) / "runs"
            output = StringIO()

            with redirect_stdout(output):
                status = self.orchestrator.main([
                    "run",
                    "--folder", str(source),
                    "--run-root", str(run_root),
                ])

            result = json.loads(output.getvalue())
            self.assertEqual(status, 0)
            self.assertEqual(result["status"], "ERROR")
            self.assertEqual(result["next_action"], "REQUEST_USER")
            self.assertEqual(result["reason_code"], "INPUT_SOURCE_INVALID")
            self.assertEqual(result["client_name"], "空客户目录")
            self.assertNotEqual(result["next_action"], "NEED_REPAIR")
            self.assertEqual(result["error"], "无可处理的银行流水文件")
            persisted = json.loads(
                (run_root / result["run_id"] / "cli_result.json").read_text(
                    encoding="utf-8"
                )
            )
            self.assertEqual(persisted, result)
            self.assertFalse(any((run_root / ".harness-plans").glob("*.json")))

    def test_valid_business_run_result_uses_zero_process_status(self):
        result = {
            "contract_version": 1,
            "next_action": "NEED_REPAIR",
        }

        self.assertEqual(protocol_exit_status(result), 0)
        self.assertEqual(protocol_exit_status({}, 3), 3)

    def test_main_calls_statement_service_and_releases_plan(self):
        with tempfile.TemporaryDirectory() as tmp:
            input_path = Path(tmp) / "input"
            input_path.mkdir()
            run_root = Path(tmp) / "runs"
            service_result = StandardizationResult(
                run_id="20260804T155026+0800-3ab67cad",
                status="DONE",
                next_action="DELIVER",
                message="完成",
                client={"client_name": "input"},
                rule_snapshot={"version": "rules-v1"},
                summary={"transaction_count": 1},
                file_results=[],
                stages={},
                qc_client={"status": "PASS"},
                business_summary={},
                dataset={},
                deliverable={},
            )

            output = StringIO()
            with (
                patch.object(
                    self.orchestrator._execution_plan,
                    "load_or_create_execution_plan",
                    return_value=(service_result.run_id, "a" * 64),
                ),
                patch.object(
                    self.orchestrator,
                    "_service_result",
                    return_value=service_result,
                ) as execute,
                redirect_stdout(output),
            ):
                status = self.orchestrator.main([
                    "run",
                    "--folder", str(input_path),
                    "--run-root", str(run_root),
                ])

            result = json.loads(output.getvalue())
            self.assertEqual(status, 0)
            self.assertEqual(result["status"], "DONE")
            self.assertEqual(result["next_action"], "DELIVER")
            self.assertEqual(result["summary"], {"transaction_count": 1})
            self.assertNotIn("file_results", result)
            self.assertNotIn("business_summary", result)
            execute.assert_called_once()
            persisted = json.loads(
                (run_root / service_result.run_id / "cli_result.json").read_text(
                    encoding="utf-8"
                )
            )
            self.assertEqual(persisted, result)
            self.assertFalse(any((run_root / ".harness-plans").glob("*.json")))


if __name__ == "__main__":
    unittest.main()
