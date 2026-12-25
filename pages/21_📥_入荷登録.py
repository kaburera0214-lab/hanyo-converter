# -*- coding: utf-8 -*-
"""
入荷登録（倉庫にはじめて入荷する商品のロケーション・配送サイズ登録）

JANをスキャン → 商品マスタから商品コード・商品名を自動表示 → 資材ナンバー・
ロケーション・配送サイズをプルダウンで選ぶ → 「🚀 更新を実行」で自動更新。

ステップの番号と名前は lib/receiving/runner.py の STEP_* が正本（実行結果の表と同じ）:
  ① NEロケーション・項目1 … ロケーションコード（資材ナンバー-ロケーション）＋項目1（配送サイズ）
  ② NE売価 … サイズアップで利益NGのとき、目標利益率の価格に再設定
  ③ 楽天 配送方法セット … 便種（メール便⇔宅配便）が変わったときのセット切替
  ④ 楽天 販売価格 … ②と同じ再設定価格を反映
  ⑤ Yahoo 販売価格 … updateItems（sale_price空／member_price=2%引き）→ reservePublish
  ⑥ Yahoo 配送グループ … 現在値をgetItemで確認し、便種が違うものだけ
     uploadItemFile（項目指定）→ reservePublish。反映は非同期なので日次で確認する
  ⑦ もらっている注文の発送方法 … 出荷前の注文を、変更後のサイズで今注文が入ったら付く便に
     そろえる（決まりは lib/receiving/open_orders.py が正本。2026-12-25 ユーザー決定）

**どのモールの何をAPIで反映し、何が手動で残るかは lib/mall_routes.py が正本。**
画面の案内文はすべてそこから組み立てる（経路の説明をこのファイルに直接書かないこと。
経路が変わったときにコードだけ直って文言が古いまま残るのを防ぐため。
tests/test_mall_routes.py で検証している）。

画面上部の切り替えで、賞味期限のある商品の「🍜 賞味期限商品登録」「📅 賞味期限チェック（月次）」
も同じページで行う（2026-12-15〜。画面は lib/receiving/shelf_life_ui.py、決まりは shelf_life.py）。

判定ロジックは価格改定の「梱包サイズ変更」を流用（lib/receiving/plan.py → lib/pricing/pipeline.py）。
"""
import pandas as pd
import streamlit as st
import lib_freshness  # noqa: E402  lib/ が古いまま残っていたら読み直す（説明は lib_freshness.py）
lib_freshness.refresh()

st.set_page_config(page_title="入荷登録", page_icon="📥", layout="wide")

from lib.auth import require_role
require_role("receiving")  # 認証ゲート（AUTH_ENABLED=false なら素通り）

st.title("📥 入荷登録")
import datetime as _dt
import os as _os
_build = _dt.datetime.fromtimestamp(_os.path.getmtime(__file__)).strftime("%Y-%m-%d %H:%M")
from lib import mall_routes   # 反映経路の正本（案内文はここから作る）

# Streamlit Cloud は再デプロイで pages/ を読み直しても、すでに import 済みの lib/ を
# 載せ替えないことがある。2026-09-10 に実際に発生し、ページは新しいのに
# lib.mall_routes が古いままで AttributeError（原因が伏字になって現場に伝わらない）。
# 版ズレは「Rebootしてください」と読める形で止める。
def _lib_version_gap():
    return [_n for _n in ("YAHOO_GROUP_BINS_KEY", "YAHOO_GROUP_NO_DEFAULT",
                          "seed_yahoo_group_no")
            if not hasattr(mall_routes, _n)]


if _lib_version_gap():
    # 版ズレは Reboot しなくても直せる。Rebootは同じアプリを使っている他の人の
    # 作業も止めるので、まずここで lib/ を読み直す（それでも駄目なときだけ案内する）。
    import importlib
    import sys as _sys

    for _name in sorted((n for n in list(_sys.modules)
                         if n == "lib" or n.startswith("lib.")), key=len, reverse=True):
        try:
            importlib.reload(_sys.modules[_name])
        except Exception:  # noqa: BLE001
            pass
    from lib import mall_routes   # noqa: F811（読み直した実体に差し替える）

if _lib_version_gap():
    st.error("⚠️ アプリの更新が中途半端な状態です（画面は新しいのに内部モジュールが古いまま）。"
             "自動での読み直しでも直りませんでした。"
             "**右上の「Manage app」→「Reboot app」で再起動してください。**"
             f"　（読み込めない項目: {'、'.join(_lib_version_gap())}）")
    st.stop()

# ── 作業の切り替え（2026-12-15〜）──────────────────────────────
# 入荷登録の中に「新商品登録」（これまでの機能）と、賞味期限のある商品の
# 「賞味期限商品登録」「賞味期限チェック（月次）」を置く。賞味期限の2つは
# lib/receiving/shelf_life_ui.py（決まりの正本は lib/receiving/shelf_life.py）。
from lib.receiving import shelf_life_ui as _sl_ui

MODE_NEW = "🆕 新商品登録"
_mode = st.radio("作業", [MODE_NEW, _sl_ui.MODE_ARRIVAL, _sl_ui.MODE_CHECK],
                 horizontal=True, key="recv_mode", label_visibility="collapsed")
if _mode != MODE_NEW:
    from lib import master_store as _ms
    with st.spinner("商品マスタの最新版を確認中…"):
        _ne_df, _ne_meta = _ms.load_master()
    if _ne_df is None:
        st.error("NE商品マスタを読み込めませんでした。新商品登録の画面の「📚 NE商品マスタ」を"
                 "確認してください。（" + str(_ne_meta) + "）")
        st.stop()
    if _mode == _sl_ui.MODE_ARRIVAL:
        _sl_ui.render_arrival(_ms.folder_id(), _ne_df, _ms.jan_dict(_ne_df))
    else:
        _sl_ui.render_check(_ms.folder_id(), _ne_df)
    st.stop()

st.caption("JANをスキャン → 資材・ロケーション・配送サイズを選んで「🚀 更新を実行」。"
           + mall_routes.summary_line()
           + f"　（app更新: {_build}）")

from lib import master_store, pending_retry_ui
from lib.ne_api import client as ne_client
from lib.pricing import calc, export as ex, masters, rakuten_price
from lib.receiving import master as recv_master, open_orders, plan as rp, runner, yahoo_queue as yq
from lib.yahoo_api import client as yahoo_client

product_folder = master_store.folder_id()
params = dict(calc.DEFAULT_PARAMS)  # 計算パラメータは既定値固定（現場では変更しない）

# 楽天RMSライセンスキーの管理台帳（スプレッドシート）へのリンクは置かない（2026-11-04）。
# このリポジトリは公開で、台帳は「リンクを知っている全員が編集可」だったため、誰でもキーを読めた。
# 台帳は共有を制限した。キーの更新は管理者のPCの業務デスク（RMSキー）で行う。

FORM_ROWS = 10  # 入力フォームの初期行数（行の追加も可能）
_FORM_COLUMNS = ["JANコード", "商品コード", "商品名", "現サイズ", "現ロケーション",
                 "資材ナンバー", "ロケーション", "配送サイズ"]


def _plan_table_html(rows):
    """チェック結果の要点を、横スクロール無し・セル内折り返しのHTML表にする。
    st.dataframe は列が多いと横スクロールになり現場が見落とすため、要点だけを固定幅で表示。
    価格・利益率などの全項目は別途「明細」expanderに残す。"""
    import html as _h
    cols = [("区分", "区分", "9%"), ("商品コード", "商品CD", "12%"),
            ("商品名", "商品名", "26%"), ("ロケーションコード", "ロケコード", "15%"),
            ("新項目1", "新サイズ", "8%"), ("配送設定", "配送設定", "14%"),
            ("利益チェック", "利益", "7%"), ("新販売価格", "新価格", "9%")]
    div_bg = {"サイズアップ": "rgba(255,150,0,.20)", "サイズダウン": "rgba(0,120,255,.16)",
              "変更なし": "rgba(128,128,128,.12)", "初回登録": "rgba(0,180,80,.20)",
              "同等": "rgba(128,128,128,.12)"}
    thead = "".join(
        f'<th style="width:{w};text-align:left;padding:6px 8px;'
        f'border-bottom:2px solid rgba(128,128,128,.45);">{_h.escape(lbl)}</th>'
        for _key, lbl, w in cols)
    trs = []
    for r in rows:
        tds = []
        for key, _lbl, _w in cols:
            v = r.get(key)
            v = "" if v is None else str(v)
            style = ("padding:6px 8px;border-bottom:1px solid rgba(128,128,128,.25);"
                     "word-break:break-word;vertical-align:top;")
            if key == "区分" and v in div_bg:
                style += f"background:{div_bg[v]};font-weight:600;"
            if key == "配送設定" and v.startswith("要修正"):
                style += "background:rgba(255,70,70,.20);font-weight:600;"
            if key == "利益チェック" and v == "×":
                style += "color:#e03131;font-weight:700;"
            tds.append(f'<td style="{style}">{_h.escape(v)}</td>')
        trs.append("<tr>" + "".join(tds) + "</tr>")
    return ('<div style="width:100%;overflow-x:hidden;">'
            '<table style="width:100%;table-layout:fixed;border-collapse:collapse;'
            'font-size:0.86rem;">'
            f'<thead><tr>{thead}</tr></thead><tbody>{"".join(trs)}</tbody></table></div>')


# ══ 管理者向け設定（現場スタッフは触らない） ══════════════════

if "pricing_settings" not in st.session_state:
    st.session_state["pricing_settings"] = masters.load_settings(product_folder)
_settings = st.session_state["pricing_settings"]


# 配送グループNoは現場に手入力させない（打ち間違いがそのまま送料設定になる）。
# 未設定のときだけ確定値を入れてDriveへ保存する。st.rerun()は呼ばない
# （保存に失敗し続けたときに再実行ループへ入らないようにするため）。
_seeded = mall_routes.seed_yahoo_group_no(_settings)
if _seeded:
    try:
        masters.save_settings(_settings, product_folder)
    except Exception as _e:  # noqa: BLE001
        st.warning(f"配送グループNoの初期設定をDriveに保存できませんでした（この画面では有効）: {_e}")


