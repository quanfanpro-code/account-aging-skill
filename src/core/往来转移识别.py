"""按实际借贷余额及原账证据识别往来转移。"""
from collections import defaultdict
from dataclasses import dataclass, replace
import re
from time import perf_counter

import pandas as pd

from src.core.current_accounts import ACCOUNT_RULES, BLANK_DETAIL
from src.core.receivable_bills import money, text
from src.core.凭证标识 import voucher_key


NAMES = {code: name for name, code, _ in ACCOUNT_RULES} | {'1121': '应收票据'}
NORMAL = {code: 1 if side == 'debit' else -1 for _, code, side in ACCOUNT_RULES} | {'1121': 1}
UNCERTAIN = re.compile(r'拟转|未转|暂不转|撤销|冲回|退回|退款|代付|代收|收到.*款|银行.*[收付]')
SETTLED = re.compile(r'收款|付款|货款|回款|销售|采购|退款|退货')
LINK = re.compile(r'(?P<name>关联凭证|引用凭证|原凭证)[：:号\s]*(?P<ref>[\w-]+)')
CROSS_UNIT = '跨单位转移'
CROSS_ACCOUNT = '同单位跨科目转移'
TEMPORARY = '暂估转正式'
BILL = '应收账款与应收票据互转'
SUBJECT_NAMES = '|'.join(NAMES.values())
NAMED_ROUTE = re.compile(
    rf'(?:将|把)?(?P<source>.+?)(?:户余额|的(?P<old_account>{SUBJECT_NAMES}))?'
    rf'(?:转至|转入|转给|转到|转)(?P<target>.+?)(?:户|的(?P<new_account>{SUBJECT_NAMES}))?$')
TRANSFER_STATEMENT = re.compile(
    r'(?:(?:按|根据)?三方协议)?(?:变更结算主体|结算主体变更|债权转让|债务转移|往来调户|往来转户)'
    r'(?:附件第?[\w-]+号?)?$')
DOCUMENT_EVIDENCE = ('输入补充依据', '附件', '附件引用', '附件编号', '凭证附件', '原始凭证')


