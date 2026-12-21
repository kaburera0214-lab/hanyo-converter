# -*- coding: utf-8 -*-
"""
土日祝出荷（倉庫スタッフだけで回す日のための、一本道の案内ページ）

実際の処理（出荷する伝票を決める・B2で送り状を発行・印刷・送り状番号をNEへ）は、倉庫のPCの
AIworkspace\\weekend-shipping が行う。このページは「今の1手順」を出し、スタッフのボタンと
NEから保存したファイルを受け取って、倉庫のPCへ渡すだけ。

- 倉庫のPC → このページ（今の手順）: 共通の置き場（Supabase の関数 shared_secret_get）の
  weekend_ship_state_YYYYMMDD。PCが暗号化して追記する。手順名・件数・文言だけで、氏名・住所は無い
- このページ → 倉庫のPC（ボタン）: Googleドライブの weekend_ship/ws_cmd_*.json。PCは読むだけ
- NEで保存したファイルは、倉庫PCのChromeの保存先（パソコン版ドライブで同期する「土日祝出荷_NEの保存先」）
  から倉庫のPCが自動で拾う。このページにファイルを入れる必要は無い（2026-11-18 ユーザー指示：ドラッグさせない）
- 手順と文言の正本は weekend-shipping の src/flow.py（このページに手順を書かない）
- ヤマトの集荷依頼（土日祝）の時間帯・ご要望の決まりは weekend-shipping の src/pickup.py（ページは plan を見せるだけ）
"""
import datetime
import json
import time

import requests
import streamlit as st
import lib_freshness  # noqa: E402  lib/ が古いまま残っていたら読み直す（説明は lib_freshness.py）
lib_freshness.refresh()

st.set_page_config(page_title="土日祝出荷", page_icon="🚚", layout="centered")

from lib.auth import require_role  # noqa: E402
require_role("receiving")          # 入荷登録と同じ（倉庫スタッフ）

from streamlit_autorefresh import st_autorefresh  # noqa: E402

from lib import master_store                       # noqa: E402
from lib.invoice import drive_master               # noqa: E402

JST = datetime.timezone(datetime.timedelta(hours=9))
SUBFOLDER = "weekend_ship"
# 試験の日に保存してもらう見本（中身は空。名前だけ本番のNEのファイルに合わせる）
TEST_PDF = (b"%PDF-1.4\n1 0 obj<</Type/Catalog/Pages 2 0 R>>endobj\n2 0 obj<</Type/Pages/Kids[3 0 R]/Count 1>>endobj\n"
            b"3 0 obj<</Type/Page/Parent 2 0 R/MediaBox[0 0 595 842]>>endobj\ntrailer<</Root 1 0 R>>\n%%EOF\n")
TEST_CSV = "お客様管理番号,送り状種類\n".encode("cp932")


def _today():
    return datetime.datetime.now(JST).date()


def _secret(k):
    return str(st.secrets.get(k, "")).strip()


@st.cache_resource(show_spinner=False)
def _folder_ids(day_s):
    root = drive_master.get_or_create_folder(SUBFOLDER, master_store.folder_id())
    files = drive_master.get_or_create_folder("files", root)
    return root, drive_master.get_or_create_folder(day_s, files)


def read_state(day_s):
    url, anon, key = _secret("SHARED_SECRETS_URL"), _secret("SHARED_SECRETS_ANON_KEY"), _secret("SHARED_SECRETS_KEY")
    if not (url and anon and key):
        return None, "共通の置き場の設定（SHARED_SECRETS_*）がありません"
    try:
        r = requests.post(url.rstrip("/") + "/rest/v1/rpc/shared_secret_get", timeout=15,
                          json={"p_name": "weekend_ship_state_" + day_s.replace("-", ""), "p_reader": "streamlit"},
                          headers={"apikey": anon, "Authorization": "Bearer " + anon})
        r.raise_for_status()
        rows = r.json() or []
        if not rows:
            return None, ""
        from cryptography.fernet import Fernet
        return json.loads(Fernet(key.encode()).decrypt(rows[0]["ciphertext"].encode()).decode("utf-8")), ""
    except Exception as exc:  # noqa: BLE001
        return None, "倉庫のPCの状態を読めません（{}）".format(type(exc).__name__)