def _yahoo_group_no():
    """便種 → Yahooの配送グループNo（Driveの設定値）。未設定は空文字のまま返す。

    空文字を推測値で埋めないこと。間違ったNoでアップすると、エラーにならずに
    送料設定だけが静かに変わる（初期値の投入は上の seed_yahoo_group_no だけが行う）。
    """
    return {"宅配便": str(_settings.get("yahoo_group_takuhai", "")).strip(),
            "メール便": str(_settings.get("yahoo_group_mail", "")).strip()}

with st.expander("🔐 NE API接続（管理者用）", expanded=False):
    from lib.ne_api import usage as ne_usage
    ne_usage.render(compact=True)   # 課金監視（無料枠1000回/月。超過時はChatworkに自動通知）
    st.caption("**再認可の手順**: 「🔑 NEにログインして認可する」→ NEでログイン・許可 → この画面に"
               "戻れば完了（トークンはDriveに保存され毎回自動更新）。"
               "**頻度**: 通常は不要。更新結果に『認証切れ・要再認可』が出たときだけ実施。")
    st.caption("NEのトークンは **アクセス1日・リフレッシュ3日** で切れる仕様のため、"
               "毎日の延命バッチ（GitHub Actions `ne-keepalive-daily`）が軽いAPIを1回呼んで"
               "期限を更新し続けています。これが3日以上動かないと失効し、再認可が必要になります。")
    if not ne_client.is_configured():
        st.error("Secrets に NE_CLIENT_ID / NE_CLIENT_SECRET が未設定です。"
                 "設定するまでNEの自動更新は実行できません。")
    else:
        _h = ne_client.health()
        _rest = _h["remaining_hours"]
        _rest_txt = f"あと約{_rest:.0f}時間" if _rest is not None else "残り不明"
        if _h["state"] == "none":
            st.warning("未認可です。下のボタンからNEにログインして認可してください。")
        elif _h["state"] == "dead":
            st.error(f"⛔ トークンが失効しています（最終更新: {_h['saved_at']}）。"
                     "下のボタンから再認可してください。")
        elif _h["state"] == "warn":
            st.warning(f"🟡 期限が近づいています（{_rest_txt}／最終更新: {_h['saved_at']}）。"
                       "延命バッチが止まっている可能性があります（GitHub Actionsを確認）。")
        else:
            st.success(f"認可済み（最終更新: {_h['saved_at']}・{_rest_txt}）。"
                       "毎日の延命バッチとAPI呼び出しで自動更新されるため、通常は再認可不要です。")

        # 延命バッチが生きているか（Driveの実行記録）。ここが古ければ自動更新が止まっている。
        try:
            from lib.ne_api import keepalive as ne_keepalive
            _ks = ne_keepalive.load_state()
            if _ks.get("last_ok"):
                st.caption(f"🔄 延命バッチ 最終成功: {_ks['last_ok']}"
                           + (f"／直近の失敗: {_ks.get('last_error', '')}"
                              if _ks.get("last_result") not in ("ok", None) else ""))
            else:
                st.caption("🔄 延命バッチの実行記録がまだありません"
                           "（GitHub Actions `ne-keepalive-daily` を手動実行すると記録されます）。")
        except Exception:  # noqa: BLE001
            pass
        try:
            st.link_button("🔑 NEにログインして認可する", ne_client.auth_url(),
                           use_container_width=True)
        except ne_client.NENotConfigured:
            st.caption("Secrets に NE_REDIRECT_URI が未設定のため、下の手貼り付け方式を使ってください。")

        st.caption("**フォールバック（手貼り付け）**: 上のボタンで戻れないとき、コールバック画面の uid / state を"
                   "貼り付けてトークンを取得します（uidは短命なのですぐに実行してください）。")
        f1, f2, f3 = st.columns([2, 2, 1])
        _uid = f1.text_input("uid", key="recv_ne_uid")
        _state = f2.text_input("state", key="recv_ne_state")
        if f3.button("トークン取得", key="recv_ne_exchange",
                     disabled=not (_uid.strip() and _state.strip())):
            try:
                ne_client.exchange(_uid.strip(), _state.strip())
                st.success("認可が完了しました（トークンをDriveに保存）。")
                st.rerun()
            except Exception as e:  # noqa: BLE001
                st.error(f"トークン取得に失敗しました: {e}")

# 業務デスクの「再認可する」から来たとき（…/入荷登録?reauth=yahoo）は、パネルを探させず、
# ここにボタンを出す。押すとYahooのログイン画面へ行く。
_reauth_yahoo = st.query_params.get("reauth") == "yahoo"
if _reauth_yahoo and yahoo_client.is_configured():
    st.info("🔐 **Yahooの再認可**　" + yahoo_client.deadline_text(yahoo_client.token_status())
            + "。下のボタンを押し、**店舗オーナーのYahoo ID**でログインして「同意する」を押してください。")
    try:
        st.link_button("🔑 Yahooにログインして認可する", yahoo_client.authorize_url(),
                       type="primary", use_container_width=True)
    except yahoo_client.YahooNotConfigured:
        st.error("YAHOO_REDIRECT_URI が未設定のため、再認可のボタンを出せません。")

with st.expander("🔐 Yahoo API接続（管理者用）", expanded=_reauth_yahoo):
    if not yahoo_client.is_configured():
        st.info("Secrets に YAHOO_CLIENT_ID / YAHOO_CLIENT_SECRET / YAHOO_SELLER_ID / "
                "YAHOO_REDIRECT_URI を設定すると、Yahooの価格も自動更新（updateItems＋反映予約）"
                "できます。未設定・無効の場合、価格再設定を伴う更新は実行できません。")
    else:
        _yt = yahoo_client.token_status()
        _use_test = yahoo_client._secret("YAHOO_USE_TEST").lower() in ("true", "1", "yes")
        if _use_test:
            st.warning("現在【テスト環境】に接続する設定です（YAHOO_USE_TEST=true）。"
                       "本番反映するには YAHOO_USE_TEST を外してください。")
        if _yt:
            # 期限は lib/yahoo_api/client.py が正本（認可した日から28日・延長できない）。
            _ydays = yahoo_client.days_until_reauth(_yt)
            _ytext = yahoo_client.deadline_text(_yt)
            if _ydays is None or _ydays < 0:
                st.error(f"⚠️ {_ytext}。下のボタンから再認可してください。")
            elif _ydays <= 7:
                st.warning(f"認可済みですが、{_ytext}。期限までに下のボタンから再認可してください。")
            else:
                st.success(f"認可済み。{_ytext}")
        else:
            st.warning("未認可です。店舗オーナーのYahoo IDでログインして認可してください。")
        try:
            st.link_button("🔑 Yahooにログインして認可する", yahoo_client.authorize_url(),
                           use_container_width=True)
        except yahoo_client.YahooNotConfigured:
            st.caption("YAHOO_REDIRECT_URI が未設定です。")
        st.caption(f"Yahooの認可は、認可した日から{yahoo_client.REFRESH_LIFETIME_DAYS}日で必ず切れます"
                   "（Yahoo側の決まりで、延長はできません）。期限の7日前から犬飼にChatworkで"
                   "再認可の依頼が届きます。期限の前でも、ボタンを押せばその日から数え直しになります。")

with st.expander("🔐 楽天RMS接続（管理者用・ライセンスキーの更新手順）", expanded=False):
    if rakuten_price.is_configured():
        st.success("設定済み（Secrets: RMS_SERVICE_SECRET / ライセンスキー）。")
    else:
        st.error("未設定です（Secrets: RMS_SERVICE_SECRET / RMS_LICENSE_KEY）。")
    # どこからキーを読んでいるか。共通の置き場から読めていなければ、古いキーで動いている可能性がある
    _ks = rakuten_price.rms_api.key_source()
    (st.caption if _ks.get("source") == "shared" else st.warning)(f"ライセンスキー: {_ks.get('detail')}")
    st.caption("楽天RMSは**ライセンスキー方式**（NE/YahooのようなOAuth再認可ではありません）で、"
               "キーは約3か月で切れます。`HTTP 401`（期限切れ）が出たら、以下の手順で更新してください。")
    st.markdown(
        "**更新手順（RMS 401が出たとき・2026-11-04〜）**\n"
        "1. RMS「店舗設定 → 6 WEB APIサービス → 2-1 アプリ一覧」の「店舗様」の**詳細**でキーを表示してコピーする。\n"
        "2. 管理者のPCの業務デスク「RMSキー」画面（http://127.0.0.1:8770/rms-key）に貼る。"
        "楽天で通ることを確かめてから共通の置き場に保存され、この画面と商品ページ自動更新は"
        "**10分以内に自動で新しいキーを読みます**（Secrets の差し替え・Reboot は不要）。\n"
        "3. 実行結果の「🔁 失敗した処理だけ再実行」を押す。\n\n"
        "期限の14日前と、RMSで新しいキーが発行されたときは、業務デスクにタスクが出ます。"
        "`RMS_SERVICE_SECRET` は通常変わりません。")

_dv_route = mall_routes.get("Yahoo", "delivery_group")
_yd = yq.load_delivery(product_folder)

