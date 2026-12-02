import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from src.core.凭证标识 import compose_voucher_ids, voucher_key


def test_有期间列按期间拼号():
    journal = pd.DataFrame({
        '日期': pd.to_datetime(['2026-08-27', '2026-08-27']),
        '期间': ['2026年8期', '2026年8期'],
        '凭证号': ['00118', '00118'],
        '借方金额': [100, 0], '贷方金额': [0, 100]})
    compose_voucher_ids(journal)
    assert list(journal['凭证标识']) == ['2026-2026年8期-00118', '2026-2026年8期-00118']


def test_无期间列退用日期年月():
    journal = pd.DataFrame({
        '日期': pd.to_datetime(['2023-01-05', '2023-02-06']),
        '凭证号': ['1', '1']})
    compose_voucher_ids(journal)
    assert list(journal['凭证标识']) == ['2023-2023-01-1', '2023-2023-02-1']


def test_跨月同号凭证标识不同():
    journal = pd.DataFrame({
        '日期': pd.to_datetime(['2022-01-19', '2022-02-18']),
        '期间': ['2022-01', '2022-02'],
        '凭证号': ['1', '1']})
    compose_voucher_ids(journal)
    assert journal['凭证标识'].iloc[0] != journal['凭证标识'].iloc[1]


def test_空凭证号标识留空():
    journal = pd.DataFrame({'日期': pd.to_datetime(['2024-01-01']), '凭证号': ['']})
    compose_voucher_ids(journal)
    assert journal['凭证标识'].iloc[0] == ''


def test_凭证号列缺失时不新增列():
    journal = pd.DataFrame({'日期': pd.to_datetime(['2024-01-01']), '借方金额': [1.0]})
    compose_voucher_ids(journal)
    assert '凭证标识' not in journal.columns


def test_voucher_key优先标识退用原号():
    assert voucher_key({'凭证标识': '2026-2026年8期-00118', '凭证号': '00118'}) == '2026-2026年8期-00118'
    assert voucher_key({'凭证号': '00118'}) == '00118'
    assert voucher_key({}) == ''
    assert voucher_key({'凭证标识': ''}) == ''