def send(day_s, cmd, step, extra=None):
    root, _ = _folder_ids(day_s)
    body = {"day": day_s, "cmd": cmd, "step": step, "at": datetime.datetime.now(JST).isoformat(timespec="seconds"),
            "by": st.session_state.get("auth_user", "") or "page"}
    body.update(extra or {})
    name = "ws_cmd_{}_{}_{}.json".format(day_s.replace("-", ""), datetime.datetime.now(JST).strftime("%H%M%S%f"), cmd)
    drive_master.upload_bytes(json.dumps(body, ensure_ascii=False).encode("utf-8"), name, root,
                              mimetype="application/json")


AIR_LI = ("リチウム電池が入っている（入っているかもしれない）荷物です。集荷のドライバーに「リチウム電池入り」と伝えて渡してください"
          "（飛行機に載らず船・トラックで運ばれ、届くまで1〜7日ほど多くかかります）")
AIR_STATE = {"lithium": "送り状と納品書をこのあと刷ります。" + AIR_LI,
             "failed": "送り状を何度か試して出せませんでした。管理者に知らせています。この伝票はそのまま置いておいてください",
             "done": "送り状と納品書を刷りました。ほかの伝票と一緒に出荷してください"}


def air_checks(s):
    """飛行機の区間で航空危険物の確認が要る伝票（倉庫のPCの air_flow.view）。県と商品だけで、氏名・住所は無い。
    答えると、倉庫のPCがその伝票の送り状 → 納品書の順に刷る。どの答えでも出荷する（入っている・分からないは陸海上輸送）。"""
    items = s.get("air_checks") or []
    if not items:
        return
    asks = [x for x in items if x.get("state") == "ask"]
    with st.container(border=True):
        st.markdown("#### ✈️ 飛行機で運ぶ区間の伝票")
        if asks:
            st.error("中身にリチウム電池（充電式の電池・モバイルバッテリーなど）が入っているか、商品を見て確かめてください。"
                     "どれを押しても出荷します（入っている・分からないときは、船・トラックで運ぶ扱いで出します）。"
                     "押すと、その伝票の送り状と納品書を刷ります。全部押すと、検品・梱包のあとで先へ進めます。")
        for x in items:
            st.markdown("**{}**（{}）  \n{}".format(x.get("label", ""), x.get("pref", ""), x.get("goods", "")))
            if x.get("state") != "ask":
                note = AIR_STATE.get(x.get("state"), "")
                if x.get("state") == "done" and x.get("lithium"):
                    note += "。" + AIR_LI
                st.caption(note)
                continue
            key = "air_{}_{}".format(s.get("run_id", ""), x.get("id"))
            if x.get("answered") or st.session_state.get(key):
                st.info("受け付けました。倉庫のPCが処理しています…（1分ほどかかります）")
                continue
            for col, (label, ans, kind) in zip(st.columns(3), (
                    ("入っていない → 出す", "ok", "primary"),
                    ("入っている → 船・トラックで出す", "li", "secondary"),
                    ("分からない → 船・トラックで出す", "unknown", "secondary"))):
                if col.button(label, key=key + "_" + ans, type=kind, use_container_width=True):
                    send(day, "air", s.get("step", ""), {"order": x.get("id"), "answer": ans})
                    st.session_state[key] = True
                    st.rerun()


WRAP_STATE = {"done": "商品マスタに書きました。次の出荷の回から、この答えで処理します",
              "skipped": "分からないとして、平日の受注担当に回します",
              "failed": "商品マスタに書けませんでした。平日の受注担当に回します"}


