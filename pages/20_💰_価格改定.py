# -*- coding: utf-8 -*-
"""
価格改定（納品価格変更・直送価格＆送料変更）

インプットCSV（JAN・新下代）から新販売価格を計算し、
楽天RMS・Yahoo!ショッピング・ネクストエンジンへ**APIで直接反映**する（2026-08-20）。
計算ロジックはGoogleスプレッドシート「パピー納品価格変更」の数式を再現（lib/pricing/calc.py）。
突合〜ルール適用は lib/pricing/pipeline.py（Streamlit非依存・テスト共用）。
API反映は lib/pricing/apply.py（同・テスト共用。tests/test_pricing_apply.py）。
出力形式は実際のアップロード実績ファイルに一致（lib/pricing/export.py）。

操作は**「✅ 確定して反映」ボタン1つ**。押すと3システムをAPIで更新し、そのまま
Driveの「価格改定履歴」へバックアップする（入力CSV・出力CSV・実行結果を1フォルダに）。
CSVのダウンロードボタンは出さない——手でモールにアップして二重反映する事故を防ぐため。
CSVはバックアップに残るので、APIが未設定・失敗したときはそこから手動反映できる。
※梱包サイズ変更は「📥 入荷登録」ページ（pages/21）へ移設した（2026-07-21）。
"""
import pandas as pd
import streamlit as st

st.set_page_config(page_title="価格改定", page_icon="💰", layout="wide")

from lib.auth import require_role
require_role("pricing")  # 認証ゲート（AUTH_ENABLED=false なら素通り）

st.title("💰 価格改定")
import datetime as _dt
import os as _os
_build = _dt.datetime.fromtimestamp(_os.path.getmtime(__file__)).strftime("%Y-%m-%d %H:%M")
st.caption("インプットCSV（JAN・新下代）→ 新販売価格を計算し、「✅ 確定して反映」ボタンで"
           "**楽天・Yahoo・ネクストエンジンを直接更新**します（CSVアップロード不要）。"
           "反映した内容はDriveの「価格改定履歴」に自動でバックアップされます。"
           f"　（app更新: {_build}）")

from lib import master_store, pending_retry_ui, yahoo_scope
from lib.invoice import csv_import
from lib.ne_api import client as ne_client, goods as ne_goods, setgoods as ne_setgoods, usage as ne_usage
from lib.pricing import (apply, calc, export as ex, masters, page_text_check as ptc, pipeline,
                         rakuten_price, variant_check as vc, yahoo_recovery)
from lib.receiving import yahoo_queue as yq
from lib.yahoo_api import category_repair as yahoo_category, client as yahoo_client

product_folder = master_store.folder_id()

# 以前の実行で反映できなかった分（どの画面・どの人が開いても同じものが見える）。
# いまの画面で実行中の分は、下の反映結果に同じ再実行ボタンがあるので二重に出さない。
pending_retry_ui.render(
    "pricing", apply.execute,
    skip_ids=[v.get("retry_id") for k, v in st.session_state.items()
              if str(k).endswith("_api_result") and isinstance(v, dict)])


# ══ 旧Yahoo価格キューの復旧（2026-08-24・管理者用） ══════════
# 過去キューの価格自体は信用せず、楽天の現在価格を取得できた商品だけをYahooへ反映する。
# 50件ずつ・Driveへ結果保存なので、中断しても同じボタンで続きから再開できる。

with st.expander("🛠️ 旧Yahoo価格キューを楽天価格で復旧（管理者用）", expanded=False):
    st.caption("旧キューの価格は使いません。各親商品コードを楽天RMSで参照し、"
               "全SKUが同額の商品だけYahooへ50件ずつ反映します。楽天未登録・SKU価格差・"
               "Yahoo未登録・API失敗は対象外／失敗としてDriveの監査CSVに残します。"
               "旧キューCSVは削除・変更しません。")
    try:
        _recovery_queue = yq.load_prices(product_folder)
        _recovery_state = yahoo_recovery.load_state(product_folder)
    except Exception as e:  # noqa: BLE001
        _recovery_queue, _recovery_state = pd.DataFrame(), None
        st.error(f"復旧データの読込に失敗しました: {e}")

    if _recovery_state is None and len(_recovery_queue):
        if st.button(f"復旧処理を開始する（{len(_recovery_queue)}件）",
                     key="yahoo_recovery_start", type="primary"):
            _recovery_state = yahoo_recovery.new_state(_recovery_queue)
            yahoo_recovery.save_state(product_folder, _recovery_queue, _recovery_state)
            st.rerun()
    elif _recovery_state is not None:
        _rs = yahoo_recovery.summary(_recovery_queue, _recovery_state)
        _rc1, _rc2, _rc3 = st.columns(3)
        _rc1.metric("全体", f"{_rs['total']}件")
        _rc2.metric("処理済み", f"{_rs['processed']}件")
        _rc3.metric("残り", f"{_rs['remaining']}件")
        if _rs["counts"]:
            st.caption("／".join(f"{k}: {v}件" for k, v in _rs["counts"].items()))
        if _rs["remaining"]:
            if st.button(f"次の{min(yahoo_recovery.BATCH_SIZE, _rs['remaining'])}件を"
                         "楽天価格でYahooへ反映", key="yahoo_recovery_next", type="primary"):
                _bar = st.progress(0.0, text="楽天価格を取得中…")
                try:
                    yahoo_recovery.process_next(
                        _recovery_queue, _recovery_state,
                        on_progress=lambda done, total, msg: _bar.progress(
                            done / max(total, 1), text=msg))
                except Exception as e:  # noqa: BLE001
                    st.error(f"バッチ処理を中断しました（状態は保存済み分から再開できます）: {e}")
                finally:
                    yahoo_recovery.save_state(
                        product_folder, _recovery_queue, _recovery_state)
                _bar.empty()
                st.rerun()
        else:
            st.success("楽天価格での確認・Yahoo反映処理が全件完了しました。"
                       "旧キューはまだ削除していません。")
        _retry_n = yahoo_recovery.retryable_count(_recovery_state)
        if _retry_n and st.button(f"一時的なAPI失敗を再試行する（{_retry_n}件）",
                                  key="yahoo_recovery_retry"):
            yahoo_recovery.reset_retryable(_recovery_state)
            yahoo_recovery.save_state(product_folder, _recovery_queue, _recovery_state)
            st.rerun()

        _category_codes = yahoo_recovery.category_failure_codes(_recovery_state)
        _category_plan = _recovery_state.get("category_plan") or {}
        if _category_codes:
            _has_full_plan = all(code in _category_plan for code in _category_codes)
            _plan_label = (f"カテゴリ未設定{len(_category_codes)}件の候補を再作成（書き込みなし）"
                           if _has_full_plan else
                           f"カテゴリ未設定{len(_category_codes)}件の候補を作成（書き込みなし）")
            if st.button(_plan_label,
                         key="yahoo_category_plan"):
                _bar = st.progress(0.0, text="Yahoo類似商品からカテゴリを推定中…")
                plans, failures = yahoo_category.plan_categories(
                    _category_codes,
                    on_progress=lambda done, total, msg: _bar.progress(
                        done / max(total, 1), text=msg))
                _recovery_state["category_plan"] = plans
                _recovery_state["category_plan_failures"] = failures
                yahoo_recovery.save_state(product_folder, _recovery_queue, _recovery_state)
                _bar.empty()
                st.rerun()

        if _category_codes and _category_plan:
            _planned = [_category_plan[c] for c in _category_codes if c in _category_plan]
            st.caption(f"カテゴリ候補: {len(_planned)}/{len(_category_codes)}件。"
                       "同一JANを優先し、無ければYahooの商品名類似検索を使います。")
            if _planned:
                _plan_df = pd.DataFrame([{
                    "code": p["code"], "商品名": p.get("name", ""),
                    "候補カテゴリID": p["category_id"],
                    "候補カテゴリ名": p.get("category_name", ""),
                    "根拠": p.get("reason", ""),
                    "類似商品": p.get("candidate_name", ""),
                } for p in _planned])
                st.dataframe(_plan_df, use_container_width=True, hide_index=True, height=300)
                st.download_button(
                    "カテゴリ候補CSVをダウンロード",
                    _plan_df.to_csv(index=False).encode("utf-8-sig"),
                    "yahoo_category_plan_20260824.csv", "text/csv",
                    key="yahoo_category_plan_download")
            _plan_failures = _recovery_state.get("category_plan_failures") or {}
            if _plan_failures:
                st.warning("候補を作れなかった商品: " + "／".join(
                    f"{code}: {message}" for code, message in list(_plan_failures.items())[:10]))
            if len(_planned) == len(_category_codes) and st.button(
                    f"候補カテゴリを設定し、楽天価格でYahooへ反映（{len(_planned)}件）",
                    key="yahoo_category_apply", type="primary"):
                yahoo_recovery.reset_category_failures(_recovery_state)
                _bar = st.progress(0.0, text="カテゴリと価格をYahooへ反映中…")
                yahoo_recovery.process_next(
                    _recovery_queue, _recovery_state, limit=len(_planned),
                    category_plans=_category_plan,
                    on_progress=lambda done, total, msg: _bar.progress(
                        done / max(total, 1), text=msg))
                yahoo_recovery.save_state(product_folder, _recovery_queue, _recovery_state)
                _bar.empty()
                st.rerun()
        _audit = yahoo_recovery.audit_df(_recovery_queue, _recovery_state)
        st.dataframe(_audit.tail(100), use_container_width=True, hide_index=True, height=260)
        st.download_button("監査結果CSVをダウンロード", _audit.to_csv(index=False).encode("utf-8-sig"),
                           yahoo_recovery.AUDIT_NAME, "text/csv", key="yahoo_recovery_audit")
    elif _recovery_queue.empty:
        st.caption("旧Yahoo価格キューは空です。")


