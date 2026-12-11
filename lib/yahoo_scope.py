# -*- coding: utf-8 -*-
"""
Yahooで売らない商品の正本（2026-12-11 ユーザー決定の運用）。

**NEの商品区分が「受注発注」の商品は、Yahooでは売らない。**
基準は NE の商品区分だけで見る。Yahooに登録があるかどうかでは判断しない
（受注発注でもYahooに登録が残っている商品も、登録の無い商品もある）。

区分は NE 商品マスタの週次同期（master_auto_*、lib/ne_api/master_sync.py の
「商品区分」列）から読む。列が無い・コードがマスタに無いときは「分からない」とし、
**対象外に丸めない**（今までどおり処理する。推測で外すと、売っている商品の更新が黙って止まる）。

使っている所:
  - 入荷登録⑥ Yahoo配送グループ（lib/receiving/runner.py）
  - 毎朝の反映確認（batch/yahoo_queue_watch.py）
  - 価格改定の Yahoo 販売価格（API: lib/pricing/apply.py の build_tasks／
    バックアップの yahoo_data.csv: pages/20_💰_価格改定.py）
"""
from lib.pricing import masters

KUBUN_COLUMN = "商品区分"
NOT_SOLD_ON_YAHOO = frozenset({"受注発注"})
REASON = "受注発注はYahooで売らない運用のため対象外"


def goods_type_map(master_df):
    """商品マスタ → {コード(小文字): 商品区分}。親コード（枝番を除いた商品管理番号）でも引ける。

    親コードは、配下の全コードが同じ区分のときだけ入れる（混ざっていれば「分からない」）。
    列が無ければ空の dict（＝全部「分からない」）。
    """
    if master_df is None or KUBUN_COLUMN not in getattr(master_df, "columns", []) \
            or "商品コード" not in master_df.columns:
        return {}
    out, parents = {}, {}
    for code, kubun in zip(master_df["商品コード"], master_df[KUBUN_COLUMN]):
        code = masters.norm_key(code).lower()
        kubun = str(kubun if kubun is not None else "").strip()
        if not code or kubun.lower() in ("", "nan", "none"):
            continue
        out[code] = kubun
        parents.setdefault(masters.parent_code(code), set()).add(kubun)
    for parent, kinds in parents.items():
        if parent not in out and len(kinds) == 1:
            out[parent] = next(iter(kinds))
    return out


def split_yahoo_records(records, kubun_map):
    """Yahooへ送る価格の行 [{code, price}] から受注発注を外す。返り値: (残す行, 外したコード)。"""
    kept, excluded = [], []
    for r in records:
        (excluded.append(r["code"]) if not_sold_on_yahoo(r["code"], kubun_map)
         else kept.append(r))
    return kept, excluded


def not_sold_on_yahoo(code, kubun_map):
    """NEの区分が受注発注なら True。区分が分からなければ False（対象外に丸めない）。"""
    return (kubun_map or {}).get(str(code).strip().lower(), "") in NOT_SOLD_ON_YAHOO