# 配送グループは⑥で自動更新し、反映まで確認する。つまり**通常は控えが空**で、
# この画面に出すものが無い。空のときは何も表示しない（操作の要らないUIを
# 常に置いておくと、本当に見るべきときに気づけなくなる）。
#
# 残っているのは「自動では直せなかったもの」だけ（Yahoo未登録は対象外として自動で外れる）。
# それは黙って隠さず、件数を出して人が判断できるようにする。
if len(_yd):
    with st.expander(f"🟡 Yahoo配送グループ 反映できていないもの（{len(_yd)}件）",
                     expanded=False):
        st.caption("**ここに出ているのは、自動では反映できなかったものだけです。**"
                   + _dv_route.sentence()
                   + "　通常は送信も反映確認も自動で終わり、この欄自体が出ません。"
                     "Yahooに登録が無い商品は対象外として自動で外れます（登録があれば更新します）。"
                     "残る主な理由は、プロダクトカテゴリを決められないなどで、"
                     "**人が直さないと解消しません**。"
                     "下のCSVとボタンは手動リカバリー用です。")
        st.caption(mall_routes.checked_note("Yahoo", "delivery_group"))

        # 配送グループNo（店舗設定）。Noが分からないままCSVを作らせない。
        _ygn = _yahoo_group_no()
        y1, y2, y3 = st.columns([1, 1, 1])
        _yg_tak = y1.text_input("宅配便の配送グループNo", value=_ygn["宅配便"], key="recv_ygrp_tak")
        _yg_mail = y2.text_input("メール便の配送グループNo", value=_ygn["メール便"], key="recv_ygrp_mail")
        if y3.button("💾 Noを保存", key="recv_ygrp_save",
                     disabled=not (_yg_tak.strip() and _yg_mail.strip())):
            _settings["yahoo_group_takuhai"] = _yg_tak.strip()
            _settings["yahoo_group_mail"] = _yg_mail.strip()
            try:
                masters.save_settings(_settings, product_folder)
                st.success("保存しました。")
                st.rerun()
            except Exception as e:  # noqa: BLE001
                st.warning(f"Drive保存に失敗（この画面では有効）: {e}")
        st.caption("**通常は触らなくて構いません**（2026-09-09に確定した値を自動で入れてあります）。"
                   "NoはストアクリエイターPro「ストア構築 → カート設定 → 配送グループ設定」の"
                   "**No列（1〜20の数字）**で、CSVにはこのNoを書きます"
                   "（`NT`・`メール便`などの名前を書くとアップロードが弾かれます）。"
                   "店舗側で配送グループを組み替えたときだけ、ここを直してください。")

        st.markdown(f"**配送グループの反映待ち: {len(_yd)}件**")
        if len(_yd):
            # 手動が残る経路は「忘れたら永久に反映されない」。滞留は画面でも赤く出す
            # （同じ判定を batch/yahoo_queue_watch.py が毎日回して稼働監視へ上げている）。
            _age = yq.oldest_age_days(_yd)
            if _age is not None and _age >= yq.STALE_DAYS:
                st.error(f"⚠️ 最も古い1件が **{_age}日前** から未反映です。"
                         "その間、NEと楽天だけ便種が変わってYahooの送料設定は旧のままです。"
                         "アップロードが弾かれている可能性があります"
                         "（下の🔍で現在値と理由を確認してください）。")
            st.dataframe(_yd, use_container_width=True, hide_index=True, height=180)

            _missing = yq.missing_group_bins(_yd, _ygn)
            if _missing:
                st.error("🛑 " + "・".join(_missing) + "の配送グループNoが未設定のため、"
                         "アップ用CSVを作れません。上の欄にNoを入れて保存してください。")
            else:
                st.download_button("⬇️ 手動リカバリー用CSV（code, postage-set）",
                                   yq.delivery_upload_csv(_yd, _ygn),
                                   "yahoo_delivery.csv", "text/csv",
                                   key="yq_dl_dv", use_container_width=True)

            # アップした結果を人の記憶ではなくAPIで確かめる。
            # 「アップしたつもり」で空にすると、そのまま静かに未反映になる。
            # Noが未設定でも押せる（現在値を読むこと自体が、店舗のNoを知る手段になる）。
            if st.button("🔍 Yahooの現在値を確認（getItem・更新はしません）", key="yq_dv_verify",
                         disabled=not yahoo_client.api_enabled()):
                from lib.yahoo_api import items as yahoo_items
                with st.spinner("Yahooの商品データを参照中…"):
                    try:
                        _now_map = yahoo_items.get_item_status(list(_yd["code"]))
                    except Exception as e:  # noqa: BLE001
                        _now_map = None
                        st.error(f"参照に失敗しました: {e}")
                if _now_map is not None:
                    # get_item_status は {code: {"state","postage_set","product_category","message"}}。
                    # 「読めた」「Yahooに商品が無い」「読めなかった」を混ぜないための形。
                    _rows = []
                    for _, _r in _yd.iterrows():
                        _bin = yq.bin_of(_r[yq.DELIVERY_VALUE_COLUMN])
                        _want = _ygn.get(_bin, "")
                        _info = _now_map.get(str(_r["code"])) or {
                            "state": yahoo_items.STATE_ERROR, "postage_set": None,
                            "message": "現在値を取得していません"}
                        _state, _cur = _info["state"], _info.get("postage_set")
                        if _state == yahoo_items.STATE_NOT_FOUND:
                            _judge, _shown = "Yahoo未登録", "（商品が存在しません）"
                        elif _state != yahoo_items.STATE_OK:
                            _judge, _shown = "参照できず", "（参照できず）"
                        elif not _want:
                            _judge, _shown = "Noが未設定", (_cur or "（未設定）")
                        else:
                            _judge = "反映済み" if str(_cur).strip() == _want else "未反映"
                            _shown = _cur or "（未設定）"
                        # カテゴリはアップロードが弾かれる主因（U-001-0363）なので一緒に出す。
                        # 「空」と「値はあるが無効なID」は原因も対処も違い、値を見ないと分からない。
                        _cat = _info.get("product_category")
                        _rows.append({
                            "code": _r["code"],
                            "便種": _bin,
                            "あるべきNo": _want or "（未設定）",
                            "Yahooの現在値": _shown,
                            "判定": _judge,
                            "プロダクトカテゴリ": ("（読めず）" if _cat is None
                                                  else (_cat or "（未設定）")),
                            "メッセージ": _info.get("message", ""),
                        })
                    st.session_state["yq_dv_verify_rows"] = _rows
            _vrows = st.session_state.get("yq_dv_verify_rows")
            if _vrows:
                st.dataframe(pd.DataFrame(_vrows), use_container_width=True, hide_index=True)
                _vmsg = [r for r in _vrows if r.get("メッセージ")]
                if _vmsg:
                    with st.expander("参照できなかった理由（全文）", expanded=False):
                        for _r in _vmsg:
                            st.markdown(f"**{_r['code']}**")
                            st.code(str(_r["メッセージ"]))
                _left = [r for r in _vrows if r["判定"] != "反映済み"]
                if _left:
                    st.warning(f"⚠️ {len(_left)}件がまだ反映されていません"
                               "（参照できず・Noが未設定の行は「反映済み」とみなしません）。"
                               "**「Yahooの現在値」列が、この店舗で実際に使われている配送グループNoです**"
                               "（Noが分からないときはここから調べられます）。")
                else:
                    st.success("✅ 全件、Yahoo側が期待どおりの配送グループNoになっています。")

            # 反映されなかったぶんの再送。⑥と同じ判定・同じAPIを通すので、
            # 「すでに同じ便種（＝触ってはいけない）」はここでも自動的に対象外になり、
            # 控えからも外れる（旧仕様で積まれた行の片付けも兼ねる）。
            # Yahoo自身の行単位の判定を読む。送らずに原因だけ確かめられるようにする。
            if st.button("🧾 Yahooのアップロード判定を見る（データチェック履歴）",
                         key="yq_dv_check", disabled=not yahoo_client.api_enabled()):
                from lib.yahoo_api import upload_check as _uc
                with st.spinner("Yahooのデータチェック履歴を参照中…"):
                    try:
                        _checks = _uc.recent_item_checks(results=5)
                        _reasons, _cid = _uc.describe_latest_errors(codes=list(_yd["code"]))
                        _allr, _ = _uc.describe_latest_errors()
                    except Exception as e:  # noqa: BLE001
                        _checks, _reasons, _allr, _cid = None, [], [], ""
                        st.error(f"参照に失敗しました: {e}")
                st.session_state["yq_dv_check_rows"] = {
                    "checks": _checks, "reasons": _reasons, "all": _allr, "check_id": _cid}
            _chk = st.session_state.get("yq_dv_check_rows")
            if _chk:
                if _chk["checks"]:
                    st.markdown("**直近の商品アップロード（新しい順）**")
                    st.dataframe(pd.DataFrame(_chk["checks"]),
                                 use_container_width=True, hide_index=True)
                _lines = _chk["reasons"] or _chk["all"]
                if _lines:
                    st.markdown(f"**Yahooが出したエラー**（check_id={_chk['check_id'] or '不明'}）")
                    st.code("\n".join(_lines))
                else:
                    st.info("直近のアップロードにエラーは出ていません。")

            _force_cat = st.checkbox(
                "プロダクトカテゴリを推定し直して送る（既存値を無視）", key="yq_dv_forcecat",
                help="Yahooの画面で「プロダクトカテゴリが存在しません」と出るのに、"
                     "現在値には数字が入っている場合に使います。廃止されたカテゴリIDが"
                     "残っていると、値があるので自動補完が働きません。")
            if st.button("▶️ 未反映を今すぐ送信（項目指定アップロード）", key="yq_dv_resend",
                         type="primary", disabled=not yahoo_client.api_enabled()):
                _rows = [{"code": str(r["code"]).strip(),
                          "便種": yq.bin_of(r[yq.DELIVERY_VALUE_COLUMN])}
                         for _, r in _yd.iterrows()]
                with st.spinner("Yahooへ送信中…"):
                    _rs, _ = runner.execute({"yahoo_delivery": {
                        "rows": _rows, "group_no": _ygn,
                        "group_bins": _settings.get(mall_routes.YAHOO_GROUP_BINS_KEY) or {},
                        "folder": product_folder, "force_category": _force_cat}})
                # 画面に出しっぱなしにすると、次に別のボタンを押した再実行で消える。
                # 送信という「やり直しの効かない操作」の結果は必ず残す。
                st.session_state["yq_dv_send_rows"] = _rs or [
                    {"ステップ": runner.STEP_YAHOO_DELIVERY, "対象": "-", "状態": "スキップ",
                     "メッセージ": "送信対象がありませんでした（すべて対象外か、控えが空です）"}]
                st.session_state.pop("yq_dv_verify_rows", None)   # 送信前の確認結果は古くなる
                st.rerun()

            _srows = st.session_state.get("yq_dv_send_rows")
            if _srows:
                st.markdown("**送信結果**")
                st.dataframe(pd.DataFrame(_srows), use_container_width=True, hide_index=True)
                # 表はメッセージが切れる。原因の特定にはYahooの応答本文が要るので全文を出す。
                _sfail = [r for r in _srows if r.get("状態") == "失敗"]
                if _sfail:
                    with st.expander("❌ 失敗の詳細（メッセージ全文）", expanded=True):
                        for _r in _sfail:
                            st.markdown(f"**{_r.get('対象')}**")
                            st.code(str(_r.get("メッセージ", "")))
                st.caption("反映は非同期です。実際に反映されたかは毎朝の点検（または上の🔍）で"
                           "確認し、確認できた分がこの一覧から消えます。")

            # 直しようがないもの（Yahoo未登録など）を1件だけ外せるようにする。
            # 「全部消す」しか無いと、まだ直せるものまで一緒に消えてしまう。
            _drop = st.multiselect("この商品を控えから外す（対応しないと決めたもの）",
                                   options=list(_yd["code"]), key="yq_dv_drop")
            if _drop and st.button(f"🗑️ {len(_drop)}件を控えから外す", key="yq_dv_drop_go"):
                n = yq.resolve_delivery(_drop, product_folder)
                st.session_state.pop("yq_dv_verify_rows", None)
                st.success(f"{n}件を控えから外しました（内容はDrive「Yahoo反映済み」に残ります）。")
                st.rerun()

            if st.checkbox("配送グループをYahooにアップ済みにする（控えを全部消す）",
                           key="yq_dv_confirm"):
                if st.button("✅ 配送キューを空にする", key="yq_dv_clear"):
                    n = yq.clear_delivery(product_folder)
                    st.session_state.pop("yq_dv_verify_rows", None)
                    st.success(f"{n}件をアーカイブしてキューを空にしました。")
                    st.rerun()

