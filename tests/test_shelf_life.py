# -*- coding: utf-8 -*-
"""
賞味期限商品登録・月次の賞味期限チェック（lib/receiving/shelf_life.py）のテスト。
実行: hanyo-converter直下で  python -m pytest tests/test_shelf_life.py
"""
import datetime as dt
import os
import sys

import pandas as pd
import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from lib.receiving import shelf_life as sl  # noqa: E402

D = dt.date


class MemStore:
    def __init__(self):
        self.files = {}

    def read(self, name):
        return self.files.get(name)

    def write(self, name, data):
        self.files[name] = data


# ── 入荷時の「半年以上」判定：旧シートの判定と同じになること ──
@pytest.mark.parametrize("arrival,expiry,ok", [
    (D(2026, 3, 10), D(2026, 9, 10), True),     # 184日 〇（ちょうど6か月後）
    (D(2026, 3, 10), D(2026, 8, 7), False),     # 150日
    (D(2026, 5, 1), D(2026, 10, 25), False),    # 177日
    (D(2026, 5, 1), D(2026, 11, 10), True),     # 193日
    (D(2026, 6, 23), D(2026, 12, 15), False),   # 175日
    (D(2026, 10, 9), D(2027, 4, 5), False),     # 178日
    (D(2026, 10, 9), D(2027, 4, 15), True),     # 188日
    (D(2026, 12, 11), D(2027, 6, 1), False),    # 172日
    (D(2026, 12, 11), D(2027, 6, 15), True),    # 186日
])
def test_arrival_half_year_matches_old_sheet(arrival, expiry, ok):
    days, verdict = sl.judge_arrival(arrival, expiry)
    assert days == (expiry - arrival).days
    assert (verdict == sl.ARRIVAL_OK) is ok


def test_add_months_clamps_month_end():
    assert sl.add_months(D(2026, 8, 31), 6) == D(2027, 2, 28)
    assert sl.add_months(D(2026, 7, 31), 6) == D(2027, 1, 31)


# ── 月次チェックの区分：期限の月で見る（日付は見ない） ──
@pytest.mark.parametrize("kind,check,expiry,zone", [
    ("単品", D(2026, 2, 6), D(2026, 2, 20), sl.ZONE_TOO_SHORT),
    ("単品", D(2026, 2, 6), D(2026, 3, 20), sl.ZONE_IN_HOUSE),
    ("単品", D(2026, 2, 6), D(2026, 4, 20), sl.ZONE_PUSH),
    ("単品", D(2026, 2, 6), D(2026, 5, 20), sl.ZONE_NONE),
    ("単品", D(2026, 3, 20), D(2026, 4, 5), sl.ZONE_IN_HOUSE),   # 16日後でも「翌月」
    ("単品", D(2026, 12, 1), D(2027, 2, 25), sl.ZONE_PUSH),      # 年またぎ
    ("贈答用", D(2026, 2, 6), D(2026, 4, 20), sl.ZONE_TOO_SHORT),
    ("贈答用", D(2026, 2, 6), D(2026, 5, 20), sl.ZONE_TO_SINGLE),
    ("贈答用", D(2026, 2, 6), D(2026, 6, 20), sl.ZONE_NONE),
])
def test_zone_by_month(kind, check, expiry, zone):
    assert sl.zone_for(kind, sl.month_diff(check, expiry)) == zone


def test_rule_text_is_built_from_rules():
    """画面の案内文は ZONE_RULES から作る。区分を足したら案内にも必ず出る。"""
    lines = sl.rule_lines()
    assert len(lines) == len(sl.ZONE_RULES)
    for rule, line in zip(sl.ZONE_RULES, lines):
        assert rule[3] in line and rule[0] in line and rule[4] in line


