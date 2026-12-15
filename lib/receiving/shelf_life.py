# -*- coding: utf-8 -*-
"""
賞味期限のある商品の入荷記録と、月次の賞味期限チェック（入荷登録ページの2つのモード）。

これまでの運用（2026-12-15 時点・バックオフィスチームのTrelloより）:
  - 入荷時: スプレッドシート「賞味期限管理」の「入荷チェック」に入荷日・発注番号・商品・数量・
    賞味期限を手入力し、半年以上あるかを見る（半年未満はメーカーに確認）
    出典: 【入庫】入庫のやり方・イレギュラー対応 の「先入れ先出しについて」
  - 月初（1日〜5日）: 棚の全ロットの期限を「賞味期限チェック」に書き、期限月で区分を決め、
    Chatworkの定型文でワン（在庫修正）とマーケ（販促）に依頼する
    出典: 【月次】賞味期限チェック（バックオフィスチームのボード）
  - 2026-12-15〜 このツールに置き換え。在庫の修正は人に依頼せず、ツールがNE APIで直す
    （単品移行・在庫落とし。lib/ne_api/stock.py の安全装置つき）

**区分の決まりは ZONE_RULES がこのツールの正本。** 画面の案内文・依頼文はここから組み立てる
（tests/test_shelf_life.py で決まりと文言のズレを検出する）。決まりを変えたらここだけ直す。

記録はDrive（商品マスタと同じフォルダ）のCSVに**追記だけ**する。
  - shelf_life_items.csv    … 対象商品（行を足していき、商品コードごとに最新行が有効）
  - shelf_life_arrivals.csv … 入荷記録（取消も「取消」の行を足す。元の行は消さない）
  - shelf_life_checks.csv   … 月次チェック（やり直しは新しいチェックIDで足す。最新が有効）
  - shelf_life_stock_adjust.csv … 月次チェックでNEの在庫を動かした記録（前後の在庫数つき）
Driveから読めなかったときは空として扱わずエラーにする（「記録が無い」と「読めない」を混ぜない）。
"""
import datetime as dt
import io
import re

import pandas as pd

ITEMS_FILE = "shelf_life_items.csv"
ARRIVALS_FILE = "shelf_life_arrivals.csv"
CHECKS_FILE = "shelf_life_checks.csv"
ADJUST_FILE = "shelf_life_stock_adjust.csv"

ITEM_COLUMNS = ["商品コード", "商品名", "種別", "単品移行先", "有効", "更新日時", "更新者"]
ARRIVAL_COLUMNS = ["ID", "区分", "取消元ID", "登録日時", "入荷日", "発注番号", "商品コード",
                   "商品名", "数量", "賞味期限", "有効日数", "判定", "備考", "登録者"]
CHECK_COLUMNS = ["チェックID", "保存日時", "チェック日", "商品コード", "商品名", "数量",
                 "賞味期限", "有効月数", "区分", "備考", "登録者"]

ADJUST_COLUMNS = ["実行日時", "チェックID", "商品コード", "調整数", "NE在庫_前", "NE在庫_後", "結果",
                  "内訳", "事由", "キューID", "登録者"]

KIND_SINGLE = "単品"
KIND_GIFT = "贈答用"
KINDS = (KIND_SINGLE, KIND_GIFT)

# ── 入荷時の決まり ─────────────────────────────────────────
# 「半年以上かどうか」＝ 入荷日の6か月後の同じ日以降が期限なら〇。
# 旧シートの判定結果31件（184日〇・178日×・177日×・188日〇 など）とすべて一致する。
ARRIVAL_MIN_MONTHS = 6
ARRIVAL_OK = "〇"
ARRIVAL_SHORT = "半年未満です。メーカーに確認。"

# ── 月次チェックの決まり（正本） ─────────────────────────────
# 有効月数 ＝ 期限の月 − チェックした月（「期限月で見る！日付は不要」）。
# 各区分: (種別, 有効月数の下限, 上限, 区分名, 依頼先, 依頼の見出し, やること)
#   下限/上限の None は「制限なし」。どの区分にも当たらなければ ZONE_NONE。
ZONE_NONE = "-"
ZONE_TOO_SHORT = "期限が短すぎます（先月のチェック漏れの可能性）"
ZONE_IN_HOUSE = "社内販売ゾーン"
ZONE_PUSH = "販売強化ゾーン"
ZONE_TO_SINGLE = "単品へ移行"

# 区分ごとに、ツールが何をするか
DO_STOCK = "NE在庫を調整"      # このツールがNEの在庫数を直す（人への依頼は無し）
DO_PROMO = "レビュープレゼントへ"  # 在庫は動かさない。レビュープレゼント用に設定し直す（2026-12-15 本人）
DO_CONSULT = "相談"            # 判定できない（先月の漏れの可能性）。在庫は動かさない

