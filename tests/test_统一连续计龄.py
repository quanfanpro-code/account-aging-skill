from datetime import date

import pandas as pd
import pytest

from src.core.workflow import AgingWorkflow


原日 = date(2023, 6, 1)
转移日 = date(2025, 6, 1)
截止日 = date(2025, 12, 31)
期初 = pd.DataFrame(columns=['科目编码', '科目名称', '明细名称', '借方余额', '贷方余额'])


def 台账(*分录):
    return pd.DataFrame(分录, columns=[
        '原账行号', '日期', '凭证号', '科目编码', '科目名称', '明细名称',
        '借方金额', '贷方金额', '摘要',
    ])


def 决定(转出, 转入, 金额, **额外):
    return {'转出行': 转出, '转入行': 转入, '金额': 金额,
            '依据': '已核实原凭证及对应转移附件为同一笔款', **额外}


def 计算(分录, 指令=(), *, date_at=截止日, bills=False):
    flow = AgingWorkflow(date_at, [(0, 365), (366, 730), (731, 9999)])
    result = flow.run(期初, 分录, include_receivable_bills=bills, transfer_decisions=指令)
    return flow, {(r.detail_name, r.subject_name): r for r in result}


@pytest.mark.parametrize('bills', [False, True])
@pytest.mark.parametrize('target_code,target_name', [('1122', '应收账款'), ('1221', '其他应收款')])
def test_跨单位转移保留原账龄且票据开关不覆盖(bills, target_code, target_name):
    分录 = 台账(
        (2, 原日, '初01', '1122', '应收账款', '甲方公司', 100, 0, ''),
        (3, 转移日, '转01', '1122', '应收账款', '甲方公司', 0, 60, ''),
        (4, 转移日, '转01', target_code, target_name, '乙方公司', 60, 0, ''),
    )
    _, 结果 = 计算(分录, [决定(3, 4, 60)], bills=bills)
    assert 结果['甲方公司', '应收账款'].closing_balance == 40
    目标 = 结果['乙方公司', target_name]
    assert [(e.source_date, e.amount) for e in 目标.entries] == [(原日, 60)]


def test_贷方应收实际转预收仍保留贷方原款():
    分录 = 台账(
        (2, 原日, '初01', '1122', '应收账款', '甲方公司', 0, 100, ''),
        (3, 转移日, '转01', '1122', '应收账款', '甲方公司', 100, 0, ''),
        (4, 转移日, '转01', '2203', '预收账款', '甲方公司', 0, 100, ''),
    )
    _, 结果 = 计算(分录, [决定(3, 4, 100)])
    assert [(e.source_date, e.amount) for e in 结果['甲方公司', '预收账款'].entries] == [(原日, 100)]


def test_跨日转移在各自记账日生效():
    分录 = 台账(
        (2, 原日, '初01', '1122', '应收账款', '甲方公司', 100, 0, ''),
        (3, 转移日, '转01', '1122', '应收账款', '甲方公司', 0, 60, ''),
        (4, date(2025, 7, 1), '转02', '1221', '其他应收款', '乙方公司', 60, 0, ''),
    )
    _, 中间 = 计算(分录, [决定(3, 4, 60)], date_at=转移日)
    assert set(中间) == {('甲方公司', '应收账款')}
    assert 中间['甲方公司', '应收账款'].closing_balance == 40
    _, 最终 = 计算(分录, [决定(3, 4, 60)])
    assert 最终['乙方公司', '其他应收款'].entries[0].source_date == 原日


def test_反向冲回只撤回原事项而不动目标自有旧款():
    自有日期 = date(2019, 1, 1)
    冲回日 = date(2025, 7, 1)
    分录 = 台账(
        (2, 自有日期, '初01', '1122', '应收账款', '乙方公司', 100, 0, ''),
        (3, 原日, '初02', '1122', '应收账款', '甲方公司', 100, 0, ''),
        (4, 转移日, '转01', '1122', '应收账款', '甲方公司', 0, 100, ''),
        (5, 转移日, '转01', '1122', '应收账款', '乙方公司', 100, 0, ''),
        (6, 冲回日, '转02', '1122', '应收账款', '乙方公司', 0, 100, ''),
        (7, 冲回日, '转02', '1122', '应收账款', '甲方公司', 100, 0, ''),
    )
    _, 结果 = 计算(分录, [决定(4, 5, 100, 事项编号='原转01'), 决定(6, 7, 100, 冲回原事项编号='原转01')])
    assert [(e.source_date, e.amount) for e in 结果['乙方公司', '应收账款'].entries] == [(自有日期, 100)]
    assert 结果['甲方公司', '应收账款'].entries[0].source_date == 原日