def test_every_rule_zone_is_handled_by_stock_moves():
    """区分を足したのに、在庫の動き・販促・相談のどれにも出ない、を防ぐ。"""
    handled = {sl.ZONE_TO_SINGLE, sl.ZONE_IN_HOUSE, sl.ZONE_PUSH, sl.ZONE_TOO_SHORT}
    assert {r[3] for r in sl.ZONE_RULES} <= handled
    assert {r[4] for r in sl.ZONE_RULES} == {sl.DO_STOCK, sl.DO_PROMO, sl.DO_CONSULT}


KINDS = {"menk0002-01": "贈答用", "menk0001-05": "単品", "menk0001-03": "単品",
         "menk0001-01": "単品", "menk0001-04": "単品"}
SPLITS = {"menk0002-01": "menk0001-01×4/menk0001-04×2"}


# ── 区分 → NEの在庫の動き（人への依頼はしない） ──
def test_stock_moves_split_in_house_and_promo():
    judged = sl.judge_check_rows([
        {"商品コード": "menk0002-01", "数量": 1, "賞味期限": "2026/05/20"},   # 単品へ移行
        {"商品コード": "menk0001-05", "数量": 9, "賞味期限": "2026/03/10"},   # 社内販売
        {"商品コード": "menk0001-01", "数量": 2, "賞味期限": "2026/03/01"},   # 社内販売（移行の＋と相殺）
        {"商品コード": "menk0001-03", "数量": 6, "賞味期限": "2026/04/25"},   # 販売強化
        {"商品コード": "menk0001-03", "数量": 2, "賞味期限": "2026/04/05"},
        {"商品コード": "menk0001-04", "数量": 0, "賞味期限": "2026/03/10"},   # 0は動かさない
    ], KINDS, D(2026, 2, 6))
    plan = sl.stock_moves(judged, SPLITS)
    got = {m["code"]: m["delta"] for m in plan["moves"]}
    assert got == {"menk0002-01": -1, "menk0001-01": 4 - 2, "menk0001-04": 2, "menk0001-05": -9}
    assert plan["promo"] == [("menk0001-03", 8)]        # 販促は在庫を動かさない
    assert not plan["errors"] and not plan["consult"]


def test_stock_moves_without_split_is_error_not_silent():
    judged = [{"商品コード": "menk0002-09", "数量": 1, "賞味期限": D(2026, 5, 1),
               "有効日数": 0, "有効月数": 3, "区分": sl.ZONE_TO_SINGLE, "備考": ""}]
    plan = sl.stock_moves(judged, {})
    assert plan["errors"] and not plan["moves"]


def test_stock_moves_too_short_is_consult_only():
    judged = sl.judge_check_rows([{"商品コード": "menk0001-05", "数量": 3, "賞味期限": "2026/02/20"}],
                                 KINDS, D(2026, 2, 6))
    plan = sl.stock_moves(judged, SPLITS)
    assert not plan["moves"] and plan["consult"]


def test_stock_moves_too_large_is_error():
    judged = [{"商品コード": "menk0001-05", "数量": sl.STOCK_MAX_DELTA + 1, "賞味期限": D(2026, 3, 1),
               "有効日数": 0, "有効月数": 1, "区分": sl.ZONE_IN_HOUSE, "備考": ""}]
    assert sl.stock_moves(judged, SPLITS)["errors"]


def test_stock_reason_fits_ne_limit():
    assert len(sl.stock_reason(D(2026, 12, 1))) <= 50


def test_adjust_log_rows_record_failure_too():
    moves = [{"code": "menk0001-05", "delta": -9, "内訳": "社内販売へ 9"}]
    rows = sl.adjust_log_rows({"ok": False, "error": "short",
                               "before": {"menk0001-05": {"stock_quantity": "5"}}},
                              moves, "K1", "r", "t")
    assert rows[0]["結果"].startswith("送っていない") and rows[0]["NE在庫_前"] == "5"
    ok = sl.adjust_log_rows({"ok": True, "que_id": "9", "results": [
        {"code": "menk0001-05", "delta": -9, "before": 12, "after": 3, "ok": True}]}, moves, "K1", "r", "t")
    assert ok[0]["結果"] == "反映済み" and ok[0]["NE在庫_後"] == 3


