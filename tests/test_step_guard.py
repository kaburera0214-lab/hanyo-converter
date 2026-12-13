# -*- coding: utf-8 -*-
"""段の途中で想定外の例外が起きても、先に済んだ段の結果を消さない。

2026-12-13 入荷登録 artc7588: NE・楽天は更新済みなのに、Yahoo の段の ImportError で
実行全体が止まり、表が「失敗1件」だけになった。
"""
from lib.pricing import apply
from lib.receiving import runner
from lib.step_guard import run_step


def test_run_step_records_failure_and_keeps_going():
    results, failed = [{"ステップ": "前の段", "状態": "成功"}], {}

    def boom():
        raise ImportError("cannot import name 'x'")

    run_step("⑥ 段", "k", [1, 2], results, failed, boom)
    assert results[0]["状態"] == "成功"
    assert results[1]["状態"] == "失敗" and "ImportError" in results[1]["メッセージ"]
    assert failed == {"k": [1, 2]}

    run_step("空の段", "e", [], results, failed, boom)   # 対象が無ければ何もしない
    assert len(results) == 2 and "e" not in failed


def test_receiving_keeps_ne_and_rakuten_when_yahoo_crashes(monkeypatch):
    calls = []

    def ne_ok(step, rows, results, failed, key, on_step):
        calls.append(step)
        results.append({"ステップ": step, "対象": "1件", "状態": "成功", "メッセージ": ""})

    def rk_ok(step, items, results, failed, key, on_step, fn, describe):
        calls.append(step)
        results.append({"ステップ": step, "対象": "1件", "状態": "成功", "メッセージ": ""})

    def y_price_boom(*a, **k):
        raise RuntimeError("yahoo price down")

    def y_dv_boom(*a, **k):
        raise ImportError("cannot import name 'yahoo_scope' from 'lib'")

    monkeypatch.setattr(runner.goods, "find_existing", lambda codes: None)
    monkeypatch.setattr(runner, "_ne_batch", ne_ok)
    monkeypatch.setattr(runner, "_rakuten_each", rk_ok)
    monkeypatch.setattr(runner, "_yahoo_prices", y_price_boom)
    monkeypatch.setattr(runner, "_yahoo_delivery", y_dv_boom)

    dv = {"rows": [{"code": "artc7588", "便種": "メール便"}]}
    results, failed = runner.execute({
        "ne_main": [{"syohin_code": "artc7588", "location": "MB2-FAST", "org1": "nekop"}],
        "rakuten_delivery": [{"商品管理番号": "artc7588", "旧便種": "宅配便",
                              "新便種": "メール便", "group_id": 1}],
        "yahoo_price": {"artc7588": 1000},
        "yahoo_delivery": dv})

    by_step = {r["ステップ"]: r["状態"] for r in results}
    assert by_step[runner.STEP_NE_MAIN] == "成功"
    assert by_step[runner.STEP_RAKUTEN_DELIVERY] == "成功"
    assert by_step[runner.STEP_YAHOO_PRICE] == "失敗"      # 価格が落ちても配送グループの段へ進む
    assert by_step[runner.STEP_YAHOO_DELIVERY] == "失敗"
    assert failed == {"yahoo_price": {"artc7588": 1000}, "yahoo_delivery": dv}


def test_pricing_keeps_ne_when_rakuten_crashes(monkeypatch):
    def ne_ok(rows, results, failed, on_step):
        results.append({"ステップ": apply.STEP_NE, "対象": "1件", "状態": "成功", "メッセージ": ""})

    def rk_boom(*a, **k):
        raise KeyError("sku_prices")

    def y_ok(price_by_code, results, failed, on_step):
        results.append({"ステップ": apply.STEP_YAHOO, "対象": "1件", "状態": "成功", "メッセージ": ""})

    monkeypatch.setattr(apply.goods, "find_existing", lambda codes: None)
    monkeypatch.setattr(apply, "_ne_batch", ne_ok)
    monkeypatch.setattr(apply, "_rakuten_prices", rk_boom)
    monkeypatch.setattr(apply, "_yahoo_prices", y_ok)

    rk = [{"商品管理番号": "a", "sku_prices": {}, "対象コード": ["a"]}]
    results, failed = apply.execute({"ne_price": [{"syohin_code": "a", "baika_tnk": 1}],
                                     "rakuten_price": rk, "yahoo_price": {"a": 1}})
    by_step = {r["ステップ"]: r["状態"] for r in results}
    assert by_step == {apply.STEP_NE: "成功", apply.STEP_RAKUTEN: "失敗", apply.STEP_YAHOO: "成功"}
    assert failed == {"rakuten_price": rk}
