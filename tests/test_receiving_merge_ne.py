# -*- coding: utf-8 -*-
"""入荷登録：本体と売価を1回の upload にまとめる（2026-12-16 NE API の回数の見直し）。"""
from lib.receiving import runner


def test_merge_rows():
    main = [{"syohin_code": "A1", "location": "L", "org1": "60"}, {"syohin_code": "b2", "location": "L", "org1": "80"}]
    price = [{"syohin_code": "a1", "baika_tnk": 1200}, {"syohin_code": "zz", "baika_tnk": 500}]
    merged, plain, only = runner.merge_ne_rows(main, price)
    assert merged == [{"syohin_code": "A1", "location": "L", "org1": "60", "baika_tnk": 1200}]
    assert plain == [main[1]] and only == [price[1]]


def test_one_upload_for_main_and_price_and_both_steps_reported(monkeypatch):
    calls = []

    def fake_batch(step, rows, results, failed, key, on_step):
        calls.append((step, [dict(r) for r in rows]))
        results.append({"ステップ": step, "対象": "1件", "状態": "成功", "メッセージ": "ok"})

    monkeypatch.setattr(runner, "_ne_batch", fake_batch)
    monkeypatch.setattr(runner.goods, "find_existing", lambda codes: None)
    results, failed = runner.execute({"ne_main": [{"syohin_code": "A1", "location": "L", "org1": "60"}],
                                      "ne_price": [{"syohin_code": "A1", "baika_tnk": 1200}], "codes_from_ne": True})
    assert len(calls) == 1 and calls[0][1][0]["baika_tnk"] == 1200
    steps = {r["ステップ"]: r["状態"] for r in results}
    assert steps[runner.STEP_NE_MAIN] == "成功" and steps[runner.STEP_NE_PRICE] == "成功" and not failed


def test_merged_failure_returns_rows_to_both_retry_keys(monkeypatch):
    def fail_batch(step, rows, results, failed, key, on_step):
        results.append({"ステップ": step, "対象": "1件", "状態": "失敗", "メッセージ": "NG"})

    monkeypatch.setattr(runner, "_ne_batch", fail_batch)
    _, failed = runner.execute({"ne_main": [{"syohin_code": "A1", "location": "L", "org1": "60"}],
                                "ne_price": [{"syohin_code": "A1", "baika_tnk": 1200}], "codes_from_ne": True})
    assert failed["ne_main"] == [{"syohin_code": "A1", "location": "L", "org1": "60"}]
    assert failed["ne_price"] == [{"syohin_code": "A1", "baika_tnk": 1200}]
