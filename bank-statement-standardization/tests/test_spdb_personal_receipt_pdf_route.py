"""浦发个人流水专用回单：仅新增 YAML，复用表格 Reader。"""
import csv
import importlib.util
import sys
import tempfile
import unittest
from decimal import Decimal
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
sys.path.insert(0, str(ROOT / 'tools' / 'qa'))
sys.path.insert(0, str(ROOT.parent / 'ymb-standardization-core' / 'src'))
from _paths import DATA_ROOT
from ymb_standardization_core.readers import input_router

SPEC = importlib.util.spec_from_file_location('spdb_standardize', ROOT / 'runtime' / 'standardize.py')
standardize = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(standardize)
SAMPLE = DATA_ROOT / 'testdata2' / '廖有花' / '廖有花浦发银行.pdf'
FID = 'md5:616327ee7b8b539449278602f8928e06'


class SpdbPersonalReceiptTests(unittest.TestCase):
    @unittest.skipUnless(SAMPLE.exists(), '需要本地浦发个人回单样本')
    def test_route_and_standardized_transactions(self):
        source = input_router.read_rows(str(SAMPLE))
        self.assertEqual(source.route_info['decision'], 'matched')
        self.assertEqual(source.route_info['fingerprint_id'], FID)
        self.assertEqual(source.route_info['reader_id'], 'pdfplumber_table')
        self.assertEqual(source.route_info['account_type'], '个人')
        self.assertEqual(source.route_info['bank'], '上海浦东发展银行')
        self.assertEqual(len(source.rows), 1212)  # 一行表头，1211 笔交易。
        with tempfile.TemporaryDirectory() as tmp:
            csv_path, _, _ = standardize.standardize(str(SAMPLE), out_dir=tmp)
            with open(csv_path, encoding='utf-8-sig', newline='') as stream:
                rows = list(csv.DictReader(stream))
        self.assertEqual(len(rows), 1211)
        self.assertEqual(sum(Decimal(r['收入金额'] or '0') for r in rows), Decimal('12336699.06'))
        self.assertEqual(sum(Decimal(r['支出金额'] or '0') for r in rows), Decimal('12746575.78'))
        for raw, row in zip(source.rows[1:], rows):
            expected_time = datetime.strptime(raw[0] + raw[1], '%Y%m%d%H%M%S')
            self.assertEqual(row['交易时间'], expected_time.strftime('%Y-%m-%d %H:%M:%S'))
            # 逐笔核对金额、余额、双方账号及对手名称，防止换行拼接丢字段。
            self.assertEqual(Decimal(row['收入金额'] or '0') - Decimal(row['支出金额'] or '0'), Decimal(raw[4]))
            self.assertEqual(Decimal(row['账户余额']), Decimal(raw[5]))
            self.assertEqual(row['本方账户'], raw[2])
            self.assertEqual(row['本方名称'], '廖有花')
            self.assertEqual(row['对手名称'], raw[6])
            self.assertEqual(row['对手账户'], raw[7])
        for previous, current in zip(rows, rows[1:]):
            self.assertEqual(Decimal(previous['账户余额']) + Decimal(current['收入金额'] or '0') - Decimal(current['支出金额'] or '0'), Decimal(current['账户余额']))


if __name__ == '__main__':
    unittest.main()
