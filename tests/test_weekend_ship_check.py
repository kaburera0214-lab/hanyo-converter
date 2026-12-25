# -*- coding: utf-8 -*-
"""push のときの自動点検（batch/weekend_ship_ne.py check）のテスト。本番APIは呼ばない。"""
import datetime
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from batch import weekend_ship_ne as w  # noqa: E402

NOW = datetime.datetime(2026, 12, 25, 15, 0, tzinfo=w.JST)


@pytest.fixture
def env(monkeypatch):
    box = {"saved": None, "calls": [], "error": None}

    class FakeBudget:
        def __init__(self, n):
            self.used = 0

        def call(self, ep, params=None):
            self.used += 1
            box["calls"].append(ep)
            if box["error"] and ep == w.BASE_EP:
                raise box["error"]
            return {"data": []}

    monkeypatch.setattr(w, "Budget", FakeBudget)
    monkeypatch.setattr(w, "_folder", lambda: "f")
    monkeypatch.setattr(w, "_now", lambda: NOW)
    monkeypatch.setattr(w.drive_master, "find_file", lambda *a, **k: {"id": "x"} if box["saved"] else None)
    monkeypatch.setattr(w, "_read_json", lambda i: box["saved"])
    monkeypatch.setattr(w, "_write_json", lambda n, d: box.update(saved=d))
    monkeypatch.setattr(w.usage, "set_caller", lambda *a, **k: None)
    return box


def test_first_time_checks_then_skips(env):
    assert w.check() == 0 and len(env["calls"]) == 2
    assert w.check() == 0 and len(env["calls"]) == 2      # 項目が同じなら NE を呼ばない


def test_checks_again_when_fields_change_or_a_week_passes(env, monkeypatch):
    w.check()
    monkeypatch.setattr(w, "BASE_FIELDS", w.BASE_FIELDS + ["receive_order_new"])
    w.check()
    assert len(env["calls"]) == 4
    env["saved"]["at"] = (NOW - datetime.timedelta(days=7)).isoformat()
    w.check()
    assert len(env["calls"]) == 6


def test_unusable_field_is_red_and_not_recorded(env):
    env["error"] = w.client.NEError("[receive_order_date]は存在しない項目です。receive_order_dateは使えません")
    assert w.check() == 1 and env["saved"] is None


def test_other_errors_are_not_called_field_problem(env):
    env["error"] = w.client.NEError("混み合っています")
    with pytest.raises(w.client.NEError):
        w.check()