def wrap_checks(s):
    """ラッピングの袋の大きさが分からない商品（倉庫のPCの wrap_flow.view）。商品コードと名前だけで、お客様の情報は無い。
    答えは倉庫のPCがNEの商品マスタ（項目4）に書く。伝票は今日は出さず、次の回から答えに沿って処理する。"""
    items = s.get("wrap_checks") or []
    if not items:
        return
    with st.container(border=True):
        st.markdown("#### 🎁 ラッピングの袋の大きさを教えてください")
        if any(x.get("state") == "ask" and not x.get("answered") for x in items):
            st.warning("ラッピング希望の注文に、包めるかどうか分からない商品があります。手の空いたときに商品を見て、"
                       "入る袋の大きさを選んでください（包めない商品は「包めない」）。「検品・梱包が終わった」を押す前に答えてください。"
                       "この注文は今日は出しません（次の出荷の回に、答えに沿って出します）。")
        for x in items:
            st.markdown("**{}**　{}（注文{}件）".format(x.get("id", ""), x.get("name", ""), x.get("orders", 0)))
            if x.get("state") != "ask":
                st.caption("{}：{}".format(x.get("answer_label", ""), WRAP_STATE.get(x.get("state"), "")))
                continue
            key = "wrap_{}_{}".format(s.get("run_id", ""), x.get("id"))
            if x.get("answered") or st.session_state.get(key):
                st.info("受け付けました（{}）。倉庫のPCが商品マスタに書いています…".format(x.get("answer_label", "")))
                continue
            for col, (label, ans) in zip(st.columns(5), (("袋S", "S"), ("袋M", "M"), ("袋L", "L"),
                                                        ("包めない", "NG"), ("分からない", "unknown"))):
                if col.button(label, key=key + "_" + ans, use_container_width=True):
                    send(day, "wrap", s.get("step", ""), {"goods": x.get("id"), "answer": ans})
                    st.session_state[key] = True
                    st.rerun()


def pay_checks(s):
    """入金を確かめられない注文（倉庫のPCの pay_check.view）。伝票番号・モール・注文番号・理由だけで、氏名・住所は無い。
    文と手順の正本は倉庫のPC。このページは答え（入金を確認できた／今日は出さない）と「保存した」を渡すだけ。"""
    pc = s.get("pay_checks") or {}
    items = pc.get("items") or []
    if not items:
        return
    with st.container(border=True):
        st.markdown("#### 💰 入金を確認できない注文")
        if any(x.get("state") == "ask" for x in items):
            st.error("📞 " + pc.get("text", ""))
        for x in items:
            st.markdown("**{}**".format(x.get("label", "")))
            if x.get("state") != "ask":
                st.caption(x.get("text", ""))
                continue
            key = "pay_{}_{}".format(s.get("run_id", ""), x.get("id"))
            if st.session_state.get(key):
                st.info("受け付けました。このあとはツールが進めます（数分かかることがあります）")
                continue
            for col, (label, ans, kind) in zip(st.columns(2), (("入金を確認できた → 出す", "paid", "primary"),
                                                              ("今日は出さない", "skip", "secondary"))):
                if col.button(label, key=key + "_" + ans, type=kind, use_container_width=True):
                    send(day, "pay", s.get("step", ""), {"order": x.get("id"), "answer": ans})
                    st.session_state[key] = True
                    st.rerun()
        save = pc.get("save")
        if save:
            st.warning("上の「保存してください」の注文だけ、もう一度NEで保存します。")
            key = "paysave_{}_{}".format(s.get("run_id", ""), save.get("id", ""))
            done = True
            for i, x in enumerate(save.get("steps") or [], 1):
                if not st.checkbox("{}. {}".format(i, x.get("text", "")), key="{}_{}".format(key, i)):
                    done = False
                if x.get("url"):
                    st.link_button(x.get("label") or "開く", x["url"])
            if save.get("pressed") or st.session_state.get(key):
                st.info(save.get("msg") or "ファイルを確かめています…（数十秒かかることがあります）")
            elif st.button("保存した", type="primary", use_container_width=True, key=key + "_go", disabled=not done):
                send(day, "paysaved", s.get("step", ""))
                st.session_state[key] = True
                st.rerun()