# ══ バックアップへのショートカット（常時表示） ══════════════
# 価格変更の作業をしていなくても、過去の証跡をいつでも見に行けるようにページ先頭に出す。

def _history_url():
    """Driveの「価格改定履歴」フォルダURL。返り値: (url, エラー文言)。
    毎rerunでDriveを叩かないようセッションにキャッシュし、保存したら破棄する
    （_save_backup が `_pricing_hist` を消す）。"""
    ck = st.session_state.get("_pricing_hist")
    if ck and ck.get("folder") == product_folder:
        return ck["url"], ck["err"]
    hist_id, err = masters.find_history_folder(product_folder)
    url = masters.folder_url(hist_id) if hist_id else ""
    st.session_state["_pricing_hist"] = {"folder": product_folder, "url": url, "err": err}
    return url, err


_hist_url, _hist_err = _history_url()
_hc1, _hc2 = st.columns([1, 3])
if _hist_url:
    _hc1.link_button("📁 バックアップを開く", _hist_url, use_container_width=True)
    _hc2.caption("Driveの「価格改定履歴」フォルダ。反映・確定した内容が"
                 "`YYYYMMDD_連番_タブ名` で版数管理されています。")
else:
    _hc1.button("📁 バックアップを開く", disabled=True, use_container_width=True,
                key="hist_open_disabled")
    if _hist_err:
        # 「まだ無い」ではなく「確認できなかった」。履歴があるのに無いように見せない。
        _hc2.caption(f"⚠️ Driveを確認できませんでした: {_hist_err}")
    else:
        _hc2.caption("まだバックアップがありません（1回目の反映・保存でフォルダが作られます）。")


# ══ サイドバー: 計算パラメータ ══════════════════════════════
params = dict(calc.DEFAULT_PARAMS)
with st.sidebar:
    st.markdown("### ⚙️ 計算パラメータ")
    st.caption("この画面でのみ有効。恒久変更は lib/pricing/calc.py の DEFAULT_PARAMS を修正。")
    target_margin = st.number_input("目標利益率(%)", 0.0, 80.0, 15.0, 1.0,
                                    help="新価格はこの利益率にちょうど着地するよう逆算します"
                                         "（送料込みの入金ベース・楽天手数料込み）")
    params["target_margin"] = target_margin / 100.0
    params["fee_rate"] = st.number_input("楽天手数料率(%)", 0.0, 30.0, 10.0, 0.5,
                                         help="送料込みの決済総額に掛かります") / 100.0
    params["free_ship_line"] = st.number_input("送料込みライン(円)", 0, 100000, 3980, 10,
                                               help="この金額以上は送料込み扱い（利益計算での加算なし）")
    params["ship_included_line"] = st.number_input(
        "送料無料維持ライン(本体価格・円)", 0, 100000,
        int(calc.DEFAULT_PARAMS["ship_included_line"]), 10,
        help="本体価格（送料を引いた価格）がこの金額を超える商品は、送料込み・送料無料で"
             "価格を設定します（同時購入を狙える帯）。以下なら従来どおりお客様が送料負担。")
    params["takuhai_add"] = st.number_input("宅配便の込み換算加算(円)", 0, 10000, 880, 10)
    params["mail_add"] = st.number_input("メール便の込み換算加算(円)", 0, 10000, 350, 10)
    params["margin_warn"] = st.number_input("利益率の警告ライン(%)", 0.0, 50.0, 10.0, 1.0) / 100.0


# ══ 送料・資材マスタ（Drive保存・画面で追加/削除/編集） ══════
# スプレッドシートとは紐づけず、この画面だけで管理する（初期値のみ同梱CSV）。

def _init_cost_master():
    """session → Drive保存版 → 同梱CSV（初期値） の順で初期化。"""
    if "pricing_cost_df" in st.session_state:
        return
    df, src = None, ""
    if product_folder:
        try:
            with st.spinner("送料・資材マスタをDriveから読み込み中…（初回のみ）"):
                df = masters.load_cost_master_drive(product_folder)
            if df is not None:
                src = "Drive保存版"
        except Exception as e:  # noqa: BLE001
            st.caption(f"（Driveの送料マスタ読込をスキップ: {e}）")
    if df is None:
        df = masters.load_cost_master_bundled()
        src = "初期値（まだDrive未保存）"
    st.session_state["pricing_cost_df"] = df
    st.session_state["pricing_cost_src"] = src


_init_cost_master()
cost_df = st.session_state["pricing_cost_df"]

