from openpyxl import load_workbook

from scripts.计算往来账龄 import execute
from tests.test_统一连续计龄 import 台账, 决定, 原日, 转移日


def test_缺少暂估原款的部分保留待核实且不计历史承接(tmp_path):
    book = 台账(
        (2, 原日, '原1', '2202', '应付账款', '青川材料', 0, 60, '暂估采购'),
        (3, 转移日, '冲1', '2202', '应付账款', '青川材料', 100, 0, '冲回暂估'),
        (4, 转移日.replace(day=2), '票1', '2202', '应付账款', '青川材料', 0, 100, '正式入账'),
    )
    src, out = tmp_path / '暂估原账.xlsx', tmp_path / '暂估待核实.xlsx'
    book.to_excel(src, index=False)
    execute({'input': str(src), 'output': str(out), 'cutoffs': ['2025-12-31'],
             'zero_opening': True, 'normalize_names': False})
    workbook = load_workbook(out, read_only=True, data_only=True)
    try:
        rows = workbook['连续计龄明细'].values
        header = next(rows)
        items = [dict(zip(header, row)) for row in rows]
        assert sum(item['历史承接发生额'] for item in items) == 60
        pending, = [item for item in items if item['待核实金额']]
        assert (pending['期末状态'], pending['待核实金额']) == ('原款批次待核实', 40)
        assert all(pending[key] == 0 for key in ('期末在账金额', '已核销金额', '已冲回金额', '期末对抵金额'))
        internal = workbook['内部转科目记录'].values
        names = next(internal)
        matched, = (dict(zip(names, row)) for row in internal)
        assert (matched['承接金额'], matched['待核实金额']) == (60, 40)
    finally:
        workbook.close()


def test_最终账龄分档差一分钱即拒绝导出():
    import pytest
    from src.core.models import AgingResult
    from src.core.report import ReportGenerator

    result = AgingResult('1122', '应收账款', '青川材料', 'debit', 0, 0.05, 0, 0.05,
                         bucket_totals=[0.06])
    with pytest.raises(ValueError, match='最终账龄分档'):
        ReportGenerator().build_frames([result], {'buckets': [(0, 9999)]})


def test_同一转移的两个原批次分别追踪收款冲回和对抵(tmp_path):
    from datetime import date

    book = 台账(
        (2, date(2020, 1, 1), '原1', '1122', '应收账款', '青川材料', 60, 0, ''),
        (3, date(2021, 1, 1), '原2', '1122', '应收账款', '青川材料', 40, 0, ''),
        (4, date(2025, 1, 1), '转1', '1122', '应收账款', '青川材料', 0, 100, ''),
        (5, date(2025, 1, 1), '转1', '1122', '应收账款', '浙北运输', 100, 0, ''),
        (6, date(2025, 1, 2), '收1', '1122', '应收账款', '浙北运输', 0, 75, '银行收款'),
        (7, date(2025, 1, 3), '冲1', '1122', '应收账款', '浙北运输', 0, 15, ''),
        (8, date(2025, 1, 3), '冲1', '1122', '应收账款', '青川材料', 15, 0, ''),
        (9, date(2025, 1, 4), '预1', '2203', '预收账款', '浙北运输', 0, 10, ''),
    )
    src, out = tmp_path / '收款冲回.xlsx', tmp_path / '期末去向.xlsx'
    book.to_excel(src, index=False)
    config = {'input': str(src), 'output': str(out), 'cutoffs': ['2025-12-31'],
              'zero_opening': True, 'normalize_names': False,
              'transfer_decisions': [决定(4, 5, 100, 事项编号='原转移'),
                                     决定(7, 8, 15, 事项编号='部分冲回', 冲回原事项编号='原转移')]}
    assert execute(config)['status'] == 'complete'
    workbook = load_workbook(out, read_only=True, data_only=True)
    try:
        rows = workbook['连续计龄明细'].values
        header = next(rows)
        items = [dict(zip(header, row)) for row in rows]
        original = {item['历史承接发生额']: item for item in items if item['事项编号'] == '原转移'}
        assert original[60]['期末状态'] == '已核销'
        assert [(original[amount]['已核销金额'], original[amount]['已冲回金额'],
                 original[amount]['期末对抵金额'], original[amount]['期末在账金额'])
                for amount in (60, 40)] == [(60, 0, 0, 0), (15, 15, 10, 0)]
    finally:
        workbook.close()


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


def test_上游待核实批次转给第三户时工作簿同步提示预览(tmp_path):
    book = 台账(
        (2, 原日, '原1', '1122', '应收账款', '青川材料', 100, 0, ''),
        (3, 转移日, '转1', '1122', '应收账款', '青川材料', 0, 100, ''),
        (4, 转移日, '转1', '1122', '应收账款', '浙北运输', 100, 0, ''),
        (5, 转移日.replace(day=2), '转2', '1122', '应收账款', '浙北运输', 0, 100, ''),
        (6, 转移日.replace(day=2), '转2', '1122', '应收账款', '宁波仓储', 100, 0, ''),
        (7, 原日, '原2', '1122', '应收账款', '南山机械', 60, 0, ''),
    )
    book.loc[[1, 2], '对方科目'] = '应收账款'
    src, out = tmp_path / '上游待核实.xlsx', tmp_path / '下游列示.xlsx'
    book.to_excel(src, index=False)
    config = {'input': str(src), 'output': str(out), 'cutoffs': ['2025-12-31'],
              'zero_opening': True, 'normalize_names': False,
              'transfer_decisions': [决定(5, 6, 100)]}
    execute(config)
    workbook = load_workbook(out, read_only=True, data_only=True)
    try:
        rows = workbook['账龄计算结果'].values
        head = next(rows)
        notes = {row[head.index('明细名称')]: row[head.index('备注')] or '' for row in rows}
        assert '【预览】' in notes['宁波仓储']
        assert '【预览】' not in notes['南山机械']
    finally:
        workbook.close()


def test_方向与分录冲突才送模型_金额相同的普通分录不送(tmp_path):
    book = 台账(
        (2, 原日, '初01', '1122', '应收账款', '青川材料', 100, 0, ''),
        (3, 转移日, '转01', '1122', '应收账款', '青川材料', 0, 40, '将青川材料户余额转至南山机械户'),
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
    assert len(preview['转移待复核']) == 1 and not preview['转移待核实']
    config['transfer_decisions'] = [决定(3, 4, 40, 决定来源='模型复核')]
    preview = execute(config, inspect_only=True)
    assert preview['status'] == 'ready'
    assert preview['转移统计']['模型实际复核组数'] == 1
    assert preview['转移统计']['模型实际复核原账行数'] == 2


def test_确有转移疑点但期末已结清不送模型(tmp_path):
    book = 台账(
        (2, 原日, '初', '1122', '应收账款', '甲', 100, 0, ''),
        (3, 转移日, '转', '1122', '应收账款', '甲', 0, 100, '债权转让协议尚待核对'),
        (4, 转移日, '转', '1221', '其他应收款', '乙', 100, 0, '结算主体变更'),
        (5, 转移日.replace(day=3), '收', '1221', '其他应收款', '乙', 0, 100, '收回欠款'),
    )
    path = tmp_path / '原账.xlsx'
    book.to_excel(path, index=False)
    config = {'input': str(path), 'cutoffs': [str(转移日)], 'zero_opening': True, 'normalize_names': False}
    assert execute(config, inspect_only=True)['status'] == 'needs_transfer_decisions'
    config['cutoffs'] = ['2025-12-31']
    preview = execute(config, inspect_only=True)
    assert preview['status'] == 'ready' and not preview['转移待复核']
