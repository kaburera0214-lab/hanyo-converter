# -*- coding: utf-8 -*-
"""Yahoo の商品データの一括読み（yahoo_item_csv）：決めた列だけ返す・無い列は黙って落とさず知らせる・0件は失敗。"""
import pytest

from batch import weekend_ship_ne as w

TEXT = "code,name,price,caption\r\na1,あ,100,長い説明\r\n"


def test_pick_columns():
    assert w.pick_csv_columns(TEXT, ["code", "price", "member-price"]) == ([{"code": "a1", "price": "100"}], ["member-price"])


@pytest.mark.parametrize("text,cols", [(TEXT, []), (TEXT, ["caption"]), ("code,price\r\n", ["code"])])
def test_rejects(text, cols):
    with pytest.raises(ValueError):
        w.pick_csv_columns(text, cols)
