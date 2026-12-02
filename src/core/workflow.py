"""统一业务流程：计算前确认、归集、重分类、成对对抵，返回唯一最终账龄。"""
from dataclasses import replace
from collections import defaultdict
import pandas as pd
from src.core.preflight import detect,confirmed_aliases,text
from src.core.current_accounts import ACCOUNT_RULES,CATEGORIES,CATEGORY_COLUMN,DIRECTION_COLUMN,BLANK_DETAIL,temporary_account_name,temporary_account_scope,filter_current_accounts
from src.core.orchestrator import AgingOrchestrator
from src.core.fifo_engine import FIFOEngine
from src.core.temporary_transfers import identify_temporary,mark_transfers
from src.core.receivable_bills import ReceivableBillEngine, money
from src.core.连续计龄 import ContinuityLedger, after_consuming, is_temporary_reduction, planned_bills, temporary_moves
from src.core.往来转移识别 import postings, review_transfers

PAIRS=(('应收账款','预收账款'),('预付账款','应付账款'),('其他应收款','其他应付款'),('合同资产','合同负债'))
RULES={name:(code,direction) for name,code,direction in ACCOUNT_RULES}
OPPOSITE={a:b for pair in PAIRS for a,b in (pair,pair[::-1])}

class AgingWorkflow:
    def __init__(self,cutoff_date,buckets,*,opening_date=None,opening_aging_columns=None,on_progress=None):
        self.cutoff_date=cutoff_date;self.buckets=buckets;self.opening_date=opening_date
        self.opening_aging_columns=opening_aging_columns or {};self.on_progress=on_progress
        self.source_results=[];self.reclassification_records=[];self.offset_records=[];self.confirmation_records=[]
        self.last_warnings=[];self.last_stats={};self.last_direction_log=[];self.transfer_records=[]

    @staticmethod
    def preflight(opening, journal, cutoff=None):
        if cutoff is not None and not journal.empty:
            dates = pd.to_datetime(journal['日期'], format='mixed', errors='raise')
            journal = journal.loc[dates.dt.date <= cutoff]
        # 所有分户共用一套期初。混入其他账套或币种会把不同账上的同名客户合并。
        for field in ('账套', '核算组织', '币种'):
            values = {label for table in (opening, journal) if field in table
                      for value in table[field].dropna().unique() if (label := text(value))}
            if len(values) > 1:
                raise ValueError(f'期初与序时账含多个{field}（{"、".join(sorted(values))}），请按相同口径分别计算')
        return detect(opening, journal)

    def run(self,opening,journal,*,temporary_assignments=None,name_decisions=None,include_receivable_bills=False,bill_decisions=None,transfer_decisions=None):
        temporary_assignments=temporary_assignments or {};name_decisions=name_decisions or {}
        pending=self.preflight(opening,journal,self.cutoff_date)
        for item in pending.temporary:
            if item.code not in temporary_assignments:raise ValueError(f'暂估科目 {item.code} {item.name} 尚未确认归属')
            if temporary_assignments[item.code] is not None and temporary_assignments[item.code] not in CATEGORIES:raise ValueError('暂估归属必须选择正常往来科目')
        aliases=confirmed_aliases(pending.names,name_decisions)
        self.confirmation_records=[{'类型':'科目归属','原名称':x.name,'用户决定':temporary_assignments[x.code] or '本次不纳入','依据':x.evidence} for x in pending.temporary]
        self.confirmation_records += [{'类型':'单位名称','原名称':' / '.join(x.key),'用户决定':name_decisions[x.key] or '分别计算','依据':x.evidence} for x in pending.names]
        def prepare(df,kind):
            df=df.copy()
            if '科目编码' not in df:df['科目编码']=''
            if '科目名称' not in df:df['科目名称']=''
            if kind=='journal' and '原账行号' not in df:
                df['原账行号']=range(2,len(df)+2)
            names=df['科目名称'].fillna('').astype(str)
            is_bill=names.str.contains('应收票据') | (df['科目编码'].astype(str).str.startswith('1121') & ~names.str.contains('|'.join(CATEGORIES)))
            is_bill &= ~names.str.contains('坏账准备|减值准备')
            if include_receivable_bills:
                df['_账龄原行序'] = range(len(df))
            selected=filter_current_accounts(df[~is_bill] if include_receivable_bills else df,data_kind=kind,source_label=kind).dataframe
            selected['_原科目编码']=selected.get('原科目编码',selected['科目编码']);selected['_原单位名称']=selected['明细名称']
            selected['_原科目名称']=selected.get('原科目名称',selected['_原科目名称'])
            selected['_是否暂估']=[bool(temporary_account_name(r['科目名称'],r['科目编码'])) for _,r in selected.iterrows()]
            selected[CATEGORY_COLUMN] = [
                temporary_assignments.get(temporary_account_scope(code, name)) if temporary else category
                for code, name, temporary, category in zip(selected['科目编码'], selected['科目名称'],
                                                           selected['_是否暂估'], selected[CATEGORY_COLUMN])
            ]
            selected = selected.loc[selected[CATEGORY_COLUMN].notna()].copy()
            selected['科目编码'] = selected[CATEGORY_COLUMN].map(lambda category: RULES[category][0])
            selected['科目名称'] = selected[CATEGORY_COLUMN]
            selected[DIRECTION_COLUMN] = selected[CATEGORY_COLUMN].map(lambda category: RULES[category][1])
            selected['明细名称'] = selected['明细名称'].map(lambda name: aliases.get(name, name))
            if include_receivable_bills:
                bills=df[is_bill].copy()
                bills['_原科目编码']=bills.get('原科目编码',bills['科目编码'])
                bills['_原科目名称']=bills.get('原科目名称',bills['科目名称'])
                bills['_原单位名称']=bills['明细名称']
                bills['明细名称']=bills['明细名称'].map(lambda name:aliases.get(name,name))
                bills['科目编码']='1121';bills['科目名称']='应收票据'
                bills[CATEGORY_COLUMN]='应收票据';bills[DIRECTION_COLUMN]='debit';bills['_是否暂估']=False
                selected=pd.concat([selected,bills],ignore_index=True).sort_values('_账龄原行序').drop(columns='_账龄原行序')
            return selected
        self.opening_input=prepare(opening,'opening');self.journal_input=prepare(journal,'journal')
        if self.opening_aging_columns and self.opening_date is None and not self.opening_input.empty:
            if (self.opening_input['借方余额'] != self.opening_input['贷方余额']).any():
                raise ValueError('有期初账龄分档时须提供期初日期')
        self.journal_input,self.temporary_identification_records=identify_temporary(self.journal_input,self.cutoff_date)
        self.journal_input,self.transfer_records=mark_transfers(self.journal_input,self.cutoff_date)
        rows = postings(self.journal_input)
        indexed = {row.id: row for row in rows}
        temporary = temporary_moves(self.transfer_records, indexed)
        reserved = defaultdict(int)
        ticket_links = []
        active = {link.source.key for link in temporary}
        active.update(row.key for row in rows if row.day <= self.cutoff_date and is_temporary_reduction(row))
        self.bill_transfer_records = []
        self.bill_policy_records = []
        if include_receivable_bills:
            planner = ReceivableBillEngine(self.cutoff_date, self.buckets, opening_date=self.opening_date,
                                           opening_aging_columns=self.opening_aging_columns)
            ticket_links = planned_bills(planner, self.opening_input, self.journal_input, indexed, bill_decisions)
            self.bill_policy_records = planner.policy_records
            for item in self.bill_policy_records:
                reserved[item['转出行'], -1] += money(item['金额'])
                reserved[item['转入行'], 1] += money(item['金额'])
            for frame in (self.opening_input, self.journal_input):
                ticket = frame[frame['科目编码'].isin(('1121', '1122'))]
                active.update(zip(ticket['明细名称'], ticket['科目编码']))
        links, self.transfer_review = review_transfers(
            self.opening_input, rows, cutoff=self.cutoff_date, decisions=transfer_decisions,
            reserved=reserved, raw_journal=journal,
        )
        for link in links:
            active.add(link.source.key)
            active.add(link.target.key)

        pending_items = [*self.transfer_review['待核实'], *self.transfer_review['模型复核']]
        for item in pending_items:
            active.update(tuple(key) for key in item['涉及分户'])

        def outside_replay(frame):
            mask = [(unit, code) not in active for unit, code in zip(frame['明细名称'], frame['科目编码'])]
            return frame.loc[mask]

        orch = AgingOrchestrator(self.cutoff_date, self.buckets, opening_date=self.opening_date,
                                 opening_aging_columns=self.opening_aging_columns, on_progress=self.on_progress)
        source = orch.run(outside_replay(self.opening_input), outside_replay(self.journal_input))
        ledger = ContinuityLedger(self.cutoff_date, self.buckets, self.opening_date, self.opening_aging_columns)
        source += ledger.run(self.opening_input, rows, [*ticket_links, *links], temporary, active,
                             pending=pending_items)
        self.continuity_records = ledger.records
        self.continuity_consumed = ledger.consumed
        self.bill_transfer_records = ledger.bill_records
        self.transfer_review['待核实'].extend(ledger.issues)
        self.source_results=source;self.last_warnings=orch.last_warnings;self.last_stats=orch.last_stats;self.last_direction_log=orch.last_direction_log
        self.reclassification_records=[];positive=[]
        for r in source:
            if r.subject_name=='应收票据' and r.closing_balance<-.005:
                raise ValueError(f'{r.detail_name}应收票据为贷方余额{-r.closing_balance:,.2f}元，需核对票据收付及结算客户，不能自动改列预收账款')
            if r.closing_balance>=-.005:positive.append(r);continue
            target=OPPOSITE[r.subject_name];code,direction=RULES[target]
            engine = FIFOEngine(self.cutoff_date, self.buckets, direction)
            if (r.detail_name, r.subject_code) in active:
                entries = [replace(e, amount=-e.amount, bucket_index=engine._find_bucket(e.days))
                           for e in r.entries if e.amount < 0]
                converted = replace(r, subject_code=code, subject_name=target, direction=direction,
                                    opening_balance=-r.opening_balance, closing_balance=-r.closing_balance,
                                    negative_balance=0, entries=entries,
                                    bucket_totals=[sum(e.amount for e in entries if e.bucket_index == i)
                                                   for i in range(len(self.buckets))])
            else:
                txn=self.journal_input[(self.journal_input['科目编码']==r.subject_code)&(self.journal_input['明细名称']==r.detail_name)]
                transactions=[{'date':x['日期'].date() if hasattr(x['日期'],'date') else x['日期'],'debit':float(x['借方金额'] or 0),'credit':float(x['贷方金额'] or 0),'_转科目借方':x.get('_转科目借方',0),'_转科目贷方':x.get('_转科目贷方',0)} for _,x in txn.iterrows() if pd.notna(x['日期']) and (x['日期'].date() if hasattr(x['日期'],'date') else x['日期'])<=self.cutoff_date]
                opening_buckets=[-x for x in r.opening_bucket_totals] if r.opening_balance<0 and r.opening_bucket_totals else None
                ranges=[k for k in sorted(self.opening_aging_columns)] if opening_buckets else None
                converted=engine.calculate(code,target,r.detail_name,-r.opening_balance,transactions,opening_buckets=opening_buckets,opening_date=self.opening_date,opening_bucket_ranges=ranges)
            if money(converted.closing_balance) != -money(r.closing_balance):raise ValueError('重分类金额不平衡')
            # 来源随每笔余额层保留，合并和对抵后仍能区分普通款项与重分类转入款项。
            converted.entries=[replace(e,reclassified_from=r.subject_name,reclassification_total=round(-r.closing_balance,2)) for e in converted.entries]
            positive.append(converted)
            self.reclassification_records.append({'单位':r.detail_name,'原科目':r.subject_name,'原余额':round(r.closing_balance,2),'转入科目':target,'重分类金额':round(converted.closing_balance,2),'说明':'按转入科目的借贷性质重新追溯发生额计算账龄'})
        final = self._offset(positive)
        ledger.mark_pending_results(final)
        return final

    def _offset(self,results):
        grouped=defaultdict(list);self.offset_records=[];final=[]
        for number,r in enumerate(results):
            if abs(r.closing_balance)<.005:continue
            if r.subject_name=='应收票据':
                final.append(r);continue
            pair=next(p for p in PAIRS if r.subject_name in p)
            # 无明细时不能认定为同一单位，按原科目隔离列示。
            key=(pair,r.detail_name, r.subject_name if r.detail_name==BLANK_DETAIL else '')
            grouped[key].append(r)
        for (pair,unit,_),items in sorted(grouped.items()):
            amounts={name:round(sum(x.closing_balance for x in items if x.subject_name==name),2) for name in pair}
            offset=min(amounts.values());net=round(amounts[pair[0]]-amounts[pair[1]],2)
            self.offset_records.append({'往来组合':' / '.join(pair),'单位':unit,'资产侧余额':amounts[pair[0]],'负债侧余额':amounts[pair[1]],'对抵金额':offset,'最终借方净额':net})
            if abs(net)<.005:continue
            target=pair[0] if net>0 else pair[1];surviving=[x for x in items if x.subject_name==target]
            first=surviving[0];entries=[replace(e) for x in surviving for e in x.entries if e.amount>0];remaining=offset
            # 同档也按实际来源的账龄从老到新扣减，追溯明细与最终分档一致。
            for index in sorted(range(len(entries)),key=lambda i:(entries[i].bucket_index,entries[i].days),reverse=True):
                e=entries[index];consumed=min(e.amount,remaining)
                entries[index]=after_consuming(e,consumed) if e.continuity_parts else replace(e,amount=e.amount-consumed);remaining-=consumed
            entries=[e for e in entries if e.amount>.000000001]
            buckets=[sum(e.amount for e in entries if e.bucket_index==i) for i in range(len(self.buckets))]
            if money(sum(buckets)) != abs(money(net)):raise ValueError(f'{unit} 最终账龄分档不平衡')
            final.append(replace(first,entries=entries,bucket_totals=buckets,negative_balance=0,closing_balance=abs(net)))
        return final
