"""邮储加密账户明细：跨行日期、户名账号及原件汇总金额回归。"""
import csv
import os
import sys
from decimal import Decimal
from pathlib import Path

import pytest
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from runtime.input_hints import password_hint_for_path
from ymb_standardization_core import core


@pytest.mark.parametrize('name, income, expense', [
    ('交易明细_2026090310112911392663.pdf', '184950.58', '335484.66'),
    ('交易明细_2026090310143220294631.pdf', '1968295.16', '2045924.97'),
])
def test_encrypted_statement_preserves_totals(tmp_path, name, income, expense):
    data = Path(os.environ.get('YMB_STANDARDIZATION_DATA_ROOT', str(Path(__file__).resolve().parents[2]) + '-data'))
    p = data / 'testdata2/南昌天宝' / name
    if not p.exists():
        pytest.skip('未提供本地加密样本')
    password = password_hint_for_path(p)
    _, _, _, route = core.read_rows(str(p), open_password=password)
    assert route['decision'] == 'matched'
    assert route['series_family'] == 'psbc_account_transaction_details_itext'
    csv_path, *_ = core.standardize(str(p), out_dir=str(tmp_path), open_password=password)
    with open(csv_path, encoding='utf-8-sig', newline='') as stream:
        rows = list(csv.DictReader(stream))
    assert len(rows) == 30
    assert all(len(r['交易时间']) == 19 for r in rows)
    assert all(r['本方名称'] and r['本方账户'] for r in rows)
    for field, total in [('收入金额', income), ('支出金额', expense)]:
        assert sum(Decimal(r[field] or '0') for r in rows) == Decimal(total)
