import csv
import importlib.util
import json
import sys
import tempfile
import unittest
from unittest import mock
from decimal import Decimal
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = ROOT.parent
SCRIPTS = ROOT / "scripts"
CORE_PACKAGE = REPO_ROOT / "ymb-standardization-core" / "src"
QA_DIR = ROOT / "tools" / "qa"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))
if str(QA_DIR) not in sys.path:
    sys.path.insert(0, str(QA_DIR))
if str(CORE_PACKAGE) not in sys.path:
    sys.path.insert(0, str(CORE_PACKAGE))

from _paths import DATA_ROOT  # noqa: E402
from ymb_standardization_core.readers import input_router  # noqa: E402
SPEC = importlib.util.spec_from_file_location(
    "standardize",
    ROOT / "runtime" / "standardize.py",
)
standardize = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(standardize)


SAMPLE = DATA_ROOT / "testdata2" / "陈继荣" / "九江银行2026-4-6明细.xlsx"
FINGERPRINT_ID = "md5:84a8614651d8e779b66865cb175843ff"


class JiujiangCorporateNewExcelRouteTests(unittest.TestCase):
    def test_encrypted_workbook_reuses_decrypted_source_for_metadata(self):
        if not SAMPLE.exists():
            self.skipTest("本地未提供九江银行对公新格式 Excel 样本")
        from msoffcrypto.format.ooxml import OOXMLFile

        with tempfile.TemporaryDirectory() as tmp:
            encrypted = Path(tmp) / "encrypted.xlsx"
            with SAMPLE.open("rb") as src, encrypted.open("wb") as dst:
                OOXMLFile(src).encrypt("test-password", dst)
            with mock.patch.object(
                input_router, "_maybe_decrypted_office_file",
                wraps=input_router._maybe_decrypted_office_file,
            ) as decrypt:
                _, _, _, route = standardize.read_rows(str(encrypted), open_password="test-password")
            self.assertEqual(decrypt.call_count, 1)
            self.assertEqual(route["decision"], "matched")
            self.assertEqual(route["fingerprint_id"], FINGERPRINT_ID)
            self.assertEqual(route["metadata_evidence"]["application"], "Apache POI")

    def test_multiple_matching_sheets_require_explicit_merge_rule(self):
        sheets = [("明细1", [["交易时间"], ["2026-01-01"]]),
                  ("明细2", [["交易时间"], ["2026-01-02"]])]
        route = {"decision": "matched", "fingerprint_id": FINGERPRINT_ID,
                 "reader_id": "openpyxl_grid"}
        with (
            mock.patch.object(input_router, "pdf_to_wps_rejection_reason", return_value=""),
            mock.patch.object(input_router, "_call_excel_reader", return_value=sheets),
            mock.patch.object(input_router, "_excel_context", return_value={}),
            mock.patch.object(input_router, "route_excel", return_value=route),
        ):
            result = input_router.read_rows("test.xlsx")
        self.assertEqual(result.route_info["decision"], "ambiguous")
        self.assertEqual(result.route_info["reason"], "multiple_statement_sheets")
        self.assertEqual(result.rows, [])
        self.assertEqual([c["sheet"] for c in result.route_info["candidates"]],
                         ["明细1", "明细2"])
        with mock.patch.object(input_router, "read_rows", return_value=result):
            with self.assertRaisesRegex(standardize.SheetMergeError, "当前模板不支持合并"):
                standardize.standardize("test.xlsx")

    def test_sheet_account_gate_and_source_rows(self):
        from openpyxl import Workbook

        def write_sheet(ws, account):
            ws.append(["查询账号", account])
            for label in ("总笔数", "查询时间范围", "借方发生总笔数", "贷方发生总笔数"):
                ws.append([label, "1"])
            ws.append(["交易流水号", "交易时间", "交易子账号序号", "收入(元)", "支出(元)", "余额(元)",
                       "对方账号", "对方子账号序号", "对方户名", "对方开户行", "摘要", "渠道标志", "交易用途", "备注"])
            ws.append(["abc", "2026-01-01 01:02:03", None, "10", None, "20", "999999999999"])

        account = "001234567890123456"
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "test.xlsx"
            book = Workbook()
            write_sheet(book.active, account)
            other = book.create_sheet("B")
            write_sheet(other, account)
            book.save(path)
            _, _, rows, route = standardize.read_rows(str(path))
            self.assertEqual(route["decision"], "matched")
            self.assertEqual([r[-1] for r in rows[-2:]], ["Sheet!7", "B!7"])
            for value, reason in [
                ("991234567890123456", "sheet_account_mismatch"),
                (None, "sheet_account_missing"), ("****3456", "sheet_account_missing"),
                ("3456", "sheet_account_missing"), ("1.234E+16", "sheet_account_missing"),
            ]:
                with self.subTest(value=value):
                    other["B1"] = value
                    book.save(path)
                    with self.assertRaises(standardize.SheetMergeError) as caught:
                        standardize.standardize(str(path), out_dir=tmp)
                    self.assertEqual(caught.exception.reason, input_router.SHEET_ERRORS[reason])
                    self.assertFalse(list(Path(tmp).glob("*.csv")))
            other["B1"] = account
            other["C7"] = "889900123456789012"
            book.save(path)
            self.assertEqual(standardize.read_rows(str(path))[3]["reason"], "sheet_account_mismatch")
            other["C7"] = None
            for sheet in book:
                sheet["B1"] = 123456789012345678
            book.save(path)
            self.assertEqual(standardize.read_rows(str(path))[3]["reason"], "sheet_account_missing")
            for sheet in book:
                sheet["B1"] = "****3456"
            book.save(path)
            self.assertEqual(standardize.read_rows(str(path))[3]["reason"], "sheet_account_missing")
            for sheet in book:
                sheet["B1"] = None
            book.save(path)
            _, _, rows, route = standardize.read_rows(str(path))
            self.assertEqual(route["decision"], "matched")
            self.assertEqual([r[-1] for r in rows[-2:]], ["Sheet!7", "B!7"])
            _, _, _, frame = standardize.standardize(str(path), out_dir=tmp, return_dataframe=True)
            self.assertEqual(set(frame["本方账户"]), {"未识别账户#test"})
            book.active["B1"] = account
            book.save(path)
            self.assertEqual(standardize.read_rows(str(path))[3]["reason"], "sheet_account_missing")
            for sheet in book:
                sheet["B1"] = account
            other["O6"] = "额外列"
            book.save(path)
            self.assertEqual(standardize.read_rows(str(path))[3]["reason"], "sheet_layout_mismatch")

    def test_cuixuan_two_sheets_match_pdf(self):
        from collections import Counter

        source = DATA_ROOT / "testdata/萃选对公流水/萃选基本户九江银行4231.xlsx"
        if not source.exists() or not source.with_suffix(".pdf").exists():
            self.skipTest("本地未提供九江银行多工作表及配套 PDF")
        def keys(rows):
            return Counter((r["交易时间"], Decimal(r["交易金额"]), Decimal(r["账户余额"])) for r in rows)
        with tempfile.TemporaryDirectory() as tmp:
            result = []
            for path in (source, source.with_suffix(".pdf")):
                csv_path, _, _ = standardize.standardize(str(path), out_dir=tmp)
                with open(csv_path, encoding="utf-8-sig") as stream:
                    result.append(list(csv.DictReader(stream)))
            excel, pdf = result
            self.assertEqual(Counter(r["来源行号"].split("!")[0] for r in excel),
                             {"SheetJS": 105, "SheetJS (2)": 62})
            self.assertEqual(keys(excel), keys(pdf))

    def test_local_statement_matches_the_17_column_poi_export(self):
        if not SAMPLE.exists():
            self.skipTest("本地未提供九江银行对公新格式 Excel 样本")

        import openpyxl
        with mock.patch.object(openpyxl, "load_workbook", wraps=openpyxl.load_workbook) as load:
            _kind, _preamble, _rows, route = standardize.read_rows(str(SAMPLE))
        self.assertEqual(load.call_count, 1)
        styles = route["routing_evidence"]["style_candidates"]
        self.assertTrue(any(item["text"] == "交易时间" and item["row"] == 1 for item in styles))
        self.assertFalse(any(item["text"] == "查询账号" for item in styles))

        self.assertEqual(route["decision"], "matched")
        self.assertEqual(route["fingerprint_id"], FINGERPRINT_ID)
        self.assertEqual(route["reader_id"], "openpyxl_grid")
        self.assertEqual(route["bank"], "九江银行")
        self.assertEqual(route["account_type"], "对公")
        self.assertEqual(route["routing_evidence"]["sheet"], "交易明细表1")
        self.assertEqual(
            route["metadata_evidence"],
            {"application": "Apache POI", "creator": "Apache POI"},
        )
        self.assertEqual(len(route["columns_evidence"]), 17)

    def test_standardized_statement_keeps_all_transactions_and_balance_chain(self):
        if not SAMPLE.exists():
            self.skipTest("本地未提供九江银行对公新格式 Excel 样本")

        with tempfile.TemporaryDirectory() as tmp:
            csv_path, json_path, report = standardize.standardize(
                str(SAMPLE),
                out_dir=tmp,
            )
            with open(json_path, encoding="utf-8") as stream:
                mapping = json.load(stream)
            with open(csv_path, encoding="utf-8-sig", newline="") as stream:
                rows = list(csv.DictReader(stream))

        image = mapping["文件画像"]
        self.assertEqual(image["fingerprint_id"], FINGERPRINT_ID)
        self.assertEqual(image["确认银行"], "九江银行")
        self.assertEqual(image["账户类型"], "对公")
        self.assertEqual(image["本方名称"], "上饶市亚星光电仪器有限公司")
        self.assertEqual(image["本方账户"], "337010100100102076")
        self.assertEqual(len(rows), 77)
        self.assertEqual(report["标准化统计"]["丢弃噪声行"], 0)
        self.assertEqual(rows[0]["交易时间"], "2026-04-01 14:40:35")
        self.assertEqual(rows[-1]["交易时间"], "2026-06-27 16:21:20")
        self.assertEqual(
            sum(Decimal(row["收入金额"] or "0") for row in rows),
            Decimal("13877506.07"),
        )
        self.assertEqual(
            sum(Decimal(row["支出金额"] or "0") for row in rows),
            Decimal("13806172.81"),
        )

        for previous, current in zip(rows, rows[1:]):
            expected_balance = (
                Decimal(previous["账户余额"])
                + Decimal(current["收入金额"] or "0")
                - Decimal(current["支出金额"] or "0")
            )
            self.assertEqual(expected_balance, Decimal(current["账户余额"]))


if __name__ == "__main__":
    unittest.main()
