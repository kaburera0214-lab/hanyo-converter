# -*- coding: utf-8 -*-
"""NE担当の 受注明細の数を直す処理（row_qty）と商品マスタの項目書き換え（goods_item_set）の守り。

守りたいこと:
  - 書くのは明細の数とキャンセルだけ（XMLに他の項目が出ない）
  - 今の明細が expect と違う伝票・出荷確定済みの伝票には送らない
  - 商品マスタの項目は expect と違えば何も送らない
"""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from batch import weekend_ship_ne as w  # noqa: E402


def test_row_xml_only_quantity_and_cancel():
    x = w.row_update_xml([{"row_no": 3, "quantity": 1}, {"row_no": "4", "cancel": True}])
    assert '<receive_order_row_no value="3"><receive_order_row_quantity>1</receive_order_row_quantity></receive_order_row_no>' in x
    assert '<receive_order_row_no value="4"><receive_order_row_cancel_flag>1</receive_order_row_cancel_flag></receive_order_row_no>' in x
    assert "receiveorder_base" not in x


@pytest.mark.parametrize("bad", [[{"row_no": 1, "quantity": 0}], [{"row_no": 1}]])
def test_row_xml_refuses_zero_or_empty(bad):
    with pytest.raises(ValueError):
        w.row_update_xml(bad)


class FakeBudget:
    def __init__(self, base, rows):
        self.base, self.rows, self.updates = base, rows, []

    def call(self, ep, params=None):
        if ep == w.UPDATE_EP:
            self.updates.append(params)
            return {}
        if ep == w.BASE_EP:
            return {"data": self.base}
        if ep == w.ROW_EP:
            return {"data": self.rows}
        raise AssertionError(ep)


def _row(oid, no, g, q):
    return {"receive_order_row_receive_order_id": oid, "receive_order_row_no": no,
            "receive_order_row_goods_id": g, "receive_order_row_quantity": q, "receive_order_row_cancel_flag": "0"}


def _base(oid, status="20"):
    return {"receive_order_id": oid, "receive_order_last_modified_date": "2026-12-07 10:00:00",
            "receive_order_order_status_id": status, "receive_order_cancel_type_id": "0"}


OP = {"order_id": "1", "row_no": 3, "goods_id": "bag", "expect_qty": 2, "quantity": 1}


def test_sends_when_rows_match():
    b = FakeBudget([_base("1")], [_row("1", "3", "bag", "2")])
    out = w.job_row_qty({"ops": [OP]}, b)
    assert out["ok"] and len(b.updates) == 1


@pytest.mark.parametrize("base,rows,err", [
    ([_base("1")], [_row("1", "3", "bag", "1")], "moved"),
    ([_base("1")], [_row("1", "3", "other", "2")], "moved"),
    ([_base("1", "50")], [_row("1", "3", "bag", "2")], "shipped"),
    ([], [_row("1", "3", "bag", "2")], "gone"),
])
def test_does_not_send_when_order_changed(base, rows, err):
    b = FakeBudget(base, rows)
    out = w.job_row_qty({"ops": [OP]}, b)
    assert not out["ok"] and out["results"][0]["error"] == err and b.updates == []


def test_goods_item_set_stops_when_value_moved():
    calls = []

    class B:
        def call(self, ep, params=None):
            calls.append(ep)
            return {"data": [{"goods_id": "k1", "goods_4_item": "M"}]}
    out = w.job_goods_item_set({"item_no": 4, "items": [{"code": "k1", "value": "THRU", "expect": "L"}]}, B())
    assert not out["ok"] and out["error"] == "moved"
    assert "api_v1_master_goods/upload" not in calls


def test_goods_merchandise_set_stops_when_value_moved():
    calls = []

    class B:
        def call(self, ep, params=None):
            calls.append(ep)
            return {"data": [{"goods_id": "e1", "goods_merchandise_id": "0"}]}
    out = w.job_goods_merchandise_set({"items": [{"code": "e1", "value": "2", "expect": "1"}]}, B())
    assert not out["ok"] and out["error"] == "moved"
    assert "api_v1_master_goods/upload" not in calls


@pytest.mark.parametrize("item", [{"code": "e1", "value": "3", "expect": "1"},
                                  {"code": "e1", "value": "2", "expect": ""}])
def test_goods_merchandise_set_refuses_unknown_ids(item):
    with pytest.raises(ValueError):
        w.job_goods_merchandise_set({"items": [item]}, None)