with st.expander("🚚 送料・資材マスタ（この画面だけで管理・行の追加・削除・編集）", expanded=False):
    st.caption(f"取得元: {st.session_state['pricing_cost_src']}。"
               "行の追加＝最下段の空行に入力、行の削除＝左端のチェックで行を選び右上のゴミ箱。"
               "**編集したら「更新」を押して保存してください**"
               "（保存前でも、この画面での計算には編集内容が反映されます）。")
    edited_cost = st.data_editor(
        cost_df, key="cost_editor", num_rows="dynamic",
        use_container_width=True, hide_index=True,
        column_config={
            "項目1": st.column_config.TextColumn("項目1（サイズコード）", required=True),
            "送料": st.column_config.NumberColumn("送料(円)"),
            "資材": st.column_config.NumberColumn("資材(円)"),
            "配送種別": st.column_config.SelectboxColumn("配送種別", options=["宅配便", "メール便"]),
        })
    edited_norm = masters.normalize_cost_df(edited_cost)
    changed = not edited_norm.equals(cost_df)
    if changed:
        st.info("未保存の変更があります。「更新」を押すと確定します。")
    if st.button("💾 更新（Driveに保存）", key="cost_save", type="primary",
                 disabled=not changed):
        try:
            masters.save_cost_master_drive(edited_norm, product_folder)
            st.session_state["pricing_cost_df"] = edited_norm
            st.session_state["pricing_cost_src"] = "Drive保存版"
            st.success("送料・資材マスタを更新しました。")
            st.rerun()
        except Exception as e:  # noqa: BLE001
            st.error(f"Driveへの保存に失敗しました: {e}")

# 計算にはこの画面での編集内容を即時反映（保存前でも有効）
cost_table = masters.cost_lookup(edited_norm)


# ══ NE商品マスタ（全機能共通ストア・実行時に最新を自動取得） ═

with st.expander("📚 NE商品マスタ（全機能共通・実行時に最新を自動取得）", expanded=False):
    st.caption("汎用マスタ変換・請求書発行と同じ商品マスタ（Driveの最新版）を、"
               "**計算の実行時に自動で読み込みます**（アップは不要）。"
               "価格改定で使う列は **商品コード・JANコード・原価（旧下代）・項目1**。"
               "売価は使いません（現販売価格は必ず📡楽天から取得します）。")
    _f = master_store.latest_file()
    if _f:
        st.success(f"Driveの最新版: {_f['name']}（更新 {str(_f.get('modifiedTime', ''))[:10]}）")
    else:
        st.info("Driveに商品マスタ（master_*）がありません。下からアップロードしてください。")
    st.link_button("📁 商品マスタのDriveフォルダを開く",
                   f"https://drive.google.com/drive/folders/{master_store.folder_id()}",
                   use_container_width=True)
    if master_store.upload_widget("pricing_master_up"):
        st.rerun()


def _kubun_map():
    """商品コード → NEの商品区分（受注発注はYahooで売らない）。読めなければ空＝除外しない。"""
    df, _meta = master_store.load_master()
    return yahoo_scope.goods_type_map(df)


def get_master_lookup():
    """実行時にDriveの最新商品マスタを読み込み、突合用の索引を返す。
    返り値: (jan_map, code_info)。読めない場合は (None, None) でエラー表示済み。"""
    with st.spinner("商品マスタの最新版を確認中…"):
        ne_df, meta = master_store.load_master()
    if ne_df is None:
        st.error(meta)
        return None, None
    missing = [c for c in ("JANコード", "原価", "項目1") if c not in ne_df.columns]
    if missing:
        msgs = {"JANコード": "JANでの突合ができません",
                "原価": "値上げ/値下げの判定と原価更新ができません",
                "項目1": "送料・資材を引けません"}
        st.warning("マスタに次の列がありません: "
                   + "／".join(f"{c}（{msgs.get(c, '')}）" for c in missing)
                   + "。NEから全カラムでDLしてアップし直してください。")
    st.caption(f"使用マスタ: {meta}")
    return master_store.memo("pricing_lookup", lambda: masters.build_lookup(ne_df))


# ══ 楽天SKU対応表（画面には出さない・📡取得時にRMS APIから自動構築しDrive保存） ═

if "pricing_sku_table" not in st.session_state:
    table = {}
    if product_folder:
        try:
            sku_df = masters.load_sku_master_drive(product_folder)
            if sku_df is not None:
                table = masters.sku_lookup(sku_df)
        except Exception:  # noqa: BLE001
            pass
    st.session_state["pricing_sku_table"] = table

sku_table = st.session_state["pricing_sku_table"]


def _save_sku_table():
    """SKU対応表をDriveへ保存（ベストエフォート）。"""
    if not product_folder:
        return
    try:
        masters.save_sku_master_drive(
            masters.sku_table_to_df(st.session_state["pricing_sku_table"]), product_folder)
    except Exception:  # noqa: BLE001
        pass


# ══ 画面部品 ════════════════════════════════════════════════

def rakuten_price_controls(matched, key):
    """楽天から現在販売価格を取得するボタン＋状態表示。取得済み価格の辞書を返す。

    楽天販売価格は楽天でしか管理していないため、RMS Item API 2.0でSKU単位で取得する。
    同じレスポンスからSKU対応表（楽天CSV出力に必要）も自動構築してDriveに保存する。
    販売価格は楽天でのみ管理しているため、未取得の商品は計算不可になる（NE売価での代用はしない）。
    """
    codes = [info["商品コード"] for _, info in matched]
    cache = st.session_state.setdefault("pricing_rk_prices", {})
    have = sum(1 for c in codes if c.lower() in cache)
    c1, c2 = st.columns([1, 2])
    if c1.button("📡 楽天から現在価格を取得", key=key + "_rkfetch",
                 disabled=not rakuten_price.is_configured(),
                 help="RMS Item API 2.0でSKU単位の販売価格とSKU番号を取得します"):
        bar = st.progress(0.0, text="楽天から取得中…")
        info, errors, warnings = rakuten_price.fetch_for_codes(
            codes, sku_table,
            on_progress=lambda done, total: bar.progress(
                done / max(total, 1), text=f"楽天から取得中… {done}/{total}商品"),
            pages=st.session_state.setdefault("pricing_rk_pages", {}))
        bar.empty()
        cache.update(rakuten_price.to_prices(info))
        # 取得を試みたコードを記録（取れなかった商品＝楽天未登録の可能性→対象から除外する判定に使う）
        st.session_state.setdefault("pricing_rk_attempted", set()).update(
            str(c).lower() for c in codes)
        st.session_state["pricing_sku_table"].update(rakuten_price.to_sku_table(info))
        # 直後の st.rerun() でこの場の描画は消えるため、結果は session_state に持ち越す
        # （以前はここで st.warning していたので、取れなかった理由が誰にも見えていなかった）
        st.session_state["pricing_rk_warnings"] = list(warnings)
        st.session_state["pricing_rk_errors"] = dict(errors)
        _save_sku_table()
        st.rerun()
    if not rakuten_price.is_configured():
        c2.caption("⚠️ RMSキー（RMS_SERVICE_SECRET / RMS_LICENSE_KEY）未設定のため取得できません。"
                   "現販売価格が無いと計算できません。")
    else:
        c2.caption(f"楽天価格 取得済み {have}/{len(codes)}件。"
                   "**現販売価格は楽天から取得したものだけを使います**（未取得の商品は計算不可）。")
    _show_rakuten_fetch_result(codes)
    return cache


