"""按实际借贷余额及原账证据识别往来转移。"""
from collections import defaultdict
from dataclasses import dataclass, replace
import re
from time import perf_counter

import pandas as pd

from src.core.current_accounts import ACCOUNT_RULES, BLANK_DETAIL
from src.core.receivable_bills import money, text


NAMES = {code: name for name, code, _ in ACCOUNT_RULES} | {'1121': '应收票据'}
NORMAL = {code: 1 if side == 'debit' else -1 for _, code, side in ACCOUNT_RULES} | {'1121': 1}
UNCERTAIN = re.compile(r'拟转|未转|暂不转|撤销|冲回|退回|退款|代付|代收|收到.*款|银行.*[收付]')
SETTLED = re.compile(r'^(?:实际)?(?:银行收款|银行付款|收到货款|支付货款|独立销售|销售新发生|退款|退货)(?:$|[，,；;。])')
LINK = re.compile(r'(?P<name>关联凭证|引用凭证|原凭证)[：:号\s]*(?P<ref>[\w-]+)')
CROSS_UNIT = '跨单位转移'
CROSS_ACCOUNT = '同单位跨科目转移'
TEMPORARY = '暂估转正式'
BILL = '应收账款与应收票据互转'


def row_id(value, fallback):
    if value is None or pd.isna(value) or value == '':
        return fallback
    return int(value) if isinstance(value, (float, int)) else str(value).strip()


def normalized_amounts(row):
    debit, credit = money(row.get('借方金额')), money(row.get('贷方金额'))
    return max(debit, 0) + max(-credit, 0), max(credit, 0) + max(-debit, 0)


def context(row):
    return tuple(text(row.get(name)) for name in ('账套', '核算组织', '币种'))


@dataclass(frozen=True)
class Posting:
    row: dict
    id: int | str
    position: int
    day: object
    code: str
    unit: str
    debit: int
    credit: int
    order_reliable: bool = False

    @property
    def key(self):
        return self.unit, self.code

    @property
    def scope(self):
        return context(self.row)

    @property
    def voucher(self):
        return text(self.row.get('凭证号'))

    @property
    def group(self):
        return self.scope, self.day, text(self.row.get('凭证字')), self.voucher

    @property
    def memo(self):
        return text(self.row.get('摘要'))

    @property
    def bill(self):
        return text(self.row.get('票据号'))

    @property
    def identity_hint(self):
        return next((value for name in ('辅助核算编码', '往来单位编码', '客商编码', '客户编码', '供应商编码')
                     if (value := text(self.row.get(name)))), '')

    def amount(self, side):
        return self.debit if side == 1 else self.credit

    def display(self):
        return {'原账行号': self.id, '日期': self.day.isoformat(), '凭证号': self.voucher,
                '科目': NAMES[self.code], '单位': self.unit,
                '原单位': text(self.row.get('原始往来单位')) or self.unit,
                '辅助核算编码': self.identity_hint,
                '借方金额': self.debit / 100, '贷方金额': self.credit / 100,
                '摘要': self.memo}


@dataclass(frozen=True)
class Transfer:
    source: Posting
    target: Posting
    side: int
    amount: int
    kind: str
    basis: str
    id: str
    reversal: str = ''
    origin: str = ''
    ordered: bool = False


def postings(frame):
    if frame.empty:
        return []
    dates = pd.to_datetime(frame['日期'], errors='coerce', format='mixed').dt.date.tolist()
    result = []
    for position, (row, day) in enumerate(zip(frame.to_dict('records'), dates), start=2):
        code = str(row.get('科目编码'))
        if code not in NAMES or pd.isna(day):
            continue
        debit, credit = normalized_amounts(row)
        result.append(Posting(row, row_id(row.get('原账行号'), position), position, day, code,
                              text(row.get('明细名称')) or BLANK_DETAIL, debit, credit))
    if len({row.id for row in result}) != len(result):
        raise ValueError('往来承接须使用唯一的原账行号')
    dates_by_scope = defaultdict(list)
    for row in result:
        dates_by_scope[row.day, row.scope].append(row)
    ordered = []
    for group_key in sorted(dates_by_scope):
        group = dates_by_scope[group_key]
        document_by_sequence = defaultdict(set)
        sequence = {}
        for row in group:
            raw_order = text(row.row.get('记账顺序')) or text(row.row.get('过账序号'))
            if re.fullmatch(r'\d+(?:\.0+)?', raw_order):
                index = int(raw_order.split('.')[0])
                sequence[row.id] = index
                document_by_sequence[index].add(row.group if row.voucher else (row.id,))
        reliable = len(sequence) == len(group) and all(len(items) == 1 for items in document_by_sequence.values())
        if reliable:
            group = sorted(group, key=lambda row: (sequence[row.id], row.position))
        previous_count = len(ordered)
        ordered.extend(replace(row, position=previous_count + i, order_reliable=reliable)
                       for i, row in enumerate(group))
    return ordered


