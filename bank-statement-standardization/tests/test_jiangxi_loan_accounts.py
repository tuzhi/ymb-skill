"""江西银行字母数字掩码账号：贷款交易不漏行，续行不串入前一笔。"""
import csv
import re
import sys
import tempfile
import unittest
from collections import Counter
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT.parent / 'ymb-standardization-core/src'), str(ROOT / 'tools/qa')]
from _paths import DATA_ROOT
from ymb_standardization_core import core
from ymb_standardization_core.readers import input_router


class JiangxiLoanAccountTests(unittest.TestCase):
    def test_all_transactions_and_balances(self):
        import pdfplumber
        samples = {'62609111104000458063_result.pdf': 549,
                   '62609111105190462611_result.pdf': 398}
        for name, expected_count in samples.items():
            path = DATA_ROOT / 'testdata2/徐国胜' / name
            if not path.exists():
                self.skipTest('需要本地徐国胜江西银行样本')
            with self.subTest(file=name), tempfile.TemporaryDirectory() as tmp:
                source = input_router.read_rows(str(path))
                self.assertEqual(source.route_info['decision'], 'matched')
                self.assertEqual(source.route_info['fingerprint_id'], 'md5:8604418c67df1679e5679cb95f42cb4e')
                # 独立提取日期、业务、金额和余额，不依赖 YAML 的对手账号正则。
                expected = []
                with pdfplumber.open(path) as pdf:
                    for page in pdf.pages:
                        for line in page.extract_text().splitlines():
                            m = re.match(r'^(20\d{6})\s+(.*?)\s+人民币\s+(-?[\d,]+\.\d{2})\s+(-?[\d,]+\.\d{2})', line)
                            if m:
                                date, memo, amount, balance = m.groups()
                                expected.append((date, memo, Decimal(amount.replace(',', '')), Decimal(balance.replace(',', ''))))
                output, _, _ = core.standardize(str(path), out_dir=tmp)
                with open(output, encoding='utf-8-sig') as stream:
                    rows = list(csv.DictReader(stream))
                self.assertEqual(len(rows), expected_count)
                actual = [(r['交易时间'][:10].replace('-', ''), r['银行备注'], Decimal(r['交易金额']), Decimal(r['账户余额'])) for r in rows]
                self.assertEqual(Counter(actual), Counter(expected))
                for previous, current in zip(rows, rows[1:]):
                    self.assertEqual(Decimal(previous['账户余额']) + Decimal(current['交易金额']), Decimal(current['账户余额']))
                if expected_count == 549:
                    loans = [r for r in rows if r['银行备注'] in ('贷款回收', '贷款发放')]
                    self.assertEqual(len(loans), 6)
                    self.assertEqual(Counter((r['交易时间'][:10], Decimal(r['交易金额']), r['对手账户']) for r in loans), Counter([
                        ('2026-04-14', Decimal('-54000'), 'BD20 **** *** * 0049'),
                        ('2026-04-14', Decimal('950000'), 'BD20 **** *** * 0411'),
                        ('2026-04-14', Decimal('-950000'), 'BD20 **** *** * 0049'),
                        ('2026-08-21', Decimal('-12888.89'), 'BD20 **** *** * 0497'),
                        ('2026-08-21', Decimal('490000'), 'BD20 **** *** * 0034'),
                        ('2026-08-21', Decimal('-490000'), 'BD20 **** *** * 0497'),
                    ]))


if __name__ == '__main__':
    unittest.main()
