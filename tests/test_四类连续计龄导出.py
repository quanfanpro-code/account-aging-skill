from openpyxl import load_workbook

from scripts.计算往来账龄 import execute
from tests.test_统一连续计龄 import 台账, 决定, 原日, 转移日


def test_实际工作簿四类标注且同批余额只算一次(tmp_path):
    same = '宁波仓储'
    book = 台账(
        (2, 原日, '初01', '2202', '应付账款', '青川材料', 0, 40, '暂估采购'),
        (3, 转移日, '暂01', '2202', '应付账款', '青川材料', 40, 0, '冲暂估'),
        (4, 转移日, '暂01', '2202', '应付账款', '青川材料', 0, 40, '正式入账'),
        (5, 转移日.replace(day=2), '转01', '2202', '应付账款', '青川材料', 40, 0, ''),
        (6, 转移日.replace(day=2), '转01', '2202', '应付账款', '浙北运输', 0, 40, ''),
        (7, 原日, '初02', '1122', '应收账款', same, 60, 0, ''),
        (8, 转移日, '转02', '1122', '应收账款', same, 0, 60, ''),
        (9, 转移日, '转02', '1221', '其他应收款', same, 60, 0, ''),
        (10, 原日, '初03', '1122', '应收账款', '南山机械', 100, 0, ''),
        (11, 转移日, '票01', '1122', '应收账款', '南山机械', 0, 100, '商业承兑'),
        (12, 转移日, '票01', '1121', '应收票据', '南山机械', 100, 0, '商业承兑'),
    )
    source, output = tmp_path / '原账.xlsx', tmp_path / '结果.xlsx'
    book.to_excel(source, index=False)
    config = {'input': str(source), 'output': str(output), 'cutoffs': ['2025-12-31'],
              'zero_opening': True, 'normalize_names': False,
              'transfer_decisions': [决定(5, 6, 40), 决定(8, 9, 60)]}
    assert execute(config)['status'] == 'complete'
    workbook = load_workbook(output, read_only=True, data_only=True)
    try:
        rows = list(workbook['账龄计算结果'].values)
        单位列, 备注列 = rows[0].index('明细名称'), rows[0].index('备注')
        remarks = {r[单位列]: r[备注列] for r in rows[1:] if r[单位列]}
        assert '暂估转正式' in remarks['浙北运输']
        assert '跨单位转移' in remarks['浙北运输']
        assert '期末在账40.00元' in remarks['浙北运输']
        assert '80.00元' not in remarks['浙北运输']
        assert '同单位跨科目转移' in remarks[same]
        assert '应收账款与应收票据互转' in remarks['南山机械']
        assert '连续计龄明细' in workbook.sheetnames
        assert '票据口径确认' in workbook.sheetnames
    finally:
        workbook.close()


def test_有线索交模型但空白只列待核实(tmp_path):
    book = 台账(
        (2, 原日, '初01', '1122', '应收账款', '青川材料', 100, 0, ''),
        (3, 转移日, '转01', '1122', '应收账款', '青川材料', 0, 40, '结算主体变更附件第8号'),
        (4, 转移日, '转01', '1221', '其他应收款', '浙北运输', 40, 0, ''),
        (5, 转移日.replace(day=2), '转02', '1122', '应收账款', '青川材料', 0, 60, ''),
        (6, 转移日.replace(day=2), '转02', '1221', '其他应收款', '宁波仓储', 60, 0, ''),
    )
    source = tmp_path / '原账.xlsx'
    book.to_excel(source, index=False)
    config = {'input': str(source), 'cutoffs': ['2025-12-31'], 'zero_opening': True,
              'normalize_names': False, 'include_receivable_bills': False}
    preview = execute(config, inspect_only=True)
    assert preview['status'] == 'needs_transfer_decisions'
    assert len(preview['转移待复核']) == len(preview['转移待核实']) == 1
    config['transfer_decisions'] = [决定(3, 4, 40, 决定来源='模型复核')]
    preview = execute(config, inspect_only=True)
    assert preview['status'] == 'ready'
    assert preview['转移统计']['模型实际复核组数'] == 1
    assert preview['转移统计']['模型实际复核原账行数'] == 2