def pickup_panel(s):
    """ヤマトの集荷依頼（倉庫のPCの pickup.view）。件数・人数・目安を見て、終わる時刻を選ぶ。名前は出さない。
    時間帯とご要望の一文は倉庫のPCが決めて plan で渡す（このページに決まりを書かない）。"""
    pk = s.get("pickup")
    if not pk:
        return
    with st.container(border=True):
        st.markdown("#### 🚚 ヤマトの集荷を頼む")
        t, c = pk.get("total") or {}, pk.get("counts") or {}
        if pk.get("state") != "ask":
            st.info(pk.get("state_text", ""))
            if pk.get("chosen"):
                st.write("終わる時刻：{}　時間帯：{}  \nご要望：{}  \n宅急便{}個・ネコポス{}個".format(
                    pk.get("chosen"), pk.get("slot_label", ""), pk.get("comment", ""),
                    t.get("宅配便", 0), t.get("メール便", 0)))
            return
        key = "pickup_{}".format(s.get("run_id", ""))
        if st.session_state.get(key):
            st.info("受け付けました。倉庫のPCがヤマトに頼んでいます…（1分ほどかかります）")
            return
        auto = str(pk.get("auto") or "").lstrip("0")
        st.warning("{}までに、今日の作業が終わりそうな時刻を選んで「頼む」を押してください。".format(
            str(pk.get("deadline") or "9:55").lstrip("0"))
            + ("選ばないときは {} でヤマトに頼みます（おすすめより遅め）。".format(auto) if auto
               else "選ばないときは、おすすめより遅めの時刻でヤマトに頼みます。"))
        cols = st.columns(3)
        pup, te = c.get("パピー") or {}, c.get("Team EC") or {}
        people = pk.get("people") or ""
        for col, label, value, sub in (
                (cols[0], "宅配便", "{}件".format(t.get("宅配便", 0)),
                 "パピー{}・Team EC{}".format(pup.get("宅配便", 0), te.get("宅配便", 0))),
                (cols[1], "メール便", "{}件".format(t.get("メール便", 0)),
                 "パピー{}・Team EC{}".format(pup.get("メール便", 0), te.get("メール便", 0))),
                (cols[2], "今日の人数", people.split("（")[0],
                 ("（" + people.split("（", 1)[1]) if "（" in people else "シフトから")):
            col.metric(label, value)
            col.caption(sub)
        st.write("目安：**{}ごろ**に終わる見込みです（シフトの人数から計算）。".format(pk.get("estimate", "")))
        for n in pk.get("notes") or []:
            st.caption("・" + n)
        if pk.get("reject"):
            st.error(pk["reject"])
        choices, rec = pk.get("choices") or [], pk.get("recommend")
        chosen = st.radio("今日の作業はいつ終わりそうですか？", choices, horizontal=True,
                          index=choices.index(rec) if rec in choices else 0, key=key + "_time",
                          format_func=lambda x: x + ("（おすすめ）" if x == rec else ""))
        extra = st.text_area("ヤマトに伝えたいこと（なければ空欄のまま）", key=key + "_extra",
                             placeholder="荷物が大きいので台車をお願いします", height=70)
        plan = (pk.get("plan") or {}).get(chosen) or {}
        text = plan.get("comment", "") + ((" " + " ".join(extra.split())) if extra.strip() else "")
        st.markdown("**ヤマトに頼む内容**  \n時間帯：{}  \nご要望：{}  \n宅急便{}個・ネコポス{}個".format(
            plan.get("slot_label", ""), text, t.get("宅配便", 0), t.get("メール便", 0)))
        too_long = len(text.encode("cp932", errors="replace")) > int(pk.get("comment_max_bytes") or 200)
        if too_long:
            st.error("ヤマトに伝えたいことが長すぎます（全角100文字まで）。短くしてください。")
        if st.button("この内容でヤマトに頼む", type="primary", use_container_width=True, key=key + "_go",
                     disabled=too_long):
            send(day, "pickup", s.get("step", ""), {"time": chosen, "comment": extra})
            st.session_state[key] = True
            st.rerun()


day = _today().isoformat()
s, err = read_state(day)
# ヤマトの集荷の時刻を選んでいる間は、読み直しを60秒おきにする（書いている途中のコメントが消えないように）
_picking = bool(s and (s.get("pickup") or {}).get("state") == "ask"
                and not st.session_state.get("pickup_{}".format(s.get("run_id", ""))))
st_autorefresh(interval=60000 if _picking else 8000, key="ws_refresh")

st.title("🚚 土日祝出荷")
if err:
    st.error(err)
