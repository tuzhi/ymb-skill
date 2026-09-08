"""两类 XLS 模板：银行证据保守、尾行排除及金额逐笔核对。"""
import csv
import os
from decimal import Decimal
from pathlib import Path

import pytest
import xlrd
from ymb_standardization_core import core
from ymb_standardization_core.readers.routing.rule_loader import load_excel_route_rules
from ymb_standardization_core.readers.input_router import _excel_context


DATA = Path(os.environ.get('YMB_STANDARDIZATION_DATA_ROOT', str(Path(__file__).resolve().parents[2]) + '-data'))


@pytest.mark.parametrize('name, fingerprint, count, start, income, expense, balance', [
    ('交行2026.5.1-8.31.xls', 'md5:6c985a7f9bf2c12071dd6d41694e4fc6', 725, 2, 2, 1, 3),
    ('赣州银行2026.5.1-8.31.xls', 'md5:95475bdca9fe83bc60d83d582fda22e6', 370, 6, 2, 3, 4),
])
def test_local_exports_match_uniquely_and_preserve_money(tmp_path, name, fingerprint, count, start, income, expense, balance):
    source = DATA / 'testdata2/阮宽林' / name
    if not source.exists():
        pytest.skip('未提供本地样本')
    book = xlrd.open_workbook(source)
    sheet = book.sheet_by_index(0)
    raw = [sheet.row_values(i) for i in range(sheet.nrows)]
    context = _excel_context(str(source), raw, sheet.name)
    matches = [rule for rule in load_excel_route_rules() if rule.match(raw, context=context)]
    assert [rule.id for rule in matches] == [fingerprint]
    assert matches[0].bank == ('未识别' if start == 2 else '赣州银行')
    csv_path, *_ = core.standardize(str(source), out_dir=str(tmp_path))
    with open(csv_path, encoding='utf-8-sig', newline='') as stream:
        rows = list(csv.DictReader(stream))
    assert len(rows) == count
    assert all(r['本方名称'] and r['本方账户'] for r in rows)
    assert [r['交易时间'] for r in rows] == sorted(r['交易时间'] for r in rows)
    expected = raw[start:start + count]
    if start == 6:
        expected = list(reversed(expected))
    def money(value):
        return Decimal(str(value).replace(',', '') or '0')
    for original, actual in zip(expected, rows):
        assert money(original[income]) == money(actual['收入金额'])
        assert money(original[expense]) == money(actual['支出金额'])
        assert money(original[balance]) == money(actual['账户余额'])
