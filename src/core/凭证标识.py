# -*- coding: utf-8 -*-
"""凭证唯一标识：年-期间-原编号，避免按月重编的同号凭证跨期串组。"""
import pandas as pd


def _text(value) -> str:
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return ''
    return str(value).strip()


def voucher_key(row) -> str:
    """同凭证归组、票据互转、转移识别统一用凭证标识；无标识时退用原凭证号。"""
    return _text(row.get('凭证标识')) or _text(row.get('凭证号'))


def compose_voucher_ids(journal: pd.DataFrame) -> None:
    """读入序时账后统一拼凭证标识；期间列缺失时用日期年月（日期已在前置校验保证有效）。"""
    if '凭证号' not in journal.columns:
        return
    voucher = journal['凭证号'].map(_text)
    period = journal['期间'].map(_text) if '期间' in journal.columns else journal['日期'].dt.strftime('%Y-%m')
    composed = journal['日期'].dt.strftime('%Y').str.cat(period, sep='-').str.cat(voucher, sep='-')
    journal['凭证标识'] = composed.where(voucher != '', '')