with st.expander("⚙️ 楽天 配送方法セット管理番号（便種変更の自動修正に必要）", expanded=False):
    st.caption("番号はRMS「店舗設定→配送方法セット」の一覧で確認できます。"
               "**頻度**: 最初に1回設定すればOK（配送方法セットの番号を変えたときだけ更新）。")
    s1, s2, s3 = st.columns([1, 1, 1])
    g_tak = s1.text_input("「宅配便のみ」の管理番号",
                          value=str(_settings.get("rakuten_group_takuhai", "")),
                          key="recv_grp_tak")
    g_mail = s2.text_input("「メール便」の管理番号",
                           value=str(_settings.get("rakuten_group_mail", "")),
                           key="recv_grp_mail")
    if s3.button("💾 番号を保存", key="recv_grp_save",
                 disabled=not (g_tak.strip() and g_mail.strip())):
        _settings["rakuten_group_takuhai"] = g_tak.strip()
        _settings["rakuten_group_mail"] = g_mail.strip()
        try:
            masters.save_settings(_settings, product_folder)
            st.success("保存しました（次回から自動入力されます）。")
        except Exception as e:  # noqa: BLE001
            st.warning(f"Drive保存に失敗（この画面では有効）: {e}")

with st.expander("📚 NE商品マスタ（全機能共通・実行時に最新を自動取得）", expanded=False):
    st.caption("汎用マスタ変換・価格改定と同じ商品マスタ（Driveの最新版）を使います。"
               "この画面で使う列は **商品コード・JANコード・商品名・原価・項目1・ロケーションコード**。"
               "手動アップは `master_…`、API自動取得は `master_auto_…` の名前で保存され、"
               "**日付・版が新しい方**が自動で使われます（列の順序・数は問いません）。")
    _f = master_store.latest_file()
    if _f:
        st.success(f"Driveの最新版: {_f['name']}（更新 {str(_f.get('modifiedTime', ''))[:10]}）")
    else:
        st.info("Driveに商品マスタ（master_*）がありません。下からアップロードしてください。")

    st.markdown("**🔄 NEマスタをAPIで取得（最低限カラム・手動アップの代替）**")
    st.caption("週次自動更新が間に合わないときに、今すぐ最新をNEから取得してDriveに保存します"
               "（`master_auto_…`）。全カラムが必要なときは従来どおりNEからDLしてアップしてください。")
    if st.button("🔄 今すぐNEマスタをAPIで取得", key="recv_master_sync",
                 disabled=not ne_client.is_configured()):
        from lib.ne_api import master_sync
        bar = st.progress(0.0, text="NEから取得中…")
        try:
            df_auto, jan_ok = master_sync.fetch_master(
                on_progress=lambda d, t: bar.progress(
                    min(d / max(t, 1), 1.0), text=f"NEから取得中… {d:,}/{t:,}件"))
            bar.empty()
            _name = master_sync.save_master_auto(df_auto, product_folder)
            ne_usage.flush()   # 取得ぶんのAPI回数を即座にカウンタへ反映
            st.success(f"取得しました: **{_name}**（{len(df_auto):,}件）。次回実行から使われます。")
            st.dataframe(df_auto.head(5), use_container_width=True, hide_index=True)
            if not jan_ok:
                st.warning("JANコード列が空でした。フィールド名（goods_jan_code）を確認します。")
            st.session_state.pop("_master_store", None)   # 次回load_masterで読み直す
            master_store.invalidate_latest()              # 最新版チェックTTLも破棄
        except Exception as e:  # noqa: BLE001
            bar.empty()
            st.error(f"NEマスタの取得に失敗しました: {e}")

    st.divider()
    if master_store.upload_widget("recv_master_up"):
        st.rerun()


# ══ マスタ読み込み・プルダウン選択肢 ══════════════════════════

with st.spinner("商品マスタの最新版を確認中…"):
    ne_df, master_meta = master_store.load_master()
if ne_df is None:
    st.error(master_meta)
    st.stop()
st.caption(f"使用マスタ: {master_meta}")

_missing = [c for c in ("JANコード", "商品名", "原価", "項目1") if c not in ne_df.columns]
if _missing:
    st.warning(f"マスタに次の列がありません: {'／'.join(_missing)}。"
               "NEから**全カラム**でDLしてアップし直してください。")

jan_map, code_info = master_store.memo("pricing_lookup",
                                       lambda: masters.build_lookup(ne_df))

# 商品コード → 現在のロケーションコード（「現ロケ」表示用。プルダウンの選択肢には使わない）
if "ロケーションコード" in ne_df.columns:
    def _build_loc_map():
        codes = ne_df["商品コード"].map(masters.norm_key).tolist()
        locs = ne_df["ロケーションコード"].astype(str).tolist()
        return {c.lower(): ("" if l.strip() in ("", "nan") else l.strip())
                for c, l in zip(codes, locs) if c and c != "nan"}
    loc_map = master_store.memo("recv_loc_map", _build_loc_map)
else:
    loc_map = {}

# ── 資材ナンバー・ロケーションのプルダウン選択肢＝入荷登録マスタ（Drive・画面で編集） ──
# 誤登録が混ざるNEの既存値ではなく、この画面で管理する専用マスタを正本にする。
# session_state["recv_master"] は **Driveに入っている＝保存済みの内容**。編集中の内容は
# "recv_master_edit" に分けて持つ。ここを毎回の再描画で編集後の値に上書きしてしまうと、
# 「保存済み」と「編集後」が同じ内容になり💾保存ボタンが押せないまま（disabled）になる。
# ＝画面上は反映されるのにDriveに書かれず、別タブ（新セッション）で消える。
if "recv_master" not in st.session_state:
    load_err = ""
    try:
        rm = recv_master.load(product_folder)
    except Exception as e:  # noqa: BLE001
        rm, load_err = {"materials": [], "locations": []}, str(e)
    seeded = False
    if not rm["materials"]:
        rm["materials"] = list(recv_master.DEFAULT_MATERIALS)      # 初期19種
        seeded = True
    if not rm["locations"]:
        rm["locations"] = recv_master.load_bundled_locations()     # 同梱のロケ一覧
        seeded = True
    st.session_state["recv_master"] = rm
    # 「未登録だから空」と「読めなくて空」は別物。読めなかったときは作業できるよう初期値を
    # 表示するが、保存は止める（初期値でDriveの正本を上書きしてしまうのを防ぐ）。
    st.session_state["recv_master_error"] = load_err
    st.session_state["recv_master_seeded"] = seeded and not load_err
    st.session_state["recv_master_nonce"] = 0

recv_m = st.session_state["recv_master"]                   # 保存済み（＝比較の基準）
_recv_m_err = st.session_state.get("recv_master_error", "")
_recv_m_nonce = st.session_state.get("recv_master_nonce", 0)
_recv_m_edit = st.session_state.get("recv_master_edit", recv_m)
material_opts = _recv_m_edit["materials"]
loc_rows = _recv_m_edit["locations"]
_recv_m_flash = st.session_state.pop("recv_master_saved_msg", "")
# 保存直後・読み込み失敗・未保存の変更があるときは開いた状態で出す
# （閉じたままだと「保存できた／できていない」が現場に見えない）
_recv_m_open = bool(_recv_m_flash or _recv_m_err
                    or _recv_m_edit["materials"] != recv_m["materials"]
                    or _recv_m_edit["locations"] != recv_m["locations"])

with st.expander("🗂 資材ナンバー・ロケーションマスタ（プルダウンの選択肢をここで管理）",
                 expanded=_recv_m_open):
    st.caption("入荷登録のプルダウンは、このマスタの内容で決まります。"
               "ロケーションは**3階層**（第一階層＝エリア／第二階層＝棚・列／第三階層＝段）で、"
               "作業者は上から順に選びます。**NEに登録されるのは最下層の値**"
               "（例: トイプー／TA／TA10B → `TA10B`、梱包室／CB1／空 → `CB1`）。"
               "行の追加＝最下段の空行に入力、削除＝左端のチェック→右上のゴミ箱。"
               "**編集したら「💾 保存」を押してください**（保存前でもこの画面のプルダウンには反映されます）。"
               "**頻度**: 新しい棚・資材が増えたときだけ。"
               "※ロケ不要棚「FAST」（受発注品）は第一階層に自動で常時表示されます（ここに登録不要）。")
    if _recv_m_err:
        st.error("Driveのマスタを読めませんでした。いま表示しているのは初期値です"
                 "（このまま保存すると正本を上書きしてしまうため、保存を止めています）。"
                 f"ページを再読み込みしてください。エラー: {_recv_m_err}")
    elif st.session_state.get("recv_master_seeded"):
        st.info("初期値をセットしました（資材ナンバー19種・ロケーション一覧）。"
                "内容を確認して「💾 保存」でDriveに確定してください。")
    if _recv_m_flash:
        st.success(_recv_m_flash)
    mcol, lcol = st.columns([1, 3])
    # 表に渡すのは常に「保存済みの内容」。編集後の値を渡すと data_editor の編集差分
    # （追加行・削除行のindex）が二重適用・ずれを起こす。
    mat_edit = mcol.data_editor(
        pd.DataFrame({"資材ナンバー": recv_m["materials"]}),
        key=f"recv_mat_editor_{_recv_m_nonce}",
        num_rows="dynamic", hide_index=True, use_container_width=True,
        column_config={"資材ナンバー": st.column_config.TextColumn("資材ナンバー", required=True)})
    loc_edit = lcol.data_editor(
        recv_master.locations_to_df(recv_m["locations"]),
        key=f"recv_loc_editor_{_recv_m_nonce}",
        num_rows="dynamic", hide_index=True, use_container_width=True, height=320,
        column_config={
            "第一階層": st.column_config.TextColumn("第一階層（エリア）", required=True),
            "第二階層": st.column_config.TextColumn("第二階層（棚・列）", required=True),
            "第三階層": st.column_config.TextColumn("第三階層（段・空欄可）"),
        })
    _new_mats = recv_master._norm_list(mat_edit["資材ナンバー"].tolist())
    _new_locs = recv_master.norm_locations(
        loc_edit[recv_master.LOC_COLUMNS].itertuples(index=False, name=None))
    # 編集内容は保存前でも即プルダウンに反映（保存済みの正本とは別のキーに持つ）
    st.session_state["recv_master_edit"] = {"materials": _new_mats, "locations": _new_locs}
    material_opts, loc_rows = _new_mats, _new_locs
    _dirty = (_new_mats != recv_m["materials"] or _new_locs != recv_m["locations"]
              or st.session_state.get("recv_master_seeded"))
    if _dirty and not _recv_m_err:
        st.warning("未保存の変更があります。「💾 保存（Driveに確定）」を押すまで、"
                   "この画面を閉じると元に戻ります。")
    if st.button("💾 保存（Driveに確定）", key="recv_master_save", type="primary",
                 disabled=bool(_recv_m_err) or not _dirty):
        try:
            saved = recv_master.save(_new_mats, _new_locs, product_folder)
            st.session_state["recv_master"] = saved            # 保存済み＝新しい基準
            st.session_state.pop("recv_master_edit", None)
            st.session_state["recv_master_seeded"] = False
            # エディタの編集差分（追加行・削除行）を捨てて表を作り直す
            st.session_state["recv_master_nonce"] = _recv_m_nonce + 1
            st.session_state["recv_master_saved_msg"] = (
                f"保存しました（資材ナンバー {len(saved['materials'])}種・"
                f"ロケーション {len(saved['locations'])}件）。")
            st.rerun()
        except Exception as e:  # noqa: BLE001
            st.error(f"Driveへの保存に失敗しました: {e}")

