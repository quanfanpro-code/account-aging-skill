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


def test_跨月同号凭证经完整流程不串组(tmp_path):
    from datetime import date
    from openpyxl import load_workbook
    source = tmp_path / '账表.xlsx'
    journal = pd.DataFrame([
        [date(2023, 1, 4), '9', '1122', '应收账款', '单位甲', 500, 0, '', ''],
        [date(2023, 1, 5), '1', '1121', '应收票据', '单位甲', 200, 0, '商业承兑', '票1'],
        [date(2023, 1, 5), '1', '1122', '应收账款', '单位甲', 0, 200, '', ''],
        [date(2023, 2, 6), '1', '1121', '应收票据', '单位甲', 300, 0, '商业承兑', '票2'],
        [date(2023, 2, 6), '1', '1122', '应收账款', '单位甲', 0, 300, '', ''],
    ], columns=['日期', '凭证号', '科目编码', '科目名称', '明细名称', '借方金额', '贷方金额', '票据类型', '票据号'])
    journal['期间'] = ['2023-01', '2023-01', '2023-01', '2023-02', '2023-02']
    journal.to_excel(source, index=False, sheet_name='序时账')
    config = {'input': str(source), 'journal_sheet': '序时账', 'zero_opening': True,
              'cutoffs': ['2025-12-31'], 'output': str(tmp_path / '账龄.xlsx')}
    import importlib.util
    spec = importlib.util.spec_from_file_location('aging_cli', Path(__file__).resolve().parents[1] / 'scripts/计算往来账龄.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.execute(config, inspect_only=True)['status'] == 'ready'
    result = module.execute(config)
    assert result['status'] == 'complete'
    book = load_workbook(config['output'], data_only=True)
    rows = list(book['计算用序时账'].values)
    header = list(rows[0])
    assert '凭证标识' in header
    column = header.index('凭证标识')
    values = {row[column] for row in rows[1:]}
    assert values == {'2023-2023-01-9', '2023-2023-01-1', '2023-2023-02-1'}
    # 票据承接各自配对同月同凭证的应收行：1月票据对应1月应收、2月对应2月，不跨月错配
    policy = list(book['票据口径确认'].values)
    policy_header = list(policy[0])
    out_col, in_col = policy_header.index('转出行'), policy_header.index('转入行')
    pairs = {(row[out_col], row[in_col]) for row in policy[1:] if row[out_col] is not None}
    assert pairs == {(4, 3), (6, 5)}, pairs
    book.close()
