"""在进入名称归一前，选择同一笔款重复登记的辅助核算维度。"""
from collections import defaultdict
import json
import re
import unicodedata

import pandas as pd

from src.core.current_accounts import classify_current_account
from src.core.receivable_bills import money, text
from src.core.凭证标识 import voucher_key
from src.core.往来转移识别 import context, row_id


DIMENSION_FIELDS = ('辅助核算维度', '核算维度', '辅助核算类型', '辅助核算类别', '维度类型')
ENTRY_FIELDS = ('凭证分录号', '分录号', '分录行号', '凭证行号', '业务分录编号', '分录ID')
CUSTOMER_DIMENSIONS = {'客商', '往来单位', '客户', '供应商', '客户/供应商', '客户供应商', '客商核算', '客商档案', '客户档案', '供应商档案', '客商维度'}
MISSING_DIMENSION = '（原账未标明维度）'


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


INVOICE_ID = re.compile(r'(?:销项|进项)?发票(?:号码?|编号)?[：: ]*([A-Za-z]*[0-9][A-Za-z0-9-]*)')


def _invoice_groups(dimensions):
    """有交叉也有独有发票的维度，按发票分别核对。"""
    invoices = defaultdict(lambda: defaultdict(list))
    for dimension, rows in dimensions.items():
        for position, row in rows:
            memo = text(row.get('摘要'))
            refs = INVOICE_ID.findall(memo)
            if len(refs) != 1 or re.search(r'[、,，/及和]\s*[A-Za-z]*\d', memo):
                return {}
            invoices[refs[0]][dimension].append((position, row))
    if len(invoices) > 1 and any(len(group) > 1 for group in invoices.values()):
        return invoices
    return {}


def _groups(frame, column, kind, cutoff, include_bills):
    vouchers = defaultdict(list)
    for position, row in enumerate(frame.to_dict('records')):
        dimension = _dimension(row.get(column)) or MISSING_DIMENSION
        subject = (text(row.get('科目编码')), text(row.get('科目名称')))
        match = classify_current_account(*subject)
        bill = '应收票据' in subject[1] or subject[0].startswith('1121')
        if match.status != 'retained' and not (include_bills and bill and match.ignored_reason == '非八类往来'):
            continue
        voucher = ('', '', '')
        document = entry = ''
        if kind == '序时账':
            if cutoff is not None and pd.Timestamp(row['日期']).date() > cutoff:
                continue
            voucher = (text(row.get('日期')), text(row.get('凭证字')), voucher_key(row))
            document = text(row.get('业务单号'))
            entry = next((text(row.get(name)) for name in ENTRY_FIELDS if text(row.get(name))), '')
        vouchers[context(row), subject, voucher].append((document, entry, dimension, position, row))

    for (scope, subject, voucher), rows in vouchers.items():
        documents = {document for document, *_ in rows}
        # 有的行漏填业务单号时，不能把这些行当作另一笔业务另算一遍。
        batches = defaultdict(list)
        for document, *rest in rows:
            batches[document if '' not in documents else ''].append(rest)
        for document, batch in batches.items():
            entries = {entry for entry, *_ in batch}
            partial_entry = '' in entries and len(entries) > 1
            groups = defaultdict(lambda: defaultdict(list))
            for entry, dimension, position, row in batch:
                groups['' if partial_entry else entry][dimension].append((position, row))
            for entry, dimensions in groups.items():
                ambiguous = ((partial_entry and len(entries - {''}) > 1)
                             or (not document and len(documents - {''}) > 1 and not entry))
                reference = (*voucher, entry, document)
                invoices = (_invoice_groups(dimensions) if kind == '序时账' and not entry
                            and not ambiguous and len(dimensions) > 1 else {})
                if invoices:
                    for invoice, parts in invoices.items():
                        yield scope, subject, (*reference, invoice), False, parts
                else:
                    yield scope, subject, reference, ambiguous, dimensions


