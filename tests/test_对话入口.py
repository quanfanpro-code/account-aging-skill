from datetime import date
import hashlib
import importlib.util
import json
from pathlib import Path
import shutil
import subprocess
import sys

import pandas as pd
import pytest
from openpyxl import load_workbook

ROOT=Path(__file__).resolve().parents[1]
spec=importlib.util.spec_from_file_location('aging_cli',ROOT/'scripts/计算往来账龄.py')
module=importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


def inputs(tmp_path,kind='商业承兑'):
    source=tmp_path/'账表.xlsx'
    journal=pd.DataFrame([
        [date(2023,1,1),'销售1','1122','应收账款','单位甲',100,0,'',''],
        [date(2023,1,1),'销售2','1122','应收账款','单位甲',100,0,'',''],
        [date(2025,6,1),'收票','1122','应收账款','单位甲',0,200,'',''],
        [date(2025,6,1),'收票','1121','应收票据','单位甲',200,0,kind,'票1'],
    ],columns=['日期','凭证号','科目编码','科目名称','明细名称','借方金额','贷方金额','票据类型','票据号'])
    journal.to_excel(source,index=False,sheet_name='序时账')
    config={'input':str(source),'journal_sheet':'序时账','zero_opening':True,
        'cutoffs':['2024-12-31','2025-12-31'],'output':str(tmp_path/'最终账龄.xlsx')}
    return config


def data(sheet):
    rows=list(sheet.values)
    return [dict(zip(rows[0][1:],row[1:])) for row in rows[1:]]


def test_真实多时点导出不误删同日同金额的两个余额层(tmp_path):
    config=inputs(tmp_path)
    original=hashlib.sha256(Path(config['input']).read_bytes()).digest()
    assert module.execute(config,inspect_only=True)['status']=='ready'
    assert not Path(config['output']).exists()
    result=module.execute(config)
    assert result['status']=='complete'
    book=load_workbook(config['output'],data_only=True)
    details=data(book['期末余额构成及账龄依据'])
    assert len(details)==4
    for cutoff,category in [('2024-12-31','应收账款'),('2025-12-31','应收票据')]:
        sheet=book[cutoff+'账龄结果']
        assert sheet.sheet_properties.tabColor.rgb=='000070C0'
        final=next(row for row in data(sheet) if row['科目名称']==category)
        layers=[row for row in details if str(row['截止日期'])[:10]==cutoff and row['科目名称']==category]
        assert len(layers)==2 and sum(row['金额'] for row in layers)==final['期末余额']==200
    assert all(s.sheet_properties.tabColor is None for s in book if not s.title.endswith('账龄结果'))
    policy=data(book['票据口径确认'])
    assert len(policy)==1 and policy[0]['单位']=='单位甲'
    assert policy[0]['金额']==200 and policy[0]['连续计龄'] is True
    book.close()
    assert hashlib.sha256(Path(config['input']).read_bytes()).digest()==original


def test_不明票据对话确认后才导出且保留依据(tmp_path):
    config=inputs(tmp_path,kind='银行承兑')
    response=module.execute(config,inspect_only=True)
    assert response['status']=='needs_bill_decisions'
    assert not Path(config['output']).exists()
    config['bill_decisions']=[{**response['票据确认'][0],'连续计龄':False,'依据':'原债权已终止确认，按已核实的会计政策自收票日计龄'}]
    assert module.execute(config)['status']=='complete'
    book=load_workbook(config['output'],data_only=True)
    row=next(row for row in data(book['2025-12-31账龄结果']) if row['科目名称']=='应收票据')
    assert row['1年以内']==200
    assert '已终止确认' in data(book['特殊事项'])[0]['处理依据']
    assert data(book['票据口径确认'])[0]['连续计龄'] is False
    book.close()


def test_无期初不能未经确认假定为零(tmp_path):
    config=inputs(tmp_path)
    config.pop('zero_opening')
    with pytest.raises(ValueError,match='确认历史完整'):
        module.execute(config,inspect_only=True)


def test_自包含目录搬移后仍可调用不依赖原项目(tmp_path):
    portable=tmp_path/'便携技能'
    shutil.copytree(ROOT,portable,ignore=shutil.ignore_patterns('.git','__pycache__','.pytest_cache'))
    config=inputs(tmp_path)
    params=tmp_path/'agent参数.json'
    params.write_text(json.dumps(config,ensure_ascii=False),encoding='utf-8')
    result=subprocess.run([sys.executable,'-X','utf8',str(portable/'scripts/计算往来账龄.py'),'calculate','--config',str(params)],
        cwd=tmp_path,capture_output=True,text=True,encoding='utf-8')
    assert result.returncode==0,result.stderr
    assert json.loads(result.stdout)['status']=='complete'
    assert Path(config['output']).is_file()


