"""在进入名称归一前，选择同一笔款重复登记的辅助核算维度。"""
from collections import defaultdict
import json
import unicodedata

from src.core.receivable_bills import money, text
from src.core.往来转移识别 import context, row_id


DIMENSION_FIELDS = ('辅助核算维度', '核算维度', '辅助核算类型', '辅助核算类别', '维度类型')
ENTRY_FIELDS = ('凭证分录号', '分录号', '分录行号', '凭证行号', '业务分录编号', '分录ID')
CUSTOMER_DIMENSIONS = {'客商', '往来单位', '客户', '供应商', '客户/供应商', '客户供应商', '客商核算', '客商档案', '客户档案', '供应商档案', '客商维度'}


def _dimension(value):
    return ''.join(unicodedata.normalize('NFKC', text(value)).split())


def _amounts(rows, columns):
    totals = [0, 0, 0, 0]
    for _, row in rows:
        for index, name in enumerate(columns):
            amount = money(row.get(name))
            if amount >= 0:
                totals[index * 2] += amount
            else:
                totals[index * 2 + 1] += -amount
    return tuple(totals)


def _groups(frame, column, kind):
    groups = defaultdict(lambda: defaultdict(list))
    for position, row in enumerate(frame.to_dict('records')):
        dimension = _dimension(row.get(column))
        if not dimension:
            continue
        subject = (text(row.get('科目编码')), text(row.get('科目名称')))
        reference = ('', '', '', '')
        reliable = True
        if kind == '序时账':
            locator = next((text(row.get(name)) for name in ENTRY_FIELDS if text(row.get(name))), '')
            day = text(row.get('日期'))
            voucher = text(row.get('凭证号'))
            reliable = bool(voucher or locator)
            reference = (day, text(row.get('凭证字')), voucher, locator or text(row.get('业务单号')))
        groups[(context(row), subject, reference, reliable)][dimension].append((position, row))
    return groups


def choose_dimensions(opening, journal, choices=None):
    """返回各自保留行、维度留痕和需要用户确定的选择项。"""
    applied = []
    pending = {}
    outputs = []
    choices = choices or {}
    for table, kind, columns in ((opening, '期初', ('借方余额', '贷方余额')),
                                 (journal, '序时账', ('借方金额', '贷方金额'))):
        field = next((name for name in DIMENSION_FIELDS if name in table.columns), None)
        if field is None or table.empty:
            outputs.append(table)
            continue
        discarded = set()
        for (scope, subject, reference, reliable), dimensions in _groups(table, field, kind).items():
            if len(dimensions) < 2:
                continue
            amounts = {name: _amounts(rows, columns) for name, rows in dimensions.items()}
            agreeing = len(set(amounts.values())) == 1
            if agreeing and not any(next(iter(amounts.values()))):
                continue
            names = sorted(dimensions)
            key = json.dumps([kind, *scope, *subject, names, agreeing, reliable],
                             ensure_ascii=False, separators=(',', ':'))
            priority = ['客商'] if '客商' in dimensions else sorted(CUSTOMER_DIMENSIONS.intersection(dimensions))
            memos = {
                frozenset(value for _, row in rows if (value := text(row.get('摘要'))))
                for rows in dimensions.values()
            } - {frozenset()}
            memo_conflict = kind == '序时账' and not reference[3] and len(memos) > 1
            if memo_conflict:
                key = json.dumps([key, '摘要冲突'], ensure_ascii=False)
            automatic = agreeing and reliable and not memo_conflict and len(priority) == 1
            chosen = priority[0] if automatic else choices.get(key)
            reason = ('同一凭证或科目的各维度借贷金额完全一致' if agreeing
                      else '同一范围的各维度借贷金额不同，须核实取数口径')
            if not reliable:
                reason += '，缺少可定位的凭证或分录标识'
            if memo_conflict:
                reason += '，摘要指向不同业务，须核实原分录'
            detail = {}
            for label, rows in dimensions.items():
                detail[label] = '、'.join(str(row_id(row.get('原账行号'), position + 2)) for position, row in rows)
            if chosen is None:
                item = pending.setdefault(key, {'选择编号': key, '来源': kind, '科目编码': subject[0],
                    '科目名称': subject[1], '账套': scope[0], '原因': reason, '涉及组数': 0,
                    '示例': [],
                    '可选维度': [{'维度': name, '借方合计': 0, '贷方合计': 0} for name in names]})
                item['涉及组数'] += 1
                if len(item['示例']) < 3:
                    item['示例'].append({'凭证号': reference[2], '分录号': reference[3], '维度原账行': detail})
                for option in item['可选维度']:
                    debit, debit_red, credit, credit_red = amounts[option['维度']]
                    option['借方合计'] = round(option['借方合计'] + (debit - debit_red) / 100, 2)
                    option['贷方合计'] = round(option['贷方合计'] + (credit - credit_red) / 100, 2)
                continue
            if chosen not in dimensions:
                raise ValueError(f'{kind}/{subject[1]} 所选辅助核算维度不在可选项内：{chosen}')
            for label, rows in dimensions.items():
                if label == chosen:
                    continue
                discarded.update(position for position, _ in rows)
                debit, debit_red, credit, credit_red = amounts[label]
                applied.append({'来源': kind, '科目编码': subject[0], '科目名称': subject[1],
                    '凭证号': reference[2], '分录号': reference[3], '保留维度': chosen, '排除维度': label,
                    '保留行': detail[chosen], '排除行': detail[label], '排除借方金额': (debit-debit_red)/100,
                    '排除贷方金额': (credit-credit_red)/100,
                    '依据': '同额且同一范围，客商优先' if automatic
                            else f'用户选择维度。{reason}'})
        outputs.append(table.iloc[[pos for pos in range(len(table)) if pos not in discarded]].copy())
    return outputs[0], outputs[1], applied, list(pending.values())