def rakuten_fetch_errors():
    """直前の📡取得で取れなかった商品と、その理由 {商品コード小文字: 理由}。"""
    return st.session_state.get("pricing_rk_errors") or {}


def _show_rakuten_fetch_result(codes):
    """📡取得の結果（警告・取れなかった理由）を出す。

    理由を1行に丸めない。「楽天に無い」と「こちらが確かめられていない」を同じ見た目に
    すると、RMSに登録済みの商品が黙って価格改定の対象から外れる（2026-09-04 #1256）。"""
    for w in st.session_state.get("pricing_rk_warnings") or []:
        st.warning(w)
    target = {str(c).lower() for c in codes}
    errors = {k: v for k, v in rakuten_fetch_errors().items() if k in target}
    if not errors:
        return
    st.warning(f"⚠️ 楽天価格を取得できなかった商品が {len(errors)}件 あります。"
               "理由を確認してください（このままだと価格改定の対象から外れます）。")
    with st.expander(f"取得できなかった理由を見る（{len(errors)}件）", expanded=True):
        st.dataframe(pd.DataFrame([{"商品コード": c, "理由": r}
                                   for c, r in sorted(errors.items())]),
                     use_container_width=True, hide_index=True)


def _drop_blank_rows(df):
    """入力CSVの空行（Excelが末尾に残す「,」だけの行など）を落として知らせる。
    そのまま突合すると「NE商品マスタに存在しない行」として警告に出てしまうため。"""
    df, n = pipeline.drop_blank_rows(df)
    if n:
        st.caption(f"※空行 {n}行 を読み飛ばしました（CSV末尾の空行など）。残り {len(df)}行 で計算します。")
    return df


def show_unmatched(unmatched):
    if unmatched:
        st.error(f"⚠️ NE商品マスタに存在しない行が {len(unmatched)} 件あります（計算から除外）")
        st.dataframe(pd.DataFrame({"未マッチ": unmatched}),
                     use_container_width=True, hide_index=True)
        st.warning("NE商品マスタが古い可能性があります。上の「NE商品マスタ」から最新版に差し替えてください。")


def exclude_not_on_rakuten(matched, cur_prices, in_df_price_col=None):
    """📡取得を試みても楽天から価格が取れなかった商品を価格変更の対象から除外する。
    除外した商品は理由付きで一覧表示する。

    「取れなかった＝楽天未登録」と言い切らないこと。楽天に登録済みでも、商品管理番号が
    商品コードから導けないなどの理由でこちらが見つけられていない場合がある
    （2026-09-04 #1256: maru0542-xx の管理番号は maru0260 だった）。"""
    attempted = st.session_state.get("pricing_rk_attempted") or set()
    if not attempted:
        return matched
    reasons = rakuten_fetch_errors()
    target, excluded = [], []
    for r, info in matched:
        code = info["商品コード"].lower()
        has_csv_price = (in_df_price_col is not None
                         and calc.to_number(r[in_df_price_col]) is not None)
        if code in attempted and code not in cur_prices and not has_csv_price:
            excluded.append({"商品コード": info["商品コード"], "商品名": info.get("商品名", ""),
                             "理由": reasons.get(code, "楽天から現在価格を取得できませんでした")})
        else:
            target.append((r, info))
    if excluded:
        st.warning(f"🛑 楽天から現在価格を取得できなかった {len(excluded)}件 を"
                   "**価格変更の対象から除外**しました（CSVにも含まれません）。"
                   "**楽天未登録とは限りません**。理由を確認し、RMSに登録があるのに"
                   "除外されている場合は商品管理番号・システム連携用SKU番号を確認してください。"
                   "📡「楽天から現在価格を取得」をもう一度押すと再判定されます。")
        with st.expander(f"対象外にした商品と理由を見る（{len(excluded)}件）", expanded=True):
            st.dataframe(pd.DataFrame(excluded), use_container_width=True, hide_index=True)
    return target


def editable_result(df, key):
    """新販売価格だけ編集可能な結果テーブル。編集は overrides に保存して再計算・再描画。"""
    disabled = [c for c in df.columns if c != "新販売価格"]
    edited = st.data_editor(
        df, key=key + "_editor", use_container_width=True, hide_index=True, disabled=disabled,
        column_config={
            "新販売価格": st.column_config.NumberColumn("新販売価格（手修正可）", step=1),
            "新利益率": st.column_config.NumberColumn(format="percent"),
            "旧利益率": st.column_config.NumberColumn(format="percent"),
        })
    overrides = st.session_state.setdefault(key + "_overrides", {})
    changed = False
    for i in range(len(df)):
        new_v = calc.to_number(edited.iloc[i]["新販売価格"], 0)
        if new_v != calc.to_number(df.iloc[i]["新販売価格"], 0):
            overrides[str(edited.iloc[i]["商品コード"])] = new_v
            changed = True
    if changed:
        st.rerun()  # 手修正を利益額・利益率に反映して描き直す
    return edited


def build_output_files(result_df, include_unchanged, free_shipping=False):
    """結果表 → 出力CSV一式（bytes）。返り値: (files dict, モール件数, NE件数)
    free_shipping=True（直送品・送料込み価格）ならモールCSVに送料無料フラグ列を追加。"""
    # 対象行の判定はAPI直更新（lib/pricing/apply）と共通 ＝ CSVとAPIで中身が食い違わない
    ok, changed = apply.split_targets(result_df, include_unchanged)
    mall_rows = apply.mall_rows_of(changed)
    ne_rows = [{"商品コード": r["商品コード"], "NE売価": r["NE売価"], "NE原価": r["新下代"]}
               for _, r in ok.iterrows()]

    rak_records, rak_missing = ex.rakuten_rows(mall_rows, sku_table)
    yah_records, yah_diff = ex.yahoo_rows(mall_rows, sku_table)
    # 受注発注はYahooで売らない（正本 lib/yahoo_scope.py）。APIと同じくCSVにも載せない
    yah_records, _yah_juchu = yahoo_scope.split_yahoo_records(yah_records, _kubun_map())
    if rak_missing:
        st.warning(f"🔴 楽天CSVから {len(rak_missing)}件 を除外しました"
                   f"（楽天のSKU番号が未取得の枝番付き商品）: {', '.join(rak_missing[:10])}"
                   f"{' …' if len(rak_missing) > 10 else ''}　"
                   "→ 📡「楽天から現在価格を取得」を押すとSKU番号も自動取得されます。")
    if yah_diff:
        st.caption(f"🟡 Yahooは親コード単位のため、SKUで価格が割れた {len(yah_diff)}件 は最高値を採用: "
                   f"{', '.join(yah_diff[:10])}{' …' if len(yah_diff) > 10 else ''}")

    files = {
        "normal-item.csv": ex.rakuten_csv(rak_records, free_shipping=free_shipping),
        "yahoo_data.csv": ex.yahoo_csv(yah_records, free_shipping=free_shipping),
        "ne_price_update.csv": ex.ne_csv(ne_rows),
        "price_detail.csv": ex.detail_csv(result_df),
    }
    return files, len(mall_rows), len(ne_rows)


