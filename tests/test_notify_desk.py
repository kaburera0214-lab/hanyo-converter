# -*- coding: utf-8 -*-
"""業務デスクへの知らせ（lib/notify/desk.py）。2026-12-17 に Chatwork のタスクから置き換えた。"""
import datetime
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from cryptography.fernet import Fernet  # noqa: E402

from lib.notify import desk  # noqa: E402


class _Res:
    def __init__(self, code=200):
        self.status_code = code


def test_title_and_fingerprint_ignore_changing_numbers():
    a = desk.title_of("[info][title]Yahoo配送グループが3日間ずっと未反映です（7件）[/title]本文[/info]")
    b = desk.title_of("[info][title]Yahoo配送グループが4日間ずっと未反映です（9件）[/title]別[/info]")
    assert a.startswith("Yahoo配送グループが3日間")
    assert desk.fingerprint(a) == desk.fingerprint(b)
    assert desk.fingerprint(a) != desk.fingerprint("NE API 無料枠を超過")
    assert desk.title_of("1行目\n2行目") == "1行目"


def test_payload_due():
    now = datetime.datetime(2026, 12, 17, 0, 0, tzinfo=datetime.timezone.utc)
    p = desk.payload("[title]件[/title]本文", limit_days=2, audience=desk.STAFF, now=now)
    assert p["title"] == "件" and p["due"].startswith("2026-12-19") and p["audience"] == "staff"


def test_add_posts_encrypted_row(monkeypatch):
    key = Fernet.generate_key().decode()
    env = {"SHARED_SECRETS_URL": "https://x.supabase.co/", "SHARED_SECRETS_ANON_KEY": "ANON",
           "SHARED_SECRETS_KEY": key, "GITHUB_ACTIONS": "true"}
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    sent = {}
    monkeypatch.setattr(desk.requests, "post", lambda url, timeout, headers, json: sent.update(url=url, j=json) or _Res())
    assert desk.add("[info][title]NE API 無料枠を超過[/title]秘密の本文[/info]", limit_days=3)
    assert sent["url"] == "https://x.supabase.co/rest/v1/rpc/desk_alert_add"
    assert sent["j"]["p_writer"] == "github-actions" and sent["j"]["p_source"] == "hanyo-converter"
    assert "秘密の本文" not in json.dumps(sent["j"], ensure_ascii=False)     # 公開リポジトリのログにも本文を出さない
    data = json.loads(Fernet(key.encode()).decrypt(sent["j"]["p_ciphertext"].encode()))
    assert data["title"] == "NE API 無料枠を超過" and "秘密の本文" in data["body"]


def test_add_without_secrets_or_on_http_error_returns_false(monkeypatch):
    for k in ("SHARED_SECRETS_URL", "SHARED_SECRETS_ANON_KEY", "SHARED_SECRETS_KEY"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setattr(desk, "_secret", lambda k: "")
    assert desk.add("x") is False
    key = Fernet.generate_key().decode()
    monkeypatch.setattr(desk, "_secret", lambda k: {"SHARED_SECRETS_URL": "https://x", "SHARED_SECRETS_ANON_KEY": "a",
                                                    "SHARED_SECRETS_KEY": key}[k])
    monkeypatch.setattr(desk.requests, "post", lambda *a, **k: _Res(401))
    assert desk.add("x") is False
