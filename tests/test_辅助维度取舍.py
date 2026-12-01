from datetime import date

import pandas as pd
from openpyxl import load_workbook

from scripts.计算往来账龄 import execute
from src.core.辅助维度 import choose_dimensions
from tests.test_统一连续计龄 import 台账, 原日


def setup(tmp_path, rows):
    journal = 台账(*(r[:9] for r in rows))
    journal['辅助核算维度'] = [r[9] for r in rows]
    journal['凭证分录号'] = [r[10] for r in rows]
    if any(len(r) > 11 for r in rows):
        journal['业务单号'] = [r[11] if len(r) > 11 else None for r in rows]
    source, output = tmp_path / '维度原账.xlsx', tmp_path / '结果.xlsx'
    journal.to_excel(source, index=False)
    return {'input': str(source), 'output': str(output), 'cutoffs': ['2025-12-31'],
            'zero_opening': True, 'normalize_names': False, 'include_receivable_bills': False}


def test_客商与金融工具同一凭证分录只取客商(tmp_path):
    config = setup(tmp_path, [
        (2, 原日, '销01', '1122', '应收账款', '华西客户', 60, 0, '', '客商', 1),
        (3, 原日, '销01', '1122', '应收账款', '川南客户', 40, 0, '', '客商', 1),
        (4, 原日, '销01', '1122', '应收账款', '合同工具1', 100, 0, '', '金融工具', 1),
        (5, 原日, '销01', '1122', '应收账款', '独立项目', 100, 0, '', '金融工具', 2),
    ])
    outcome = execute(config)
    assert outcome['结果'][0]['借方余额'] == 200
    assert outcome['去重后序时账行数'] == 3
    workbook = load_workbook(config['output'], read_only=True)
    try:
        assert '辅助核算维度取舍' in workbook.sheetnames
        data = list(workbook['账龄计算结果'].values)
        column = data[0].index('明细名称')
        assert {r[column] for r in data[1:] if r[column]} == {'华西客户', '川南客户', '独立项目'}
    finally:
        workbook.close()


def test_两种非客商维度先请用户选择(tmp_path):
    config = setup(tmp_path, [
        (2, 原日, '销01', '1122', '应收账款', '合同工具1', 100, 0, '', '金融工具', 1),
        (3, 原日, '销01', '1122', '应收账款', '工程项目', 100, 0, '', '项目', 1),
    ])
    outcome = execute(config)
    assert outcome['status'] == 'needs_dimension_decisions'
    item = outcome['维度待选'][0]
    assert {part['维度'] for part in item['可选维度']} == {'金融工具', '项目'}
    config['dimension_choices'] = {item['选择编号']: '项目'}
    outcome = execute(config)
    assert outcome['status'] == 'complete'
    assert outcome['结果'][0]['借方余额'] == 100


def test_不同原分录的同额维度保留各自金额(tmp_path):
    config = setup(tmp_path, [
        (2, 原日, '销01', '1122', '应收账款', '华西客户', 80, 0, '', '客商', 1),
        (3, 原日, '销01', '1122', '应收账款', '合同工具1', 80, 0, '', '金融工具', 2),
    ])
    outcome = execute(config)
    assert outcome['status'] == 'complete'
    assert outcome['结果'][0]['借方余额'] == 160

def test_同凭证无分录号但摘要指向独立交易时先核实(tmp_path):
    config = setup(tmp_path, [
        (2, 原日, '销01', '1122', '应收账款', '华西客户', 80, 0, '销售发票甲', '客商', None),
        (3, 原日, '销01', '1122', '应收账款', '合同工具1', 80, 0, '另外确认的投资款', '金融工具', None),
    ])
    outcome = execute(config)
    assert outcome['status'] == 'needs_dimension_decisions'
    assert '摘要' in outcome['维度待选'][0]['原因']