# ══ 確定＝反映（ボタン1つ） ═════════════════════════════════
# 「✅ 確定して反映」を押したら、楽天・Yahoo・NEをAPIで更新し、そのままDriveへ
# バックアップする。CSVのダウンロードボタンは出さない——手でモールにアップして
# 二重反映してしまう事故を防ぐため。CSVはバックアップとしてDriveに残るので、
# APIが失敗したときはそこから手動反映できる。

_SYSTEM_LABELS = {"ne": "🟢 ネクストエンジン", "rakuten": "🔴 楽天", "yahoo": "🟡 Yahoo"}


def _api_available():
    """各システムのAPIが使える状態か。使えないものは反映されないので警告を出す。"""
    return {"ne": ne_client.is_configured(),
            "rakuten": rakuten_price.is_configured(),
            "yahoo": yahoo_client.api_enabled()}


def _revised_singles(result_df):
    """今回価格が決まる単品 {商品コード小文字: {商品管理番号, 旧価格, 新価格}}（楽天のSKUが分かるものだけ）。"""
    out = {}
    for _, r in result_df.iterrows():
        code = str(r.get("商品コード", "")).strip().lower()
        hit = sku_table.get(code)
        new = calc.to_number(r.get("新販売価格"))
        if not code or not hit or not new:
            continue
        out[code] = {"商品管理番号": hit[0], "SKU管理番号": hit[1],
                     "旧価格": calc.to_number(r.get("現販売価格")), "新価格": new}
    return out


def _ne_sets_for(codes):
    """取り残しSKUの連携SKU番号でNEのセット商品マスタを引く（同じ組み合わせは1回だけ）。
    返り値: (sets, エラー文)。引けなくても止めない（提案が値上げ率からになるだけ）。"""
    codes = sorted({c for c in codes if c})
    if not codes:
        return {}, ""
    if not ne_client.is_configured():
        return {}, "NEのAPIが未設定のため、セットの中身を引けませんでした"
    cache = st.session_state.setdefault("pricing_vc_sets", {})
    key = ",".join(codes)
    if key not in cache:
        try:
            cache[key] = (ne_setgoods.search_sets(codes), "")
        except Exception as e:  # noqa: BLE001
            return {}, f"NEのセット商品マスタを引けませんでした（{e}）"
    return cache[key]


def variant_check_section(result_df, key_prefix):
    """同じ楽天ページで、今回の改定の対象にならなかったSKUを判断してもらう。

    返り値: {"apply": [...], "later": [...], "keep": [...], "problems": [...], "rows": [...]}
    判断の中身と提案価格の出し方は lib/pricing/variant_check.py が正本。
    """
    empty = {"apply": [], "later": [], "keep": [], "problems": [], "rows": []}
    revised = _revised_singles(result_df)
    pages = st.session_state.get("pricing_rk_pages") or {}
    targets = {(r["商品管理番号"], r["SKU管理番号"]) for r in revised.values()}
    rows = vc.leftovers(pages, targets)
    if not rows:
        return empty

    sets, err = _ne_sets_for(r["連携SKU番号"] for r in rows)
    rows = vc.suggest(rows, sets, revised)

    st.divider()
    st.markdown(f"#### 🧩 同じ商品ページで改定されないSKU（{len(rows)}件）")
    st.warning("今回の入力で価格が変わる商品と**同じ楽天ページ**に、入力に載っていないSKUがあります。"
               "単品を組み込んだセット（例: トーマス本体＋客車アニー）だと、旧価格のまま残って"
               "**単品より安い・赤字**になります（2026-10-26 #1295）。1行ずつ判断してください。")
    st.caption(f"「{vc.LATER}」のままでも反映は止まりません。そのSKUは提案価格で"
               "「⏳ 反映できていない処理」に控え、**翌日の点検で赤になります**。"
               f"「{vc.KEEP}」は理由が必須です。提案価格は、NEのセット商品マスタで中身に今回の改定商品が"
               "入っていれば「今の価格＋その値上げ幅」、分からなければ「同じページの値上げ率」で出しています。"
               "※楽天だけの確認です（Yahoo・NEのセット価格は変えません）。")
    if err:
        st.warning(f"⚠️ {err}。提案価格は値上げ率から出しています。")

    df = pd.DataFrame(rows)
    df["判断"] = vc.LATER
    df["指定価格"] = None
    df["据え置きの理由"] = ""
    show = ["判断", "商品管理番号", "選択肢", "連携SKU番号", "現販売価格", "提案価格",
            "提案の根拠", "中身の改定", "指定価格", "据え置きの理由", "SKU管理番号"]
    edited = st.data_editor(
        df[show], key=key_prefix + "_vc_editor", use_container_width=True, hide_index=True,
        disabled=[c for c in show if c not in ("判断", "指定価格", "据え置きの理由")],
        column_config={
            "判断": st.column_config.SelectboxColumn("判断", options=vc.DECISIONS, required=True),
            "指定価格": st.column_config.NumberColumn("指定価格", step=1, min_value=1),
            "現販売価格": st.column_config.NumberColumn(format="%d"),
            "提案価格": st.column_config.NumberColumn(format="%d"),
        })
    decided = [{**row, **{k: edited.iloc[i][k] for k in ("判断", "指定価格", "据え置きの理由")}}
               for i, row in enumerate(rows)]
    apply_rows, later_rows, keep_rows, problems = vc.decide(decided)
    c1, c2, c3 = st.columns(3)
    c1.metric("一緒に反映", f"{len(apply_rows)}件")
    c2.metric("あとで決める（控えへ）", f"{len(later_rows)}件")
    c3.metric("据え置き", f"{len(keep_rows)}件")
    return {"apply": apply_rows, "later": later_rows, "keep": keep_rows,
            "problems": problems, "rows": decided}


