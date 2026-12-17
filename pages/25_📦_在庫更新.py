# -*- coding: utf-8 -*-
"""
在庫更新（手作業が残っている仕入先の、在庫ファイルの受け取り口）

在庫更新の本体（仕入先の在庫表を読んで NE の取扱区分を変える）は、管理者のPCの AIworkspace\\kehin-fukkatsu が
毎日まわしている。ほとんどの仕入先は自動で、人の作業は要らない。このページは、相手先の画面からしか在庫を
取り出せない仕入先（相手先の NE。NE の画面は AI が操作できない）の分だけ、スタッフにファイルを落としてもらい、
ここで受け取って Google ドライブ（共有マスタのフォルダ／stock_update／<仕入先コード>）に置く。
PC はそのフォルダを読む（drive.readonly）。

- このリポジトリは公開なので、仕入先の名前は書かない（仕入先コードだけ）。名前は ?name= で渡すか、
  Secrets の STOCK_UPLOAD_NAMES（{"g003": "…"}）で出す
- 置いてから何日も入らないときの知らせ（倉庫とのグループへ）と、受け取ったファイルの読み方・決まりは
  kehin-fukkatsu 側が正本（src/upload_watch.py・src/sites/partner_ne.py）。このページは受け取るだけ
"""
import csv
import datetime
import io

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
TRELLO = "https://trello.com/c/5JpJeMni"
NE_LOGIN = "https://base.next-engine.org/users/sign_in"

# 受け取る仕入先（仕入先コード → 落とし方）。頻度の正本は kehin-fukkatsu の src/upload_watch.py（知らせの日数もそこ）
SOURCES = {
    "g003": {
        "how": "相手先のネクストエンジン",
        "freq": "週2回（火曜・金曜）",
        "steps": [
            f"相手先から預かっているネクストエンジンのアカウントでログインする（パピーのNEではありません）：[ネクストエンジンのログイン]({NE_LOGIN})",
            "上のメニューの「分析」→「CSVファイル」→「在庫一覧」を開く",
            "条件は何も入れずにダウンロードする（全商品。商品が多いので商品一覧ではなく在庫一覧から落とします）",
            "落ちてきた CSV（名前は data＋数字.csv）を、下の「ファイルを入れる」に入れて「送る」を押す",
        ],
        "need": ("商品コード", "フリー在庫数"),
        "min_rows": 1000,
    },
}


def _today():
    return datetime.datetime.now(JST).date()


def _name(code):
    q = st.query_params.get("name")
    if q and st.query_params.get("code", code) == code:
        return q
    try:
        names = dict(st.secrets.get("STOCK_UPLOAD_NAMES", {}))
    except Exception:  # noqa: BLE001
        names = {}
    return names.get(code) or f"仕入先コード {code}"


@st.cache_resource(show_spinner=False)
def _folder(code):
    root = drive_master.get_or_create_folder(ROOT_FOLDER, master_store.folder_id())
    return drive_master.get_or_create_folder(code, root)


def check_csv(raw: bytes, need, min_rows):
    """落としたファイルが在庫一覧の CSV か確かめる。(行数, フリー在庫ありの数, 問題の文 or "")"""
    for enc in ("cp932", "utf-8-sig"):
        try:
            text = raw.decode(enc)
            break
        except UnicodeDecodeError:
            text = None
    if text is None:
        return 0, 0, "文字が読めません。ネクストエンジンから落としたCSVをそのまま入れてください（Excelで開いて保存し直さない）"
    rows = list(csv.reader(io.StringIO(text)))
    head = [h.strip() for h in (rows[0] if rows else [])]
    miss = [h for h in need if h not in head]
    if miss:
        return 0, 0, f"在庫一覧のCSVではないようです（「{'・'.join(miss)}」の列がありません）。手順2の「在庫一覧」から落としてください"
    n = len(rows) - 1
    if n < min_rows:
        return n, 0, f"商品が{n}件しかありません（いつもは{min_rows}件以上）。条件を入れずに全商品で落としてください"
    ci = head.index(need[-1])
    pos = 0
    for r in rows[1:]:
        try:
            pos += float(r[ci] or 0) > 0
        except (ValueError, IndexError):
            pass
    return n, pos, ""


st.title("📦 在庫更新")
st.markdown(
    "ほとんどの仕入先は、仕組みが毎日自動で在庫を更新しています。**自動化済みの仕入先は作業不要**です"
    f"（どれが自動かは [Trelloの在庫更新カード]({TRELLO}) の「自動化済み（作業不要）」）。\n\n"
    "下は、相手先の画面からしか在庫を取り出せないため、**ファイルを落としてここに入れてもらう仕入先**です。"
    "入れたあとの在庫の判定とNEへの反映は、仕組みが自動でやります。")

codes = list(SOURCES)
pick = st.query_params.get("code")
if pick in SOURCES:
    codes = [pick] + [c for c in codes if c != pick]

for code in codes:
    src = SOURCES[code]
    name = _name(code)
    st.divider()
    st.subheader(f"{name}（{src['how']}）")
    st.caption(f"頻度：{src['freq']}。決まった日に入っていないと、倉庫とのグループのChatworkに知らせが届きます")

    try:
        fid = _folder(code)
        files = sorted(drive_master.list_files(fid, code), key=lambda f: f["modifiedTime"], reverse=True)
    except Exception as e:  # noqa: BLE001
        fid, files = None, []
        st.error(f"Googleドライブにつながりません（{type(e).__name__}）。時間をおいて開き直してください")
    if files:
        last = datetime.datetime.fromisoformat(files[0]["modifiedTime"].replace("Z", "+00:00")).astimezone(JST)
        days = (_today() - last.date()).days
        msg = f"前回入れた日：{last:%m/%d %H:%M}（{'今日' if days == 0 else f'{days}日前'}）"
        (st.success if days <= 3 else st.warning)(msg)
    else:
        st.info("まだ一度も入っていません")

    st.markdown("**手順**")
    st.markdown("\n".join(f"{i}. {s}" for i, s in enumerate(src["steps"], 1)))

    up = st.file_uploader("ファイルを入れる（CSV）", type=["csv"], key=f"up_{code}")
    if up is not None:
        raw = up.getvalue()
        n, pos, err = check_csv(raw, src["need"], src["min_rows"])
        if err:
            st.error(err)
        else:
            st.write(f"商品 {n:,}件（そのうちフリー在庫がある商品 {pos:,}件）。この内容で送ります。")
            if st.button("送る", type="primary", key=f"send_{code}", disabled=fid is None):
                try:
                    saved = drive_master.upload_versioned(raw, code, fid)
                    st.success(f"受け取りました（{saved}）。在庫の判定とNEへの反映は、仕組みが自動でやります。作業はここまでです")
                except Exception as e:  # noqa: BLE001
                    st.error(f"送れませんでした（{type(e).__name__}）。もう一度「送る」を押してください")
    if fid:
        st.caption(f"受け取ったファイルの置き場所：[Googleドライブのフォルダ](https://drive.google.com/drive/folders/{fid})")
