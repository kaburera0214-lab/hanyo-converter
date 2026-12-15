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


def _empty_reg():
    return pd.DataFrame({"商品": pd.Series(dtype=str), "数量": pd.Series(dtype="Int64"),
                         "賞味期限": pd.Series(dtype="datetime64[ns]"),
                         "備考": pd.Series(dtype=str)})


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
    df = pd.concat([df, pd.DataFrame([{"商品": _label(code, items), "数量": pd.NA,
                                       "賞味期限": pd.NaT, "備考": ""}])], ignore_index=True)
    st.session_state[_REG] = df
    st.session_state[_REG_VER] = st.session_state.get(_REG_VER, 0) + 1
    st.session_state["_sl_scan_msg"] = ("success", f"{_label(code, items)} を足しました。"
                                                   "数量と賞味期限を入れてください。")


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
    df = pd.concat([df, pd.DataFrame([{"商品": _label(r["商品コード"], items), "数量": r["数量"],
                                       "賞味期限": pd.NaT, "備考": ""} for r in add])],
                   ignore_index=True).astype({"数量": "Int64"})
    st.session_state[_REG] = df
    st.session_state.pop(_REG_EDITED, None)
    st.session_state[_REG_VER] = st.session_state.get(_REG_VER, 0) + 1
    note = f"発注番号 {order_no} から{len(add)}商品を並べました。数量は発注数です。届いた数と違えば直し、賞味期限を入れてください。"
    if other:
        note += f"（賞味期限の対象外 {len(other)}商品は除外）"
    st.session_state["_sl_po_msg"] = ("success", note)
    st.rerun()


def render_arrival(folder_id, ne_df, jan_lookup):
    store = _store(folder_id)
    items = _items(store, ne_df)
    st.caption("賞味期限のある商品を入荷したら、ここで数量と賞味期限を記録します"
               "（いままでの「賞味期限管理」シートの入荷チェックの代わり）。"
               "記録したロットは、月次の賞味期限チェックに自動で並びます。")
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
    ed = st.data_editor(
        base, key=f"sl_reg_editor_{st.session_state.get(_REG_VER, 0)}", num_rows="dynamic",
        hide_index=True, width="stretch",
        column_config={
            "商品": st.column_config.SelectboxColumn(
                options=[_label(c, items) for c in items], width="medium", required=True),
            "数量": st.column_config.NumberColumn(min_value=1, step=1, width="small"),
            "賞味期限": st.column_config.DateColumn(format="YYYY/MM/DD", width="small"),
            "備考": st.column_config.TextColumn(width="medium"),
        })
    st.session_state[_REG_EDITED] = ed

    entries = [{"商品コード": _code_of(r["商品"]), "数量": r["数量"], "賞味期限": r["賞味期限"],
                "備考": r["備考"]} for _, r in ed.iterrows() if str(r.get("商品") or "").strip()]
    preview = []
    for e in entries:
        exp = sl.to_date(e["賞味期限"])
        if exp:
            days, verdict = sl.judge_arrival(arrival, exp)
            preview.append({"商品": _label(e["商品コード"], items), "数量": e["数量"],
                            "賞味期限": sl.fmt_date(exp), "有効日数": f"{days}日", "判定": verdict})
    if preview:
        _table(preview, [("商品", "商品", "44%"), ("数量", "数量", "8%"),
                         ("賞味期限", "賞味期限", "14%"), ("有効日数", "有効日数", "10%"),
                         ("判定", "判定", "24%")], color_col="判定")

    if st.button("💾 入荷を記録する", type="primary", key="sl_reg_save",
                 disabled=not entries):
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


# ══ NEの在庫調整（月次チェックの結果から） ══════════════════════════

_DRY = "_sl_dry"          # NEの在庫を確かめた結果 {"key": 動きの中身, "result": ...}
_DONE = "_sl_chk_done"


def _ne_call(endpoint, params=None):
    from lib.ne_api import client as ne_client
    return ne_client.call(endpoint, params)


def _moves_key(moves, check_date):
    return (sl.fmt_date(check_date),) + tuple((m["code"], m["delta"]) for m in moves)


