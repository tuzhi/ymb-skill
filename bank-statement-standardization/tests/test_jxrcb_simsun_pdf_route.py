"""江西农商 SimSun 独立版式：与旧指纹互斥，默认表头坐标归列。"""
import csv
import importlib.util
import re
import sys
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT.parent / 'ymb-standardization-core/src'), str(ROOT / 'tools/qa')]
from _paths import DATA_ROOT
from _pdf_route_test_helper import match_pdf_route
from ymb_standardization_core.readers.pdf_input import read_pdf_rows
from ymb_standardization_core.readers.pdf import coordinate_table
from ymb_standardization_core.readers.routing.rule_loader import load_pdf_route_rules

SPEC = importlib.util.spec_from_file_location('jxrcb_simsun_standardize', ROOT / 'runtime/standardize.py')
standardize = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(standardize)
NEW_ID = 'md5:5e6d5021cd9d3209166c6e6382f70721'
OLD_ID = 'md5:ba0374ff76b34443a8c555c3f52f83dd'


class JiangxiSimsunPdfRouteTests(unittest.TestCase):
    def test_new_and_old_fingerprints_are_exclusive(self):
        columns = ['记账日期', '交易金额(元)', '交易后余额(元)', '交易摘要', '对方户名', '对方账号']
        context = {'date_patterns': ['yyyy-mm-dd'], 'styles': [
            {'text': '记账日期', 'font': 'LNUHNF+SimSun'},
            {'text': '交易后余额(元)', 'font': 'LNUHNF+SimSun'},
        ]}
        text = '.\n江西 农商银行交易流水 户 名 账 号 起止日期 ' + ' '.join(columns)
        matched = [r.id for r in load_pdf_route_rules() if r.match(text, context)]
        self.assertEqual(matched, [NEW_ID])
        for column in columns:
            with self.subTest(missing=column):
                self.assertEqual(match_pdf_route(text.replace(column, ''), context=context)['decision'], 'unmatched')
        self.assertEqual(match_pdf_route(text, context={'date_patterns': ['yyyy-mm-dd']})['decision'], 'unmatched')
        wrong_font = {**context, 'styles': [{'text': s['text'], 'font': 'STSongStd-Light'} for s in context['styles']]}
        self.assertEqual(match_pdf_route(text, context=wrong_font)['decision'], 'unmatched')
        old_text = text.replace('.\n江西 农商银行', '江西·农商银行')
        self.assertEqual([r.id for r in load_pdf_route_rules() if r.match(old_text, wrong_font)], [OLD_ID])
        self.assertEqual(match_pdf_route(text.replace('江西 ', '其他'), context=context)['decision'], 'unmatched')

    def test_lushuiming_all_pages_match_source_text_and_balances(self):
        import pdfplumber

        path = DATA_ROOT / 'testdata2' / '卢水明' / '江西·农商银行(2026年09月08日11时55分21秒).pdf'
        if not path.exists():
            self.skipTest('需要本地卢水明 PDF 样本')
        with pdfplumber.open(path) as pdf:
            self.assertEqual(len(pdf.pages), 27)
            texts = [page.extract_text() or '' for page in pdf.pages]
        expected = [m for text in texts for m in re.findall(
            r'^(20\d{2}-\d{2}-\d{2})\s+([+-]?[\d,]+\.\d{2})\s+([\d,]+\.\d{2})', text, re.M)]
        # 正文只有 539 笔；页脚声明的 1078 不作为解析器补造记录的依据。
        self.assertEqual(len(expected), 539)
        self.assertIn('总笔数1078', texts[-1])
        with patch.object(coordinate_table, "_extract_pdf_vertical_boundary_table_rows",
                          side_effect=AssertionError("此版式不得使用竖线策略")):
            _, rows, route = read_pdf_rows(str(path))
        self.assertEqual(route['decision'], 'matched')
        self.assertEqual(route['fingerprint_id'], 'md5:5e6d5021cd9d3209166c6e6382f70721')
        self.assertEqual(rows[0], ['记账日期', '交易金额(元)', '交易后余额(元)', '交易摘要', '对方户名', '对方账号'])
        self.assertEqual([tuple(row[:3]) for row in rows[1:]], expected)
        self.assertEqual(rows[5][4], '景德镇青花故事经营管理公司')
        with tempfile.TemporaryDirectory() as tmp:
            csv_path, _, _ = standardize.standardize(str(path), out_dir=tmp)
            with open(csv_path, encoding='utf-8-sig', newline='') as stream:
                transactions = list(csv.DictReader(stream))
        self.assertEqual(len(transactions), 539)
        self.assertEqual({r['本方名称'] for r in transactions}, {'卢水明'})
        self.assertEqual({r['本方账户'] for r in transactions}, {'6222623200004464464'})
        self.assertEqual({r['开户行'] for r in transactions}, {'江西农商银行'})
        for previous, current in zip(transactions, transactions[1:]):
            self.assertEqual(Decimal(previous['账户余额']) + Decimal(current['交易金额']), Decimal(current['账户余额']))


if __name__ == '__main__':
    unittest.main()