def confirm_and_apply(result_df, key_prefix, tab_label,
                      input_file=None, free_shipping=False, variant=None):
    """確定＝反映。ボタン1つで 楽天・Yahoo・NE をAPIで更新し、Driveにバックアップする。

    上の結果テーブルが確認画面そのものなので、反映先の選択や同意チェックは置かない。
    計算できた行は**全件**反映する（価格が変わらない行も送る）。課金対象のNE APIは
    元から全件送っているので、全件にしても増えるのは無料の楽天PATCHだけ。
    input_file=(名前, bytes) はバックアップに証跡として一緒に保存する。
    variant は variant_check_section の結果。「一緒に反映」は楽天の同じ商品へのPATCHにまとめ、
    「あとで決める」は反映のあとで控えに入れる。
    """
    variant = variant or {"apply": [], "later": [], "keep": [], "problems": [], "rows": []}
    include_unchanged = True     # 全件更新（選ばせない）
    files, mall_n, ne_n = build_output_files(result_df, include_unchanged, free_shipping)
    if input_file:
        files = {**files, f"input_{input_file[0]}": input_file[1]}
    if variant["rows"]:
        files = {**files, "variant_check.csv": ex.detail_csv(pd.DataFrame(variant["rows"]))}

    avail = _api_available()
    systems = {name for name, ok in avail.items() if ok}
    tasks, notes = apply.build_tasks(result_df, sku_table, include_unchanged, systems,
                                     kubun_map=_kubun_map())
    if "rakuten" in systems and variant["apply"]:
        tasks["rakuten_price"] = vc.merge_rakuten_tasks(
            tasks.get("rakuten_price"), vc.to_rakuten_tasks(variant["apply"]))
    n = apply.task_counts(tasks)

    st.divider()
    st.markdown("#### 🚀 反映（楽天・Yahoo・ネクストエンジン）")
    c1, c2, c3 = st.columns(3)
    c1.metric("🟢 NE 売価・原価", f"{n['ne']}件",
              help="価格が変わらない行も、原価を更新するため含みます")
    c2.metric("🔴 楽天 販売価格", f"{n['rakuten']}商品",
              help=f"SKU合計 {n['rakuten_sku']}件。商品管理番号ごとに更新します")
    c3.metric("🟡 Yahoo 販売価格", f"{n['yahoo']}件",
              help="親コード単位。更新後に全反映予約を1回呼びます")

    for name, ok in avail.items():
        if not ok:
            st.warning(f"⚠️ {_SYSTEM_LABELS[name]} はAPIが未設定のため**反映されません**。"
                       "反映後のバックアップに入っているCSVから手動で反映してください。")
    if free_shipping:
        st.warning("⚠️ 直送タブの**送料無料フラグはAPIでは設定できません**（価格のみ反映）。"
                   "送料設定はバックアップのCSVか、モールの管理画面で別途反映してください。")
    if notes["rakuten_missing"]:
        st.warning(f"🔴 楽天SKU番号が分からない {len(notes['rakuten_missing'])}件 は反映されません: "
                   + "、".join(notes["rakuten_missing"][:10])
                   + (" …" if len(notes["rakuten_missing"]) > 10 else "")
                   + "　→ 📡「楽天から現在価格を取得」を押すとSKU番号も取得されます。")
    if notes["yahoo_juchu_hacchu"]:
        st.info(f"🟡 NEの商品区分が受注発注の {len(notes['yahoo_juchu_hacchu'])}件 は、"
                f"{yahoo_scope.REASON}（Yahoo価格を送りません）: "
                + "、".join(notes["yahoo_juchu_hacchu"][:10])
                + (" …" if len(notes["yahoo_juchu_hacchu"]) > 10 else ""))
    if notes["ne_skipped"]:
        st.warning(f"🟢 売価か原価が空のため NE に送れない {len(notes['ne_skipped'])}件: "
                   + "、".join(notes["ne_skipped"][:10]))

    # 課金されるのはNEだけ（無料枠1000回/月）。楽天・Yahooは呼び出し回数での課金は無い。
    # 反映を押す前に今月の残枠と今回の消費見込みが見えるようにしておく。
    est = ne_goods.call_estimate(n["ne"])
    with st.expander(f"💳 NE APIの使用量（今回の反映で約 {est}回 使います）", expanded=False):
        st.caption(f"呼び出し回数で課金されるのはネクストエンジンだけです（無料枠1000回/月）。"
                   f"楽天・Yahooは回数での課金がありません。内訳は「商品コードの存在確認"
                   f" {max(-(-n['ne'] // ne_goods.SEARCH_CHUNK), 0)}回"
                   f"（{ne_goods.SEARCH_CHUNK}件ずつ一括で照会）＋ アップロード1回"
                   f" ＋ 完了待ち数回」。件数が増えても呼び出し回数はほとんど増えません。")
        ne_usage.render(compact=True)

    blockers = []
    if not systems:
        blockers.append("楽天・Yahoo・NEのいずれもAPIが未設定です。反映できません。")
    if not any(n[k] for k in ("ne", "rakuten", "yahoo")):
        blockers.append("反映する対象が0件です。")
    blockers.extend(f"同じページで改定されないSKU — {p}" for p in variant["problems"])
    for b in blockers:
        st.error("🛑 " + b)

    done = st.session_state.get(key_prefix + "_api_result")
    label = "✅ 確定して反映（本番データを更新）" if not done else "🔁 もう一度 確定して反映"
    if st.button(label, key=key_prefix + "_apply", type="primary", disabled=bool(blockers)):
        _run_api(tasks, key_prefix, tab_label, files)
        _remember_variant_later(variant["later"], key_prefix, tab_label)
        _check_page_text(tasks, result_df, variant, key_prefix)
        st.rerun()
    vc_state = st.session_state.get(key_prefix + "_vc_later")
    if vc_state:
        if vc_state.get("err"):
            st.error("⚠️ " + vc_state["err"])
        else:
            st.info(f"🧩 同じページで改定されないSKUのうち「{vc.LATER}」の {vc_state['n']}件 を"
                    "提案価格で「⏳ 反映できていない処理」に控えました。提案価格でよければ再実行、"
                    "据え置くなら理由を書いて取り下げてください（残っていると翌日の点検で赤になります）。")
    if not done:
        st.caption("押すと、上の表の内容で**本番データ（楽天・Yahoo・ネクストエンジン）を直接更新**し、"
                   "そのままDriveにバックアップします。CSVのアップロード作業は不要です。")

    _show_api_result(key_prefix, tab_label, files)


def _run_api(tasks, key_prefix, tab_label, files, retry_id=None):
    """APIを実行し、結果・失敗分をセッションに残してからDriveへバックアップする。

    失敗分はDriveにも控える（retry_id は再実行のとき、前回の控えのid）。CSVを
    アップし直して「確定して反映」を押すと、先に反映済みの価格を元にもう一段
    値上げしてしまうので、やり直しは必ず控えからの再実行で行う。
    """
    total = ((1 if tasks.get("ne_price") else 0) + len(tasks.get("rakuten_price") or [])
             + (1 if tasks.get("yahoo_price") else 0))
    bar = st.progress(0.0, text="反映中…")
    done = {"n": 0}

    def on_step(message):
        done["n"] += 1
        bar.progress(min(done["n"] / max(total, 1), 1.0), text=message)

    try:
        results, failed = apply.execute(tasks, on_step=on_step)
    except Exception as e:  # noqa: BLE001（想定外でも画面を壊さず結果として見せる）
        results = [{"ステップ": "実行", "対象": "-", "状態": "失敗",
                    "メッセージ": f"実行中に想定外のエラー: {e}"}]
        failed = {k: v for k, v in tasks.items() if v}
    try:
        ne_usage.flush()
    except Exception:  # noqa: BLE001
        pass

    if retry_id:
        retry_err = pending_retry_ui.settle(retry_id, failed, results)
        if not failed:
            retry_id = None
    else:
        retry_id, retry_err = pending_retry_ui.remember("pricing", failed, tab_label)
    st.session_state[key_prefix + "_api_result"] = {
        "results": results, "failed": failed, "retry_id": retry_id, "retry_err": retry_err}

    # 反映が終わったらバックアップ。実際に反映した内容（入力CSV・出力CSV・実行結果）を
    # ひとまとめにしてDriveへ残す。失敗した反映も含めて「何をやったか」を記録する。
    bar.progress(1.0, text="Driveにバックアップ中…")
    _save_backup(key_prefix, tab_label, files, results=results)
    bar.empty()