@pytest.mark.parametrize('字段', ['账套', '核算组织', '币种'])
def test_不同账簿或币种的期初和发生额不能合并(tmp_path, 字段):
    config = inputs(tmp_path)
    journal = pd.read_excel(config['input'], engine='openpyxl').iloc[:1].copy()
    journal[字段] = '甲'
    opening = pd.DataFrame([{'科目编码': '1122', '科目名称': '应收账款',
        '明细名称': '单位甲', '借方余额': 200, '贷方余额': 0, 字段: '乙'}])
    with pd.ExcelWriter(config['input']) as writer:
        journal.to_excel(writer, sheet_name='序时账', index=False)
        opening.to_excel(writer, sheet_name='期初', index=False)
    config.update(opening_sheet='期初', zero_opening=False, include_receivable_bills=False)
    with pytest.raises(ValueError, match=字段):
        module.execute(config, inspect_only=True)


def test_原账文本编号前导零和紧凑日期完整保留(tmp_path):
    config = inputs(tmp_path)
    journal = pd.read_excel(config['input'], engine='openpyxl').iloc[:2].copy()
    journal['日期'] = [20230101, 20251201]
    journal['票据号'] = ['001', '1']
    journal['凭证号'] = ['001', '1']
    journal.to_excel(config['input'], sheet_name='序时账', index=False)
    _, _, loaded = module.load_inputs(config)
    assert loaded['日期'].dt.date.tolist() == [date(2023, 1, 1), date(2025, 12, 1)]
    assert loaded['票据号'].tolist() == ['001', '1']
    assert loaded['凭证号'].tolist() == ['001', '1']


def test_采用现成名称时相似主体分别保留(tmp_path):
    config = inputs(tmp_path)
    journal = pd.read_excel(config['input'], engine='openpyxl').iloc[:2].copy()
    journal['明细名称'] = ['成都博立叶光学仪器有限公司', '成都傅立叶光学仪器有限公司']
    journal.to_excel(config['input'], sheet_name='序时账', index=False)
    config.update(normalize_names=False)
    preview = module.execute(config, inspect_only=True)
    assert preview['status'] == 'ready'
    assert preview['计算预览'][0]['最终分户数'] == 2


def test_本期预览不受以后才出现的暂估科目影响(tmp_path):
    config = inputs(tmp_path)
    journal = pd.read_excel(config['input'], engine='openpyxl').iloc[:2].copy()
    journal.loc[journal.index[1], ['日期','科目编码','科目名称']] = [pd.Timestamp('2026-01-10'), 2202, '应付账款-暂估']
    journal.to_excel(config['input'], sheet_name='序时账', index=False)
    config.update(cutoffs=['2024-12-31'], normalize_names=False)
    outcome = module.execute(config, inspect_only=True)
    assert outcome['status'] == 'ready'
    assert outcome['计算预览'][0]['借方余额'] == 100


def test_模型复核跨凭证按实际看过的两张凭证统计(tmp_path):
    from tests.test_统一连续计龄 import 台账, 原日, 转移日
    journal = 台账(
        (2, 原日, '初', '1122', '应收账款', '甲', 100, 0, ''),
        (3, 转移日, '记20', '1122', '应收账款', '甲', 0, 100, ''),
        (4, date(2025, 7, 1), '记30', '1221', '其他应收款', '乙', 100, 0, ''),
    )
    journal['业务单号'] = ['', '关联8', '关联8']
    journal.loc[1, '摘要'] = '三方协议的结算主体与实际入账不一致'
    config = inputs(tmp_path)
    journal.to_excel(config['input'], sheet_name='序时账', index=False)
    config.update(cutoffs=['2025-09-30', '2025-12-31'], normalize_names=False, include_receivable_bills=False)
    queue = module.execute(config, inspect_only=True)['转移待复核']
    assert len(queue) == 1
    config['transfer_review_notes'] = {queue[0]['候选编号']: {'决定来源': '模型复核', '依据': '已查两张凭证，缺少转让协议'}}
    overview = module.execute(config, inspect_only=True)
    assert overview['转移统计']['模型实际复核组数'] == 2
    assert overview['转移统计']['模型实际复核原账行数'] == 2
    assert overview['转移统计']['跨截止日复用次数'] == 1


def test_导出期间其他任务保存的同名文件保留原样(tmp_path, monkeypatch):
    config = inputs(tmp_path)
    output = Path(config['output'])
    original = module.make_excel

    def 同时另存(*args, **kwargs):
        output.write_bytes(b'previously saved')
        return original(*args, **kwargs)

    monkeypatch.setattr(module, 'make_excel', 同时另存)
    with pytest.raises(ValueError, match='已存在'):
        module.execute(config)
    assert output.read_bytes() == b'previously saved'
