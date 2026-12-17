# -*- coding: utf-8 -*-
"""在庫更新（pages/25）：相手先の画面からしか在庫を取れない仕入先の CSV を、取引先を選んで受け取り、確かめてからドライブに置く。
公開リポジトリなので、仕入先の名前はページに書かない（仕入先コードと ?name= だけ）。2026-12-17"""
import ast
import datetime
import hashlib
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from tests.test_page12_soufurikomi_render import _app_test  # noqa: E402

PAGE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "pages", "25_📦_在庫更新.py")
SRC = open(PAGE, encoding="utf-8").read()
TODAY = datetime.date(2026, 12, 17)
JST = datetime.timezone(datetime.timedelta(hours=9))


def _fns():
    """ページから SOURCES と確かめの関数だけを取り出す（streamlit を動かさない）"""
    tree = ast.parse(SRC)
    keep = [n for n in tree.body if (isinstance(n, ast.FunctionDef) and n.name in ("_decode", "summarize", "check_file"))
            or (isinstance(n, ast.Assign) and any(getattr(t, "id", "") in ("SOURCES", "OK", "NE_LOGIN") for t in n.targets))]
    ns = {}
    code = "import csv, io, re, hashlib, datetime\nOK='ok'; WARN='warn'; NG='ng'\n" + "\n".join(ast.get_source_segment(SRC, n) for n in keep)
    exec(code, ns)
    return ns


NS = _fns()
SRCG = NS["SOURCES"]["g003"]


def _csv(n, code="JAB1A3SE{:04d}", free="12"):
    head = "商品コード,商品名,在庫数,引当数,フリー在庫数\n"
    return (head + "".join(f"{code.format(i)},品{i},{free},0,{free}\n" for i in range(n))).encode("cp932")


def _res(name, raw, prev=None):
    out, _ = NS["check_file"](name, raw, SRCG, TODAY, prev)
    return {item: (r, msg) for r, item, msg in out}


def test_正しいファイルは全部ok():
    r = _res("data2026121713442258576600.csv", _csv(1200))
    assert all(v[0] == "ok" for v in r.values()), r


def test_違う種類_少ない_パピーのNE_古い_前回と同じは送れない():
    assert _res("data20261217.csv", "商品コード,商品名\nA,B\n".encode("cp932"))["ファイルの種類"][0] == "ng"
    assert _res("data20261217.csv", _csv(10))["件数"][0] == "ng"
    assert "パピーのNE" in _res("data20261217.csv", _csv(1200, code="gais{:04d}-be"))["どのNEのファイルか"][1]
    assert _res("data20261210.csv", _csv(1200))["落とした日"][0] == "ng"
    raw = _csv(1200)
    prev = {"sha": hashlib.sha256(raw).hexdigest(), "rows": 1200, "pos": 1200, "at": datetime.datetime(2026, 12, 15, tzinfo=JST)}
    assert _res("data20261217.csv", raw, prev)["前回との比べ"][0] == "ng"


def test_名前を変えた_件数が大きく変わったは注意():
    assert _res("在庫.csv", _csv(1200))["落とした日"][0] == "warn"
    prev = {"sha": "x", "rows": 4000, "pos": 1200, "at": datetime.datetime(2026, 12, 15, tzinfo=JST)}
    assert _res("data20261217.csv", _csv(1200), prev)["前回との比べ"][0] == "warn"


def test_仕入先の名前をページに書かない():
    for word in ("ガイセンス", "gaisense"):
        assert word not in SRC.lower()


@pytest.fixture
def page(monkeypatch):
    from lib import auth, master_store
    from lib.invoice import drive_master
    monkeypatch.setattr(auth, "require_role", lambda *a, **k: None)
    monkeypatch.setattr(master_store, "folder_id", lambda: "root")
    monkeypatch.setattr(drive_master, "get_or_create_folder", lambda *a, **k: "folder")
    monkeypatch.setattr(drive_master, "list_files", lambda *a, **k: [])
    monkeypatch.setattr(drive_master, "find_file", lambda *a, **k: None)
    monkeypatch.setattr(drive_master, "upload_or_replace", lambda *a, **k: "id")
    return _app_test().from_file(PAGE, default_timeout=30)


def test_取引先を選んで手順とまだ入っていない案内を出す(page):
    page.query_params["code"] = "g003"
    page.query_params["name"] = "相手先A"
    page.run()
    assert not page.exception
    assert any("相手先A" in o for o in page.radio[0].options)
    text = " ".join(m.value for m in page.markdown)
    assert "取引先を選ぶ" in text and "在庫一覧" in text
    assert any("まだ一度も入っていません" in i.value for i in page.info)