def test_无凭证号时不同业务单的局部分录号不会丢账(tmp_path):
    config = setup(tmp_path, [
        (2, 原日, '', '1122', '应收账款', '客户甲', 100, 0, '销售', '客商', 1, '单A'),
        (3, 原日, '', '1122', '应收账款', '项目乙', 100, 0, '销售', '项目', 1, '单B'),
    ])
    outcome = execute(config)
    assert outcome['status'] == 'complete'
    assert outcome['结果'][0]['借方余额'] == 200


def test_同一业务单部分维度漏填分录号先核实再计算(tmp_path):
    config = setup(tmp_path, [
        (2, 原日, '记1', '1122', '应收账款', '客户甲', 100, 0, '销售', '客商', 1, '单A'),
        (3, 原日, '记1', '1122', '应收账款', '项目甲', 100, 0, '销售', '项目', None, '单A'),
    ])
    preview = execute(config, inspect_only=True)
    assert preview['status'] == 'needs_dimension_decisions'
    config['dimension_choices'] = {preview['维度待选'][0]['选择编号']: '客商'}
    outcome = execute(config)
    assert outcome['结果'][0]['借方余额'] == 100


def test_不同凭证可以分别选择维度并沿用旧的整批选择(tmp_path):
    config = setup(tmp_path, [
        (2, 原日, '记1', '1122', '应收账款', '客户甲', 80, 0, '销售', '客商', 1),
        (3, 原日, '记1', '1122', '应收账款', '项目甲', 100, 0, '销售', '项目', 1),
        (4, 原日, '记2', '1122', '应收账款', '客户乙', 100, 0, '销售', '客商', 1),
        (5, 原日, '记2', '1122', '应收账款', '项目乙', 80, 0, '销售', '项目', 1),
    ])
    preview = execute(config, inspect_only=True)
    questions = {item['示例'][0]['凭证号']: item for item in preview['维度待选']}
    assert set(questions) == {'记1', '记2'}
    previous = '["序时账","","","","1122","应收账款",["客商","项目"],false,true]'
    config['dimension_choices'] = {previous: '客商'}
    assert execute(config, inspect_only=True)['计算预览'][0]['借方余额'] == 180
    config['dimension_choices'][questions['记2']['选择编号']] = '项目'
    assert execute(config)['结果'][0]['借方余额'] == 160


def test_维度冲突只在实际日期和科目范围内要求确认():
    journal = pd.DataFrame([
        {'日期': day, '凭证号': code, '科目编码': code, '科目名称': subject, '借方金额': 100,
         '贷方金额': 0, '辅助核算维度': dimension, '凭证分录号': 1}
        for day, code, subject in [('2025-01-01', '1002', '银行存款'),
                                   ('2026-01-01', '1122', '应收账款'),
                                   ('2025-01-01', '1121', '应收票据')]
        for dimension in ('项目', '金融工具')])
    opening = journal.iloc[:2].rename(columns={'借方金额': '借方余额', '贷方金额': '贷方余额'})
    kept, rows, records, pending = choose_dimensions(opening, journal, cutoff=date(2025, 12, 31),
                                                      include_receivable_bills=False)
    assert len(kept) == 2 and len(rows) == 6 and not records and not pending
    *_, pending = choose_dimensions(opening, journal, cutoff=date(2025, 12, 31),
                                    include_receivable_bills=True)
    assert [item['科目名称'] for item in pending] == ['应收票据']


def test_原分录含未填类型的金额行先核实避免重复(tmp_path):
    config = setup(tmp_path, [
        (2, 原日, '记1', '1122', '应收账款', '客户甲', 100, 0, '销售', '客商', 1),
        (3, 原日, '记1', '1122', '应收账款', '项目甲', 100, 0, '销售', '', 1),
    ])
    preview = execute(config, inspect_only=True)
    assert preview['status'] == 'needs_dimension_decisions'
    config['dimension_choices'] = {preview['维度待选'][0]['选择编号']: '客商'}
    assert execute(config)['结果'][0]['借方余额'] == 100
