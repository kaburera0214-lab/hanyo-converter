# -*- coding: utf-8 -*-
"""もらっている注文の発送方法を変更後の配送サイズにそろえる（lib/receiving/open_orders.py）のテスト。本番APIは呼ばない。"""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from lib.receiving import open_orders as oo  # noqa: E402
from lib.receiving import runner  # noqa: E402


@pytest.mark.parametrize("items,pref,want", [
    ([("nekop", 1)], "東京都", oo.NEKOPOS),
    ([("nekop", 3)], "東京都", oo.NEKOPOS),
    ([("yuup1", 1)], "東京都", oo.YUPACKET),
    ([("yuup1", 2)], "東京都", oo.NEKOPOS),
    ([("yuup1", 1), ("nekop", 1)], "東京都", oo.NEKOPOS),
    ([("60", 1), ("nekop", 1)], "", oo.YAMATO),
    ([("100", 1)], "東京都", oo.YAMATO),
    ([("120", 1)], "東京都", oo.SAGAWA),
    ([("120", 1)], "北海道", oo.YAMATO),
    ([("140", 1)], "大阪府", oo.YAMATO),
    ([("140", 1)], "福岡県", oo.SAGAWA),
    ([("160", 1)], "愛知県", oo.YAMATO),
    ([("160", 1)], "大阪府", oo.SAGAWA),
    ([("", 1)], "東京都", oo.YAMATO),
    ([("60", 1)], "沖縄県", oo.YUPACK),
    ([("nekop", 1)], "沖縄県", oo.NEKOPOS),
])
def test_decide(items, pref, want):
    assert oo.decide(items, pref) == (want, "")


@pytest.mark.parametrize("items,pref", [
    ([("180", 1)], "東京都"), ([("160", 1)], "")])
def test_decide_says_unknown(items, pref):
    to, why = oo.decide(items, pref)
    assert to == "" and why


def test_all_prefectures_are_covered():
    assert len(oo.AREA_OF) == 46      # 沖縄は別扱い


def test_needs_check_only_when_delivery_can_change():
    assert not oo.needs_check("60", "80") and not oo.needs_check("", "60") and not oo.needs_check("nekop", "nekop")
    assert oo.needs_check("60", "nekop") and oo.needs_check("nekop", "60") and oo.needs_check("100", "120")
    assert oo.needs_check("", "nekop") and oo.needs_check("yuup1", "nekop")


def row(oid="1", code="A1", qty="1", **kw):
    r = {"receive_order_row_receive_order_id": oid, "receive_order_row_no": "1", "receive_order_row_goods_id": code,
         "receive_order_row_goods_name": "商品", "receive_order_row_quantity": qty, "receive_order_row_cancel_flag": "0",
         "receive_order_order_status_id": "2", "receive_order_cancel_type_id": "0",
         "receive_order_last_modified_date": "2026-12-25 10:00:00", "receive_order_delivery_id": "20",
         "receive_order_worker_text": "前のメモ", "receive_order_consignee_address1": "東京都千代田区"}
    r.update({"receive_order_" + k: v for k, v in kw.items()})
    return r


CH = {"a1": ("60", "nekop")}


def one(rows, sizes=None, ch=CH):
    got = oo.plan_orders(rows, sizes or {}, ch)
    assert len(got) == 1
    return got[0]


def test_single_order_is_fixed():
    r = one([row()])
    assert (r["action"], r["from"], r["to"]) == ("fix", "20", "28")


def test_multi_goods_follow_same_rule():
    assert one([row(), row(code="B1")], {"b1": "nekop"})["action"] == "fix"
    assert one([row(), row(code="B1")], {"b1": "60"})["action"] == "same"     # 宅配の商品が一緒なら宅急便のまま
    assert one([row(), row(code="B1")], {"b1": ""})["action"] == "same"      # 空欄は60と同じ


def test_mail_to_parcel_and_blank_old_size():
    assert one([row(delivery_id="28")], ch={"a1": ("nekop", "60")})["to"] == "20"
    assert one([row()], ch={"a1": ("", "nekop")})["action"] == "fix"


def test_cancelled_rows_and_wrapping_are_ignored():
    assert one([row(), row(code="B1", row_cancel_flag="1")])["action"] == "fix"
    assert one([row(), row(code="W1", row_goods_name="ラッピング袋")])["action"] == "fix"
    assert oo.plan_orders([row(cancel_type_id="1")], {}, CH) == []


def test_fixed_even_if_current_delivery_differs_from_rule():
    r = one([row(delivery_id="17")])
    assert (r["action"], r["to"]) == ("fix", "28")


def test_box_count_is_cleared():
    r = one([row(delivery_id="28", delivery_cut_form_note="2")], ch={"a1": ("nekop", "60")})
    assert r["action"] == "fix"
    assert "<receive_order_delivery_cut_form_note></receive_order_delivery_cut_form_note>" in oo.update_xml(r, "メモ")
    assert "cut_form_note" not in oo.update_xml(one([row()]), "メモ")


@pytest.mark.parametrize("tag", ["[野口出荷]", "[RSL出荷]"])
def test_other_warehouse_is_out_of_scope(tag):
    assert oo.plan_orders([row(gruoping_tag=tag)], {}, CH) == []