# ロケ不要棚 FAST（単層）はドロップダウンにだけ常時注入する（編集マスタには入れない）。
loc_rows = recv_master.with_fast(loc_rows)
loc_tree = recv_master.hierarchy(loc_rows)                 # {第一階層: {第二階層: [第三階層…]}}
loc_flat = recv_master.flat_options(loc_rows)              # [(表示ラベル, コード)]
location_opts = [code for _label, code in loc_flat]        # 最下層コードの一覧
_label_of_code = {code: label for label, code in loc_flat}

if not material_opts or not location_opts:
    st.warning("資材ナンバーまたはロケーションのマスタが空です。"
               "上の🗂マスタで登録・保存してください（プルダウンが選べません）。")

# 配送サイズ（項目1）のプルダウン選択肢＝入荷登録で実際に使う7種（2026-07-22ユーザー確定）。
# 送料・資材（サイズ変更時の利益計算用）は従来どおり送料・資材マスタから引く。
RECEIVING_SIZE_OPTS = ["nekop", "60", "80", "100", "120", "140", "160"]
if "recv_cost_df" not in st.session_state:
    cost_df = None
    try:
        cost_df = masters.load_cost_master_drive(product_folder)
    except Exception as e:  # noqa: BLE001
        st.caption(f"（Driveの送料マスタ読込をスキップ: {e}）")
    if cost_df is None:
        cost_df = masters.load_cost_master_bundled()
    st.session_state["recv_cost_df"] = cost_df
cost_df = st.session_state["recv_cost_df"]
cost_table = masters.cost_lookup(cost_df)
size_opts = RECEIVING_SIZE_OPTS

# 楽天SKU対応表（価格改定と共通・📡取得時に自動構築してDrive保存）
if "pricing_sku_table" not in st.session_state:
    table = {}
    try:
        sku_df = masters.load_sku_master_drive(product_folder)
        if sku_df is not None:
            table = masters.sku_lookup(sku_df)
    except Exception:  # noqa: BLE001
        pass
    st.session_state["pricing_sku_table"] = table
sku_table = st.session_state["pricing_sku_table"]


def _save_sku_table():
    try:
        masters.save_sku_master_drive(
            masters.sku_table_to_df(st.session_state["pricing_sku_table"]), product_folder)
    except Exception:  # noqa: BLE001
        pass


# ══ 入力フォーム（JANスキャン → 自動補完 → プルダウン選択） ═══

def _cell(value):
    """セル値を文字列に正規化（NaN/None → 空文字）。"""
    s = masters.norm_key(value)
    return "" if s in ("nan", "None") else s


def _resolve_code(jan):
    """JAN（または商品コード）→ 商品コード。見つからなければ空文字。"""
    if not jan:
        return ""
    code = jan_map.get(jan, "")
    if not code and jan.lower() in code_info:
        code = code_info[jan.lower()]["商品コード"]   # JAN欄に商品コードを入れても通す
    return code


_hist = st.session_state.get("recv_history") or []
with st.expander(f"🧾 実行履歴（このセッション {len(_hist)}件）— どこまで実行したかの確認用",
                 expanded=False):
    if _hist:
        st.caption("このセッションで「更新を実行」した記録です（新しい順）。"
                   "全期間の証跡はDrive「価格改定履歴」に残ります。")
        st.dataframe(pd.DataFrame(_hist), use_container_width=True, hide_index=True)
    else:
        st.caption("まだ実行はありません。「更新を実行」するとここに記録されます。")

# 以前の実行で反映できなかった分（どの画面・どの人が開いても同じものが見える）。
pending_retry_ui.render("receiving", runner.execute,
                        skip_ids=[st.session_state.get("recv_retry_id")])
pending_retry_ui.render_manual_add("receiving")

st.markdown("### ① 入荷商品の入力")

with st.expander("📄 NE現状の点検（誤登録さがし・一覧ダウンロード）", expanded=False):
    st.caption("プルダウンの選択肢は上の🗂マスタで管理します。ここはNE商品マスタに"
               "**実際に登録されているロケーションコードの点検用**です。"
               "**件数が極端に少ない資材ナンバーは誤登録の可能性大**。NE側を直して"
               "マスタを取り直すと反映されます。")
    if st.button("📄 一覧を作成", key="recv_opts_report"):
        if "ロケーションコード" in ne_df.columns:
            mat_counts, loc_counts = rp.split_location_counts(
                ne_df["ロケーションコード"].astype(str).tolist())
        else:
            mat_counts, loc_counts = {}, {}
        lines = ["入荷登録 プルダウン選択肢一覧（点検用）",
                 f"生成: {_dt.datetime.now().strftime('%Y-%m-%d %H:%M')} / 使用マスタ: {master_meta}",
                 "",
                 f"■資材ナンバー（{len(mat_counts)}種類・件数の多い順）"]
        lines += [f"{v}\t{n}件" for v, n in sorted(mat_counts.items(), key=lambda x: -x[1])]
        lines += ["", f"■ロケーション（{len(loc_counts)}種類・件数の多い順）"]
        lines += [f"{v}\t{n}件" for v, n in sorted(loc_counts.items(), key=lambda x: -x[1])]
        lines += ["", f"■配送サイズ（送料・資材マスタのキー {len(size_opts)}種類）",
                  "、".join(size_opts)]
        st.session_state["recv_opts_txt"] = "\r\n".join(lines).encode("utf-8-sig")
    if st.session_state.get("recv_opts_txt") is not None:
        st.download_button("⬇️ pulldown_options.txt をダウンロード",
                           st.session_state["recv_opts_txt"],
                           "pulldown_options.txt", "text/plain", key="recv_opts_dl")

    st.divider()
    st.caption("**商品コード × ロケーションコードの一覧**（資材ナンバーの誤登録さがし用）。"
               "資材ナンバー順に並ぶので、同じ棚なのに資材ナンバーが違う商品を見つけやすくなります。")
    if st.button("📄 商品×ロケーション一覧を作成", key="recv_loc_report"):
        rows = []  # (資材ナンバー, ロケーション, 商品コード, 商品名, ロケーションコード原文)
        if "ロケーションコード" in ne_df.columns:
            codes_col = ne_df["商品コード"].map(masters.norm_key).tolist()
            names_col = (ne_df["商品名"].astype(str).tolist()
                         if "商品名" in ne_df.columns else [""] * len(ne_df))
            locs_col = ne_df["ロケーションコード"].astype(str).tolist()
            for code, name, raw in zip(codes_col, names_col, locs_col):
                if not code or code == "nan":
                    continue
                loc_raw = masters.norm_key(raw)
                if not loc_raw or loc_raw == "nan":
                    continue  # ロケーション未設定は対象外（点検は登録済みのみ）
                mat, _, loc = loc_raw.partition("-")
                rows.append((mat, loc, code, name, loc_raw))
        rows.sort(key=lambda r: (r[0], r[1], r[2]))
        lines = ["入荷登録 商品コード×ロケーションコード一覧（資材ナンバーの誤登録点検用）",
                 f"生成: {_dt.datetime.now().strftime('%Y-%m-%d %H:%M')} / 使用マスタ: {master_meta}",
                 f"対象: ロケーション登録済み {len(rows)}商品（資材ナンバー→ロケーション→商品コード順）",
                 "",
                 "資材ナンバー\tロケーション\t商品コード\tロケーションコード\t商品名"]
        lines += [f"{m}\t{loc}\t{code}\t{raw}\t{name}" for m, loc, code, name, raw in rows]
        st.session_state["recv_loc_txt"] = "\r\n".join(lines).encode("utf-8-sig")
    if st.session_state.get("recv_loc_txt") is not None:
        st.download_button("⬇️ product_locations.txt をダウンロード",
                           st.session_state["recv_loc_txt"],
                           "product_locations.txt", "text/plain", key="recv_loc_dl")

tab_one, tab_bulk = st.tabs(["📱 1商品ずつ", "📋 複数商品まとめて"])

