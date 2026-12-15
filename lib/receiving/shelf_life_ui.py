# -*- coding: utf-8 -*-
"""
入荷登録ページの「🍜 賞味期限商品登録」「📅 賞味期限チェック（月次）」の画面。
決まり・判定・保存は lib/receiving/shelf_life.py（ここには画面だけを書く）。
"""
import datetime as dt
import html as _h

import pandas as pd
import streamlit as st

from lib.receiving import shelf_life as sl

MODE_ARRIVAL = "🍜 賞味期限商品登録"
MODE_CHECK = "📅 賞味期限チェック（月次）"

_CK_ITEMS = "_sl_items"
_ZONE_BG = {sl.ZONE_TOO_SHORT: "rgba(255,70,70,.22)", sl.ZONE_IN_HOUSE: "rgba(255,150,0,.22)",
            sl.ZONE_PUSH: "rgba(255,210,0,.25)", sl.ZONE_TO_SINGLE: "rgba(0,120,255,.18)",
            sl.ARRIVAL_SHORT: "rgba(255,70,70,.22)", sl.ARRIVAL_OK: "rgba(0,180,80,.18)"}


def _user():
    from lib import auth
    return st.session_state.get(getattr(auth, "_USER_KEY", "auth_user"), "") or ""


def _store(folder_id):
    return sl.DriveStore(folder_id)


_CK_FILES = "_sl_files"


def _load(store, name, columns):
    """Driveから読む（表を1マス直すたびにDriveへ行かないよう、書くまではセッションに持つ）。
    読めないときは止める（空のまま進めると記録が無いように見えるため）。"""
    ck = st.session_state.setdefault(_CK_FILES, {})
    if name in ck:
        return ck[name]
    try:
        df = sl.read_csv(store, name, columns)
    except Exception as e:  # noqa: BLE001
        st.error(f"⛔ Driveの {name} を読めませんでした。時間をおいて開き直してください。（{e}）")
        st.stop()
    ck[name] = df
    return df


def _append(store, name, columns, rows):
    """追記して、次に読むときはDriveから取り直す。"""
    st.session_state.setdefault(_CK_FILES, {}).pop(name, None)
    n = sl.append_rows(store, name, columns, rows)
    st.session_state[_CK_FILES].pop(name, None)
    return n


def _items(store, ne_df):
    """対象商品（コード→{商品名, 種別, 単品移行先}）。商品名はNEマスタを優先。"""
    if _CK_ITEMS not in st.session_state:
        st.session_state[_CK_ITEMS] = True
    act = sl.active_items(_load(store, sl.ITEMS_FILE, sl.ITEM_COLUMNS))
    ne_names = {}
    if ne_df is not None and "商品コード" in ne_df.columns and "商品名" in ne_df.columns:
        sub = ne_df[ne_df["商品コード"].astype(str).isin(set(act["商品コード"]))]
        ne_names = dict(zip(sub["商品コード"].astype(str), sub["商品名"].astype(str)))
    out = {}
    for _, r in act.iterrows():
        code = str(r["商品コード"])
        out[code] = {"商品名": ne_names.get(code) or str(r["商品名"]), "種別": str(r["種別"]),
                     "単品移行先": str(r["単品移行先"])}
    return out


def _label(code, items):
    return f"{code} {items.get(code, {}).get('商品名', '')}".strip()


def _code_of(label):
    return str(label or "").split(" ")[0].strip()


def _table(rows, cols, color_col=None):
    """横スクロールしない表（セル内で折り返す）。cols: [(キー, 見出し, 幅)]"""
    th = "".join(f'<th style="width:{w};text-align:left;padding:6px 8px;'
                 f'border-bottom:2px solid rgba(128,128,128,.45);">{_h.escape(t)}</th>'
                 for _k, t, w in cols)
    trs = []
    for r in rows:
        tds = []
        for k, _t, _w in cols:
            v = r.get(k)
            v = "" if v is None else str(v)
            style = ("padding:6px 8px;border-bottom:1px solid rgba(128,128,128,.25);"
                     "word-break:break-word;vertical-align:top;")
            if k == color_col and v in _ZONE_BG:
                style += f"background:{_ZONE_BG[v]};font-weight:600;"
            tds.append(f'<td style="{style}">{_h.escape(v)}</td>')
        trs.append("<tr>" + "".join(tds) + "</tr>")
    st.markdown('<div style="width:100%;overflow-x:hidden;"><table style="width:100%;'
                'table-layout:fixed;border-collapse:collapse;font-size:0.9rem;">'
                f'<thead><tr>{th}</tr></thead><tbody>{"".join(trs)}</tbody></table></div>',
                unsafe_allow_html=True)


# ══ 対象商品の設定 ═══════════════════════════════════════════

