# -*- coding: utf-8 -*-
"""
在庫更新（手作業が残っている仕入先の、在庫ファイルの受け取り口）

在庫更新の本体（仕入先の在庫表を読んで NE の取扱区分を変える）は、管理者のPCの AIworkspace\\kehin-fukkatsu が
毎日まわしている。ほとんどの仕入先は自動で、人の作業は要らない。このページは、相手先の画面からしか在庫を
取り出せない仕入先（相手先の NE。NE の画面は AI が操作できない）の分だけ、スタッフにファイルを落としてもらい、
確かめてから Google ドライブ（共有マスタのフォルダ／stock_update／<仕入先コード>）に置く。PC はそのフォルダを読む。

- 仕入先は SOURCES に1件足せば増やせる（手順・ファイルの確かめ方も仕入先ごと）。2026-12-17 ユーザー
  「今後もこういう形が残る可能性があるので、仕入先単位で拡張する前提で。取引先を選ぶ形に。ファイルチェックも」
- このリポジトリは公開なので、仕入先の名前は書かない（仕入先コードだけ）。名前は Chatwork・Trello のリンクの
  ?code=…&name=… で開いたときにドライブの stock_update/labels.json に控え、次から選ぶ欄に出す（Secrets の
  STOCK_UPLOAD_NAMES があればそちらが先）
- 入れ忘れの知らせ（倉庫とのグループへ）と、受け取ったファイルの読み方・決まりは kehin-fukkatsu 側が正本
  （src/upload_watch.py・src/sites/partner_ne.py）。このページは受け取って確かめるだけ
"""
import csv
import datetime
import hashlib
import io
import json
import re

import streamlit as st
import lib_freshness  # noqa: E402  lib/ が古いまま残っていたら読み直す（説明は lib_freshness.py）
lib_freshness.refresh()

st.set_page_config(page_title="在庫更新", page_icon="📦", layout="centered")

from lib.auth import require_role  # noqa: E402
require_role("stock", "pricing", "receiving")   # 今のロールのままで開けるように（lib/auth.py の説明）

from lib import master_store                       # noqa: E402
from lib.invoice import drive_master               # noqa: E402

JST = datetime.timezone(datetime.timedelta(hours=9))
ROOT_FOLDER = "stock_update"
LABELS = "labels.json"
TRELLO = "https://trello.com/c/5JpJeMni"
NE_LOGIN = "https://base.next-engine.org/users/sign_in"

# 受け取る仕入先（仕入先コード → 落とし方と確かめ方）。足すときはここに1件足す。
# 頻度と「何日あいたら知らせるか」の正本は kehin-fukkatsu の src/upload_watch.py（ここの freq は案内の文言）
SOURCES = {
    "g003": {
        "how": "相手先のネクストエンジン",
        "freq": "週2回（火曜・金曜）",
        "steps": [
            f"相手先から預かっているネクストエンジンのアカウントでログインする（パピーのNEではありません）：[ネクストエンジンのログイン]({NE_LOGIN})",
            "上のメニューの「分析」→「CSVファイル」→「在庫一覧」を開く",
            "条件は何も入れずにダウンロードする（全商品。商品が多いので商品一覧ではなく在庫一覧から落とします）",
            "落ちてきた CSV（名前は data＋数字.csv）を、下の「ファイルを入れる」に入れる。確かめた結果が出たら「送る」を押す",
        ],
        # ファイルの確かめ方
        "columns": ["商品コード", "商品名", "在庫数", "引当数", "フリー在庫数"],   # これが全部あること（列の順は問わない）
        "code_col": "商品コード",
        "stock_col": "フリー在庫数",
        "min_rows": 1000,                                   # 12/17 は 4,274件
        "code_pattern": r"^[A-Z0-9][A-Z0-9-]{5,}$",         # 相手先の商品コードの形（12/17 は 99.9% がこの形）
        "code_share": 0.95,
        "own_pattern": r"^[a-z]{3,6}\d{4}",                 # パピーの商品コードの形（パピーのNEから落とした取り違え）
        "file_name": r"^data(\d{8})\d*\.csv$",              # NE が付ける名前（落とした日時）
        "max_file_days": 2,                                 # これより前に落としたファイルは古い
    },
}
OK, WARN, NG = "ok", "warn", "ng"


def _today():
    return datetime.datetime.now(JST).date()


@st.cache_resource(show_spinner=False)
def _root():
    return drive_master.get_or_create_folder(ROOT_FOLDER, master_store.folder_id())


@st.cache_resource(show_spinner=False)
def _folder(code):
    return drive_master.get_or_create_folder(code, _root())


