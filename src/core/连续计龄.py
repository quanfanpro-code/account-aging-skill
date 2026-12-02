"""在同一原账时间线上扣减、移动并追踪往来余额批次。"""
from collections import defaultdict
from dataclasses import dataclass, replace
from datetime import timedelta
from graphlib import CycleError, TopologicalSorter
from heapq import heapify, heappop, heappush
import re

from src.core.fifo_engine import FIFOEngine
from src.core.models import AgingEntry, AgingResult
from src.core.receivable_bills import money, text
from src.core.temporary_transfers import PAYMENT_OR_RETURN
from src.core.往来转移识别 import (
    BILL, NAMES, NORMAL, TEMPORARY, Transfer,
)


@dataclass
class Lot:
    key: tuple
    entry: AgingEntry
    cents: int
    path: tuple[str, ...] = ()
    bill: str = ''
    temporary: bool = False
    pending: tuple[str, ...] = ()


def is_temporary_reduction(row):
    return (bool(row.row.get('_是否暂估', False)) and row.amount(-NORMAL[row.code]) > 0
            and not PAYMENT_OR_RETURN.search(row.memo)
            and bool(re.search(r'红冲|冲回|冲减|冲估|冲销|冲暂估|转(?:入)?正式', row.memo)))


def temporary_origin(row, side):
    ref = text(row.row.get('_引用暂估原行'))
    return f'分录:{ref}:{side}' if ref else ''


def after_consuming(entry, amount):
    """对抵消耗一个同源批次时同步扣减其承接份额。"""
    left = money(amount)
    parts = []
    for cents, path in entry.continuity_parts:
        take = min(left, cents)
        if take < cents:
            parts.append((cents - take, path))
        left -= take
    return replace(entry, amount=entry.amount - amount, continuity_parts=tuple(parts))


