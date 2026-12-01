from openpyxl import load_workbook

from scripts.计算往来账龄 import execute
from tests.test_统一连续计龄 import 台账, 原日


def setup(tmp_path, rows):
    journal = 台账(*(r[:9] for r in rows))
    journal['辅助核算维度'] = [r[9] for r in rows]
    journal['凭证分录号'] = [r[10] for r in rows]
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