if not s:
    st.info("倉庫のPC（出荷ツール）がまだ動いていません。毎朝8:30ごろに準備ができます（平日も土日祝も）。"
            "9:00を過ぎてもこの表示のままなら、管理者に電話してください。")
    st.stop()

if s.get("dry_run"):
    st.warning("試験（ドライラン）です。NEへの書き込み・送り状の発行・印刷・Chatworkの投稿はしません。")

age = time.time() - float(s.get("published_ts") or 0)
# PCは2分おきに状態を出す。5分届かなければ、出荷ツール（倉庫のPC）が止まっている
stale = age > 300 and s.get("status") not in ("done", "stopped")
if stale:
    st.error("出荷ツール（倉庫のPC）が{:.0f}分間 動いていません。ボタンを押しても進みません。"
             "{}に電話してください。".format(age / 60, s.get("call_to") or "管理者"))

stopped = s.get("status") == "stopped"
box = st.container(border=True)
with box:
    if stopped:
        # 文の正本は倉庫のPC（weekend-shipping の flow.stop_text）。電話する相手の名前もそこから来る
        head, _, rest = (s.get("stopped_text") or "出荷ツールが止まりました。管理者に電話してください。").partition("\n")
        st.markdown("### 🛑 " + head)
        for line in rest.split("\n"):
            st.write(line)
        st.write("このページのまま、ほかの操作はしないでください。")
    else:
        if s.get("status") == "done":
            st.caption("今日の作業は終わりました")
        else:
            st.caption("あなたの作業" if s.get("who") == "staff" else "ツールが作業中です（そのままお待ちください）")
        st.markdown("### " + s.get("title", ""))
        st.write(s.get("text", ""))
        pay_checks(s)
        pickup_panel(s)
        air_checks(s)
        wrap_checks(s)
        if s.get("busy"):
            st.progress(float(s.get("percent") or 0))
        steps = s.get("steps") or []
        all_checked = True
        links = s.get("step_links") or {}
        for i, item in enumerate(steps, 1):
            t = item["text"] if isinstance(item, dict) else str(item)
            label = "{}. {}".format(i, t)
            if s.get("button"):
                # 手順を1つずつチェックしてからでないと押せない（読まずに押すのを防ぐ）
                if not st.checkbox(label, key="chk_{}_{}".format(s["step"], i)):
                    all_checked = False
            else:
                st.markdown(label)
            ln = links.get(str(i))
            if ln and ln.get("url"):
                st.link_button(ln.get("label") or "開く", ln["url"])
        if s.get("test_downloads"):
            # 試験の日：本番と同じ道（Chromeの保存 → パソコン版ドライブで同期 → 倉庫のPC）を通すための見本
            c1, c2 = st.columns(2)
            c1.download_button("試験用の納品書を保存", data=TEST_PDF, file_name="sod_試験.pdf",
                               mime="application/pdf", use_container_width=True)
            c2.download_button("試験用の配送データを保存", data=TEST_CSV, file_name="yamatoCSVB2v6_試験.csv",
                               mime="text/csv", use_container_width=True)
        # 「押した」は、この回（run_id）のこの手順ごとに覚える（やり直しの回で押せなくならないように）
        pressed_key = "pressed_{}_{}".format(s.get("run_id", ""), s.get("step", ""))
        if stale:
            st.session_state.pop(pressed_key, None)
        if s.get("button"):
            if st.session_state.get(pressed_key):
                st.info("確かめています…（数十秒かかることがあります）")
            elif st.button(s["button"], type="primary", use_container_width=True, key="btn_" + s["step"],
                           disabled=not all_checked):
                send(day, "press", s["step"])
                st.session_state[pressed_key] = True
                st.rerun()
            if not all_checked:
                st.caption("上の手順に全部チェックを付けると押せます。")
    if s.get("message"):
        # 締めの報告は複数行（保留の一覧など）。改行をそのまま見せる
        st.info(s["message"].replace("\n", "  \n"))

st.divider()
for p in s.get("progress", []):
    mark = {"done": "✅", "now": "👉", "todo": "・"}[p["state"]]
    st.write("{} {}".format(mark, p["title"]))
if s.get("files_folder"):
    st.caption("今日の伝票ファイル（Googleドライブ）: " + s["files_folder"])
