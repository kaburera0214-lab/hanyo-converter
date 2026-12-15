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


def test_every_rule_zone_appears_in_some_message_or_consult():
    """区分を足したのに依頼文のどこにも出ない、を防ぐ。"""
    handled = {sl.ZONE_TO_SINGLE, sl.ZONE_IN_HOUSE, sl.ZONE_PUSH, sl.ZONE_TOO_SHORT}
    assert {r[3] for r in sl.ZONE_RULES} <= handled


# ── 依頼文（Trelloの定型文どおり） ──
def test_messages_follow_trello_format():
    judged = sl.judge_check_rows([
        {"商品コード": "menk0002-01", "数量": 1, "賞味期限": "2026/05/20"},
        {"商品コード": "menk0001-05", "数量": 9, "賞味期限": "2026/03/10"},
        {"商品コード": "menk0001-03", "数量": 6, "賞味期限": "2026/04/25"},
        {"商品コード": "menk0001-03", "数量": 2, "賞味期限": "2026/04/05"},
        {"商品コード": "menk0001-01", "数量": 0, "賞味期限": "2026/03/10"},   # 0は依頼しない
    ], {"menk0002-01": "贈答用", "menk0001-05": "単品", "menk0001-03": "単品",
        "menk0001-01": "単品"}, D(2026, 2, 6))
    m = sl.messages(judged, {"menk0002-01": "menk0001-01×4/menk0001-04×2"})
    assert "menk0002-01×1\n→menk0001-01×4/menk0001-04×2" in m["ワン"]
    assert "★社内販売ゾーン/在庫落とし（翌月）\nmenk0001-05×9" in m["ワン"]
    assert "menk0001-01" not in m["ワン"].split("在庫落とし")[1]
    assert "★販売強化ゾーン（翌々月）\nmenk0001-03×8" in m["マーケ"]   # 同じ商品は合算
    assert m["要依頼"] and m["要販促"]


def test_messages_say_nashi_when_empty():
    m = sl.messages([], {})
    assert "なし" in m["ワン"] and "なし" in m["マーケ"]
    assert not m["要依頼"] and not m["要販促"]


def test_split_multiplied_by_box_count():
    judged = [{"商品コード": "menk0002-02", "数量": 2, "賞味期限": D(2026, 5, 1),
               "有効日数": 0, "有効月数": 3, "区分": sl.ZONE_TO_SINGLE, "備考": ""}]
    assert "→menk0001-02×12" in sl.messages(judged, {"menk0002-02": "menk0001-02×6"})["ワン"]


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