def _old_sheet_import(store):
    """記録がまだ1件も無いときだけ、旧「賞味期限管理」シートから取り込む道を出す。"""
    arr = _load(store, sl.ARRIVALS_FILE, sl.ARRIVAL_COLUMNS)
    chk = _load(store, sl.CHECKS_FILE, sl.CHECK_COLUMNS)
    if not arr.empty or not chk.empty:
        return
    with st.expander("📥 旧「賞味期限管理」シートの記録を取り込む（最初の1回だけ）", expanded=True):
        st.caption("まだ記録が1件もありません。旧シートのURLを貼ると、「入荷チェック」と"
                   "「賞味期限チェック」の2枚を読み、区分を今の決まりで付け直して取り込みます。"
                   "前回の月次チェックの数が、次のチェックの「見込み」になります。")
        url = st.text_input("旧シートのURL", key="sl_import_url")
        if st.button("読み込んで取り込む", key="sl_import_btn", disabled=not url.strip()):
            import io as _io
            import urllib.request
            try:
                dfs = [pd.read_csv(_io.BytesIO(urllib.request.urlopen(
                    sl.old_sheet_csv_url(url, t), timeout=30).read()), dtype=str)
                    for t in sl.OLD_SHEET_TABS]
                a_rows, c_rows = sl.import_rows(*dfs)
                if not a_rows and not c_rows:
                    raise ValueError("読める行が1行もありませんでした（シートの共有設定かタブ名を確認）")
                if a_rows:
                    _append(store, sl.ARRIVALS_FILE, sl.ARRIVAL_COLUMNS, a_rows)
                if c_rows:
                    _append(store, sl.CHECKS_FILE, sl.CHECK_COLUMNS, c_rows)
            except Exception as e:  # noqa: BLE001
                st.error(f"取り込めませんでした: {e}")
            else:
                diff = sum("旧シートの区分" in r["備考"] for r in c_rows)
                st.session_state["_sl_import_done"] = (
                    f"入荷記録 {len(a_rows)}件・チェック {len(c_rows)}行"
                    f"（{len({r['チェックID'] for r in c_rows})}回分）を取り込みました。"
                    f"区分が旧シートと違った行: {diff}")
                st.session_state.pop(_CHK, None)
                st.rerun()


def _items_admin(store, items):
    done = st.session_state.pop("_sl_import_done", None)
    if done:
        st.success(done)
    _old_sheet_import(store)
    with st.expander(f"⚙️ 賞味期限を管理する商品（{len(items)}件）", expanded=False):
        st.caption("ここに載っている商品だけが登録・チェックの対象です。贈答用は、箱を分解したときに"
                   "何が何個になるかを「単品移行先」に書きます（例: menk0001-01×4/menk0001-04×2）。"
                   "変更は行を足して記録し、元の設定は消しません。")
        base = pd.DataFrame([{"商品コード": c, "種別": v["種別"], "単品移行先": v["単品移行先"],
                              "商品名": v["商品名"], "対象": True} for c, v in items.items()])
        ed = st.data_editor(
            base, key="sl_items_editor", num_rows="dynamic", hide_index=True,
            width="stretch",
            column_config={
                "商品コード": st.column_config.TextColumn(width="small", required=True),
                "種別": st.column_config.SelectboxColumn(options=list(sl.KINDS), required=True,
                                                       width="small"),
                "単品移行先": st.column_config.TextColumn(width="medium"),
                "商品名": st.column_config.TextColumn(width="large"),
                "対象": st.column_config.CheckboxColumn(width="small",
                                                      help="外すと対象から外れる（記録は残る）"),
            })
        if st.button("💾 対象商品の設定を保存", key="sl_items_save"):
            now = dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            rows, errs = [], []
            for _, r in ed.iterrows():
                code = str(r.get("商品コード") or "").strip()
                if not code:
                    continue
                kind = str(r.get("種別") or "")
                split = str(r.get("単品移行先") or "").strip()
                if kind == sl.KIND_GIFT and not sl.parse_split(split):
                    errs.append(f"{code}: 贈答用は単品移行先を「コード×個数」で書いてください")
                old = items.get(code)
                new = {"商品名": str(r.get("商品名") or ""), "種別": kind, "単品移行先": split,
                       "有効": "1" if bool(r.get("対象")) else "0"}
                if old and old["種別"] == kind and old["単品移行先"] == split \
                        and old["商品名"] == new["商品名"] and new["有効"] == "1":
                    continue
                rows.append({"商品コード": code, **new, "更新日時": now, "更新者": _user()})
            for code in set(items) - {str(c).strip() for c in ed["商品コード"]}:
                rows.append({"商品コード": code, **items[code], "有効": "0",
                             "更新日時": now, "更新者": _user()})
            if errs:
                st.error("\n".join(errs))
            elif not rows:
                st.info("変更はありません。")
            else:
                cur = _load(store, sl.ITEMS_FILE, sl.ITEM_COLUMNS)
                if cur.empty:      # 初回は既定の対象商品も一緒に記録しておく
                    rows = sl.default_items_df().assign(更新日時=now).to_dict("records") + rows
                _append(store, sl.ITEMS_FILE, sl.ITEM_COLUMNS, rows)
                st.session_state.pop(_CK_ITEMS, None)
                st.success("保存しました。")
                st.rerun()


# ══ 賞味期限商品登録（入荷のとき） ═══════════════════════════════

_REG = "_sl_reg_rows"
_REG_VER = "_sl_reg_ver"
# 表に渡す元データ（_REG）と、表で直したあとの結果（_REG_EDITED）は分けて持つ。
# 直した結果を同じ表の元データに戻すと、Streamlitが編集を捨ててしまい入力が消える。
_REG_EDITED = "_sl_reg_edited"


_REG_COLS = ("商品", "発注数", "賞味期限", "OK", "NG", "備考")
_REG_NG_COLS = ("商品", "賞味期限", "発注数", "実数", "理由", "備考")
_REG_NG_VALS = "_sl_reg_ng_vals"   # NGの行・発注に無い行に入れた実数・理由・備考 {行番号: {...}}


def _empty_reg():
    return pd.DataFrame({"商品": pd.Series(dtype=str), "発注数": pd.Series(dtype="Int64"),
                         "賞味期限": pd.Series(dtype="datetime64[ns]"),
                         "OK": pd.Series(dtype=bool), "NG": pd.Series(dtype=bool),
                         "備考": pd.Series(dtype=str)})


