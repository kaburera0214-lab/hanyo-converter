# -*- coding: utf-8 -*-
"""タイミー募集（pages/26）：PCが暗号化して置いた状態を読んで、知らせ・求人・マッチングした人を出す。2026-12-18
ワーカーの名前は架空（公開リポジトリ）。"""
import datetime
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from tests.test_page12_soufurikomi_render import _app_test  # noqa: E402

PAGE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "pages", "26_👷_タイミー募集.py")


def _state():
    now = datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=9))).replace(tzinfo=None)
    day = (now + datetime.timedelta(days=3)).date().isoformat()
    m = {"start": f"{day}T10:00:00", "template": "人手用", "name": "見本 太郎", "score": 88, "good": 100.0, "lmc": 3.0,
         "works": 20, "works_here": 1, "bad": 0, "replied": False, "kind": "candidate",
         "notice": {"title": "キャンセル：見本 太郎 12/21 10:00", "body": "条件を満たさない：直前キャンセル率 3%", "deadline": None},
         "offering_url": "https://example.com/o/1", "worker_url": "https://example.com/u/1", "room_url": "https://example.com/r/1"}
    return {"shift_share_url": "https://example.com/share/x/shifts", "generated_at": now.isoformat(), "guard_at": now.isoformat(), "summary": "",
            "offerings_url": "https://example.com/o", "matched": [m],
            "offerings": [{"date": day, "start": "10:00", "end": "13:00", "status": "求人中", "matched": 1, "capacity": 2}],
            "posts": [{"id": "x", "state": "done", "desc": "人手用 12/21（日） 10:00〜13:00 2人", "msg": "公開しました"}]}


def test_page_shows_state(monkeypatch):
    from cryptography.fernet import Fernet
    import requests
    key = Fernet.generate_key().decode()
    cipher = Fernet(key.encode()).encrypt(json.dumps(_state(), ensure_ascii=False).encode()).decode()

    class R:
        def raise_for_status(self):
            pass

        def json(self):
            return [{"ciphertext": cipher}]

    monkeypatch.setattr(requests, "post", lambda *a, **k: R())
    at = _app_test().from_file(PAGE, default_timeout=30)
    at.secrets["SHARED_SECRETS_URL"] = "https://example.supabase.co"
    at.secrets["SHARED_SECRETS_ANON_KEY"] = "anon"
    at.secrets["SHARED_SECRETS_KEY"] = key
    at.run()
    assert not at.exception
    text = " ".join(m.value for m in at.markdown)
    assert "見本 太郎" in text and "直前キャンセル率 3%" in text and "1/2人" in text and "公開しました" in text
    assert any("条件を満たさない" in t.value for t in at.text)
    assert len(at.tabs) == 2                       # カレンダー（今月・来月）をページの中に出す
    assert not any("カレンダーの表示先" in w.value for w in at.warning)


def test_page_without_state_still_renders(monkeypatch):
    at = _app_test().from_file(PAGE, default_timeout=30)
    at.run()
    assert not at.exception
    assert any("SHARED_SECRETS" in w.value for w in at.warning)
