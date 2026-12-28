# -*- coding: utf-8 -*-
"""重複エラーの表示と解決（請求書取込・突合確認・振込CSV生成で共用）。"""
from . import duplicates as D, notion_payable as N

ALL_OK = "どれも正しい請求（合算して1行で振り込む）"
CACHES = ("payable_registered", "match_invoices", "csv_invoices", "mf_kk_invoices")


def label(r):
    return (f"{int(r.get('当月請求額') or 0):,}円 / 読み取った社名『{r.get('会社名', '')}』 / "
            f"{r.get('ファイルリンク', '') or '(ファイル名なし)'} / {r.get('ステータス', '')}")


def summary(key, recs):
    amounts = {int(r.get("当月請求額") or 0) for r in recs}
    same = "　**金額が全部同じ＝同じ請求書の可能性が高い**" if len(amounts) == 1 else ""
    return f"**{key}** に {len(recs)}枚の請求書が結びついています。{same}"


def drop_caches(st):
    for k in CACHES:
        st.session_state.pop(k, None)


def render_registered(st, db_ids, groups, prefix):
    """登録済みの重複を出し、その場で解決させる。未解決があれば True。"""
    if not groups:
        return False
    st.error(f"⛔ 1つの取引先に2枚以上の請求書が結びついています（{len(groups)}社）。"
             "解決するまで振込CSVは作れません。")
    for key, recs in groups.items():
        with st.container(border=True):
            st.markdown(summary(key, recs))
            opts = list(range(len(recs))) + [ALL_OK]
            pick = st.radio(
                "どれを支払いますか", opts, index=None, key=f"{prefix}_dup_{recs[0]['id']}",
                format_func=lambda o, _r=recs: o if o == ALL_OK else "これだけ残す： " + label(_r[o]))
            if st.button("この内容で確定", key=f"{prefix}_dupbtn_{recs[0]['id']}",
                         disabled=pick is None):
                for i, r in enumerate(recs):
                    if pick == ALL_OK:
                        N.update_invoice_fields(db_ids, r["id"], 複数請求OK=True, 突合状態="未突合")
                    elif i != pick:      # 消さずに対象外で残す
                        N.update_invoice_fields(db_ids, r["id"], ステータス="保留",
                                                突合対象=False, 突合状態="対象外")
                    elif r.get("突合状態") == D.STATE:
                        N.update_invoice_fields(db_ids, r["id"], 突合状態="未突合")
                drop_caches(st)
                st.rerun()
    return True