def _reg_rows(add):
    """add: [{"code", "発注数"}] → 入荷の表に足す行。"""
    return pd.DataFrame([{"商品": a["label"], "発注数": a["発注数"], "賞味期限": pd.NaT,
                          "OK": False, "NG": False, "備考": ""} for a in add],
                        columns=list(_REG_COLS))


def _on_scan(items, jan_lookup):
    jan = str(st.session_state.get("sl_scan") or "").strip()
    st.session_state["sl_scan"] = ""
    if not jan:
        return
    hit = jan_lookup.get(jan)
    if not hit:
        st.session_state["_sl_scan_msg"] = ("error", f"JAN {jan} は商品マスタにありません。")
        return
    code = hit["商品コード"]
    if code not in items:
        st.session_state["_sl_scan_msg"] = (
            "warning", f"{code} {hit.get('商品名', '')} は賞味期限を管理する商品に入っていません。"
                       "対象にするなら下の「⚙️ 賞味期限を管理する商品」に足してください。")
        return
    df = st.session_state.get(_REG_EDITED, st.session_state.get(_REG, _empty_reg()))
    df = pd.concat([df, _reg_rows([{"label": _label(code, items), "発注数": pd.NA}])],
                   ignore_index=True).astype({"発注数": "Int64", "OK": bool, "NG": bool})
    st.session_state[_REG] = df
    st.session_state.pop(_REG_EDITED, None)
    st.session_state[_REG_VER] = st.session_state.get(_REG_VER, 0) + 1
    st.session_state["_sl_scan_msg"] = ("success", f"{_label(code, items)} を足しました。"
                                                   "下の表で賞味期限と、届いた数を入れてください。")


def _load_placeorder(order_no, items):
    """発注明細を読んで入力行に足す（NE API 1回）。"""
    try:
        res = _ne_call(sl.PLACEORDER_ROW_EP, sl.placeorder_params(order_no))
    except ValueError as e:
        st.session_state["_sl_po_msg"] = ("error", str(e))
        return
    except Exception as e:  # noqa: BLE001
        st.session_state["_sl_po_msg"] = ("error", f"NEの発注明細を読めませんでした: {e}")
        return
    ne_rows = res.get("data") or []
    if not ne_rows:
        st.session_state["_sl_po_msg"] = ("warning", f"発注番号 {order_no} の明細がNEにありません。番号を確かめてください。")
        return
    rows, other = sl.rows_from_placeorder(ne_rows, set(items))
    if not rows:
        st.session_state["_sl_po_msg"] = (
            "warning", f"発注番号 {order_no} に賞味期限を管理する商品はありません（{len(other)}商品は対象外）。")
        return
    df = st.session_state.get(_REG_EDITED, st.session_state.get(_REG, _empty_reg()))
    have = {_code_of(x) for x in df["商品"].dropna()} if len(df) else set()
    add = [r for r in rows if r["商品コード"] not in have]
    df = pd.concat([df, _reg_rows([{"label": _label(r["商品コード"], items), "発注数": r["数量"]}
                                   for r in add])],
                   ignore_index=True).astype({"発注数": "Int64", "OK": bool, "NG": bool})
    st.session_state[_REG] = df
    st.session_state.pop(_REG_EDITED, None)
    st.session_state[_REG_VER] = st.session_state.get(_REG_VER, 0) + 1
    note = (f"発注番号 {order_no} から{len(add)}商品を並べました。賞味期限を入れ、"
            "発注数どおり届いていればOK、違えばNGに✅を付けてください。")
    if other:
        note += f"（賞味期限の対象外 {len(other)}商品は除外）"
    st.session_state["_sl_po_msg"] = ("success", note)
    st.rerun()


