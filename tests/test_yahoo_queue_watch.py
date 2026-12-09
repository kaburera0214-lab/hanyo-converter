# -*- coding: utf-8 -*-
"""Yahoo配送グループ 滞留監視の通知の出し方（2026-12-09）。"""
import importlib.util
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)


def _load():
    spec = importlib.util.spec_from_file_location("yqw", os.path.join(ROOT, "batch", "yahoo_queue_watch.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_滞留の通知はしきい値の日と7日ごとだけ():
    m = _load()
    days = [d for d in range(0, 30) if m.alert_today(d, stale_days=3)]
    assert days == [3, 10, 17, 24]


def test_読めない理由を残す():
    src = open(os.path.join(ROOT, "batch", "yahoo_queue_watch.py"), encoding="utf-8").read()
    assert "現在値を読めず未確認（" in src
    assert "YAHOO_SELLER_ID" in src
