# -*- coding: utf-8 -*-
"""
Yahooは「登録されていれば更新してよい、未登録なら無視」（2026-12-11 ユーザー）。
配送グループでも価格改定と同じく、未登録は対象外。商品区分（受注発注など）では判断しない。

価格改定（⑤）は以前から it-02002 を「対象外」にしていたが、配送グループ（⑥）だけは
「失敗」として反映確認待ちのキューに積み、毎朝の点検が赤になり続けていた
（2026-12-11 artc7675 木製エスカレーター式コースタークラフトキットで14日間）。
⑤と⑥・毎朝の点検で、未登録の扱いが揃っていることを固定する。
"""
import os
import sys

import pandas as pd

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from batch import st_shim  # noqa: E402

st_shim.install()

from batch import yahoo_queue_watch as w          # noqa: E402
from lib.receiving import runner                  # noqa: E402
from lib.receiving import yahoo_delivery as ydv   # noqa: E402
from lib.receiving import yahoo_queue as yq       # noqa: E402
from lib.yahoo_api import items as yitems         # noqa: E402


def _status(state, postage=None):
    return {"state": state, "postage_set": postage, "product_category": "2500", "message": ""}


def test_watch_treats_unregistered_as_out_of_scope(monkeypatch):
    """点検: 未登録は「未反映」に数えず、対象外として外す側に入る。"""
    monkeypatch.setattr(yitems, "get_item_status", lambda codes: {
        "artc7675": _status(yitems.STATE_NOT_FOUND),
        "kira0001": _status(yitems.STATE_OK, "1"),
        "x0001": _status(yitems.STATE_OK, "2"),
    })
    df = pd.DataFrame([
        {"code": "artc7675", yq.DELIVERY_VALUE_COLUMN: "宅配便"},
        {"code": "kira0001", yq.DELIVERY_VALUE_COLUMN: "宅配便"},
        {"code": "x0001", yq.DELIVERY_VALUE_COLUMN: "宅配便"},
    ])
    monkeypatch.setattr(yq, "expected_no", lambda row, group_no: "1")
    done, unregistered, pending = w._reflected_codes(df, {"宅配便": "1"})
    assert done == ["kira0001"]
    assert unregistered == ["artc7675"]
    assert len(pending) == 1 and pending[0].startswith("x0001")


def test_receiving_does_not_queue_unregistered_and_reports_skip(monkeypatch):
    """入荷登録⑥: 未登録はキューに積まず、失敗ではなく「スキップ（対象外）」と出す。"""
    queued, resolved = [], []
    monkeypatch.setattr(yq, "append_delivery", lambda rows, folder: queued.extend(rows))
    monkeypatch.setattr(yq, "resolve_delivery",
                        lambda codes, folder, reason=yq.REASON_REFLECTED:
                        resolved.append((list(codes), reason)) or len(codes))
    from lib.yahoo_api import client as yclient
    monkeypatch.setattr(yclient, "access_token", lambda: "t")
    monkeypatch.setattr(yitems, "get_item_status",
                        lambda codes: {"artc7675": _status(yitems.STATE_NOT_FOUND)})

    results, failed = [], {}
    runner._yahoo_delivery({"rows": [{"code": "artc7675", "便種": "宅配便"}],
                            "group_no": {"宅配便": "1", "メール便": "2"},
                            "group_bins": {"1": "宅配便", "2": "メール便"},
                            "folder": "F"}, results, failed, None)

    assert queued == []
    assert resolved == [(["artc7675"], yq.REASON_UNREGISTERED)]
    assert [r["状態"] for r in results] == ["スキップ"]
    assert "yahoo_delivery" not in failed


def test_classify_still_separates_unregistered():
    """判定そのものは今までどおり未登録を分けて返す（扱いだけを対象外に揃えた）。"""
    plan = ydv.classify([{"code": "artc7675", "便種": "宅配便"}],
                        {"artc7675": _status(yitems.STATE_NOT_FOUND)},
                        {"宅配便": "1"}, {"1": "宅配便"})
    assert [r["code"] for r in plan.not_found] == ["artc7675"] and plan.to_update == []


def test_stale_alert_is_thinned_out(monkeypatch):
    """滞留の通知は alert_today の日だけ出す（関数を作っただけで呼んでいなかった）。"""
    import inspect
    assert "alert_today(age)" in inspect.getsource(w.main)
    assert [d for d in range(0, 20) if w.alert_today(d, 3)] == [3, 10, 17]
