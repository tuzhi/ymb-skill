"""光大抬头兼容普通汉字、康熙部首及 NFKC 字符，不改动交易文本。"""
import sys
import csv
import tempfile
import re
from decimal import Decimal
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'ymb-standardization-core' / 'src'))
from ymb_standardization_core.core import sniff_account_info
from ymb_standardization_core import core
from ymb_standardization_core.readers import input_router


class EverbrightPreambleTests(unittest.TestCase):
    def test_owner_labels(self):
        path = ROOT / 'ymb-standardization-core/src/ymb_standardization_core/config/routing/routing_rules.yaml'
        rules = yaml.safe_load(path.read_text(encoding='utf-8'))
        rule = next(r for r in rules if r['id'] == 'md5:f1fd5f8f7cc78d3a67d34e0ff62b5d56')
        for char in ('户', '戶', '⼾'):
            with self.subTest(char=char):
                result = sniff_account_info([], 0,
                    f'客{char}姓名：测试用户\nAccount Name\n发卡/折机构：测试支行 客{char}账号：6226000000000000\nAccount/Card No',
                    preamble_extractors=rule['fingerprint']['preamble_extractors'])
                self.assertEqual(result['本方名称'], '测试用户')
                self.assertEqual(result['本方账户'], '6226000000000000')
        # 交易对手标签不能误当作本方身份。
        result = sniff_account_info([], 0, '对手姓名：测试用户 对手账号：6226000000000000',
            preamble_extractors=rule['fingerprint']['preamble_extractors'])
        self.assertEqual(result['本方名称'], '')
        self.assertEqual(result['本方账户'], '')

    def test_sample_amounts_and_dates(self):
        """新旧样本逐笔对照 Reader 原始列，并核对原 PDF 抬头收支合计。"""
        import pdfplumber
        sys.path.insert(0, str(ROOT / 'bank-statement-standardization/tools/qa'))
        from _paths import DATA_ROOT
        samples = list((DATA_ROOT / 'testdata2/徐国胜').glob('交易*.pdf'))
        samples += list((DATA_ROOT / 'testdata/永瑞制衣-周康').glob('交易明细电子证明*.pdf'))
        if not samples:
            self.skipTest('需要本地光大 PDF 样本')
        for sample in samples:
            with self.subTest(file=sample.name), tempfile.TemporaryDirectory() as tmp:
                source = input_router.read_rows(str(sample))
                self.assertEqual(source.route_info['decision'], 'matched')
                self.assertEqual(source.route_info['fingerprint_id'], 'md5:f1fd5f8f7cc78d3a67d34e0ff62b5d56')
                raw = [r for r in source.rows if r and re.fullmatch(r'\d{4}-\d{2}-\d{2}', str(r[0]).strip())]
                output, _, _ = core.standardize(str(sample), out_dir=tmp)
                with open(output, encoding='utf-8-sig') as stream:
                    rows = list(csv.DictReader(stream))
                amount = lambda v: Decimal(str(v or '0').replace(',', ''))
                # 既有标准化口径将负支出/负收入归到相反方向，逐笔比较归一后的金额。
                expected = sorted((r[0].strip(), max(amount(r[2])-amount(r[1]), Decimal(0)), max(amount(r[1])-amount(r[2]), Decimal(0)), amount(r[3])) for r in raw)
                actual = sorted((r['交易时间'][:10], amount(r['收入金额']), amount(r['支出金额']), amount(r['账户余额'])) for r in rows)
                self.assertEqual(actual, expected)
                with pdfplumber.open(sample) as pdf:
                    text = pdf.pages[0].extract_text()
                totals = []
                for label, index in [(r'存[入⼊][金⾦]额', 2), (r'[支⽀]出[金⾦]额', 1)]:
                    total = re.search(label + r'[:：]\s*([\d,.]+)', text)
                    self.assertIsNotNone(total)
                    self.assertEqual(sum(amount(r[index]) for r in raw), amount(total.group(1)))
                    totals.append(amount(total.group(1)))
                self.assertEqual(sum(amount(r['收入金额'])-amount(r['支出金额']) for r in rows), totals[0]-totals[1])
                owner, account = ('徐国胜', '6226633300202432') if sample.parent.name == '徐国胜' else ('周康', '6226683300225438')
                self.assertEqual({r['本方名称'] for r in rows}, {owner})
                self.assertEqual({r['本方账户'] for r in rows}, {account})


if __name__ == '__main__':
    unittest.main()
