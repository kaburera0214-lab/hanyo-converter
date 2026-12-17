# -*- coding: utf-8 -*-
"""在庫更新（pages/25）：相手先の画面からしか在庫を取れない仕入先の CSV を受け取って、ドライブに置く（2026-12-17）。
公開リポジトリなので、仕入先の名前はページに書かない（仕入先コードと ?name= だけ）。"""
import ast
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from tests.test_page12_soufurikomi_render import _app_test  # noqa: E402

PAGE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "pages", "25_📦_在庫更新.py")
SRC = open(PAGE, encoding="utf-8").read()


def _check_csv():
    tree = ast.parse(SRC)
    fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "check_csv")
    ns = {}
    code = "import csv, io\n" + ast.get_source_segment(SRC, fn)
    exec(code, ns)
    return ns["check_csv"]


def _csv(n, free="12"):
    head = "商品コード,商品名,在庫数,引当数,フリー在庫数\n"
    return (head + "".join(f"K{i:05d},品{i},{free},0,{free}\n" for i in range(n))).encode("cp932")


def test_在庫一覧のCSVなら受け取る():
    n, pos, err = _check_csv()(_csv(1200), ("商品コード", "フリー在庫数"), 1000)
    assert (n, pos, err) == (1200, 1200, "")


def test_違うCSV_少なすぎる_文字化けは断る():
    f = _check_csv()
    assert "在庫一覧のCSVではない" in f("商品コード,商品名\nA,B\n".encode("cp932"), ("商品コード", "フリー在庫数"), 1000)[2]
    assert "件しかありません" in f(_csv(10), ("商品コード", "フリー在庫数"), 1000)[2]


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
    return _app_test().from_file(PAGE, default_timeout=30)


def test_手順とまだ入っていない案内を出す(page):
    page.query_params["name"] = "相手先A"
    page.run()
    assert not page.exception
    text = " ".join(m.value for m in page.markdown) + " ".join(s.value for s in page.subheader)
    assert "相手先A" in text and "在庫一覧" in text
    assert any("まだ一度も入っていません" in i.value for i in page.info)