def test_prefecture_from_zip_when_address_has_none():
    big = {"a1": ("60", "160")}
    r = one([row(consignee_address1="名古屋市中区", consignee_zip_code="460-0001")], ch=big)
    assert r["to"] == "20" and r["action"] == "same"
    assert one([row(consignee_address1="千代田区", consignee_zip_code="1000001")], ch=big)["to"] == "17"
    assert one([row(consignee_address1="那覇市", consignee_zip_code="9000001")], ch=big)["to"] == "30"
    assert one([row(consignee_address1="どこか", consignee_zip_code="")], ch=big)["action"] == "manual"


T = "receive_order_hope_delivery_time_slot_id"


@pytest.mark.parametrize("frm,code,to,want", [
    (oo.YAMATO, "0812", oo.SAGAWA, "01"), (oo.YAMATO, "1820", oo.SAGAWA, "18"), (oo.YAMATO, "1921", oo.YUPACK, "57"),
    (oo.SAGAWA, "14", oo.YAMATO, "1416"), (oo.SAGAWA, "18", oo.YAMATO, "1820"), (oo.SAGAWA, "04", oo.YAMATO, "1820"),
    (oo.YUPACK, "60", oo.YAMATO, "0812"), (oo.NEKOPOS, "1618", oo.SAGAWA, "16")])
def test_time_is_translated_to_new_carrier(frm, code, to, want):
    assert oo.linked_fields({"receive_order_delivery_id": frm, T: code}, to)[T] == want


def test_time_is_untouched_when_code_is_same_or_mail():
    assert T not in oo.linked_fields({"receive_order_delivery_id": oo.YAMATO, T: "0812"}, oo.NEKOPOS)
    assert T not in oo.linked_fields({"receive_order_delivery_id": oo.NEKOPOS, T: "0812"}, oo.YAMATO)
    assert T not in oo.linked_fields({"receive_order_delivery_id": oo.YAMATO}, oo.SAGAWA)


def test_sagawa_seals_are_read_then_removed():
    f = oo.linked_fields({"receive_order_delivery_id": oo.SAGAWA, "receive_order_seal1_id": "025",
                          "receive_order_seal2_id": "005", "receive_order_delivery_method_id": "001"}, oo.YAMATO)
    assert f[T] == "1820"
    assert f["receive_order_seal1_id"] == f["receive_order_seal2_id"] == f["receive_order_delivery_method_id"] == ""


def test_order_with_time_is_fixed():
    r = one([row(hope_delivery_time_slot_id="0812")], ch={"a1": ("60", "160")})
    assert r["action"] == "fix" and "<{0}>01</{0}>".format(T) in oo.update_xml(r, "メモ")


def test_unknown_time_is_not_dropped():
    r = one([row(hope_delivery_time_slot_id="1214")], ch={"a1": ("60", "160")})
    assert r["action"] == "manual" and "時間帯" in r["reason"]


class FakeNE:
    def __init__(self, rows, goods=(), fail_update=False):
        self.rows, self.goods, self.fail, self.calls = rows, list(goods), fail_update, []

    def __call__(self, ep, params=None):
        self.calls.append((ep, params))
        if ep == oo.UPDATE_EP:
            if self.fail:
                raise RuntimeError("011006 更新済み")
            return {"result": "success"}
        return {"data": self.rows if ep == oo.ROW_EP else self.goods}


def test_no_call_when_delivery_cannot_change():
    ne = FakeNE([])
    assert oo.find(ne, [{"code": "A1", "old": "60", "new": "80"}]) == [] and ne.calls == []


def test_runner_fixes_and_keeps_memo(monkeypatch):
    ne = FakeNE([row(), row(oid="2"), row(oid="2", code="B1")], goods=[{"goods_id": "B1", "goods_1_item": "180"}])
    monkeypatch.setattr(runner.ne_client, "call", ne)
    results, failed = runner.execute({"open_orders": [{"code": "A1", "old": "60", "new": "nekop"}]})
    assert failed == {}
    assert [(r["対象"], r["状態"]) for r in results] == [("伝票1", "成功"), ("伝票2", "スキップ")]
    ups = [p for ep, p in ne.calls if ep == oo.UPDATE_EP]
    assert len(ups) == 1 and ups[0]["receive_order_last_modified_date"] == "2026-12-25 10:00:00"
    assert "<receive_order_delivery_id>28<" in ups[0]["data"] and "<receive_order_invoice_id>A<" in ups[0]["data"]
    assert "前のメモ" in ups[0]["data"]
    assert "千代田" not in str(results)


def test_runner_failure_is_retryable(monkeypatch):
    monkeypatch.setattr(runner.ne_client, "call", FakeNE([row()], fail_update=True))
    ch = [{"code": "A1", "old": "60", "new": "nekop"}]
    results, failed = runner.execute({"open_orders": ch})
    assert failed == {"open_orders": ch} and results[0]["状態"] == "失敗"


def test_runner_says_when_nothing_to_fix(monkeypatch):
    monkeypatch.setattr(runner.ne_client, "call", FakeNE([]))
    results, failed = runner.execute({"open_orders": [{"code": "A1", "old": "60", "new": "nekop"}]})
    assert failed == {} and "ありませんでした" in results[0]["メッセージ"]
