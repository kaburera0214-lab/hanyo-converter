# -*- coding: utf-8 -*-
"""
NEの在庫数の加減算（商品マスタ一括登録の zaiko_su）。土日祝出荷の依頼（batch/weekend_ship_ne.py）と、
入荷登録の賞味期限チェック（lib/receiving/shelf_life_ui.py）が使う。

商品マスタ一括登録の zaiko_su は「加算/減算値」で、上書きではない（NEマニュアル 8588 No.51・12616、2026-11-30 確認）。
送るのは syohin_code・zaiko_su・nyusyukko_riyu だけ。安全のため、次のどれかが1件でもあれば何も送らない:
  - NEに無い商品コード（missing）
  - フリー在庫を超える減算（short）
  - expect（確認したときの在庫数）と今の在庫数が違う（moved）＝二重に送っても二重に減らない
通信エラーやタイムアウトでも自動では送り直さない（読み直した在庫数を結果に書く）。

call(endpoint, params) は NE API を1回呼ぶ関数（画面なら lib.ne_api.client.call、
バッチなら回数を数える budget.call）。
"""
import time

from lib.ne_api import goods

SEARCH_EP = "api_v1_master_goods/search"
UPLOAD_EP = "api_v1_master_goods/upload"
QUE_EP = "api_v1_system_que/search"
READ_FIELDS = ["goods_id", "goods_name", "stock_quantity", "stock_allocation_quantity",
               "stock_free_quantity"]
MAX_ITEMS = 50
MAX_DELTA = 20


def read(call, codes):
    """商品コード → NEの在庫の行（goods_id は大文字小文字も一致したものだけ）。"""
    rows, offset, page = [], 0, 10000
    while True:
        data = call(SEARCH_EP, {"fields": ",".join(READ_FIELDS), "limit": str(page),
                                "offset": str(offset), "goods_id-in": ",".join(codes)}
                    ).get("data") or []
        rows.extend(data)
        if len(data) < page:
            break
        offset += page
    return {str(r["goods_id"]): r for r in rows}


def validate(items, reason, max_delta=MAX_DELTA):
    if not items or len(items) > MAX_ITEMS:
        raise ValueError("items は1〜{}件です".format(MAX_ITEMS))
    if not reason or len(reason) > 50:
        raise ValueError("reason（入出庫履歴の事由）は1〜50文字です")
    if any(i["delta"] == 0 or abs(i["delta"]) > max_delta for i in items):
        raise ValueError("delta は 0 以外・±{} までです".format(max_delta))
    codes = [i["code"] for i in items]
    if len({c.lower() for c in codes}) != len(codes):
        raise ValueError("同じ商品コードが2回あります")


def adjust(call, items, reason, dry_run=False, sleep=time.sleep, interval=15, tries=20,
           first_wait=None, max_delta=MAX_DELTA):
    """items=[{"code","delta","expect"}]（dry_run のときは expect 不要）。結果の dict を返す。"""
    items = [{"code": str(i["code"]).strip(), "delta": int(i["delta"]),
              "expect": None if dry_run else int(i["expect"])} for i in items or []]
    reason = str(reason or "").strip()
    validate(items, reason, max_delta)
    codes = [i["code"] for i in items]

    before = read(call, codes)
    missing = [c for c in codes if c not in before]
    if missing:
        return {"ok": False, "error": "missing", "detail": "NEに無い商品コード（大文字小文字も一致が必要）",
                "codes": missing}
    short = [i["code"] for i in items
             if i["delta"] < 0 and int(before[i["code"]]["stock_free_quantity"]) + i["delta"] < 0]
    if short:
        return {"ok": False, "error": "short", "detail": "フリー在庫を超える減算です", "codes": short,
                "before": before}
    if dry_run:
        return {"ok": True, "dry_run": True, "before": before}
    moved = [i["code"] for i in items if int(before[i["code"]]["stock_quantity"]) != i["expect"]]
    if moved:
        return {"ok": False, "error": "moved", "detail": "在庫数が確認時から変わっています", "codes": moved,
                "before": before}
    data = goods.build_csv([{"syohin_code": i["code"], "zaiko_su": i["delta"], "nyusyukko_riyu": reason}
                            for i in items])
    res = call(UPLOAD_EP, {"data_type": "csv", "data": data, "wait_flag": "1"})
    que, last = str(res.get("que_id") or ""), {}
    for n in range(tries):
        sleep(first_wait if (n == 0 and first_wait is not None) else interval)
        rows = call(QUE_EP, {"fields": "que_id,que_status_id,que_message", "que_id-eq": que}).get("data") or []
        last = rows[0] if rows else {}
        if str(last.get("que_status_id")) in ("2", "-1"):
            break
    after = read(call, codes)
    results = [{"code": i["code"], "delta": i["delta"],
                "before": int(before[i["code"]]["stock_quantity"]),
                "after": int(after[i["code"]]["stock_quantity"])} for i in items]
    for r in results:            # 間に受注の出荷が入ると差がずれるので、ずれは見えるように残す
        r["ok"] = r["after"] - r["before"] == r["delta"]
    return {"ok": str(last.get("que_status_id")) == "2" and all(r["ok"] for r in results),
            "que_id": que, "que": last, "results": results}