def render_arrival(folder_id, ne_df, jan_lookup):
    store = _store(folder_id)
    items = _items(store, ne_df)
    st.caption("賞味期限のある商品を入荷したら、ここで賞味期限と届いた数を記録します。"
               "記録したロットは、月次の賞味期限チェックに自動で並びます。"
               "NEの入庫（仕入伝票）は、いつもどおりNEで行ってください（APIでは起票できないため）。")
    st.info("**① 発注番号を入れて「発注から読み込む」**（発注が無いときはJANをスキャン）\n\n"
            "② 箱を見て**賞味期限**を入れ、発注数どおり届いていれば「OK」、違えば「NG」に✅\n\n"
            "③ NGの行だけ、下に出る表で届いた数と理由を入れて「入荷を記録する」")
    st.info(f"入荷日から**{sl.ARRIVAL_MIN_MONTHS}か月以上**期限があれば「{sl.ARRIVAL_OK}」。"
            f"足りなければ「{sl.ARRIVAL_SHORT}」と出るので、メーカーに確認してください。"
            "先入れ先出しできるよう、期限の近いものを手前に置いてください。")

    c1, c2, c3 = st.columns([2, 2, 1.4], vertical_alignment="bottom")
    arrival = c1.date_input("入荷日", value=dt.date.today(), key="sl_arrival_date")
    order_no = c2.text_input("発注番号", key="sl_order_no", placeholder="例: 8172")
    if c3.button("📥 発注から読み込む", key="sl_po_btn", disabled=not str(order_no).strip(),
                 help="NEの発注明細から、この発注の賞味期限商品と発注数を並べます"):
        _load_placeorder(order_no, items)
    msg_po = st.session_state.pop("_sl_po_msg", None)
    if msg_po:
        getattr(st, msg_po[0])(msg_po[1])

    st.text_input("JANをスキャン（1回で1行増えます）", key="sl_scan",
                  on_change=_on_scan, args=(items, jan_lookup))
    msg = st.session_state.pop("_sl_scan_msg", None)
    if msg:
        getattr(st, msg[0])(msg[1])

    base = st.session_state.get(_REG, _empty_reg())
    if len(base) and st.button("✅ 全部 発注数どおり届いた", key="sl_reg_all_ok"):
        df = st.session_state.get(_REG_EDITED, base).copy()
        has = df["発注数"].notna()
        df.loc[has, "OK"] = True
        df.loc[has, "NG"] = False
        st.session_state[_REG] = df
        st.session_state.pop(_REG_EDITED, None)
        st.session_state[_REG_VER] = st.session_state.get(_REG_VER, 0) + 1
        st.rerun()
    ed = st.data_editor(
        base, key=f"sl_reg_editor_{st.session_state.get(_REG_VER, 0)}", num_rows="dynamic",
        hide_index=True, width="stretch", column_order=_REG_COLS, height=_height(len(base)),
        column_config={
            "商品": st.column_config.SelectboxColumn(
                options=[_label(c, items) for c in items], width="large", required=True,
                help="同じ商品で期限が2種類あったら、行を足して分ける（数は下の表で入れる）"),
            "発注数": st.column_config.NumberColumn(disabled=True, width="small",
                                                  help="NEの発注明細の数。JANで足した行は空欄"),
            "賞味期限": st.column_config.DateColumn(format="YYYY/MM/DD", width="small",
                                                  help="箱の表示を見て入れる（必須）"),
            "OK": st.column_config.CheckboxColumn("OK", width="small", help="発注数どおり届いた"),
            "NG": st.column_config.CheckboxColumn("NG", width="small", help="違う → 下の表で実数と理由"),
            "備考": st.column_config.TextColumn(width="small"),
        })
    st.session_state[_REG_EDITED] = ed

    # NGの行と、発注に無い行（JANで足した・期限違いで足した）だけ、届いた数を入れる表を出す
    vals = st.session_state.setdefault(_REG_NG_VALS, {})
    ng_idx = [i for i, r in ed.iterrows() if str(r.get("商品") or "").strip()
              and (bool(r.get("NG")) or pd.isna(r.get("発注数")))]
    if ng_idx:
        st.markdown("##### 届いた数を入れる行（NG・発注に無い行）")
        ng_base = pd.DataFrame([{"商品": ed.at[i, "商品"], "賞味期限": ed.at[i, "賞味期限"],
                                 "発注数": ed.at[i, "発注数"],
                                 "実数": vals.get(i, {}).get("実数"), "理由": vals.get(i, {}).get("理由"),
                                 "備考": vals.get(i, {}).get("備考", "")} for i in ng_idx],
                               index=ng_idx, columns=list(_REG_NG_COLS)).astype({"実数": "Int64", "発注数": "Int64"})
        ng_ed = st.data_editor(
            ng_base, key=f"sl_reg_ng_{st.session_state.get(_REG_VER, 0)}_{'-'.join(map(str, ng_idx))}",
            hide_index=True, width="stretch", column_order=_REG_NG_COLS, height=_height(len(ng_idx) - 1),
            column_config={
                "商品": st.column_config.TextColumn(disabled=True, width="large"),
                "賞味期限": st.column_config.DateColumn(format="YYYY/MM/DD", disabled=True, width="small"),
                "発注数": st.column_config.NumberColumn(disabled=True, width="small"),
                "実数": st.column_config.NumberColumn("届いた数", min_value=0, step=1, width="small"),
                "理由": st.column_config.SelectboxColumn(options=sl.ARRIVAL_DIFF_REASONS, width="medium",
                                                       help="発注数と違うときは必須（発注に無い行は不要）"),
                "備考": st.column_config.TextColumn(width="small", help="理由が「その他」なら必須"),
            })
        for i, r in ng_ed.iterrows():
            vals[i] = {"実数": r["実数"], "理由": r["理由"], "備考": r["備考"]}

    rows = []
    for i, r in ed.iterrows():
        if not str(r.get("商品") or "").strip():
            continue
        v = vals.get(i, {}) if i in ng_idx else {}
        rows.append({"商品コード": _code_of(r["商品"]), "賞味期限": r["賞味期限"],
                     "発注数": None if pd.isna(r["発注数"]) else int(r["発注数"]),
                     "OK": bool(r["OK"]) if pd.notna(r["OK"]) else False,
                     "NG": bool(r["NG"]) if pd.notna(r["NG"]) else False,
                     "実数": v.get("実数"), "理由": v.get("理由"),
                     "備考": " ".join(x for x in (str(r.get("備考") or "").strip(),
                                                  str(v.get("備考") or "").strip()) if x)})
    entries, problems, pending = sl.arrival_entries(rows)
    if pending:
        st.info(f"あと **{pending}行**。賞味期限を入れて、OKかNGに✅（発注に無い行は届いた数）を入れてください。")
    for p in problems:
        st.warning(p)

    preview = []
    for e in entries:
        days, verdict = sl.judge_arrival(arrival, e["賞味期限"])
        preview.append({"商品": _label(e["商品コード"], items), "数量": e["数量"],
                        "賞味期限": sl.fmt_date(e["賞味期限"]), "有効日数": f"{days}日", "判定": verdict})
    if preview:
        st.markdown("##### 記録する内容")
        _table(preview, [("商品", "商品", "44%"), ("数量", "数量", "8%"),
                         ("賞味期限", "賞味期限", "14%"), ("有効日数", "有効日数", "10%"),
                         ("判定", "判定", "24%")], color_col="判定")

    if st.button("💾 入荷を記録する", type="primary", key="sl_reg_save",
                 disabled=not (entries and not pending and not problems)):
        names = {c: v["商品名"] for c, v in items.items()}
        try:
            rows = sl.build_arrival_rows(entries, arrival, order_no, names, _user())
        except ValueError as e:
            st.error(str(e))
        else:
            try:
                _append(store, sl.ARRIVALS_FILE, sl.ARRIVAL_COLUMNS, rows)
            except Exception as e:  # noqa: BLE001
                st.error(f"⛔ Driveに保存できませんでした。入力はそのまま残っています。（{e}）")
            else:
                short = [r for r in rows if r["判定"] != sl.ARRIVAL_OK]
                st.session_state["_sl_reg_done"] = (len(rows), short)
                st.session_state[_REG] = _empty_reg()
                st.session_state.pop(_REG_EDITED, None)
                st.session_state.pop(_REG_NG_VALS, None)
                st.session_state[_REG_VER] = st.session_state.get(_REG_VER, 0) + 1
                st.rerun()
    done = st.session_state.pop("_sl_reg_done", None)
    if done:
        n, short = done
        st.success(f"{n}件を記録しました。")
        for r in short:
            st.error(f"⚠️ {r['商品コード']} {r['商品名']}：期限 {r['賞味期限']}（{r['有効日数']}日）"
                     f"→ {sl.ARRIVAL_SHORT}")

    _recent_arrivals(store, items)
    _items_admin(store, items)