# “银行转账”、发票附件或普通业务单号在日常账中很常见。这里只识别改变债权、债务归属的表达。
TRANSFER_WORDS = re.compile(
    r'债[权务](?:转让|转移|承接|划转|承担)|(?:转让|承接|划转)债[权务]|'
    r'结算(?:主体|单位)(?:变更|调整)|(?:变更|调整)结算(?:主体|单位)|结算调整清单|'
    r'三方(?:转让|结算|协议)|(?:往来|挂账|账款|余额)(?:调户|转户|重分类|划转|转让)|'
    r'调户|转户|重分类|转挂|改挂|另转.{1,20}户|(?:转至|改由|转由).{1,30}(?:户|名下|承接|承担|偿还)|'
    r'(?:余额|应收账款|应付账款|其他应收款|其他应付款|预收账款|预付账款|合同资产|合同负债).{0,8}(?:转至|转入)|'
    r'(?:转给|转至|转入).{1,30}(?:名下|的(?:应收|应付|其他应|预收|预付|合同))'
)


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
        return voucher_key(self.row)

    @property
    def group(self):
        return self.scope, self.day, text(self.row.get('凭证字')), self.voucher

    @property
    def review_group(self):
        return self.group if self.voucher else (*self.group, self.id)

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
        details = {'原账行号': self.id, '日期': self.day.isoformat(), '凭证号': self.voucher,
                '科目': NAMES[self.code], '单位': self.unit,
                '原单位': text(self.row.get('原始往来单位')) or self.unit,
                '辅助核算编码': self.identity_hint,
                '借方金额': self.debit / 100, '贷方金额': self.credit / 100,
                '摘要': self.memo}
        for name in ('账套', '核算组织', '币种', '凭证字', '业务单号', '对方科目',
                     '记账顺序', '过账序号', *DOCUMENT_EVIDENCE):
            value = text(self.row.get(name))
            if value:
                details[name] = value
        return details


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
    memo = {row.memo.replace(' ', '').rstrip('。') for row in (source, target) if row.memo}
    if any(UNCERTAIN.search(value) for value in memo):
        return ''
    evidence = [text(row.row.get(field)) for row in (source, target) for field in DOCUMENT_EVIDENCE]
    if any(UNCERTAIN.search(value) or re.search(r'未获|未同意|待核|不符|有误|不一致|否决', value)
           for value in evidence):
        return ''
    refs = {text(row.row.get('业务单号')) for row in (source, target)} - {''}
    if len(refs) > 1:
        return ''
    for row, other in ((source, target), (target, source)):
        counter = text(row.row.get('对方科目'))
        if counter and counter not in (other.code, NAMES[other.code]):
            return ''
    old_names = {source.unit, text(source.row.get('原始往来单位'))} - {''}
    new_names = {target.unit, text(target.row.get('原始往来单位'))} - {''}
    old_account, new_account = NAMES[source.code], NAMES[target.code]

    def matches_route(route):
        return (route['source'] in old_names and route['target'] in new_names
                and route['old_account'] in (None, old_account)
                and route['new_account'] in (None, new_account))

    for value in evidence:
        route = NAMED_ROUTE.fullmatch(value.replace(' ', '').rstrip('。'))
        if route and (route['source'] in old_names or route['target'] in new_names) and not matches_route(route):
            return ''
    same_unit = {f'{prefix}{name}的{old_account}转入{new_account}'
                 for prefix in ('', '将', '把') for name in old_names} if source.unit == target.unit else set()
    if not memo:
        shared = {text(source.row.get(f)) for f in DOCUMENT_EVIDENCE} & {text(target.row.get(f)) for f in DOCUMENT_EVIDENCE}
        if (refs and all(text(r.row.get('业务单号')) for r in (source, target)) and
                any(re.fullmatch(r'三方协议(?:附件[\w-]+)?', value) for value in shared)):
            return '两行引用同一业务单号和三方协议，分户及金额唯一对应'
        return ''
    if all(value in same_unit or TRANSFER_STATEMENT.fullmatch(value)
           or ((route := NAMED_ROUTE.fullmatch(value)) and matches_route(route)) for value in memo):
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
    generated_counts = defaultdict(int)
    reviewed = set()
    reviewed_rows = set()
    reviewed_decisions = set()
    identified_groups = set()
    extra_reviewed = []

    def log_model_review(s, t, decision, decision_index):
        reviewed.update((s.review_group, t.review_group))
        reviewed_rows.update((s.id, t.id))
        reviewed_decisions.add(f'往来决定:{decision_index}')
        for row in decision.get('复核原账行', ()):
            extra_reviewed.append((row, {s.review_group, t.review_group}))

    def room(row, side):
        marked = money(row.row.get('_转科目借方' if side == 1 else '_转科目贷方', 0))
        return row.amount(side) - marked - used[row.id, side]

    def register(s, t, amount, basis, decision, decision_index=None):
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
        event_id = text(decision.get('事项编号'))
        if not event_id:
            base = f'往来:{s.id}:{t.id}:{side}'
            generated_counts[base] += 1
            event_id = base if generated_counts[base] == 1 else f'{base}:{generated_counts[base]}'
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
            log_model_review(s, t, decision, decision_index)
        else:
            review['本地确认'].append({'事项编号': event_id, '转出行': s.id, '转入行': t.id,
                                   '金额': amount / 100, '依据': basis})
        identified_groups.add(s.group)

    for decision_index, decision in enumerate(decisions or ()):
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
                log_model_review(s, t, decision, decision_index)
            review['本地排除'].append({'原账行号': str(s.id), '涉及原账行': str(t.id), '金额': amount / 100, '依据': basis})
        else:
            register(s, t, amount, basis, decision, decision_index)

    counter_entries = defaultdict(list)
    evidence_groups = {row.id: row.review_group for row in rows} if extra_reviewed else {}
    if raw_journal is not None and not raw_journal.empty:
        all_dates = pd.to_datetime(raw_journal['日期'], errors='coerce', format='mixed').dt.date.tolist()
        for position, (raw, day) in enumerate(zip(raw_journal.to_dict('records'), all_dates), start=2):
            subject = text(raw.get('科目名称'))
            voucher = voucher_key(raw)
            original_id = row_id(raw.get('原账行号'), position)
            if voucher and original_id not in rows_by_id:
                key = context(raw), day, text(raw.get('凭证字')), voucher
                if extra_reviewed:
                    evidence_groups[original_id] = key
                counter_entries[key].append({'原账行号': original_id,
                    '科目': subject, '摘要': text(raw.get('摘要')),
                    '借方金额': money(raw.get('借方金额')) / 100, '贷方金额': money(raw.get('贷方金额')) / 100})

    for original_id, allowed_groups in extra_reviewed:
        if evidence_groups.get(original_id) not in allowed_groups:
            raise ValueError(f'补充复核原账行 {original_id} 不属于所核实的原凭证')
        reviewed_rows.add(original_id)

    groups = defaultdict(list)
    unnumbered = defaultdict(list)
    vouchers = defaultdict(list)
    explicit_refs = defaultdict(list)
    for row in rows:
        if row.code == '1121' or row.unit == BLANK_DETAIL:
            continue
        if row.voucher:
            groups[row.group].append(row)
            vouchers[row.scope, row.voucher].append(row)
        elif row.day <= cutoff:
            unnumbered[row.scope, row.day].append(row)
        reference = text(row.row.get('业务单号'))
        if reference:
            explicit_refs[row.scope, reference].append(row)
        for ref in LINK.finditer(row.memo):
            explicit_refs[row.scope, ref['ref']].append(row)

    # 用实际出现的单位名称识别简写，例如“甲转乙”，避免把“银行转账”当成转户。
    names = {name for row in rows for name in (row.unit, text(row.row.get('原始往来单位'))) if name}
    named = defaultdict(list)
    named_ids = set()
    for row in rows:
        if row.code == '1121' or row.unit == BLANK_DETAIL:
            continue
        route = NAMED_ROUTE.fullmatch(row.memo.replace(' ', '').rstrip('。'))
        if not route or route['source'] not in names or route['source'] == route['target']:
            continue
        old, new = route.group('source', 'target')
        named[row.scope, old, new].append(row)
        named_ids.add(row.id)
        if row.unit not in (old, new) and text(row.row.get('原始往来单位')) not in (old, new):
            named[row.scope, old, row.unit].append(row)

    def transfer_hint(row):
        fields = (row.memo, *(text(row.row.get(field)) for field in DOCUMENT_EVIDENCE))
        return any(TRANSFER_WORDS.search(value) for value in fields)

    hints = named_ids | {row.id for row in rows if transfer_hint(row)}
    account_counter = {row.id for row in rows if (counter := text(row.row.get('对方科目')))
                       and (counter in NAMES or any(name in counter for name in NAMES.values()))}

    def inspect(group, identifier, same_voucher, referenced=False, linked=False):
        relevant = [row for row in group if (row.day <= cutoff or not same_voucher)
                    and max(room(row, 1), room(row, -1)) > 0]
        if len(relevant) < 2:
            return
        relevant_ids = {row.id for row in relevant}
        if not (relevant_ids & hints or relevant_ids & account_counter
                or referenced or _identity_clash(relevant)):
            return
        candidates = defaultdict(lambda: ([], []))
        for row in relevant:
            claimed = row.id in hints or row.id in account_counter or referenced
            for side in (1, -1):
                if room(row, side) <= 0:
                    continue
                reduced, added = roles[row.id, side]
                if row.day <= cutoff and (reduced or side == -NORMAL[row.code]):
                    candidates[-side][0].append(row)
                if added or claimed:
                    candidates[side][1].append(row)
        pairs = []
        for side, (sources, targets) in candidates.items():
            if not sources or not targets:
                continue
            first_source = min(row.day for row in sources)
            targets = [row for row in targets if row.day >= first_source]
            if not targets:
                continue
            target_keys = {row.key for row in targets}
            if (len(target_keys) == 1 and all(row.key in target_keys for row in sources)
                    and not _identity_clash(sources + targets)):
                continue
            pairs.append((side, sources, targets))
        if not pairs:
            return
        kept = []
        for row in relevant:
            counter = text(row.row.get('对方科目'))
            if (row.id not in hints and row.id not in account_counter and SETTLED.search(row.memo)
                    and re.search(r'银行|库存现金|收入', counter)):
                review['本地排除'].append({'原账行号': str(row.id), '金额': max(room(row, 1), room(row, -1)) / 100,
                                      '依据': '摘要与对方科目证实为独立业务'})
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
        touch = {r.id: r for _, sources, targets in remaining for r in sources + targets}
        narrative = bool(touch.keys() & hints)
        counter_hint = bool(touch.keys() & account_counter)
        if not (narrative or counter_hint or identity_clash or referenced):
            return
        identified_groups.add(relevant[0].group if same_voucher else identifier)
        if (same_voucher or linked) and len(remaining) == 1 and not opposite and not identity_clash:
            side, sources, targets = remaining[0]
            if len(sources) == len(targets) == 1:
                s, t = sources[0], targets[0]
                amount = room(s, -side)
                basis = _simple_evidence(s, t)
                if basis and amount == room(t, side) and amount <= roles[s.id, -side][0]:
                    register(s, t, amount, basis, {})
                    return touch.keys()
        group_rows = sorted(touch.values(), key=lambda r: (r.day, r.position))
        usable = narrative or identity_clash or referenced
        item = {'候选编号': identifier, '原账分录': [row.display() for row in group_rows],
                '相关非往来分录': opposite,
                '原凭证组': list(dict.fromkeys(str(r.review_group) for r in group_rows)),
                '涉及原账行': list(dict.fromkeys([r.id for r in group_rows] + [r['原账行号'] for r in opposite])),
                '涉及分户': [list(key) for key in sorted({row.key for row in group_rows if row.day <= cutoff})],
                '待核实原因': ('归一后的名称存在不同主体线索，须先核实名称关系' if identity_clash else
                               '摘要、附件或凭证引用提示款项可能转移，须核实对应关系' if usable else '对方科目指向往来分户，需核实是否为同一笔款')}
        if any(row.day > cutoff for row in group_rows):
            item['待核实原因'] += '，关联转入记账日未到'
        review['模型复核' if usable else '待核实'].append(item)
        return touch.keys()

    for group_key, group in groups.items():
        inspect(group, f"凭证:{group[0].day}:{group[0].voucher}:{group[0].id}", True)
    covered = set()
    seen_linked_rows = set()
    for key, group in explicit_refs.items():
        related = {r.id: r for r in group + vouchers.get(key, [])}
        referenced = bool(vouchers.get(key)) and any(m['ref'] == key[1] for r in group for m in LINK.finditer(r.memo))
        same_rows = frozenset(related)
        if same_rows in seen_linked_rows:
            continue
        if len({r.group for r in related.values()}) > 1 or (related and not any(r.voucher for r in related.values())):
            matched = inspect(list(related.values()), f'引用:{key[-1]}:{min(map(str, related))}', False, referenced, linked=True)
            if matched:
                seen_linked_rows.add(same_rows)
                covered.update(matched)
    for (_, old, new), group in named.items():
        group = [r for r in group if r.id not in covered and max(room(r, 1), room(r, -1)) > 0]
        if len({r.review_group for r in group}) < 2 or not any(r.day <= cutoff for r in group):
            continue
        # 同一摘要反复出现时，仅拆开前一笔已转入、下一笔才转出的独立往来。
        pairs = list(zip(group[::2], group[1::2]))
        sequential = (len(group) == 2 * len(pairs) and
                      all(old in (s.unit, text(s.row.get('原始往来单位'))) and
                          new in (t.unit, text(t.row.get('原始往来单位'))) and
                          (s.debit, s.credit) == (t.credit, t.debit) for s, t in pairs) and
                      all(first.day < later.day for first, later in zip(group[1::2], group[2::2])))
        for portion in (pairs if sequential else [group]):
            matched = inspect(portion, f'转户:{old}:{new}:{portion[0].id}', False, linked=True)
            if matched:
                covered.update(matched)
    for (_, day), group in unnumbered.items():
        unmatched = [row for row in group if row.id not in covered]
        if len(unmatched) >= 2:
            inspect(unmatched, f'无凭证号:{day}:{unmatched[0].id}', False)

    for link in accepted:
        if link.reversal:
            prior = events_by_id.get(link.reversal)
            if (prior is None or prior is link or prior.side != link.side or link.amount > prior.amount or
                    prior.target.key != link.source.key or prior.source.key != link.target.key or
                    (prior.target.day, prior.target.position) > (link.source.day, link.source.position)):
                raise ValueError(f'{link.id} 冲回分录须返还原事项对应的原款，且入账时间、分户、额度须一致')

    review['统计'] = {'候选组标识': {str(group) for group in identified_groups},
                    '模型复核组标识': {str(group) for group in reviewed},
                     '模型决定标识': reviewed_decisions,
                    '模型复核原账行': reviewed_rows,
                    '本地筛选秒数': round(perf_counter() - started, 6)}
    return accepted, review
