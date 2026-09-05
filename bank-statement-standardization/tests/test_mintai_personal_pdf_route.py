import csv
import importlib.util
import json
import sys
import tempfile
import unittest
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
from _pdf_route_test_helper import match_pdf_route  # noqa: E402
from ymb_standardization_core.readers import input_router  # noqa: E402


SPEC = importlib.util.spec_from_file_location(
    "standardize",
    ROOT / "runtime" / "standardize.py",
)
standardize = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(standardize)


SAMPLE_DIR = DATA_ROOT / "testdata2" / "祝红玉"
SAMPLES = (
    ("aibr_202608210001033506-1.pdf", 300, "3945722.38", "4059462.0"),
    ("aibr_202608210001033506-2.pdf", 70, "892499.84", "850000.0"),
)
FINGERPRINT_ID = "md5:b5ad819576751b0d960f59d297cc19ee"
PRODUCER = (
    "iText® 5.2.1 ©2000-2012 1T3XT BVBA; "
    "modified using iText® 5.5.0 ©2000-2013 iText Group NV (AGPL-version)"
)


class MintaiPersonalPdfRouteTests(unittest.TestCase):
    def test_router_requires_title_metadata_and_reader_headers(self):
        text = (
            "个人账务明细 账/卡号：6217261576020818966 户名：祝红玉 "
            "交易日期 收入金额 支出金额 余额 对方户名 对方账号 交易摘要"
        )

        route = match_pdf_route(
            text,
            context={
                "metadata": {"Producer": PRODUCER},
                "date_patterns": ["yyyymmdd"],
            },
        )

        self.assertEqual(route["decision"], "matched")
        self.assertEqual(route["fingerprint_id"], FINGERPRINT_ID)
        self.assertEqual(route["reader_id"], "pdfplumber_coordinate_table")
        self.assertEqual(route["bank"], "浙江民泰商业银行")
        self.assertEqual(route["account_type"], "个人")

    def test_local_statements_keep_page_tail_transactions(self):
        for name, expected_rows, _income, _expense in SAMPLES:
            path = SAMPLE_DIR / name
            if not path.exists():
                self.skipTest("本地未提供浙江民泰个人 PDF 样本")

            with self.subTest(filename=name):
                result = input_router.read_rows(str(path))
                route = result.route_info
                self.assertEqual(route["decision"], "matched")
                self.assertEqual(route["fingerprint_id"], FINGERPRINT_ID)
                self.assertEqual(route["reader_id"], "pdfplumber_coordinate_table")
                self.assertEqual(len(result.rows) - 1, expected_rows)
                self.assertFalse(any(
                    marker in " ".join(row)
                    for row in result.rows[1:]
                    for marker in ("交易网点", "交易柜员", "打印时间")
                ))

    def test_standardized_statements_have_complete_balance_chains(self):
        for name, expected_rows, expected_income, expected_expense in SAMPLES:
            path = SAMPLE_DIR / name
            if not path.exists():
                self.skipTest("本地未提供浙江民泰个人 PDF 样本")

            with self.subTest(filename=name), tempfile.TemporaryDirectory() as tmp:
                csv_path, json_path, _report = standardize.standardize(
                    str(path),
                    out_dir=tmp,
                )
                with open(json_path, encoding="utf-8") as stream:
                    mapping = json.load(stream)
                with open(csv_path, encoding="utf-8-sig", newline="") as stream:
                    rows = list(csv.DictReader(stream))

                image = mapping["文件画像"]
                self.assertEqual(image["确认银行"], "浙江民泰商业银行")
                self.assertEqual(image["账户类型"], "个人")
                self.assertEqual(image["本方名称"], "祝红玉")
                self.assertEqual(image["本方账户"], "6217261576020818966")
                self.assertEqual(len(rows), expected_rows)
                self.assertEqual(
                    sum(Decimal(row["收入金额"] or "0") for row in rows),
                    Decimal(expected_income),
                )
                self.assertEqual(
                    sum(Decimal(row["支出金额"] or "0") for row in rows),
                    Decimal(expected_expense),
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
