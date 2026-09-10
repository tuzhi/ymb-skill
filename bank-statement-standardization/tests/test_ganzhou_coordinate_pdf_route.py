"""赣州历史流水：真实样本的完整字段、分页和余额回归。"""

import csv
import importlib.util
import re
import sys
import tempfile
import unittest
from collections import Counter
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT.parent / "ymb-standardization-core/src"))
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "tools/qa"))
from _paths import DATA_ROOT
from ymb_standardization_core.readers.pdf_input import read_pdf_rows

SPEC = importlib.util.spec_from_file_location("ganzhou_standardize", ROOT / "runtime/standardize.py")
standardize = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(standardize)
SAMPLES = DATA_ROOT / "testdata2/黄平"
EXPECTED = {
    "25.7.1-12.31赣州银行.pdf": 299,
    "26.1-3赣州银行.pdf": 145,
    "26.4-5赣州银行.pdf": 85,
    "26.6赣州银行.pdf": 30,
    "赣州2026.7-8.pdf": 80,
}


class GanzhouCoordinateTests(unittest.TestCase):
    @unittest.skipUnless(all((SAMPLES / name).exists() for name in EXPECTED), "需要本地赣州 PDF 样本")
    def test_all_five_statements_match_text_transactions_and_standardize(self):
        import pdfplumber

        for name, expected in EXPECTED.items():
            with self.subTest(file=name), tempfile.TemporaryDirectory() as output:
                path = SAMPLES / name
                _, raw, route = read_pdf_rows(str(path))
                self.assertEqual(route["decision"], "matched")
                self.assertEqual(route["bank"], "赣州银行")
                self.assertEqual(route["account_type"], "未知")
                self.assertEqual(route["fingerprint_id"], "md5:9616c4f6a1ceb0f7565a0d8088b8349c")
                self.assertEqual(len(raw) - 1, expected)
                # 独立文本行证据验证日期、方向、金额和余额，不用被测算法造期望。
                with pdfplumber.open(path) as pdf:
                    text_transactions = [
                        match for page in pdf.pages
                        for match in re.findall(
                            r"^(20\d{2}-\d{2}-\d{2})\s+([收支])\s+([\d,]+\.\d{2})\s+([\d,]+\.\d{2})",
                            page.extract_text() or "", re.M,
                        )
                    ]
                self.assertEqual(len(text_transactions), expected)
                self.assertEqual(Counter(tuple(row[:4]) for row in raw[1:]), Counter(text_transactions))
                for row, previous in zip(raw[1:], raw[2:]):
                    amount = Decimal(row[2].replace(",", "")) * (1 if row[1] == "收" else -1)
                    self.assertEqual(Decimal(row[3].replace(",", "")), Decimal(previous[3].replace(",", "")) + amount)
                self.assertTrue(all(re.fullmatch(r"[^/]+/[0-9*]+", row[4]) for row in raw[1:]))
                csv_path, _, _ = standardize.standardize(str(path), out_dir=output)
                with open(csv_path, encoding="utf-8-sig", newline="") as stream:
                    rows = list(csv.DictReader(stream))
                self.assertEqual(len(rows), expected)
                self.assertTrue(all(row["本方名称"] == "江西石沫湖现代农业投资有限公司" for row in rows))
                self.assertTrue(all(row["本方账户"] == "2891000103010006213" for row in rows))
                self.assertTrue(all(row["开户行"] == "赣州银行" for row in rows))
                self.assertEqual(
                    Counter((r["对手名称"], r["对手账户"]) for r in rows),
                    Counter(tuple(r[4].rsplit("/", 1)) for r in raw[1:]),
                )
                self.assertEqual(Counter(r["银行备注"] for r in rows), Counter(r[5] for r in raw[1:]))


if __name__ == "__main__":
    unittest.main()