def test_ne_adjust_used_by_shelf_life_has_safety_checks():
    """月次チェックから呼ぶ在庫調整も、確かめた数と違えば送らない（二重に減らさない）。"""
    from lib.ne_api import stock

    sent = []

    def call(ep, params=None):
        if ep == stock.SEARCH_EP:
            return {"data": [{"goods_id": "menk0001-05", "stock_quantity": "12",
                              "stock_free_quantity": "12"}]}
        sent.append(ep)
        return {}
    items = [{"code": "menk0001-05", "delta": -9, "expect": 11}]
    out = stock.adjust(call, items, "r", sleep=lambda s: None, max_delta=sl.STOCK_MAX_DELTA)
    assert out["error"] == "moved" and not sent


# ── 入荷記録：追記だけ・取消も行を足す ──
def test_arrival_rows_validate_and_append_only():
    st = MemStore()
    names = {"menk0001-01": "ひもかわ"}
    with pytest.raises(ValueError) as e:
        sl.build_arrival_rows([{"商品コード": "menk0001-01", "数量": 0, "賞味期限": "2027/06/15"},
                               {"商品コード": "", "数量": 3, "賞味期限": "2027/06/15"}],
                              D(2026, 12, 11), "8172", names, "t")
    assert "1行目" in str(e.value) and "2行目" in str(e.value)

    rows = sl.build_arrival_rows([{"商品コード": "menk0001-01", "数量": 10,
                                   "賞味期限": D(2027, 6, 15)}],
                                 D(2026, 12, 11), "8172", names, "t",
                                 now=dt.datetime(2026, 12, 11, 10, 0, 0))
    sl.append_rows(st, sl.ARRIVALS_FILE, sl.ARRIVAL_COLUMNS, rows)
    df = sl.read_csv(st, sl.ARRIVALS_FILE, sl.ARRIVAL_COLUMNS)
    cancel = sl.build_cancel_row(df, rows[0]["ID"], "数え間違い", "t",
                                 now=dt.datetime(2026, 12, 11, 11, 0, 0))
    sl.append_rows(st, sl.ARRIVALS_FILE, sl.ARRIVAL_COLUMNS, [cancel])
    df = sl.read_csv(st, sl.ARRIVALS_FILE, sl.ARRIVAL_COLUMNS)
    assert len(df) == 2                       # 元の行は残る
    assert sl.effective_arrivals(df).empty    # 有効なのは0件


def test_read_error_is_not_treated_as_empty():
    class Broken:
        def read(self, name):
            raise IOError("drive down")
    with pytest.raises(IOError):
        sl.read_csv(Broken(), sl.ARRIVALS_FILE, sl.ARRIVAL_COLUMNS)


# ── 月次チェックの見込み ＝ 前回の残り ＋ そのあとの入荷 ──
def test_expected_lots_from_last_check_and_new_arrivals():
    st = MemStore()
    old = sl.build_check_rows(
        sl.judge_check_rows([{"商品コード": "menk0001-03", "数量": 6, "賞味期限": "2027/02/25"},
                             {"商品コード": "menk0001-02", "数量": 0, "賞味期限": "2026/12/15"}],
                            {"menk0001-03": "単品", "menk0001-02": "単品"}, D(2026, 12, 1)),
        D(2026, 12, 1), {}, "t", now=dt.datetime(2026, 12, 1, 15, 0, 0))
    sl.append_rows(st, sl.CHECKS_FILE, sl.CHECK_COLUMNS, old)
    before = sl.build_arrival_rows([{"商品コード": "menk0001-01", "数量": 5,
                                     "賞味期限": "2027/05/01"}],
                                   D(2026, 11, 20), "1", {}, "t",
                                   now=dt.datetime(2026, 11, 20, 9, 0, 0))
    after = sl.build_arrival_rows([{"商品コード": "menk0001-03", "数量": 4,
                                    "賞味期限": "2027/02/25"},
                                   {"商品コード": "menk0001-01", "数量": 10,
                                    "賞味期限": "2027/06/15"}],
                                  D(2026, 12, 11), "8172", {}, "t",
                                  now=dt.datetime(2026, 12, 11, 9, 0, 0))
    sl.append_rows(st, sl.ARRIVALS_FILE, sl.ARRIVAL_COLUMNS, before + after)
    lots = sl.expected_lots(sl.read_csv(st, sl.CHECKS_FILE, sl.CHECK_COLUMNS),
                            sl.read_csv(st, sl.ARRIVALS_FILE, sl.ARRIVAL_COLUMNS))
    got = {(l["商品コード"], l["賞味期限"]): l["見込み"] for l in lots}
    assert got == {("menk0001-03", D(2027, 2, 25)): 10,      # 残り6＋入荷4
                   ("menk0001-01", D(2027, 6, 15)): 10}      # 前回より前の入荷・0個は出さない