# ── 1商品ずつ（スキャン→3つのプルダウン。全体が1画面に収まる） ──
single_rows = []
with tab_one:
    st.caption("JANをスキャン（Enterで確定）→ **▼のプルダウンを3つ選ぶ** → 下の「🧮 チェック」へ。")
    # クリア時に nonce を +1 して全ウィジェットを新品にする（＝JAN・プルダウンを確実に空へ）。
    _n1 = st.session_state.setdefault("recv1_nonce", 0)

    def _k1(base):
        return f"recv1_{base}_{_n1}"

    jan1 = _cell(st.text_input("JAN（スキャン→Enter）", key=_k1("jan")))
    # 初期表示・クリア後は JAN 入力へフォーカス（スキャンをすぐ始められるように）。
    if st.session_state.pop("_focus_jan", False) or not st.session_state.get("_recv_focused"):
        st.session_state["_recv_focused"] = True
        import streamlit.components.v1 as _components
        _components.html(
            '<script>'
            'const d=window.parent.document;'
            'const t=setInterval(()=>{'
            'const e=d.querySelectorAll(\'input[aria-label="JAN（スキャン→Enter）"]\');'
            'if(e.length){e[e.length-1].focus();clearInterval(t);}},60);'
            'setTimeout(()=>clearInterval(t),3000);'
            '</script>', height=0)
    code1 = _resolve_code(jan1)
    if jan1 and not code1:
        st.error(f"⚠️ マスタに無いJANです: {jan1}")
    if code1:
        info1 = code_info[code1.lower()]
        old_size1 = _cell(info1.get("項目1", ""))
        i1, i2 = st.columns(2)
        i1.markdown(f"**{info1['商品コード']}**　{info1.get('商品名', '')}")
        i2.markdown(f"現サイズ: **{old_size1 or '（未設定）'}**　／　"
                    f"現ロケーション: **{loc_map.get(code1.lower(), '') or '（未設定）'}**")

        # ロケーションは階層で上から順に選ぶ（第三階層が無い棚は第二階層で確定）
        st.markdown("**📍 ロケーション（上から順に選択）**")
        h1, h2, h3 = st.columns(3)
        lv1 = h1.selectbox("第一階層（エリア）", list(loc_tree), index=None,
                           placeholder="▼ 選択", key=_k1("l1"))
        _lv2_raw = loc_tree.get(lv1, {}) if lv1 else {}
        lv2_opts = [x for x in _lv2_raw if x]           # 空キー（単層ロケ）は候補から除く
        _single = bool(lv1) and not lv2_opts            # 第一階層だけで確定する単層ロケ（FAST等）
        lv2 = h2.selectbox("第二階層（棚・列）", lv2_opts, index=None,
                           placeholder="この階層は不要" if _single else "▼ 選択",
                           key=_k1("l2"), disabled=not lv2_opts)
        lv3_opts = _lv2_raw.get(lv2, []) if (lv1 and lv2) else []
        lv3 = h3.selectbox("第三階層（段）", lv3_opts, index=None,
                           placeholder=("この階層は不要" if _single
                                        else ("▼ 選択" if lv3_opts else "この棚は第二階層まで")),
                           key=_k1("l3"), disabled=not lv3_opts)
        # 単層ロケ（FAST等）は第一階層で確定。通常は最下層（第三>第二）で確定。
        if _single:
            loc1 = lv1
        else:
            loc1 = lv3 if lv3_opts else (lv2 if lv2 else None)
            if lv3_opts and not lv3:
                loc1 = None

        s1, s3 = st.columns(2)
        mat1 = s1.selectbox("📂 資材ナンバー", material_opts, index=None,
                            placeholder="▼ タップして選択", key=_k1("mat"))
        # 資材ナンバーが変わったら配送サイズを自動セット（60A→60・MB系→nekop・ND/STはセットなし）
        if st.session_state.get(_k1("mat_prev")) != mat1:
            st.session_state[_k1("mat_prev")] = mat1
            _ds1 = rp.default_size(mat1, size_opts) if mat1 else None
            if _ds1:
                st.session_state[_k1("size")] = _ds1
        size1 = s3.selectbox("📦 配送サイズ（項目1・自動セット／変更可）", size_opts, index=None,
                             placeholder="▼ タップして選択", key=_k1("size"))
        if mat1 and loc1 and size1:
            single_rows = [{"商品コード": code1, "資材ナンバー": mat1,
                            "ロケーション": loc1, "配送サイズ": size1}]
            st.success(f"ロケーションコード: **{rp.location_code(mat1, loc1)}** ／ "
                       f"サイズ: **{size1}** → 下の「🧮 チェック」へ")
        else:
            st.info("ロケーション（階層）・資材ナンバー・配送サイズをすべて選択してください。")

# ── 複数商品まとめて（表形式・横スクロール無しで全列表示） ──
bulk_rows = []
_errors = []
with tab_bulk:
    st.caption("JAN列にスキャン（Enterで確定）すると商品情報が自動表示されます。"
               "**▼が付いた列**はセルをクリックするとプルダウンが開きます（手入力不可）。")

    # 表のセルでは階層を辿れないため、階層は表の外で絞り込む（同じエリアへの入荷が多いため）
    f1, f2, f3 = st.columns([1, 1, 2])
    _ALL = "（すべて）"
    fl1 = f1.selectbox("絞り込み: 第一階層", [_ALL] + list(loc_tree), key="recv_flt_l1")
    _f2_opts = [x for x in loc_tree.get(fl1, {}) if x] if fl1 != _ALL else []
    fl2 = f2.selectbox("絞り込み: 第二階層", [_ALL] + _f2_opts, key="recv_flt_l2",
                       disabled=not _f2_opts)
    _filtered = [r for r in loc_rows
                 if (fl1 == _ALL or r[0] == fl1) and (fl2 == _ALL or r[1] == fl2)]
    _loc_choices = [recv_master.location_code(r) for r in _filtered] or location_opts
    f3.caption(f"▼ロケ列の選択肢: **{len(_loc_choices)}件**"
               f"{'（絞り込み中）' if _loc_choices is not location_opts else '（全件）'}。"
               "絞り込むと目的の棚を選びやすくなります。")

    if "recv_df" not in st.session_state:
        st.session_state["recv_df"] = pd.DataFrame(
            [{c: ("" if c in ("JANコード", "商品コード", "商品名", "現サイズ", "現ロケーション")
                  else None) for c in _FORM_COLUMNS} for _ in range(FORM_ROWS)])
        st.session_state["recv_nonce"] = 0

    # 絞り込みを変えても入力済みの値が消えないよう、選択済みの値は必ず候補に残す
    _already = [_cell(v) for v in st.session_state["recv_df"]["ロケーション"].tolist()]
    _loc_opts_for_editor = list(dict.fromkeys(
        _loc_choices + [v for v in _already if v and v in location_opts]))

    _nonce = st.session_state["recv_nonce"]
    # 列名は全列が横スクロール無しで収まるよう短縮（表のヘッダは改行表示ができないため）
    edited = st.data_editor(
        st.session_state["recv_df"], key=f"recv_editor_{_nonce}",
        num_rows="dynamic", hide_index=True, use_container_width=True,
        column_config={
            "JANコード": st.column_config.TextColumn("JAN", width="medium",
                                                     help="ハンディでスキャン→Enter"),
            "商品コード": st.column_config.TextColumn("商品CD", disabled=True, width="small"),
            "商品名": st.column_config.TextColumn("商品名", disabled=True, width="medium"),
            "現サイズ": st.column_config.TextColumn("現サイズ", disabled=True, width="small"),
            "現ロケーション": st.column_config.TextColumn("現ロケ", disabled=True, width="small"),
            "資材ナンバー": st.column_config.SelectboxColumn("▼資材", options=material_opts,
                                                        width="small",
                                                        help="プルダウンから選択"),
            "ロケーション": st.column_config.SelectboxColumn(
                "▼ロケ", options=_loc_opts_for_editor, width="small",
                help="プルダウンから選択（上の絞り込みで候補を減らせます）"),
            "配送サイズ": st.column_config.SelectboxColumn("▼サイズ", options=size_opts,
                                                      width="small",
                                                      help="プルダウンから選択（項目1）"),
        })

    # JANが変わった行だけマスタから補完する（変化があれば nonce+1 で再描画）
    _changed = False
    for i in edited.index:
        jan = _cell(edited.at[i, "JANコード"])
        cur_code = _cell(edited.at[i, "商品コード"])
        code = _resolve_code(jan)
        if jan and code and code != cur_code:
            info = code_info[code.lower()]
            old_size = masters.norm_key(info.get("項目1", ""))
            edited.loc[i, ["商品コード", "商品名", "現サイズ", "現ロケーション"]] = (
                info["商品コード"], info.get("商品名", ""),
                "" if old_size == "nan" else old_size,
                loc_map.get(code.lower(), ""))
            _changed = True
        elif (not jan or not code) and cur_code:   # JANを消した/変えた → 補完をクリア
            edited.loc[i, ["商品コード", "商品名", "現サイズ", "現ロケーション"]] = ("", "", "", "")
            _changed = True
        # 資材ナンバー→配送サイズを自動セット（配送サイズが空のときだけ・60A→60/MB系→nekop）
        _mat = _cell(edited.at[i, "資材ナンバー"])
        if _mat and not _cell(edited.at[i, "配送サイズ"]):
            _ds = rp.default_size(_mat, size_opts)
            if _ds:
                edited.at[i, "配送サイズ"] = _ds
                _changed = True
    st.session_state["recv_df"] = edited
    if _changed:
        st.session_state["recv_nonce"] = _nonce + 1
        st.rerun()

    # 入力チェック（JAN未解決・選択漏れ・重複）
    _jan_s = edited["JANコード"].map(_cell)
    _code_s = edited["商品コード"].map(_cell)
    _active = edited[(_jan_s != "") | (_code_s != "")]
    _bad_jan = _active[_active["商品コード"].map(_cell) == ""]
    if len(_bad_jan):
        _errors.append("マスタに無いJAN: " + "、".join(
            str(j) for j in _bad_jan["JANコード"].tolist()[:10]))
    _incomplete = _active[(_active["商品コード"].map(_cell) != "")
                          & (_active[["資材ナンバー", "ロケーション", "配送サイズ"]]
                             .isna().any(axis=1))]
    if len(_incomplete):
        _errors.append("▼資材／▼ロケ／▼サイズが未選択: " + "、".join(
            _incomplete["商品コード"].tolist()[:10]))
    _codes = [c for c in _active["商品コード"].map(_cell).tolist() if c]
    _dups = sorted({c for c in _codes if _codes.count(c) > 1})
    if _dups:
        _errors.append("同じ商品が複数行にあります: " + "、".join(_dups[:10]))
    for e in _errors:
        st.error("⚠️ " + e)

    bulk_rows = [
        {"商品コード": _cell(r["商品コード"]), "資材ナンバー": r["資材ナンバー"],
         "ロケーション": r["ロケーション"], "配送サイズ": r["配送サイズ"]}
        for _, r in _active.iterrows()
        if _cell(r["商品コード"]) and not pd.isna(r["資材ナンバー"])
        and not pd.isna(r["ロケーション"]) and not pd.isna(r["配送サイズ"])
    ] if not _errors else []

