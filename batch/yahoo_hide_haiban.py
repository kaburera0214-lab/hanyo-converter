#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
単発バッチ: Yahoo で「NEは廃盤（ﾒｰｶｰ取扱中止）・在庫0」なのに公開中の商品を、非公開にする（2026-12-14 ユーザー決定）。

  python batch/yahoo_hide_haiban.py          # ドライラン（件数だけ出す・何も送らない）
  python batch/yahoo_hide_haiban.py --live   # 本番: 項目指定（type=4）で display=0 を送り、反映を予約する

決まり（AIworkspace/rakuten-nouki-guard/src/rules.py と同じ）:
  - Yahoo で公開中（display=1）の商品だけ
  - NE の区分は個別商品コード（無ければ商品コード、セットなら構成品）で見る。1つでも ﾒｰｶｰ取扱中止 なら廃盤
  - NE のフリー在庫が1つでもあれば売り切るまで公開のまま
  - NO_TOUCH の仕入先は何もしない（決まりを詰めている途中）
  - NE で区分を決められない商品は触らない
入力は Drive の最新 yahoo_leadtime_*.csv（yahoo-leadtime-dump）・master_auto_*.csv・setgoods_auto_*.csv。

項目指定アップロードは CSV に書いた列（code・display）だけを変える。商品登録API（送らなかった項目を初期値で上書きする）と uploadItemFile の上書き（type=2）は使わない（使用禁止。CLAUDE.md）。
公開リポジトリなので、商品コードはログに出さない。送った一覧は Drive に yahoo_hide_haiban_YYYYMMDD_NNN.csv で残す。
"""
import argparse
import csv
import io
import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from batch import st_shim                          # noqa: E402
st_shim.install()

from lib import master_store                       # noqa: E402
from lib.invoice import drive_master               # noqa: E402
from lib.yahoo_api import item_upload             # noqa: E402
from lib.yahoo_api import items as yitems          # noqa: E402

TAG = "[yahoo_hide_haiban]"
# 決まりを詰めている途中の仕入先。廃盤の非公開も発送日も触らない（2026-12-21）。
# p003 の廃盤だけ外す例外は 2026-12-17 に廃止（廃番の連絡があった商品だけがﾒｰｶｰ取扱中止になった）
NO_TOUCH = {"m005"}
CHUNK = 5000          # 1回で送る（続けて送ると「アップロード中のため更新できません」で弾かれる）
BUSY_WAIT, BUSY_TRIES = 60, 15
# 推定を人の目で直したもの（2026-12-14 推定一覧 yahoo_hide_category_plan_20261214_001 を見て）
#   ふうせんヘリコプター（理科の工作キット）が同一JANの他店の登録から「三線弦」になった → その他おもちゃ
#   洗えるビーンズコレクション（キャラクターのぬいぐるみ）の2つが「その他おもちゃ」になった → シリーズの他と同じぬいぐるみ
#   2159・4249 は Yahoo のプロダクトカテゴリとしては存在しない（U-001-0363）→ 近い連番の店内商品が使っている番号にする
#     artc4162 → 2651（artc4161 フィンガーブラックライト＝理科教材）／artc3708 ヘアターバン → 2960（artc4154〜 はちまき）
CATEGORY_OVERRIDES = {"artc4162": 2651, "artc3708": 2960, "shad8109": 2134, "shad8112": 2134}


def _latest(prefix):
    files = sorted(drive_master.list_files(master_store.folder_id(), prefix), key=lambda f: f["name"])
    if not files:
        raise RuntimeError(f"Drive に {prefix}* がありません")
    f = files[-1]
    text = drive_master.download_bytes(f["id"]).decode("utf-8-sig")
    return list(csv.DictReader(io.StringIO(text))), f["name"]


def sub_codes(field):
    return [p.rsplit("=", 1)[1].strip().lower() for p in (field or "").split("&") if "=" in p]


def targets(yrows, ne, sets):
    out, unknown = [], 0
    for r in yrows:
        if r.get("display") != "1":
            continue
        codes = sub_codes(r.get("sub-code", "")) or [r["code"].lower()]
        rows = []
        for c in codes:
            rows += [ne[c]] if c in ne else [ne.get(x) for x in sets.get(c, [None])]
        if not rows or any(x is None for x in rows):
            unknown += 1
            continue
        if not any(x.get("取扱区分") == "ﾒｰｶｰ取扱中止" for x in rows):
            continue
        if rows[0].get("仕入先コード") in NO_TOUCH:
            continue
        # 注文を受けられる選択肢（受発注）が1つでもあれば隠さない。show_plan と同じ基準にしないと、戻した商品をまた隠す（2026-12-22）
        if has_order_choice(codes, ne, sets):
            continue
        if any(int(float(x.get("フリー在庫数") or 0)) > 0 for x in rows):
            continue
        out.append(r["code"])
    return out, unknown


# 発送日情報管理番号（ストアクリエイターPro > カート設定 > お届け情報設定。2026-12-14 に画面で確認）
LT_INSTOCK = {"1", "4", "1000", "2000"}   # 当日〜2日以内＝在庫商品の発送日
LT_STOCK, LT_ORDER, LT_DIRECT = "4", "17", "8"   # 翌日発送／12〜14日（メーカー在庫）／5〜7日（直送）


def ne_class(rows):
    """rakuten-nouki-guard の rules.ne_class と同じ決まり"""
    if not rows or any(x is None for x in rows):
        return None
    ks = [(x.get("商品区分", ""), x.get("取扱区分", "")) for x in rows]
    if any(m == "ﾒｰｶｰ取扱中止" for _, m in ks):
        return "廃盤"
    if any(g == "受注発注" for g, _ in ks):
        return "受発注"
    if any(m == "取扱中止" for _, m in ks):
        return "欠品"
    if all(g == "通常" and m == "取扱中" for g, m in ks):
        return "在庫"
    return None


def has_order_choice(codes, ne, sets):
    """選択肢（SKU）のうち、注文を受けてから取り寄せるもの（受発注）が1つでもあるか"""
    return any(ne_class([ne[c]] if c in ne else [ne.get(x) for x in sets.get(c, [None])]) == "受発注" for c in codes)


def leadtime_plan(yrows, ne, sets):
    """NE区分と食い違う公開中商品の発送日（2026-12-14 楽天と同じ決まり：受発注→取寄せ・在庫品と廃盤在庫あり→在庫の発送日・空欄→入れる）。
    受発注は 17（12〜14日）、fuji で始まる仕入先は直送なので 8（5〜7日）。欠品と NO_TOUCH の仕入先は触らない"""
    out = []
    for r in yrows:
        if r.get("display") != "1":
            continue
        codes = sub_codes(r.get("sub-code", "")) or [r["code"].lower()]
        rows = []
        for c in codes:
            rows += [ne[c]] if c in ne else [ne.get(x) for x in sets.get(c, [None])]
        cls = ne_class(rows)
        # Yahooの発送日は商品に1つ。廃盤の色と混ざっていても、取り寄せる色があれば取り寄せの日数にする（翌日発送と出さない。2026-12-22）
        if cls is not None and has_order_choice(codes, ne, sets):
            cls = "受発注"
        if cls in (None, "欠品"):
            continue
        sup = (rows[0].get("仕入先コード") or "").lower()
        if sup in NO_TOUCH:
            continue
        cur = r.get("lead-time-instock", "")
        if cls in ("在庫", "廃盤"):
            if cur not in LT_INSTOCK:
                out.append((r["code"], cls, cur, LT_STOCK))
        elif cur in LT_INSTOCK or cur == "":
            out.append((r["code"], cls, cur, LT_DIRECT if sup.startswith("fuji") else LT_ORDER))
    return out


def show_plan(yrows, hidden, ne, sets):
    """自分たちが非公開にした商品（送った一覧 yahoo_hide_haiban_* にあるもの）のうち、NEで売れる区分に戻ったもの（2026-12-22）。
    前から非公開だった商品は理由が分からないので触らない。戻り値 [(商品, 発送日)]。発送日は公開中の商品と同じ決まりでそろえる"""
    back = []
    for r in yrows:
        if r.get("display") != "0" or r["code"].lower() not in hidden:
            continue
        codes = sub_codes(r.get("sub-code", "")) or [r["code"].lower()]
        classes, free = [], 0
        for c in codes:
            rows = [ne[c]] if c in ne else [ne.get(x) for x in sets.get(c, [None])]
            cls = ne_class(rows)
            classes.append(cls)
            if cls == "在庫":
                free = max(free, min(int(float(x.get("フリー在庫数") or 0)) for x in rows))
        if None in classes or not ("受発注" in classes or free > 0):
            continue
        back.append({**r, "display": "1"})
    lead = {c: new for c, _, _, new in leadtime_plan(back, ne, sets)}
    touchable = [r for r in back if (ne.get((sub_codes(r.get("sub-code", "")) or [r["code"].lower()])[0]) or {}).get("仕入先コード") not in NO_TOUCH]
    return [(r["code"], lead.get(r["code"], r.get("lead-time-instock", ""))) for r in touchable]


def show_recovered(live):
    yrows, yname = _latest("yahoo_leadtime_")
    mrows, _ = _latest("master_auto_")
    srows, _ = _latest("setgoods_auto_")
    ne = {r["商品コード"].lower(): r for r in mrows}
    sets = {}
    for r in srows:
        sets.setdefault(r["セット商品コード"].lower(), []).append(r["構成商品コード"].lower())
    hidden = set()
    for f in drive_master.list_files(master_store.folder_id(), "yahoo_hide_haiban_"):
        if f["name"].startswith("yahoo_hide_haiban_"):
            text = drive_master.download_bytes(f["id"]).decode("utf-8-sig")
            hidden |= {r["code"].lower() for r in csv.DictReader(io.StringIO(text)) if r.get("display") == "0"}
    if not hidden:
        raise SystemExit("自分たちが非公開にした一覧が読めません")
    plan = show_plan(yrows, hidden, ne, sets)
    print(f"{TAG} 入力 {yname}・非公開にした一覧 {len(hidden)}商品 → 公開に戻す {len(plan)}商品", flush=True)
    if any(not lt for _, lt in plan):
        raise SystemExit("発送日を決められない商品があるので止めます")
    if not live or not plan:
        print(f"{TAG} ドライラン。何も送っていません", flush=True)
        return
    body = "code,display,lead-time-instock\r\n" + "".join(f"{c},1,{lt}\r\n" for c, lt in plan)
    name = drive_master.upload_versioned(body.encode("utf-8"), "yahoo_show_recovered", master_store.folder_id())
    print(f"{TAG} 送る一覧を {name} に保存", flush=True)
    for t in range(BUSY_TRIES):
        try:
            ok, errors = item_upload.upload_field_specified(body.encode("cp932"), "show_recovered.csv")
            break
        except Exception as e:  # noqa: BLE001
            if "アップロード中" not in str(e) or t == BUSY_TRIES - 1:
                raise
            time.sleep(BUSY_WAIT)
    pub_ok, _, _ = yitems.reserve_publish_retry()
    print(f"{TAG} アップロード {'受付' if ok else '要確認 ' + '／'.join(str(e)[:120] for e in errors[:3])}・反映の予約 {'受付' if pub_ok else '要確認'}", flush=True)
    if not ok or not pub_ok:
        raise SystemExit("送れませんでした")


def fix_leadtime(live):
    yrows, yname = _latest("yahoo_leadtime_")
    mrows, _ = _latest("master_auto_")
    srows, _ = _latest("setgoods_auto_")
    ne = {r["商品コード"].lower(): r for r in mrows}
    sets = {}
    for r in srows:
        sets.setdefault(r["セット商品コード"].lower(), []).append(r["構成商品コード"].lower())
    plan = leadtime_plan(yrows, ne, sets)
    from collections import Counter
    print(f"{TAG} 入力 {yname} → 発送日を直す {len(plan)}商品", flush=True)
    for (cls, cur, new), n in Counter((c, cur or "空欄", new) for _, c, cur, new in plan).most_common():
        print(f"{TAG}   NE {cls}・今 {cur} → {new}：{n}商品", flush=True)
    if not live or not plan:
        print(f"{TAG} ドライラン。何も送っていません", flush=True)
        return
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(["code", "ne_class", "lead-time-instock_before", "lead-time-instock_after"])
    w.writerows(plan)
    name = drive_master.upload_versioned(buf.getvalue().encode("utf-8"), "yahoo_fix_leadtime", master_store.folder_id())
    print(f"{TAG} 変える前と後を {name} に保存", flush=True)
    body = "code,lead-time-instock\r\n" + "".join(f"{c},{new}\r\n" for c, _, _, new in plan)
    for t in range(BUSY_TRIES):
        try:
            ok, errors = item_upload.upload_field_specified(body.encode("cp932", errors="replace"), "fix_leadtime.csv")
            break
        except Exception as e:  # noqa: BLE001
            if "アップロード中" not in str(e) or t == BUSY_TRIES - 1:
                raise
            print(f"{TAG} 処理中のため{BUSY_WAIT}秒待つ（{t + 1}回目）", flush=True)
            time.sleep(BUSY_WAIT)
    print(f"{TAG} アップロード {len(plan)}商品 {'受付' if ok else '要確認 ' + '／'.join(str(e)[:120] for e in errors[:3])}", flush=True)
    pub_ok, busy, errs = yitems.reserve_publish_retry()
    print(f"{TAG} 反映の予約: {'受付' if pub_ok else '要確認'}", flush=True)
    if not ok or not pub_ok:
        raise SystemExit("送れませんでした")


def fix_category(live):
    """カテゴリ未設定で弾かれた商品に、推定したプロダクトカテゴリと display=0 を一緒に送る（2026-12-14 ユーザー「カテゴリを埋めて隠す」）。
    推定は category_repair（連番の近い店内商品 → 同一JAN → 商品名の類似）。推定の一覧は Drive に残し、ログには商品コードを出さない。"""
    from lib.yahoo_api import category_repair, upload_check
    codes = []
    for c in upload_check.recent_item_checks(5):
        if c["error_num"]:
            codes += [e["data_key"] for e in upload_check.check_errors(c["check_id"]) if e["code"] in ("U-001-0291", "U-001-0363")]
    codes = list(dict.fromkeys(x.strip().lower() for x in codes if x))
    if not codes:
        print(f"{TAG} カテゴリ未設定で弾かれた商品はありません", flush=True)
        return
    plans, failures = category_repair.plan_categories(codes)
    for code, cat in CATEGORY_OVERRIDES.items():
        if code in plans:
            plans[code] = {**plans[code], "category_id": cat, "category_name": "", "source": "人の目で修正", "score": None}
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(["code", "name", "product-category", "category_name", "source", "score", "reason"])
    for code, p in plans.items():
        w.writerow([code, p.get("name", ""), p["category_id"], p.get("category_name", ""), p.get("source", ""), p.get("score"), p.get("reason", "")])
    for code, err in failures.items():
        w.writerow([code, "", "", "", "推定できず", "", err[:200]])
    name = drive_master.upload_versioned(buf.getvalue().encode("utf-8"), "yahoo_hide_category_plan", master_store.folder_id())
    print(f"{TAG} 対象 {len(codes)}商品・推定できた {len(plans)}・できず {len(failures)}。一覧 {name}", flush=True)
    for i, p in enumerate(plans.values(), 1):
        print(f"{TAG}   {i}: カテゴリ {p['category_id']} {p.get('category_name', '')} 根拠 {p.get('source')} 類似度 {p.get('score')}", flush=True)
    if not live:
        print(f"{TAG} ドライラン。何も送っていません", flush=True)
        return
    body = "code,display,product-category\r\n" + "".join(f"{c},0,{p['category_id']}\r\n" for c, p in plans.items())
    ok, errors = item_upload.upload_field_specified(body.encode("cp932", errors="replace"), "hide_haiban_category.csv")
    print(f"{TAG} アップロード {len(plans)}商品 {'受付' if ok else '要確認 ' + '／'.join(str(e)[:120] for e in errors[:3])}", flush=True)
    pub_ok, busy, errs = yitems.reserve_publish_retry()
    print(f"{TAG} 反映の予約: {'受付' if pub_ok else '要確認'}", flush=True)
    if not ok or not pub_ok:
        raise SystemExit("送れませんでした")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--live", action="store_true")
    ap.add_argument("--fix-category", action="store_true",
                    help="直近のアップロードでカテゴリ未設定（U-001-0291）で弾かれた商品のカテゴリを推定する。--live と一緒なら送る")
    ap.add_argument("--fix-leadtime", action="store_true", help="NE区分と食い違う発送日を直す。--live と一緒なら送る")
    ap.add_argument("--show-recovered", action="store_true", help="自分たちが非公開にした商品のうち、NEで売れる区分に戻ったものを公開に戻す。--live と一緒なら送る")
    ap.add_argument("--probe", help="商品コード（カンマ区切り）の前後8件のカテゴリを読む")
    ap.add_argument("--check", action="store_true", help="直近のアップロードの行ごとのエラーを件数で出す（商品コードは出さない）")
    a = ap.parse_args()
    if a.probe:
        # 近い連番の店内商品が実際に使っているプロダクトカテゴリ（Yahoo に存在すると分かっている番号）を読む
        from lib.yahoo_api import category_repair
        for base in a.probe.split(","):
            pre, num = base[:-4], int(base[-4:])
            for n in range(num - 8, num + 9):
                try:
                    it = category_repair.get_item(f"{pre}{n:04d}")
                    print(f"{TAG} {pre}{n:04d} カテゴリ {it.get('product_category')} {str(it.get('name'))[:24]}", flush=True)
                except Exception as e:  # noqa: BLE001
                    pass
        return
    if a.fix_category:
        return fix_category(a.live)
    if a.show_recovered:
        return show_recovered(a.live)
    if a.fix_leadtime:
        return fix_leadtime(a.live)
    if a.check:
        from collections import Counter
        from lib.yahoo_api import upload_check
        for c in upload_check.recent_item_checks(3):
            errs = upload_check.check_errors(c["check_id"]) if c["error_num"] else []
            print(f"{TAG} チェック {c['update_time']} 状態{c['status']} エラー{c['error_num']}件", flush=True)
            for (code, field, msg), n in Counter((e["code"], e["field"], e["message"]) for e in errs).most_common():
                print(f"{TAG}   {n}件 {code} {field} {msg[:150]}", flush=True)
        return
    yrows, yname = _latest("yahoo_leadtime_")
    mrows, mname = _latest("master_auto_")
    srows, sname = _latest("setgoods_auto_")
    ne = {r["商品コード"].lower(): r for r in mrows}
    sets = {}
    for r in srows:
        sets.setdefault(r["セット商品コード"].lower(), []).append(r["構成商品コード"].lower())
    codes, unknown = targets(yrows, ne, sets)
    print(f"{TAG} 入力 {yname}・{mname}・{sname}", flush=True)
    print(f"{TAG} 公開中 {sum(1 for r in yrows if r.get('display') == '1')}商品 → 非公開にする {len(codes)}商品"
          f"（NEで区分を決められず触らない {unknown}商品）", flush=True)
    if not a.live:
        print(f"{TAG} ドライラン。何も送っていません", flush=True)
        return
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(["code", "display"])
    w.writerows([[c, 0] for c in codes])
    name = drive_master.upload_versioned(buf.getvalue().encode("utf-8"), "yahoo_hide_haiban", master_store.folder_id())
    print(f"{TAG} 送る一覧を {name} に保存", flush=True)
    ng = 0
    for i in range(0, len(codes), CHUNK):
        chunk = codes[i:i + CHUNK]
        body = "code,display\r\n" + "".join(f"{c},0\r\n" for c in chunk)
        for t in range(BUSY_TRIES):       # 前のアップロード・反映の処理中は待つ（相手側の都合なので回数に余裕を持たせる）
            try:
                ok, errors = item_upload.upload_field_specified(body.encode("cp932", errors="replace"), "hide_haiban.csv")
                break
            except Exception as e:  # noqa: BLE001
                if "アップロード中" not in str(e) or t == BUSY_TRIES - 1:
                    raise
                print(f"{TAG} 処理中のため{BUSY_WAIT}秒待つ（{t + 1}回目）", flush=True)
                time.sleep(BUSY_WAIT)
        print(f"{TAG} アップロード {i + len(chunk)}/{len(codes)} {'受付' if ok else '要確認'}"
              f"{'' if ok else ' ' + '／'.join(str(e)[:120] for e in errors[:3])}", flush=True)
        ng += 0 if ok else 1
    pub_ok, busy, errs = yitems.reserve_publish_retry()
    print(f"{TAG} 反映の予約: {'受付' if pub_ok else '要確認'}{'（混雑）' if busy else ''} {'／'.join(str(e)[:120] for e in errs[:3])}", flush=True)
    # 反映は非同期。確かめるのは、このあと yahoo-leadtime-dump を回して display が 0 になったかを見る
    if ng or not pub_ok:
        raise SystemExit(f"受け付けられなかったアップロード {ng}回・反映の予約 {pub_ok}")


if __name__ == "__main__":
    main()
