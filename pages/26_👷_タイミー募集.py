# -*- coding: utf-8 -*-
"""
タイミー募集（スタッフがタイミーにログインせずに、募集を出し・マッチングした人を見るページ）

実際にタイミーの画面を操作するのは、管理者のPCの AIworkspace\\timee-match-guard。
このページは頼みを渡し、PCが読んだ結果を見せるだけ。

- このページ → PC（募集する）: Googleドライブの共有マスタのフォルダ／timee／tm_cmd_*.json。PCは読むだけで、
  2分毎に拾ってタイミーの「このひな形を元に求人を作成」で出す（src/serve.py・src/posting.py が正本）
- PC → このページ（これからの求人・マッチングした人・知らせ・募集の結果）: 共通の置き場（Supabase の関数
  shared_secret_get）の timee_state。PCが暗号化して追記する。ワーカーの名前を含むので、ページでも外に出さない
- このリポジトリは公開なので、ワーカーの情報・判定の決まりはここに書かない（正本は PC 側 src/rules.py）
- 入力はスタッフが決めること（日にち・時間・人数・パターン）だけ。時給・交通費などは PC 側の POST_DEFAULTS
"""
import datetime
import json
import uuid

import requests
import streamlit as st
import streamlit.components.v1 as components
import lib_freshness  # noqa: E402  lib/ が古いまま残っていたら読み直す（説明は lib_freshness.py）
lib_freshness.refresh()

st.set_page_config(page_title="タイミー募集", page_icon="👷", layout="wide")   # シフトのカレンダーを横に切らさず出すため

from lib.auth import require_role  # noqa: E402
require_role("timee", "receiving", "stock")   # 今の倉庫スタッフのロールのままで開けるように（lib/auth.py の説明）

try:
    from streamlit_autorefresh import st_autorefresh  # noqa: E402
except ImportError:          # 手元のテスト環境に無いとき（本番の requirements.txt には入っている）
    def st_autorefresh(**_):
        return None

from lib import master_store                       # noqa: E402
from lib.invoice import drive_master               # noqa: E402

JST = datetime.timezone(datetime.timedelta(hours=9))
SUBFOLDER = "timee"                 # 正本: timee-match-guard src/bridge.py の SUBFOLDER
STATE_NAME = "timee_state"          # 正本: timee-match-guard src/bridge.py の STATE_NAME
STALE_MIN = 75                      # 見張りは30分毎。2回ぶん来なければ止まっているとみなす
PATTERNS = {"hitode": "人手用（未経験歓迎・とにかく人手がほしい日）", "saiyo": "採用用（長く来てくれる人を探したい日）"}
WEEK = "月火水木金土日"
KIND = {"candidate": "🔴 キャンセル", "ask": "🟡 判断のお願い", "watch": "記録だけ", "waiting": "メッセージ待ち", "ok": "問題なし"}
POST_STATE = {"queued": "⏳ 受付待ち", "working": "⏳ 入力中", "done": "✅ 公開済み", "checked": "🧪 確認画面まで（試し）",
              "failed": "❌ 出せませんでした"}
ACK_TEXT = ("企業側の事情（外部環境による営業中止や仕事量の減少等を含みます）によるキャンセルを行う場合、"
            "企業から休業手当が必要となる場合があります。（タイミーの確認画面の注意書き）")


CAL_HEIGHT = 1100  # シフトの月カレンダーが1画面に収まる高さ。はみ出した分は枠の中でスクロール


def _now():
    return datetime.datetime.now(JST)


def _secret(k):
    return str(st.secrets.get(k, "")).strip()


@st.cache_resource(show_spinner=False)
def _folder():
    return drive_master.get_or_create_folder(SUBFOLDER, master_store.folder_id())


def read_state():
    url, anon, key = _secret("SHARED_SECRETS_URL"), _secret("SHARED_SECRETS_ANON_KEY"), _secret("SHARED_SECRETS_KEY")
    if not (url and anon and key):
        return None, "共通の置き場の設定（SHARED_SECRETS_*）がありません"
    try:
        r = requests.post(url.rstrip("/") + "/rest/v1/rpc/shared_secret_get", timeout=15,
                          json={"p_name": STATE_NAME, "p_reader": "streamlit"},
                          headers={"apikey": anon, "Authorization": "Bearer " + anon})
        r.raise_for_status()
        rows = r.json() or []
        if not rows:
            return None, "まだPCから何も届いていません"
        from cryptography.fernet import Fernet
        return json.loads(Fernet(key.encode()).decrypt(rows[0]["ciphertext"].encode()).decode("utf-8")), ""
    except Exception as exc:  # noqa: BLE001
        return None, "PCの結果を読めません（{}）".format(type(exc).__name__)


def send_post(body):
    name = "tm_cmd_{}_{}.json".format(_now().strftime("%Y%m%d%H%M%S"), body["id"][:8])
    drive_master.upload_bytes(json.dumps(body, ensure_ascii=False).encode("utf-8"), name, _folder(),
                              mimetype="application/json")


def _dt(s):
    try:
        return datetime.datetime.fromisoformat(s)
    except (TypeError, ValueError):
        return None


def _day(d):
    return "{}/{}（{}）".format(d.month, d.day, WEEK[d.weekday()])


def _pct(v):
    return "ー" if v is None else "{:g}%".format(v)


st_autorefresh(interval=30000, key="timee_refresh")
st.title("👷 タイミー募集")
state, err = read_state()
if err:
    st.warning(err)
state = state or {}

guard_at = _dt(state.get("guard_at"))
if guard_at and (_now().replace(tzinfo=None) - guard_at).total_seconds() > STALE_MIN * 60:
    st.error("PCの見張りが {} から止まっています。下の情報は古いままです。管理者に知らせてください".format(
        guard_at.strftime("%m/%d %H:%M")))