ZONE_RULES = [
    (KIND_SINGLE, None, 0, ZONE_TOO_SHORT, DO_CONSULT, "期限切れ・当月期限",
     "先月のチェック漏れの可能性。どう扱うか相談する"),
    (KIND_SINGLE, 1, 1, ZONE_IN_HOUSE, DO_STOCK, "社内販売ゾーン/在庫落とし（翌月）",
     "NEの在庫から落とし、商品は社内販売の場所へ移す"),
    (KIND_SINGLE, 2, 2, ZONE_PUSH, DO_PROMO, "販売強化ゾーン（翌々月）",
     "レビュープレゼントに使う商品に設定し直す（在庫はそのまま）"),
    (KIND_GIFT, None, 2, ZONE_TOO_SHORT, DO_CONSULT, "贈答用の期限が短すぎ",
     "先月のチェック漏れの可能性。どう扱うか相談する"),
    (KIND_GIFT, 3, 3, ZONE_TO_SINGLE, DO_STOCK, "箱から単品移行（翌々々月）",
     "箱を分解して単品にし、NEの在庫も箱→単品へ移す（化粧箱はストックしておく）"),
]

# NEに送る入出庫履歴の事由（50文字まで）
STOCK_REASON = "賞味期限チェック {ym}（在庫落とし・単品移行・数え直し）"
# 1商品で一度に動かせる数の上限（打ち間違いで大きく動かさないため。箱10個の分解＝単品60個まで）
STOCK_MAX_DELTA = 60

# 既定の対象商品（Driveに shelf_life_items.csv が無いときだけ使う）。
# 贈答用の単品移行先は商品名の内訳から（例: 幅4cm 4袋・幅8cm 2袋 → 0001-01×4／0001-04×2）。
DEFAULT_ITEMS = [
    ("menk0001-01", "ひもかわうどん 幅4cm 1袋（2人前）", KIND_SINGLE, ""),
    ("menk0001-02", "肉汁うどん 1袋（2人前）", KIND_SINGLE, ""),
    ("menk0001-03", "冷汁うどん 1袋（2人前）", KIND_SINGLE, ""),
    ("menk0001-04", "ひもかわうどん 幅8cm 1袋（2人前）", KIND_SINGLE, ""),
    ("menk0001-05", "きのこ汁うどん 1袋（2人前）", KIND_SINGLE, ""),
    ("menk0002-01", "【贈答用】ひもかわうどん 幅4cm 4袋・幅8cm 2袋（12人前）", KIND_GIFT,
     "menk0001-01×4/menk0001-04×2"),
    ("menk0002-02", "【贈答用】肉汁うどん 6袋（12人前）", KIND_GIFT, "menk0001-02×6"),
    ("menk0002-03", "【贈答用】冷汁うどん 6袋（12人前）", KIND_GIFT, "menk0001-03×6"),
    ("menk0002-04", "【贈答用】きのこ汁うどん 6袋（12人前）", KIND_GIFT, "menk0001-05×6"),
]


# ══ 日付 ══════════════════════════════════════════════════

def to_date(v):
    """'2027/2/10'・'2027-02-10'・date・Timestamp を date に。読めなければ None。"""
    if v is None:
        return None
    try:
        if pd.isna(v):          # NaT・NaN（NaT は datetime の仲間に見えるので先に弾く）
            return None
    except (TypeError, ValueError):
        pass
    if isinstance(v, dt.datetime):
        return v.date()
    if isinstance(v, dt.date):
        return v
    if isinstance(v, pd.Timestamp):
        return None if pd.isna(v) else v.date()
    s = str(v).strip()
    if not s or s.lower() in ("nan", "nat", "none"):
        return None
    m = re.match(r"^(\d{4})[/\-.年](\d{1,2})[/\-.月](\d{1,2})", s)
    if not m:
        return None
    try:
        return dt.date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    except ValueError:
        return None


def fmt_date(d):
    return d.strftime("%Y/%m/%d") if d else ""


def add_months(d, n):
    """n か月後の同じ日（無い日は月末に寄せる）。"""
    y, m = divmod(d.month - 1 + n, 12)
    y, m = d.year + y, m + 1
    for day in (d.day, 30, 29, 28):
        try:
            return dt.date(y, m, min(d.day, day))
        except ValueError:
            continue
    raise ValueError(d)


def month_diff(check_date, expiry):
    """期限の月 − チェックした月（日付は見ない）。"""
    return (expiry.year * 12 + expiry.month) - (check_date.year * 12 + check_date.month)


# ══ 判定 ══════════════════════════════════════════════════

def judge_arrival(arrival_date, expiry):
    """入荷時の判定 → (有効日数, 判定文)。"""
    days = (expiry - arrival_date).days
    ok = expiry >= add_months(arrival_date, ARRIVAL_MIN_MONTHS)
    return days, (ARRIVAL_OK if ok else ARRIVAL_SHORT)


def zone_rule(kind, months):
    """種別と有効月数に当たる規則（無ければ None）。"""
    for rule in ZONE_RULES:
        r_kind, lo, hi = rule[0], rule[1], rule[2]
        if r_kind != kind:
            continue
        if lo is not None and months < lo:
            continue
        if hi is not None and months > hi:
            continue
        return rule
    return None


def zone_for(kind, months):
    rule = zone_rule(kind, months)
    return rule[3] if rule else ZONE_NONE