def _check_page_text(tasks, result_df, variant, key_prefix):
    """反映のあと、楽天の商品ページに文字で書いた金額（選択肢の「(+N円)」・旧価格など）が
    新しい価格と食い違っていないかを見る。見ることの中身は lib/pricing/page_text_check が正本。

    価格はAPIで変わっても、選択肢名や説明文の金額は文字なので誰も直さない
    （nowo0017 で選択肢の差額が値上げ前のまま5週間残った）。AIは使わないのでトークンはかからない。
    読めなかった商品は「判定できず」として出す（合っていることにしない）。"""
    olds = {}
    for r in _revised_singles(result_df).values():
        olds.setdefault(str(r["商品管理番号"]).lower(), set()).add(r.get("旧価格"))
    for r in (variant or {}).get("rows") or []:
        olds.setdefault(str(r.get("商品管理番号")).lower(), set()).add(r.get("現販売価格"))
    findings, n_images = [], 0
    for t in tasks.get("rakuten_price") or []:
        mn = str(t["商品管理番号"])
        try:
            item = rakuten_price._get_item(mn)
        except Exception as e:  # noqa: BLE001
            findings.append({"商品管理番号": mn, "種類": ptc.UNKNOWN, "場所": "-", "書いてある文": "",
                             "書いてある金額": None, "実際": None, "メモ": f"楽天から読めなかった（{e}）"})
            continue
        old = [calc.to_number(p) for p in olds.get(mn.lower(), ()) if calc.to_number(p)]
        findings += ptc.check_item(item, old_prices=old)
        n_images += ptc.image_estimate(item)["画像の枚数"]
    st.session_state[key_prefix + "_page_text"] = {
        "findings": findings, "n_items": len(tasks.get("rakuten_price") or []), "n_images": n_images}


def _show_page_text(key_prefix):
    state = st.session_state.get(key_prefix + "_page_text")
    if not state:
        return
    st.markdown("##### 🔎 商品ページに書いた金額の確認（楽天）")
    if state["findings"]:
        st.error(f"🛑 文字で書いた金額が新しい価格と合っていない、または確かめられなかった箇所が "
                 f"{len(state['findings'])}件 あります。選択肢名・商品名・説明文を直してください。")
        st.dataframe(pd.DataFrame(state["findings"]), use_container_width=True, hide_index=True)
    else:
        st.success(f"✅ 反映した {state['n_items']}商品で、選択肢の差額・旧価格・商品名などの金額に"
                   "食い違いはありませんでした。")
    st.caption(f"画像の中の文字は見ていません（{state['n_images']}枚。読むにはAIが要り、"
               f"約{state['n_images'] * ptc.TOKENS_PER_IMAGE:,}トークンの目安）。"
               "第1画像などに金額を入れている商品は、ページを開いて確かめてください。")


def _remember_variant_later(later_rows, key_prefix, tab_label):
    """「あとで決める」の取り残しSKUを、提案価格の楽天タスクとして控えに入れる。
    控えの再実行＝提案価格で反映、取り下げ（理由必須）＝据え置き。滞留は翌日の点検で赤になる。"""
    st.session_state.pop(key_prefix + "_vc_later", None)
    if not later_rows:
        return
    tasks = {"rakuten_price": vc.to_rakuten_tasks(later_rows)}
    label = (f"{tab_label}：同じページで改定されなかったSKU（判断待ち。"
             "再実行＝提案価格で反映／据え置くなら理由を書いて取り下げ）")
    _id, err = pending_retry_ui.remember("pricing", tasks, label)
    st.session_state[key_prefix + "_vc_later"] = {"n": len(later_rows), "err": err}


def _save_backup(key_prefix, tab_label, files, results=None):
    """反映した内容をDriveの「価格改定履歴」へ版数付きで保存する。
    保存結果はセッションに残す（rerunしても表示が消えないように）。"""
    saved = dict(files)
    if results is not None:
        saved["api_result.csv"] = ex.detail_csv(pd.DataFrame(results))
    run_name, url, err = "", "", ""
    try:
        run_name, run_id = masters.save_run_to_drive(saved, tab_label, product_folder)
        url = masters.folder_url(run_id)
        st.session_state.pop("_pricing_hist", None)          # 履歴フォルダのキャッシュを破棄
    except Exception as e:  # noqa: BLE001
        err = str(e)
    st.session_state[key_prefix + "_backup"] = {"run": run_name, "url": url, "err": err}


def _show_api_result(key_prefix, tab_label, files):
    """反映結果（行×ステップ）＋失敗分の再実行＋バックアップへのリンク。"""
    state = st.session_state.get(key_prefix + "_api_result")
    if not state:
        return
    results, failed = state["results"], state["failed"]
    n_ok, n_ng, n_skip = apply.summarize(results)

    st.markdown("##### 反映結果")
    c1, c2, c3 = st.columns(3)
    c1.metric("成功", f"{n_ok}件")
    c2.metric("失敗", f"{n_ng}件")
    c3.metric("スキップ", f"{n_skip}件")
    st.dataframe(pd.DataFrame(results), use_container_width=True, hide_index=True)
    st.caption("表示は**直近の実行分**です（再実行するとこの表は入れ替わります）。"
               "各実行の結果はバックアップに `api_result.csv` として1回ぶんずつ残ります。")

    if state.get("retry_err"):
        st.error("⚠️ " + state["retry_err"])
    if apply.has_auth_error(results):
        st.error("🔑 認証切れが含まれています。「📥 入荷登録」ページの🔐から"
                 "ネクストエンジン／Yahooを再認可してから、下の「失敗した分だけ再実行」を押してください。")
        st.caption("失敗した分は控えてあります。再認可で画面を離れても、このページの上のほうに出る"
                   "「⏳ 反映できていない処理」から再実行できます。"
                   "**CSVをアップし直して「確定して反映」は押さないでください**（価格が二重に上がります）。")

    if failed:
        n_failed = (len(failed.get("ne_price") or []) + len(failed.get("rakuten_price") or [])
                    + len(failed.get("yahoo_price") or {}))
        if st.button(f"🔁 失敗した分だけ再実行（{n_failed}件）", key=f"{key_prefix}_api_retry"):
            _run_api(failed, key_prefix, tab_label, files, retry_id=state.get("retry_id"))
            st.rerun()
    elif n_ng == 0 and n_skip == 0:
        st.success("✅ すべて反映しました。CSVのアップロードは不要です。")
    elif n_ng == 0:
        st.warning("⚠️ API処理は完了しましたが、Yahoo未登録の対象外商品があります。"
                   "上のスキップ内容を確認してください。")

    _show_page_text(key_prefix)

    backup = st.session_state.get(key_prefix + "_backup") or {}
    if backup.get("err"):
        st.error(f"⚠️ Driveへのバックアップに失敗しました: {backup['err']}　"
                 "反映自体は上の表のとおりです。")
    elif backup.get("url"):
        st.link_button(f"📁 このバックアップを開く（{backup['run']}）", backup["url"])


def input_file_of(uploaded, prefill=None, prefill_name="サイズ変更引き継ぎ.csv"):
    """バックアップ用の入力CSV（名前, bytes）。アップロードが無ければ引き継ぎ内容をCSV化。"""
    if uploaded is not None:
        return (uploaded.name, uploaded.getvalue())
    if prefill is not None:
        return (prefill_name, prefill.to_csv(index=False).encode("utf-8-sig"))
    return None


