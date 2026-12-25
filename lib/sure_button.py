# -*- coding: utf-8 -*-
"""
押したことが消えないボタン（自動で読み直すページ用。2026-12-25）

st_autorefresh のページでは、依頼を送っている数秒の間に自動の読み直しが来ると、Streamlit は
次に st.* か st.session_state に触った所で今の処理を打ち切る（SafeSessionState の _yield_callback）。
「送る → session_state に覚える」の順だと、依頼は届いたのに画面は覚えていない状態になり、
押しても反応しないように見える（2026-12-25 便種・個口の変更で実際に起きた）。

ふつうの dict に覚えれば、触っても打ち切られない。
- 押した瞬間（on_click）に memo に書く。送る前に打ち切られても、次の読み直しで続きから送る
- 送り終わったら、打ち切られる隙間なしに「送った」と書く（二重に送らない）
"""
import time

import streamlit as st

_CLICK = "_click"
KEEP_SEC = 60   # 送れないまま残った「押した」を捨てるまで（古い押下が後から動かないように）


def memo():
    """このブラウザの画面だけの覚え書き。必ずページの頭で1回取り、send の後に取り直さない。"""
    if "_sure_memo" not in st.session_state:
        st.session_state["_sure_memo"] = {}
    return st.session_state["_sure_memo"]


def button(m, label, key, where=st, **kw):
    """st.button と同じ。押されていて、まだ送っていないときに True。"""
    where.button(label, key=key, on_click=lambda: m.__setitem__(_CLICK, (key, time.time())), **kw)
    c = m.get(_CLICK)
    return bool(c and c[0] == key and time.time() - c[1] < KEEP_SEC)


def sent(m, do_send, **remember):
    """送って、押した印を消し、remember を覚える。送れなかったら印だけ消して例外を出す。"""
    try:
        do_send()
    except Exception:      # 読み直しの打ち切りは BaseException なのでここには来ない（印が残り、次で送り直す）
        m.pop(_CLICK, None)
        raise
    m.pop(_CLICK, None)
    m.update(remember)
