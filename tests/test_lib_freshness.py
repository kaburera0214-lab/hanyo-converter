# -*- coding: utf-8 -*-
"""lib/ の版ズレ読み直し（lib_freshness）の見張り。

2026-12-13 入荷登録で、消した lib/yahoo_scope を古い runner が読みに行って
本番更新の途中で落ちた。全ページが lib より先に lib_freshness.refresh() を呼び、
古い lib を読み直すことを確かめる。
"""
import glob
import os
import re
import sys
import time
import types

import lib_freshness

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_LIB_IMPORT = re.compile(r"^\s*(from lib[ .]|import lib\b(?!_))")


def _entry_files():
    return [os.path.join(ROOT, "app.py")] + sorted(glob.glob(os.path.join(ROOT, "pages", "*.py")))


def test_every_page_refreshes_before_importing_lib():
    missing = []
    for path in _entry_files():
        lines = open(path, encoding="utf-8").read().splitlines()
        call = next((i for i, l in enumerate(lines) if l.startswith("lib_freshness.refresh()")), None)
        first_lib = next((i for i, l in enumerate(lines) if _LIB_IMPORT.match(l)), None)
        if call is None or (first_lib is not None and first_lib < call):
            missing.append(os.path.basename(path))
    assert not missing, f"lib より先に lib_freshness.refresh() を呼んでいないページ: {missing}"


def _fake(name, path):
    m = types.ModuleType(name)
    m.__file__ = path
    return m


def test_changed_or_deleted_lib_module_is_purged(tmp_path, monkeypatch):
    old = tmp_path / "old.py"
    old.write_text("x = 1")
    new = tmp_path / "new.py"
    new.write_text("x = 2")
    past = time.time() - 3600
    os.utime(old, (past, past))
    monkeypatch.setattr(lib_freshness, "_baseline", time.time() - 60)

    monkeypatch.setitem(sys.modules, "lib.zz_fresh", _fake("lib.zz_fresh", str(old)))
    assert "lib.zz_fresh" not in lib_freshness.stale_modules()

    monkeypatch.setitem(sys.modules, "lib.zz_changed", _fake("lib.zz_changed", str(new)))
    monkeypatch.setitem(sys.modules, "lib.zz_gone", _fake("lib.zz_gone", str(tmp_path / "gone.py")))
    monkeypatch.setitem(sys.modules, "lib_freshness_other", _fake("x", str(new)))  # lib 以外は対象外
    assert {"lib.zz_changed", "lib.zz_gone"} <= set(lib_freshness.stale_modules())
    assert "lib_freshness_other" not in lib_freshness.stale_modules()

    saved = {n: m for n, m in sys.modules.items() if n == "lib" or n.startswith("lib.")}
    try:
        names = lib_freshness.refresh()
        assert {"lib.zz_changed", "lib.zz_gone"} <= set(names)
        assert not [n for n in sys.modules if n.startswith("lib.")]
        assert lib_freshness.refresh() == []   # 読み直した後は古くない
    finally:
        for n, m in saved.items():
            if n not in ("lib.zz_fresh", "lib.zz_changed", "lib.zz_gone"):
                sys.modules[n] = m


def test_nothing_happens_when_up_to_date(monkeypatch):
    monkeypatch.setattr(lib_freshness, "_baseline", time.time() + 3600)
    before = set(sys.modules)
    assert lib_freshness.refresh() == []
    assert set(sys.modules) == before
