# -*- coding: utf-8 -*-
"""Chatwork 通知: 止まった知らせは倉庫とのグループへ【自動通知】（2026-12-14）。タスク作成は 2026-12-17 にやめた。"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from lib.notify import chatwork  # noqa: E402


class _Res:
    def __init__(self, code=200, data=None):
        self.status_code, self._data = code, data

    def json(self):
        return self._data


def _secrets(monkeypatch, **vals):
    base = {"CHATWORK_API_TOKEN": "OWNER"}
    base.update(vals)
    monkeypatch.setattr(chatwork, "_secret", lambda k: base.get(k, ""))


def test_alert_room_uses_souko_and_head(monkeypatch):
    _secrets(monkeypatch, CHATWORK_SOUKO_API_TOKEN="SOUKO")
    sent = {}
    monkeypatch.setattr(chatwork.requests, "post",
                        lambda url, headers, data, timeout: sent.update(url=url, token=headers["X-ChatWorkToken"],
                                                                        body=data["body"]) or _Res())
    assert chatwork.alert_room("本文")
    assert sent["url"].endswith(f"/rooms/{chatwork.URGENT_ROOM_ID}/messages")
    assert sent["token"] == "SOUKO"
    assert sent["body"].startswith("【自動通知】\n[To:4003238]")
    assert "本人のアカウント" not in sent["body"]


def test_alert_room_falls_back_to_owner_and_says_so(monkeypatch):
    _secrets(monkeypatch)
    sent = {}
    monkeypatch.setattr(chatwork.requests, "post",
                        lambda url, headers, data, timeout: sent.update(token=headers["X-ChatWorkToken"],
                                                                        body=data["body"]) or _Res())
    assert chatwork.alert_room("本文")
    assert sent["token"] == "OWNER" and "本人のアカウントから送っています" in sent["body"]