def test_add_row_xml_has_goods_qty_and_zero_price():
    x = w.add_row_xml(2, "4920520992103", "ラッピング袋【M】", 1)
    assert '<receive_order_row_no value="2">' in x and "<receive_order_row_quantity>1<" in x
    assert "<receive_order_row_unit_price>0<" in x and "receiveorder_base" not in x


class AddBudget(FakeBudget):
    def call(self, ep, params=None):
        if ep == "api_v1_master_goods/search":
            return {"data": [{"goods_id": "bag", "goods_name": "袋"}]}
        return super().call(ep, params)


def test_add_row_skips_when_the_goods_is_already_there():
    b = AddBudget([_base("1")], [_row("1", "1", "bag", "1")])
    out = w.job_add_row({"ops": [{"order_id": "1", "goods_id": "bag", "quantity": 1}]}, b)
    assert out["results"][0]["error"] == "exists" and b.updates == []


def test_add_row_uses_the_next_row_number():
    b = AddBudget([_base("1")], [_row("1", "1", "train", "1")])
    out = w.job_add_row({"ops": [{"order_id": "1", "goods_id": "bag", "quantity": 1}]}, b)
    assert out["ok"] and '<receive_order_row_no value="2">' in b.updates[0]["data"]


def test_goods_merchandise_set_keeps_items_with_free_stock():
    """先回り（no_stock）：手元にフリー在庫がある商品は取扱中止にしない。何も送らない。"""
    sent = []

    class B:
        used = 0

        def call(self, ep, params):
            sent.append(ep)
            return {"data": [{"goods_id": "k1", "goods_merchandise_id": "0", "stock_free_quantity": "2"}]}

    out = w.job_goods_merchandise_set({"items": [{"code": "k1", "value": "1", "expect": "0", "no_stock": True}]}, B())
    assert out["error"] == "stocked" and out["codes"] == ["k1"]
    assert not any("upload" in e for e in sent)


def test_goods_register_never_overwrites_existing_code():
    calls = []

    class B:
        def call(self, ep, params=None):
            calls.append(ep)
            return {"data": [{"goods_id": "x1", "goods_name": "既存"}]}
    out = w.job_goods_register({"items": [{"syohin_code": "x1", "syohin_name": "新", "baika_tnk": "100"}]}, B())
    assert not out["ok"] and out["error"] == "exists"
    assert "api_v1_master_goods/upload" not in calls


def test_goods_register_rejects_blank_name():
    with pytest.raises(ValueError):
        w.job_goods_register({"items": [{"syohin_code": "x1", "syohin_name": ""}]}, None)


def test_goods_register_requires_selling_price():
    with pytest.raises(ValueError):
        w.job_goods_register({"items": [{"syohin_code": "x1", "syohin_name": "新"}]}, None)


def test_goods_type_set_stops_when_value_moved():
    calls = []

    class B:
        def call(self, ep, params=None):
            calls.append(ep)
            return {"data": [{"goods_id": "t1", "goods_type_id": "0"}]}
    out = w.job_goods_type_set({"items": [{"code": "t1", "value": "0", "expect": "20"}]}, B())
    assert not out["ok"] and out["error"] == "moved"
    assert "api_v1_master_goods/upload" not in calls


def test_goods_merchandise_set_with_type_sends_both_columns(monkeypatch):
    """カゴ開け表の仕入先：商品区分と取扱区分を1回のアップロードで組にして書く（2026-12-17）。今の商品区分が違えば送らない"""
    monkeypatch.setattr(w.time, "sleep", lambda s: None)
    state = {"a1": ["2", "0"], "a2": ["0", "20"]}     # code: [取扱区分, 商品区分]
    sent = []

    class B:
        def call(self, ep, params=None):
            if ep == "api_v1_master_goods/upload":
                sent.append(params["data"])
                state["a1"] = ["0", "20"]
                return {"que_id": "9"}
            if "que" in ep:
                return {"data": [{"que_status_id": "2"}]}
            return {"data": [{"goods_id": c, "goods_merchandise_id": v[0], "goods_type_id": v[1]} for c, v in state.items()]}
    items = [{"code": "a1", "expect": "2", "value": "0", "type_expect": "0", "type_value": "20"},
             {"code": "a2", "expect": "0", "value": "0"}]
    out = w.job_goods_merchandise_set({"items": items, "bulk": True}, B())
    assert out["ok"], out
    assert "syohin_kbn" in sent[0] and "a1,20,0" in sent[0] and "a2,20,0" in sent[0]
    moved = w.job_goods_merchandise_set({"items": [{"code": "a2", "expect": "0", "value": "1", "type_expect": "0", "type_value": "0"}]}, B())
    assert moved["error"] == "moved"


