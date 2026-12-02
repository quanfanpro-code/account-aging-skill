# -*- coding: utf-8 -*-
"""往来科目范围：排查一级科目中的疑似往来科目，经客户确认后按声明类别纳入。"""
import pandas as pd
from src.core.current_accounts import ACCOUNT_RULES, classify_current_account, _subject_code

CATEGORIES = tuple(rule[0] for rule in ACCOUNT_RULES)
PREFIXES = tuple(rule[1] for rule in ACCOUNT_RULES)
KEYWORDS = ('往来', '暂估', '代扣')
BLANK = '（未填明细）'


def _text(value) -> str:
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return ''
    return str(value).strip()


def _level1(code) -> str:
    value = _subject_code(code)
    return value[:4] if value.isdigit() and len(value) >= 4 else ''


def suspect_subjects(opening: pd.DataFrame, journal: pd.DataFrame) -> list[dict]:
    """只扫一级科目：八类与票据之外，名称含往来字样或期初借贷双向均有余额的视为疑似。"""
    rows = []
    for kind, frame, debit_col, credit_col in (
            ('期初', opening, '借方余额', '贷方余额'), ('期间', journal, '借方金额', '贷方金额')):
        if frame is None or frame.empty:
            continue
        for _, row in frame.iterrows():
            match = classify_current_account(row.get('科目编码'), _text(row.get('科目名称')))
            if match.status != 'ignored' or match.ignored_reason != '非八类往来':
                continue
            level = _level1(row.get('科目编码'))
            if not level:
                continue
            debit = float(pd.to_numeric(row.get(debit_col), errors='coerce') or 0)
            credit = float(pd.to_numeric(row.get(credit_col), errors='coerce') or 0)
            rows.append({'kind': kind, 'level': level, 'name': _text(row.get('科目名称')),
                         'unit': _text(row.get('明细名称')), 'debit': debit, 'credit': credit})
    grouped: dict[str, dict] = {}
    for item in rows:
        group = grouped.setdefault(item['level'], {
            '一级编码': item['level'], '科目名称样例': '', '依据': '',
            '期初借方余额': 0.0, '期初贷方余额': 0.0, '期间借方发生': 0.0, '期间贷方发生': 0.0,
            '涉及行数': 0, '关键词命中': False})
        group['涉及行数'] += 1
        if not group['科目名称样例'] and item['name'] and item['unit'] not in ('', BLANK):
            group['科目名称样例'] = f"{item['name']}（{item['unit']}）"
        if any(word in item['name'] for word in KEYWORDS):
            group['关键词命中'] = True
        if item['kind'] == '期初':
            group['期初借方余额'] += item['debit']
            group['期初贷方余额'] += item['credit']
        else:
            group['期间借方发生'] += item['debit']
            group['期间贷方发生'] += item['credit']
    suspects = []
    for level in sorted(grouped):
        group = grouped[level]
        two_sided = group['期初借方余额'] > 0.005 and group['期初贷方余额'] > 0.005
        if not (group['关键词命中'] or two_sided):
            continue
        group['依据'] = '科目名称含往来性质字样' if group['关键词命中'] else '同一一级科目期初借贷双方均有余额'
        suspects.append(group)
    return suspects


def apply_subject_scope(journal: pd.DataFrame, opening: pd.DataFrame, config: dict) -> None:
    """把声明纳入的一级科目行改写为声明类别名，原名称保留在“原科目名称”列。"""
    mapping = {}
    for item in config.get('subject_scope') or []:
        level = str(item.get('一级编码', '')).strip()
        category = str(item.get('类别', '')).strip()
        if category not in CATEGORIES:
            raise ValueError(f'科目范围声明的类别必须是八类之一：{level} → {category}')
        if any(level.startswith(prefix) for prefix in PREFIXES):
            raise ValueError(f'{level} 属于八类标准科目，无需声明纳入，也不允许改类')
        if level:
            mapping[level] = category
    if not mapping:
        return
    for frame in (journal, opening):
        if frame is None or frame.empty or '科目编码' not in frame.columns:
            continue
        levels = frame['科目编码'].map(_level1)
        hit = levels.isin(mapping) & levels.ne('')
        if not hit.any():
            continue
        if '原科目名称' not in frame.columns:
            frame['原科目名称'] = frame['科目名称'].map(_text)
        for index in frame.index[hit]:
            frame.at[index, '科目名称'] = mapping[levels.at[index]]