def initial_net(opening):
    balances = defaultdict(int)
    for row in opening.to_dict('records'):
        key = (text(row.get('明细名称')) or BLANK_DETAIL, str(row.get('科目编码')))
        balances[key] += money(row.get('借方余额')) - money(row.get('贷方余额'))
    return balances


def _role_amounts(rows, opening):
    net = initial_net(opening)
    roles = {}
    for row in rows:
        before = net[row.key]
        for side in (NORMAL[row.code], -NORMAL[row.code]):
            amount = row.amount(side)
            take = min(abs(before), amount) if before * side < 0 else 0
            roles[row.id, side] = take, amount - take
            before += amount * side
        net[row.key] = before
    return roles


def _identity_clash(rows):
    hints = defaultdict(set)
    for row in rows:
        original = text(row.row.get('原始往来单位'))
        if original and row.identity_hint:
            hints[row.key].add((original, row.identity_hint))
    return any(len({name for name, _ in pairs}) > 1 and len({code for _, code in pairs}) > 1
               for pairs in hints.values())


def _simple_evidence(source, target):
    memo = {row.memo for row in (source, target) if row.memo}
    if not memo or any(UNCERTAIN.search(value) for value in memo):
        return ''
    for old in {source.unit, text(source.row.get('原始往来单位'))} - {''}:
        for new in {target.unit, text(target.row.get('原始往来单位'))} - {''}:
            a, b = NAMES[source.code], NAMES[target.code]
            if source.code == target.code:
                phrases = {f'将{old}户余额转至{new}户', f'将{old}的{a}转至{new}',
                           f'将{old}的{a}转入{new}的{b}'}
            elif source.unit == target.unit:
                phrases = {f'将{old}的{a}转入{b}', f'{old}的{a}转入{b}',
                           f'将{old}的{a}转入{new}的{b}'}
            else:
                phrases = {f'将{old}的{a}转入{new}的{b}', f'将{old}的{a}转至{new}的{b}'}
            if any(value.replace(' ', '').rstrip('。') in phrases for value in memo):
                return '原账摘要明确指出转出与转入，凭证两边唯一对应'
    return ''