def test_goods_cost_set_stops_when_value_moved():
    calls = []

    class B:
        def call(self, ep, params=None):
            calls.append(ep)
            return {"data": [{"goods_id": "t1", "goods_cost_price": "1900.00"}]}
    out = w.job_goods_cost_set({"items": [{"code": "t1", "value": "1984", "expect": "1885"}]}, B())
    assert not out["ok"] and out["error"] == "moved"
    assert "api_v1_master_goods/upload" not in calls


def test_goods_merchandise_set_drop_changed_sends_the_rest_in_one_go(monkeypatch):
    """drop_changed：人が直していた・手元に在庫がある商品は外して、残りを同じ指示で送る（出し直しで NE API を使わない。2026-12-18）"""
    monkeypatch.setattr(w.time, "sleep", lambda s: None)
    sent = []

    class B:
        def call(self, ep, params=None):
            sent.append(ep)
            if ep == "api_v1_master_goods/search":
                rows = [{"goods_id": "a", "goods_merchandise_id": "1", "stock_free_quantity": "0"},   # moved
                        {"goods_id": "b", "goods_merchandise_id": "0", "stock_free_quantity": "3"},   # stocked
                        {"goods_id": "c", "goods_merchandise_id": "0" if sent.count(ep) == 1 else "1", "stock_free_quantity": "0"}]
                return {"data": rows}
            if ep == "api_v1_master_goods/upload":
                return {"que_id": "9"}
            return {"data": [{"que_id": "9", "que_status_id": "2"}]}

    items = [{"code": c, "value": "1", "expect": "0", "no_stock": True} for c in ("a", "b", "c")]
    out = w.job_goods_merchandise_set({"items": items, "bulk": True, "drop_changed": True}, B())
    assert out["dropped_moved"] == ["a"] and out["dropped_stocked"] == ["b"]
    assert [r["code"] for r in out["results"]] == ["c"] and out["ok"]
    assert sent.count("api_v1_master_goods/upload") == 1


def test_new_item_register_uses_guarded_register_and_sends_goods_type():
    """新商品の登録（new-item-desk）は、既存の商品を上書きしない goods_register と同じ処理で、商品区分（受注発注）も送る。"""
    assert w.JOBS["new_item_register"] is w.job_goods_register
    assert w.REGISTER_FIELDS["syohin_kbn"] == "goods_type_id"
    assert w.REGISTER_FIELDS["kataban"] == "goods_model_number"      # 型番も送って読み直す
    sent = []

    class B:
        n = 0

        def call(self, ep, params=None):
            if ep == "api_v1_master_goods/upload":
                sent.append(params["data"])
                return {"que_id": "q1"}
            if ep == w.QUE_EP:
                return {"data": [{"que_status_id": "2"}]}
            B.n += 1
            if B.n == 1:
                return {"data": []}
            return {"data": [{"goods_id": "x1", "goods_name": "新", "goods_selling_price": "100", "goods_type_id": "20"}]}
    orig = w.time.sleep
    w.time.sleep = lambda s: None
    try:
        out = w.job_goods_register({"items": [{"syohin_code": "x1", "syohin_name": "新", "baika_tnk": "100", "syohin_kbn": "20"}]}, B())
    finally:
        w.time.sleep = orig
    assert out["ok"], out
    assert "syohin_kbn" in sent[0].splitlines()[0] and sent[0].splitlines()[1].endswith(",20")


def test_goods_name_set_adds_mark_and_stops_when_name_moved(monkeypatch):
    """商品名の頭に印を付ける。今の名前が思っていたものと違えば何も送らない（2026-12-22）"""
    monkeypatch.setattr(w.time, "sleep", lambda s: None)
    state, sent = {"t1": "商品A"}, []

    class B:
        def call(self, ep, params=None):
            if ep.endswith("upload"):
                sent.append(params["data"])
                state["t1"] = "【P】商品A"
                return {"que_id": "9"}
            if "que" in ep:
                return {"data": [{"que_status_id": "2"}]}
            return {"data": [{"goods_id": "t1", "goods_name": state["t1"]}]}
    item = {"code": "t1", "expect": "商品A", "value": "【P】商品A"}
    assert w.job_goods_name_set({"items": [item]}, B())["ok"]
    assert "syohin_name" in sent[0] and "【P】商品A" in sent[0]
    again = w.job_goods_name_set({"items": [item]}, B())
    assert again["error"] == "moved" and len(sent) == 1