class ContinuityLedger:
    def __init__(self, cutoff, buckets, opening_date=None, opening_columns=None):
        self.cutoff = cutoff
        self.buckets = buckets
        self.opening_date = opening_date
        self.opening_columns = opening_columns or {}
        self.fifo = FIFOEngine(cutoff, buckets)
        self.lots = defaultdict(list)
        self.records = []
        self.bill_records = []
        self.issues = []
        self.consumed = defaultdict(int)
        self.pending_items = {}
        self.pending_by_row = defaultdict(set)

    @staticmethod
    def _eligible(lot, bill='', prior='', origin=''):
        return ((not bill or lot.bill == bill)
                and (not prior or lot.path and lot.path[-1] == prior)
                and (not origin or origin in (lot.entry.source, str(lot.entry.source_date),
                                              ':'.join(map(str, lot.key)))))

    def _take(self, queue, cents, *, bill='', prior='', origin='', strict=False, temporary=None):
        candidates = sorted((lot for lot in queue if self._eligible(lot, bill, prior, origin)
                             and (temporary is None or lot.temporary == temporary)),
                            key=lambda lot: lot.entry.days, reverse=True)
        if strict and sum(lot.cents for lot in candidates) < cents:
            return [], cents
        pieces = []
        left = cents
        for lot in candidates:
            amount = min(lot.cents, left)
            if amount:
                pieces.append(replace(lot, cents=amount))
                lot.cents -= amount
                left -= amount
            if not left:
                break
        if pieces:
            queue[:] = [lot for lot in queue if lot.cents]
        return pieces, left

    def _add(self, key, side, lot):
        taken, left = self._take(self.lots[key, -side], lot.cents)
        self._record_consumption(taken)
        if lot.cents > left:
            self._record_consumption([replace(lot, cents=lot.cents - left)])
        if left:
            self.lots[key, side].append(replace(lot, cents=left))

    def _opening(self, opening, earliest, active):
        values = defaultdict(int)
        buckets_by_key = defaultdict(list)
        ranges = sorted(self.opening_columns)
        for index, row in enumerate(opening.to_dict('records')):
            key = (text(row.get('明细名称')), str(row.get('科目编码')))
            if key not in active:
                continue
            raw = money(row.get('借方余额')) - money(row.get('贷方余额'))
            values[key] += raw
            if not raw:
                continue
            normal_sign = NORMAL[key[1]]
            direction = 1 if raw > 0 else -1
            effective = self.opening_date or (earliest[key] - timedelta(days=1) if key in earliest else None)
            opening_buckets = None
            if ranges and self.opening_date:
                signed = [money(row.get(self.opening_columns[part])) for part in ranges]
                if sum(signed) != raw * normal_sign:
                    raise ValueError(f'{key[0]}/{NAMES[key[1]]} 的期初分档与期初余额不一致')
                opening_buckets = [amount * normal_sign * direction / 100 for amount in signed]
                if not buckets_by_key[key]:
                    buckets_by_key[key] = [0] * len(ranges)
                buckets_by_key[key] = [old + new / 100 for old, new in zip(buckets_by_key[key], signed)]
            initial = self.fifo.calculate(key[1], NAMES[key[1]], key[0], abs(raw) / 100, [],
                                          opening_buckets=opening_buckets, opening_date=effective,
                                          opening_bucket_ranges=ranges if opening_buckets else None)
            for part, entry in enumerate(initial.entries):
                lot = Lot(('期初', index, part), entry, money(entry.amount), bill=text(row.get('票据号')),
                          temporary=bool(row.get('_是否暂估', False)))
                self._add(key, direction, lot)
        return values, buckets_by_key

    @staticmethod
    def _origin(lot):
        return ':'.join(map(str, lot.key))

    def _record_consumption(self, pieces):
        for lot in pieces:
            for event in dict.fromkeys(lot.path):
                self.consumed[event, self._origin(lot)] += lot.cents

    def _record(self, move, amount, lot=None, status='已承接'):
        start = lot.entry.source_date if lot else None
        item = {'事项编号': move.id, '类型': move.kind, '转出单位': move.source.unit,
                '转出科目': NAMES[move.source.code], '转入单位': move.target.unit,
                '转入科目': NAMES[move.target.code], '承接金额': amount / 100,
                '原始日期': start, '原账龄依据': lot.entry.source if lot else '',
                '原批次编号': self._origin(lot) if lot else '', '冲回原事项': move.reversal,
                '上游事项': ' → '.join(lot.path) if lot else '',
                '转出行': move.source.id, '转入行': move.target.id,
                '转出日期': move.source.day.isoformat(), '转入日期': move.target.day.isoformat(),
                '状态': status, '依据': move.basis}
        self.records.append(item)
        if move.kind == BILL:
            self.bill_records.append({'单位': move.source.unit, '原科目': NAMES[move.source.code],
                '转入科目': NAMES[move.target.code], '转科目日期': move.source.day,
                '承接金额': amount / 100, '原始发生日期': start,
                '票据号': move.target.bill or move.source.bill,
                '凭证号': move.source.voucher or move.target.voucher,
                '原账行号': f'{move.source.id} → {move.target.id}', '依据': move.basis})

    def _pending(self, move, reason):
        affected = {move.source.key, move.target.key}
        if move.reversal:
            affected.update(key for (key, _), queue in self.lots.items()
                            if any(move.reversal in lot.path for lot in queue))
        item = {'候选编号': move.id, '原账分录': [move.source.display(), move.target.display()],
                '涉及分户': [list(key) for key in sorted(affected)], '待核实原因': reason}
        self.issues.append(item)
        self._track_pending(item)

    def _track_pending(self, item):
        identifier = item['候选编号']
        self.pending_items[identifier] = item
        item['期末涉及分户'] = []
        for row in item['原账分录']:
            self.pending_by_row[row['原账行号']].add(identifier)

    def mark_pending_results(self, results):
        for result in results:
            key = [result.detail_name, result.subject_code]
            for entry in result.entries:
                for identifier in entry.continuity_pending:
                    item = self.pending_items[identifier]
                    for field in ('涉及分户', '期末涉及分户'):
                        if key not in item[field]:
                            item[field].append(key)

    def _ordinary(self, row, side, cents):
        if cents <= 0:
            return
        ticket = row.code == '1121'
        queue = self.lots[row.key, -side]
        if side == -NORMAL[row.code] and is_temporary_reduction(row):
            origin = temporary_origin(row, -side)
            removed, cents = self._take(queue, cents, temporary=True, origin=origin)
            if cents and origin:
                raise ValueError(f'{row.unit} 第 {row.id} 行所引用的原暂估批次余额不足，请核实冲回额度')
            self._record_consumption(removed)
            if not cents:
                return
            item = {'候选编号': f'暂估冲回:{row.id}', '原账分录': [row.display()],
                    '涉及分户': [list(row.key)], '待核实原因': '冲回额超过可识别的暂估余额，须核对原批次'}
            self.issues.append(item)
            self._track_pending(item)
        taken, left = self._take(queue, cents, bill=row.bill if ticket and side < 0 else '',
                                 strict=bool(ticket and side < 0 and row.bill))
        self._record_consumption(taken)
        if left and ticket and side < 0 and row.bill:
            raise ValueError(f'{row.unit}/{row.bill} 指定票据余额不足，无法核销')
        pending = self.pending_by_row.get(row.id, ())
        if pending:
            for lot in self.lots[row.key, -side]:
                lot.pending = tuple(sorted(set(lot.pending).union(pending)))
        if left:
            days = (self.cutoff - row.day).days
            entry = AgingEntry(row.day.isoformat(), row.day, 0, days, self.fifo._find_bucket(days))
            self.lots[row.key, side].append(Lot(('分录', row.id, side), entry, left, bill=row.bill,
                                                temporary=bool(row.row.get('_是否暂估', False)),
                                                pending=tuple(sorted(pending))))

    def _receive_temporary(self, move, pieces):
        for lot in pieces:
            self._record(move, lot.cents, lot)
            self._add(move.target.key, move.side, replace(
                lot, path=(*lot.path, move.id), temporary=bool(move.target.row.get('_是否暂估', False))))

    @staticmethod
    def _reliable_order(move, day_vouchers):
        if move.ordered or move.kind == BILL:
            return True
        for row in (move.source, move.target):
            if not row.order_reliable and len(day_vouchers[row.key, row.day]) > 1:
                return False
        return True

    @staticmethod
    def _replay_positions(rows, moves, temporary):
        """只调整含反序承接的当天，保留各分户原有收付款次序。"""
        affected = {(m.source.scope, m.source.day) for m in moves
                    if m.source.day == m.target.day and m.source.review_group != m.target.review_group
                    and m.target.position < m.source.position and not m.source.order_reliable}
        if not affected:
            return {}
        graphs = {key: TopologicalSorter() for key in affected}
        slots = defaultdict(list)
        previous = {}
        for row in rows:
            group = row.scope, row.day
            if group in graphs:
                key = group, row.key
                graphs[group].add(row.position, *previous.get(key, ()))
                previous[key] = (row.position,)
                slots[group].append(row.position)
        for move in (*moves, *temporary):
            s, t = move.source, move.target
            group = s.scope, s.day
            if group in graphs and s.day == t.day:
                first, last = s.position, t.position
                if s.review_group == t.review_group or move.kind == TEMPORARY:
                    first, last = sorted((first, last))
                graphs[group].add(last, first)
        positions = {}
        for group, graph in graphs.items():
            try:
                graph.prepare()
            except CycleError:
                # 相互冲突的先后要求保留原序，仍然反序的承接由原有检查标为待核实。
                pass
            ready = list(graph.get_ready())
            heapify(ready)
            ordered = []
            while ready:
                pos = heappop(ready)
                ordered.append(pos)
                graph.done(pos)
                for other in graph.get_ready():
                    heappush(ready, other)
            blocked = set(slots[group]).difference(ordered)
            ordered.extend(pos for pos in slots[group] if pos in blocked)
            positions.update(zip(ordered, slots[group]))
        return positions

    def run(self, opening, rows, moves, temporary, active, *, pending=()):
        for item in pending:
            self._track_pending(item)
        identifiers = [move.id for move in (*moves, *temporary)]
        if len(identifiers) != len(set(identifiers)):
            raise ValueError('四类承接的事项编号须唯一，请核对重复的事项编号')
        earliest = {}
        day_vouchers = defaultdict(set)
        active_rows = [row for row in rows if row.key in active and row.day <= self.cutoff]
        for row in active_rows:
            earliest.setdefault(row.key, row.day)
            day_vouchers[row.key, row.day].add(row.review_group)
        opening_raw, opening_buckets = self._opening(opening, earliest, active)
        book_debits, book_credits = defaultdict(int), defaultdict(int)
        departures, arrivals = defaultdict(list), defaultdict(list)
        temp_first, temp_last = defaultdict(list), defaultdict(list)
        occupied = defaultdict(int)
        in_transit = {}

        first_departure = {}
        by_source = defaultdict(list)
        accepted = []
        for move in moves:
            if self._reliable_order(move, day_vouchers):
                accepted.append(move)
            else:
                self._pending(move, '同日涉及多个凭证，先后顺序须核实')
        replay = self._replay_positions(active_rows, accepted, temporary)

        def position(row):
            return replay.get(row.position, row.position)

        if replay:
            active_rows.sort(key=position)
        for move in accepted:
            first = move.source
            same_voucher = move.source.review_group == move.target.review_group
            if same_voucher and position(move.target) < position(first):
                first = move.target
            elif move.source.day == move.target.day and position(move.target) < position(first):
                self._pending(move, '转入行记录在转出行之前，须核实记账顺序')
                continue
            by_source[move.source.id].append(move)
            previous = first_departure.get(move.source.id)
            if previous is None or position(first) < position(previous):
                first_departure[move.source.id] = first
            arrival_row = first if same_voucher else move.target
            arrivals[arrival_row.id].append(move)
        for source_id, outgoing in by_source.items():
            # 同一转出行的指定批次先预留，各转入行仍在实际入账时承接。
            departures[first_departure[source_id].id].extend(
                sorted(outgoing, key=lambda move: not (move.origin or move.reversal)))
        for move in temporary:
            first, last = sorted((move.source, move.target), key=lambda row: (row.day, row.position))
            temp_first[first.id].append(move)
            temp_last[last.id].append(move)

        for row in active_rows:
            book_debits[row.key] += money(row.row.get('借方金额'))
            book_credits[row.key] += money(row.row.get('贷方金额'))
            for move in departures[row.id]:
                s, t = move.source, move.target
                pieces, shortage = self._take(self.lots[s.key, move.side], move.amount, strict=True,
                                               bill=s.bill if s.code == '1121' else '',
                                               prior=move.reversal, origin=move.origin)
                if shortage:
                    if move.kind == BILL:
                        raise ValueError(f'{s.unit} 转出科目或指定票据余额不足，无法承接')
                    self._pending(move, '原款批次或未冲回余额不足，须核对原账及下游事项')
                    continue
                in_transit[move.id] = pieces
                occupied[s.id, -move.side] += move.amount
                occupied[t.id, move.side] += move.amount
                if t.day > self.cutoff:
                    for lot in pieces:
                        self._record(move, lot.cents, lot, '转入记账日未到')
            for move in arrivals[row.id]:
                for lot in in_transit.pop(move.id, []):
                    self._record(move, lot.cents, lot, '已冲回' if move.reversal else '已承接')
                    path = lot.path[:-1] if move.reversal else (*lot.path, move.id)
                    entry = lot.entry
                    if move.kind == BILL:
                        hop = f'{move.target.day} {NAMES[move.source.code]}→{NAMES[move.target.code]}'
                        entry = replace(entry, bill_transfer_note='；'.join(filter(None, [entry.bill_transfer_note, hop])))
                    self._add(move.target.key, move.side,
                              replace(lot, entry=entry, path=path, bill=move.target.bill))
            for move in temp_first[row.id]:
                pieces, missing = self._take(self.lots[move.source.key, move.side], move.amount,
                                             temporary=bool(move.source.row.get('_是否暂估', False)),
                                             origin=temporary_origin(move.source, move.side))
                in_transit[move.id] = pieces
                if missing:
                    self._record(move, missing, status='原款批次待核实')
                    self._pending(move, '暂估转科目涉及的原款余额不足，须核实付款或冲回去向')
                if row.id == move.target.id and pieces:
                    # 正式先入账：原日期转给正式款；暂时重复的账面额度留到实际冲估日扣回。
                    self._receive_temporary(move, pieces)
                    days = (self.cutoff - row.day).days
                    entry = AgingEntry(row.day.isoformat(), row.day, 0, days, self.fifo._find_bucket(days))
                    self._add(row.key, move.side, Lot(('待冲额度', move.id), entry, move.amount - missing,
                                                      temporary=bool(move.source.row.get('_是否暂估', False))))
            for move in temp_last[row.id]:
                pieces = in_transit.pop(move.id, [])
                if row.id == move.target.id:
                    self._receive_temporary(move, pieces)
                elif pieces:
                    _, used = self._take(self.lots[row.key, move.side], sum(lot.cents for lot in pieces),
                                         origin=f'待冲额度:{move.id}')
                    self._ordinary(row, -move.side, used)
            for side in (NORMAL[row.code], -NORMAL[row.code]):
                marked = money(row.row.get('_转科目借方' if side == 1 else '_转科目贷方'))
                residual = row.amount(side) - marked - occupied[row.id, side]
                if residual < 0:
                    raise ValueError(f'原账第 {row.id} 行承接额度超限')
                self._ordinary(row, side, residual)

        results = []
        for key in sorted(active):
            if key not in opening_raw and key not in book_debits:
                continue
            unit, code = key
            normal_side = NORMAL[code]
            entries = []
            for side in (normal_side, -normal_side):
                by_origin = defaultdict(list)
                for lot in self.lots[key, side]:
                    by_origin[lot.key, lot.entry.bill_transfer_note, lot.pending].append(lot)
                for group in by_origin.values():
                    cents = sum(lot.cents for lot in group)
                    entry = group[0].entry
                    trace = tuple((lot.cents, lot.path) for lot in group) if any(lot.path for lot in group) else ()
                    entries.append(replace(entry, amount=cents * side * normal_side / 100,
                                           bucket_index=entry.bucket_index if side == normal_side else -1,
                                           continuity_parts=trace, continuity_origin=self._origin(group[0]),
                                           continuity_pending=group[0].pending))
            debit, credit = book_debits[key], book_credits[key]
            balance = (opening_raw[key] + debit - credit) * normal_side
            if sum(money(entry.amount) for entry in entries) != balance:
                raise ValueError(f'{unit}/{NAMES[code]} 批次与原账分户余额不平衡')
            buckets = [sum(money(e.amount) for e in entries if e.bucket_index == i) / 100
                       for i in range(len(self.buckets))]
            results.append(AgingResult(code, NAMES[code], unit, 'debit' if normal_side == 1 else 'credit',
                                       opening_raw[key] * normal_side / 100, debit / 100, credit / 100,
                                       balance / 100, entries=entries, bucket_totals=buckets,
                                       negative_balance=sum(e.amount for e in entries if e.amount < 0),
                                       opening_bucket_totals=opening_buckets[key], opening_date=self.opening_date))
        return results


def temporary_moves(records, rows):
    result = []
    for index, record in enumerate(records):
        source, target = rows[record['_转出行']], rows[record['_转入行']]
        result.append(Transfer(source, target, NORMAL[source.code], money(record['承接金额']),
                               TEMPORARY, record['承接规则'], f'暂估:{source.id}:{target.id}:{index}'))
    return result


def planned_bills(planner, opening, journal, indexed, decisions):
    result = []
    counts = defaultdict(int)
    for link in planner.plan(opening, journal, decisions):
        source, target = indexed[link['source']['id']], indexed[link['target']['id']]
        base = f'票据:{source.id}:{target.id}'
        counts[base] += 1
        identifier = base if counts[base] == 1 else f'{base}:{counts[base]}'
        result.append(Transfer(source, target, 1, link['amount'], BILL, link['basis'], identifier))
    return result