def choose_dimensions(opening, journal, choices=None, *, cutoff=None, include_receivable_bills=True):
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
        for scope, subject, reference, ambiguous, dimensions in _groups(
                table, field, kind, cutoff, include_receivable_bills):
            if len(dimensions) < 2:
                continue
            amounts = {name: _amounts(rows, columns) for name, rows in dimensions.items()}
            agreeing = len(set(amounts.values())) == 1
            if agreeing and not any(next(iter(amounts.values()))):
                continue
            names = sorted(dimensions)
            old_reliable = kind == '期初' or bool(reference[2] or reference[3])
            old_key = json.dumps([kind, *scope, *subject, names, agreeing, old_reliable],
                                 ensure_ascii=False, separators=(',', ':'))
            priority = ['客商'] if '客商' in dimensions else sorted(CUSTOMER_DIMENSIONS.intersection(dimensions))
            memos = {
                frozenset(value for _, row in rows if (value := text(row.get('摘要'))))
                for rows in dimensions.values()
            } - {frozenset()}
            # 两种视图可以有不同说明；摘要确实指向另一笔交易才单独核对。
            memo_conflict = (kind == '序时账' and not reference[3] and len(memos) > 1
                             and any(re.search(r'另[一笔外行]|独立[业交款]|分别入账', memo)
                                     for summaries in memos for memo in summaries))
            refs_by_dimension = [
                {ref for _, row in rows for ref in re.findall(
                    r'(?:销项发票|进项发票|发票|合同)(?:号码?|编号)?[：: ]*([A-Za-z]*[0-9][A-Za-z0-9-]*)',
                    text(row.get('摘要')))}
                for rows in dimensions.values()
            ]
            nonempty_refs = [refs for refs in refs_by_dimension if refs]
            memo_conflict |= (not reference[3] and len(nonempty_refs) > 1
                              and any(refs != nonempty_refs[0] for refs in nonempty_refs[1:]))
            if memo_conflict and not reference[4]:
                old_key = json.dumps([old_key, '摘要冲突'], ensure_ascii=False)
            regular = agreeing and not (memo_conflict or ambiguous or MISSING_DIMENSION in dimensions)
            old_group_reliable = kind == '期初' or bool(reference[4] or (reference[2] and reference[3]))
            single_key = json.dumps([kind, *scope, *subject, *reference, names, agreeing, old_group_reliable],
                                    ensure_ascii=False, separators=(',', ':'))
            key = (json.dumps([kind, *scope, *subject, names, '统一取数'], ensure_ascii=False,
                              separators=(',', ':')) if regular else single_key)
            automatic = regular and len(priority) == 1
            previous = choices.get(old_key) if not (ambiguous or memo_conflict or MISSING_DIMENSION in dimensions) else None
            chosen = priority[0] if automatic else choices.get(single_key, choices.get(key, previous))
            reason = ('同一凭证或科目的各维度借贷金额完全一致' if agreeing
                      else '同一范围的各维度借贷金额不同，须核实取数口径')
            if ambiguous:
                reason += '，有多笔不同业务或分录，部分行无法定位到其中一笔'
            if memo_conflict:
                reason += '，摘要指向不同业务，须核实原分录'
            if MISSING_DIMENSION in dimensions:
                reason += '，部分原账行未标明辅助维度，需核实是否重复'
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
                    item['示例'].append({'日期': reference[0], '凭证字': reference[1], '凭证号': reference[2],
                                       '分录号': reference[3], '业务单号': reference[4], '维度原账行': detail})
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
                    '凭证号': reference[2], '分录号': reference[3], '业务单号': reference[4],
                    '保留维度': chosen, '排除维度': label,
                    '保留行': detail[chosen], '排除行': detail[label], '排除借方金额': (debit-debit_red)/100,
                    '排除贷方金额': (credit-credit_red)/100,
                    '依据': '同额且同一范围，客商优先' if automatic
                            else f'用户选择维度。{reason}'})
        outputs.append(table.iloc[[pos for pos in range(len(table)) if pos not in discarded]].copy())
    return outputs[0], outputs[1], applied, list(pending.values())