def _recent_arrivals(store, items):
    arr = _load(store, sl.ARRIVALS_FILE, sl.ARRIVAL_COLUMNS)
    eff = sl.effective_arrivals(arr)
    st.markdown("#### 最近の入荷記録")
    if eff.empty:
        st.caption("まだ記録はありません。")
        return
    last = eff.iloc[::-1].head(15)
    _table([{**r, "商品": _label(r["商品コード"], items)} for r in last.to_dict("records")],
           [("入荷日", "入荷日", "12%"), ("発注番号", "発注番号", "10%"), ("商品", "商品", "38%"),
            ("数量", "数量", "7%"), ("賞味期限", "賞味期限", "12%"), ("判定", "判定", "21%")],
           color_col="判定")
    with st.expander("↩️ 入荷記録を取り消す（間違えて記録したとき）", expanded=False):
        opts = {f"{r['入荷日']} {r['商品コード']} ×{r['数量']} 期限{r['賞味期限']}（{r['ID']}）":
                r["ID"] for r in last.to_dict("records")}
        pick = st.selectbox("取り消す記録", list(opts), key="sl_cancel_pick")
        reason = st.text_input("理由", key="sl_cancel_reason")
        if st.button("取り消す", key="sl_cancel_btn"):
            try:
                row = sl.build_cancel_row(arr, opts[pick], reason, _user())
                _append(store, sl.ARRIVALS_FILE, sl.ARRIVAL_COLUMNS, [row])
            except Exception as e:  # noqa: BLE001
                st.error(str(e))
            else:
                st.success("取り消しました（元の記録は残し、取消の記録を足しました）。")
                st.rerun()


# ══ 賞味期限チェック（月次） ════════════════════════════════════
# 流れ: NEの今の在庫＋記録 → ロットごとの「あるべき数」→ 棚で合っていれば✅、違えば実数と理由
#       → 記録してNEに反映（在庫落とし・単品移行・数え直しの差）。人への依頼は無し。

_CHK = "_sl_chk_rows"          # 表の元データ（あるべき数から作る）
_CHK_EDITED = "_sl_chk_edited"  # 表の編集結果（全部合っているボタン用）
_CHK_VER = "_sl_chk_ver"
_NE_NOW = "_sl_ne_now"          # NEの今の在庫 {"stock": {code: 行}, "at": "HH:MM"}
_DONE = "_sl_chk_done"
_COLS = ("商品", "賞味期限", "あるべき", "OK", "NG", "備考")
_NG_COLS = ("商品", "賞味期限", "あるべき", "実数", "理由", "備考")
_NG_VALS = "_sl_ng_vals"        # NGの行に入れた実数・理由・備考 {行番号: {...}}
_ROW_H = 35


def _height(n):
    """表の高さ: 全行が見える高さ（スクロールさせない＝読み飛ばしを防ぐ）。"""
    return _ROW_H * (n + 2) + 3


def _ne_call(endpoint, params=None):
    from lib.ne_api import client as ne_client
    return ne_client.call(endpoint, params)


def _read_ne(items):
    from lib.ne_api import stock
    rows = stock.read(_ne_call, list(items))
    from zoneinfo import ZoneInfo          # Streamlit Cloud は世界標準時で動くので日本時間に直す
    now = dt.datetime.now(ZoneInfo("Asia/Tokyo"))
    st.session_state[_NE_NOW] = {"stock": rows, "at": now.strftime("%m/%d %H:%M")}


def _check_base(checks, arr, items, ne_rows):
    lots = sl.expected_lots(checks, arr, {c: v["単品移行先"] for c, v in items.items()})
    ne_stock = {c: int(float(r.get("stock_quantity") or 0)) for c, r in ne_rows.items()}
    should = sl.should_be_lots(lots, ne_stock, list(items))
    df = pd.DataFrame([{"商品": _label(r["商品コード"], items),
                        "賞味期限": pd.Timestamp(r["賞味期限"]) if r["賞味期限"] else pd.NaT,
                        "あるべき": r["あるべき"], "OK": False, "NG": False,
                        "備考": "" if r["賞味期限"] else sl.UNKNOWN_LOT}
                       for r in should], columns=list(_COLS))
    return df.astype({"あるべき": "Int64", "OK": bool, "NG": bool})


