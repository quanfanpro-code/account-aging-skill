import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from src.core.科目范围 import suspect_subjects, apply_subject_scope


def journal_frame(codes, names, units, debits, credits):
    return pd.DataFrame({'科目编码': codes, '科目名称': names, '明细名称': units,
                         '借方金额': debits, '贷方金额': credits})


def opening_frame(codes, names, units, debits, credits):
    return pd.DataFrame({'科目编码': codes, '科目名称': names, '明细名称': units,
                         '借方余额': debits, '贷方余额': credits})


def test_关键词命中非标一级科目():
    opening = opening_frame(['122202'], ['内部往来_小集团'], ['甲公司'], [0.0], [0.0])
    journal = journal_frame(['122202', '122202', '1002'], ['内部往来_小集团', '内部往来_小集团', '银行存款'],
                            ['甲公司', '甲公司', '工行'], [100.0, 0.0, 0.0], [0.0, 100.0, 50.0])
    suspects = suspect_subjects(opening, journal)
    assert [item['一级编码'] for item in suspects] == ['1222']
    assert suspects[0]['依据'] == '科目名称含往来性质字样'
    assert suspects[0]['涉及行数'] == 3


def test_期初借贷双向余额命中():
    opening = opening_frame(['1905', '1905'], ['待处理财产损溢'] * 2, ['甲', '乙'], [50.0, 0.0], [0.0, 30.0])
    journal = journal_frame(['1905'], ['待处理财产损溢'], ['甲'], [0.0], [0.0])
    suspects = suspect_subjects(opening, journal)
    assert [item['一级编码'] for item in suspects] == ['1905']
    assert suspects[0]['依据'] == '同一一级科目期初借贷双方均有余额'
    assert suspects[0]['期初借方余额'] == 50.0 and suspects[0]['期初贷方余额'] == 30.0


def test_八类票据坏账暂估与空编码不入选():
    opening = opening_frame([], [], [], [], [])
    journal = journal_frame(['122101', '1121', '122101', '140501', ''],
                            ['单位（含个人）', '应收票据', '坏账准备', '暂估应付账款', ''],
                            ['甲', '甲', '', '乙', ''], [10.0, 10.0, 0.0, 0.0, 1.0], [0.0, 0.0, 5.0, 0.0, 0.0])
    assert suspect_subjects(opening, journal) == []


def test_名称仅含暂估但无类别模式时列为疑似():
    opening = opening_frame([], [], [], [], [])
    journal = journal_frame(['140501'], ['暂估_材料'], ['乙'], [0.0], [1.0])
    suspects = suspect_subjects(opening, journal)
    assert [item['一级编码'] for item in suspects] == ['1405']
    assert suspects[0]['依据'] == '科目名称含往来性质字样'


def test_单侧余额且无关键词不入选():
    opening = opening_frame(['2211'], ['应付职工薪酬'], ['工资'], [0.0], [80.0])
    journal = journal_frame(['2211'], ['应付职工薪酬'], ['工资'], [0.0], [10.0])
    assert suspect_subjects(opening, journal) == []


def test_改名后归类为声明类别并保留原名称():
    journal = journal_frame(['122202', '122202'], ['内部往来_小集团', '内部往来_大集团'],
                            ['甲公司', '交子金控'], [100.0, 0.0], [0.0, 200.0])
    opening = opening_frame(['122202'], ['内部往来_小集团'], ['乙公司'], [0.0], [50.0])
    config = {'subject_scope': [{'一级编码': '1222', '类别': '其他应收款', '依据': '客户确认纳入'}]}
    apply_subject_scope(journal, opening, config)
    assert set(journal['科目名称']) == {'其他应收款'}
    assert list(journal['原科目名称']) == ['内部往来_小集团', '内部往来_大集团']
    assert list(opening['科目名称']) == ['其他应收款']
    assert list(opening['原科目名称']) == ['内部往来_小集团']
    # 科目编码原值不动，靠导出的原科目编码列回查
    assert list(journal['科目编码']) == ['122202', '122202']


def test_八类前缀声明被拒绝():
    journal = journal_frame(['224101'], ['单位（含个人）'], ['甲'], [10.0], [0.0])
    opening = opening_frame([], [], [], [], [])
    config = {'subject_scope': [{'一级编码': '2241', '类别': '应付账款', '依据': '误报测试'}]}
    try:
        apply_subject_scope(journal, opening, config)
        assert False, '应报错'
    except ValueError as error:
        assert '八类' in str(error)
    # 原数据不变
    assert list(journal['科目名称']) == ['单位（含个人）']


def test_非法类别报错():
    journal = journal_frame(['122202'], ['内部往来_小集团'], ['甲'], [1.0], [0.0])
    opening = opening_frame([], [], [], [], [])
    config = {'subject_scope': [{'一级编码': '1222', '类别': '其他往来款', '依据': '笔误'}]}
    try:
        apply_subject_scope(journal, opening, config)
        assert False, '应报错'
    except ValueError as error:
        assert '八类' in str(error)
