from datetime import date

import pandas as pd
import pytest
from openpyxl import load_workbook

from scripts.计算往来账龄 import execute
from tests.test_统一连续计龄 import 台账, 决定


def 分录(行, 日期, 凭证, 单位, 借, 贷, 摘要='', 科目='1122', 名称='应收账款'):
    return 行, date.fromisoformat(日期), 凭证, 科目, 名称, 单位, 借, 贷, 摘要


def 输入(tmp_path, 表, **参数):
    路径 = tmp_path / '原账.xlsx'
    表.to_excel(路径, index=False)
    return {'input': str(路径), 'output': str(tmp_path / '结果.xlsx'),
            'cutoffs': ['2025-12-31'], 'zero_opening': True, 'normalize_names': False, **参数}


def 导出(配置):
    预览 = execute(配置, inspect_only=True)
    assert 预览['status'] == 'ready' and not 预览['转移待复核']
    assert execute(配置)['status'] == 'complete'
    簿 = load_workbook(配置['output'], data_only=True, read_only=True)
    try:
        行 = iter(簿['账龄计算结果'].values)
        表头 = next(行)
        return {r[表头.index('明细名称')]: dict(zip(表头, r)) for r in 行 if r[表头.index('明细名称')]}
    finally:
        簿.close()


def test_重复发票只去掉共同部分(tmp_path):
    表 = 台账(*(分录(i, '2025-02-01', '记1', 单位, 金额, 0, 摘要)
               for i, (单位, 金额, 摘要) in enumerate([
                   ('甲', 80, '发票101'), ('乙', 100, '发票202'),
                   ('项目甲', 80, '发票101'), ('项目丙', 100, '发票303')], 2)))
    表['辅助核算维度'] = ['客商', '客商', '项目', '项目']
    行 = 导出(输入(tmp_path, 表))
    assert {k: v['期末余额'] for k, v in 行.items()} == {'甲': 80, '乙': 100, '项目丙': 100}


def 转户(跨日=True):
    摘要 = '将甲户余额转至乙户'
    return [分录(2, '2022-01-01', '原', '甲', 100, 0),
            分录(3, '2025-05-31', '转出', '甲', 0, 100, 摘要),
            分录(4, '2025-06-01' if 跨日 else '2025-05-31', '转入' if 跨日 else '转出', '乙', 100, 0, 摘要)]


def test_跨日明确转户无业务号也直接承接(tmp_path):
    行 = 导出(输入(tmp_path, 台账(*转户())))
    assert 行['乙']['3—4年'] == 100
    assert '期末在账100.00元' in 行['乙']['备注']


@pytest.mark.parametrize('转正式', [False, True])
def test_暂估冲回指定凭证时扣指定批次(tmp_path, 转正式):
    def 应付(i, 日期, 凭证, 金额, 摘要):
        return 分录(i, 日期, 凭证, '甲', 0, 金额, 摘要, '2202', '应付账款')
    明细 = [应付(2, '2022-01-01', '记-001', 100, '暂估入库'),
            应付(3, '2025-01-01', '记-002', 100, '暂估入库'),
            应付(4, '2025-06-01', '记-003', -100, '冲销25年1#002号凭证')]
    if 转正式:
        明细.append(应付(5, '2025-06-02', '记-004', 100, '正式入账'))
    配置 = 输入(tmp_path, 台账(*明细))
    行 = 导出(配置)
    assert 行['甲']['3—4年'] == 100
    if 转正式:
        簿 = load_workbook(配置['output'], data_only=True, read_only=True)
        try:
            记录 = iter(簿['连续计龄明细'].values)
            原日列 = next(记录).index('原始日期')
            assert next(记录)[原日列].date() == date(2025, 1, 1)
        finally:
            簿.close()


@pytest.mark.parametrize('顺序', [(4, 5, 6), (5, 6, 4)])
def test_分摊先预留丙指定的老款(tmp_path, 顺序):
    转移 = {4: 分录(4,'2025-06-01','转','甲',0,200), 5: 分录(5,'2025-06-01','转','乙',100,0),
            6: 分录(6,'2025-06-01','转','丙',100,0)}
    表 = 台账(分录(2,'2022-01-01','原1','甲',100,0), 分录(3,'2025-01-01','原2','甲',100,0),
              *(转移[i] for i in 顺序))
    表['票据号'] = ['', '', '关联票1', '关联票1', '关联票1']
    行 = 导出(输入(tmp_path, 表, transfer_decisions=[决定(4,5,100), 决定(4,6,100,原批次来源='2022-01-01')]))
    assert (行['乙']['1年以内'], 行['丙']['3—4年']) == (100, 100)