def rule_lines():
    """画面に出す区分の決まり（ZONE_RULES から組み立てる）。"""
    def span(lo, hi):
        if lo is None:
            return f"{hi}か月以内" if hi > 0 else "当月以前"
        if lo == hi:
            return {1: "翌月", 2: "翌々月", 3: "翌々々月"}.get(lo, f"{lo}か月後")
        return f"{lo}〜{hi}か月後"
    out = []
    for kind, lo, hi, zone, to, _head, todo in ZONE_RULES:
        out.append(f"{kind}｜期限が{span(lo, hi)} → **{zone}**（{to}）: {todo}")
    return out


# ══ 対象商品 ═══════════════════════════════════════════════

def default_items_df():
    return pd.DataFrame([
        {"商品コード": c, "商品名": n, "種別": k, "単品移行先": s, "有効": "1",
         "更新日時": "", "更新者": "既定"} for c, n, k, s in DEFAULT_ITEMS],
        columns=ITEM_COLUMNS)


def active_items(items_df):
    """商品コードごとに最新の行を採り、有効なものだけを返す（並びは商品コード順）。"""
    if items_df is None or items_df.empty:
        items_df = default_items_df()
    df = items_df.copy()
    for c in ITEM_COLUMNS:
        if c not in df.columns:
            df[c] = ""
    df = df.fillna("")
    df["_n"] = range(len(df))
    df = df.sort_values("_n").groupby("商品コード", as_index=False).tail(1)
    df = df[df["有効"].astype(str).str.strip().isin(["1", "True", "true", "有効"])]
    return df.drop(columns="_n").sort_values("商品コード").reset_index(drop=True)


def parse_split(text):
    """'menk0001-01×4/menk0001-04×2' → [('menk0001-01', 4), ('menk0001-04', 2)]。"""
    out = []
    for part in re.split(r"[/／、,]", str(text or "")):
        m = re.match(r"^\s*([0-9A-Za-z\-_]+)\s*[×xX*]\s*(\d+)\s*$", part)
        if m:
            out.append((m.group(1), int(m.group(2))))
    return out


# ══ 入荷記録 ═══════════════════════════════════════════════

def effective_arrivals(arr_df):
    """取消されていない「登録」行だけ。"""
    if arr_df is None or arr_df.empty:
        return pd.DataFrame(columns=ARRIVAL_COLUMNS)
    df = arr_df.fillna("")
    cancelled = set(df.loc[df["区分"] == "取消", "取消元ID"].astype(str))
    return df[(df["区分"] == "登録") & (~df["ID"].astype(str).isin(cancelled))]


def build_arrival_rows(entries, arrival_date, order_no, names, user, now=None):
    """画面の入力行 → 追記する行。entries: [{商品コード, 数量, 賞味期限}]。
    入力の誤りは ValueError（どの行が何でダメかを書く）。"""
    now = now or dt.datetime.now()
    errors, rows = [], []
    for i, e in enumerate(entries, 1):
        code = str(e.get("商品コード") or "").strip()
        exp = to_date(e.get("賞味期限"))
        try:
            qty = int(float(e.get("数量") or 0))
        except (TypeError, ValueError):
            qty = 0
        if not code:
            errors.append(f"{i}行目: 商品が選ばれていません")
            continue
        if qty <= 0:
            errors.append(f"{i}行目（{code}）: 数量が入っていません")
            continue
        if not exp:
            errors.append(f"{i}行目（{code}）: 賞味期限が入っていません")
            continue
        if exp <= arrival_date:
            errors.append(f"{i}行目（{code}）: 賞味期限 {fmt_date(exp)} が入荷日以前です")
            continue
        days, verdict = judge_arrival(arrival_date, exp)
        rows.append({
            "ID": f"A{now:%Y%m%d%H%M%S}-{i:02d}", "区分": "登録", "取消元ID": "",
            "登録日時": now.strftime("%Y-%m-%d %H:%M:%S"), "入荷日": fmt_date(arrival_date),
            "発注番号": str(order_no or "").strip(), "商品コード": code,
            "商品名": names.get(code, ""), "数量": qty, "賞味期限": fmt_date(exp),
            "有効日数": days, "判定": verdict, "備考": str(e.get("備考") or "").strip(),
            "登録者": user or ""})
    if errors:
        raise ValueError("\n".join(errors))
    return rows


# ── 入荷の確認（発注どおりならOK、違えばNGで実数と理由） ──
# 2026-12-15 本人: 月次チェックと同じく、そのとおりならチェックするだけ・違うときだけ理由つきで入れる。
ARRIVAL_DIFF_REASONS = ["足りない（後から届く）", "足りない（欠品・キャンセル）", "多く届いた",
                        "破損していた（受け取った数に入れない）", "その他（備考に書く）"]