def test_active_items_latest_row_wins_and_default():
    assert len(sl.active_items(pd.DataFrame())) == len(sl.DEFAULT_ITEMS)
    df = pd.concat([sl.default_items_df(), pd.DataFrame([
        {"商品コード": "menk0002-04", "有効": "0"},
        {"商品コード": "abcd0001", "商品名": "新しい食品", "種別": "単品", "有効": "1"}])],
        ignore_index=True)
    act = sl.active_items(df)
    assert "menk0002-04" not in set(act["商品コード"])
    assert "abcd0001" in set(act["商品コード"])


def test_default_gift_items_have_split():
    for code, _n, kind, split in sl.DEFAULT_ITEMS:
        if kind == sl.KIND_GIFT:
            assert sl.parse_split(split), code


# ── 発注番号から入力行を作る（NEの発注明細を読むだけ） ──
def test_rows_from_placeorder_filters_targets_and_cancel():
    ne = [
        {"place_order_row_goods_id": "menk0001-01", "place_order_row_place_quantity": "10",
         "place_order_row_cancel_flag": "0"},
        {"place_order_row_goods_id": "MENK0001-01", "place_order_row_place_quantity": "2",   # NEは大文字のことがある
         "place_order_row_cancel_flag": "0"},
        {"place_order_row_goods_id": "menk0002-02", "place_order_row_place_quantity": "1",
         "place_order_row_cancel_flag": "1"},                      # キャンセルは使わない
        {"place_order_row_goods_id": "toyx0001", "place_order_row_place_quantity": "5",
         "place_order_row_cancel_flag": "0"},                      # 対象外
    ]
    rows, other = sl.rows_from_placeorder(ne, {"menk0001-01", "menk0002-02"})
    assert rows == [{"商品コード": "menk0001-01", "数量": 12}]
    assert other == ["toyx0001"]


def test_placeorder_params_requires_digits():
    assert sl.placeorder_params(" 8172 ")["place_order_row_place_order_id-eq"] == "8172"
    with pytest.raises(ValueError):
        sl.placeorder_params("abc")


# ── あるべき数（NEの今の在庫を、記録のロットに先入れ先出しで割り振る） ──
LOTS = [{"商品コード": "menk0001-03", "賞味期限": D(2027, 2, 25), "見込み": 6, "出どころ": ""},
        {"商品コード": "menk0001-03", "賞味期限": D(2027, 4, 5), "見込み": 2, "出どころ": ""},
        {"商品コード": "menk0001-03", "賞味期限": D(2027, 6, 1), "見込み": 10, "出どころ": ""}]


def test_should_be_takes_sold_from_oldest_lot():
    # 記録上18、NEは13 → 売れた5は期限の古いロットから
    out = sl.should_be_lots(LOTS, {"menk0001-03": 13}, ["menk0001-03"])
    assert [(r["賞味期限"], r["あるべき"]) for r in out] == [
        (D(2027, 2, 25), 1), (D(2027, 4, 5), 2), (D(2027, 6, 1), 10)]


