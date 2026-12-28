# -*- coding: utf-8 -*-
"""
請求書取込が「確定」しているかの判定。

請求書取込＝支払うべき請求書を確定させる工程、突合＝確定した請求書の金額を合わせる工程。
確定していない請求書を突合しても意味が無いので、確定するまで後ろの工程には入れない
（2026-12-28 ユーザー決定）。解決する場所も取込だけにし、後ろの工程では直させない。

確定の条件：支払う請求書すべてについて
  1. どの取引先の請求書か分かる（社名が読めている）
  2. 1つの取引先に1枚だけ結びついている（2枚以上が正しいなら人がそう確定させている）

2026-12-28: 明細PDF（会社名なし→ `<UNKNOWN>`）と、社名を読み違えた写しが、別名を通して
本体の請求書と同じ取引先に結びついた。突合は1枚ずつ発注額と比べるため両方『一致』になり、
振込CSVに同じ支払いが2行出た。当時の重複警告は読み取った社名どうしで比べていたので出なかった。
→ 判定は必ず**マスタで引いた後の取引先**で行う。

本当に2枚とも払う月は『複数請求OK』を付ける。その場合だけ合算して1つの支払いとして扱う。
"""
from . import matching

OK_FIELD = "複数請求OK"
_NOT_COUNTED = ("対象外", "口座振替")


def is_live(inv):
    """支払いの対象として数える請求書か（対象外・口座振替・保留は数えない）。"""
    return (inv.get("突合状態") not in _NOT_COUNTED
            and inv.get("ステータス") != "保留")


def supplier_key(inv, look):
    """マスタで引いた取引先名。マスタに無ければ正規化した社名（読めなければ空）。"""
    name = inv.get("会社名", "")
    m = matching.lookup_master(look, name)
    return m["会社名"] if m else matching.normalize_name(name)


def group(invoices, look):
    """{取引先: [請求書...]}。2枚以上のものだけ返す。"""
    out = {}
    for inv in invoices:
        if not is_live(inv):
            continue
        key = supplier_key(inv, look)
        if key:
            out.setdefault(key, []).append(inv)
    return {k: v for k, v in out.items() if len(v) > 1}


def is_approved(recs):
    """全部に『複数請求OK』が付いているか。後から1枚増えたら、また未確認に戻る。"""
    return all(r.get(OK_FIELD) for r in recs)


def unresolved(invoices, look):
    return {k: v for k, v in group(invoices, look).items() if not is_approved(v)}


def unnamed(invoices):
    """社名が読めておらず、どの取引先の請求書か決まっていないもの。"""
    return [i for i in invoices if is_live(i) and not matching.normalize_name(i.get("会社名", ""))]


def is_confirmed(invoices, look):
    return not unresolved(invoices, look) and not unnamed(invoices)


def merge_records(records):
    """振込の明細を取引先ごとに1行へまとめる（金額は合算、並びは最初に出た位置）。"""
    out = {}
    for r in records:
        if r["_key"] in out:
            out[r["_key"]]["金額"] += r["金額"]
        else:
            out[r["_key"]] = dict(r)
    return list(out.values())