def arrival_entries(rows):
    """画面の行 → (記録する行 [{商品コード, 数量, 賞味期限, 備考}], 足りない入力 [文], まだの行数)。
    rows: [{商品コード, 発注数, 賞味期限, OK, NG, 実数, 理由, 備考}]
      発注数のある行: OK ＝ 発注数どおり届いた。NG ＝ 実数と理由が要る。
      発注数の無い行（JANで足した・期限違いで足した）: 実数が要る（理由は要らない）。
      賞味期限はどの行も必須（棚に置く前に箱の表示を見て入れる）。"""
    out, problems, pending = [], [], 0
    for r in rows:
        code = str(r.get("商品コード") or "").strip()
        if not code:
            continue
        exp = to_date(r.get("賞味期限"))
        ordered = _int_or_none(r.get("発注数"))
        actual = _int_or_none(r.get("実数"))
        reason = str(r.get("理由") or "").strip()
        note = str(r.get("備考") or "").strip()
        ok, ng = bool(r.get("OK")), bool(r.get("NG"))
        name = f"{code}（期限 {fmt_date(exp) or '未入力'}）"
        if ordered is None:
            if actual is None:
                pending += 1
                continue
            qty, memo = actual, ""
        elif ok and ng:
            problems.append(f"{name}: OKとNGの両方に✅が付いています")
            continue
        elif not (ok or ng):
            pending += 1
            continue
        elif ok:
            qty, memo = ordered, ""
        elif actual is None:
            problems.append(f"{name}: NGの行は実数を入れてください")
            continue
        elif actual == ordered:
            qty, memo = actual, ""
        else:
            if not reason:
                problems.append(f"{name}: 発注{ordered} → 入荷{actual}の理由を選んでください")
                continue
            if reason == ARRIVAL_DIFF_REASONS[-1] and not note:
                problems.append(f"{name}: 理由が「その他」のときは備考に中身を書いてください")
                continue
            qty, memo = actual, f"発注{ordered}→入荷{actual}（{reason}）"
        if not exp:
            problems.append(f"{name}: 賞味期限を入れてください")
            continue
        if qty <= 0:
            continue                      # 1つも届いていない行は記録しない（理由は画面で選んだとおり）
        out.append({"商品コード": code, "数量": qty, "賞味期限": exp,
                    "備考": " / ".join(x for x in (memo, note) if x)})
    return out, problems, pending


# ── 発注番号から入力行を作る（NEの発注明細を読むだけ。仕入伝票はAPIで起票できない＝NEで人が行う） ──
# NE APIの発注・仕入系は検索と件数だけ（developer.next-engine.com/api 2026-12-15 確認）。
PLACEORDER_ROW_EP = "api_v1_placeorder_row/search"
PLACEORDER_FIELDS = ["place_order_row_place_order_id", "place_order_row_goods_id",
                     "place_order_row_goods_name", "place_order_row_place_quantity",
                     "place_order_row_supply_quantity", "place_order_row_cancel_flag"]


def placeorder_params(order_no):
    no = str(order_no or "").strip()
    if not no.isdigit():
        raise ValueError("発注番号は数字で入れてください")
    return {"fields": ",".join(PLACEORDER_FIELDS), "place_order_row_place_order_id-eq": no,
            "limit": "1000"}


def rows_from_placeorder(ne_rows, target_codes):
    """発注明細 → (入力行 [{商品コード, 数量}], 対象外の商品 [文])。商品コードは大文字・小文字を区別しない。
    キャンセルした明細は使わない。同じ商品は数量を合算。数量は発注数（届いた数と違えば画面で直す）。"""
    qty, other = {}, []
    # NEの発注明細は商品コードが大文字で入っていることがある（MENK0001-01。2026-12-15 本番で確認）
    by_lower = {str(c).lower(): c for c in target_codes}
    for r in ne_rows or []:
        if str(r.get("place_order_row_cancel_flag") or "") == "1":
            continue
        code = str(r.get("place_order_row_goods_id") or "").strip()
        try:
            n = int(float(r.get("place_order_row_place_quantity") or 0))
        except (TypeError, ValueError):
            n = 0
        if code.lower() in by_lower:
            code = by_lower[code.lower()]
            qty[code] = qty.get(code, 0) + n
        elif code:
            other.append(code)
    return [{"商品コード": c, "数量": n} for c, n in sorted(qty.items()) if n > 0], sorted(set(other))


def build_cancel_row(arr_df, target_id, reason, user, now=None):
    now = now or dt.datetime.now()
    df = arr_df.fillna("")
    hit = df[(df["ID"].astype(str) == str(target_id)) & (df["区分"] == "登録")]
    if hit.empty:
        raise ValueError(f"取り消す入荷記録 {target_id} が見つかりません")
    if not str(reason or "").strip():
        raise ValueError("取消の理由を書いてください")
    src = hit.iloc[0].to_dict()
    src.update({"ID": f"C{now:%Y%m%d%H%M%S}", "区分": "取消", "取消元ID": str(target_id),
                "登録日時": now.strftime("%Y-%m-%d %H:%M:%S"),
                "備考": str(reason).strip(), "登録者": user or ""})
    return src


# ══ 月次チェック ═══════════════════════════════════════════

def latest_check(checks_df):
    """最新のチェック1回分（チェックIDが最大）。無ければ空のDataFrame。"""
    if checks_df is None or checks_df.empty:
        return pd.DataFrame(columns=CHECK_COLUMNS)
    df = checks_df.fillna("")
    ids = sorted(i for i in df["チェックID"].astype(str).unique() if not i.startswith(FIX_PREFIX))
    if not ids:
        return pd.DataFrame(columns=CHECK_COLUMNS)
    return df[df["チェックID"].astype(str) == ids[-1]]


