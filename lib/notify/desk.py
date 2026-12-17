# -*- coding: utf-8 -*-
"""業務デスクへ「人が動く必要があること」を出す（2026-12-17〜。Chatwork のタスクの置き換え）。

本人は Chatwork のタスクを見ず、業務デスクだけで管理する（2026-12-16・12-17 本人）。
見張りで見つけたこと（NE API の使いすぎ・Yahoo配送グループの滞留・NEの再認可など）は、
GapBoard の Supabase の表 desk_alerts に1件ずつ追記し、管理者のPCの業務デスクが読んで出す
（work-desk/src/sources/desk_alerts.py）。表の作りと守り方は gapboard の 0049_desk_alerts.sql。

- 置くのは Fernet で暗号化した文だけ（このリポジトリは公開。本文はログにも出さない）
- 同じ件名は業務デスクで1件にまとめる（ここで重複を確かめない。確かめられずに黙るより、重ねて書くほうがよい）
- 要る Secrets は RMS キーの共通の置き場と同じ3つ: SHARED_SECRETS_URL / SHARED_SECRETS_ANON_KEY / SHARED_SECRETS_KEY
  （GitHub Actions では workflow の env で渡す。batch/st_shim が st.secrets に見せる）
- 例外は投げない（呼び出し元の処理を止めない）。送れなかったら False を返し、標準エラーに理由だけ出す
"""
import datetime
import hashlib
import json
import os
import re
import sys

import requests

TIMEOUT = 20
SOURCE = "hanyo-converter"
STAFF, ADMIN = "staff", "admin"      # 旧 chatwork.create_task の audience。誰が直せるかの目安として本文に添える


def _secret(key):
    v = os.environ.get(key, "")
    if v:
        return str(v).strip()
    try:
        import streamlit as st
        return str(st.secrets.get(key, "")).strip()
    except Exception:  # noqa: BLE001
        return ""


def _writer():
    return "github-actions" if os.environ.get("GITHUB_ACTIONS") else "streamlit"


def is_configured():
    return all(_secret(k) for k in ("SHARED_SECRETS_URL", "SHARED_SECRETS_ANON_KEY", "SHARED_SECRETS_KEY"))


def title_of(body):
    """件名＝[title]…[/title] の中身。無ければ1行目。"""
    text = body or ""
    m = re.search(r"\[title\](.*?)\[/title\]", text, re.S)
    t = m.group(1) if m else (text.strip().splitlines()[0] if text.strip() else "")
    return t.strip()


def fingerprint(title):
    """同じ件をまとめる印。件名の数字（件数・日付）は毎回変わるので外して数える。"""
    norm = re.sub(r"\d+", "#", title or "")
    return hashlib.sha256(norm.encode("utf-8")).hexdigest()[:16]


def payload(body, limit_days=3, audience=None, now=None):
    """業務デスクに渡す中身（純関数）。"""
    now = now or datetime.datetime.now(datetime.timezone.utc)
    title = title_of(body)
    return {
        "title": title,
        "body": body,
        "due": (now + datetime.timedelta(days=limit_days)).isoformat(timespec="seconds") if limit_days else None,
        "audience": audience or ADMIN,
        "at": now.isoformat(timespec="seconds"),
    }


def add(body, limit_days=3, audience=None, source=SOURCE):
    """業務デスクへ1件出す。成功で True。"""
    try:
        url = _secret("SHARED_SECRETS_URL").rstrip("/")
        anon = _secret("SHARED_SECRETS_ANON_KEY")
        key = _secret("SHARED_SECRETS_KEY")
        if not (url and anon and key):
            print("[desk] SHARED_SECRETS_* が未設定のため業務デスクへ出せません", file=sys.stderr, flush=True)
            return False
        from cryptography.fernet import Fernet
        data = payload(body, limit_days, audience)
        cipher = Fernet(key.encode()).encrypt(json.dumps(data, ensure_ascii=False).encode("utf-8")).decode()
        r = requests.post(url + "/rest/v1/rpc/desk_alert_add", timeout=TIMEOUT,
                          headers={"apikey": anon, "Authorization": "Bearer " + anon,
                                   "Content-Type": "application/json"},
                          json={"p_source": source, "p_fingerprint": fingerprint(data["title"]),
                                "p_ciphertext": cipher, "p_writer": _writer()})
        if r.status_code >= 300:
            print(f"[desk] 業務デスクへ出せませんでした（HTTP {r.status_code}）", file=sys.stderr, flush=True)
            return False
        return True
    except Exception as exc:  # noqa: BLE001
        print(f"[desk] 業務デスクへ出せませんでした（{type(exc).__name__}）", file=sys.stderr, flush=True)
        return False
