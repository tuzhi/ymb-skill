"""浦发对公 Producer 白名单及完整流水验证。"""
import csv
import re
import sys
import tempfile
from decimal import Decimal
from pathlib import Path

import pdfplumber
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / 'tools' / 'qa')]
from _paths import DATA_ROOT
from runtime.standardize import standardize
from ymb_standardization_core.readers import input_router
from ymb_standardization_core.readers.routing.rule_loader import _match_metadata


def test_metadata_exact_allowlist():
    expected = {'Creator': 'JasperReports', 'Producer': ['iText 2.1.7 by 1T3XT', 'OpenPDF 1.3.30']}
    for producer in expected['Producer']:
        assert _match_metadata(expected, {'metadata': {'Creator': 'JasperReports', 'Producer': producer}})
    for producer in ['', 'OpenPDF 1.3.31', 'modified using OpenPDF 1.3.30']:
        assert not _match_metadata(expected, {'metadata': {'Creator': 'JasperReports', 'Producer': producer}})
    assert not _match_metadata(expected, {'metadata': {'Creator': 'Other', 'Producer': 'OpenPDF 1.3.30'}})
    assert _match_metadata({'Producer': 'old'}, {'metadata': {'Producer': 'old'}})
    assert not _match_metadata({'Producer': 'old'}, {'metadata': {'Producer': 'old extra'}})


def test_spdb_current_pdf():
    path = DATA_ROOT / 'testdata2' / '姜维' / '乐然浦发银行流水.pdf'
    if not path.exists():
        pytest.skip('需要本地浦发样本')
    source = input_router.read_rows(str(path))
    assert source.route_info['decision'] == 'matched'
    assert source.route_info['fingerprint_id'] == 'md5:5cdffc26e2b00c8a3e151b192d7a103d'
    with pdfplumber.open(path) as pdf:
        raw = [row for page in pdf.pages for table in page.extract_tables() for row in table
               if row[0] and re.fullmatch(r'\d{4}/\d{2}/\d{2}', row[0])]
    assert len(raw) == 483
    with tempfile.TemporaryDirectory() as temp:
        output, _, _ = standardize(str(path), out_dir=temp)
        with open(output, encoding='utf-8-sig', newline='') as stream:
            rows = list(csv.DictReader(stream))
    assert len(rows) == 483
    assert sum(Decimal(r['收入金额'] or '0') for r in rows) == Decimal('53141475.08')
    assert sum(Decimal(r['支出金额'] or '0') for r in rows) == Decimal('53075892.89')
    for original, result in zip(raw, rows):
        assert result['本方名称'] == '江西乐然建设实业有限公司'
        assert result['本方账户'] == '64040078801300000833'
        assert result['交易时间'][:10] == original[0].replace('/', '-')
        assert Decimal(result['支出金额'] or '0') == Decimal((original[2] or '0').replace(',', ''))
        assert Decimal(result['收入金额'] or '0') == Decimal((original[3] or '0').replace(',', ''))
        assert Decimal(result['账户余额']) == Decimal(original[4].replace(',', ''))
        assert result['对手名称'] == (original[6] or '').replace('\n', '')
    for previous, current in zip(rows, rows[1:]):
        assert Decimal(previous['账户余额']) + Decimal(current['收入金额'] or '0') - Decimal(current['支出金额'] or '0') == Decimal(current['账户余额'])