def _reset_check():
    for k in (_CHK, _CHK_EDITED, _NE_NOW, _NG_VALS):
        st.session_state.pop(k, None)
    st.session_state[_CHK_VER] = st.session_state.get(_CHK_VER, 0) + 1


def render_check(folder_id, ne_df):
    store = _store(folder_id)
    items = _items(store, ne_df)
    checks = _load(store, sl.CHECKS_FILE, sl.CHECK_COLUMNS)
    arr = _load(store, sl.ARRIVALS_FILE, sl.ARRIVAL_COLUMNS)

    st.caption("毎月1日〜5日に、棚にある賞味期限商品をロットごとに数えます。")
    st.info("**NEの今の在庫と入荷記録から「あるべき数」を出しています。**\n\n"
            "① 棚で数えて、合っていれば「OK」、違えば「NG」に✅（全部合っていれば下のボタン1つ）\n\n"
            "② NGの行だけ、下に出る表で「実数」と「理由」を入れる（破損・紛失・記録に無いロットなど）\n\n"
            "③ 「記録してNEに反映」を押す。期限の近いものの在庫落とし・単品移行と、数の違いはツールがNEに反映します。")
    for line in sl.rule_lines():
        st.markdown(f"- {line}")

    last = sl.latest_check(checks)
    if not last.empty:
        ld = sl.to_date(last.iloc[0]["チェック日"])
        st.caption(f"前回のチェック: {sl.fmt_date(ld)}（{(dt.date.today() - ld).days}日前）")
    check_date = st.date_input("チェック日", value=dt.date.today(), key="sl_check_date")

    if _NE_NOW not in st.session_state:
        try:
            with st.spinner("NEの今の在庫を読んでいます…"):
                _read_ne(items)
        except Exception as e:  # noqa: BLE001
            st.error(f"⛔ NEの在庫を読めませんでした。あるべき数が出せないので、少し待って開き直してください。（{e}）")
            st.stop()
    ne_now = st.session_state[_NE_NOW]
    missing = [c for c in items if c not in ne_now["stock"]]
    if missing:
        st.error("⛔ NEに見つからない商品コードがあります（あるべき数を出せません）: " + "、".join(missing))
    c1, c2 = st.columns([3, 2], vertical_alignment="center")
    c1.caption(f"NEの在庫: {ne_now['at']} 時点。先入れ先出しの前提で、売れた分は期限の古いロットから引いています。")
    if c2.button("🔄 NEの在庫を読み直す", key="sl_ne_reload",
                 help="入荷記録を足したあと・出荷が進んだあとに。入れた✅と実数は消えます"):
        _reset_check()
        st.rerun()

    if _CHK not in st.session_state:
        st.session_state[_CHK] = _check_base(checks, arr, items, ne_now["stock"])
    base = st.session_state[_CHK]
    if base.empty:
        st.success("NEにも記録にも、賞味期限商品の在庫はありません。数えるものはありません。")
    elif st.button("✅ 全部あるべき数のとおり", key="sl_all_ok"):
        df = st.session_state.get(_CHK_EDITED, base).copy()
        df["OK"] = True
        df["NG"] = False
        st.session_state[_CHK] = df
        st.session_state.pop(_CHK_EDITED, None)
        st.session_state[_CHK_VER] = st.session_state.get(_CHK_VER, 0) + 1
        st.rerun()

    ed = st.data_editor(
        base, key=f"sl_chk_editor_{st.session_state.get(_CHK_VER, 0)}",
        num_rows="dynamic", hide_index=True, width="stretch", column_order=_COLS,
        height=_height(len(base)),
        column_config={
            "商品": st.column_config.SelectboxColumn(
                options=[_label(c, items) for c in items], width="large", required=True,
                help="記録に無いロットを見つけたら、いちばん下に行を足す（数は下のNGの表で入れる）"),
            "賞味期限": st.column_config.DateColumn(format="YYYY/MM/DD", width="small",
                                                  help="空欄は「記録に無い分」。棚の表示を見て入れる"),
            "あるべき": st.column_config.NumberColumn(disabled=True, width="small",
                                                    help="NEの今の在庫を、記録のロットに割り振った数"),
            "OK": st.column_config.CheckboxColumn("OK", width="small", help="あるべき数と合っている"),
            "NG": st.column_config.CheckboxColumn("NG", width="small", help="違う → 下の表で実数と理由"),
            "備考": st.column_config.TextColumn(width="small"),
        })
    st.caption("賞味期限が空欄の行は「記録に無い分」（NEの在庫が記録より多い分）。棚で期限を見て入れてください。")
    st.session_state[_CHK_EDITED] = ed

    # NGの行（と、足したロット）だけ、実数と理由を入れる表を出す
    vals = st.session_state.setdefault(_NG_VALS, {})
    ng_idx = [i for i, r in ed.iterrows() if str(r.get("商品") or "").strip()
              and (bool(r.get("NG")) or pd.isna(r.get("あるべき")))]
    ng_ed = None
    if ng_idx:
        st.markdown("##### NGの行: 実数と理由を入れてください")
        ng_base = pd.DataFrame([{"商品": ed.at[i, "商品"], "賞味期限": ed.at[i, "賞味期限"],
                                 "あるべき": ed.at[i, "あるべき"],
                                 "実数": vals.get(i, {}).get("実数"), "理由": vals.get(i, {}).get("理由"),
                                 "備考": vals.get(i, {}).get("備考", "")} for i in ng_idx],
                               index=ng_idx, columns=list(_NG_COLS)).astype({"実数": "Int64", "あるべき": "Int64"})
        ng_ed = st.data_editor(
            ng_base, key=f"sl_ng_{st.session_state.get(_CHK_VER, 0)}_{'-'.join(map(str, ng_idx))}",
            hide_index=True, width="stretch", column_order=_NG_COLS, height=_height(len(ng_idx) - 1),
            column_config={
                "商品": st.column_config.TextColumn(disabled=True, width="large"),
                "賞味期限": st.column_config.DateColumn(format="YYYY/MM/DD", disabled=True, width="small"),
                "あるべき": st.column_config.NumberColumn(disabled=True, width="small"),
                "実数": st.column_config.NumberColumn(min_value=0, step=1, width="small",
                                                    help="棚で数えた数。無くなっていたら0"),
                "理由": st.column_config.SelectboxColumn(options=sl.DIFF_REASONS, width="medium"),
                "備考": st.column_config.TextColumn(width="small", help="理由が「その他」なら必須"),
            })
        for i, r in ng_ed.iterrows():
            vals[i] = {"実数": r["実数"], "理由": r["理由"], "備考": r["備考"]}

    kinds = {c: v["種別"] for c, v in items.items()}
    rows = []
    for i, r in ed.iterrows():
        if not str(r.get("商品") or "").strip():
            continue
        v = vals.get(i, {}) if i in ng_idx else {}
        rows.append({"商品コード": _code_of(r["商品"]), "賞味期限": r["賞味期限"],
                     "あるべき": None if pd.isna(r["あるべき"]) else int(r["あるべき"]),
                     "合っている": bool(r["OK"]) if pd.notna(r["OK"]) else False,
                     "NG": bool(r["NG"]) if pd.notna(r["NG"]) else False,
                     "実数": v.get("実数"), "理由": v.get("理由"),
                     "備考": " ".join(x for x in (str(r.get("備考") or "").replace(sl.UNKNOWN_LOT, "").strip(),
                                                  str(v.get("備考") or "").strip()) if x)})
    counted, problems, pending = sl.counted_rows(rows)
    if pending:
        st.info(f"あと **{pending}行**。数えてOKかNGに✅を付けてください。")
    for p in problems:
        st.warning(p)

    judged = sl.judge_check_rows(
        [{"商品コード": r["商品コード"], "数量": r["数量"], "賞味期限": r["賞味期限"],
          "備考": sl.check_note(r)} for r in counted], kinds, check_date)
    acts = [r for r in judged if r["区分"] != sl.ZONE_NONE]
    st.markdown("#### 期限が近いもの")
    if acts:
        _table([{"商品": _label(r["商品コード"], items), "数量": r["数量"],
                 "賞味期限": sl.fmt_date(r["賞味期限"]), "有効月数": f"{r['有効月数']}か月",
                 "区分": r["区分"]} for r in acts],
               [("商品", "商品", "40%"), ("数量", "数量", "8%"), ("賞味期限", "賞味期限", "14%"),
                ("有効月数", "有効月数", "10%"), ("区分", "区分", "28%")], color_col="区分")
    else:
        st.caption("今のところありません（数え終わった行の中で）。")

    diffs = sl.count_diffs(counted)
    plan = sl.stock_moves(judged, {c: v["単品移行先"] for c, v in items.items()}, diffs)
    if plan["consult"]:
        st.error("🔴 期限が短すぎるもの（先月のチェック漏れの可能性）。在庫は動かさないので、扱いを相談してください: "
                 + "、".join(plan["consult"]))
    if plan["promo"]:
        st.warning("🟡 販売強化ゾーン（在庫はそのまま・レビュープレゼントに使う商品に設定し直す）: "
                   + "、".join(f"{c}×{q}" for c, q in plan["promo"]))
    ready = bool(rows) and not pending and not problems and not missing
    _stock_section(store, items, judged, check_date, plan, ne_now["stock"], ready)
    _lot_fix(store, items, ne_now["stock"])


