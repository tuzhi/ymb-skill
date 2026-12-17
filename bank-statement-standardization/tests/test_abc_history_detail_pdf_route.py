"""农行账户历史明细：独立指纹、换行时间和全文金额核验。"""

import csv
import importlib.util
import re
import sys
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT.parent / "ymb-standardization-core/src"), str(ROOT / "tools/qa")]
from _paths import DATA_ROOT
from _pdf_route_test_helper import match_pdf_route
from ymb_standardization_core.core import sniff_account_info
from ymb_standardization_core.readers.routing.rule_loader import load_pdf_route_rules
from ymb_standardization_core.readers.pdf_input import read_pdf_rows

SPEC = importlib.util.spec_from_file_location("abc_history_standardize", ROOT / "runtime/standardize.py")
standardize = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(standardize)

NEW_ID = "md5:96a5d6a5ca85d1557e806806fb1ce869"
OLD_ID = "md5:e7033b755e3841befaf4f6d6e85fae77"
HEADERS = ["交易时间", "收入金额", "支出金额", "账户余额", "对方账号", "对方户名", "对方开户行", "摘要"]
SOURCE = DATA_ROOT / "testdata2/胡新梅/56566870497e3427a79cd11e289a7331.pdf"


class AbcHistoryDetailTests(unittest.TestCase):
    def test_compact_wrapped_owner_and_account(self):
        rule = next(r for r in load_pdf_route_rules() if r.id == OLD_ID)
        text = (
            "账户明细\n账号:14- 户名:示例科技有限公 起止日期: 2026年02月01日 - 2026年08月\n"
            "币种:人民币\n012345678901234 司 19日"
        )
        def extract(header):
            return sniff_account_info([], 0, header, preamble_extractors=rule.preamble_extractors)

        info = extract(text)
        self.assertEqual(info["本方名称"], "示例科技有限公司")
        self.assertEqual(info["本方账户"], "14-012345678901234")
        self.assertFalse(extract(text.replace(" 司 ", " "))["本方名称"])
        self.assertFalse(extract(text.replace("14-", "15-"))["本方账户"])

    def test_fingerprint_requires_title_metadata_style_and_all_columns(self):
        text = "账户历史明细 账号: 户名: 币种: " + " ".join(HEADERS)
        context = {
            "metadata": {"Producer": "OpenPDF 1.3.32"},
            "styles": [{"text": "账户历史明细", "font": "ONLPYH+sjsong-18030", "size": 14}],
            "date_patterns": ["yyyy-mm-dd hh:mm:ss"],
        }
        self.assertEqual([r.id for r in load_pdf_route_rules() if r.match(text, context)], [NEW_ID])
        for column in HEADERS:
            with self.subTest(missing=column):
                self.assertEqual(match_pdf_route(text.replace(column, ""), context=context)["decision"], "unmatched")
        for key in ("metadata", "styles", "date_patterns"):
            with self.subTest(missing=key):
                self.assertEqual(match_pdf_route(text, context={k: v for k, v in context.items() if k != key})["decision"], "unmatched")

    @unittest.skipUnless(SOURCE.exists(), "需要本地胡新梅历史明细 PDF")
    def test_every_transaction_matches_independent_column_text_and_footer(self):
        import pdfplumber

        # 根据原 PDF 的固定列范围直接提取文本，不调用 Reader 的抽表实现。
        expected = []
        with pdfplumber.open(SOURCE) as pdf:
            self.assertEqual(len(pdf.pages), 136)
            for page in pdf.pages:
                columns = [page.crop((15 + 101.5 * i, 75, 15 + 101.5 * (i + 1), 575)).extract_text() or "" for i in range(4)]
                dates = re.findall(r"20\d{2}-\d{2}-\d{2}", columns[0])
                times = re.findall(r"\d{2}:\d{2}:\d{2}", columns[0])
                self.assertEqual(len(dates), len(times))
                amounts = [re.findall(r"(?<!\S)-?\d+(?:\.\d+)?(?!\S)", col) for col in columns[1:]]
                for values in amounts:
                    self.assertGreaterEqual(len(values), len(dates))
                expected.extend((d + " " + t, Decimal(inc), Decimal(out), Decimal(bal))
                                for d, t, inc, out, bal in zip(dates, times, *amounts))
                page.close()
        self.assertEqual(len(expected), 2150)

        with tempfile.TemporaryDirectory() as tmp:
            csv_path, _, report = standardize.standardize(str(SOURCE), out_dir=tmp)
            with open(csv_path, encoding="utf-8-sig", newline="") as stream:
                rows = list(csv.DictReader(stream))
        self.assertEqual(report["文件画像"]["fingerprint_id"], NEW_ID)
        self.assertEqual(len(rows), 2150)
        actual = [(r["交易时间"], Decimal(r["收入金额"] or "0"), Decimal(r["支出金额"] or "0"), Decimal(r["账户余额"])) for r in rows]
        self.assertEqual(actual, expected)
        self.assertEqual({r["本方名称"] for r in rows}, {"新余市红太阳贸易有限公司"})
        self.assertEqual({r["本方账户"] for r in rows}, {"14-335101040006365"})
        self.assertEqual({r["开户行"] for r in rows}, {"中国农业银行"})
        self.assertEqual(sum(r[1] > 0 for r in actual), 1620)
        self.assertEqual(sum(r[2] > 0 for r in actual), 530)
        self.assertEqual(sum(r[1] for r in actual), Decimal("88323789.92"))
        self.assertEqual(sum(r[2] for r in actual), Decimal("88276592.57"))
        for before, after in zip(rows, rows[1:]):
            self.assertEqual(Decimal(before["账户余额"]) + Decimal(after["交易金额"]), Decimal(after["账户余额"]))
        self.assertEqual(rows[1]["对手名称"], "江西盛源农产品生鲜供应链有限公司")

    def test_existing_compact_sample_still_matches_original_rule(self):
        path = DATA_ROOT / "testdata2/丰涛/丰安流水20250819-20260131.pdf"
        if not path.exists():
            self.skipTest("需要本地丰涛历史样本")
        _, rows, route = read_pdf_rows(str(path))
        self.assertEqual(route["decision"], "matched")
        self.assertEqual(route["fingerprint_id"], OLD_ID)
        self.assertEqual(rows[0], HEADERS)
        self.assertEqual(len(rows) - 1, 260)


if __name__ == "__main__":
    unittest.main()