def _labels():
    try:
        names = dict(st.secrets.get("STOCK_UPLOAD_NAMES", {}))
    except Exception:  # noqa: BLE001
        names = {}
    if "stock_labels" not in st.session_state:
        saved = {}
        try:
            f = drive_master.find_file(LABELS, _root())
            if f:
                saved = json.loads(drive_master.download_bytes(f["id"]).decode("utf-8"))
        except Exception:  # noqa: BLE001
            pass
        st.session_state["stock_labels"] = saved
    out = dict(st.session_state["stock_labels"])
    q_code, q_name = st.query_params.get("code"), st.query_params.get("name")
    if q_code in SOURCES and q_name and out.get(q_code) != q_name:
        out[q_code] = q_name
        st.session_state["stock_labels"] = out
        try:   # 次からリンク無しで開いても名前で選べるように控える
            drive_master.upload_or_replace(json.dumps(out, ensure_ascii=False).encode("utf-8"), LABELS, _root(),
                                           mimetype="application/json")
        except Exception:  # noqa: BLE001
            pass
    return {c: names.get(c) or out.get(c) or f"仕入先コード {c}" for c in SOURCES}


def _uploads(code):
    files = drive_master.list_files(_folder(code), code)
    files = sorted(files, key=lambda f: f["modifiedTime"], reverse=True)
    for f in files:
        f["at"] = datetime.datetime.fromisoformat(f["modifiedTime"].replace("Z", "+00:00")).astimezone(JST)
    return files


