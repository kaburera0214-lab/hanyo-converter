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
→ 2026-12-14 に 12/01〜12/13 の実績で見直した（各項目の why と measured）。
"""

FREE_LIMIT = 1000          # NE料金表：1〜1000回/月・〜3GB は0円（developer.next-engine.com /guides/start/ 2026-11-22 確認）
FREE_BYTES = 3 * 1024 ** 3

# 試験・依頼・期間限定に取っておく枠
# 2026-12-14 150→130：12/01〜12/13 の単発の実績は33回（月 約80回）。ルーティンを実績に合わせたら枠を超えたため
# 2026-12-15 130→105：欠品 復活（ルーティン 25回）を足すため。単発の実績は月 約80回（12/01〜12/13 で33回）
# 2026-12-16 105→83：欠品 復活に2番目の仕入先（在庫表で週1回）を足すため。単発の実績は月 約80回（12/01〜12/13 で33回）
# 2026-12-17 83→73：欠品 復活に【P】の区分の見張り（週次）を足すため
# 2026-12-17 73→63：欠品 復活に在庫表の仕入先3社（カゴ開け表の決まり）を足すため
ONEOFF_RESERVE = 63

# ルーティン：{名前: {"monthly": 月の見込み回数, "days": 動く日, "why": 根拠, "measured": 実績で確かめた日 or ""}}
# days（日ごとの想定に使う。2026-12-02 追加）:
#   every＝毎日 / weekday＝平日（土日祝以外）/ offday＝土日祝 / sunday＝日曜だけ
#   日付は記録と同じ時計（Streamlit Cloud・GitHub Actions は UTC）で見る。
#   1日の想定 ＝ 月の見込み ÷ その月の「動く日」の日数。動かない日の想定は0。
# 2026-12-14 12/01〜12/13 の内訳の実績で見直した（Chatwork の「想定を超えました」の通知4件から）。
ROUTINE = {
    "auth_keepalive": {"monthly": 20, "days": "every", "measured": "",
                       "why": "認可の延命。毎日2回（.github/workflows/auth-keepalive.yml）。2026-12-14 から、ほかの処理が"
                              "24時間以内にトークンを更新していれば呼ばない（lib/ne_api/client.py keepalive_needed）。"
                              "それまでは毎日2回＝月60回。省けない日（ほかの処理が止まった日）の分として20"},
    "ne_order_rows": {"monthly": 31, "days": "every", "measured": "2026-12-14",
                      "why": "受注明細。毎日1回（12/01〜12/13 毎日1回）"},
    "ne_stock_io": {"monthly": 31, "days": "every", "measured": "2026-12-14",
                    "why": "入出庫の履歴。毎日1回（12/01〜12/13 毎日1回）"},
    "ne_master_sync": {"monthly": 65, "days": "sunday", "measured": "2026-12-14",
                       "why": "商品マスタ。毎週日曜1回で14回（12/07 の実績 14回）× 日曜 月4〜5回"},
    "21_📥_入荷登録": {"monthly": 208, "days": "weekday", "measured": "2026-12-14",
                     "why": "入荷登録の画面。倉庫スタッフが1商品ずつ実行する（12/01〜12/13 で約35回の実行・140回。"
                            "1回あたり 存在確認1＋upload1＋反映待ち平均1.4）。2026-12-14 から存在確認を省き"
                            "（マスタがNE APIのとき）、反映待ちの最初の確認を3秒遅らせた＝1回あたり約2.2回 × 月 約85回。"
                            "2026-12-15〜 ＋6：賞味期限チェック（月1回）で在庫を確かめる1＋反映する1＋反映待ち1〜2＋読み直し1"
                            "＝約5回、やり直し分を足して6（lib/receiving/shelf_life_ui.py）。"
                            "＋2：賞味期限商品の入荷で発注明細を読む（1回 × menkの入荷 月1〜2回）。"
                            "2026-12-16：12/01〜12/16 の実績は191回（月 約350回のペース）。本体と売価の upload を1回にまとめ、"
                            "反映待ちの最初の確認を3秒→8秒にした（本人採用）。見込みの数字は 12月後半の実績で見直す"},
    "20_💰_価格改定": {"monthly": 50, "days": "weekday", "measured": "2026-12-14",
                     "why": "価格改定の画面。人が使う回数しだい（11/22〜11/30 で20回、12/01〜12/13 で6回）"},
    "土日祝出荷:holds": {"monthly": 35, "days": "every", "measured": "2026-12-09",
                       "why": "保留の確かめ。毎日1回（2026-12-16 に状態ごと3回の検索を1回にまとめた。それまでは毎日3回＝月93回。"
                              "12/06 の9回のような手での見直しの分を足して35）。"
                              "2026-12-09 まで「土日祝出荷」（土日祝だけ）に数えていて、平日の分が想定0で超過に見えていた"},
    "土日祝出荷:csvsrc": {"monthly": 60, "days": "every", "measured": "2026-12-14",
                        "why": "便種・個口の変更の「確かめる」で伝票を読む（weekend-shipping src/change_worker.py。平日も動く）。"
                               "12/01〜12/13 で24回（12/11 だけ16回）。2026-12-14 まで「土日祝出荷」（土日祝だけ）に数えていて、"
                               "平日の分が想定0で超過に見えていた（holds と同じ）"},
    "土日祝出荷:history": {"monthly": 60, "days": "every", "measured": "2026-12-14",
                         "why": "便種・個口の変更で個口を増やすときに過去の出荷を読む（同上・平日も動く）。"
                                "12/01〜12/13 で24回（12/11 だけ21回）"},
    "土日祝出荷:kehin_fukkatsu": {"monthly": 77, "days": "every", "measured": "",
                                "why": "欠品 復活（AIworkspace/kehin-fukkatsu）。仕入先サイトで発注できるようになった欠品を取扱中へ戻す・"
                                       "終売をﾒｰｶｰ取扱中止にする。変える商品がある日だけ、まとめて1回（読む1＋upload1＋待ち1〜2＋読み直し1"
                                       "＝約5回）。最初の仕入先の欠品化は10/16〜12/14 で4品＝月 数日の見込み（推測）。仕入先を足したら見直す。"
                                       "2026-12-16 25→47：2番目の仕入先は在庫表で全商品を週1回まとめて1回（約5回×月4.3＝22回）。"
                                       "同日、書く頻度を売れ行きで上げ下げする形に（60日以内に売れた商品を含む日だけ毎日・他は月曜にまとめて1回。全仕入先を1回の指示にまとめる）。"
                                       "12/16 の初回の実績は1回の実行で約4回（読む・upload・待ち・読み直し）。"
                                       "2026-12-17 47→57：【P】の区分の見張り（週次マスタが新しくなった日に、ずれがあれば1回＝約5回。ずれが無ければ0）。"
                                       "初回の12/17は348品のずれ。人が【P】を付けるのは月 数回の見込み＝月2回分（推測）。"
                                       "2026-12-17 57→67：在庫表の仕入先3社（約1,140品）を足した。書くのは月曜のまとめ（売れている商品があれば月・火・金）に"
                                       "相乗りするので指示は増えず、読む商品が増える分（200品ずつ・前後で読む）＝1回あたり＋2〜6回 × 月 約4回（推測）。"
                                       "2026-12-17 67→77：在庫表の仕入先を毎日読むようにした（読むのは無料。書く日は売れ行きで決まるので、売れている商品の"
                                       "当日の書き込みが少し増える見込み）＋人がCSVを入れる仕入先1社・ほかの小さな仕入先1社（約510品）が月曜のまとめに相乗り（推測）"},
    "土日祝出荷": {"monthly": 270, "days": "offday", "measured": "2026-12-14",
                 "why": "受注 土日祝出荷（AIworkspace/weekend-shipping）。まとめて送る作り（2026-11-22〜）で"
                        "1日 約25回（12/05・06・12・13 の実績 22〜30回）× 土日祝 月8〜12日。平日にも広げるなら見直す。"
                        "2026-12-16 ＋20：同梱の自動化（同梱の組がある日だけ 明細1＋同梱1＝1日 約2回 × 月10日）。"
                        "空きは保留の見張りを1日3回→1回にして作った"},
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
    "土日祝出荷:deposit_stats": "入金状況の調査（試験）",
    "土日祝出荷:yahoo_orders": "Yahoo注文APIの確かめ（試験）",
    "土日祝出荷:order_upload": "イレギュラー受注の起票（依頼）",
    # 2026-12-07 ラッピング袋の直し（セット商品の項目4・出荷前の受注明細の数）。依頼のときだけ
    "土日祝出荷:open_rows": "出荷前の受注明細の確かめ（依頼）",
    "土日祝出荷:row_qty": "受注明細の数の直し（依頼）",
    "土日祝出荷:goods_items": "商品マスタの項目の読み出し（依頼）",
    "土日祝出荷:goods_item_set": "商品マスタの項目の書き込み（依頼）",
    # 2026-12-15 仕入先サイトとの照合で取扱区分がずれていた商品を直す。1回 約5〜10回（読む1＋upload1＋待ち＋読み直し1）
    "土日祝出荷:goods_merchandise_set": "商品マスタの取扱区分の書き込み（依頼）",
    # 2026-12-17 新しい商品の登録（仕入れ先の商品が変わったとき等）。1回 約5〜10回（読む1＋upload1＋待ち＋読み直し1）
    "土日祝出荷:goods_register": "商品マスタへの新しい商品の登録（依頼）",
    "土日祝出荷:goods_cost_set": "商品マスタの原価の書き込み（依頼）",
    "土日祝出荷:yahoo_item_peek": "Yahoo の商品を読む（NE API は使わない）",
    "土日祝出荷:yahoo_new_item": "Yahoo への新規出品（NE API は使わない）",
    "土日祝出荷:yahoo_upload_results": "Yahoo の商品CSVの取り込み結果を読む（NE API は使わない）",
    # 2026-12-17 dショッピングの値上げ＋クーポン施策の効果を見る（受注の金額の内訳）。1回 1〜2回
    "土日祝出荷:order_amounts": "受注の金額の内訳の読み出し（依頼）",
    "土日祝出荷:goods_type_set": "商品マスタの商品区分の書き込み（依頼・欠品 復活の【P】の見張りで受発注を通常に直すとき。年に数回の見込み）",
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
