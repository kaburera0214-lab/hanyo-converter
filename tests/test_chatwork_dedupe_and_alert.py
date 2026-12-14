# -*- coding: utf-8 -*-
"""Chatwork 通知: 同じ件名の未完了タスクは重ねない／止まった知らせは倉庫とのグループへ【自動通知】（2026-12-14）。"""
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


def test_same_title_open_task_is_not_created_again(monkeypatch):
    _secrets(monkeypatch)
    posts = []
    monkeypatch.setattr(chatwork.requests, "get", lambda *a, **k: _Res(200, [
        {"body": "[info][title]Yahoo配送グループの点検が失敗しました[/title]前の本文[/info]"}]))
    monkeypatch.setattr(chatwork.requests, "post", lambda *a, **k: posts.append(k) or _Res())
    assert chatwork.create_task("[info][title]Yahoo配送グループの点検が失敗しました[/title]今日の本文[/info]",
                                audience=chatwork.ADMIN)
    assert posts == []


def test_different_title_or_unreadable_list_creates_task(monkeypatch):
    _secrets(monkeypatch)
    posts = []
    monkeypatch.setattr(chatwork.requests, "post", lambda *a, **k: posts.append(k) or _Res())
    monkeypatch.setattr(chatwork.requests, "get", lambda *a, **k: _Res(200, [{"body": "[title]別の件[/title]"}]))
    chatwork.create_task("[title]新しい件[/title]", audience=chatwork.ADMIN)
    monkeypatch.setattr(chatwork.requests, "get", lambda *a, **k: _Res(500))
    chatwork.create_task("[title]新しい件[/title]", audience=chatwork.ADMIN)   # 確かめられないときは作る
    assert len(posts) == 2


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
