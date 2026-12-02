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


# ---- 入口集成（沿用 test_对话入口 的 tmp_path+xlsx 风格） ----

def build_input(tmp_path):
    from datetime import date
    source = tmp_path / '账表.xlsx'
    journal = pd.DataFrame([
        [date(2024, 3, 1), '5', '122202', '内部往来_小集团', '城东物业', 1000, 0],
        [date(2024, 3, 1), '6', '1122', '应收账款', '远大商贸', 0, 500],
    ], columns=['日期', '凭证号', '科目编码', '科目名称', '明细名称', '借方金额', '贷方金额'])
    journal.to_excel(source, index=False, sheet_name='序时账')
    opening = pd.DataFrame([
        ['122202', '内部往来_小集团', '远大商贸', 0, 300],
    ], columns=['科目编码', '科目名称', '明细名称', '借方余额', '贷方余额'])
    with pd.ExcelWriter(source, mode='a', engine='openpyxl') as writer:
        opening.to_excel(writer, sheet_name='期初', index=False)
    return {'input': str(source), 'journal_sheet': '序时账', 'opening_sheet': '期初',
            'opening_date': '2024-01-01', 'cutoffs': ['2024-12-31'], 'output': str(tmp_path / '账龄.xlsx')}


def _entry_module():
    import importlib.util
    spec = importlib.util.spec_from_file_location('aging_cli', Path(__file__).resolve().parents[1] / 'scripts/计算往来账龄.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_未确认时返回疑似科目清单(tmp_path):
    module = _entry_module()
    config = build_input(tmp_path)
    result = module.execute(config, inspect_only=True)
    assert result['status'] == 'needs_subject_confirmation'
    assert [item['一级编码'] for item in result['疑似往来科目']] == ['1222']
    assert '往来' in result['疑似往来科目'][0]['依据']


def test_确认纳入后并入声明类别并披露(tmp_path):
    from openpyxl import load_workbook
    module = _entry_module()
    config = build_input(tmp_path)
    config['subject_scope'] = [{'一级编码': '1222', '类别': '其他应收款', '依据': '客户确认纳入'}]
    assert module.execute(config, inspect_only=True)['status'] == 'ready'
    result = module.execute(config)
    assert result['status'] == 'complete'
    book = load_workbook(config['output'], data_only=True)
    rows = list(book['账龄计算结果'].values)
    header = list(rows[0])
    unit_col, subject_col = header.index('明细名称'), header.index('科目名称')
    assert any(row[subject_col] == '其他应收款' and row[unit_col] == '城东物业' for row in rows[1:])
    # 远大商贸两笔均为贷方余额（应收贷500+内部往来期初贷300），按反向余额重分类列示到负债方
    cat_col = header.index('列示类别'); end_col = header.index('期末余额')
    liability = [row for row in rows[1:] if row[unit_col] == '远大商贸']
    assert liability and all(row[cat_col] == '负债' for row in liability), liability
    assert abs(sum(float(row[end_col] or 0) for row in liability) - 800) < 0.01
    params = {row[2]: row[3] for row in list(book['参数说明'].values)[1:] if row[2]}
    assert params['凭证唯一标识'].startswith('凭证唯一标识=年份-期间')
    assert '1222' in params['往来科目范围'] and '其他应收款' in params['往来科目范围']
    book.close()


def test_确认不纳入后不再询问(tmp_path):
    module = _entry_module()
    config = build_input(tmp_path)
    config['subject_scope_reviewed'] = True
    result = module.execute(config, inspect_only=True)
    assert result['status'] != 'needs_subject_confirmation'