def _decode(raw: bytes):
    for enc in ("cp932", "utf-8-sig"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            pass
    return None


def summarize(raw: bytes, src: dict):
    """CSV を読んで (件数, 在庫ありの件数, 見出し, 商品コードの一覧)。読めなければ None"""
    text = _decode(raw)
    if text is None:
        return None
    rows = list(csv.reader(io.StringIO(text)))
    head = [h.strip() for h in (rows[0] if rows else [])]
    codes, pos = [], 0
    if src["code_col"] in head and src["stock_col"] in head:
        cc, cs = head.index(src["code_col"]), head.index(src["stock_col"])
        for r in rows[1:]:
            if len(r) > max(cc, cs) and r[cc].strip():
                codes.append(r[cc].strip())
                try:
                    pos += float(r[cs] or 0) > 0
                except ValueError:
                    pass
    return {"rows": max(len(rows) - 1, 0), "pos": pos, "head": head, "codes": codes}


def check_file(name: str, raw: bytes, src: dict, today, prev: dict | None = None):
    """入れたファイルの確かめ。[(結果 ok/warn/ng, 項目, 説明)] と、読めた中身の要約を返す。
    prev＝前回入れたファイルの {"sha", "rows", "pos", "at"}（無ければ None）"""
    out = []
    s = summarize(raw, src)
    if s is None:
        return [(NG, "文字", "文字が読めません。ネクストエンジンから落としたCSVをそのまま入れてください（Excelで開いて保存し直さない）")], None
    miss = [c for c in src["columns"] if c not in s["head"]]
    if miss:
        out.append((NG, "ファイルの種類", f"「{'・'.join(miss)}」の列がありません。手順2の「在庫一覧」から落としたCSVか確かめてください"))
        return out, s
    out.append((OK, "ファイルの種類", "在庫一覧のCSVです"))
    if s["rows"] < src["min_rows"]:
        out.append((NG, "件数", f"商品が{s['rows']:,}件しかありません（いつもは{src['min_rows']:,}件以上）。条件を入れずに全商品で落としてください"))
    else:
        out.append((OK, "件数", f"商品 {s['rows']:,}件（そのうち在庫がある商品 {s['pos']:,}件）"))
    codes = s["codes"] or [""]
    own = sum(1 for c in codes if re.match(src["own_pattern"], c)) / len(codes)
    theirs = sum(1 for c in codes if re.match(src["code_pattern"], c)) / len(codes)
    if own > 0.3:
        out.append((NG, "どのNEのファイルか", "パピーの商品コードが並んでいます。パピーのNEではなく、相手先のNEから落としてください"))
    elif theirs < src["code_share"]:
        out.append((NG, "どのNEのファイルか", f"商品コードの形がいつもと違います（いつもの形は{theirs:.0%}）。この取引先のNEから落としたか確かめてください"))
    else:
        out.append((OK, "どのNEのファイルか", "この取引先の商品コードです"))
    m = re.match(src["file_name"], name or "")
    if m:
        try:
            got = datetime.datetime.strptime(m.group(1), "%Y%m%d").date()
            age = (today - got).days
            if age > src["max_file_days"]:
                out.append((NG, "落とした日", f"{got:%m/%d} に落とした古いファイルです。今日あらためて落としてください"))
            else:
                out.append((OK, "落とした日", f"{got:%m/%d} に落としたファイルです"))
        except ValueError:
            out.append((WARN, "落とした日", "ファイル名から落とした日が読めません。今日落としたファイルか確かめてください"))
    else:
        out.append((WARN, "落とした日", "ファイル名がいつもと違います（名前を変えた？）。今日落としたファイルか確かめてください"))
    if prev:
        if prev.get("sha") == hashlib.sha256(raw).hexdigest():
            out.append((NG, "前回との比べ", f"前回（{prev['at']:%m/%d}）入れたファイルと同じです。今日あらためて落としてください"))
        elif prev.get("rows") and abs(s["rows"] - prev["rows"]) / prev["rows"] > 0.2:
            out.append((WARN, "前回との比べ", f"商品の数が前回（{prev['rows']:,}件）から大きく変わっています。全商品で落としたか確かめてください"))
        elif prev.get("pos") and abs(s["pos"] - prev["pos"]) / prev["pos"] > 0.5:
            out.append((WARN, "前回との比べ", f"在庫がある商品の数が前回（{prev['pos']:,}件）から大きく変わっています。いつもの在庫一覧か確かめてください"))
        else:
            out.append((OK, "前回との比べ", f"前回（{prev['at']:%m/%d}）と比べておかしなところはありません"))
    return out, s


@st.cache_data(show_spinner=False, ttl=600)
def _prev_summary(code, file_id, at_iso):
    raw = drive_master.download_bytes(file_id)
    s = summarize(raw, SOURCES[code]) or {}
    return {"sha": hashlib.sha256(raw).hexdigest(), "rows": s.get("rows"), "pos": s.get("pos")}


ICON = {OK: "✅", WARN: "⚠️", NG: "❌"}

st.title("📦 在庫更新")
st.markdown(
    "ほとんどの仕入先は、仕組みが毎日自動で在庫を更新しています。**自動化済みの仕入先は作業不要**です"
    f"（どれが自動かは [Trelloの在庫更新カード]({TRELLO}) の「自動化済み（作業不要）」）。\n\n"
    "ここは、相手先の画面からしか在庫を取り出せないため、**ファイルを落として入れてもらう取引先**の受け取り口です。"
    "入れたあとの在庫の判定とNEへの反映は、仕組みが自動でやります。")

try:
    names = _labels()
    ups = {c: _uploads(c) for c in SOURCES}
    drive_ok = True
except Exception as e:  # noqa: BLE001
    names, ups, drive_ok = {c: f"仕入先コード {c}" for c in SOURCES}, {c: [] for c in SOURCES}, False
    st.error(f"Googleドライブにつながりません（{type(e).__name__}）。時間をおいて開き直してください")


def _last_text(code):
    f = (ups.get(code) or [None])[0]
    if not f:
        return "まだ一度も入っていません", None
    d = (_today() - f["at"].date()).days
    return f"前回 {f['at']:%m/%d %H:%M}（{'今日' if d == 0 else f'{d}日前'}）", d


st.markdown("#### 1. 取引先を選ぶ")
codes = list(SOURCES)
pick = st.query_params.get("code")
code = st.radio("取引先", codes, index=codes.index(pick) if pick in codes else 0, horizontal=True,
                format_func=lambda c: f"{names[c]}　（{_last_text(c)[0]}）", label_visibility="collapsed")
src = SOURCES[code]
st.query_params["code"] = code

text, days = _last_text(code)
st.caption(f"{src['how']}・頻度：{src['freq']}。決まった日に入っていないと、倉庫とのグループのChatworkに知らせが届きます")
if days is None:
    st.info(text)
elif days <= 3:
    st.success(text)
else:
    st.warning(text + "。入れ忘れていませんか")

st.markdown("#### 2. ファイルを落とす")
st.markdown("\n".join(f"{i}. {s}" for i, s in enumerate(src["steps"], 1)))

st.markdown("#### 3. ファイルを入れて確かめる")
up = st.file_uploader("ファイルを入れる（CSV）", type=["csv"], key=f"up_{code}")
if up is not None:
    raw = up.getvalue()
    prev = None
    if ups.get(code):
        f = ups[code][0]
        try:
            prev = {**_prev_summary(code, f["id"], f["modifiedTime"]), "at": f["at"]}
        except Exception:  # noqa: BLE001
            prev = None
    result, s = check_file(up.name, raw, src, _today(), prev)
    for r, item, msg in result:
        st.markdown(f"{ICON[r]} **{item}**：{msg}")
    ng = any(r == NG for r, *_ in result)
    warn = any(r == WARN for r, *_ in result)
    if ng:
        st.error("このファイルは送れません。❌ のところを直して、落とし直したファイルを入れてください")
    else:
        sure = True
        if warn:
            sure = st.checkbox("⚠️ のところを確かめました。このまま送ります", key=f"sure_{code}")
        st.markdown("#### 4. 送る")
        if st.button("送る", type="primary", key=f"send_{code}", disabled=not (drive_ok and sure)):
            try:
                saved = drive_master.upload_versioned(raw, code, _folder(code))
                st.success(f"受け取りました（{saved}）。在庫の判定とNEへの反映は仕組みが自動でやります。作業はここまでです")
                st.cache_data.clear()
            except Exception as e:  # noqa: BLE001
                st.error(f"送れませんでした（{type(e).__name__}）。もう一度「送る」を押してください")

if drive_ok and ups.get(code):
    with st.container(border=True):
        st.caption("最近入ったファイル")
        for f in ups[code][:5]:
            st.caption(f"{f['at']:%m/%d %H:%M}　{f['name']}")
        st.caption(f"置き場所：[Googleドライブのフォルダ](https://drive.google.com/drive/folders/{_folder(code)})")