def test_同日跨凭证退票保留原行序(tmp_path):
    表 = 台账(分录(2,'2022-01-01','收票','甲',100,0,'商业承兑','1121','应收票据'),
              分录(3,'2025-06-01','退票','甲',0,100,'退票','1121','应收票据'),
              分录(4,'2025-06-01','转应收','甲',100,0,'转回应收'))
    表['票据号'] = ['票1','票1','']
    行 = 导出(输入(tmp_path, 表,bill_decisions=[{**决定(3,4,100),'连续计龄':True}]))
    assert 行['甲']['3—4年'] == 100 and '预览' not in 行['甲']['备注']


@pytest.mark.parametrize('票据', [False, True])
def test_同日跨凭证反序履行已有决定(tmp_path, 票据):
    科目 = ('1121', '应收票据') if 票据 else ('1122', '应收账款')
    转入户 = '甲' if 票据 else '乙'
    表 = 台账(分录(2, '2022-01-01', '原', '甲', 100, 0, '', *科目),
              分录(3, '2025-06-01', '转入', 转入户, 100, 0),
              分录(4, '2025-06-01', '转出', '甲', 0, 100, '', *科目))
    if 票据:
        表['票据号'] = ['票1', '', '票1']
        参数 = {'bill_decisions': [决定(4, 3, 100, 连续计龄=True)]}
    else:
        参数 = {'transfer_decisions': [决定(4, 3, 100, 顺序依据='转出登记后办理转入')]}
    配置 = 输入(tmp_path, 表, **参数)
    行 = 导出(配置)[转入户]
    assert (行['3—4年'], 行['1年以内'], 行['期末余额']) == (100, 0, 100)
    assert '预览' not in str(行['备注'])
    预览 = execute(配置, inspect_only=True)
    assert not 预览['转移待核实'] and 预览['转移统计']['模型实际复核组数'] == 0
    簿 = load_workbook(配置['output'], data_only=True, read_only=True)
    try:
        表名, 日期列 = ('票据连续计龄依据', '原始发生日期') if 票据 else ('连续计龄明细', '原始日期')
        明细 = iter(簿[表名].values)
        列名 = next(明细)
        记录, = [dict(zip(列名, r)) for r in 明细]
        金额列 = '承接金额' if 票据 else '期末在账金额'
        assert 记录[日期列].date() == date(2022, 1, 1) and 记录[金额列] == 100
        if 票据:
            assert 记录['票据号'] == '票1' and 记录['原账行号'] == '4 → 3'
    finally:
        簿.close()


def test_同日反序转户保留转出户先前的核销(tmp_path):
    表 = 台账(分录(2, '2022-01-01', '原', '甲', 100, 0),
              分录(3, '2025-06-01', '转入', '乙', 100, 0),
              分录(4, '2025-06-01', '收款', '甲', 0, 100, '银行收款'),
              分录(5, '2025-06-01', '新销', '甲', 100, 0, '销售'),
              分录(6, '2025-06-01', '转出', '甲', 0, 100))
    配置 = 输入(tmp_path, 表, transfer_decisions=[决定(6, 3, 100, 顺序依据='先收旧款，后将新销售款转给乙')])
    行 = 导出(配置)['乙']
    assert (行['1年以内'], 行['3—4年']) == (100, 0)
    assert '期末在账100.00元' in str(行['备注'])


def test_同日两笔转户先后互相矛盾仍提示核实(tmp_path):
    表 = 台账(分录(2, '2022-01-01', '原甲', '甲', 100, 0),
              分录(3, '2023-01-01', '原乙', '乙', 100, 0),
              分录(4, '2025-06-01', '乙入', '乙', 100, 0),
              分录(5, '2025-06-01', '甲入', '甲', 100, 0),
              分录(6, '2025-06-01', '甲出', '甲', 0, 100),
              分录(7, '2025-06-01', '乙出', '乙', 0, 100))
    决定组 = [决定(6, 4, 100, 顺序依据='甲出先于乙入'), 决定(7, 5, 100, 顺序依据='乙出先于甲入')]
    配置 = 输入(tmp_path, 表, transfer_decisions=决定组)
    预览 = execute(配置, inspect_only=True)
    assert len(预览['转移待核实']) == 2
    assert all('顺序' in 项['待核实原因'] for 项 in 预览['转移待核实'])


