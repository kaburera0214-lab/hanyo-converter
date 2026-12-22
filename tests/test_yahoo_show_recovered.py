# -*- coding: utf-8 -*-
"""非公開にした商品を公開に戻す決まり（2026-12-22）"""
import re
from pathlib import Path

# バッチを import すると streamlit が空の部品に差し替わり、同じ実行の画面の試験が壊れる。決まりの関数だけを読み込む
_SRC = (Path(__file__).resolve().parents[1] / "batch" / "yahoo_hide_haiban.py").read_text(encoding="utf-8")


class y:      # noqa: N801
    pass


_ns: dict = {}
exec(re.search(r"^NO_TOUCH = .*$", _SRC, re.M).group(0), _ns)
exec(_SRC[_SRC.index("def sub_codes("):_SRC.index("def show_recovered(")], _ns)
for _k in ("show_plan", "targets", "leadtime_plan", "LT_ORDER", "LT_STOCK"):
    setattr(y, _k, staticmethod(_ns[_k]) if callable(_ns[_k]) else _ns[_k])


def _ne(kubun, tori, free=0, sup="z001"):
    return {"商品区分": kubun, "取扱区分": tori, "フリー在庫数": str(free), "仕入先コード": sup}


def test_自分たちが隠して売れる区分に戻ったものだけ戻す():
    ne = {"a": _ne("受注発注", "取扱中"), "b": _ne("受注発注", "取扱中"), "c": _ne("通常", "ﾒｰｶｰ取扱中止"),
          "d": _ne("通常", "取扱中", 0), "e": _ne("通常", "取扱中", 3), "f": _ne("受注発注", "取扱中", 0, "m005"),
          "g": _ne("受注発注", "取扱中")}
    rows = [{"code": c, "sub-code": "", "display": "0", "lead-time-instock": ""} for c in "abcdefg"]
    rows[6]["lead-time-instock"] = "8"
    rows.append({"code": "x", "sub-code": "", "display": "0", "lead-time-instock": ""})      # NEに無い
    hidden = set("acdefgx")      # b は前から非公開
    # d（在庫販売で在庫0）も廃盤ではないので公開に戻す＝売り切れ表示（2026-12-22）
    assert y.show_plan(rows, hidden, ne, {}) == [("a", y.LT_ORDER), ("d", y.LT_STOCK), ("e", y.LT_STOCK), ("g", "8")]


def test_公開中のものは送らない():
    rows = [{"code": "a", "sub-code": "", "display": "1", "lead-time-instock": "17"}]
    assert y.show_plan(rows, {"a"}, {"a": _ne("受注発注", "取扱中")}, {}) == []


def _mixed(display, lead):
    ne = {"p-1": _ne("通常", "ﾒｰｶｰ取扱中止"), "p-2": _ne("受注発注", "取扱中")}
    return [{"code": "p", "sub-code": "色:赤=p-1&色:青=p-2", "display": display, "lead-time-instock": lead}], ne


def test_注文を受けられる色が残っていれば隠さず_発送日は取り寄せのまま():
    rows, ne = _mixed("1", "8")
    assert _ns["sub_codes"](rows[0]["sub-code"]) == ["p-1", "p-2"]
    assert y.targets(rows, ne, {}) == ([], 0)
    assert y.leadtime_plan(rows, ne, {}) == []
    rows, ne = _mixed("0", "8")
    assert y.show_plan(rows, {"p"}, ne, {}) == [("p", "8")]
    rows, ne = _mixed("0", "")
    assert y.show_plan(rows, {"p"}, ne, {}) == [("p", y.LT_ORDER)]


def test_全部の色が廃盤で在庫0なら隠す():
    ne = {"p-1": _ne("通常", "ﾒｰｶｰ取扱中止"), "p-2": _ne("通常", "ﾒｰｶｰ取扱中止")}
    rows = [{"code": "p", "sub-code": "色:赤=p-1&色:青=p-2", "display": "1", "lead-time-instock": "4"}]
    assert y.targets(rows, ne, {}) == (["p"], 0)


def test_欠品の色が残るページは隠さず_隠していたら戻す():
    ne = {"p-1": _ne("通常", "ﾒｰｶｰ取扱中止"), "p-2": _ne("通常", "取扱中止")}
    row = {"code": "p", "sub-code": "色:赤=p-1&色:青=p-2", "lead-time-instock": ""}
    assert y.targets([{**row, "display": "1"}], ne, {}) == ([], 0)
    assert y.show_plan([{**row, "display": "0"}], {"p"}, ne, {}) == [("p", y.LT_ORDER)]
    ne["p-2"] = _ne("通常", "ﾒｰｶｰ取扱中止")
    assert y.show_plan([{**row, "display": "0"}], {"p"}, ne, {}) == []
