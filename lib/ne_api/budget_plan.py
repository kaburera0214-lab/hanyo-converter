# -*- coding: utf-8 -*-
"""
NE API の月の枠の割り振り（正本）。

NE API の無料枠（月1000回・3GB）は、このアプリ（汎用コンバーター）を通して NE API を呼ぶ
**全部のツールで分け合う1つの枠**。ツール単体の見込みではなく、まず全体の合計と空きを見る
（2026-11-22 ユーザー指摘：「単体で考えても意味がない。まず全体が一番」）。

- ROUTINE：毎日・毎週と決まって動くもの。月の見込み回数を書く。合計＋単発の枠が無料枠を超えたら
  tests/test_ne_budget_plan.py が落ちる＝新しいツールを足すときに、設計の時点で止まる。
- 単発（試験・ユーザーからの依頼・期間限定）は、ルーティンの見込みから外して ONEOFF_RESERVE の枠で見る
  （2026-11-22 ユーザー指示）。呼び出し元で oneoff=True を付けるか、ONEOFF に名前を書く。
  手で起動した定期バッチ（GitHub Actions の workflow_dispatch）も単発に数える。
- どちらにも無い呼び出し元は「未登録」として通知に出す（黙ってどちらかに丸めない）。

呼び出し元の名前は lib/ne_api/usage.py が決める（set_caller で付けた名前、無ければ
pages/ ・ batch/ のファイル名）。「土日祝出荷:apply」のように「:」の後ろは処理の種類で、割り振りは前の部分で見る。

数字の根拠（2026-11-22 時点・仮）：内訳の記録はこの日から。それまでは合計しか無く、
11月の土日祝出荷を除いた合計 406回/22日（月 約550回）とコードの作りから割った見込み。
**2026-12 の内訳の実績で見直すこと**（見直したら measured に日付を書く）。
"""

FREE_LIMIT = 1000          # NE料金表：1〜1000回/月・〜3GB は0円（developer.next-engine.com /guides/start/ 2026-11-22 確認）
FREE_BYTES = 3 * 1024 ** 3

# 試験・依頼・期間限定に取っておく枠
ONEOFF_RESERVE = 150

# ルーティン：{名前: {"monthly": 月の見込み回数, "days": 動く日, "why": 根拠, "measured": 実績で確かめた日 or ""}}
# days（日ごとの想定に使う。2026-12-02 追加）:
#   every＝毎日 / weekday＝平日（土日祝以外）/ offday＝土日祝 / sunday＝日曜だけ
#   日付は記録と同じ時計（Streamlit Cloud・GitHub Actions は UTC）で見る。
#   1日の想定 ＝ 月の見込み ÷ その月の「動く日」の日数。動かない日の想定は0。
ROUTINE = {
    "auth_keepalive": {"monthly": 60, "days": "every", "measured": "",
                       "why": "認可の延命。毎日2回（.github/workflows/auth-keepalive.yml）×最大1回"},
    "ne_order_rows": {"monthly": 60, "days": "every", "measured": "",
                      "why": "受注明細。毎日1回、差分を1〜2回で取る（ログの実績 1〜2回）"},
    "ne_stock_io": {"monthly": 60, "days": "every", "measured": "",
                    "why": "入出庫の履歴。毎日1回、1〜2回で取る（ログの実績 1〜2回）"},
    "ne_master_sync": {"monthly": 40, "days": "sunday", "measured": "",
                       "why": "商品マスタ。毎週日曜1回×10回ほど（件数＋ページ送り）"},
    "21_📥_入荷登録": {"monthly": 150, "days": "weekday", "measured": "",
                     "why": "入荷登録の画面。人が使う回数しだい。11月の合計からの残りを割った仮の値"},
    "20_💰_価格改定": {"monthly": 100, "days": "weekday", "measured": "",
                     "why": "価格改定の画面。人が使う回数しだい。11月の合計からの残りを割った仮の値"},
    "土日祝出荷:holds": {"monthly": 93, "days": "every", "measured": "2026-12-09",
                       "why": "保留の確かめ。平日も毎日3回動く（12/01〜12/08 の実績 毎日3回、12/06 だけ9回）。"
                              "2026-12-09 まで「土日祝出荷」（土日祝だけ）に数えていて、平日の分が想定0で超過に見えていた"},
    "土日祝出荷": {"monthly": 250, "days": "offday", "measured": "",
                 "why": "受注 土日祝出荷（AIworkspace/weekend-shipping）。まとめて送る作り（2026-11-22〜）で"
                        "1日 約25回 × 土日祝 月10日ほど。平日にも広げるなら見直す"},
}

