import json
import unittest
from pathlib import Path
import sys


SKILL_ROOT = Path(__file__).resolve().parents[1]
if str(SKILL_ROOT) not in sys.path:
    sys.path.insert(0, str(SKILL_ROOT))

from harness.models.repair import REPAIR_RESULT_TYPE, RepairResult
from runtime import runner as runner_runtime
from runtime.models import skill_result as R


PROTOCOL_ROOT = SKILL_ROOT / "harness" / "protocols" / "v1"


def _load(name):
    return json.loads((PROTOCOL_ROOT / name).read_text(encoding="utf-8"))


class SkillProtocolTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.template = _load("skill-result.template.json")
        cls.descriptions = _load("protocol-enums.json")
        cls.public = cls.descriptions["SkillResult"]

    def _result(self, *, status, next_action, reason_code="", **extra):
        return runner_runtime.compact_public_result({
            "contract_version": 1,
            "run_id": "run-protocol-test",
            "status": status,
            "next_action": next_action,
            "reason_code": reason_code,
            "artifact_refs": extra.pop("artifact_refs", []),
            "context_ref": extra.pop("context_ref", "pipeline_result.json"),
            "message": extra.pop("message", "测试消息"),
            **extra,
        })

    def test_every_public_action_matches_template_and_enum_descriptions(self):
        results = (
            self._result(
                status="DONE",
                next_action="DELIVER",
                artifact_refs=["/tmp/已清洗-待分析.xlsx"],
                summary={"processed_file_count": 1},
            ),
            self._result(
                status="ERROR",
                next_action="REQUEST_USER",
                reason_code="INPUT_PASSWORD_REQUIRED",
                action={"handler": "orchestrator", "operation": "retry-password"},
            ),
            {
                **self._result(
                    status="ERROR",
                    next_action="NEED_REPAIR",
                    reason_code="ROUTE_UNMATCHED",
                    action={"handler": "orchestrator", "operation": "resume"},
                ),
                "result": {
                    "type": "REPAIR_REQUEST",
                    "attempt": 1,
                    "role": "repair",
                    "request_ref": "/tmp/repair_request.json",
                    "failed_files": [{"name": "流水.pdf", "status": "ERROR"}],
                },
            },
            self._result(
                status="DONE",
                next_action="RESUME",
                result={
                    "type": "REPAIR_RESULT",
                    "attempt": 1,
                    "stage_id": "stage_1_standardize",
                    "role": "repair",
                    "outputs": [{"file_id": "md5:test"}],
                },
            ),
            self._result(
                status="ERROR",
                next_action="REPORT_ERROR",
                reason_code="DOWNSTREAM_STAGE_FAILURE",
            ),
        )

        self.assertEqual(
            {result["next_action"] for result in results},
            set(self.public["next_action"]),
        )
        allowed_fields = set(self.template)
        required_fields = set(self.public["required_fields"])
        for result in results:
            with self.subTest(next_action=result["next_action"]):
                self.assertFalse(set(result) - allowed_fields)
                self.assertFalse(required_fields - set(result))
                self.assertIn(result["status"], self.public["status"])
                self.assertIn(result["next_action"], self.public["next_action"])
                self.assertIn(result["reason_code"], self.public["reason_code"])
                self.assertIn(
                    result["status"],
                    self.public["allowed_status_by_next_action"][result["next_action"]],
                )
                action_required = set(
                    self.public["required_fields_by_next_action"].get(
                        result["next_action"], []
                    )
                )
                self.assertFalse(action_required - set(result))

    def test_protocol_descriptions_follow_python_enums(self):
        self.assertEqual(set(self.public["status"]), {item.value for item in R.RunStatus})
        self.assertEqual(
            set(self.public["next_action"]),
            {item.value for item in R.PUBLIC_NEXT_ACTIONS},
        )
        self.assertEqual(
            set(self.public["reason_code"]),
            {item.value for item in R.ReasonCode},
        )
        self.assertEqual(
            {
                action.value: sorted(status.value for status in statuses)
                for action, statuses in R.ALLOWED_STATUSES_BY_ACTION.items()
                if action in R.PUBLIC_NEXT_ACTIONS
            },
            {
                action: sorted(statuses)
                for action, statuses in self.public["allowed_status_by_next_action"].items()
            },
        )
        self.assertEqual(
            set(self.public["result_type"]),
            {"REPAIR_REQUEST", "REPAIR_RESULT", "FAILURE_DETAILS"},
        )

    def test_skill_request_template_and_expert_share_the_same_operations(self):
        request_template = _load("skill-request.template.json")
        request_protocol = self.descriptions["SkillRequest"]
        self.assertEqual(set(request_protocol["target"]), {"STANDARDIZE", "REPAIR"})
        self.assertEqual(set(request_protocol["operation"]), {"RUN", "RESUME"})
        self.assertEqual(
            set(request_template),
            {
                "contract_version", "target", "operation", "input_ref", "run_id",
                "action", "payload_ref", "session_id", "usage_ref",
            },
        )
        for operation, required in request_protocol["required_fields_by_operation"].items():
            with self.subTest(operation=operation):
                self.assertFalse(set(required) - set(request_template))
        skill_text = (SKILL_ROOT / "SKILL.md").read_text(encoding="utf-8")
        expert_text = (
            SKILL_ROOT.parent / "workbuddy-experts"
            / "bank-statement-standardization-expert" / "agents"
            / "bank-statement-standardization-expert.md"
        ).read_text(encoding="utf-8")
        for text in (skill_text, expert_text):
            self.assertIn("skill-request.template.json", text)
            self.assertIn("`RUN`", text)
            self.assertIn("`RESUME`", text)

    def test_repair_result_is_nested_data_not_a_third_protocol(self):
        self.assertFalse((PROTOCOL_ROOT / "repair-result.template.json").exists())
        result = RepairResult(
            attempt=1,
            outputs=({"file_id": "md5:test"},),
        ).to_dict()
        self.assertEqual(result["type"], REPAIR_RESULT_TYPE)
        self.assertEqual(
            set(result),
            {"type", "attempt", "stage_id", "role", "outputs"},
        )


if __name__ == "__main__":
    unittest.main()