def test_同日明确记账顺序优先于表格行序():
    分录 = 台账(
        (2, 原日, '初01', '1122', '应收账款', '甲方公司', 100, 0, ''),
        (3, 转移日, '转01', '1122', '应收账款', '甲方公司', 0, 100, ''),
        (4, 转移日, '转01', '1122', '应收账款', '乙方公司', 100, 0, ''),
        (5, 转移日, '新01', '1122', '应收账款', '乙方公司', 50, 0, ''),
        (6, 转移日, '收01', '1122', '应收账款', '乙方公司', 0, 120, ''),
    )
    分录['记账顺序'] = [1, 13, 13, 11, 12]
    _, 结果 = 计算(分录, [决定(3, 4, 100)])
    assert [(e.source_date, e.amount) for e in 结果['乙方公司','应收账款'].entries] == [(原日, 30)]


def test_冲回不得改挂第三方():
    冲回日 = date(2025, 7, 1)
    分录 = 台账(
        (2, 原日, '初01', '1122', '应收账款', '甲方公司', 100, 0, ''),
        (3, 转移日, '转01', '1122', '应收账款', '甲方公司', 0, 100, ''),
        (4, 转移日, '转01', '1122', '应收账款', '乙方公司', 100, 0, ''),
        (5, 冲回日, '转02', '1122', '应收账款', '乙方公司', 0, 100, ''),
        (6, 冲回日, '转02', '1122', '应收账款', '丙方公司', 100, 0, ''),
    )
    with pytest.raises(ValueError, match='冲回'):
        计算(分录, [决定(3, 4, 100, 事项编号='原转01'), 决定(5, 6, 100, 冲回原事项编号='原转01')])


@pytest.mark.parametrize('首笔,次笔', [(40, 60), (50, 50)])
def test_同对分录允许分别指定两笔原款(首笔, 次笔):
    分录 = 台账(
        (2, 原日, '初1', '1122', '应收账款', '甲', 80, 0, ''),
        (3, 原日.replace(month=7), '初2', '1122', '应收账款', '甲', 60, 0, ''),
        (4, 转移日, '转', '1122', '应收账款', '甲', 0, 100, ''),
        (5, 转移日, '转', '1122', '应收账款', '乙', 100, 0, ''),
    )
    flow, results = 计算(分录, [决定(4, 5, 首笔, 原批次来源='分录:2:1'),
                              决定(4, 5, 次笔, 原批次来源='分录:3:1')])
    assert len({r['事项编号'] for r in flow.continuity_records}) == 2
    assert {r['事项编号'] for r in flow.transfer_review['本地确认']} == {r['事项编号'] for r in flow.continuity_records}
    assert {e.source_date: e.amount for e in results['乙', '应收账款'].entries} == {
        原日: 首笔, 原日.replace(month=7): 次笔}


def test_无凭证号同日另有收款且顺序不明需要核实():
    分录 = 台账(
        (2, 原日, '初1', '1122', '应收账款', '甲', 50, 0, ''),
        (3, 原日.replace(month=7), '初2', '1122', '应收账款', '甲', 100, 0, ''),
        (4, 转移日, '', '1122', '应收账款', '甲', 0, 50, '收到货款'),
        (5, 转移日, '', '1122', '应收账款', '甲', 0, 100, ''),
        (6, 转移日, '', '1122', '应收账款', '乙', 100, 0, ''),
    )
    flow, _ = 计算(分录, [决定(5, 6, 100)])
    assert not flow.continuity_records
    assert any('顺序' in item['待核实原因'] for item in flow.transfer_review['待核实'])


@pytest.mark.parametrize('方向', ['借方', '贷方'])
def test_八类在同一笔权利义务下可作来源或目标(方向):
    from src.core.current_accounts import ACCOUNT_RULES

    a, b = (100, 0) if 方向 == '借方' else (0, 100)
    from itertools import permutations

    for (source_name, source_code, _), (target_name, target_code, _) in permutations(ACCOUNT_RULES, 2):
        账户 = 台账(
            (2, 原日, '初01', source_code, source_name, '甲方公司', a, b, ''),
            (3, 转移日, '转01', source_code, source_name, '甲方公司', b, a, ''),
            (4, 转移日, '转01', target_code, target_name, '甲方公司', a, b, ''),
        )
        flow, _ = 计算(账户, [决定(3, 4, 100)])
        assert flow.continuity_records[0]['原始日期'] == 原日
        assert flow.continuity_records[0]['转入科目'] == target_name