elif guard_at:
    st.caption("PCが最後にタイミーを見た時刻 {}（30分毎）".format(guard_at.strftime("%m/%d %H:%M")))

# ---- 知らせ（キャンセル・判断のお願い） ----
matched = state.get("matched") or []
notices = [m for m in matched if m.get("notice")]
st.subheader("知らせ")
if not notices:
    st.success("今、対応が要る人はいません")
for m in notices:
    n = m["notice"]
    with st.container(border=True):
        st.markdown("**{}**　{}".format(KIND.get(m["kind"], m["kind"]), n["title"].split("：", 1)[-1]))
        st.text(n["body"])
        c1, c2, c3 = st.columns(3)
        c1.link_button("求人を開く（キャンセルはここ）", m["offering_url"], use_container_width=True)
        c2.link_button("ワーカーの詳細", m["worker_url"], use_container_width=True)
        c3.link_button("メッセージ", m["room_url"], use_container_width=True)

# ---- カレンダー（シフトツールの閲覧用の月間シフトをそのまま中に出す。社員・タイミー・バイトレ・募集中が1枚で見える） ----
st.subheader("カレンダー")
today = _now().date()
share = state.get("shift_share_url") or ""
if not share:
    st.warning("カレンダーの表示先がまだ届いていません（PCの見張りが次に動くと出ます）")
else:
    nxt = (today.replace(day=1) + datetime.timedelta(days=32)).replace(day=1)
    t1, t2 = st.tabs(["{}月".format(today.month), "{}月".format(nxt.month)])
    for tab, d in ((t1, today), (t2, nxt)):
        with tab:
            components.iframe("{}?month={:%Y-%m}".format(share, d), height=CAL_HEIGHT, scrolling=True)

# ---- 募集を出す ----
st.subheader("募集を出す")
days = [today + datetime.timedelta(days=i) for i in range(0, 61)]
times = ["{:02d}:{:02d}".format(h, m) for h in range(6, 23) for m in (0, 15, 30, 45)]
with st.form("post", clear_on_submit=True):
    pattern = st.radio("パターン", list(PATTERNS), format_func=PATTERNS.get, horizontal=False)
    picked = st.multiselect("日にち（いくつでも）", days, format_func=_day)
    c1, c2, c3 = st.columns(3)
    start = c1.selectbox("開始", times, index=times.index("10:00"))
    end = c2.selectbox("終了", times, index=times.index("13:00"))
    people = c3.number_input("人数（1日あたり）", min_value=1, max_value=10, value=1, step=1)
    st.caption(ACK_TEXT)
    ack = st.checkbox("休業手当に関する事項を確認しました。")
    st.caption("時給・交通費・自動送信メッセージ（出勤確認のお願い）はいつもの内容で出します。6時間を超える日はタイミーの画面で直接作ってください。")
    go = st.form_submit_button("募集する", type="primary")
if go:
    if not picked:
        st.error("日にちを選んでください")
    elif end <= start:
        st.error("終了は開始より後にしてください")
    elif not ack:
        st.error("「休業手当に関する事項を確認しました。」にチェックを入れてください")
    else:
        body = {"cmd": "post", "id": uuid.uuid4().hex, "pattern": pattern,
                "dates": [d.isoformat() for d in picked], "start": start, "end": end, "people": int(people),
                "ack": True, "at": _now().isoformat(timespec="seconds"),
                "by": st.session_state.get("auth_user", "") or "page"}
        try:
            send_post(body)
            st.success("受け付けました。2〜3分でPCがタイミーに出します。結果は下の「頼んだ募集」に出ます")
        except Exception as exc:  # noqa: BLE001
            st.error("頼みを置けませんでした（{}）。もう一度押すか、管理者に知らせてください".format(type(exc).__name__))

posts = state.get("posts") or []
if posts:
    st.markdown("**頼んだ募集**")
    for p in posts:
        st.markdown("- {}　{}　{}".format(POST_STATE.get(p.get("state"), p.get("state")),
                                         p.get("desc") or json.dumps(p.get("request", {}), ensure_ascii=False),
                                         p.get("msg", "")))

# ---- これからの求人とマッチングした人 ----
st.subheader("これからの求人")
offs = state.get("offerings") or []
if state.get("offerings_url"):
    st.link_button("タイミーの求人一覧を開く", state["offerings_url"])
if not offs:
    st.info("今日以降の求人はありません")
for o in offs:
    d = datetime.date.fromisoformat(o["date"])
    head = "{} {}〜{}　{}/{}人　{}".format(_day(d), o["start"], o["end"], o["matched"], o["capacity"], o["status"])
    people_here = [m for m in matched if (m.get("start") or "").startswith("{}T{}".format(o["date"], o["start"]))]
    with st.container(border=True):
        st.markdown("**{}**".format(head))
        for m in people_here:
            score = "ー" if m.get("score") is None else "{}点".format(m["score"])
            st.markdown("{}　得点 {}・Good率 {}・直前キャンセル率 {}・当店 {}回（全体 {}回）・メッセージ {}　{}".format(
                m["name"], score, _pct(m.get("good")), _pct(m.get("lmc")), m.get("works_here", 0), m.get("works", 0),
                "あり" if m.get("replied") else "まだ", KIND.get(m.get("kind"), "")))
            st.markdown("[ワーカーの詳細]({})　[メッセージ]({})　[求人]({})".format(
                m["worker_url"], m["room_url"], m["offering_url"]))
st.caption("得点は店の中だけの参考値です（キャンセルの理由には使いません）。詳しい情報はリンクからタイミーで見てください。")