# ── ロットの付け直し（月次チェックの合間に、1商品のロットを正しい形に直す） ──
# 例: 2026-12-15 冷汁 menk0001-03 の12個がすべて 2027/06/01 だと分かった（本人）。
# チェックIDを L で始め、その商品だけの「前回の残り」を差し替える。ほかの商品には触らない。
FIX_PREFIX = "L"


def build_lot_fix_rows(code, name, lots, reason, user, now=None):
    """lots: [(賞味期限, 数量)] → 記録の行。数量0のロットは使わない。理由は必須。"""
    now = now or dt.datetime.now()
    reason = str(reason or "").strip()
    if not reason:
        raise ValueError("直す理由を書いてください")
    lots = [(to_date(e), int(q)) for e, q in lots if q and int(q) > 0]
    if not lots or any(e is None for e, _q in lots):
        raise ValueError("賞味期限と数量の入ったロットが1つもありません")
    return [{"チェックID": f"{FIX_PREFIX}{now:%Y%m%d%H%M%S}", "保存日時": now.strftime("%Y-%m-%d %H:%M:%S"),
             "チェック日": fmt_date(now.date()), "商品コード": code, "商品名": name, "数量": q,
             "賞味期限": fmt_date(e), "有効月数": "", "区分": ZONE_NONE,
             "備考": f"ロットの付け直し: {reason}", "登録者": user or ""} for e, q in lots]


def base_rows_by_code(checks_df):
    """商品コード → (前回の残りの行, その保存日時)。
    月次チェック（K）は全商品を数えたものとして扱い、そのあとにロットの付け直し（L）があれば
    その商品だけ差し替える。チェックに出てこない商品は「残り無し・その日時以降の入荷だけ」。"""
    if checks_df is None or checks_df.empty:
        return {}, ""
    df = checks_df.fillna("")
    last = latest_check(df)
    k_since = str(last["保存日時"].max()) if not last.empty else ""
    out = {}
    for code, g in last.groupby("商品コード"):
        out[str(code)] = (g, k_since)
    fixes = df[df["チェックID"].astype(str).str.startswith(FIX_PREFIX)]
    for code, g in fixes.groupby("商品コード"):
        fid = sorted(g["チェックID"].astype(str).unique())[-1]
        fg = g[g["チェックID"].astype(str) == fid]
        t = str(fg["保存日時"].max())
        if t > k_since:
            out[str(code)] = (fg, t)
    return out, k_since


def expected_lots(checks_df, arr_df, splits=None):
    """今回数えるロットの見込み ＝ 前回チェックで残っていた数 ＋ そのあと登録された入荷。

    社内販売へ出したロットは除き、単品へ移行した箱は中身を同じ期限の単品ロットとして引き継ぐ（splits）。
    出荷で減った分はここでは引かない（should_be_lots でNEの今の在庫から割り振る）。
    戻り値: [{商品コード, 賞味期限(date), 見込み, 出どころ}]（商品コード→期限の順）
    """
    bases, k_since = base_rows_by_code(checks_df)
    since = {c: t for c, (_g, t) in bases.items()}
    lots = {}
    for _code, (g, _t) in sorted(bases.items()):
        for _, r in g.iterrows():
            exp = to_date(r["賞味期限"])
            try:
                qty = int(float(r["数量"] or 0))
            except (TypeError, ValueError):
                qty = 0
            if not (exp and qty > 0):
                continue
            zone = str(r.get("区分") or "")
            if zone == ZONE_IN_HOUSE:
                continue                      # 社内販売へ出した（NEの在庫からも落とした）
            if zone == ZONE_TO_SINGLE:
                # 箱は分解した。中身は同じ期限の単品のロットとして引き継ぐ
                for c, n in parse_split((splits or {}).get(str(r["商品コード"]), "")):
                    key = (c, exp)
                    lots.setdefault(key, {"見込み": 0, "出どころ": set()})
                    lots[key]["見込み"] += n * qty
                    lots[key]["出どころ"].add(f"{r['商品コード']}を分解")
                continue
            key = (str(r["商品コード"]), exp)
            lots.setdefault(key, {"見込み": 0, "出どころ": set()})
            lots[key]["見込み"] += qty
            lots[key]["出どころ"].add("前回の残り")
    for _, r in effective_arrivals(arr_df).iterrows():
        t = since.get(str(r["商品コード"]), k_since)
        if t and str(r["登録日時"]) <= t:
            continue
        exp = to_date(r["賞味期限"])
        if not exp:
            continue
        key = (str(r["商品コード"]), exp)
        lots.setdefault(key, {"見込み": 0, "出どころ": set()})
        lots[key]["見込み"] += int(float(r["数量"] or 0))
        lots[key]["出どころ"].add(f"入荷 {r['入荷日']}")
    return [{"商品コード": k[0], "賞味期限": k[1], "見込み": v["見込み"],
             "出どころ": "・".join(sorted(v["出どころ"]))}
            for k, v in sorted(lots.items())]


# ── あるべき数（NEの今の在庫から） ──
# 倉庫で数える前に「こうあるべき」をロットごとに出し、合っていればチェックするだけにする（2026-12-15 本人）。
# NEの在庫数は商品コードごとの合計しか分からないので、ロットへの割り振りは先入れ先出しの前提で、
# 売れた分を期限の古いロットから引く（＝NEの在庫を期限の新しいロットから順に埋める）。
UNKNOWN_LOT = "記録に無い分"
DIFF_REASONS = ["破損・廃棄した", "見つからない（紛失）", "記録に無いロットがあった",
                "数え直したら多かった", "その他（備考に書く）"]
