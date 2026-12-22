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
for _k in ("show_plan", "LT_ORDER", "LT_STOCK"):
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
    assert y.show_plan(rows, hidden, ne, {}) == [("a", y.LT_ORDER), ("e", y.LT_STOCK), ("g", "8")]


def test_公開中のものは送らない():
    rows = [{"code": "a", "sub-code": "", "display": "1", "lead-time-instock": "17"}]
    assert y.show_plan(rows, {"a"}, {"a": _ne("受注発注", "取扱中")}, {}) == []
