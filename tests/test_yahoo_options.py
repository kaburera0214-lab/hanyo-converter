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