DIFF_REASON_OTHER = DIFF_REASONS[-1]


def should_be_lots(lots, ne_stock, codes):
    """lots: expected_lots() の結果（前回の残り＋入荷＝記録上のロット）
    ne_stock: {商品コード: NEの在庫数}。codes: 対象の商品コード（並び順もこれ）
    戻り値: [{商品コード, 賞味期限(date|None), あるべき, 記録上}]（あるべき0のロットは出さない）
      賞味期限 None ＝ NEの方が記録より多い分（UNKNOWN_LOT）。数えるときに期限を入れてもらう。"""
    out = []
    by_code = {}
    for l in lots:
        by_code.setdefault(l["商品コード"], []).append(l)
    for code in codes:
        if code not in ne_stock:
            continue
        left = max(int(ne_stock[code] or 0), 0)
        mine = sorted(by_code.get(code, []), key=lambda l: l["賞味期限"], reverse=True)
        rows = []
        for l in mine:
            n = min(left, int(l["見込み"]))
            left -= n
            if n > 0:
                rows.append({"商品コード": code, "賞味期限": l["賞味期限"], "あるべき": n,
                             "記録上": int(l["見込み"])})
        if left > 0:
            rows.append({"商品コード": code, "賞味期限": None, "あるべき": left, "記録上": 0})
        out.extend(sorted(rows, key=lambda r: (r["賞味期限"] is None, r["賞味期限"] or dt.date.max)))
    return out


def _int_or_none(v):
    try:
        if v is None or (isinstance(v, float) and v != v) or str(v).strip() in ("", "<NA>", "nan"):
            return None
        return int(float(v))
    except (TypeError, ValueError):
        return None


def counted_rows(rows):
    """画面の行 → (数えた結果 [{商品コード, 賞味期限, 数量, あるべき, 理由, 備考}], 足りない入力 [文],
    まだ手を付けていない行の数)。
    rows: [{商品コード, 賞味期限, あるべき, 合っている, NG, 実数, 理由, 備考}]
      合っている（OK）＝ 実数はあるべき数のまま。NG のときだけ実数と理由が要る（その他なら備考も）。
      記録に無い分（期限なし）は、合っていても期限を入れてもらう。"""
    out, problems, pending = [], [], 0
    for r in rows:
        code = str(r.get("商品コード") or "").strip()
        if not code:
            continue
        exp = to_date(r.get("賞味期限"))
        should = _int_or_none(r.get("あるべき")) or 0
        actual = _int_or_none(r.get("実数"))
        reason = str(r.get("理由") or "").strip()
        note = str(r.get("備考") or "").strip()
        name = f"{code}（期限 {fmt_date(exp) or '未入力'}）"
        ok, ng = bool(r.get("合っている")), bool(r.get("NG"))
        if r.get("あるべき") is None or str(r.get("あるべき")) in ("", "<NA>", "nan"):
            ng = True                     # 見つけて足したロットは、数を入れてもらう
        if ok and ng and r.get("あるべき") not in (None, ""):
            problems.append(f"{name}: OKとNGの両方に✅が付いています")
            continue
        if not ng:
            if not ok:
                pending += 1              # まだ数えていない
                continue
            qty, reason = should, ""
        elif actual is None:
            problems.append(f"{name}: NGの行は実数を入れてください")
            continue
        elif actual == should:
            qty, reason = actual, ""
        else:
            qty = actual
            if not reason:
                problems.append(f"{name}: あるべき{should} → 実数{actual}の理由を選んでください")
                continue
            if reason == DIFF_REASON_OTHER and not note:
                problems.append(f"{name}: 理由が「その他」のときは備考に中身を書いてください")
                continue
        if qty < 0:
            problems.append(f"{name}: 実数がマイナスです")
            continue
        if qty > 0 and not exp:
            problems.append(f"{name}: 賞味期限を入れてください（記録に無いロットは棚の表示を見て）")
            continue
        out.append({"商品コード": code, "賞味期限": exp, "数量": qty, "あるべき": should,
                    "理由": reason, "備考": note})
    return out, problems, pending


def count_diffs(counted):
    """あるべき数と実数の差 → {商品コード: (差, 内訳)}。NEの在庫もこの差だけ直す。"""
    acc = {}
    for r in counted:
        d = r["数量"] - r["あるべき"]
        if d:
            n, notes = acc.get(r["商品コード"], (0, []))
            acc[r["商品コード"]] = (n + d, notes + [f"数え直し {d:+d}（{r['理由']}）"])
    return {c: (n, "・".join(notes)) for c, (n, notes) in acc.items() if n}


def check_note(r):
    """記録の備考: あるべき数と違ったら、その数と理由を残す。"""
    parts = []
    if r["数量"] != r["あるべき"]:
        parts.append(f"あるべき{r['あるべき']}→実数{r['数量']}（{r['理由']}）")
    if r["備考"]:
        parts.append(r["備考"])
    return " / ".join(parts)