def _stock_section(store, items, judged, check_date, plan):
    from lib.ne_api import stock
    moves = plan["moves"]
    st.markdown("#### NEの在庫の動き")
    if plan["errors"]:
        for e in plan["errors"]:
            st.error(e)
    if moves:
        st.caption("このツールがNEの在庫数を直します（人への依頼は要りません）。"
                   "まず「NEの今の在庫を確かめる」で、動かしたあとの数を確認してください。")
    else:
        st.caption("今月はNEの在庫を動かすものはありません。")

    key = _moves_key(moves, check_date)
    dry = st.session_state.get(_DRY)
    dry = dry if (dry and dry["key"] == key) else None
    before = (dry or {}).get("result", {}).get("before") or {}
    _table([{"商品": _label(m["code"], items), "動き": f"{m['delta']:+d}", "内訳": m["内訳"],
             "NE在庫": (f"{before[m['code']]['stock_quantity']} → "
                       f"{int(before[m['code']]['stock_quantity']) + m['delta']}"
                       f"（フリー {before[m['code']]['stock_free_quantity']}）")
             if m["code"] in before else "未確認"} for m in moves],
           [("商品", "商品", "36%"), ("動き", "動き", "8%"), ("内訳", "内訳", "30%"),
            ("NE在庫", "NE在庫（今→後）", "26%")]) if moves else None

    if moves and not plan["errors"]:
        if st.button("🔍 NEの今の在庫を確かめる（まだ何も変えません）", key="sl_dry_btn"):
            try:
                res = stock.adjust(_ne_call, moves, sl.stock_reason(check_date), dry_run=True,
                                   max_delta=sl.STOCK_MAX_DELTA)
            except Exception as e:  # noqa: BLE001
                st.error(f"NEを読めませんでした: {e}")
            else:
                st.session_state[_DRY] = {"key": key, "result": res}
                st.rerun()
        if dry and not dry["result"].get("ok"):
            r = dry["result"]
            st.error(f"⛔ このままではNEに送れません: {r.get('detail')}（{'、'.join(r.get('codes') or [])}）。"
                     "フリー在庫が足りないときは、受注に引き当たっている分があります。数え直すか相談してください。")

    can_apply = (not moves) or (dry is not None and dry["result"].get("ok") and not plan["errors"])
    label = "💾 記録してNEの在庫に反映する" if moves else "💾 このチェック結果を記録する"
    if st.button(label, type="primary", key="sl_chk_save", disabled=not (judged and can_apply)):
        names = {c: v["商品名"] for c, v in items.items()}
        try:
            out = sl.build_check_rows(judged, check_date, names, _user())
            _append(store, sl.CHECKS_FILE, sl.CHECK_COLUMNS, out)
        except Exception as e:  # noqa: BLE001
            st.error(f"⛔ 記録できませんでした。入力はそのまま残っています。NEにも送っていません。（{e}）")
            return
        result = None
        if moves:
            reason = sl.stock_reason(check_date)
            items_ne = [{"code": m["code"], "delta": m["delta"],
                         "expect": int(before[m["code"]]["stock_quantity"])} for m in moves]
            with st.spinner("NEに反映しています（1〜2分かかることがあります）…"):
                try:
                    result = stock.adjust(_ne_call, items_ne, reason, interval=5, tries=24,
                                          first_wait=3, max_delta=sl.STOCK_MAX_DELTA)
                except Exception as e:  # noqa: BLE001
                    result = {"ok": False, "error": f"通信エラー: {e}"}
            try:
                _append(store, sl.ADJUST_FILE, sl.ADJUST_COLUMNS,
                        sl.adjust_log_rows(result, moves, out[0]["チェックID"], reason, _user()))
            except Exception as e:  # noqa: BLE001
                st.error(f"NEの在庫調整の記録をDriveに残せませんでした（NEの入出庫履歴には残っています）: {e}")
        st.session_state[_DONE] = {"n": len(out), "result": result, "promo": plan["promo"]}
        st.session_state.pop(_DRY, None)
        st.session_state.pop(_CHK, None)
        st.session_state[_CHK_VER] = st.session_state.get(_CHK_VER, 0) + 1
        st.rerun()

    done = st.session_state.pop(_DONE, None)
    if done:
        st.success(f"{done['n']}ロットを記録しました。次回はこの数が「見込み」に並びます。")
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
            st.markdown("- 販売強化ゾーンをレビュープレゼントの商品に設定し直す: " + "、".join(f"{c}×{q}" for c, q in done["promo"]))
        st.markdown("- 在庫落としが出たときは、在庫定数と発注点を見直す")


# ══ 賞味期限チェック（月次） ════════════════════════════════════

_CHK = "_sl_chk_rows"
_CHK_VER = "_sl_chk_ver"