def test_goods_order_rule_set_writes_one_field_and_guards(monkeypatch):
    """在庫定数・発注点の書き込み。決めた2項目だけ・今の値が違えば送らない（2026-12-24）"""
    monkeypatch.setattr(w.time, "sleep", lambda s: None)
    assert w.REGISTER_FIELDS["zaiko_teisu"] == "goods_stock_constant" and w.REGISTER_FIELDS["hachu_ten"] == "goods_order_point"
    state, sent = {"t1": "0"}, []

    class B:
        def call(self, ep, params=None):
            if ep.endswith("upload"):
                sent.append(params["data"])
                state["t1"] = "1"
                return {"que_id": "9"}
            if "que" in ep:
                return {"data": [{"que_status_id": "2"}]}
            return {"data": [{"goods_id": "t1", "goods_stock_constant": state["t1"]}]}
    job = {"field": "zaiko_teisu", "items": [{"code": "t1", "expect": "0", "value": "1"}]}
    assert w.job_goods_order_rule_set(job, B())["ok"]
    assert sent[0].splitlines()[0] == "syohin_code,zaiko_teisu"
    assert w.job_goods_order_rule_set(job, B())["error"] == "moved" and len(sent) == 1
    for bad in ({**job, "field": "baika_tnk"}, {**job, "items": [{"code": "t1", "expect": "0", "value": "-1"}]}, {**job, "items": [{"code": "t1", "expect": "0"}]}):
        try:
            w.job_goods_order_rule_set(bad, B())
        except ValueError:
            continue
        raise AssertionError(bad)


def _register_ne(monkeypatch, bad=(), landed_after=0):
    """商品マスタの代わり。bad の商品がある CSV は、本物と同じく全行を入れずに行番号を返す"""
    monkeypatch.setattr(w.time, "sleep", lambda s: None)
    master, ques, calls = {}, {}, []

    class B:
        def call(self, ep, params=None):
            calls.append(ep)
            if ep == "api_v1_master_goods/upload":
                rows = [r.split(",")[0] for r in params["data"].splitlines()[1:]]
                ng = [n for n, c in enumerate(rows, 2) if c in bad]
                q = str(len(ques) + 1)
                ques[q] = {"que_id": q, "que_status_id": "-1" if ng else "2", "que_message": "".join(f"{n}行目\n原価は半角数字で入力してください\n" for n in ng)}
                if not ng:
                    master.update({c: len(calls) + landed_after for c in rows})
                return {"que_id": q}
            if ep == w.QUE_EP:
                return {"data": [ques[q] for q in [params["que_id-eq"]]]}
            return {"data": [{"goods_id": c, "goods_name": "新", "goods_selling_price": "100"} for c, n in master.items() if n < len(calls)]}
    return B(), calls


def _new(code, **kw):
    return {"syohin_code": code, "syohin_name": "新", "baika_tnk": "100", **kw}


def test_goods_register_300_items_in_three_calls(monkeypatch):
    """300品でも 読む・送る・読み直す の3回（2026-12-29。前は30品ごとに4回）"""
    b, calls = _register_ne(monkeypatch)
    out = w.job_goods_register({"items": [_new(f"a{i:04d}") for i in range(300)]}, b)
    assert out["ok"] and len(out["results"]) == 300 and len(calls) == 3
    with pytest.raises(ValueError):
        w.job_goods_register({"items": [_new(f"a{i:04d}") for i in range(301)]}, b)


def test_goods_register_asks_queue_only_when_not_landed(monkeypatch):
    b, calls = _register_ne(monkeypatch, landed_after=1)
    assert w.job_goods_register({"items": [_new("a1")]}, b)["ok"]
    assert calls.count(w.QUE_EP) == 1 and len(calls) == 5


def test_goods_register_drops_only_the_bad_page_and_resends_once(monkeypatch):
    """1行の不備で全部が落ちても、その商品（同じページの色ごと）だけ外して送り直す"""
    b, calls = _register_ne(monkeypatch, bad={"a2-01"})
    out = w.job_goods_register({"items": [_new("a1"), _new("a2-01"), _new("a2-02"), _new("a3")]}, b)
    assert {r["code"]: r["ok"] for r in out["results"]} == {"a1": True, "a2-01": False, "a2-02": False, "a3": True}
    assert not out["ok"] and calls.count("api_v1_master_goods/upload") == 2
    assert "3行目" in out["que"]["1"]["que_message"]


def test_goods_register_does_not_resend_when_the_bad_row_is_unknown():
    assert w._bad_rows({"1": [{"syohin_code": "a"}]}, {"1": {"que_status_id": "-1", "que_message": "混雑しています"}}) == set()
