# -*- coding: utf-8 -*-
"""Yahoo の選択肢とコードの入れ替え（yahoo_variants）の守り：決めた列以外を送らない・空で消さない・会員価格は価格より安い。"""
import csv
import io

import pytest

from batch import weekend_ship_ne as w

OK = {"code": "x1", "options": "カラー A B", "sub-code": "カラー:A=x1a&カラー:B=x1b", "price": "1000", "member-price": "980",
      "product-category": "2156"}


def test_only_given_columns():
    rows = list(csv.reader(io.StringIO(w.yahoo_variants_csv([OK]).decode("cp932"))))
    assert rows == [["code", "options", "sub-code", "price", "member-price", "product-category"], list(OK.values())]


@pytest.mark.parametrize("bad", [
    [], [{"code": "x1"}], [{**OK, "name": "n"}], [{**OK, "options": ""}], [OK, OK],
    [{**OK, "member-price": "1000"}], [{"code": "x1", "price": "1000"}], [OK, {"code": "x2", "options": "a"}],
    [{"code": "x1", "options": "a", "sub-code": "b"}],
])
def test_rejects(bad):
    with pytest.raises(ValueError):
        w.yahoo_variants_csv(bad)
