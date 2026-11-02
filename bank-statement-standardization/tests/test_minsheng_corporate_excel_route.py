"""民生对公 BIFF 明细：识别边界及原始金额、余额、附言保真。"""

import csv
import importlib.util
import os
import sys
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT.parent / "ymb-standardization-core" / "src"))
from ymb_standardization_core.readers.routing.rule_loader import load_excel_route_rules

SPEC = importlib.util.spec_from_file_location("standardize", ROOT / "runtime/standardize.py")
standardize = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(standardize)

FID = "md5:61f24112270d3f92177d81910adae2ed"
DATA_ROOT = Path(os.environ.get("YMB_STANDARDIZATION_DATA_ROOT", str(ROOT.parent) + "-data"))
SAMPLES = DATA_ROOT / "testdata2" / "吴华飞"
HEADER = ["交易时间", "交易流水号", "借方发生额", "贷方发生额", "账户余额", "凭证号",
          "客户附言", "对方账号", "对方账号名称", "对方开户行", "银行附言"]


class MinshengCorporateExcelRouteTests(unittest.TestCase):
    def setUp(self):
        self.rules = load_excel_route_rules()
        self.rule = next(r for r in self.rules if r.id == FID)
        self.context = {"metadata": {"application": "BIFF/XLS", "sheet": "明细对账单"}}
        self.rows = [["账户名称", "示例有限公司"], ["账号", "123456789"],
                     ["开户机构", "中国民生银行股份有限公司某支行"],
                     ["借方累计笔数", "1"], ["贷方累计笔数", "1"], HEADER.copy()]

    def test_template_matches_exactly_one_rule(self):
        matches = [r.id for r in self.rules if r.match(self.rows, self.context)]
        self.assertEqual(matches, [FID])

    def test_counterparty_bank_does_not_identify_own_bank(self):
        self.rows[2][1] = "其他银行股份有限公司某支行"
        self.rows.append(["2026/01/01 10:00:00", "1", "10", "", "90", "", "", "", "",
                          "中国民生银行股份有限公司某支行", ""])
        self.assertIsNone(self.rule.match(self.rows, self.context))

    def test_missing_amount_or_counterparty_header_does_not_match(self):
        for missing in ("借方发生额", "贷方发生额", "对方账号名称", "对方开户行"):
            with self.subTest(missing=missing):
                rows = self.rows[:-1] + [[v for v in HEADER if v != missing]]
                self.assertIsNone(self.rule.match(rows, self.context))

    def test_two_real_exports_keep_every_transaction_and_totals(self):
        import xlrd
        samples = sorted(SAMPLES.glob("*.xls"))
        if len(samples) != 2:
            self.skipTest("本地未提供两份民生对公 XLS 样本")
        for sample, expected_count in zip(samples, (81, 394)):
            with self.subTest(file=sample.name), tempfile.TemporaryDirectory() as tmp:
                sheet = xlrd.open_workbook(str(sample)).sheet_by_index(0)
                source = [sheet.row_values(i) for i in range(18, sheet.nrows)]
                _, _, _, route = standardize.read_rows(str(sample))
                self.assertEqual(route["decision"], "matched")
                self.assertEqual(route["fingerprint_id"], FID)
                self.assertEqual(route["bank"], "中国民生银行")
                self.assertEqual(route["account_type"], "对公")
                csv_path, _, report = standardize.standardize(str(sample), out_dir=tmp)
                with open(csv_path, encoding="utf-8-sig", newline="") as f:
                    rows = list(csv.DictReader(f))
                self.assertEqual(len(rows), expected_count)
                self.assertEqual(len(rows), len(source))
                self.assertEqual(report["标准化统计"]["丢弃噪声行"], 0)
                self.assertEqual(sum(Decimal(r["支出金额"] or "0") for r in rows),
                                 Decimal(sheet.cell_value(15, 3).replace(",", "")))
                self.assertEqual(sum(Decimal(r["收入金额"] or "0") for r in rows),
                                 Decimal(sheet.cell_value(16, 3).replace(",", "")))
                for raw, row in zip(source, rows):
                    self.assertEqual(row["本方名称"], sheet.cell_value(0, 1))
                    self.assertEqual(row["本方账户"], sheet.cell_value(1, 1))
                    self.assertEqual(row["交易时间"], raw[0].replace("/", "-"))
                    self.assertEqual(Decimal(row["支出金额"] or "0"), Decimal(raw[2] or "0"))
                    self.assertEqual(Decimal(row["收入金额"] or "0"), Decimal(raw[3] or "0"))
                    self.assertEqual(Decimal(row["账户余额"]), Decimal(raw[4]))
                    self.assertEqual(row["对手账户"], raw[7])
                    self.assertEqual(row["对手名称"], raw[8])
                    self.assertEqual(row["账户方附言"], raw[6])
                    self.assertEqual(row["银行备注"], raw[10])
                for prev, curr in zip(rows, rows[1:]):
                    self.assertEqual(Decimal(prev["账户余额"]) + Decimal(curr["收入金额"] or "0")
                                     - Decimal(curr["支出金额"] or "0"), Decimal(curr["账户余额"]))


if __name__ == "__main__":
    unittest.main()