def test_should_be_drops_sold_out_lots_and_shows_unknown_surplus():
    out = sl.should_be_lots(LOTS, {"menk0001-03": 10}, ["menk0001-03"])
    assert [(r["賞味期限"], r["あるべき"]) for r in out] == [(D(2027, 6, 1), 10)]
    more = sl.should_be_lots(LOTS, {"menk0001-03": 21, "menk0001-05": 4}, ["menk0001-03", "menk0001-05"])
    assert more[-2:] == [{"商品コード": "menk0001-03", "賞味期限": None, "あるべき": 3, "記録上": 0},
                         {"商品コード": "menk0001-05", "賞味期限": None, "あるべき": 4, "記録上": 0}]


def test_should_be_skips_code_ne_could_not_read():
    assert sl.should_be_lots(LOTS, {}, ["menk0001-03"]) == []


def _row(**kw):
    r = {"商品コード": "menk0001-03", "賞味期限": D(2027, 4, 5), "あるべき": 2, "合っている": False,
         "NG": False, "実数": None, "理由": None, "備考": ""}
    r.update(kw)
    if r["実数"] is not None and "NG" not in kw:
        r["NG"] = True
    return r


def test_counted_rows_ok_pending_and_reason_required():
    out, problems, pending = sl.counted_rows([
        _row(合っている=True),
        _row(),                                   # まだ数えていない
        _row(実数=1),                              # 理由が無い
        _row(実数=1, 理由=sl.DIFF_REASON_OTHER),     # その他なのに備考なし
        _row(実数=0, 理由="見つからない（紛失）"),
        _row(実数=2),                              # あるべき数と同じなら理由は要らない
    ])
    assert pending == 1 and len(problems) == 2
    assert [(r["数量"], r["理由"]) for r in out] == [(2, ""), (0, "見つからない（紛失）"), (2, "")]


def test_counted_rows_unknown_lot_needs_expiry():
    _out, problems, _p = sl.counted_rows([_row(賞味期限=None, 合っている=True, あるべき=3)])
    assert problems and "賞味期限" in problems[0]


def test_count_diffs_become_ne_moves():
    counted, _, _ = sl.counted_rows([
        _row(実数=0, 理由="破損・廃棄した"),
        _row(商品コード="menk0001-05", 賞味期限=D(2027, 6, 1), あるべき=0, 実数=3, 理由="記録に無いロットがあった"),
        _row(合っている=True, 賞味期限=D(2027, 6, 1), あるべき=10)])
    diffs = sl.count_diffs(counted)
    assert diffs["menk0001-03"][0] == -2 and diffs["menk0001-05"][0] == 3
    judged = sl.judge_check_rows([{"商品コード": r["商品コード"], "数量": r["数量"], "賞味期限": r["賞味期限"]}
                                  for r in counted], KINDS, D(2026, 12, 15))
    got = {m["code"]: m["delta"] for m in sl.stock_moves(judged, SPLITS, diffs)["moves"]}
    assert got == {"menk0001-03": -2, "menk0001-05": 3}
    assert "あるべき2→実数0（破損・廃棄した）" == sl.check_note(counted[0])


def test_expected_lots_carry_over_split_and_drop_in_house():
    checks = pd.DataFrame([
        {"チェックID": "K1", "保存日時": "2027-01-05 10:00:00", "チェック日": "2027/01/05",
         "商品コード": c, "商品名": "", "数量": q, "賞味期限": e, "有効月数": "", "区分": z,
         "備考": "", "登録者": ""}
        for c, q, e, z in [("menk0001-03", 6, "2027/02/25", sl.ZONE_IN_HOUSE),
                           ("menk0002-01", 1, "2027/04/05", sl.ZONE_TO_SINGLE),
                           ("menk0001-01", 3, "2027/06/15", sl.ZONE_NONE)]], columns=sl.CHECK_COLUMNS)
    lots = sl.expected_lots(checks, pd.DataFrame(columns=sl.ARRIVAL_COLUMNS), SPLITS)
    got = {(l["商品コード"], l["賞味期限"]): l["見込み"] for l in lots}
    assert got == {("menk0001-01", D(2027, 4, 5)): 4, ("menk0001-04", D(2027, 4, 5)): 2,
                   ("menk0001-01", D(2027, 6, 15)): 3}