def _lot_fix(store, items, ne_rows):
    """1商品のロットを正しい形に直す（月次チェックの合間に、期限の取り違えなどが分かったとき）。
    NEの在庫数は変えない。記録の「前回の残り」をその商品だけ差し替える。"""
    done = st.session_state.pop("_sl_fix_done", None)
    if done:
        st.success(done)
    with st.expander("🛠 ロットの付け直し（期限の取り違えが分かったときなど）", expanded=False):
        st.caption("1つの商品について、今あるロット（賞味期限と数）を正しい形に直します。"
                   "NEの在庫数は変えません。ほかの商品の記録にも触りません。直した内容と理由は記録に残ります。")
        code = st.selectbox("商品", list(items), format_func=lambda c: _label(c, items), key="sl_fix_code")
        ne_q = ne_rows.get(code, {}).get("stock_quantity")
        st.caption(f"NEの今の在庫: {ne_q if ne_q is not None else '不明'}")
        lots = []
        for n in range(3):
            c1, c2 = st.columns(2)
            e = c1.date_input(f"賞味期限 {n + 1}", value=None, key=f"sl_fix_exp{n}")
            q = c2.number_input(f"数 {n + 1}", min_value=0, step=1, value=0, key=f"sl_fix_qty{n}")
            if e and q:
                lots.append((e, int(q)))
        reason = st.text_input("直す理由（必須）", key="sl_fix_reason",
                               placeholder="例: 冷汁の12個はすべて2027/06/01だった")
        total = sum(q for _e, q in lots)
        if ne_q is not None and lots and total != int(float(ne_q)):
            st.warning(f"合計 {total} がNEの在庫 {ne_q} と違います（違う分は次の月次チェックで「記録に無い分」"
                       "か、古いロットから減った形で出ます）")
        if st.button("💾 このロットに付け直す", key="sl_fix_save", disabled=not (lots and reason.strip())):
            try:
                rows = sl.build_lot_fix_rows(code, items[code]["商品名"], lots, reason, _user())
                _append(store, sl.CHECKS_FILE, sl.CHECK_COLUMNS, rows)
            except Exception as e:  # noqa: BLE001
                st.error(f"⛔ 記録できませんでした（{e}）")
                return
            st.session_state["_sl_fix_done"] = (f"{code} のロットを付け直しました: " + "、".join(
                f"{sl.fmt_date(e)}×{q}" for e, q in lots))
            for k in [f"sl_fix_exp{n}" for n in range(3)] + [f"sl_fix_qty{n}" for n in range(3)] + ["sl_fix_reason"]:
                st.session_state.pop(k, None)
            _reset_check()
            st.rerun()