def result_section(rows, key_prefix, tab_label, input_file=None, free_shipping=False):
    """結果テーブル＋警告フィルタ＋「確定して反映」一式。"""
    df = pd.DataFrame(rows)
    # 警告は見つけやすいように商品名の直後に置く
    lead = ["商品コード", "商品名", "警告"]
    df = df[lead + [c for c in df.columns if c not in lead]]

    ng = df[df["警告"].astype(str) != ""]
    only_warn = False
    if len(ng):
        c1, c2 = st.columns([2, 3])
        c1.warning(f"⚠️ 警告あり {len(ng)}件")
        only_warn = c2.checkbox(f"⚠️ 警告のある行だけ表示（{len(ng)}件）",
                                key=f"{key_prefix}_only_warn")
    df_show = ng if only_warn else df
    editable_result(df_show, key_prefix)
    if only_warn:
        st.caption("※表示を絞っているだけで、集計・CSVには全行が含まれます。")

    # 集計・CSVは常に全行ベース（手修正はoverrides経由で全行に反映済み）
    up = df[df["新販売価格"].notna() & (df["新販売価格"] > df["現販売価格"])]
    down = df[df["新販売価格"].notna() & (df["新販売価格"] < df["現販売価格"])]
    keep = df[df["新販売価格"] == df["現販売価格"]]
    c1, c2, c3, c4 = st.columns(4)
    c1.metric("値上げ", f"{len(up)}件")
    c2.metric("値下げ", f"{len(down)}件")
    c3.metric("変わらず", f"{len(keep)}件")
    c4.metric("計算不可・要確認", f"{len(df) - len(up) - len(down) - len(keep)}件")
    variant = variant_check_section(df, key_prefix)
    confirm_and_apply(df, key_prefix, tab_label,
                      input_file=input_file, free_shipping=free_shipping, variant=variant)


# ══ タブ ════════════════════════════════════════════════════
# ※梱包サイズ変更タブは「📥 入荷登録」ページへ移設（判定ロジックはlib/pricingを共用）
tab1, tab2 = st.tabs(["📦 納品価格変更", "🚛 直送価格＆送料変更"])

# ── タブ1: 納品価格変更（本流） ─────────────────────────────
with tab1:
    st.markdown("##### 入力CSV: **JAN（またはNE商品コード）・新下代** ＋ 任意列（指定価格／値上げ率／項目1）")
    st.caption("アップした商品はすべて「目標利益率価格」と「値上げ率価格（現販売価格×新下代÷旧下代・送料は含めない）」の"
               "**高い方**に設定します（下代が値下げなら価格も下がり得ます。目標利益率は必ず確保）。"
               "目標利益率価格の計算では、3980円未満はお客様負担の送料（宅配880円/メール350円）を考慮します。"
               "旧下代はNE商品マスタの原価を使います。")

    up1 = st.file_uploader("価格変更の入力CSV", type=["csv"], key="t1_upload")
    in_df = None
    if up1 is not None:
        try:
            in_df = csv_import.read_csv_auto(up1.getvalue())
        except Exception as e:  # noqa: BLE001
            st.error(f"CSVの読込に失敗: {e}")

    if in_df is not None:
        in_df = _drop_blank_rows(in_df)
        c_jan = pipeline.pick_col(in_df, "JANコード", "JAN", "jan")
        c_code = pipeline.pick_col(in_df, "商品コード")
        c_cost = pipeline.pick_col(in_df, "新下代", "下代", "仕入価格", "納品価格", "新仕入")
        c_fixed = pipeline.pick_col(in_df, "指定価格")
        c_pct = pipeline.pick_col(in_df, "値上げ率")
        c_size = pipeline.pick_col(in_df, "新項目1", "項目1", "新サイズ")
        if not c_jan and not c_code:
            st.error(f"JAN列（または商品コード列）が見つかりません。実際の列: {list(in_df.columns)}")
        elif not c_cost:
            st.error(f"新下代の列が見つかりません（新下代／下代／仕入価格）。実際の列: {list(in_df.columns)}")
        else:
            st.caption(f"列の割り当て: JAN={c_jan or '－'} / 商品コード={c_code or '－'} / 新下代={c_cost}"
                       f" / 指定価格={c_fixed or '－'} / 値上げ率={c_pct or '－'} / 項目1上書き={c_size or '－'}")
            jan_map, code_info = get_master_lookup()
            matched = []
            if jan_map is not None:
                matched, unmatched = pipeline.match_input(in_df, c_code, c_jan, jan_map, code_info)
                show_unmatched(unmatched)
            if matched:
                cur_prices = rakuten_price_controls(matched, "t1")
                matched = exclude_not_on_rakuten(matched, cur_prices)
            if matched:
                rows = pipeline.build_price_rows(
                    matched, c_cost, cost_table, params, mode="normal",
                    c_fixed=c_fixed, c_pct=c_pct, c_size=c_size,
                    overrides=st.session_state.get("t1_result_overrides"),
                    cur_prices=cur_prices)
                result_section(rows, "t1_result", "納品価格変更",
                               input_file=input_file_of(up1))

# ── タブ2: 直送価格＆送料変更 ───────────────────────────────
with tab2:
    st.markdown("##### 入力CSV: **JAN（またはNE商品コード）・新下代・送料**")
    st.caption("直送品は**送料込みの販売価格**を設定します（3980円未満でも送料込み）。"
               "送料は入力CSVの値を使い、資材は不要（送料・資材マスタは参照しません）。"
               "楽天・YahooのCSVには**送料無料フラグ**が付きます。価格ルールは納品価格変更と同じです。")
    up2 = st.file_uploader("直送価格変更の入力CSV", type=["csv"], key="t2_upload")
    if up2 is not None:
        try:
            in_df2 = csv_import.read_csv_auto(up2.getvalue())
        except Exception as e:  # noqa: BLE001
            st.error(f"CSVの読込に失敗: {e}")
            in_df2 = None
        if in_df2 is not None:
            in_df2 = _drop_blank_rows(in_df2)
            c_jan = pipeline.pick_col(in_df2, "JANコード", "JAN", "jan")
            c_code = pipeline.pick_col(in_df2, "商品コード")
            c_cost = pipeline.pick_col(in_df2, "新下代", "下代", "仕入価格")
            c_ship = pipeline.pick_col(in_df2, "送料", "新送料")
            c_fixed = pipeline.pick_col(in_df2, "指定価格")
            c_pct = pipeline.pick_col(in_df2, "値上げ率")
            if not c_jan and not c_code:
                st.error(f"JAN列（または商品コード列）が見つかりません。実際の列: {list(in_df2.columns)}")
            elif not c_cost or not c_ship:
                st.error(f"新下代・送料の列が必要です。実際の列: {list(in_df2.columns)}")
            else:
                jan_map, code_info = get_master_lookup()
                matched = []
                if jan_map is not None:
                    matched, unmatched = pipeline.match_input(in_df2, c_code, c_jan, jan_map, code_info)
                    show_unmatched(unmatched)
                if matched:
                    cur_prices = rakuten_price_controls(matched, "t2")
                    matched = exclude_not_on_rakuten(matched, cur_prices)
                if matched:
                    rows = pipeline.build_price_rows(
                        matched, c_cost, {}, params, mode="direct",  # 送料・資材マスタは参照しない
                        c_fixed=c_fixed, c_pct=c_pct, c_ship=c_ship,
                        overrides=st.session_state.get("t2_result_overrides"),
                        cur_prices=cur_prices)
                    result_section(rows, "t2_result", "直送価格送料変更",
                                   input_file=input_file_of(up2), free_shipping=True)

