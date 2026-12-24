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


def test_settings_only_can_be_sent_in_bulk():
    """公開・送料・発送日だけなら300件まで。ほかの列が混ざれば今までどおり10件まで。"""
    one = {"display": "1", "delivery": "0", "postage-set": "1", "lead-time-instock": "4"}
    rows = [{"code": f"x{i}", **one} for i in range(300)]
    assert w.yahoo_variants_csv(rows).decode("cp932").splitlines()[0] == "code,display,delivery,postage-set,lead-time-instock"
    for bad in (rows + [{"code": "y", **one}], [{"code": f"x{i}", "options": "a", "display": "1"} for i in range(11)],
                [{"code": "x", **one, "delivery": "2"}], [{"code": "x", **one, "display": "公開"}], [{"code": "x", "postage-set": "a"}]):
        with pytest.raises(ValueError):
            w.yahoo_variants_csv(bad)


def test_image_can_be_sent_as_bytes(monkeypatch):
    """写真は url でなく中身（b64）でも渡せる。JPEG でなければ送らない。"""
    import base64
    import pytest
    from batch import weekend_ship_ne as w
    ok = {"images": [{"name": "abc-01.jpg", "b64": base64.b64encode(b"\xff\xd8\xff0").decode()}], "dry_run": True}
    assert w.job_yahoo_variants(ok, None)["images"] == 1
    ng = {"images": [{"name": "abc-01.jpg", "b64": base64.b64encode(b"PNG0").decode()}], "dry_run": True}
    with pytest.raises(ValueError):
        w.job_yahoo_variants(ng, None)
