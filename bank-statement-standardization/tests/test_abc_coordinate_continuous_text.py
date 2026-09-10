"""农行含空格、多行对手名称：就近连续块不能丢字或混入日志号。"""

import csv
import importlib.util
import re
import sys
import tempfile
import unittest
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT.parent / 'ymb-standardization-core/src'), str(ROOT / 'tools/qa')]
from _paths import DATA_ROOT
from ymb_standardization_core.readers.pdf_input import read_pdf_rows

SPEC = importlib.util.spec_from_file_location('abc_continuous_standardize', ROOT / 'runtime/standardize.py')
standardize = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(standardize)

CASES = [
    ('杨德嘎', '26060210023457768204.pdf', 1512, '6228480678975281778',
     '20250620', '141324', '-4.59', '3739.75', '微信支付丰 e 足食智慧零售', 'Y114405619'),
    ('陈荣武', '26052715284707352363.pdf', 306, '6228410924522353875',
     '20260430', '002541', '-1.00', '13386.92', 'App Store _ AppleMusic', 'E001751805'),
]


class AbcContinuousTextTests(unittest.TestCase):
    @unittest.skipUnless(all((DATA_ROOT / 'testdata' / c[0] / c[1]).exists() for c in CASES),
                         '需要本地农行 PDF 样本')
    def test_spaced_names_keep_every_word_and_separate_log_numbers(self):
        import pdfplumber

        for owner, filename, count, account, day, clock, amount, balance, name, log in CASES:
            with self.subTest(file=filename), tempfile.TemporaryDirectory() as output:
                path = DATA_ROOT / 'testdata' / owner / filename
                _, rows, route = read_pdf_rows(str(path))
                self.assertEqual(route['decision'], 'matched')
                self.assertEqual(route['fingerprint_id'], 'md5:9e511d80594efdc217b4ce8a6d1cfd5a')
                self.assertEqual(len(rows) - 1, count)
                selected = [r for r in rows[1:] if r[:2] == [day, clock]]
                self.assertEqual(len(selected), 1)
                self.assertEqual(selected[0][3:7], [amount, balance, name, log])
                # 以原 PDF 文本行独立核对全文件日期、时间、金额、余额。
                with pdfplumber.open(path) as pdf:
                    expected = [m for page in pdf.pages for m in re.findall(
                        r'^(20\d{6})\s+(?:(\d{6})\s+)?\S+\s+([+-][\d,]+\.\d{2})\s+([\d,]+\.\d{2})',
                        page.extract_text() or '', re.M)]
                self.assertEqual(len(expected), count)
                self.assertEqual(Counter(expected), Counter((r[0], r[1], r[3], r[4]) for r in rows[1:]))
                csv_path, _, _ = standardize.standardize(str(path), out_dir=output)
                with open(csv_path, encoding='utf-8-sig', newline='') as f:
                    transactions = list(csv.DictReader(f))
                self.assertEqual(len(transactions), count)
                self.assertTrue(all(r['本方名称'] == owner and r['本方账户'] == account for r in transactions))
                timestamp = f'{day[:4]}-{day[4:6]}-{day[6:]} {clock[:2]}:{clock[2:4]}:{clock[4:]}'
                target = next(r for r in transactions if r['交易时间'] == timestamp)
                self.assertEqual(target['对手名称'], name)
                self.assertNotIn(log, target['对手名称'])


if __name__ == '__main__':
    unittest.main()