# 単発として扱う呼び出し元（名前、または「土日祝出荷:inspect」のような処理の種類まで）
ONEOFF = {
    "ne_sales_history": "販売実績の取り出し。依頼されたときだけ",
    "ne_placeorder_rows": "発注明細の取り出し。依頼されたときだけ",
    "ne_setgoods_upload": "セット商品の登録。依頼されたときだけ",
    "ne_keepalive": "旧・延命バッチ（2026-08-31 に auth_keepalive へ移行）",
    "土日祝出荷:inspect": "項目の確かめ（試験）",
    "土日祝出荷:fields": "項目の確かめ（試験）",
    "土日祝出荷:probe": "項目の確かめ（試験）",
    "土日祝出荷:confirm_stats": "確認待ちの調査（試験）",
    "土日祝出荷:stock_adjust": "在庫数の加減算（依頼）",
    "土日祝出荷:order_prep": "イレギュラー受注の起票の下準備（依頼）",
    "土日祝出荷:order_upload": "イレギュラー受注の起票（依頼）",
    # 2026-12-07 ラッピング袋の直し（セット商品の項目4・出荷前の受注明細の数）。依頼のときだけ
    "土日祝出荷:open_rows": "出荷前の受注明細の確かめ（依頼）",
    "土日祝出荷:row_qty": "受注明細の数の直し（依頼）",
    "土日祝出荷:goods_items": "商品マスタの項目の読み出し（依頼）",
    "土日祝出荷:goods_item_set": "商品マスタの項目の書き込み（依頼）",
}


def tool_of(caller):
    """「土日祝出荷:apply」→「土日祝出荷」。処理の種類まで割り振りを持つもの（土日祝出荷:holds）はそのまま。"""
    c = str(caller)
    return c if c in ROUTINE else c.split(":", 1)[0]


def classify(caller, oneoff=False):
    """呼び出し元を routine / oneoff / unknown に分ける。"""
    if oneoff:
        return "oneoff"
    c = str(caller)
    if c in ONEOFF or tool_of(c) in ONEOFF:
        return "oneoff"
    if tool_of(c) in ROUTINE:
        return "routine"
    return "unknown"


def routine_total():
    return sum(v["monthly"] for v in ROUTINE.values())


def headroom():
    """無料枠 −（ルーティンの見込み＋単発の枠）。マイナスなら設計で止める。"""
    return FREE_LIMIT - routine_total() - ONEOFF_RESERVE


# ---------- 日ごとの想定（2026-12-02 ユーザー依頼「デイリーで想定と実績を出し、上回ったらアクション」） ----------

DAY_KINDS = ("every", "weekday", "offday", "sunday")


def _is_offday(d):
    if d.weekday() >= 5:
        return True
    try:
        import jpholiday
        return bool(jpholiday.is_holiday(d))
    except Exception:  # noqa: BLE001
        return False


def runs_on(kind, d):
    """kind（every/weekday/offday/sunday）のツールが日付 d に動く想定か。"""
    if kind == "every":
        return True
    if kind == "weekday":
        return not _is_offday(d)
    if kind == "offday":
        return _is_offday(d)
    if kind == "sunday":
        return d.weekday() == 6
    raise ValueError(kind)


def daily_plan(tool, d):
    """ツールの日付 d の想定回数（小数）。動かない日は0。"""
    import calendar
    import datetime
    v = ROUTINE[tool]
    kind = v.get("days", "every")
    if not runs_on(kind, d):
        return 0.0
    dim = calendar.monthrange(d.year, d.month)[1]
    n = sum(1 for i in range(1, dim + 1) if runs_on(kind, datetime.date(d.year, d.month, i)))
    return v["monthly"] / n if n else 0.0


def daily_plan_total(d):
    """日付 d のルーティンの想定合計（単発の枠は含めない）。"""
    return sum(daily_plan(t, d) for t in ROUTINE)