def _check_base(checks, arr, items):
    lots = sl.expected_lots(checks, arr)
    df = pd.DataFrame([{"商品": _label(l["商品コード"], items),
                        "賞味期限": pd.Timestamp(l["賞味期限"]), "見込み": l["見込み"],
                        "数量": l["見込み"], "備考": "", "出どころ": l["出どころ"]}
                       for l in lots if l["商品コード"] in items])
    if df.empty:
        df = pd.DataFrame({"商品": pd.Series(dtype=str),
                           "賞味期限": pd.Series(dtype="datetime64[ns]"),
                           "見込み": pd.Series(dtype="Int64"), "数量": pd.Series(dtype="Int64"),
                           "備考": pd.Series(dtype=str), "出どころ": pd.Series(dtype=str)})
    return df


def render_check(folder_id, ne_df):
    store = _store(folder_id)
    items = _items(store, ne_df)
    checks = _load(store, sl.CHECKS_FILE, sl.CHECK_COLUMNS)
    arr = _load(store, sl.ARRIVALS_FILE, sl.ARRIVAL_COLUMNS)

    st.caption("毎月1日〜5日に、棚にある賞味期限商品をロットごとに数えます。"
               "前回のチェックで残っていた数と、そのあとの入荷記録を並べてあるので、"
               "**実際に数えて「数量」を直すだけ**です（無くなったロットは0、見つけたロットは行を足す）。")
    for line in sl.rule_lines():
        st.markdown(f"- {line}")

    last = sl.latest_check(checks)
    if not last.empty:
        ld = sl.to_date(last.iloc[0]["チェック日"])
        st.caption(f"前回のチェック: {sl.fmt_date(ld)}（{(dt.date.today() - ld).days}日前）")

    check_date = st.date_input("チェック日", value=dt.date.today(), key="sl_check_date")
    if _CHK not in st.session_state:
        st.session_state[_CHK] = _check_base(checks, arr, items)
    if st.button("🔄 見込みを読み直す（入荷記録を足したあと）", key="sl_chk_reload"):
        st.session_state[_CHK] = _check_base(checks, arr, items)
        st.session_state[_CHK_VER] = st.session_state.get(_CHK_VER, 0) + 1
        st.rerun()

    ed = st.data_editor(
        st.session_state[_CHK], key=f"sl_chk_editor_{st.session_state.get(_CHK_VER, 0)}",
        num_rows="dynamic", hide_index=True, width="stretch",
        # 横スクロールさせない（見落とすため）。出どころは表に出さず、見込みの説明に回す
        column_order=("商品", "賞味期限", "見込み", "数量", "備考"),
        column_config={
            "商品": st.column_config.SelectboxColumn(
                options=[_label(c, items) for c in items], width="medium", required=True),
            "賞味期限": st.column_config.DateColumn(format="YYYY/MM/DD", width="small"),
            "見込み": st.column_config.NumberColumn(disabled=True, width="small",
                                                  help="前回の残り＋そのあとの入荷（出荷分は引いていない）"),
            "数量": st.column_config.NumberColumn("実数", min_value=0, step=1, width="small",
                                                help="棚で数えた数。無くなったロットは0"),
            "備考": st.column_config.TextColumn(width="small"),
        })

    kinds = {c: v["種別"] for c, v in items.items()}
    rows = [{"商品コード": _code_of(r["商品"]), "数量": r["数量"], "賞味期限": r["賞味期限"],
             "備考": r["備考"]} for _, r in ed.iterrows() if str(r.get("商品") or "").strip()]
    judged = sl.judge_check_rows(rows, kinds, check_date)
    missing = [r for r in judged if not r["賞味期限"]]
    if missing:
        st.warning(f"賞味期限が入っていない行が{len(missing)}行あります（判定できません）。")

    st.markdown("#### 判定")
    _table([{"商品": _label(r["商品コード"], items), "数量": r["数量"],
             "賞味期限": sl.fmt_date(r["賞味期限"]),
             "有効月数": "" if r["有効月数"] is None else f"{r['有効月数']}か月",
             "区分": r["区分"]} for r in judged],
           [("商品", "商品", "40%"), ("数量", "数量", "8%"), ("賞味期限", "賞味期限", "14%"),
            ("有効月数", "有効月数", "10%"), ("区分", "区分", "28%")], color_col="区分")

    plan = sl.stock_moves(judged, {c: v["単品移行先"] for c, v in items.items()})
    if plan["consult"]:
        st.error("🔴 期限が短すぎるもの（先月のチェック漏れの可能性）。在庫は動かさないので、扱いを相談してください: "
                 + "、".join(plan["consult"]))
    if plan["promo"]:
        st.warning("🟡 販売強化ゾーン（在庫はそのまま・レビュープレゼントに使う商品に設定し直す）: "
                   + "、".join(f"{c}×{q}" for c, q in plan["promo"]))
    _stock_section(store, items, judged, check_date, plan)

    _items_admin(store, items)
