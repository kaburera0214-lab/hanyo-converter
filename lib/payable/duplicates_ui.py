# -*- coding: utf-8 -*-
"""請求書を確定させる欄（請求書取込だけで使う）と、確定するまで後ろの工程に入れない関所。"""
from . import duplicates as D, notion_payable as N

ALL_OK = "どれも正しい請求（合算して1行で振り込む）"
INTAKE_PAGE = "pages/10_💴_請求書取込.py"
CACHES = ("payable_registered", "match_invoices", "csv_invoices", "mf_kk_invoices")


def label(r):
    return (f"{int(r.get('当月請求額') or 0):,}円 / 読み取った社名『{r.get('会社名', '')}』 / "
            f"{r.get('ファイルリンク', '') or '(ファイル名なし)'} / {r.get('ステータス', '')}")


def summary(key, recs):
    amounts = {int(r.get("当月請求額") or 0) for r in recs}
    same = "　**金額が全部同じ＝同じ請求書の可能性が高い**" if len(amounts) == 1 else ""
    return f"**{key}** に {len(recs)}枚の請求書が結びついています。{same}"


def approve(db_ids, r):
    """複数枚を正しいと確定する。1枚ずつ見ていた突合・確認は無効なので、突合からやり直す。"""
    N.update_invoice_fields(db_ids, r["id"], 複数請求OK=True, ステータス="読取済", 突合状態="未突合")


def drop_caches(st):
    for k in CACHES:
        st.session_state.pop(k, None)


def require_confirmed(st, invoices, look):
    """取込が確定していなければ、理由と取込画面へのリンクだけ出してここで止める。"""
    if D.is_confirmed(invoices, look):
        return
    st.error("⛔ 請求書取込が確定していないため、この工程には進めません。"
             "『請求書取込』で支払う請求書を確定させてください。")
    for key, recs in D.unresolved(invoices, look).items():
        st.markdown("- " + summary(key, recs))
    for r in D.unnamed(invoices):
        st.markdown("- 社名が読めず、取引先が決まっていません： " + label(r))
    st.page_link(INTAKE_PAGE, label="請求書取込を開く", icon="💴")
    st.stop()


def render_registered(st, db_ids, invoices, look, prefix):
    """登録済みのうち確定していないものを出し、その場で確定させる。"""
    for r in D.unnamed(invoices):
        st.error("⛔ 社名が読めず、取引先が決まっていません。下の一覧で会社名を直してください： "
                 + label(r))
    groups = D.unresolved(invoices, look)
    if not groups:
        return
    st.error(f"⛔ 1つの取引先に2枚以上の請求書が結びついています（{len(groups)}社）。"
             "確定させるまで突合には進めません。")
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
                        approve(db_ids, r)
                    elif i != pick:      # 消さずに対象外で残す
                        N.update_invoice_fields(db_ids, r["id"], ステータス="保留",
                                                突合対象=False, 突合状態="対象外")
                drop_caches(st)
                st.rerun()
