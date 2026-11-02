"""浙商对公清单：原件汇总、跨行字段和逐笔余额回归。"""
import csv
import importlib.util
import sys
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

import pdfplumber

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'scripts'), str(ROOT / 'tools' / 'qa'),
                str(ROOT.parent / 'ymb-standardization-core' / 'src')]
from _paths import DATA_ROOT
from ymb_standardization_core.readers import input_router

SPEC = importlib.util.spec_from_file_location('zheshang_standardize', ROOT / 'runtime' / 'standardize.py')
standardize = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(standardize)


class ZheshangPdfTests(unittest.TestCase):
    def test_corporate_list_matches_source(self):
        path = DATA_ROOT / 'testdata2' / '姜维' / '浙商银行25-10-8到26-10-8流水.pdf'
        if not path.exists():
            self.skipTest('需要本地浙商清单样本')
        source = input_router.read_rows(str(path))
        self.assertEqual(source.route_info['decision'], 'matched')
        self.assertEqual(source.route_info['fingerprint_id'], 'md5:21f6487be07bf5e259957d8eff16fc0e')
        self.assertEqual(source.route_info['reader_id'], 'pdfplumber_table')
        # 独立提取原件网格，保留序号用于校验跨页完整性。
        with pdfplumber.open(path) as pdf:
            raw = [r for p in pdf.pages for t in p.extract_tables() for r in t
                   if r[0] and r[0].isdigit()]
        self.assertEqual([int(r[0]) for r in raw], list(range(1, 520)))
        with tempfile.TemporaryDirectory() as tmp:
            csv_path, _, _ = standardize.standardize(str(path), out_dir=tmp)
            with open(csv_path, encoding='utf-8-sig', newline='') as stream:
                rows = list(csv.DictReader(stream))
        self.assertEqual(len(rows), 519)
        self.assertEqual(sum(Decimal(r['收入金额'] or '0') > 0 for r in rows), 169)
        self.assertEqual(sum(Decimal(r['支出金额'] or '0') > 0 for r in rows), 350)
        self.assertEqual(sum(Decimal(r['收入金额'] or '0') for r in rows), Decimal('28044428.15'))
        self.assertEqual(sum(Decimal(r['支出金额'] or '0') for r in rows), Decimal('31657173.83'))
        for original, result in zip(reversed(raw), rows):
            self.assertEqual(result['本方名称'], '江西乐然建设实业有限公司')
            self.assertEqual(result['本方账户'], '4210000040120100010179')
            self.assertEqual(result['交易时间'], original[1].replace('\n', ' '))
            self.assertEqual(Decimal(result['收入金额'] or '0') - Decimal(result['支出金额'] or '0'), Decimal(original[5].replace(',', '')))
            self.assertEqual(Decimal(result['账户余额']), Decimal(original[6].replace(',', '')))
            for field, index in [('银行备注', 2), ('对手名称', 7), ('对手账户', 8), ('账户方附言', 10)]:
                self.assertEqual(result[field], (original[index] or '').replace('\n', ''))
        for previous, current in zip(rows, rows[1:]):
            self.assertEqual(Decimal(previous['账户余额']) + Decimal(current['收入金额'] or '0') - Decimal(current['支出金额'] or '0'), Decimal(current['账户余额']))


if __name__ == '__main__':
    unittest.main()
