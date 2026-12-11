# -*- coding: utf-8 -*-
"""
受注発注はYahooで売らない（正本 lib/yahoo_scope.py・2026-12-11 ユーザー決定）。

基準は NE の商品区分だけ。Yahooに登録があるかどうかでは判断しない。
artc7675（木製エスカレーター式コースタークラフトキット・受注発注）が配送グループの
反映待ちに14日間残り、毎朝の点検が赤になっていた件を固定する。
"""
import os
import sys

import pandas as pd

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from batch import st_shim  # noqa: E402

st_shim.install()

from batch import yahoo_queue_watch as w          # noqa: E402
from lib import master_store, yahoo_scope         # noqa: E402
from lib.receiving import runner                  # noqa: E402
from lib.receiving import yahoo_queue as yq       # noqa: E402
from lib.yahoo_api import items as yitems         # noqa: E402

MASTER = pd.DataFrame([
    {"商品コード": "artc7675", "商品区分": "受注発注"},
    {"商品コード": "kira0001", "商品区分": "通常"},
    {"商品コード": "gais0020-01", "商品区分": "受注発注"},
    {"商品コード": "gais0020-02", "商品区分": "受注発注"},
    {"商品コード": "mix0001-01", "商品区分": "受注発注"},
    {"商品コード": "mix0001-02", "商品区分": "通常"},
])


def test_judged_by_ne_kubun_only():
    m = yahoo_scope.goods_type_map(MASTER)
    assert yahoo_scope.not_sold_on_yahoo("artc7675", m)
    assert yahoo_scope.not_sold_on_yahoo("ARTC7675", m)
    assert not yahoo_scope.not_sold_on_yahoo("kira0001", m)
    # 商品管理番号（親）でも引ける。全部が受注発注のときだけ
    assert yahoo_scope.not_sold_on_yahoo("gais0020", m)
    assert not yahoo_scope.not_sold_on_yahoo("mix0001", m)


def test_unknown_kubun_is_not_excluded():
    """区分が読めない・マスタに無いときは外さない（推測で対象外に丸めない）。"""
    assert yahoo_scope.goods_type_map(pd.DataFrame([{"商品コード": "artc7675"}])) == {}
    assert yahoo_scope.goods_type_map(None) == {}
    assert not yahoo_scope.not_sold_on_yahoo("zzzz0001", yahoo_scope.goods_type_map(MASTER))


def test_receiving_skips_juchu_hacchu_without_touching_yahoo(monkeypatch):
    """入荷登録⑥: 受注発注はYahooを読まず、積まず、スキップと出す。登録の有無は見ない。"""
    queued, resolved, asked = [], [], []
    monkeypatch.setattr(yq, "append_delivery", lambda rows, folder: queued.extend(rows))
    monkeypatch.setattr(yq, "resolve_delivery",
                        lambda codes, folder, reason="reflected":
                        resolved.append((list(codes), reason)) or len(codes))
    monkeypatch.setattr(yitems, "get_item_status",
                        lambda codes: asked.extend(codes) or {})

    results, failed = [], {}
    runner._yahoo_delivery({"rows": [{"code": "artc7675", "便種": "宅配便"}],
                            "group_no": {"宅配便": "1"}, "group_bins": {"1": "宅配便"},
                            "goods_type": yahoo_scope.goods_type_map(MASTER),
                            "folder": "F"}, results, failed, None)

    assert asked == [] and queued == []
    assert resolved == [(["artc7675"], "juchu_hacchu")]
    assert [r["状態"] for r in results] == ["スキップ"]
    assert "yahoo_delivery" not in failed


def test_watch_drops_juchu_hacchu_from_queue(monkeypatch):
    """毎朝の点検: 受注発注はキューから外し、残りだけを確認する。"""
    queue = pd.DataFrame([{"code": "artc7675", yq.DELIVERY_VALUE_COLUMN: "宅配便"},
                          {"code": "kira0001", yq.DELIVERY_VALUE_COLUMN: "宅配便"}])
    resolved = []
    monkeypatch.setattr(master_store, "load_master", lambda: (MASTER, "test"))
    monkeypatch.setattr(yq, "resolve_delivery",
                        lambda codes, folder, reason="reflected":
                        resolved.append((list(codes), reason)) or len(codes))
    monkeypatch.setattr(yq, "load_delivery", lambda folder: queue[queue["code"] != "artc7675"])
    left = w._drop_not_sold_on_yahoo(queue, "F")
    assert resolved == [(["artc7675"], "juchu_hacchu")]
    assert list(left["code"]) == ["kira0001"]


def test_watch_keeps_queue_when_kubun_unreadable(monkeypatch):
    queue = pd.DataFrame([{"code": "artc7675", yq.DELIVERY_VALUE_COLUMN: "宅配便"}])
    monkeypatch.setattr(master_store, "load_master", lambda: (None, "読めない"))
    monkeypatch.setattr(yq, "resolve_delivery", lambda *a, **k: (_ for _ in ()).throw(AssertionError))
    assert list(w._drop_not_sold_on_yahoo(queue, "F")["code"]) == ["artc7675"]


def test_pricing_does_not_send_yahoo_price_for_juchu_hacchu():
    """価格改定: 受注発注はYahoo価格のタスクに入れず、注記に出す。楽天・NEには影響しない。"""
    from lib.pricing import apply
    df = pd.DataFrame([
        {"商品コード": "artc7675", "NE売価": 1000, "新下代": 500, "楽天販売価格": 1200,
         "Yahoo販売価格": 1200},
        {"商品コード": "kira0001", "NE売価": 2000, "新下代": 900, "楽天販売価格": 2400,
         "Yahoo販売価格": 2400},
    ])
    rows = [{"商品コード": r["商品コード"], "楽天販売価格": r["楽天販売価格"],
             "Yahoo販売価格": r["Yahoo販売価格"]} for _, r in df.iterrows()]
    from lib.pricing import export as ex
    records, _ = ex.yahoo_rows(rows, {})
    kept, excluded = yahoo_scope.split_yahoo_records(records, yahoo_scope.goods_type_map(MASTER))
    assert [r["code"] for r in kept] == ["kira0001"] and excluded == ["artc7675"]
    # 区分が分からなければ外さない
    kept2, excluded2 = yahoo_scope.split_yahoo_records(records, {})
    assert len(kept2) == 2 and excluded2 == []
    assert "kubun_map" in apply.build_tasks.__code__.co_varnames