# 両タブの入力をまとめる（通常はどちらか一方だけ使う）
_both = [r["商品コード"] for r in single_rows + bulk_rows]
_dups_both = sorted({c for c in _both if _both.count(c) > 1})
if _dups_both:
    st.error("⚠️ 「1商品ずつ」と「まとめて」の両方に同じ商品があります: " + "、".join(_dups_both))
    _errors.append("タブ間の重複")
_input_rows = (single_rows + bulk_rows) if not _errors else []


# ══ ② チェック（実行プランの作成・プレビュー） ═══════════════

st.markdown("### ② チェック → ③ 更新")

if st.button(f"🧮 チェック（実行プランを作成）　対象 {len(_input_rows)}件",
             type="primary", disabled=not _input_rows, key="recv_check"):
    # サイズが変わる行は利益チェックに楽天の現在価格が必要 → ここで自動取得
    need_price = []
    for r in _input_rows:
        info = code_info.get(masters.norm_key(r["商品コード"]).lower(), {})
        old_size = masters.norm_key(info.get("項目1", ""))
        old_size = "" if old_size == "nan" else old_size
        if old_size and masters.norm_key(r["配送サイズ"]) != old_size:
            need_price.append(info["商品コード"])
    cache = st.session_state.setdefault("pricing_rk_prices", {})
    fetch_codes = [c for c in need_price if c.lower() not in cache]
    if fetch_codes and rakuten_price.is_configured():
        bar = st.progress(0.0, text="楽天から現在価格を取得中…")
        info_rk, _rk_errors, _rk_warnings = rakuten_price.fetch_for_codes(
            fetch_codes, sku_table,
            on_progress=lambda done, total: bar.progress(
                done / max(total, 1), text=f"楽天から取得中… {done}/{total}商品"))
        bar.empty()
        cache.update(rakuten_price.to_prices(info_rk))
        st.session_state["pricing_sku_table"].update(rakuten_price.to_sku_table(info_rk))
        _save_sku_table()
        for w in _rk_warnings:
            st.warning(w)
    elif fetch_codes:
        st.warning("RMSキー（RMS_SERVICE_SECRET / RMS_LICENSE_KEY）未設定のため、"
                   "サイズ変更の利益チェックができません。")
    st.session_state["recv_plan"] = rp.build_plan(
        _input_rows, code_info, cost_table, params,
        cur_prices=st.session_state.get("pricing_rk_prices", {}))
    st.session_state["recv_plan_key"] = repr(_input_rows)  # プランと入力の対応を検知する用
    st.session_state.pop("recv_result", None)
    st.session_state.pop("recv_failed", None)
    st.rerun()

plan_rows = st.session_state.get("recv_plan")
_plan_stale = (plan_rows is not None
               and st.session_state.get("recv_plan_key") != repr(_input_rows))
if plan_rows and _plan_stale:
    st.warning("入力内容がチェック時から変わっています。もう一度「🧮 チェック」を押してください。")
if plan_rows and not _plan_stale:
    # 現場が見落とさないよう、要点だけを横スクロール無し・折り返しで表示する
    st.markdown(_plan_table_html(plan_rows), unsafe_allow_html=True)
    _warn_rows = [r for r in plan_rows if str(r.get("警告", "")).strip()]
    if _warn_rows:
        def _clean_warn(w):   # page21には📡ボタンが無い（自動取得）ので文言を差し替える
            return str(w).replace(
                "→ 📡「楽天から現在価格を取得」を押してください",
                "（楽天の現在価格を自動取得できませんでした。下で価格を入力してください）")
        st.warning("⚠️ 警告があります（確認してください）:\n"
                   + "\n".join(f"- **{r['商品コード']}**: {_clean_warn(r['警告'])}"
                               for r in _warn_rows))
    with st.expander("🔎 明細（価格・利益率など全項目）", expanded=False):
        plan_df = pd.DataFrame(plan_rows)
        lead = ["商品コード", "商品名", "警告", "区分", "配送設定", "利益チェック"]
        plan_df = plan_df[lead + [c for c in plan_df.columns if c not in lead]]
        st.dataframe(plan_df, use_container_width=True, hide_index=True,
                     column_config={"新利益率": st.column_config.NumberColumn(format="percent")})

    dv_rows = rp.delivery_rows(plan_rows, sku_table)
    price_list, price_missing = rp.price_tasks(plan_rows, code_info, sku_table)
    n_first = sum(1 for r in plan_rows if r["区分"] == "初回登録")
    n_ng = sum(1 for r in plan_rows if r.get("新販売価格"))
    c1, c2, c3, c4 = st.columns(4)
    c1.metric("NE更新（全行）", f"{len(plan_rows)}件")
    c2.metric("初回登録", f"{n_first}件")
    c3.metric("配送設定の変更", f"{len(dv_rows)}件")
    c4.metric("利益NG→価格再設定", f"{n_ng}件")

    # サイズアップなのに楽天現在価格が取れず利益チェックができていない行（更新をブロックする）
    _no_price_rows = [r for r in plan_rows
                      if r["区分"] == "サイズアップ" and r["利益チェック"] == "-"]

    blockers = []
    if dv_rows and not (str(_settings.get("rakuten_group_takuhai", "")).strip()
                        and str(_settings.get("rakuten_group_mail", "")).strip()):
        blockers.append("便種変更があります。上の⚙️で楽天の配送方法セット管理番号を設定してください。")
    if dv_rows and not (str(_settings.get("yahoo_group_takuhai", "")).strip()
                        and str(_settings.get("yahoo_group_mail", "")).strip()):
        blockers.append("便種変更があります。上の⚙️でYahooの配送グループNoを設定してください"
                        "（Noが無いと配送グループを更新できません）。")
    if dv_rows and not yahoo_client.api_enabled():
        blockers.append("便種変更がありますが、Yahoo APIが未設定または無効のため"
                        "Yahoo配送グループを自動更新できません。")
    if dv_rows and not rakuten_price.is_configured():
        blockers.append("便種変更がありますが、RMSキー未設定のため楽天を自動修正できません。")
    if n_ng and not rakuten_price.is_configured():
        blockers.append("価格再設定がありますが、RMSキー未設定のため楽天価格を自動更新できません。")
    if n_ng and not yahoo_client.api_enabled():
        blockers.append("価格再設定がありますが、Yahoo APIが未設定または無効のため"
                        "Yahoo価格を自動更新できません。")
    if not ne_client.is_configured():
        blockers.append("NE APIが未設定です（Secrets NE_CLIENT_ID / NE_CLIENT_SECRET）。")
    if _no_price_rows:
        blockers.append("サイズアップの利益チェックができませんでした（"
                        + "、".join(r["商品コード"] for r in _no_price_rows)
                        + "）。楽天の現在価格を自動取得できない商品です。"
                        "**この商品はEC運営層に連絡してください**（楽天の登録・商品管理番号の確認が必要）。"
                        "他の商品を進める場合は、この行をフォームから外してください。")
    for b in blockers:
        st.error("🛑 " + b)
    if price_missing:
        st.warning("楽天のSKU番号が分からず価格を自動更新できない商品: "
                   + "、".join(price_missing)
                   + "（EC運営層へ連絡してください）")

    agree = st.checkbox(
        "上記の内容で**本番データ（ネクストエンジン・楽天・Yahoo）を更新**することを確認しました",
        key="recv_agree")
    if st.button("🚀 更新を実行", type="primary", key="recv_run",
                 disabled=not agree or bool(blockers)):
        import traceback as _tb
        results, failed, files = [], {}, {}
        run_name, url, err = "", "", ""
        try:
            group_of = {"宅配便": str(_settings.get("rakuten_group_takuhai", "")).strip(),
                        "メール便": str(_settings.get("rakuten_group_mail", "")).strip()}
            main_rows, ne_price_rows = rp.ne_rows_from_plan(plan_rows)
            # Yahoo価格: APIで自動更新（親コード単位）。未設定・無効時は事前に実行をブロックする。
            _repriced_rows = [r for r in plan_rows if r.get("新販売価格")]
            yahoo_price_map = {}
            if _repriced_rows:
                _ymall = [{"商品コード": r["商品コード"], "楽天販売価格": r["新販売価格"],
                           "Yahoo販売価格": r["新販売価格"]} for r in _repriced_rows]
                _yr, _ = ex.yahoo_rows(_ymall, sku_table)
                yahoo_price_map = {r["code"]: int(r["price"]) for r in _yr}
            tasks = {
                "ne_main": main_rows,
                "ne_price": ne_price_rows,
                "rakuten_delivery": [{**d, "group_id": group_of.get(d["新便種"], "")}
                                     for d in dv_rows],
                "rakuten_price": price_list,
                "yahoo_price": yahoo_price_map,
                # Yahoo配送グループ: 現在値を読んで「本当に変える必要があるものだけ」に
                # 絞ってから項目指定アップロード。絞り込みはrunner側（lib/receiving/yahoo_delivery.py）。
                "yahoo_delivery": {
                    "rows": [{"code": str(d["商品管理番号"]).lower(), "便種": d["新便種"]}
                             for d in dv_rows],
                    "group_no": _yahoo_group_no(),
                    "group_bins": _settings.get(mall_routes.YAHOO_GROUP_BINS_KEY) or {},
                    "folder": product_folder,   # 反映確認待ちの控えを積む先
                } if dv_rows else {},
                # もらっている注文。便の決まり方が変わるサイズ変更だけ（変わらないならNEを呼ばない）
                "open_orders": [{"code": r["商品コード"], "old": r["旧項目1"], "new": r["新項目1"]}
                                for r in plan_rows
                                if open_orders.needs_check(r["旧項目1"], r["新項目1"])],
                # マスタがNE APIから取ったもの（master_auto_…）なら商品コードはNEの表記どおり＝存在確認を省く
                "codes_from_ne": str(master_meta or "").startswith("master_auto_"),
            }
            total_units = ((1 if tasks["ne_main"] else 0) + (1 if tasks["ne_price"] else 0)
                           + len(tasks["rakuten_delivery"]) + len(tasks["rakuten_price"])
                           + (1 if tasks["yahoo_price"] else 0)
                           + (1 if tasks["yahoo_delivery"] else 0)
                           + (1 if tasks["open_orders"] else 0))
            bar = st.progress(0.0, text="更新中…")
            _done = {"n": 0}

            def _on_step(message):
                _done["n"] += 1
                bar.progress(min(_done["n"] / max(total_units, 1), 1.0), text=message)

            try:
                results, failed = runner.execute(tasks, on_step=_on_step)
            except Exception as e:  # noqa: BLE001
                results = [{"ステップ": "実行", "対象": "-", "状態": "失敗",
                            "メッセージ": f"実行中に想定外のエラー: {e}"}]
            try:
                ne_usage.flush()
            except Exception:  # noqa: BLE001
                pass

            # 証跡（プラン・出力CSV・実行結果）をDriveの「価格改定履歴」へ保存。
            bar.progress(0.95, text="証跡CSVを生成中…")
            try:
                files = rp.evidence_files(plan_rows, dv_rows, code_info, sku_table,
                                          yahoo_group_no=_yahoo_group_no())
                files["run_result.csv"] = ex.detail_csv(pd.DataFrame(results))
            except Exception as e:  # noqa: BLE001
                err = f"証跡CSVの生成に失敗: {e}"

            # 配送グループの反映確認待ちは runner が積む（dv_rows をそのまま積むと、
            # 「すでに同じ便種なので触らなかった」商品まで永久に未反映扱いになる）。

            if files:
                bar.progress(0.98, text="Driveに証跡を保存中…")
                try:
                    run_name, run_id = masters.save_run_to_drive(
                        files, "入荷登録", product_folder)
                    url = f"https://drive.google.com/drive/folders/{run_id}"
                except Exception as e:  # noqa: BLE001
                    err = (err + " / " if err else "") + f"Drive保存失敗: {e}"
            bar.progress(1.0, text="完了")
            bar.empty()
        except Exception:  # noqa: BLE001（想定外を必ず捕捉して画面に出す）
            err = (err + " / " if err else "") + "想定外のエラー:\n" + _tb.format_exc()
            if not results:
                results = [{"ステップ": "実行", "対象": "-", "状態": "失敗",
                            "メッセージ": "想定外のエラー（下の詳細を確認）"}]

        st.session_state["recv_result"] = {"results": results, "run": run_name,
                                           "url": url, "err": err,
                                           "files": files, "n_dv": len(dv_rows)}
        st.session_state["recv_failed"] = failed
        # 失敗した分をDriveに控える。画面を閉じても・再認可で画面を離れても、
        # 「⏳ 反映できていない処理」から誰でも再実行できる。
        _codes_label = "、".join(dict.fromkeys(
            str(r.get("商品コード", "")) for r in plan_rows if r.get("商品コード")))
        _rid, _rerr = pending_retry_ui.remember(
            "receiving", failed, " / ".join(x for x in (run_name, _codes_label) if x))
        st.session_state["recv_retry_id"] = _rid
        if _rerr:
            st.session_state["recv_result"]["err"] = (
                (err + " / " if err else "") + _rerr)
        # 実行履歴に1件追記（どこまで実行したかの確認用。セッション内で保持）。
        _codes = [str(r.get("商品コード", "")) for r in plan_rows if r.get("商品コード")]
        _nok = sum(1 for r in results if r.get("状態") == "成功")
        _nng = sum(1 for r in results if r.get("状態") == "失敗")
        _hist = st.session_state.setdefault("recv_history", [])
        _hist.insert(0, {
            "時刻": _dt.datetime.now().strftime("%m/%d %H:%M"),
            "商品": "、".join(dict.fromkeys(_codes)) or "-",
            "結果": f"成功{_nok}・要確認{_nng}" if _nng else f"成功{_nok}",
            "証跡": run_name or "-",
        })
        del st.session_state["recv_history"][50:]   # 直近50件だけ保持
        st.rerun()