@pytest.mark.parametrize('启用票据', [False, True])
def test_有期初分档须统一校验期初日期(tmp_path, 启用票据):
    配置 = 输入(tmp_path, 台账(), opening_sheet='期初', zero_opening=False,
                include_receivable_bills=启用票据, opening_aging_columns=[{'lower':1825,'upper':9999,'column':'老款'}])
    with pd.ExcelWriter(配置['input'], mode='a', engine='openpyxl') as writer:
        pd.DataFrame([['1122','应收账款','甲',100,0,100]], columns=[
            '科目编码','科目名称','明细名称','借方余额','贷方余额','老款']).to_excel(writer,sheet_name='期初',index=False)
    with pytest.raises(ValueError, match='期初日期'):
        execute(配置, inspect_only=True)
    assert 导出({**配置,'opening_date':'2024-12-31'})['甲']['5年以上'] == 100


def test_自动确认的原事项可按编号冲回(tmp_path):
    表 = 台账(*转户(False), 分录(5,'2025-07-01','冲','乙',0,100,'冲回转移'),
              分录(6,'2025-07-01','冲','甲',100,0,'冲回转移'))
    行 = 导出(输入(tmp_path, 表,transfer_decisions=[决定(5,6,100,冲回原事项编号='往来:3:4:1')]))
    assert 行['甲']['3—4年'] == 100


@pytest.mark.parametrize('收款,待复核', [(100, False), (99, True)])
def test_只有仍然在账的疑点才送复核(tmp_path, 收款, 待复核):
    表 = 台账(分录(2,'2022-04-01','原','甲',100,0),
              分录(3,'2025-03-01','调','甲',0,100,'将甲户余额转至乙户'),
              分录(4,'2025-03-01','调','乙',100,0,'将甲户余额转至丙户','1221','其他应收款'),
              分录(5,'2025-03-25','收','乙',0,收款,'收到银行款','1221','其他应收款'),
              分录(6,'2025-12-01','新','乙',75,0,'新押金','1221','其他应收款'))
    配置 = 输入(tmp_path, 表,include_receivable_bills=False)
    assert bool(execute(配置, inspect_only=True)['转移待复核']) == 待复核
    if not 待复核:
        assert 导出(配置)['乙']['1年以内'] == 75


@pytest.mark.parametrize('摘要', ['甲转乙', '把甲的应收账款转入乙的应收账款'])
def test_两种常用转户表述直接承接(tmp_path, 摘要):
    表 = 台账(*转户())
    表.loc[[1, 2], '摘要'] = 摘要
    行 = 导出(输入(tmp_path, 表))
    assert 行['乙']['3—4年'] == 100


def test_跨日两票方向冲突且未结清须送复核(tmp_path):
    表 = 台账(*转户())
    表.loc[2, '摘要'] = '将甲户余额转至丙户'
    结果 = execute(输入(tmp_path, 表), inspect_only=True)
    assert 结果['status'] == 'needs_transfer_decisions'
    assert 结果['转移待复核'][0]['涉及原账行'] == [3, 4]


def test_附件明确写了不同的受让户须核实(tmp_path):
    表 = 台账(*转户())
    表['输入补充依据'] = ['', '', '将甲户余额转至丙户']
    结果 = execute(输入(tmp_path, 表), inspect_only=True)
    assert 结果['status'] == 'needs_transfer_decisions'


def test_同样摘要的前次转户已完成后下次可独立承接(tmp_path):
    表 = 台账(*转户(),
              分录(5,'2025-07-01','新原','甲',100,0,'销售'),
              分录(6,'2025-08-01','再转出','甲',0,100,'将甲户余额转至乙户'),
              分录(7,'2025-08-02','再转入','乙',100,0,'将甲户余额转至乙户'))
    行 = 导出(输入(tmp_path, 表))
    assert (行['乙']['3—4年'], 行['乙']['1年以内']) == (100, 100)


def test_同业务号同一份三方协议两行一致直接承接(tmp_path):
    表 = 台账(*转户())
    表['摘要'] = ''
    表['业务单号'] = ['', '合同8', '合同8']
    表['输入补充依据'] = ['', '三方协议附件一', '三方协议附件一']
    assert 导出(输入(tmp_path, 表))['乙']['3—4年'] == 100


def test_乙的疑点仍在时甲的全新款无待核实备注(tmp_path):
    表 = 台账(*转户(False), 分录(5,'2025-09-01','新','甲',75,0,'销售'))
    表.loc[2, '摘要'] = '将甲户余额转至丙户'
    配置 = 输入(tmp_path, 表)
    项, = execute(配置, inspect_only=True)['转移待复核']
    配置['transfer_review_notes'] = {项['候选编号']: {'依据':'两行受让户不同，仍待核实', '决定来源':'模型复核'}}
    行 = 导出(配置)
    assert '待核实' not in str(行['甲']['备注'])
    assert '待核实' in 行['乙']['备注']