def test_counted_rows_ok_and_ng_both_is_problem_and_ng_needs_actual():
    _o, problems, pending = sl.counted_rows([_row(合っている=True, NG=True), _row(NG=True)])
    assert len(problems) == 2 and pending == 0


def test_lot_fix_replaces_only_that_product():
    k = [{"チェックID": "K20261201100000", "保存日時": "2026-12-01 10:00:00", "チェック日": "2026/12/01",
          "商品コード": c, "商品名": "", "数量": q, "賞味期限": e, "有効月数": "", "区分": "-",
          "備考": "", "登録者": ""}
         for c, q, e in [("menk0001-03", 6, "2027/02/25"), ("menk0001-03", 2, "2027/04/05"),
                         ("menk0001-05", 6, "2027/02/10")]]
    fix = sl.build_lot_fix_rows("menk0001-03", "冷汁", [(D(2027, 6, 1), 12)], "全部6/1だった", "t",
                                now=dt.datetime(2026, 12, 15, 13, 0))
    arr = pd.DataFrame([{"ID": "A1", "区分": "登録", "取消元ID": "", "登録日時": "2026-12-11 10:00:00",
                         "入荷日": "2026/12/11", "発注番号": "", "商品コード": c, "商品名": "", "数量": 4,
                         "賞味期限": "2027/06/01", "有効日数": "", "判定": "", "備考": "", "登録者": ""}
                        for c in ("menk0001-03", "menk0001-05")], columns=sl.ARRIVAL_COLUMNS)
    lots = sl.expected_lots(pd.DataFrame(k + fix, columns=sl.CHECK_COLUMNS), arr)
    got = {(l["商品コード"], l["賞味期限"]): l["見込み"] for l in lots}
    # 冷汁は付け直しが正（12/11の入荷は付け直しより前なので足さない）。きのこ汁は前回＋入荷
    assert got == {("menk0001-03", D(2027, 6, 1)): 12,
                   ("menk0001-05", D(2027, 2, 10)): 6, ("menk0001-05", D(2027, 6, 1)): 4}
    assert sl.latest_check(pd.DataFrame(k + fix, columns=sl.CHECK_COLUMNS))["チェックID"].iloc[0].startswith("K")
    with pytest.raises(ValueError):
        sl.build_lot_fix_rows("menk0001-03", "", [(D(2027, 6, 1), 12)], "", "t")


# ── 入荷の確認（発注どおりならOK、違えばNG） ──
def _arr(**kw):
    r = {"商品コード": "menk0001-01", "発注数": 10, "賞味期限": D(2027, 6, 15), "OK": False, "NG": False,
         "実数": None, "理由": None, "備考": ""}
    r.update(kw)
    return r


def test_arrival_entries_ok_ng_and_scanned():
    out, problems, pending = sl.arrival_entries([
        _arr(OK=True),
        _arr(),                                                  # まだ
        _arr(NG=True),                                           # 実数なし
        _arr(NG=True, 実数=8),                                   # 理由なし
        _arr(NG=True, 実数=8, 理由="足りない（後から届く）"),
        _arr(OK=True, 賞味期限=None),                             # 期限なし
        _arr(発注数=None, 実数=2, 賞味期限=D(2027, 7, 1)),          # JANで足した行
        _arr(発注数=None),                                       # JANで足して数がまだ
    ])
    assert pending == 2 and len(problems) == 3
    assert [(e["数量"], e["備考"]) for e in out] == [
        (10, ""), (8, "発注10→入荷8（足りない（後から届く））"), (2, "")]