# ══ ③ 実行結果 ═══════════════════════════════════════════════

res = st.session_state.get("recv_result")
if res:
    results = res["results"]
    rdf = pd.DataFrame(results)
    n_ok = int((rdf["状態"] == "成功").sum()) if len(rdf) else 0
    n_fail = int((rdf["状態"] == "失敗").sum()) if len(rdf) else 0
    n_skip = int((rdf["状態"] == "スキップ").sum()) if len(rdf) else 0
    if n_fail == 0 and n_skip == 0:
        st.success(f"✅ 更新が完了しました（成功 {n_ok}件）")
    elif n_fail == 0:
        st.warning(f"⚠️ 更新処理は完了しましたが、対象外があります"
                   f"（成功 {n_ok}／スキップ {n_skip}）")
    else:
        st.error(f"⚠️ 一部の更新に失敗しました（成功 {n_ok}／失敗 {n_fail}／スキップ {n_skip}）")
    st.dataframe(rdf, use_container_width=True, hide_index=True)

    # API失敗の理由を省略せず全文表示する。
    _fails = [r for r in results if r.get("状態") == "失敗"]
    if _fails:
        with st.expander("❌ 失敗の詳細（メッセージ全文）", expanded=True):
            for r in _fails:
                st.markdown(f"**{r.get('ステップ')}**（{r.get('対象')}・{r.get('状態')}）")
                st.code(str(r.get("メッセージ", "")))

    if runner.has_auth_error(results):
        st.error("🔐 認証切れが発生しています。下の手順で再認可してから"
                 "「失敗した処理だけ再実行」を押してください。")
        st.caption("失敗した分は控えてあります。この画面を閉じたり、再認可で画面を離れたりしても、"
                   "このページの上のほうに出る「⏳ 反映できていない処理」から再実行できます。")
        # NEの認証切れは現場スタッフでもその場で直せるよう、ボタンと手順をここに出す
        # （管理者用expanderを開かせない）。ログイン後は入力内容が残ったまま戻れる。
        if any("NE API" in str(r.get("メッセージ", "")) for r in results
               if r.get("状態") == "失敗"):
            st.markdown("**ネクストエンジンの再認可（1分で終わります）**\n"
                        "1. 下のボタンを押す\n"
                        "2. ネクストエンジンにログイン（いつものID・パスワード）して許可する\n"
                        "3. ホーム画面に戻ったら、左メニューの「📥 入荷登録」に戻る\n"
                        "4. 「🔁 失敗した処理だけ再実行」を押す（入力した内容は残っています）")
            try:
                st.link_button("🔑 ネクストエンジンにログインして再認可する",
                               ne_client.auth_url(), type="primary",
                               use_container_width=True)
            except ne_client.NENotConfigured:
                st.caption("（NE_REDIRECT_URI未設定のため、上の🔐パネルの手貼り付け方式を使ってください）")
        # 楽天RMSの認証エラーなら、ライセンスキー更新をシートで促す。
        if any("RMS" in str(r.get("メッセージ", "")) for r in results
               if r.get("状態") == "失敗"):
            st.warning("楽天RMSのライセンスキー期限切れの可能性があります。"
                       "管理者のPCの業務デスク「RMSキー」画面に新しいキーを貼ってください。"
                       "10分以内にこの画面も新しいキーを読みます（詳細は上の🔐楽天RMS接続パネル）。")

    failed = st.session_state.get("recv_failed") or {}
    if any(failed.values()):
        if st.button("🔁 失敗した処理だけ再実行", key="recv_retry", type="primary"):
            bar = st.progress(0.0, text="再実行中…")
            retry_results, still_failed = runner.execute(
                failed, on_step=lambda m: bar.progress(0.5, text=m))
            bar.empty()
            ok_before = [r for r in results if r["状態"] == "成功"]
            st.session_state["recv_result"]["results"] = ok_before + retry_results
            st.session_state["recv_failed"] = still_failed
            _serr = pending_retry_ui.settle(st.session_state.get("recv_retry_id"),
                                            still_failed, retry_results)
            if _serr:
                st.session_state["recv_result"]["err"] = _serr
            st.rerun()

    if res["err"]:
        st.warning("処理中にエラーがありました（下に詳細）:")
        st.code(str(res["err"]))
    if res["run"]:
        st.caption(f"証跡をDriveに保存しました: **{res['run']}**"
                   "（プラン・実行結果・Yahoo用CSVを含む）")
        if res["url"]:
            st.link_button("📁 証跡フォルダを開く", res["url"])

    _oo_left = [r for r in results if r.get("ステップ") == runner.STEP_OPEN_ORDERS
                and r.get("状態") == "スキップ"]
    if _oo_left:
        _printed = [r["対象"] for r in _oo_left if "送り状を出したあと" in r["メッセージ"]]
        _ask = [r["対象"] for r in _oo_left if r["対象"] not in _printed]
        if _ask:
            st.warning("📞 受注担当に、新しいサイズと伝票番号を伝えてください（発送方法を人が決めます）： "
                       + "、".join(_ask))
        if _printed:
            st.warning("📦 送り状が出たあとの注文です。便を変えるときは左メニューの「便種・個口の変更」で直してください： "
                       + "、".join(_printed))

    if res.get("n_dv"):
        # 経路の説明はベタ書きしない（lib/mall_routes.py が正本）。
        _dv_left = [r for r in results
                    if r.get("ステップ") == runner.STEP_YAHOO_DELIVERY
                    and r.get("状態") == "失敗"]
        if _dv_left:
            st.warning("⚠️ Yahoo配送グループで反映できなかったものがあります（上の表を確認）。"
                       "解消するまで上の「🟡 Yahoo配送グループ 反映できていないもの」に残り、"
                       "3日を超えると稼働監視が赤になります。")
        else:
            st.info("🔁 " + _dv_route.sentence())

    if st.button("🧹 フォームをクリアして次の入荷へ", key="recv_clear"):
        # recv_retry_id を外すと、残っている失敗分は上の「⏳ 反映できていない処理」に出る
        for k in ("recv_df", "recv_plan", "recv_plan_key", "recv_result",
                  "recv_failed", "recv_agree", "recv_retry_id"):
            st.session_state.pop(k, None)
        # nonce+1 で 1商品ずつ・まとめて表の全ウィジェットを新品化（JAN・プルダウンが確実に空に）
        st.session_state["recv_nonce"] = st.session_state.get("recv_nonce", 0) + 1
        st.session_state["recv1_nonce"] = st.session_state.get("recv1_nonce", 0) + 1
        st.session_state["_focus_jan"] = True   # クリア後もJAN入力にフォーカス
        st.rerun()
