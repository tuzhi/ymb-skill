"""台州银行季度明细：四份样本共用指纹，核对原文汇总与连续余额。"""
import csv
import importlib.util
import re
import sys
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'scripts'), str(ROOT / 'tools' / 'qa'),
                str(ROOT.parent / 'ymb-standardization-core' / 'src')]
from _paths import DATA_ROOT
from ymb_standardization_core.readers import input_router

SPEC = importlib.util.spec_from_file_location('taizhou_standardize', ROOT / 'runtime' / 'standardize.py')
standardize = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(standardize)
SAMPLES = {
    '20250101-0401.pdf': (192, '2524920.78', '2525673.33'),
    '20250401-20250701.pdf': (128, '1711174.68', '1739636.13'),
    '20250701-20251001.pdf': (173, '1567465.10', '1545330.02'),
    '20251001-20251231.pdf': (214, '2052910.83', '2068401.26'),
}


class TaizhouPdfTests(unittest.TestCase):
    def test_quarterly_statements(self):
        directory = DATA_ROOT / 'testdata2' / '陈亨会'
        if not all((directory / name).exists() for name in SAMPLES):
            self.skipTest('需要本地台州银行四季度样本')
        for name, (count, income, expense) in SAMPLES.items():
            with self.subTest(file=name):
                source = input_router.read_rows(str(directory / name))
                self.assertEqual(source.route_info['decision'], 'matched')
                self.assertEqual(source.route_info['fingerprint_id'], 'md5:b3d3cd2c6c73f0a1c4e0b1c43da31ca7')
                self.assertEqual(source.route_info['reader_id'], 'pdfplumber_table')
                raw = [r for r in source.rows if re.match(r'^20\d{2}-\d{2}-\d{2}', str(r[0]))]
                self.assertEqual(len(raw), count)
                with tempfile.TemporaryDirectory() as tmp:
                    csv_path, _, _ = standardize.standardize(str(directory / name), out_dir=tmp)
                    with open(csv_path, encoding='utf-8-sig', newline='') as stream:
                        rows = list(csv.DictReader(stream))
                self.assertEqual(len(rows), count)
                self.assertEqual(sum(Decimal(r['收入金额'] or '0') for r in rows), Decimal(income))
                self.assertEqual(sum(Decimal(r['支出金额'] or '0') for r in rows), Decimal(expense))
                for original, result in zip(reversed(raw), rows):
                    self.assertEqual(result['本方名称'], '陈星宏')
                    self.assertEqual(result['本方账户'], '6230399991016713667-101')
                    self.assertEqual(result['交易时间'].replace(' ', ''), original[0].replace(' ', ''))
                    self.assertEqual(result['对手账户'], original[4])
                    self.assertEqual(result['对手名称'], original[5])
                    self.assertEqual(result['银行备注'], original[6])
                    self.assertEqual(result['账户方附言'], original[7])
                for previous, current in zip(rows, rows[1:]):
                    self.assertEqual(Decimal(previous['账户余额']) + Decimal(current['收入金额'] or '0') - Decimal(current['支出金额'] or '0'), Decimal(current['账户余额']))


if __name__ == '__main__':
    unittest.main()