def judge_check_rows(rows, kinds, check_date):
    """rows: [{商品コード, 数量, 賞味期限}] → 判定を足した行（数量0・期限なしも残す）。"""
    out = []
    for r in rows:
        code = str(r.get("商品コード") or "").strip()
        exp = to_date(r.get("賞味期限"))
        try:
            qty = int(float(r.get("数量") or 0))
        except (TypeError, ValueError):
            qty = 0
        months = month_diff(check_date, exp) if exp else None
        kind = kinds.get(code, "")
        zone = zone_for(kind, months) if (exp and kind) else ZONE_NONE
        if qty <= 0:
            zone = ZONE_NONE
        out.append({"商品コード": code, "数量": qty, "賞味期限": exp,
                    "有効日数": (exp - check_date).days if exp else None,
                    "有効月数": months, "区分": zone, "備考": str(r.get("備考") or "")})
    return out


def _agg(judged, zone):
    acc = {}
    for r in judged:
        if r["区分"] == zone and r["数量"] > 0:
            acc[r["商品コード"]] = acc.get(r["商品コード"], 0) + r["数量"]
    return sorted(acc.items())


def stock_moves(judged, splits, diffs=None):
    """区分 → NEの在庫の動き。
    戻り値: {"moves": [{"code", "delta", "内訳"}], "errors": [文], "promo": [(code, qty)],
             "consult": [文]}
      - 単品へ移行: 贈答用を −箱数、単品移行先を ＋（中身×箱数）
      - 社内販売ゾーン: 単品を −数
      - 数え直し（diffs）: あるべき数と実数の差（破損・紛失・記録に無いロットなど）
    同じ商品コードの動きは1行にまとめる（NEへは1商品1行で送るため）。"""
    net, notes, errors = {}, {}, []

    def add(code, d, note):
        net[code] = net.get(code, 0) + d
        notes.setdefault(code, []).append(note)

    for code, qty in _agg(judged, ZONE_TO_SINGLE):
        parts = parse_split(splits.get(code, ""))
        if not parts:
            errors.append(f"{code}: 単品移行先が設定されていません（対象商品の設定に書いてください）")
            continue
        add(code, -qty, f"箱を{qty}個分解")
        for c, n in parts:
            add(c, n * qty, f"{code}×{qty}から +{n * qty}")
    for code, qty in _agg(judged, ZONE_IN_HOUSE):
        add(code, -qty, f"社内販売へ {qty}")
    for code, (d, note) in sorted((diffs or {}).items()):
        add(code, d, note)
    moves = [{"code": c, "delta": d, "内訳": "・".join(notes[c])}
             for c, d in sorted(net.items()) if d != 0]
    for m in moves:
        if abs(m["delta"]) > STOCK_MAX_DELTA:
            errors.append(f"{m['code']}: 動かす数 {m['delta']} が大きすぎます（±{STOCK_MAX_DELTA}まで）。"
                          "数え間違いでないか確かめてください")
    consult = [f"{r['商品コード']}×{r['数量']}（期限 {fmt_date(r['賞味期限'])}）"
               for r in judged if r["区分"] == ZONE_TOO_SHORT and r["数量"] > 0]
    return {"moves": moves, "errors": errors, "promo": _agg(judged, ZONE_PUSH), "consult": consult}


def adjust_log_rows(result, moves, check_id, reason, user, now=None):
    """NEへの在庫調整の結果 → 記録の行（失敗しても、何が起きたかを残す）。"""
    now = now or dt.datetime.now()
    by_code = {r["code"]: r for r in result.get("results") or []}
    before = result.get("before") or {}
    rows = []
    for m in moves:
        r = by_code.get(m["code"], {})
        b = r.get("before", (before.get(m["code"]) or {}).get("stock_quantity", ""))
        status = ("反映済み" if r.get("ok") else
                  ("ずれあり" if r else f"送っていない（{result.get('error') or '不明'}）"))
        rows.append({"実行日時": now.strftime("%Y-%m-%d %H:%M:%S"), "チェックID": check_id,
                     "商品コード": m["code"], "調整数": m["delta"], "NE在庫_前": b,
                     "NE在庫_後": r.get("after", ""), "結果": status, "内訳": m["内訳"],
                     "事由": reason, "キューID": result.get("que_id", ""), "登録者": user or ""})
    return rows


def stock_reason(check_date):
    return STOCK_REASON.format(ym=check_date.strftime("%Y/%m"))


def build_check_rows(judged, check_date, names, user, now=None):
    now = now or dt.datetime.now()
    cid = f"K{now:%Y%m%d%H%M%S}"
    rows = []
    for r in judged:
        if not r["商品コード"] or not r["賞味期限"]:
            continue
        rows.append({"チェックID": cid, "保存日時": now.strftime("%Y-%m-%d %H:%M:%S"),
                     "チェック日": fmt_date(check_date), "商品コード": r["商品コード"],
                     "商品名": names.get(r["商品コード"], ""), "数量": r["数量"],
                     "賞味期限": fmt_date(r["賞味期限"]), "有効月数": r["有効月数"],
                     "区分": r["区分"], "備考": r["備考"], "登録者": user or ""})
    if not rows:
        raise ValueError("保存する行がありません（商品と賞味期限が入った行が1つも無い）")
    return rows


