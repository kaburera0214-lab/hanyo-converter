# -*- coding: utf-8 -*-
"""
Chatworkへの通知（止まったときの知らせを倉庫とのグループへ投稿する alert_room だけ）。

2026-12-17 にタスク作成（create_task）をやめた。本人は Chatwork のタスクを見ず業務デスクだけで管理し、
souko へのタスクも要らなくなったため（本人）。人が動く必要があることは lib/notify/desk.py で業務デスクへ出す。
Chatwork のタスクを作るコードが増えると AIworkspace/ops-dashboard/tests/test_no_chatwork_tasks.py で落ちる。

Secrets（Streamlit Cloud）:
  CHATWORK_API_TOKEN        … Chatwork APIトークン（souko のトークンが無いときの代わり）
  CHATWORK_SOUKO_API_TOKEN  … souko のトークン（投稿はこちらから）
  CHATWORK_URGENT_ROOM_ID   … 投稿先（既定: パピー様×成都インハナ）
  CHATWORK_ADMIN_TO_IDS     … To を付ける管理者のアカウントID
未設定なら送信しない（Falseを返す）。
"""
import requests

API = "https://api.chatwork.com/v2"
TIMEOUT = 20

# 犬飼翔太 = account_id 4003238（chatwork-check の members.json より）。
ADMIN_TO_IDS = ["4003238"]

# 土日祝出荷・便種・個口の変更が止まったときの知らせ（2026-12-14 ユーザー決定）。
# 管理者はマイチャットを見ていないので、管理者が普段見ている倉庫とのグループへ、souko のアカウントから
# 先頭に【自動通知】・管理者に To で投稿する（weekend-shipping の src/chatwork.py alert() と同じ形）。
# souko のトークン（Secrets: CHATWORK_SOUKO_API_TOKEN）が無いときは本人のトークンで送り、その旨を書き添える。
URGENT_ROOM_ID = "380157680"
URGENT_HEAD = "【自動通知】"


def _secret(key):
    import streamlit as st
    v = st.secrets.get(key, "")
    return v


def _token():
    return str(_secret("CHATWORK_API_TOKEN")).strip()


def _to_ids():
    raw = _secret("CHATWORK_ADMIN_TO_IDS")
    if isinstance(raw, (list, tuple)):
        ids = [str(x).strip() for x in raw if str(x).strip()]
    else:
        ids = [x.strip() for x in str(raw).split(",") if x.strip()]
    return ids or list(ADMIN_TO_IDS)


def alert_room(body):
    """止まったときの知らせを倉庫とのグループへ（上の URGENT_ROOM_ID の説明）。成功でTrue。
    例外は投げない（呼び出し元の画面を止めない）。"""
    try:
        souko = str(_secret("CHATWORK_SOUKO_API_TOKEN")).strip()
        token = souko or _token()
        if not token:
            return False
        room = str(_secret("CHATWORK_URGENT_ROOM_ID")).strip() or URGENT_ROOM_ID
        to = _to_ids()
        text = (URGENT_HEAD + "\n" + "".join(f"[To:{i}]" for i in to) + "\n" + body
                + ("" if souko else "\n（souko のトークン CHATWORK_SOUKO_API_TOKEN が未設定のため、本人のアカウントから送っています）"))
        r = requests.post(f"{API}/rooms/{room}/messages", headers={"X-ChatWorkToken": token},
                          data={"body": text}, timeout=TIMEOUT)
        return r.status_code < 300
    except Exception:  # noqa: BLE001
        return False
