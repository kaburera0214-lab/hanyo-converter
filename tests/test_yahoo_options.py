# -*- coding: utf-8 -*-
"""Yahoo の選択肢だけを書き換える処理（yahoo_options）の守り：code と options 以外の列を送らない・黙って消さない。"""
import csv
import io
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from batch import weekend_ship_ne as w  # noqa: E402


def test_csv_has_only_code_and_options_and_keeps_text():
    opt = "種類 A B\n\n無料ラッピングキット 希望しない 希望する⇒無料ラッピングキット"
    rows = list(csv.reader(io.StringIO(w.yahoo_options_csv([{"code": "x1", "options": opt}, {"code": "x2", "options": ""}])
                                       .decode("cp932"), newline="")))
    assert rows == [["code", "options"], ["x1", opt], ["x2", ""]]


@pytest.mark.parametrize("bad", [[], [{"code": "", "options": "a"}], [{"code": "a"}],
                                 [{"code": "a", "options": ""}, {"code": "a", "options": ""}]])
def test_csv_refuses_empty_missing_duplicate(bad):
    with pytest.raises(ValueError):
        w.yahoo_options_csv(bad)


def test_csv_refuses_unencodable():
    with pytest.raises(UnicodeEncodeError):
        w.yahoo_options_csv([{"code": "a", "options": "©"}])


def test_dry_run_sends_nothing(monkeypatch):
    from lib.yahoo_api import item_upload
    monkeypatch.setattr(item_upload, "upload_field_specified", lambda *a, **k: pytest.fail("送ってはいけない"))
    assert w.job_yahoo_options({"rows": [{"code": "a", "options": ""}], "dry_run": True}, None)["count"] == 1


def test_columns_refuse_price_and_missing_value():
    with pytest.raises(ValueError):
        w.yahoo_columns_csv([{"code": "a", "price": "1"}], ["price"])
    with pytest.raises(ValueError):
        w.yahoo_columns_csv([{"code": "a", "caption": "x"}], ["caption", "sp-additional"])


def test_item_text_error_is_not_empty(monkeypatch):
    from lib.yahoo_api import new_item
    monkeypatch.setattr(new_item, "peek", lambda c, max_len=2000: {"code": c, "error": "HTTP 500"} if c == "b"
                        else {"ItemCode": c, "Caption": "あ" * 5000})
    r = w.job_yahoo_item_text({"codes": ["a", "b"]}, None)
    assert not r["ok"] and list(r["errors"]) == ["b"] and len(r["texts"]["a"]["caption"]) == 5000


def test_name_is_never_empty_or_too_long():
    assert w.yahoo_columns_csv([{"code": "a", "name": "3歳～"}], ["name"]).decode("cp932") == "code,name\r\na,3歳～\r\n"
    for bad in ("", " ", "あ" * 76):
        with pytest.raises(ValueError):
            w.yahoo_columns_csv([{"code": "a", "name": bad}], ["name"])