# ══ 旧「賞味期限管理」シートからの取込（1回だけ） ═══════════════════
# 区分は旧シートの値ではなく今の決まりで付け直し、食い違ったら備考に旧シートの区分を残す。
# 2026-12-15 の確認: 入荷31件・チェック100行（11回分）で、判定・区分とも旧シートと全件一致。

OLD_SHEET_TABS = ("入荷チェック", "賞味期限チェック")


IMPORTER = "旧シート取込"


def _code(text):
    return str(text or "").strip().split(" ")[0]


def arrivals_from(df):
    rows = []
    for i, r in df.iterrows():
        code, d, exp = _code(r.get("商品")), to_date(r.get("入荷日")), to_date(r.get("賞味期限"))
        if not code or not d or not exp:
            continue
        days, verdict = judge_arrival(d, exp)
        order = str(r.get("発注番号") or "").strip()
        rows.append({"ID": f"A-import-{i:04d}", "区分": "登録", "取消元ID": "",
                     "登録日時": f"{d:%Y-%m-%d} 00:00:00", "入荷日": fmt_date(d),
                     "発注番号": "" if order.lower().startswith("x") else order,
                     "商品コード": code, "商品名": "", "数量": int(float(r.get("数量") or 0)),
                     "賞味期限": fmt_date(exp), "有効日数": days, "判定": verdict,
                     "備考": str(r.get("備考") or "").strip(), "登録者": IMPORTER})
    return rows


def checks_from(df, kinds):
    rows = []
    for _, r in df.iterrows():
        code, d, exp = _code(r.get("商品")), to_date(r.get("チェック日")), to_date(r.get("期限"))
        if not code or not d or not exp:
            continue
        qty = int(float(r.get("数量") or 0))
        months = month_diff(d, exp)
        zone = zone_for(kinds.get(code, ""), months)
        old = [str(r.get(c) or "").strip() for c in df.columns
               if "チェック" in str(c) and str(c) != "チェック日"]
        old = next((o for o in old if o and o not in ("-", "\\-")), ZONE_NONE)
        note = str(r.get("備考") or "").strip()
        if not old.startswith(zone[:4]) and not (old == "-" and zone == ZONE_NONE):
            note = (note + " " if note else "") + f"旧シートの区分: {old}"
        rows.append({"チェックID": f"K{d:%Y%m%d}235900", "保存日時": f"{d:%Y-%m-%d} 23:59:00",
                     "チェック日": fmt_date(d), "商品コード": code, "商品名": "",
                     "数量": qty, "賞味期限": fmt_date(exp), "有効月数": months, "区分": zone,
                     "備考": note, "登録者": IMPORTER})
    return rows



def old_sheet_csv_url(sheet_url, tab):
    """スプレッドシートのURL → タブをCSVで読むURL（リンクを知っていれば読める共有のときだけ使える）。"""
    import urllib.parse
    m = re.search(r"/spreadsheets/d/([A-Za-z0-9_-]+)", str(sheet_url))
    if not m:
        raise ValueError("スプレッドシートのURLではありません")
    return (f"https://docs.google.com/spreadsheets/d/{m.group(1)}/gviz/tq?tqx=out:csv&sheet="
            + urllib.parse.quote(tab))


def import_rows(arrivals_df, checks_df):
    kinds = {c: k for c, _n, k, _s in DEFAULT_ITEMS}
    return arrivals_from(arrivals_df.fillna("")), checks_from(checks_df.fillna(""), kinds)


# ══ 保存先（Drive） ═════════════════════════════════════════

def read_csv(store, name, columns):
    """store.read(name) → bytes or None（ファイルが無い）。読めないときは例外のまま上げる。"""
    data = store.read(name)
    if data is None:
        return pd.DataFrame(columns=columns)
    df = pd.read_csv(io.BytesIO(data), dtype=str, encoding="utf-8-sig").fillna("")
    for c in columns:
        if c not in df.columns:
            df[c] = ""
    return df


def append_rows(store, name, columns, rows):
    """既存の行は一切変えずに末尾へ足す（読み直してから書くので、先に足された行も消さない）。"""
    cur = read_csv(store, name, columns)
    add = pd.DataFrame(rows).astype(str)
    order = list(columns) + [c for c in cur.columns if c not in columns]
    out = pd.concat([cur, add], ignore_index=True).reindex(columns=order).fillna("")
    if len(out) < len(cur) + len(rows):   # 念のため: 追記で行が減ることは無い
        raise RuntimeError(f"{name}: 追記後の行数が合いません")
    store.write(name, out.to_csv(index=False).encode("utf-8-sig"))
    return len(rows)


class DriveStore:
    """商品マスタと同じDriveフォルダにCSVを置く。"""

    def __init__(self, folder_id):
        self.folder_id = folder_id

    def read(self, name):
        from lib.invoice import drive_master
        f = drive_master.find_file(name, self.folder_id)
        if not f:
            return None
        return drive_master.download_bytes(f["id"])

    def write(self, name, data):
        from lib.invoice import drive_master
        drive_master.upload_or_replace(data, name, self.folder_id, mimetype="text/csv")
