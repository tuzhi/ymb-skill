import csv
import sys
import tempfile
import unittest
from unittest import mock
from pathlib import Path

import pandas as pd


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from runtime import validators as validate_stage


class ValidateStageTests(unittest.TestCase):
    def test_validation_cache_reuses_only_unchanged_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "a__standardized.csv"
            row = {column: "1" for column in validate_stage.STD_REQUIRED}
            row["交易时间"] = "2026-01-01"
            pd.DataFrame([row]).to_csv(path, index=False)
            cache = {}
            with mock.patch.object(validate_stage, "_load_csv", wraps=validate_stage._load_csv) as read:
                validate_stage.validate_standardized_file(path, cache=cache)
                validate_stage.validate_standardize(tmp, validation_cache=cache)
                self.assertEqual(read.call_count, 1)
                row["交易时间"] = "Date"
                pd.DataFrame([row]).to_csv(path, index=False)
                with self.assertRaises(validate_stage.ValidationError):
                    validate_stage.validate_standardized_file(path, cache=cache)
                self.assertEqual(read.call_count, 2)
                row["交易时间"] = "2026-01-01"
                pd.DataFrame([row]).to_csv(path, index=False)
                validate_stage.validate_standardized_file(path)
                validate_stage.validate_standardized_file(path)
                self.assertEqual(read.call_count, 4)

    def test_stage_1_reports_non_statement_inputs_as_skipped(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            columns = sorted(validate_stage.STD_REQUIRED)
            row = {column: "1" for column in columns}
            row.update({
                "交易唯一编号": "a.pdf-1",
                "交易时间": "2026-01-01 12:00:00",
                "来源文件名": "a.pdf",
                "来源行号": "1",
            })
            with (work / "a__standardized.csv").open("w", encoding="utf-8-sig", newline="") as f:
                writer = csv.DictWriter(f, fieldnames=columns)
                writer.writeheader()
                writer.writerow(row)
            result = validate_stage.validate_standardize(
                str(work),
                file_routes={"a__standardized.csv": {
                    "fingerprint_id": "",
                    "series_family": "",
                    "router_bank": "未识别",
                    "yaml_match_status": "unmatched",
                }},
            )

        self.assertEqual(result["standardized_files"], 1)

    def test_stage_1_rejects_embedded_english_header_as_transaction(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            columns = sorted(validate_stage.STD_REQUIRED)
            row = {column: "1" for column in columns}
            row.update({
                "交易唯一编号": "a.xlsx-30",
                "交易时间": "Date",
                "来源文件名": "a.xlsx",
                "来源行号": "30",
            })
            with (work / "a__standardized.csv").open("w", encoding="utf-8-sig", newline="") as f:
                writer = csv.DictWriter(f, fieldnames=columns)
                writer.writeheader()
                writer.writerow(row)
            with self.assertRaisesRegex(validate_stage.ValidationError, "Date"):
                validate_stage.validate_standardize(str(work))

    def test_stage_1_rejects_manifest_route_without_matching_csv(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            columns = sorted(validate_stage.STD_REQUIRED)
            row = {column: "1" for column in columns}
            row.update({"交易时间": "2026-01-01", "来源文件名": "a.pdf", "来源行号": "1"})
            with (work / "a__standardized.csv").open("w", encoding="utf-8-sig", newline="") as f:
                writer = csv.DictWriter(f, fieldnames=columns)
                writer.writeheader()
                writer.writerow(row)
            with self.assertRaisesRegex(validate_stage.ValidationError, "文件路由与标准化 CSV 不一致"):
                validate_stage.validate_standardize(str(work), file_routes={})

    def test_stage_1_rejects_unmatched_raw_file_marked_done(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            work = root / "work"
            work.mkdir()
            columns = sorted(validate_stage.STD_REQUIRED)
            row = {column: "1" for column in columns}
            row.update({
                "交易唯一编号": "TX-1",
                "交易时间": "2026-01-01",
                "来源文件名": "流水.pdf",
                "来源行号": "1",
            })
            output = work / "流水__pdf__standardized.csv"
            with output.open("w", encoding="utf-8-sig", newline="") as f:
                writer = csv.DictWriter(f, fieldnames=columns)
                writer.writeheader()
                writer.writerow(row)
            stage_1_results = {
                "files": {
                    "md5:test": {
                        "name": "流水.pdf",
                        "status": "DONE",
                        "output": str(output.relative_to(root)),
                        "route": {
                            "fingerprint_id": "",
                            "series_family": "",
                            "router_bank": "未识别",
                            "yaml_match_status": "unmatched",
                        },
                    }
                }
            }

            with self.assertRaisesRegex(validate_stage.ValidationError, "未唯一命中 YAML"):
                validate_stage.validate_standardize(
                    str(work),
                    stage_1_results=stage_1_results,
                    run_dir=str(root),
                )

    def test_final_allows_workbook_without_optional_daily_balance_sheet(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            path = out / "客户_已清洗_待分析.xlsx"
            columns = sorted(validate_stage.TAG_REQUIRED)
            row = {column: "1" for column in columns}
            row.update({
                "交易唯一编号": "TX-1",
                "来源文件名": "a.pdf",
                "来源行号": "1",
            })
            with pd.ExcelWriter(path, engine="openpyxl") as writer:
                pd.DataFrame([["说明"]], columns=["内容"]).to_excel(
                    writer, sheet_name="封面与说明", index=False)
                pd.DataFrame([row], columns=columns).to_excel(
                    writer, sheet_name="整合打标流水", index=False)
                for sheet in ("账户清单", "余额校验", "标签汇总", "人工复核事项"):
                    pd.DataFrame([[""]], columns=["内容"]).to_excel(
                        writer, sheet_name=sheet, index=False)

            result = validate_stage.validate_final(str(out), "客户", tagged_rows=1)

        self.assertNotIn("组合日余额(虚拟账户)", result["sheets"])


if __name__ == "__main__":
    unittest.main()