def review_transfers(opening, rows, *, cutoff, decisions=(), reserved=None, raw_journal=None):
    started = perf_counter()
    review = {'本地确认': [], '本地排除': [], '模型复核': [], '待核实': []}
    rows_by_id = {row.id: row for row in rows}
    used = defaultdict(int, reserved or {})
    roles = _role_amounts(rows, opening)
    accepted = []
    events_by_id = {}
    reviewed = set()
    reviewed_rows = set()
    identified_groups = set()

    def room(row, side):
        marked = money(row.row.get('_转科目借方' if side == 1 else '_转科目贷方', 0))
        return row.amount(side) - marked - used[row.id, side]

    def register(s, t, amount, basis, decision):
        if s.key == t.key or '1121' in (s.code, t.code) or BLANK_DETAIL in (s.unit, t.unit):
            raise ValueError('普通往来转移须有明确分户，且单位或八类科目至少变化一项')
        if s.scope != t.scope or s.day > t.day or not basis or amount <= 0:
            raise ValueError('往来转移的账套、币种、记账顺序、金额或依据有误')
        sides = [side for side in (-1, 1) if room(s, -side) >= amount and room(t, side) >= amount]
        requested = decision.get('原款方向')
        if requested in ('借方', '贷方'):
            sides = [side for side in sides if side == (1 if requested == '借方' else -1)]
        if len(sides) != 1:
            raise ValueError(f'原账行 {s.id} → {t.id} 使用额度不足、重复占用或借贷方向不明确')
        side = sides[0]
        event_id = text(decision.get('事项编号')) or f'往来:{s.id}:{t.id}:{side}'
        if event_id in events_by_id:
            raise ValueError(f'往来转移事项编号重复：{event_id}')
        used[s.id, -side] += amount
        used[t.id, side] += amount
        kind = CROSS_UNIT if s.unit != t.unit else CROSS_ACCOUNT
        link = Transfer(s, t, side, amount, kind, basis, event_id,
                        text(decision.get('冲回原事项编号')), text(decision.get('原批次来源')),
                        bool(text(decision.get('顺序依据'))))
        accepted.append(link)
        events_by_id[event_id] = link
        if text(decision.get('决定来源')) == '模型复核':
            reviewed.add(s.group)
            reviewed_rows.update((s.id, t.id))
        else:
            review['本地确认'].append({'转出行': s.id, '转入行': t.id, '金额': amount / 100, '依据': basis})
        identified_groups.add(s.group)

    for decision in decisions or ():
        sid, tid = decision['转出行'], decision['转入行']
        if sid not in rows_by_id or tid not in rows_by_id:
            raise ValueError(f'承接确认引用的原账行不存在：{sid} → {tid}')
        s, t = rows_by_id[sid], rows_by_id[tid]
        if s.day > cutoff:
            continue
        basis = text(decision.get('依据'))
        amount = money(decision['金额'])
        if decision.get('处理') == '排除':
            sides = [side for side in (-1, 1) if room(s, -side) >= amount and room(t, side) >= amount]
            if not basis or amount <= 0 or len(sides) != 1:
                raise ValueError('排除决定须有唯一的分录金额方向及依据')
            used[s.id, -sides[0]] += amount
            used[t.id, sides[0]] += amount
            identified_groups.add(s.group)
            if text(decision.get('决定来源')) == '模型复核':
                reviewed.add(s.group)
                reviewed_rows.update((s.id, t.id))
            review['本地排除'].append({'原账行号': str(s.id), '涉及原账行': str(t.id), '依据': basis})
        else:
            register(s, t, amount, basis, decision)

    for link in accepted:
        if link.reversal:
            prior = events_by_id.get(link.reversal)
            if (prior is None or prior is link or prior.side != link.side or link.amount > prior.amount or
                    prior.target.key != link.source.key or prior.source.key != link.target.key or
                    (prior.target.day, prior.target.position) > (link.source.day, link.source.position)):
                raise ValueError(f'{link.id} 冲回分录须返还原事项对应的原款，且入账时间、分户、额度须一致')

    counter_entries = defaultdict(list)
    if raw_journal is not None and not raw_journal.empty:
        all_dates = pd.to_datetime(raw_journal['日期'], errors='coerce', format='mixed').dt.date.tolist()
        for position, (raw, day) in enumerate(zip(raw_journal.to_dict('records'), all_dates), start=2):
            subject = text(raw.get('科目名称'))
            voucher = text(raw.get('凭证号'))
            if voucher and re.search(r'银行存款|库存现金|业务收入|营业收入|销售收入', subject):
                key = context(raw), day, text(raw.get('凭证字')), voucher
                counter_entries[key].append({'原账行号': row_id(raw.get('原账行号'), position),
                    '科目': subject, '摘要': text(raw.get('摘要')),
                    '借方金额': money(raw.get('借方金额')) / 100, '贷方金额': money(raw.get('贷方金额')) / 100})

    groups = defaultdict(list)
    vouchers = defaultdict(list)
    explicit_refs = defaultdict(list)
    for row in rows:
        if row.code == '1121' or row.unit == BLANK_DETAIL:
            continue
        if row.voucher:
            groups[row.group].append(row)
            vouchers[row.scope, row.voucher].append(row)
        reference = text(row.row.get('业务单号'))
        if reference:
            explicit_refs[row.scope, reference].append(row)
        for ref in LINK.finditer(row.memo):
            explicit_refs[row.scope, ref['ref']].append(row)

    def inspect(group, identifier, allow_auto):
        relevant = [row for row in group if row.day <= cutoff and max(room(row, 1), room(row, -1)) > 0]
        if len(relevant) < 2:
            return
        candidates = defaultdict(lambda: ([], []))
        for row in relevant:
            claimed = re.search(r'转户|转入|移交|转移|调账|重分类', row.memo) or text(row.row.get('业务单号'))
            for side in (1, -1):
                if room(row, side) <= 0:
                    continue
                reduced, added = roles[row.id, side]
                if reduced or side == -NORMAL[row.code]:
                    candidates[-side][0].append(row)
                if added or claimed:
                    candidates[side][1].append(row)
        pairs = []
        for side, (sources, targets) in candidates.items():
            if not sources or not targets:
                continue
            target_keys = {row.key for row in targets}
            if (len(target_keys) == 1 and all(row.key in target_keys for row in sources)
                    and not _identity_clash(sources + targets)):
                continue
            pairs.append((side, sources, targets))
        if not pairs:
            return
        identified_groups.add(relevant[0].group if allow_auto else identifier)
        kept = []
        for row in relevant:
            counter = text(row.row.get('对方科目'))
            if SETTLED.search(row.memo) and counter and re.search(r'银行|库存现金|收入', counter):
                review['本地排除'].append({'原账行号': str(row.id), '依据': '摘要与对方科目证实为独立业务'})
            else:
                kept.append(row)
        keep_ids = {row.id for row in kept}
        remaining = []
        for side, sources, targets in pairs:
            sources = [row for row in sources if row.id in keep_ids]
            targets = [row for row in targets if row.id in keep_ids]
            if sources and targets and (len({r.key for r in sources + targets}) > 1 or
                                        _identity_clash(sources + targets)):
                remaining.append((side, sources, targets))
        if not remaining:
            return
        opposite = [entry for g in dict.fromkeys(r.group for r in kept) for entry in counter_entries[g]]
        identity_clash = _identity_clash(kept)
        if allow_auto and len(remaining) == 1 and not opposite and not identity_clash:
            side, sources, targets = remaining[0]
            if len(sources) == len(targets) == 1:
                s, t = sources[0], targets[0]
                amount = room(s, -side)
                basis = _simple_evidence(s, t)
                if basis and amount == room(t, side) and amount <= roles[s.id, -side][0]:
                    register(s, t, amount, basis, {})
                    return
        touch = {r.id: r for _, sources, targets in remaining for r in sources + targets}
        group_rows = sorted(touch.values(), key=lambda r: (r.day, r.position))
        usable = identity_clash or bool(opposite) or any(row.memo or text(row.row.get('业务单号')) for row in group_rows)
        item = {'候选编号': identifier, '原账分录': [row.display() for row in group_rows],
                '相关非往来分录': opposite,
                '涉及分户': [list(key) for key in sorted({row.key for row in group_rows})],
                '待核实原因': ('归一后的名称存在不同主体线索，须先核实名称关系' if identity_clash else
                               '需查原凭证关系' if usable else '仅有分录结构，缺少业务关联证据')}
        review['模型复核' if usable else '待核实'].append(item)

    for group_key, group in groups.items():
        inspect(group, f"凭证:{group[0].day}:{group[0].voucher}:{group[0].id}", True)
    for key, group in explicit_refs.items():
        related = {r.id: r for r in group + vouchers.get(key, [])}
        if len({r.group for r in related.values()}) > 1 or (related and not any(r.voucher for r in related.values())):
            inspect(list(related.values()), f'引用:{key[-1]}:{min(map(str, related))}', False)

    review['统计'] = {'候选组标识': {str(group) for group in identified_groups},
                    '模型复核组标识': {str(group) for group in reviewed},
                    '模型复核原账行': reviewed_rows,
                    '本地筛选秒数': round(perf_counter() - started, 6)}
    return accepted, review
