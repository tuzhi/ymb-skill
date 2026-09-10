"""九江对公无正文横线 PDF：坐标分行与多行字段回归。"""
import csv
import importlib.util
import sys
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
sys.path.insert(0, str(ROOT / 'tools' / 'qa'))
sys.path.insert(0, str(ROOT.parent / 'ymb-standardization-core' / 'src'))
from _paths import DATA_ROOT
from ymb_standardization_core.readers import input_router

SPEC = importlib.util.spec_from_file_location('jiujiang_standardize', ROOT / 'runtime' / 'standardize.py')
standardize = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(standardize)
SAMPLE = DATA_ROOT / 'testdata2' / '刘伟' / '隆九5490-2026.3.1-2026.5.31.pdf'
FID = 'md5:44234cb617e511603407cd1854cb8cb8'


class JiujiangCorporateCoordinateTests(unittest.TestCase):
    @unittest.skipUnless(SAMPLE.exists(), '需要本地九江对公 PDF 样本')
    def test_rows_totals_multiline_fields_and_balance(self):
        source = input_router.read_rows(str(SAMPLE))
        self.assertEqual(source.route_info['decision'], 'matched')
        self.assertEqual(source.route_info['fingerprint_id'], FID)
        self.assertEqual(source.route_info['reader_id'], 'pdfplumber_coordinate_table')
        self.assertEqual(source.route_info['bank'], '九江银行')
        self.assertEqual(source.route_info['account_type'], '对公')
        self.assertEqual(len(source.rows), 394)
        # 户名末行不能被中点分行策略划给下一笔。
        self.assertEqual(source.rows[1][7], '中粮东海粮油工业（张家港）有限公司')
        self.assertEqual(source.rows[2][7], '宜兴市南顺油脂有限公司')
        self.assertEqual(source.rows[3][7], '中粮东海粮油工业（张家港）有限公司')
        self.assertEqual(source.rows[1][6], '10528301040009099')
        self.assertEqual(source.rows[1][9], 'S220020288076')

        with tempfile.TemporaryDirectory() as tmp:
            csv_path, _, _ = standardize.standardize(str(SAMPLE), out_dir=tmp)
            with open(csv_path, encoding='utf-8-sig', newline='') as stream:
                rows = list(csv.DictReader(stream))
        self.assertEqual(len(rows), 393)
        # 原先四处歧义均用原 PDF 的时间、金额和余额逐笔核对。
        by_time = {r['交易时间']: r for r in rows}
        expected = {
            '2026-04-30 14:39:25': ('1000000.00', '1343921.98'),
            '2026-04-13 16:35:30': ('1000000.00', '2738211.98'),
            '2026-03-21 00:51:17': ('2.08', '69742.08'),
            '2026-03-10 12:09:39': ('-100.00', '0.00'),
        }
        for timestamp, (amount, balance) in expected.items():
            self.assertEqual(Decimal(by_time[timestamp]['交易金额']), Decimal(amount))
            self.assertEqual(Decimal(by_time[timestamp]['账户余额']), Decimal(balance))
        self.assertEqual(sum(Decimal(r['收入金额'] or '0') > 0 for r in rows), 274)
        self.assertEqual(sum(Decimal(r['支出金额'] or '0') > 0 for r in rows), 119)
        self.assertEqual(sum(Decimal(r['收入金额'] or '0') for r in rows), Decimal('42105879.98'))
        self.assertEqual(sum(Decimal(r['支出金额'] or '0') for r in rows), Decimal('42028950.00'))
        self.assertEqual(rows[0]['交易时间'], '2026-03-10 11:28:54')
        self.assertEqual(rows[-1]['交易时间'], '2026-05-19 09:27:23')
        for row in rows:
            self.assertEqual(row['本方名称'], '隆磊迪国际商贸（江西）有限公司')
            self.assertEqual(row['本方账户'], '787049700000035490')
        for previous, current in zip(rows, rows[1:]):
            self.assertEqual(Decimal(previous['账户余额']) + Decimal(current['收入金额'] or '0') - Decimal(current['支出金额'] or '0'), Decimal(current['账户余额']))


if __name__ == '__main__':
    unittest.main()
