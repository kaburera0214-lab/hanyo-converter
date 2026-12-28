# -*- coding: utf-8 -*-
"""
請求書に付いてくる明細・納品書を見分けて、自動で「突合しない」にする判定。

2026-12-28: 毎月届く『請求書明細（納品書）』（社名も振込先も無い）を請求書として取り込み、
二重払いになりかけた。明細はそもそも支払う請求書ではないので、取込で外す（ユーザー決定）。

- 外すのは**同じ金額の本体の請求書があるときだけ**。明細しか届いていない月に外すと払い漏れになる
- 何をなぜ外したかは必ず画面に出し、戻せるようにする（ユーザー指示：見える化）
"""
from . import duplicates as D, matching

KIND = "書類の種類"
DETAIL = "detail"
MEMO = "【自動で対象外】"       # 登録後も理由が分かるよう、抽出メモの先頭に残す


def is_detail(data):
    """AIが明細と判定し、振込先の口座も書かれていないもの。口座があれば請求書として扱う。"""
    return data.get(KIND) == DETAIL and not str(data.get("口座番号") or "").strip()


def _amounts(d):
    return {int(d.get(k) or 0) for k in ("当月請求額", "今回請求額")} - {0}


def find_body(detail, others, look):
    """明細と同じ金額の、支払い対象の請求書を返す。無ければ None。"""
    key = D.supplier_key(detail, look)
    for o in others:
        if o is detail or is_detail(o) or not D.is_live(o) or not (_amounts(o) & _amounts(detail)):
            continue
        okey = D.supplier_key(o, look)
        if okey and (not key or key == okey):   # 明細に社名があるなら同じ取引先に限る
            return o
    return None


def reason(body, look):
    return (f"明細・納品書のため。本体は {D.supplier_key(body, look)} "
            f"{int(body.get('当月請求額') or 0):,}円"
            f"（{body.get('ファイルリンク') or body.get('_file') or 'ファイル名なし'}）")


def excluded(invoices):
    """登録済みのうち対象外にしたもの [(自動か, 請求書)]。自動を先に並べる。"""
    rows = [(str(i.get("抽出メモ") or "").startswith(MEMO), i)
            for i in invoices if i.get("突合状態") == "対象外"]
    return sorted(rows, key=lambda r: not r[0])