def _stock_section(store, items, judged, check_date, plan, ne_rows, ready):
    from lib.ne_api import stock
    moves = plan["moves"]
    st.markdown("#### NEの在庫の動き")
    for e in plan["errors"]:
        st.error(e)
    if moves:
        _table([{"商品": _label(m["code"], items), "動き": f"{m['delta']:+d}", "内訳": m["内訳"],
                 "NE在庫": (f"{ne_rows[m['code']]['stock_quantity']} → "
                           f"{int(float(ne_rows[m['code']]['stock_quantity'])) + m['delta']}")
                 if m["code"] in ne_rows else "NEに無い"} for m in moves],
               [("商品", "商品", "36%"), ("動き", "動き", "8%"), ("内訳", "内訳", "36%"),
                ("NE在庫", "NE在庫（今→後）", "20%")])
    else:
        st.caption("NEの在庫を動かすものはありません（全部あるべき数のとおりで、在庫落とし・単品移行も無し）。")

    label = "💾 記録してNEに反映する" if moves else "💾 このチェック結果を記録する"
    if st.button(label, type="primary", key="sl_chk_save",
                 disabled=not (ready and judged and not plan["errors"])):
        names = {c: v["商品名"] for c, v in items.items()}
        try:
            out = sl.build_check_rows(judged, check_date, names, _user())
        except Exception as e:  # noqa: BLE001
            st.error(f"⛔ 記録できませんでした（{e}）")
            return
        result, reason = None, sl.stock_reason(check_date)
        if moves:
            items_ne = [{"code": m["code"], "delta": m["delta"],
                         "expect": int(float(ne_rows[m["code"]]["stock_quantity"]))} for m in moves]
            with st.spinner("NEに反映しています（1〜2分かかることがあります）…"):
                try:
                    result = stock.adjust(_ne_call, items_ne, reason, interval=5, tries=24,
                                          first_wait=3, max_delta=sl.STOCK_MAX_DELTA)
                except ValueError as e:      # 送る前の入力チェック（送っていない）
                    result = {"ok": False, "error": "invalid", "detail": str(e)}
                except Exception as e:  # noqa: BLE001  送ったかどうか分からない → 記録は残す
                    result = {"ok": False, "error": f"通信エラー: {e}"}
            if result.get("error") in ("missing", "short", "moved", "invalid"):
                # NEには何も送っていない。記録もせず、そのままやり直せるようにする
                msg = {"moved": "NEの在庫が読んだときから変わりました（出荷・入庫が進んだ）。"
                                "「NEの在庫を読み直す」を押して、あるべき数を出し直してください。",
                       "short": "フリー在庫が足りません（受注に引き当たっている分があります）。相談してください。",
                       "missing": "NEに無い商品コードがあります。"}.get(result["error"], result.get("detail", ""))
                st.error(f"⛔ NEには何も送っていません。記録もしていません。{msg}"
                         f"（{'、'.join(result.get('codes') or [])}）")
                return
        try:
            _append(store, sl.CHECKS_FILE, sl.CHECK_COLUMNS, out)
            if moves:
                _append(store, sl.ADJUST_FILE, sl.ADJUST_COLUMNS,
                        sl.adjust_log_rows(result, moves, out[0]["チェックID"], reason, _user()))
        except Exception as e:  # noqa: BLE001
            st.error(f"⛔ Driveに記録できませんでした（NEへの反映は{'済み' if moves else '無し'}。"
                     f"NEの入出庫履歴には残っています）: {e}")
            return
        st.session_state[_DONE] = {"n": len(out), "result": result, "promo": plan["promo"]}
        _reset_check()
        st.rerun()

    done = st.session_state.pop(_DONE, None)
    if done:
        st.success(f"{done['n']}ロットを記録しました。")
        res = done["result"]
        if res is not None:
            if res.get("ok"):
                st.success("NEの在庫に反映しました: " + "、".join(
                    f"{r['code']} {r['before']}→{r['after']}" for r in res["results"]))
            else:
                st.error("⛔ NEの在庫に反映できなかったものがあります: "
                         + (res.get("detail") or res.get("error") or "")
                         + "　" + "、".join(f"{r['code']} {r['before']}→{r['after']}（{r['delta']:+d}の予定）"
                                           for r in res.get("results") or [] if not r.get("ok"))
                         + "　NEの入出庫履歴を確かめてください。")
        st.markdown("**このあとやること**")
        st.markdown("- 社内販売ゾーン・単品移行の商品を棚から移す（化粧箱はストック）")
        if done["promo"]:
            st.markdown("- 販売強化ゾーンをレビュープレゼントの商品に設定し直す: "
                        + "、".join(f"{c}×{q}" for c, q in done["promo"]))
        st.markdown("- 在庫落としが出たときは、在庫定数と発注点を見直す")

    _items_admin(store, items)
