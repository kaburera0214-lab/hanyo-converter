#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
土日祝出荷（weekend-shipping）の NE API 担当。

【なぜ GitHub Actions で動くか】
  NE のトークンは呼ぶたびに入れ替わり、置き場所が2つあると片方が古くなって止まる。
  だから NE を呼ぶのはこのリポジトリの Actions だけにしている（延命・受注明細と同じ）。
  土日祝の出荷を回す本体（AIworkspace\\weekend-shipping）はローカルPCで動くので、
  PC → Drive に「指示ファイル」を置き、ここがそれを拾って NE を呼び、結果を Drive に返す。

【このリポジトリは公開】
  ログに受注の中身（伝票番号・氏名・住所・メール・送り状番号）を出さない。
  出すのは件数・指示ファイルの名前・エラーの種類だけ。中身は Drive（非公開）にだけ置く。

【NEの画面は触らない】
  NE 利用規約 第24条1項(17)。ここで使うのは公式 API だけ。

【NE API の無料枠】
  月1000回まで無料。1つの指示で使ってよい回数を JOB_BUDGET で決め、超える指示は
  途中で止めて「どこまでやったか」を結果に書く（黙って全部やったことにしない）。
  伝票の更新・出荷確定は bulkupdate / bulkupdateshipped でまとめて送る（1回1000件まで）。1件ずつだと
  本番の1日（40件）で約165回かかり、2026-11-22 に無料枠を超えた。まとめて送れないときだけ1件ずつに戻す。

PC → ここ（指示・出荷日の一覧）: 共通の置き場（Supabase shared_secrets）に Fernet で暗号化して追記
  weekend_ship_job      {"id": "...", "kind": "ping|snapshot|apply|ship", "dry_run": bool, ...}（最新の1行だけ見る）
  weekend_ship_calendar {"ship_dates": ["2026-11-21", ...]}
ここ → PC（結果）: ドライブ weekend_ship/ws_result_<id>.json・待受の印 ws_ne_alive.json（数分おき）
  ※ ドライブで往復しないのは、両方の Google 認可が drive.file で、相手のアプリが作ったファイルが見えないため

起動: PC が枝 weekend-ship-trigger に合図を push する（weekend-ship-trigger.yml・数十秒で起動）。
      時刻指定の起動（7:40・12:00）は 2026-11-19 に外した（weekend-ship-ne.yml の on: を参照）

実行:
    python batch/weekend_ship_ne.py --probe            # 使う項目があるか・発送方法の一覧（API 3〜4回）
    python batch/weekend_ship_ne.py --serve --until auto   # auto = 5時間40分後
"""
import argparse
import csv
import datetime
import io
import json
import os
import re
import sys
import time
import traceback
from xml.sax.saxutils import escape

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from batch import st_shim                              # noqa: E402
st_shim.install()

from lib import master_store                           # noqa: E402
from lib.invoice import drive_master                   # noqa: E402
from lib.ne_api import client, goods, usage                   # noqa: E402

JST = datetime.timezone(datetime.timedelta(hours=9))
SUBFOLDER = "weekend_ship"
BASE_EP = "api_v1_receiveorder_base/search"
ROW_EP = "api_v1_receiveorder_row/search"
UPDATE_EP = "api_v1_receiveorder_base/update"
SHIPPED_EP = "api_v1_receiveorder_base/shipped"
# まとめて送る（1回1000件まで）。1件ずつだと本番の1日で約165回かかり、月1000回の無料枠を超えた（2026-11-22）
BULK_UPDATE_EP = "api_v1_receiveorder_base/bulkupdate"
BULK_SHIPPED_EP = "api_v1_receiveorder_base/bulkupdateshipped"
RECEIPTED_EP = "api_v1_receiveorder_base/receipted"   # 納品書印刷待ち(20)→印刷済み。条件は印刷指示日が今日以前・キャンセルなし
BULK_MAX = 1000

POLL_SECONDS = 5           # 1回読むごとに shared_secret_reads に1行残る（5秒で1時間720行）。便種・個口の変更で
                           # 待ち時間が目立ったため 15→5秒（2026-11-20）
ALIVE_EVERY = 300          # 待受の印を更新する間隔（秒）
# NE担当は必要なときだけ起動し、居座らない。受注明細・入出庫などと同じ順番（concurrency: ne-keepalive・queue: max）に
# 先着順で並ぶので、席を持っている間は後ろのバッチが待つ（2026-11-24 ユーザー決定）。
RELEASE_IDLE_MINUTES = 10   # 1件でも処理したあと、この時間指示が来なければ終わる。次の指示でPCが起こし直す（約1分）
NO_JOB_EXIT_MINUTES = 2     # 起動して指示が来なければ終わる（合図が重なって余分に起動した担当。PCは起動を確かめてから指示を置く）
EXIT_JOB_MAX_AGE_MINUTES = 3    # 終了の指示はこの時間を過ぎたら無視する（起こし直した担当がすぐ終わらないように）
JOB_MAX_AGE_MINUTES = 30        # ほかの指示も、PCが待つのをやめた後の古いものは実行しない
JOB_BUDGET = 400           # 1つの指示で使ってよい NE API 回数

# snapshot で取る伝票の項目。氏名・住所は取らない（照合に要るのは購入者メールと店舗の注文番号だけ）
BASE_FIELDS = [
    "receive_order_id",
    "receive_order_shop_id",
    "receive_order_shop_cut_form_id",
    "receive_order_date",
    "receive_order_order_status_id",
    "receive_order_order_status_name",
    "receive_order_confirm_check_id",
    "receive_order_cancel_type_id",
    "receive_order_delivery_id",
    "receive_order_delivery_name",
    "receive_order_delivery_cut_form_id",
    "receive_order_delivery_cut_form_note",
    "receive_order_send_plan_date",
    "receive_order_statement_delivery_instruct_printing_date",
    "receive_order_gruoping_tag",
    "receive_order_worker_text",
    "receive_order_purchaser_mail_address",
    "receive_order_hope_delivery_date",
    "receive_order_last_modified_date",
    # 発送方法をまたいで付け替えるときに一緒に直す項目（コードは発送方法ごとに違う。2026-11-19 調査）
    "receive_order_hope_delivery_time_slot_id",
    "receive_order_delivery_method_id",
    "receive_order_invoice_id",
    "receive_order_temperature_id",
    "receive_order_business_office_stop_id",
    "receive_order_seal1_id", "receive_order_seal2_id", "receive_order_seal3_id", "receive_order_seal4_id",
    "receive_order_payment_method_id",
    "receive_order_payment_method_name",
]
ROW_FIELDS = [
    "receive_order_row_receive_order_id",
    "receive_order_row_no",
    "receive_order_row_goods_id",
    "receive_order_row_goods_name",
    "receive_order_row_quantity",
    "receive_order_row_cancel_flag",
]
# update で書いてよい項目（これ以外は受け付けない＝PC側の間違いで別の項目を壊さない）
UPDATABLE = {
    "receive_order_confirm_check_id",
    # 沖縄あての送料加算（土日祝出荷 src/ritou.py・2026-12-17）。発送代を変えたら金額系の再計算フラグも送る
    # （NE API：再計算フラグ 1 で商品計・税金・総合計を計算し直す）
    "receive_order_delivery_fee_amount",
    "receive_order_recalculate_flag",
    # ロミジュリで他の商品を取り消したときの商品計（2026-12-19）。明細を取り消しても、再計算フラグでは商品計が
    # 取り消した明細を含んだまま（伝票203216 で確かめた）。楽天の総請求額と同じになるよう商品計と総合計を書く
    "receive_order_goods_amount",
    "receive_order_total_amount",   # 再計算フラグを送っても総合計は直らなかった（203216）。商品計と一緒に書く
    "receive_order_delivery_id",
    "receive_order_send_plan_date",
    "receive_order_worker_text",
    "receive_order_gruoping_tag",
    "receive_order_delivery_cut_form_id",
    # 送り状（発払い／ネコポス など）。発送方法だけ変えると送り状が元の便のまま残り、
    # 配送CSVの送り状種別が食い違う（2026-11-19 本番で発覚）。項目名は inspect で確かめて使う
    "receive_order_invoice_id",
    "receive_order_delivery_method_id",
    # 発送方法をまたぐ付け替えで、元の便のコードを消す・ヤマトのコードに置き換える（2026-11-19 調査）
    "receive_order_hope_delivery_time_slot_id",
    "receive_order_seal1_id", "receive_order_seal2_id", "receive_order_seal3_id", "receive_order_seal4_id",
    # 個口数（NEに専用の項目が無く、発送伝票備考欄に数字で入れる決まり。Trello「配送サイズ違いまとめ」）
    "receive_order_delivery_cut_form_note",
    # 楽天以外の入金確認：モールで入金済み（Yahoo は注文後10分を過ぎたもの）を確かめた伝票だけ入金済みにする（2026-12-16 ユーザー決定）
    "receive_order_deposit_type_id",
    "receive_order_deposit_amount",
    "receive_order_deposit_date",
}

# 送り状に当たる項目の候補（NEのAPI項目名を inspect で確かめる。値はコードなので個人情報ではない）
INVOICE_CANDIDATES = [
    "receive_order_invoice_id", "receive_order_invoice_name",
    "receive_order_delivery_method_id", "receive_order_delivery_method_name",
    "receive_order_business_office_stop_id", "receive_order_temperature_id",
    "receive_order_seal1_id", "receive_order_delivery_time_id",
]


class Budget:
    def __init__(self, limit):
        self.limit, self.used = limit, 0

    def call(self, endpoint, params=None):
        if self.used >= self.limit:
            raise RuntimeError("この指示で使ってよいNE APIの回数（{}回）に達しました".format(self.limit))
        self.used += 1
        return client.call(endpoint, params)


# ---------- Drive ----------

def _folder():
    return drive_master.get_or_create_folder(SUBFOLDER, master_store.folder_id())


def _write_json(name, data):
    body = json.dumps(data, ensure_ascii=False, indent=1).encode("utf-8")
    drive_master.upload_or_replace(body, name, _folder(), mimetype="application/json")


def _read_json(file_id):
    return json.loads(drive_master.download_bytes(file_id).decode("utf-8"))


def _now():
    return datetime.datetime.now(JST)


# ---------- 純関数（テスト対象） ----------

def update_xml(fields):
    """update API の data（XML）。許可した項目だけを書く。"""
    bad = sorted(set(fields) - UPDATABLE - _ALLOW_NOW)
    if bad:
        raise ValueError("更新を許していない項目です: {}".format(", ".join(bad)))
    parts = ["<{0}>{1}</{0}>".format(k, escape(str(v))) for k, v in fields.items()]
    return ('<?xml version="1.0" encoding="utf-8"?><root><receiveorder_base>'
            + "".join(parts) + "</receiveorder_base></root>")


def _attr(v):
    return escape(str(v), {'"': "&quot;"})


def bulk_update_xml(items):
    """bulkupdate API の data（XML）。items: [{order_id, last_modified, fields}]（1回1000件まで）。
    伝票ごとに最終更新日を付ける（NEが伝票ごとに照合し、違えば 020006）。"""
    out = ['<?xml version="1.0" encoding="utf-8"?><root>']
    for it in items:
        bad = sorted(set(it["fields"]) - UPDATABLE - _ALLOW_NOW)
        if bad:
            raise ValueError("更新を許していない項目です: {}".format(", ".join(bad)))
        parts = "".join("<{0}>{1}</{0}>".format(k, escape(str(v))) for k, v in it["fields"].items())
        out.append('<receiveorder receive_order_id="{}" receive_order_last_modified_date="{}">'
                   '<receiveorder_base>{}</receiveorder_base></receiveorder>'.format(
                       _attr(it["order_id"]), _attr(it["last_modified"]), parts))
    out.append("</root>")
    return "".join(out)


def bulk_shipped_xml(items):
    """bulkupdateshipped API の data（XML）。items: [{order_id, last_modified}]（1回1000件まで）。"""
    return ('<?xml version="1.0" encoding="utf-8"?><root>' + "".join(
        '<receiveorder receive_order_id="{}" receive_order_last_modified_date="{}"/>'.format(
            _attr(it["order_id"]), _attr(it["last_modified"])) for it in items) + "</root>")


def bulk_failures(message, order_ids):
    """一括APIのエラー文から、伝票ごとの失敗を拾う → {order_id: その伝票のあたりの文}。
    NEは失敗した伝票だけを receive_order_id つきで返す。どの伝票も書かれていない＝まるごと失敗
    （形式の間違いなど）→ 空を返す。呼び出し側は1件ずつの更新に戻す。"""
    msg = str(message or "")
    found = {}
    for oid in order_ids:
        i = msg.find(str(oid))
        if i >= 0:
            found[str(oid)] = msg[max(0, i - 20): i + 200]
    return found


def search_all(budget, endpoint, fields, filters, page=10000):
    rows, offset = [], 0
    while True:
        params = {"fields": ",".join(fields), "limit": str(page), "offset": str(offset)}
        params.update(filters)
        data = budget.call(endpoint, params).get("data") or []
        rows.extend(data)
        if len(data) < page:
            return rows
        offset += page


# ---------- 指示の種類 ----------

def job_ping(job, budget):
    budget.call(client.KEEPALIVE_ENDPOINT)
    return {"ok": True}


def job_snapshot(job, budget):
    """出荷に関わる伝票を取る。status_ids（既定 20=納品書印刷待ち）と、
    受注日の上限 (order_date_lte) で絞る。明細も一緒に返す。"""
    status_ids = [str(s) for s in job.get("status_ids", [20])]
    orders = []
    for sid in status_ids:
        filters = {"receive_order_order_status_id-eq": sid,
                   "receive_order_cancel_type_id-eq": "0"}
        if job.get("order_date_gte"):
            filters["receive_order_date-gte"] = job["order_date_gte"]
        if job.get("order_date_lte"):
            filters["receive_order_date-lte"] = job["order_date_lte"]
        orders += search_all(budget, BASE_EP, BASE_FIELDS, filters)
    if not job.get("with_rows", True):
        return {"ok": True, "orders": orders, "rows": [], "status_ids": status_ids}
    ids = [o["receive_order_id"] for o in orders]
    rows = []
    for i in range(0, len(ids), 200):
        chunk = ids[i:i + 200]
        rows += search_all(budget, ROW_EP, ROW_FIELDS,
                           {"receive_order_row_receive_order_id-in": ",".join(chunk),
                            "receive_order_row_cancel_flag-eq": "0"})
    return {"ok": True, "orders": orders, "rows": rows, "status_ids": status_ids}


FRESH_FIELDS = ("receive_order_id,receive_order_last_modified_date,receive_order_order_status_id,"
                "receive_order_worker_text,receive_order_gruoping_tag,receive_order_delivery_cut_form_id,"
                "receive_order_cancel_type_id")


def _fresh_many(budget, order_ids):
    """伝票の今の状態をまとめて取る（200件ずつ1回）。伝票ごとに読み直すと回数が倍になるため。"""
    ids = [str(i) for i in order_ids]
    out = {}
    for i in range(0, len(ids), 200):
        chunk = ids[i:i + 200]
        for row in search_all(budget, BASE_EP, FRESH_FIELDS.split(","),
                              {"receive_order_id-in": ",".join(chunk)}):
            out[str(row["receive_order_id"])] = row
    return out


def _fields_for(op, cur):
    """書く項目。作業用欄は先頭に足し、タグは後ろに足す（同じ印を二重に書かない）。"""
    fields = dict(op.get("set") or {})
    if op.get("prepend_worker_text"):
        old = cur.get("receive_order_worker_text") or ""
        if op["prepend_worker_text"] not in old:
            fields["receive_order_worker_text"] = op["prepend_worker_text"] + ("\n" + old if old else "")
    if op.get("add_tag"):
        old = cur.get("receive_order_gruoping_tag") or ""
        tag = "[{}]".format(op["add_tag"])
        if tag not in old:
            fields["receive_order_gruoping_tag"] = old + tag
    return fields


def _apply_one(budget, op, cur):
    """1件ずつの更新（まとめて送れなかったときの戻り道。今までの作り）。"""
    oid = str(op["order_id"])
    res = {"order_id": oid}
    try:
        for attempt in range(3):
            fields = _fields_for(op, cur)
            xml = update_xml(fields)
            try:
                params = {"receive_order_id": oid,
                          "receive_order_last_modified_date": cur["receive_order_last_modified_date"],
                          "data": xml}
                # 出荷確定済み（倉庫の出荷検品の後）でも直せるように。旗が無いと 011010 で断られる（11/19 確認）。
                # 便種・個口の変更は検品のスキャンの後に起きる（2026-11-20 ユーザー指示：印刷済み・出荷済みどちらでも）
                if str(cur.get("receive_order_order_status_id")) == "50":
                    params["receive_order_shipped_update_flag"] = "1"
                budget.call(UPDATE_EP, params)
                res.update(ok=True, fields=sorted(fields), attempts=attempt + 1, way="one")
                break
            except Exception as exc:  # noqa: BLE001
                # 011006＝読んだ後にNEの中で更新された（受注自動処理の直後など）。読み直して最大3回
                if "011006" not in str(exc) or attempt == 2:
                    raise
                time.sleep(5)
                cur = _fresh_many(budget, [oid]).get(oid) or cur
    except Exception as exc:  # noqa: BLE001
        res.update(ok=False, error=type(exc).__name__, detail=str(exc)[:300])
    return res


def _bulk_update(budget, items, shipped):
    """まとめて更新する。items: [{order_id, last_modified, fields}]。
    返り値: {order_id: None（成功）| エラー文}。まるごと失敗（どの伝票も名指しされない）なら None を返す。"""
    out = {}
    for i in range(0, len(items), BULK_MAX):
        chunk = items[i:i + BULK_MAX]
        ids = [str(it["order_id"]) for it in chunk]
        params = {"data_type": "xml", "data": bulk_update_xml(chunk)}
        if shipped:
            params["receive_order_shipped_update_flag"] = "1"
        try:
            budget.call(BULK_UPDATE_EP, params)
            out.update({oid: None for oid in ids})
        except client.NEAuthError:
            raise
        except Exception as exc:  # noqa: BLE001
            fails = bulk_failures(str(exc), ids)
            # 全件が名指しで失敗（読んだ後の更新 020006 を除く）＝送り方の読み違いの疑い。1件ずつに戻す
            if len(fails) == len(ids) and not any("020006" in m for m in fails.values()):
                fails = {}
            if not fails:
                if out:
                    # 前の塊は書けている。残りだけ1件ずつに戻すのは呼び出し側では区別できないので、エラーにする
                    out.update({oid: "まとめて更新できませんでした（{}）".format(str(exc)[:200]) for oid in ids})
                    continue
                print("[weekend_ship] bulkupdate がまるごと失敗。1件ずつに戻します: {}".format(
                    type(exc).__name__), flush=True)
                return None
            # 名指しされなかった伝票は、本当に書けたかを最終更新日で確かめる（成功を推測で書かない）
            rest = [it for it in chunk if str(it["order_id"]) not in fails]
            now = _fresh_many(budget, [it["order_id"] for it in rest]) if rest else {}
            for it in rest:
                oid = str(it["order_id"])
                changed = (now.get(oid) or {}).get("receive_order_last_modified_date") != it["last_modified"]
                out[oid] = None if changed else "まとめて更新した後に、書けたことを確かめられません"
            out.update(fails)
    return out


def job_apply(job, budget):
    """伝票ごとに項目を更新する。ops: [{order_id, last_modified, set:{...}, prepend_worker_text, add_tag}]
    作業用欄は上書きせず、先頭に足す（大前提1）。最終更新日がPCの読んだ時点と違えば、
    人がNEで触った後なので更新せずに返す（取り違えて上書きしない）。
    NEへは bulkupdate でまとめて送る（2026-11-22〜。1件ずつだとNE APIの無料枠を超える）。
    まとめて送れなかったときだけ、今までどおり1件ずつ送る。"""
    dry = bool(job.get("dry_run"))
    ops = job.get("ops", [])
    now = _fresh_many(budget, [op["order_id"] for op in ops]) if ops else {}
    res = {}
    todo = []
    for op in ops:
        oid = str(op["order_id"])
        r = res[oid] = {"order_id": oid}
        cur = now.get(oid)
        if not cur:
            r.update(ok=False, error="RuntimeError", detail="伝票が見つかりません")
            continue
        if op.get("last_modified") and cur["receive_order_last_modified_date"] != op["last_modified"]:
            r.update(ok=False, error="changed", detail="PCが読んだ後にNEで更新されています")
            continue
        try:
            fields = _fields_for(op, cur)
            update_xml(fields)      # 書いてよい項目かを先に確かめる
        except Exception as exc:  # noqa: BLE001
            r.update(ok=False, error=type(exc).__name__, detail=str(exc)[:300])
            continue
        if dry:
            r.update(ok=True, dry_run=True, fields=sorted(fields))
            continue
        todo.append(op)

    by_id = {str(op["order_id"]): op for op in todo}
    for attempt in range(3):
        if not todo:
            break
        retry = []
        for shipped in (False, True):
            group = [op for op in todo
                     if (str(now[str(op["order_id"])].get("receive_order_order_status_id")) == "50") == shipped]
            if not group:
                continue
            items = [{"order_id": str(op["order_id"]),
                      "last_modified": now[str(op["order_id"])]["receive_order_last_modified_date"],
                      "fields": _fields_for(op, now[str(op["order_id"])])} for op in group]
            got = _bulk_update(budget, items, shipped)
            if got is None:
                # まるごと失敗：1件ずつに戻す（今までの作り）
                for op in group:
                    res[str(op["order_id"])].update(_apply_one(budget, op, now[str(op["order_id"])]))
                continue
            for it in items:
                oid = it["order_id"]
                err = got.get(oid)
                if err is None:
                    res[oid].update(ok=True, fields=sorted(it["fields"]), attempts=attempt + 1, way="bulk")
                elif "020006" in err and attempt < 2:
                    retry.append(by_id[oid])     # 読んだ後にNEの中で更新された（受注自動処理の直後など）→ 読み直して再送
                else:
                    res[oid].update(ok=False, error="NEError", detail=err[:300])
        todo = retry
        if todo:
            time.sleep(5)
            now.update(_fresh_many(budget, [op["order_id"] for op in todo]))
    results = [res[str(op["order_id"])] for op in ops]
    return {"ok": all(r.get("ok") for r in results), "results": results, "dry_run": dry}


def _set_numbers(budget, pairs, shipped, ops, res):
    """送り状番号をまとめて入れる。pairs: [(order_id, 今の伝票)]。失敗したものは res に書いて、成功した id を返す。
    まとめて送れなかったときは1件ずつ（今までの作り）。"""
    if not pairs:
        return []
    items = [{"order_id": oid, "last_modified": c["receive_order_last_modified_date"],
              "fields": {"receive_order_delivery_cut_form_id": ops[oid]}} for oid, c in pairs]
    got = _bulk_update(budget, items, shipped)
    ok = []
    for oid, c in pairs:
        if got is None:
            try:
                params = {"receive_order_id": oid,
                          "receive_order_last_modified_date": c["receive_order_last_modified_date"],
                          "data": update_xml({"receive_order_delivery_cut_form_id": ops[oid]})}
                if shipped:
                    # 出荷確定済みは receive_order_shipped_update_flag=1 が無いと 011010 で断られる（11/19 確認）
                    params["receive_order_shipped_update_flag"] = "1"
                budget.call(UPDATE_EP, params)
                ok.append(oid)
            except Exception as exc:  # noqa: BLE001
                res[oid].update(ok=False, error=type(exc).__name__,
                                detail=("出荷確定済みの伝票に番号を入れられません：" if shipped else "") + str(exc)[:250])
        elif got.get(oid) is None:
            ok.append(oid)
        else:
            res[oid].update(ok=False, error="NEError",
                            detail=("出荷確定済みの伝票に番号を入れられません：" if shipped else "") + got[oid][:250])
    return ok


def job_ship(job, budget):
    """送り状番号を入れてから出荷確定する。ops: [{order_id, tracking}]
    既に出荷確定済み（受注状態50）のものは番号だけ確かめて飛ばす（二重に確定しない）。
    番号は bulkupdate、出荷確定は bulkupdateshipped でまとめて送る（2026-11-22〜。1件ずつだと
    40件で約80回かかり、NE APIの無料枠を超えた）。まとめて送れなかったときだけ1件ずつ。"""
    dry = bool(job.get("dry_run"))
    ops = {str(op["order_id"]): str(op["tracking"]).strip() for op in job.get("ops", [])}
    # only_if_shipped：ツールの締めの対象外でB2から出たもの（2回目の発行など）。出荷確定済みなら番号だけ入れ、
    # まだなら触らない（出荷していない伝票をツールが確定しない）
    soft = {str(op["order_id"]) for op in job.get("ops", []) if op.get("only_if_shipped")}
    res = {oid: {"order_id": oid} for oid in ops}
    if not ops:
        return {"ok": True, "results": [], "dry_run": dry}

    # 1) 今の状態をまとめて読み、番号が違うものだけ番号を入れる
    cur = _fresh_many(budget, ops)
    todo = []            # 出荷確定するもの
    need_number = []     # 確定前に番号を入れるもの（受注状態20・40）
    number_only = []     # 出荷確定済みで番号だけ入れるもの（受注状態50）
    for oid, tracking in ops.items():
        c = cur.get(oid)
        if not c:
            res[oid].update(ok=False, error="missing", detail="伝票が見つかりません")
            continue
        status = str(c.get("receive_order_order_status_id"))
        have = (c.get("receive_order_delivery_cut_form_id") or "").strip()
        if status == "50":
            # 倉庫の出荷検品で、番号が入る前に出荷確定済み（50）になる（2026-11-19 の24件で確認。
            # 番号はその後に入れる運用で、過去の伝票も50のあとに番号が入っている）。
            # 番号が空なら番号だけ入れる（確定はし直さない）。別の番号が入っていれば上書きせず止める
            if have == tracking:
                res[oid].update(ok=True, skipped="already_shipped")
                continue
            if have:
                res[oid].update(ok=False, error="different", detail="NEに別の送り状番号が入っています（上書きしません）")
                continue
            if dry:
                res[oid].update(ok=True, dry_run=True, number_only=True)
                continue
            number_only.append((oid, c))
            continue
        if oid in soft:
            res[oid].update(ok=True, skipped="not_shipped_yet", detail="まだ出荷確定していないので触りません")
            continue
        if status not in ("20", "40") or str(c.get("receive_order_cancel_type_id")) != "0":
            res[oid].update(ok=False, error="status", detail="受注状態{}（キャンセル区分{}）は出荷確定できません".format(
                status, c.get("receive_order_cancel_type_id")))
            continue
        if dry:
            res[oid].update(ok=True, dry_run=True)
            continue
        if have != tracking:
            need_number.append((oid, c))
        else:
            todo.append(oid)
    number_only = _set_numbers(budget, number_only, True, ops, res)
    todo += _set_numbers(budget, need_number, False, ops, res)

    # 2) 最終更新日が変わったので読み直して、まとめて出荷確定
    if todo:
        cur = _fresh_many(budget, todo)
        items = [{"order_id": oid, "last_modified": cur[oid]["receive_order_last_modified_date"]}
                 for oid in todo if oid in cur]
        for oid in todo:
            if oid not in cur:
                res[oid].update(ok=False, error="missing", detail="番号を入れた後に伝票が読めません")
        one_by_one = []
        for i in range(0, len(items), BULK_MAX):
            chunk = items[i:i + BULK_MAX]
            try:
                budget.call(BULK_SHIPPED_EP, {"data_type": "xml", "data": bulk_shipped_xml(chunk)})
            except client.NEAuthError:
                raise
            except Exception as exc:  # noqa: BLE001
                # 一部失敗は 031500 で、失敗した伝票だけが名指しされる（ほかは出荷確定済み）。下の読み直しで確かめる
                fails = bulk_failures(str(exc), [it["order_id"] for it in chunk])
                if len(fails) == len(chunk):
                    fails = {}      # 全件が名指しで失敗＝送り方の読み違いの疑い。1件ずつに戻す
                if not fails:
                    print("[weekend_ship] bulkupdateshipped がまるごと失敗。1件ずつに戻します: {}".format(
                        type(exc).__name__), flush=True)
                    one_by_one += chunk
                for oid, msg in fails.items():
                    res[oid].update(ok=False, error="NEError", detail=msg[:300])
        for it in one_by_one:
            try:
                budget.call(SHIPPED_EP, {"receive_order_id": it["order_id"],
                                         "receive_order_last_modified_date": it["last_modified"]})
            except Exception as exc:  # noqa: BLE001
                res[it["order_id"]].update(ok=False, error=type(exc).__name__, detail=str(exc)[:300])

        # 3) 本当に出荷確定済みで、番号が入っているかを確かめる（成功を推測で書かない）
        after = _fresh_many(budget, todo)
        for oid in todo:
            if res[oid].get("error"):
                continue
            a = after.get(oid) or {}
            ok = (str(a.get("receive_order_order_status_id")) == "50"
                  and (a.get("receive_order_delivery_cut_form_id") or "").strip() == ops[oid])
            res[oid]["ok"] = ok
            if not ok:
                res[oid]["detail"] = "出荷確定後の確認で状態か番号が合いません"
    if number_only:   # 番号だけ入れたものも、入ったかを読み直して確かめる
        after = _fresh_many(budget, number_only)
        for oid in number_only:
            a = after.get(oid) or {}
            ok = (a.get("receive_order_delivery_cut_form_id") or "").strip() == ops[oid]
            res[oid].update(ok=ok, number_only=True)
            if not ok:
                res[oid]["detail"] = "番号を入れたあとの確認で番号が合いません"
    results = list(res.values())
    return {"ok": all(r.get("ok") for r in results), "results": results, "dry_run": dry}


def job_receipted(job, budget):
    """納品書印刷待ち（受注状態20）の伝票を納品書印刷済みにする（NE API receipted）。order_ids（10件まで）。
    締めの後に足した伝票を、倉庫のバーコード検品に乗せるため（2026-12-19 ユーザー指示・イレギュラー）。
    20 以外は触らない。最終更新日は直前に読み直して渡し、終わったら状態を読み直して確かめる。"""
    dry = bool(job.get("dry_run"))
    ids = [str(x) for x in job.get("order_ids") or []][:10]
    if not ids:
        return {"ok": False, "error": "order_ids がありません"}
    cur = _fresh_many(budget, ids)
    res = []
    for oid in ids:
        c = cur.get(oid)
        if not c:
            res.append({"order_id": oid, "ok": False, "detail": "伝票が見つかりません"})
            continue
        if str(c.get("receive_order_order_status_id")) != "20":
            res.append({"order_id": oid, "ok": False,
                        "detail": "受注状態{}は納品書印刷待ちではありません".format(c.get("receive_order_order_status_id"))})
            continue
        if dry:
            res.append({"order_id": oid, "ok": True, "dry_run": True})
            continue
        try:
            budget.call(RECEIPTED_EP, {"receive_order_id": oid,
                                       "receive_order_last_modified_date": c["receive_order_last_modified_date"]})
            res.append({"order_id": oid, "ok": None})
        except client.NEAuthError:
            raise
        except Exception as exc:  # noqa: BLE001
            res.append({"order_id": oid, "ok": False, "detail": str(exc)[:300]})
    todo = [r["order_id"] for r in res if r["ok"] is None]
    if todo:
        after = _fresh_many(budget, todo)
        for r in res:
            if r["ok"] is None:
                st = str((after.get(r["order_id"]) or {}).get("receive_order_order_status_id"))
                r.update(ok=(st == "40"), status=st)
    return {"ok": all(r["ok"] for r in res), "results": res, "dry_run": dry}


def job_holds(job, budget):
    """土日に保留した伝票（受注分類タグ[土日保留]）で、まだ出荷されていないもの。滞留の見張り用。"""
    fields = ["receive_order_id", "receive_order_shop_id", "receive_order_date", "receive_order_order_status_id",
              "receive_order_worker_text", "receive_order_gruoping_tag", "receive_order_last_modified_date"]
    # 状態ごとに3回に分けて検索していたのを1回にまとめた（2026-12-16 NE API の枠の見直し。毎日 3回→1回＝月 約60回減）
    rows = search_all(budget, BASE_EP, fields, {"receive_order_order_status_id-in": "2,20,40",
                                                "receive_order_cancel_type_id-eq": "0",
                                                "receive_order_gruoping_tag-like": "%" + job.get("tag", "土日保留") + "%"})
    return {"ok": True, "orders": rows}


def _alive_fields(budget, fields, filters):
    """使えない項目を外しながら検索する。返り値 (使えた項目, 行, 使えなかった項目)。"""
    return _alive_fields_ep(budget, BASE_EP, fields, filters)


def _alive_fields_ep(budget, endpoint, fields, filters):
    alive, dead = list(fields), []
    for _ in range(len(fields) + 1):
        try:
            return alive, search_all(budget, endpoint, alive, filters), dead
        except Exception as exc:  # noqa: BLE001
            named = [f for f in alive if f in str(exc)]
            if not named:
                raise
            for f in named:
                alive.remove(f)
                dead.append(f)
    return alive, [], dead


def job_inspect(job, budget):
    """送り状など、発送方法に連動する項目の名前と値を確かめる（読むだけ）。
    order_ids の伝票の値と、直近の出荷済み（受注状態50）での 発送方法×候補 の組み合わせを返す。"""
    base = ["receive_order_id", "receive_order_delivery_id", "receive_order_delivery_name",
            "receive_order_last_modified_date"]
    out = {"ok": True}
    ids = [str(x) for x in job.get("order_ids") or []]
    alive, rows, dead = _alive_fields(budget, base + INVOICE_CANDIDATES,
                                      {"receive_order_id-in": ",".join(ids)} if ids else {"receive_order_id-eq": "0"})
    out.update(fields_ok=alive, fields_ng=dead, orders=rows)
    since = (_now() - datetime.timedelta(days=14)).strftime("%Y-%m-%d")
    _, shipped, _ = _alive_fields(budget, alive, {"receive_order_order_status_id-eq": "50",
                                                  "receive_order_send_date-gte": since})
    combo = {}
    for r in shipped:
        k = "|".join("{}={}".format(f.replace("receive_order_", ""), r.get(f)) for f in alive
                     if f not in ("receive_order_id", "receive_order_last_modified_date"))
        combo[k] = combo.get(k, 0) + 1
    out["shipped_combos"] = dict(sorted(combo.items(), key=lambda kv: -kv[1])[:40])
    return out


# 発送方法に連動する項目（NE API 仕様 2026-11-19 確認：発送方法を変えても NE はこれらとの整合を確かめない）
DELIVERY_LINKED = [
    "receive_order_hope_delivery_time_slot_id", "receive_order_hope_delivery_time_slot_name",
    "receive_order_delivery_method_id", "receive_order_delivery_method_name",
    "receive_order_invoice_id", "receive_order_invoice_name",
    "receive_order_temperature_id", "receive_order_temperature_name",
    "receive_order_business_office_stop_id", "receive_order_business_office_stop_name",
    "receive_order_seal1_id", "receive_order_seal1_name", "receive_order_seal2_id", "receive_order_seal2_name",
    "receive_order_seal3_id", "receive_order_seal3_name", "receive_order_seal4_id", "receive_order_seal4_name",
    "receive_order_unattended_delivery_location_id", "receive_order_unattended_delivery_location_name",
    "receive_order_unattended_delivery_flg",
    "receive_order_payment_method_id", "receive_order_payment_method_name",
]
# 値の中身ではなく「入っているか」だけ数える項目（日付・金額・自由記入）
DELIVERY_PRESENCE = ["receive_order_hope_delivery_date", "receive_order_charge_amount",
                     "receive_order_delivery_cut_form_note"]


def job_fields(job, budget):
    """発送方法ごとに、連動する項目にどんな値が入っているか（読むだけ）。値は区分コードと名称・件数だけを返す。"""
    days = int(job.get("days") or 60)
    since = (_now() - datetime.timedelta(days=days)).strftime("%Y-%m-%d")
    base = ["receive_order_id", "receive_order_delivery_id", "receive_order_delivery_name"]
    ids = [str(x) for x in job.get("order_ids") or []]
    flt = ({"receive_order_id-in": ",".join(ids)} if ids else
           {"receive_order_order_status_id-eq": "50", "receive_order_send_date-gte": since})
    alive, rows, dead = _alive_fields(budget, base + DELIVERY_LINKED + DELIVERY_PRESENCE + ["receive_order_last_modified_date"], flt)
    if ids:   # 伝票ごとの値（区分コードと名称・日付の有無だけ。住所や氏名は取らない）
        return {"ok": True, "fields_ng": dead, "orders": [
            {k.replace("receive_order_", ""): (bool(r.get(k)) if k in DELIVERY_PRESENCE else r.get(k)) for k in alive}
            for r in rows]}
    per = {}
    for r in rows:
        d = "{} {}".format(r.get("receive_order_delivery_id"), r.get("receive_order_delivery_name"))
        g = per.setdefault(d, {"件数": 0})
        g["件数"] += 1
        for f in alive:
            if f in base:
                continue
            v = r.get(f)
            key = f.replace("receive_order_", "")
            if f in DELIVERY_PRESENCE:
                if v not in (None, "", "0", "0.0"):
                    g.setdefault(key + "（入っている件数）", 0)
                    g[key + "（入っている件数）"] += 1
                continue
            c = g.setdefault(key, {})
            c[str(v)] = c.get(str(v), 0) + 1
    out = {"ok": True, "since": since, "fields_ng": dead, "by_delivery": per}
    try:
        out["delivery_master"] = budget.call("api_v1_system_delivery/info").get("data")
    except Exception as exc:  # noqa: BLE001
        out["delivery_master_error"] = str(exc)[:200]
    try:
        out["forwarding_agent"] = search_all(
            budget, "api_v1_receiveorder_forwardingagent/search",
            ["forwarding_agent_id", "forwarding_agent_type", "forwarding_agent_type_id",
             "forwarding_agent_type_name", "forwarding_agent_deleted_flag"], {})
    except Exception as exc:  # noqa: BLE001
        out["forwarding_agent_error"] = str(exc)[:200]
    return out


# 送り状のCSVを NE API から組み立てるための項目（便種・個口の変更で、NE画面の配送情報出力の代わり）。
# 氏名・住所を含むので、結果はドライブ（weekend_ship・本人のアカウント）にだけ置き、ログには出さない
CSV_FIELDS = [
    "receive_order_id", "receive_order_shop_id", "receive_order_delivery_id", "receive_order_invoice_id",
    "receive_order_send_plan_date", "receive_order_hope_delivery_date", "receive_order_hope_delivery_time_slot_id",
    "receive_order_temperature_id", "receive_order_delivery_cut_form_id", "receive_order_delivery_cut_form_note",
    "receive_order_total_amount", "receive_order_payment_method_id", "receive_order_payment_method_name",
    "receive_order_consignee_name", "receive_order_consignee_kana", "receive_order_consignee_tel",
    "receive_order_consignee_zip_code", "receive_order_consignee_address1", "receive_order_consignee_address2",
    "receive_order_purchaser_name", "receive_order_purchaser_tel", "receive_order_purchaser_zip_code",
    "receive_order_purchaser_address1", "receive_order_purchaser_address2",
    "receive_order_order_status_id", "receive_order_last_modified_date",
    # 発送方法をまたぐ変更で一緒に直す項目（rules.cross_carrier_fields が見る）
    "receive_order_delivery_method_id", "receive_order_business_office_stop_id",
    "receive_order_seal1_id", "receive_order_seal2_id", "receive_order_seal3_id", "receive_order_seal4_id",
    "receive_order_cancel_type_id", "receive_order_worker_text",
]


def job_csvsrc(job, budget):
    """伝票番号を指定して、送り状CSVの元になる項目と明細を返す（読むだけ）。"""
    ids = [str(x) for x in job.get("order_ids") or []]
    if not ids:
        return {"ok": False, "error": "order_ids がありません"}
    alive, rows, dead = _alive_fields(budget, CSV_FIELDS, {"receive_order_id-in": ",".join(ids)})
    lines = search_all(budget, ROW_EP, ROW_FIELDS, {"receive_order_row_receive_order_id-in": ",".join(ids),
                                                    "receive_order_row_cancel_flag-eq": "0"})
    return {"ok": True, "fields_ng": dead, "orders": rows, "rows": lines}


def job_history(job, budget):
    """便種・個口の変更のチェック用：指定の商品を含む、過去の出荷済み伝票の 商品と数・発送方法・個口（読むだけ）。
    個口は発送伝票備考欄（数字。空なら1個口）。氏名・住所は取らない。"""
    goods = [str(g) for g in job.get("goods_ids") or []][:30]
    if not goods:
        return {"ok": False, "error": "goods_ids がありません"}
    since = (_now() - datetime.timedelta(days=int(job.get("days") or 365))).strftime("%Y-%m-%d")
    hit = search_all(budget, ROW_EP, ["receive_order_row_receive_order_id"],
                     {"receive_order_row_goods_id-in": ",".join(goods), "receive_order_row_cancel_flag-eq": "0",
                      "receive_order_row_last_modified_date-gte": since})
    ids = sorted({str(r["receive_order_row_receive_order_id"]) for r in hit}, key=int, reverse=True)[:600]
    orders, lines = [], []
    for i in range(0, len(ids), 200):
        chunk = ",".join(ids[i:i + 200])
        orders += search_all(budget, BASE_EP, ["receive_order_id", "receive_order_delivery_id",
                                               "receive_order_delivery_cut_form_note", "receive_order_send_date"],
                             {"receive_order_id-in": chunk, "receive_order_order_status_id-eq": "50"})
        lines += search_all(budget, ROW_EP, ["receive_order_row_receive_order_id", "receive_order_row_goods_id",
                                             "receive_order_row_quantity"],
                            {"receive_order_row_receive_order_id-in": chunk, "receive_order_row_cancel_flag-eq": "0"})
    items = {}
    for r in lines:
        d = items.setdefault(str(r["receive_order_row_receive_order_id"]), {})
        g = str(r["receive_order_row_goods_id"])
        d[g] = d.get(g, 0) + int(float(r.get("receive_order_row_quantity") or 0))
    past = [{"order_id": str(o["receive_order_id"]), "send_date": o.get("receive_order_send_date"),
             "delivery_id": str(o.get("receive_order_delivery_id")),
             "note": o.get("receive_order_delivery_cut_form_note") or "",
             "items": items.get(str(o["receive_order_id"]), {})} for o in orders]
    return {"ok": True, "since": since, "past": past}


def job_exit(job, budget):
    """PC が「今日はもう用が無い」と言ったら待ち受けを終える（延命バッチなどを待たせない）。"""
    return {"ok": True, "exit": True}


def job_shipped_list(job, budget):
    """指定日に出荷確定した伝票（受注状態50・出荷確定日=その日）の番号まわりだけ（読むだけ・氏名や住所は取らない）。
    「出荷したのに番号が入っていない」伝票を見つけるため。"""
    day = str(job.get("day") or _now().strftime("%Y-%m-%d"))
    fields = ["receive_order_id", "receive_order_shop_id", "receive_order_delivery_id", "receive_order_delivery_name",
              "receive_order_delivery_cut_form_id", "receive_order_send_date", "receive_order_order_status_id",
              "receive_order_cancel_type_id", "receive_order_last_modified_date"]
    rows = search_all(budget, BASE_EP, fields, {"receive_order_order_status_id-eq": "50",
                                                  "receive_order_send_date-gte": day + " 00:00:00",
                                                  "receive_order_send_date-lte": day + " 23:59:59"})
    return {"ok": True, "day": day, "orders": rows}


# 確認待ちの判定に使う項目（読むだけ。氏名・住所・電話は取らない）
CONFIRM_FIELDS = ["receive_order_id", "receive_order_shop_id", "receive_order_shop_cut_form_id", "receive_order_date", "receive_order_order_status_id",
                  "receive_order_order_status_name", "receive_order_confirm_check_id", "receive_order_confirm_ids",
                  "receive_order_important_check_id", "receive_order_important_check_name",
                  "receive_order_goods_amount", "receive_order_delivery_fee_amount", "receive_order_total_amount",
                  "receive_order_delivery_id", "receive_order_delivery_name", "receive_order_worker_text",
                  "receive_order_gruoping_tag", "receive_order_payment_method_name", "receive_order_cancel_type_id",
                  "receive_order_last_modified_date"]
CONFIRM_ROW_FIELDS = ["receive_order_row_receive_order_id", "receive_order_row_no", "receive_order_row_goods_id",
                      "receive_order_row_goods_name", "receive_order_row_quantity", "receive_order_row_unit_price",
                      "receive_order_row_cancel_flag",
                      # ロミジュリで「全部出す」を選べるのは全部引当済みのときだけ（2026-12-19）
                      "receive_order_row_stock_allocation_quantity"]


_PREF_RE = None


def _pref_of(addr: str) -> str:
    """住所の先頭の都道府県（無ければ空）。"""
    global _PREF_RE
    import re
    if _PREF_RE is None:
        _PREF_RE = re.compile(r"^\s*(北海道|東京都|京都府|大阪府|.{2,3}?県)")
    m = _PREF_RE.match(addr)
    return m.group(1) if m else ""


def job_confirm_peek(job, budget):
    """確認待ちの伝票の、確認内容・金額・明細（読むだけ）。order_ids か、status（受注状態）で指定。
    確認内容のマスタ（ID→名前）も返す（取れなければ空）。"""
    ids = [str(x) for x in job.get("order_ids") or []]
    if ids:
        flt = {"receive_order_id-in": ",".join(ids)}
    elif job.get("worker_like"):   # 作業用欄の文字で（例 ロミジュリ）。since 以降の受注日
        flt = {"receive_order_worker_text-like": "%{}%".format(job["worker_like"]),
               "receive_order_date-gte": str(job.get("since") or "2026-08-01")}
    else:
        flt = {"receive_order_order_status_id-in": str(job.get("status") or "2"), "receive_order_cancel_type_id-eq": "0"}
    fields = CONFIRM_FIELDS + (["receive_order_consignee_address1"] if job.get("with_pref") else [])
    alive, rows, dead = _alive_fields(budget, fields, flt)
    if job.get("with_pref"):
        # 送り先は都道府県だけ返す（離島・沖縄の判定用。住所そのものは持ち出さない）
        for r in rows:
            r["receive_order_consignee_pref"] = _pref_of(r.pop("receive_order_consignee_address1", "") or "")
    oids = [str(r["receive_order_id"]) for r in rows][:500]
    lines = search_all(budget, ROW_EP, CONFIRM_ROW_FIELDS, {"receive_order_row_receive_order_id-in": ",".join(oids)}) if oids else []
    # 明細の商品の仕入先コード（同じ取引先の直送どうしの判定用。商品コードの先頭はぶれることがあるので使わない）
    gids = sorted({x["receive_order_row_goods_id"] for x in lines if x.get("receive_order_row_goods_id")})
    goods = []
    for i in range(0, len(gids), 200):
        part = gids[i:i + 200]
        _, g, gdead = _alive_fields_ep(budget, "api_v1_master_goods/search",
                                       ["goods_id", "goods_supplier_id", "goods_merchandise_name", "goods_type_id",
                                        "goods_type_name"], {"goods_id-in": ",".join(part)})
        goods.extend(g)
    return {"ok": True, "fields_ng": dead, "orders": rows, "rows": lines, "goods": goods}


# 起票済み（受注状態2）の伝票が、なぜ印刷待ちに進んでいないか（待つ理由）を見るための項目（読むだけ）
WAIT_FIELDS = ["receive_order_id", "receive_order_shop_id", "receive_order_shop_cut_form_id", "receive_order_date", "receive_order_order_status_id",
               "receive_order_confirm_check_id", "receive_order_confirm_ids", "receive_order_cancel_type_id",
               "receive_order_deposit_type_id", "receive_order_deposit_type_name", "receive_order_deposit_date",
               "receive_order_payment_method_id", "receive_order_payment_method_name",
               "receive_order_statement_delivery_instruct_printing_date", "receive_order_send_plan_date",
               "receive_order_gruoping_tag", "receive_order_worker_text", "receive_order_last_modified_date"]
WAIT_ROW_FIELDS = ["receive_order_row_receive_order_id", "receive_order_row_no", "receive_order_row_goods_id",
                   "receive_order_row_quantity", "receive_order_row_stock_allocation_quantity",
                   "receive_order_row_stock_allocation_date", "receive_order_row_cancel_flag"]


def job_wait_reasons(job, budget):
    """起票済み（または order_ids の）伝票の、入金・引当・印刷指示日・確認の状態（読むだけ・氏名や住所は取らない）。
    status で受注状態を足せる（例 "0,1,2"：取込情報不足・新規受付も一緒に読む。呼び出し回数は増えない）。"""
    ids = [str(x) for x in job.get("order_ids") or []]
    flt = ({"receive_order_id-in": ",".join(ids)} if ids else
           {"receive_order_order_status_id-in": str(job.get("status") or "2"), "receive_order_cancel_type_id-eq": "0"})
    alive, rows, dead = _alive_fields(budget, WAIT_FIELDS, flt)
    oids = [str(r["receive_order_id"]) for r in rows][:1000]
    lines, rdead = [], []
    for i in range(0, len(oids), 200):
        _, part, rdead = _alive_fields_ep(budget, ROW_EP, WAIT_ROW_FIELDS,
                                          {"receive_order_row_receive_order_id-in": ",".join(oids[i:i + 200])})
        lines += part
    return {"ok": True, "fields_ng": dead + rdead, "orders": rows, "rows": lines}


def job_deposit_stats(job, budget):
    """since 以降の受注の、店舗・支払方法・入金状況・入金日・取込日・出荷日（読むだけ・氏名や住所は取らない）と、
    店舗の一覧（api_v1_master_shop/search）。楽天以外の手動入金（ルーティン「入金注文の有効化」）が本当に要るかを調べるため。"""
    since = str(job.get("since") or "2026-11-01")
    fields = ["receive_order_id", "receive_order_shop_id", "receive_order_date", "receive_order_import_date",
              "receive_order_order_status_id", "receive_order_cancel_type_id",
              "receive_order_payment_method_id", "receive_order_payment_method_name",
              "receive_order_deposit_type_id", "receive_order_deposit_type_name", "receive_order_deposit_date",
              "receive_order_deposit_amount", "receive_order_total_amount",
              "receive_order_send_date", "receive_order_hope_delivery_date", "receive_order_last_modified_date"]
    flt = {"receive_order_date-gte": since}
    if job.get("shop_ids"):   # 店を絞り、キャンセルの理由を見るための項目も足す（作業用欄・キャンセル区分名・キャンセル日）
        flt["receive_order_shop_id-in"] = ",".join(str(x) for x in job["shop_ids"])
        fields += ["receive_order_cancel_type_name", "receive_order_cancel_date", "receive_order_worker_text",
                   "receive_order_shop_cut_form_id"]
    if job.get("cancelled_only"):
        flt["receive_order_cancel_type_id-neq"] = "0"
    _, rows, dead = _alive_fields(budget, fields, flt)
    try:
        _, shops, _ = _alive_fields_ep(budget, "api_v1_master_shop/search", ["shop_id", "shop_name", "shop_mall_id"], {})
    except Exception as exc:  # noqa: BLE001
        shops = [{"_error": str(exc)[:200]}]
    return {"ok": True, "since": since, "fields_ng": dead, "orders": rows, "shops": shops}


def job_yahoo_item_peek(job, budget):
    """Yahoo の既存の商品を getItem で読む（読むだけ・NE API は使わない）。新規出品の手本の確かめ用。codes は5件まで。"""
    from lib.yahoo_api import new_item
    codes = [str(c).strip() for c in job.get("codes") or []][:5]
    try:
        return {"ok": True, "items": [new_item.peek(c) for c in codes]}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": f"{type(exc).__name__}: {str(exc)[:400]}"}


def job_yahoo_stock(job, budget):
    """Yahoo 在庫参照API（getStock）で在庫数を読む（読むだけ・NE API は使わない）。在庫連携の確かめ用。
    codes は商品コードの list（1000件ずつ問い合わせる）。返すのは getStock の応答の行そのもの（商品の在庫の項目だけ）。"""
    from lib.yahoo_api import items as yitems
    codes = [str(c).strip() for c in job.get("codes") or [] if str(c).strip()]
    rows, errors = [], []
    for i in range(0, len(codes), 1000):
        try:
            _, res, err = yitems.get_stock(codes[i:i + 1000])
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": f"{type(exc).__name__}: {str(exc)[:400]}", "rows": rows}
        rows += res  # 在庫参照の応答そのもの（商品コード・個別商品コード・在庫数など。個人情報は含まない）
        errors += err[:5]
        time.sleep(2)
    return {"ok": True, "asked": len(codes), "rows": rows, "errors": errors[:20]}


# 商品データCSV（downloadRequest type=1）から返してよい列。説明文など大きい列は入れない
YAHOO_CSV_COLUMNS = ("code", "sub-code", "name", "display", "options", "price", "sale-price", "member-price", "original-price",
                     "delivery", "postage-set", "lead-time-instock", "product-category", "path", "jan")


def pick_csv_columns(text, columns):
    """商品データCSVの文字列 → (返す行, CSVに無かった列)"""
    if not columns or any(c not in YAHOO_CSV_COLUMNS for c in columns):
        raise ValueError("返してよい列ではありません")
    rows = list(csv.DictReader(io.StringIO(text)))
    if not rows:
        raise ValueError("商品データが0件です")
    have = [c for c in columns if c in rows[0]]
    return [{c: r[c] for c in have} for r in rows], [c for c in columns if c not in rows[0]]


def job_yahoo_item_csv(job, budget):
    """Yahoo の全商品の商品データを一括で読む（読むだけ・NE API は使わない）。1商品ずつ getItem すると1,000件で1時間かかるため。
    action="request" で作成を頼み、できたら action="get" と columns で受け取る（作成は数分・非同期）。list は作成済みの一覧。"""
    from batch import yahoo_leadtime_dump as dump
    from lib.yahoo_api import client, items as yitems
    seller = client.seller_id()
    if job.get("action") == "request":
        yitems._post("/downloadRequest", {"seller_id": seller, "type": 1})
        return {"ok": True, "requested": True}
    files = dump._created_files(seller)
    if job.get("action") != "get":
        return {"ok": True, "files": files}
    r = dump._get("/downloadSubmit", {"seller_id": seller, "type": 1})
    if r.status_code >= 400:
        return {"ok": False, "error": f"downloadSubmit HTTP {r.status_code}", "files": files}
    try:
        text = r.content.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = r.content.decode("cp932")
    rows, missing = pick_csv_columns(text, job.get("columns") or ["code", "price"])
    return {"ok": True, "files": files, "missing": missing, "rows": rows}


YAHOO_OPTIONS_MAX = 300


# 項目指定で書き換えてよい列（CSVの列名 → getItem のタグ名）。価格・公開・在庫などは入れない
YAHOO_TEXT_COLUMNS = {"options": None, "name": "Name", "caption": "Caption", "sp-additional": "SpAdditional",
                      "explanation": "Explanation", "additional1": "Additional1"}


def yahoo_columns_csv(rows, columns):
    """rows=[{code, 列: 値}] → 項目指定（type=4）用の CSV bytes。列は code と columns だけ（他の項目には触らない）。
    空文字は「空にする」指定なので、列が欠けている行は落とす。変換できない文字もここで落とす（化けたまま出さない）。"""
    if not columns or any(c not in YAHOO_TEXT_COLUMNS for c in columns):
        raise ValueError("書き換えてよい列ではありません")
    if not rows or len(rows) > YAHOO_OPTIONS_MAX:
        raise ValueError("rows は1〜{}件です".format(YAHOO_OPTIONS_MAX))
    codes = [str(r.get("code") or "").strip() for r in rows]
    if not all(codes) or len(set(codes)) != len(codes):
        raise ValueError("code が空か重複しています")
    if any(not isinstance(r.get(c), str) for r in rows for c in columns):
        raise ValueError("値がありません（消すときは空文字を明示する）")
    if "name" in columns and any(not r["name"].strip() or len(r["name"].encode("cp932")) > 150 for r in rows):
        raise ValueError("商品名は空にできず、全角75文字までです")
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\r\n")
    w.writerow(["code"] + list(columns))
    w.writerows([code] + [r[c] for c in columns] for code, r in zip(codes, rows))
    return buf.getvalue().encode("cp932")


def yahoo_options_csv(rows):
    return yahoo_columns_csv(rows, ["options"])


def job_yahoo_options(job, budget):
    """Yahoo の商品の選択肢・説明文の列だけを項目指定で書き換え、反映を予約する（NE API は使わない）。
    columns を省けば options だけ。受け付けは反映の完了ではない。確かめるのは yahoo_upload_results と読み直しで。"""
    from lib.yahoo_api import item_upload, items as yitems
    body = yahoo_columns_csv(job.get("rows") or [], job.get("columns") or ["options"])
    if job.get("dry_run"):
        return {"ok": True, "dry_run": True, "count": len(job["rows"]), "bytes": len(body)}
    ok, errors = item_upload.upload_field_specified(body, "options.csv")
    if not ok:
        return {"ok": False, "error": "upload", "detail": [str(e)[:200] for e in errors[:5]]}
    time.sleep(30)
    pub_ok, _busy, errs = yitems.reserve_publish_retry()
    return {"ok": bool(pub_ok), "count": len(job["rows"]), "publish_errors": [str(e)[:200] for e in errs[:3]]}


# 選択肢の入れ替え（色を足す・在庫連携のコードを替える）で書き換えてよい列。説明文は YAHOO_TEXT_COLUMNS のほう
YAHOO_VARIANT_COLUMNS = ("options", "sub-code", "price", "member-price", "display", "lead-time-instock", "item-image-urls", "product-category",
                         "delivery", "postage-set")
YAHOO_VARIANT_MAX = 10
# 公開・発送日・送料だけを直すとき（値が決まった番号しか無い列）は、まとめて送れる
YAHOO_SETTING_COLUMNS = {"display": {"0", "1"}, "delivery": {"0", "1"}, "postage-set": None, "lead-time-instock": None}
YAHOO_SETTING_MAX = 300


def yahoo_variants_csv(rows):
    """rows=[{code, 列: 値}] → 項目指定（type=4）用の CSV bytes。全行が同じ列を持つこと・空の値は受けない（消さないため）。
    価格を変えるときは会員価格も一緒に送る（会員価格が価格以上だと弾かれる）。"""
    columns = [k for k in rows[0] if k != "code"] if rows else []
    most = YAHOO_SETTING_MAX if columns and set(columns) <= set(YAHOO_SETTING_COLUMNS) else YAHOO_VARIANT_MAX
    if not rows or len(rows) > most:
        raise ValueError("rows は1〜{}件です".format(most))
    if not columns or any(c not in YAHOO_VARIANT_COLUMNS for c in columns):
        raise ValueError("書き換えてよい列ではありません")
    if any(set(r) != set(rows[0]) or not all(isinstance(v, str) and v.strip() for v in r.values()) for r in rows):
        raise ValueError("列がそろっていないか、空の値があります")
    if len({r["code"] for r in rows}) != len(rows):
        raise ValueError("code が重複しています")
    if any(c in r and (not r[c].isdigit() or ok and r[c] not in ok) for r in rows for c, ok in YAHOO_SETTING_COLUMNS.items()):
        raise ValueError("公開・送料・発送日は決まった番号で送ります")
    # 公式の項目表（2026-12-22 確認）：個別商品コード・オプション・プロダクトカテゴリはセットで指定する
    if "sub-code" in columns and not {"options", "product-category"} <= set(columns):
        raise ValueError("sub-code は options・product-category と組で送ります")
    if ("price" in columns) != ("member-price" in columns) or any(
            "price" in r and not 0 < int(r["member-price"]) < int(r["price"]) for r in rows):
        raise ValueError("価格と会員価格は組で、会員価格 < 価格 にします")
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\r\n")
    w.writerow(["code"] + columns)
    w.writerows([r["code"]] + [r[c] for c in columns] for r in rows)
    return buf.getvalue().encode("cp932")


def job_yahoo_variants(job, budget):
    """Yahoo の既存の商品の選択肢・コード・価格・公開・画像の並びを項目指定で書き換え、反映を予約する（NE API は使わない）。
    images=[{name: "<商品コード>.jpg（先頭の写真）か <商品コード>_番号.jpg", url か b64（写真の中身）}] があれば画像も上げる（rows を省いて画像だけでもよい）。
    受け付けは反映の完了ではない。確かめるのは yahoo_upload_results と読み直しで。"""
    import base64
    import re
    import zipfile
    import requests
    from lib.yahoo_api import item_upload, items as yitems, new_item
    rows, images = job.get("rows") or [], job.get("images") or []
    body = yahoo_variants_csv(rows) if rows else b""
    if not rows and not images or len(images) > 20:
        raise ValueError("rows か images（20枚まで）が要ります")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for im in images:
            if not re.fullmatch(r"[A-Za-z0-9-]+(_\d{1,2})?\.jpg", im["name"]):
                raise ValueError("画像の名前は <商品コード>.jpg か <商品コード>_番号.jpg です")
            if im.get("b64"):
                data = base64.b64decode(im["b64"])
            else:
                r = requests.get(im["url"], timeout=(10, 30))
                r.raise_for_status()
                data = r.content
            if data[:3] != b"\xff\xd8\xff" or len(data) > 2 * 1024 * 1024:
                raise ValueError("画像は2MBまでのJPEGです")
            z.writestr(im["name"], data)
    if job.get("dry_run"):
        return {"ok": True, "dry_run": True, "count": len(rows), "images": len(images), "bytes": len(body)}
    if images:
        new_item.upload_images(buf.getvalue())
    if rows:
        ok, errors = item_upload.upload_field_specified(body, "variants.csv")
        if not ok:
            return {"ok": False, "error": "upload", "detail": [str(e)[:200] for e in errors[:5]]}
    time.sleep(60 if images else 30)
    pub_ok, _busy, errs = yitems.reserve_publish_retry()
    return {"ok": bool(pub_ok), "count": len(rows), "images": len(images), "publish_errors": [str(e)[:200] for e in errs[:3]]}


def job_yahoo_item_text(job, budget):
    """Yahoo の商品の説明文を省略なしで読む（読むだけ）。1件でも読めなければ ok=False（空と区別する）。"""
    from lib.yahoo_api import new_item
    codes = [str(c).strip() for c in job.get("codes") or []]
    if not codes or len(codes) > YAHOO_OPTIONS_MAX:
        return {"ok": False, "error": "codes は1〜{}件です".format(YAHOO_OPTIONS_MAX)}
    tags = {c: t for c, t in YAHOO_TEXT_COLUMNS.items() if t}
    out, errors = {}, {}
    for code in codes:
        try:
            got = new_item.peek(code, max_len=None)
            if got.get("error") or not got.get("ItemCode"):
                errors[code] = got.get("error") or "商品が返りません"
            else:
                out[code] = {c: got.get(t, "") for c, t in tags.items()}
        except Exception as exc:  # noqa: BLE001
            errors[code] = "{}: {}".format(type(exc).__name__, str(exc)[:200])
    return {"ok": not errors, "texts": out, "errors": errors}


def job_yahoo_upload_results(job, budget):
    """Yahoo の商品CSVの取り込み結果（行ごとのエラー）を読む（読むだけ）。"""
    from lib.yahoo_api import new_item
    try:
        out = {"ok": True, "checks": new_item.upload_results(int(job.get("limit") or 3))}
        if job.get("images"):
            out["images"] = new_item.image_results(int(job.get("limit") or 3))
        if job.get("peek"):
            got = new_item.peek(job["peek"])
            out["peek"] = {k: v for k, v in got.items() if "Image" in k or k in ("Display", "Quantity", "error")}
        if job.get("publish"):
            from lib.yahoo_api import items as yitems
            out["publish"] = str(yitems.reserve_publish_retry())[:300]
        return out
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": f"{type(exc).__name__}: {str(exc)[:400]}"}


def job_yahoo_lib_image(job, budget):
    """Yahoo の追加画像。info=名前 なら一覧の1件を読むだけ。items なら写真の決めた範囲だけを差し替える
    （今の写真が控えと同じときだけ。既定は試し＝送らない）。"""
    from lib.yahoo_api import lib_image
    if job.get("info"):
        return {"ok": True, "found": lib_image.info(str(job["info"]))}
    items = job.get("items") or []
    if not items or len(items) > YAHOO_OPTIONS_MAX:
        return {"ok": False, "error": "items は1〜{}件です".format(YAHOO_OPTIONS_MAX)}
    return lib_image.replace_parts(items, dry_run=job.get("dry_run") is not False, directory=job.get("directory"))


def job_yahoo_new_item(job, budget):
    """Yahoo に新しい商品を1つ出品する（lib/yahoo_api/new_item・type=1 追加。コードが無いことを確かめてから）。
    item=COLUMNS の dict。dry_run なら送らずに確かめだけ。publish=True で反映予約し、getItem で読み直して返す。"""
    from lib.yahoo_api import items as yitems, new_item
    item = dict(job.get("item") or {})
    try:
        res = new_item.add_new(item, dry_run=bool(job.get("dry_run")), image_urls=job.get("image_urls") or ())
    except new_item.AlreadyExists as exc:
        return {"ok": False, "error": "exists", "detail": str(exc)}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": f"{type(exc).__name__}: {str(exc)[:400]}"}
    if not res["ok"] or res.get("dry_run") or not job.get("publish"):
        return res
    time.sleep(20)
    pub = yitems.reserve_publish_retry()
    time.sleep(60)
    got = new_item.peek(item["code"])
    if res.get("images"):
        # 画像は商品より処理が遅く、最初の反映に間に合わないことがある（2026-12-17 ページに画像が出なかった）
        time.sleep(60)
        pub = (pub, yitems.reserve_publish_retry())
    return {**res, "publish": str(pub)[:300], "checks": new_item.upload_results(1), "after": {k: got.get(k) for k in ("Name", "Price", "Display", "Path", "ProductCategory", "SubCodes", "error") if k in got}}


def job_yahoo_orders(job, budget):
    """Yahoo 注文API（orderList）で、直近 days 日の注文の入金ステータスを読む（読むだけ・NE API は使わない）。
    order_ids を渡せばその注文番号だけを返す。氏名・住所・金額は取らない。"""
    from lib.yahoo_api import orders as yorders
    fields = ["OrderId", "OrderTime", "OrderStatus", "PayStatus", "PayType", "PayMethod", "PayMethodName",
              "SettleStatus", "IsReadOnly"]
    try:
        rows = yorders.recent(int(job.get("days") or 7), fields)
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": f"{type(exc).__name__}: {str(exc)[:400]}"}
    want = {str(x) for x in job.get("order_ids") or []}
    return {"ok": True, "count": len(rows), "orders": [r for r in rows if not want or r["OrderId"] in want]}


def job_confirm_stats(job, budget):
    """since 以降の受注の、確認内容ID・作業用欄・店舗・受注状態（読むだけ・氏名や住所は取らない）と、
    確認内容の定義一覧（api_v1_receiveorder_confirm/search）。どの確認待ちが多いかを数えるため。"""
    since = str(job.get("since") or "2026-10-01")
    fields = ["receive_order_id", "receive_order_shop_id", "receive_order_date", "receive_order_order_status_id",
              "receive_order_cancel_type_id", "receive_order_confirm_ids", "receive_order_confirm_check_id",
              "receive_order_worker_text", "receive_order_gruoping_tag"]
    _, rows, dead = _alive_fields(budget, fields, {"receive_order_date-gte": since})
    master = []
    try:
        _, master, _ = _alive_fields_ep(budget, "api_v1_receiveorder_confirm/search",
                                        ["confirm_id", "confirm_name", "confirm_valid_flag"], {})
    except Exception as exc:  # noqa: BLE001
        master = [{"_error": str(exc)[:200]}]
    return {"ok": True, "since": since, "fields_ng": dead, "orders": rows, "confirm_master": master}


def job_confirm_master(job, budget):
    """受注確認内容の定義（ID・名前・設定値・説明・有効）。どの設定で確認待ちになるかを調べるため（読むだけ）。"""
    _, rows, dead = _alive_fields_ep(budget, "api_v1_receiveorder_confirm/search",
                                     ["confirm_id", "confirm_name", "confirm_value", "confirm_html", "confirm_valid_flag"], {})
    return {"ok": True, "fields_ng": dead, "master": rows}


# 送り先の住所は、PCからの指示（apply）では書けない。job_banchi の中でだけ一時的に許す
# （送り先の番地が無い伝票に、同じ注文の別の欄・モールの情報から番地を補う。土日祝出荷 2026-12-18 ユーザー指示）
ADDRESS_FIELDS = {"receive_order_consignee_address1", "receive_order_consignee_address2"}
_ALLOW_NOW: set = set()

_BANCHI_RE = None


def has_banchi(s):
    """住所に番地（数字・漢数字の丁目・番・号）があるか。"""
    import re
    global _BANCHI_RE
    if _BANCHI_RE is None:
        _BANCHI_RE = re.compile(r"[0-9０-９]|[一二三四五六七八九十百〇]+\s*(?:番地?|丁目|号|の)")
    return bool(_BANCHI_RE.search(s or ""))


def _squash(s):
    return "".join(str(s or "").split()).replace("－", "-").replace("ー", "-").replace("‐", "-")


def find_banchi(c1, c2, others):
    """(番地の出どころ, 新しい住所1, 新しい住所2) / 見つからなければ (None, None, None)。
    住所の欄にもう番地があれば ("住所の欄", c1, c2)。others: [(出どころの名前, 住所の文字列, 住所2 or None)]。
    使う条件：今の住所1（空白を除く）がその文字列の頭に一致し、続きに番地があること（別の場所の住所を取り違えない）。
    備考の中の文は、住所1の続きの番地の部分だけを取る（改行・空白・電話などの手前まで）。純関数（テスト対象）。"""
    import re
    if has_banchi("{}{}".format(c1 or "", c2 or "")):
        return "住所の欄", c1, c2
    base = _squash(c1)
    if len(base) < 4:
        return None, None, None
    for name, text, text2 in others:
        t = _squash(text)
        i = t.find(base)
        if i < 0:
            continue
        rest = t[i + len(base):]
        m = re.match(r"[0-9０-９一二三四五六七八九十百〇][0-9０-９一二三四五六七八九十百〇丁目番地号の\-]*", rest)
        if not m or not has_banchi(m.group(0)):
            continue
        new1 = (c1 or "").rstrip() + m.group(0)
        new2 = c2 if (c2 or "").strip() or text2 is None else text2
        return name, new1, new2
    return None, None, None


def job_banchi(job, budget):
    """送り先の番地が無い伝票（確認内容DG）に、同じ注文の 建物名の欄・購入者の住所（郵便番号が同じとき）・備考・
    モールの送り先（PCが渡す）から番地を補って、NEの送り先の住所を書き換える。見つからなければ書き換えない。
    返すのは伝票ごとの 出どころ・書き換えたか だけ（住所はドライブの結果に出さない）。order_ids 必須。"""
    ids = [str(x) for x in job.get("order_ids") or []][:100]
    if not ids:
        return {"ok": False, "error": "order_ids がありません"}
    mall = {str(k): v for k, v in (job.get("mall") or {}).items()}
    fields = ["receive_order_id", "receive_order_consignee_zip_code", "receive_order_consignee_address1",
              "receive_order_consignee_address2", "receive_order_purchaser_zip_code", "receive_order_purchaser_address1",
              "receive_order_purchaser_address2", "receive_order_note", "receive_order_last_modified_date"]
    _, rows, dead = _alive_fields(budget, fields, {"receive_order_id-in": ",".join(ids)})
    out, ops = [], []
    for r in rows:
        oid = str(r["receive_order_id"])
        others = []
        if mall.get(oid):
            others.append(("モールの送り先", mall[oid], None))
        if _squash(r.get("receive_order_purchaser_zip_code")).replace("-", "") == \
                _squash(r.get("receive_order_consignee_zip_code")).replace("-", ""):
            others.append(("購入者の住所", (r.get("receive_order_purchaser_address1") or "") +
                           (r.get("receive_order_purchaser_address2") or ""), r.get("receive_order_purchaser_address2") or ""))
        others.append(("備考", r.get("receive_order_note") or "", None))
        src, n1, n2 = find_banchi(r.get("receive_order_consignee_address1"), r.get("receive_order_consignee_address2"), others)
        x = {"order_id": oid, "source": src, "changed": False}
        if src and src != "住所の欄":
            ops.append({"order_id": oid, "last_modified": r.get("receive_order_last_modified_date"),
                        "set": {"receive_order_consignee_address1": n1, "receive_order_consignee_address2": n2 or ""}})
        out.append(x)
    if ops:
        _ALLOW_NOW.update(ADDRESS_FIELDS)
        try:
            res = job_apply({"ops": ops, "dry_run": job.get("dry_run")}, budget)
        finally:
            _ALLOW_NOW.clear()
        got = {str(x["order_id"]): x for x in res.get("results", [])}
        for x in out:
            g = got.get(x["order_id"])
            if g is not None:
                x["changed"] = bool(g.get("ok")) and not g.get("dry_run")
                x["would_change"] = bool(g.get("ok"))
                if not g.get("ok"):
                    x["error"] = g.get("detail") or g.get("error")
    return {"ok": True, "fields_ng": dead, "orders": out}


def job_order_notes(job, budget):
    """指定の伝票の 備考欄・店舗・支払方法・確認内容・郵便番号・時間帯（読むだけ）。確認待ち「備考欄を見て下さい」
    「郵便番号と住所」の中身を決まりで判定するため（土日祝出荷 src/kakunin.py）。氏名・住所は取らない。order_ids 必須（最大200件）。"""
    ids = [str(x) for x in job.get("order_ids") or []][:200]
    if not ids:
        return {"ok": False, "error": "order_ids がありません"}
    fields = ["receive_order_id", "receive_order_shop_id", "receive_order_date", "receive_order_note",
              "receive_order_payment_method_name", "receive_order_confirm_ids", "receive_order_worker_text",
              "receive_order_consignee_zip_code", "receive_order_hope_delivery_time_slot_id",
              "receive_order_delivery_id", "receive_order_confirm_check_id", "receive_order_last_modified_date",
              "receive_order_deposit_type_id"]
    _, rows, dead = _alive_fields(budget, fields, {"receive_order_id-in": ",".join(ids)})
    return {"ok": True, "fields_ng": dead, "orders": rows}


def job_unpaid_mall(job, budget):
    """起票前・起票済みのうち未入金で、キャンセルでない伝票（店を絞る。読むだけ）。
    モール側の入金状況を確かめるための、モールの注文番号（shop_cut_form_id）と合計を返す。"""
    fields = ["receive_order_id", "receive_order_shop_id", "receive_order_shop_cut_form_id", "receive_order_date",
              "receive_order_order_status_id", "receive_order_payment_method_name", "receive_order_deposit_type_id",
              "receive_order_total_amount", "receive_order_last_modified_date"]
    flt = {"receive_order_deposit_type_id-eq": "0", "receive_order_cancel_type_id-eq": "0",
           "receive_order_order_status_id-in": "1,2"}
    if job.get("shop_ids"):
        flt["receive_order_shop_id-in"] = ",".join(str(x) for x in job["shop_ids"])
    _, rows, dead = _alive_fields(budget, fields, flt)
    return {"ok": True, "fields_ng": dead, "orders": rows}


def job_order_amounts(job, budget):
    """受注の金額の内訳（読むだけ）。店と受注日の範囲で絞る。クーポン・ポイントの値引きがどの欄に入るかを確かめるため。
    お客さんの名前・住所は読まない。"""
    fields = ["receive_order_id", "receive_order_shop_id", "receive_order_shop_cut_form_id", "receive_order_date",
              "receive_order_cancel_type_id", "receive_order_goods_amount", "receive_order_tax_amount",
              "receive_order_charge_amount", "receive_order_delivery_fee_amount", "receive_order_other_amount",
              "receive_order_point_amount", "receive_order_total_amount", "receive_order_payment_method_name"]
    flt = {"receive_order_date-gte": str(job.get("since") or "2026-07-01")}
    if job.get("until"):
        flt["receive_order_date-lt"] = str(job["until"])
    if job.get("shop_ids"):
        flt["receive_order_shop_id-in"] = ",".join(str(x) for x in job["shop_ids"])
    _, rows, dead = _alive_fields(budget, fields, flt)
    return {"ok": True, "fields_ng": dead, "orders": rows}


def job_dokon_peek(job, budget):
    """「同梱可能な受注が存在します」（確認内容CT）が付いた起票済みの伝票（読むだけ）。
    同じお客様の組を見分けるため、届け先（氏名・郵便番号・住所・電話）と購入者は、ここでハッシュにしてから返す
    （氏名・住所そのものはドライブの結果ファイルに出さない）。"""
    import hashlib
    fields = ["receive_order_id", "receive_order_shop_id", "receive_order_date", "receive_order_order_status_id",
              "receive_order_cancel_type_id", "receive_order_confirm_ids", "receive_order_confirm_check_id",
              "receive_order_deposit_type_id", "receive_order_payment_method_name", "receive_order_worker_text",
              "receive_order_last_modified_date",
              "receive_order_consignee_name", "receive_order_consignee_zip_code", "receive_order_consignee_address1",
              "receive_order_consignee_address2", "receive_order_consignee_tel", "receive_order_purchaser_name"]
    ids = [str(x) for x in job.get("order_ids") or []]
    flt = ({"receive_order_id-in": ",".join(ids)} if ids else
           {"receive_order_order_status_id-eq": "2", "receive_order_cancel_type_id-eq": "0",
            "receive_order_confirm_ids-like": "%CT%"})
    _, rows, dead = _alive_fields(budget, fields, flt)

    def norm(v):
        return "".join(str(v or "").split()).replace("-", "").replace("ー", "")

    out = []
    for r in rows:
        key = "|".join(norm(r.get(k)) for k in ("receive_order_consignee_name", "receive_order_consignee_zip_code",
                                                  "receive_order_consignee_address1", "receive_order_consignee_address2",
                                                  "receive_order_consignee_tel"))
        x = {k: v for k, v in r.items() if "consignee" not in k and "purchaser" not in k}
        x["consignee_key"] = hashlib.sha256(key.encode("utf-8")).hexdigest()[:16]
        x["purchaser_key"] = hashlib.sha256(norm(r.get("receive_order_purchaser_name")).encode("utf-8")).hexdigest()[:16]
        out.append(x)
    groups_ne = None
    if job.get("with_rows") and out:
        # 起票済みの中に相手がいない伝票は、NE の同梱候補グループ取得で相手（印刷待ち・印刷済みにいることがある）を探す
        # （2026-12-16〜。202520 が「相手が見つからない」で2日続けて残った）。相手がいない日は呼ばない
        cnt = {}
        for x in out:
            cnt[(x.get("receive_order_shop_id"), x["consignee_key"])] = cnt.get((x.get("receive_order_shop_id"), x["consignee_key"]), 0) + 1
        singles = [str(x["receive_order_id"]) for x in out if cnt[(x.get("receive_order_shop_id"), x["consignee_key"])] < 2]
        if singles:
            res = budget.call("api_v1_receiveorder_base/bundle_candidate_groups",
                              {"target_receive_order_ids": ",".join(singles[:1000]), "wait_flag": "1"})
            groups_ne = [[str(i) for i in g] for g in (res or {}).get("groups") or []]
            have = {str(x["receive_order_id"]) for x in out}
            more = sorted({i for g in groups_ne for i in g} - have)
            if more:
                _, extra, _ = _alive_fields(budget, fields, {"receive_order_id-in": ",".join(more[:1000])})
                for r in extra:
                    x = {k: v for k, v in r.items() if "consignee" not in k and "purchaser" not in k}
                    x["consignee_key"], x["partner"] = "", True
                    out.append(x)
    lines = []
    if job.get("with_rows") and out:
        # 同梱の③④（両方とも入荷待ち／両方とも引当済み）を見分けるための明細（2026-12-16〜 同梱の自動化）。CT の伝票があるときだけ1回
        oids = [str(x["receive_order_id"]) for x in out][:1000]
        for i in range(0, len(oids), 200):
            _, part, _ = _alive_fields_ep(budget, ROW_EP, WAIT_ROW_FIELDS,
                                          {"receive_order_row_receive_order_id-in": ",".join(oids[i:i + 200])})
            lines += part
    return {"ok": True, "fields_ng": dead, "orders": out, "rows": lines, "bundle_groups": groups_ne}


BUNDLE_EP = "api_v1_receiveorder_base/bundle"


def job_bundle(job, budget):
    """受注伝票を同梱する（NE API 受注伝票一括同梱。画面の「同梱先候補を検索→実行」と同じ）。
    jobs: [{"to": 同梱先, "to_last_modified", "from": [{"order_id", "last_modified"}]}]。最終更新日が違う伝票は NE がとばす。
    試験（dry_run）は NE を呼ばずに形だけ返す。決まり（どの組を同梱するか）は PC 側（weekend-shipping src/dokon.py）が正本"""
    jobs = job.get("jobs") or []
    if not jobs:
        return {"ok": True, "results": []}
    data = [{"receive_order_id": str(j["to"]), "receive_order_last_modified_date": j["to_last_modified"],
             "bundles": [{"receive_order_id": str(f["order_id"]), "receive_order_last_modified_date": f["last_modified"]}
                         for f in j["from"]]} for j in jobs]
    if job.get("dry_run"):
        return {"ok": True, "dry_run": True, "results": [{"receive_order_id": d["receive_order_id"], "dry_run": True}
                                                         for d in data]}
    out = []
    for i in range(0, len(data), 100):          # 1回で100組まで（028019）
        try:
            res = budget.call(BUNDLE_EP, {"data": json.dumps(data[i:i + 100], ensure_ascii=False),
                                          "wait_flag": "1", "receive_order_recalculate_flag": "1"})
        except client.NEAuthError:
            raise
        except Exception as exc:  # noqa: BLE001
            for d in data[i:i + 100]:
                out.append({"receive_order_id": d["receive_order_id"], "ok": False, "error": str(exc)[:300]})
            continue
        for r in (res or {}).get("results") or []:
            out.append({"receive_order_id": str(r.get("receive_order_id")), "ok": True,
                        "bundled": [str(x) for x in r.get("bundled_receive_order_ids") or []],
                        "skipped": [str(x) for x in r.get("skipped_receive_order_ids") or []],
                        "skipped_reasons": r.get("skipped_receive_order_reasons") or []})
    return {"ok": True, "results": out}


UPLOAD_EP = "api_v1_receiveorder_base/upload"
QUE_EP = "api_v1_system_que/search"


def job_order_prep(job, budget):
    """イレギュラーな受注を API で起票する前の下調べ（読むだけ）。
    受注一括登録パターン・店舗・支払方法・発送方法の一覧と、goods_like に当たる商品を返す。"""
    out = {"ok": True}
    pats = budget.call("api_v1_receiveorder_uploadpattern/info").get("data") or []
    out["patterns"] = [{k.replace("receive_order_upload_pattern_", ""): p.get(k) for k in
                        ("receive_order_upload_pattern_id", "receive_order_upload_pattern_name",
                         "receive_order_upload_pattern_format_id", "receive_order_upload_pattern_shop_id",
                         "receive_order_upload_pattern_deleted_flag")} for p in pats]
    out["shops"] = search_all(budget, "api_v1_master_shop/search",
                              ["shop_id", "shop_name", "shop_deleted_flag"], {})
    for key, ep in (("payments", "api_v1_system_paymentmethod/info"), ("deliveries", "api_v1_system_delivery/info")):
        try:
            out[key] = budget.call(ep).get("data") or []
        except Exception as exc:  # noqa: BLE001
            out[key] = {"error": str(exc)[:200]}
    goods = []
    for like in job.get("goods_like") or []:
        for col in ("goods_name", "goods_id"):
            goods += search_all(budget, "api_v1_master_goods/search",
                                ["goods_id", "goods_name", "goods_selling_price", "goods_deleted_flag"],
                                {col + "-like": like})
    out["goods"] = list({g["goods_id"]: g for g in goods}.values())
    return out


def job_order_upload(job, budget):
    """受注CSV（受注一括登録パターンの形式）を1回アップロードし、取込の結果を待って、
    店舗伝票番号で起票された伝票を読み直して返す。同じ店舗伝票番号が既にあれば上げない（二重起票しない）。"""
    cut = str(job.get("shop_cut_form_id") or "").strip()
    fields = ["receive_order_id", "receive_order_shop_id", "receive_order_shop_cut_form_id",
              "receive_order_order_status_name", "receive_order_worker_text", "receive_order_total_amount",
              "receive_order_delivery_name", "receive_order_payment_method_name",
              "receive_order_hope_delivery_date", "receive_order_hope_delivery_time_slot_name",
              "receive_order_cancel_type_id"]

    def find():
        if not cut:
            return []
        _, rows, _ = _alive_fields(budget, fields, {"receive_order_shop_cut_form_id-eq": cut})
        return rows

    before = find()
    if before:
        return {"ok": False, "error": "exists", "detail": "同じ店舗伝票番号の伝票が既にあります", "orders": before}
    if job.get("dry_run"):
        return {"ok": True, "dry_run": True, "orders": []}
    res = budget.call(UPLOAD_EP, {"receive_order_upload_pattern_id": str(job["pattern_id"]),
                                  "data_type_1": "csv", "data_1": job["csv"], "wait_flag": "1"})
    que = str(res.get("que_id"))
    hist = []
    for _ in range(40):          # 最大約10分
        time.sleep(15)
        rows = budget.call(QUE_EP, {"fields": "que_id,que_status_id,que_message",
                                    "que_id-eq": que}).get("data") or []
        st = rows[0] if rows else {}
        hist.append(st)
        if str(st.get("que_status_id")) in ("2", "-1"):
            break
    last = hist[-1] if hist else {}
    orders = find()
    return {"ok": str(last.get("que_status_id")) == "2" and bool(orders), "que_id": que,
            "que": last, "orders": orders}


STOCK_MAX_DELTA = 20


def job_stock_adjust(job, budget):
    """在庫数を加減算する（依頼されたときだけ・単発）。items=[{"code","delta"}]、reason=入出庫履歴の事由。
    中身と安全装置は lib/ne_api/stock.py（入荷登録の賞味期限チェックと共通）。"""
    from lib.ne_api import stock
    return stock.adjust(budget.call, job.get("items"), job.get("reason"),
                        dry_run=bool(job.get("dry_run")), sleep=lambda s: time.sleep(s),
                        max_delta=STOCK_MAX_DELTA)


# ---------- 商品マスタの項目・受注明細の数（依頼されたときだけ・単発。2026-12-07 モンコレの袋） ----------

GOODS_ITEM_NOS = range(1, 11)
ROW_QTY_MAX_OPS = 50


SUPPLIER_FIELDS = [   # NE API 仕様の全項目（2026-12-18 developer.next-engine.com で確認）
    "supplier_id", "supplier_name", "supplier_kana", "supplier_zip_code", "supplier_address1", "supplier_address2",
    "supplier_tel", "supplier_fax", "supplier_mail_address", "supplier_post", "supplier_pic_name", "supplier_pic_kana",
    "supplier_post_zip_code", "supplier_post_address1", "supplier_post_address2", "supplier_post_tel", "supplier_post_fax",
    "supplier_post_mail_address", "supplier_order_id", "supplier_order_name", "supplier_condition_quantity",
    "supplier_condition_money", "supplier_order_condition_id", "supplier_order_condition_name",
    "supplier_order_pending_date", "supplier_pay_out_id", "supplier_pay_out_name", "supplier_closing_day",
    "supplier_usance_date", "supplier_order_invalid_flag", "supplier_order_forbid_date", "supplier_note",
    "supplier_wholesale_retail_ratio", "supplier_deleted_flag", "supplier_creation_date", "supplier_last_modified_date",
    "supplier_last_modified_null_safe_date", "supplier_creator_id", "supplier_creator_name",
    "supplier_last_modified_by_id", "supplier_last_modified_by_null_safe_id", "supplier_last_modified_by_name",
    "supplier_last_modified_by_null_safe_name",
]


def job_supplier_master(job, budget):
    """仕入先マスタを全項目・全件で読む（読むだけ）。結果は指示の置き場（本人のドライブ）にだけ返り、ログには件数だけ出す"""
    alive, rows, dead = _alive_fields_ep(budget, "api_v1_master_supplier/search", SUPPLIER_FIELDS, {})
    return {"ok": True, "fields_ok": alive, "fields_ng": dead, "suppliers": rows}


def job_goods_items(job, budget):
    """商品マスタの 項目1〜10 を読む（読むだけ）。codes=[商品コード]（30件まで）。"""
    codes = [str(c).strip() for c in job.get("codes") or []][:30]
    if not codes:
        return {"ok": False, "error": "codes がありません"}
    fields = ["goods_id", "goods_name"] + ["goods_{}_item".format(n) for n in GOODS_ITEM_NOS]
    alive, rows, dead = _alive_fields_ep(budget, "api_v1_master_goods/search", fields,
                                         {"goods_id-in": ",".join(codes)})
    return {"ok": True, "fields_ok": alive, "fields_ng": dead, "goods": rows}


def job_goods_item_set(job, budget):
    """商品マスタの 項目N を書き換える。items=[{"code","value","expect"}]、item_no=1〜10。
    expect（今入っているはずの値）と違う商品が1件でもあれば何も送らない。送った後に読み直して返す。"""
    n = int(job.get("item_no") or 0)
    if n not in GOODS_ITEM_NOS:
        raise ValueError("item_no は1〜10です")
    items = [{"code": str(i["code"]).strip(), "value": str(i["value"]).strip(),
              "expect": str(i.get("expect") or "").strip()} for i in job.get("items") or []]
    if not items or len(items) > 30 or any(not i["value"] for i in items):
        raise ValueError("items は1〜30件・value は空にできません")
    field = "goods_{}_item".format(n)
    codes = [i["code"] for i in items]

    def read():
        rows = search_all(budget, "api_v1_master_goods/search", ["goods_id", field],
                          {"goods_id-in": ",".join(codes)})
        return {str(r["goods_id"]): str(r.get(field) or "") for r in rows}

    before = read()
    missing = [c for c in codes if c not in before]
    moved = [c for c in codes if c in before and before[c] != next(i["expect"] for i in items if i["code"] == c)]
    if missing or moved:
        return {"ok": False, "error": "missing" if missing else "moved", "codes": missing or moved, "before": before}
    if job.get("dry_run"):
        return {"ok": True, "dry_run": True, "before": before}
    data = goods.build_csv([{"syohin_code": i["code"], "org{}".format(n): i["value"]} for i in items])
    res = budget.call("api_v1_master_goods/upload", {"data_type": "csv", "data": data, "wait_flag": "1"})
    que, last = str(res.get("que_id") or ""), {}
    for _ in range(20):
        time.sleep(15)
        rows = budget.call(QUE_EP, {"fields": "que_id,que_status_id,que_message", "que_id-eq": que}).get("data") or []
        last = rows[0] if rows else {}
        if str(last.get("que_status_id")) in ("2", "-1"):
            break
    after = read()
    results = [{"code": i["code"], "before": before[i["code"]], "after": after.get(i["code"]),
                "ok": after.get(i["code"]) == i["value"]} for i in items]
    return {"ok": str(last.get("que_status_id")) == "2" and all(r["ok"] for r in results),
            "que_id": que, "que": last, "results": results}


# 新しい商品の登録で送ってよい列（NE商品一括登録の英語フィールド名 → 読み直すときの search の名前）。
# 列名は公式の upload のサンプル見出し（developer.next-engine.com/api/api_v1_master_goods/upload・2026-12-17 確認）。
# 区分・在庫数は送らない（区分はNEの既定＝通常・取扱中。在庫は入荷のときに stock_adjust で入れる）。
REGISTER_FIELDS = {"syohin_code": "goods_id", "syohin_name": "goods_name", "jan_code": "goods_jan_code",
                   "sire_code": "goods_supplier_id", "genka_tnk": "goods_cost_price", "baika_tnk": "goods_selling_price",
                   "org1": "goods_1_item",
                   # 商品区分（0=通常 / 20=受注発注）。新商品の登録（AIworkspace/new-item-desk）は受注発注で作る（2026-12-22）
                   "syohin_kbn": "goods_type_id",
                   # 型番（仕入先の品番）。発注のときに仕入先へ伝える番号（2026-12-22）
                   "kataban": "goods_model_number",
                   # 在庫定数・発注点。先に仕入れて売る新商品は 1・0 から始める（2026-12-24）
                   "zaiko_teisu": "goods_stock_constant", "hachu_ten": "goods_order_point"}
# NEが登録時に必須とする列（2026-12-17 実際に送って「売価は必須です」で弾かれた）
REGISTER_REQUIRED = ("syohin_code", "syohin_name", "baika_tnk")
REGISTER_MAX = 300      # 30→300（2026-12-29）。1回の指示は品数によらず 読む1＋upload（列の組の数）＋読み直し1 なので、分けるほど回数が増える
REGISTER_WAITS = (20, 30, 45, 60, 60, 60)      # 読み直してまだ入っていないときに、反映の状態を見る間隔（秒）


def _bad_rows(ques, last):
    """取り込みに失敗したアップロードのうち、NEが「16行目」のように教えた行の商品コード（純関数）。
    行番号は見出しを1行目と数える（2026-12-25 の失敗で確認）。行が分からない失敗が1つでもあれば空を返す（送り直さない）"""
    bad = set()
    for que, part in ques.items():
        if str((last.get(que) or {}).get("que_status_id")) != "-1":
            continue
        hit = [part[int(n) - 2]["syohin_code"] for n in re.findall(r"(\d+)行目", str(last[que].get("que_message")))
               if 2 <= int(n) <= len(part) + 1]
        if not hit:
            return set()
        bad.update(hit)
    return bad


def job_goods_register(job, budget):
    """新しい商品を商品マスタに登録する。items=[{syohin_code, syohin_name, jan_code, sire_code, genka_tnk, baika_tnk, org1, syohin_kbn, kataban, zaiko_teisu, hachu_ten}]。
    すでにNEにある商品コードが1件でもあれば何も送らない（既存の商品を上書きしない）。送った後に読み直して返す。"""
    items = [{k: str(i.get(k) or "").strip() for k in REGISTER_FIELDS} for i in job.get("items") or []]
    if not items or len(items) > REGISTER_MAX:
        raise ValueError("items は1〜{}件です".format(REGISTER_MAX))
    for i in items:
        if any(not i[k] for k in REGISTER_REQUIRED):
            raise ValueError("{} は空にできません".format("・".join(REGISTER_REQUIRED)))
    codes = [i["syohin_code"] for i in items]
    if len(set(codes)) != len(codes):
        raise ValueError("商品コードが重なっています")
    fields = list(REGISTER_FIELDS.values())

    def read():
        rows = search_all(budget, "api_v1_master_goods/search", fields + ["goods_merchandise_id", "goods_type_id"],
                          {"goods_id-in": ",".join(codes)})
        return {str(r["goods_id"]): r for r in rows}

    before = read()
    if before:
        return {"ok": False, "error": "exists", "codes": sorted(before)}
    if job.get("dry_run"):
        return {"ok": True, "dry_run": True, "csv": goods.build_csv([{k: v for k, v in i.items() if v} for i in items][:1])}
    sent = [{k: v for k, v in i.items() if v} for i in items]
    res = {}

    def send(rows_):
        """送って、入ったかを読み直す。全部入っていれば反映の状態は聞かない（1回減らす。2026-12-29）。
        入っていない商品があれば、終わるまで状態を見てからもう1度読む。戻り値：(読み直した中身, {que_id: 送った行})"""
        ques = {}
        for keys in dict.fromkeys(tuple(r) for r in rows_):      # 空の列は送らない（build_csv は全行同じ列を求める）
            part = [r for r in rows_ if tuple(r) == keys]
            up = budget.call("api_v1_master_goods/upload", {"data_type": "csv", "data": goods.build_csv(part), "wait_flag": "1"})
            ques[str(up.get("que_id") or "")] = part
        res.update({q: {} for q in ques})
        time.sleep(15 + len(rows_) // 10)
        got = read()
        if all(r["syohin_code"] in got for r in rows_):
            res.update({q: {"que_status_id": "2", "que_message": "読み直しで確認"} for q in ques})
            return got, ques
        for w in REGISTER_WAITS:
            for q in [q for q in ques if str(res[q].get("que_status_id")) not in ("2", "-1")]:
                rows = budget.call(QUE_EP, {"fields": "que_id,que_status_id,que_message", "que_id-eq": q}).get("data") or []
                res[q] = rows[0] if rows else {}
            if all(str(res[q].get("que_status_id")) in ("2", "-1") for q in ques):
                break
            time.sleep(w)
        return read(), ques

    after, ques = send(sent)
    bad = _bad_rows(ques, res)
    if bad:      # NEは1行でも不備があると全行を入れない。その商品（同じページの色・サイズごと）だけ外して、1回だけ送り直す
        pages = {c.split("-")[0] for c in bad}
        failed = [r for q, part in ques.items() if str(res[q].get("que_status_id")) == "-1" for r in part]
        rest = [r for r in failed if r["syohin_code"].split("-")[0] not in pages]
        if rest:
            after, _ = send(rest)

    def same(a, b):
        try:
            return float(a) == float(b)
        except (TypeError, ValueError):
            return str(a or "") == str(b or "")
    results = []
    for i in items:
        got = after.get(i["syohin_code"]) or {}
        diff = {k: got.get(f) for k, f in REGISTER_FIELDS.items() if i[k] and not same(got.get(f), i[k])}
        results.append({"code": i["syohin_code"], "ok": bool(got) and not diff, "diff": diff,
                        "merchandise": got.get("goods_merchandise_id"), "type": got.get("goods_type_id")})
    return {"ok": all(r["ok"] for r in results), "que": res, "results": results}


# 商品区分（goods_type_id）。0=通常 / 20=受注発注（2026-12-17 週次マスタの実データで確認）。書く列は商品一括登録の syohin_kbn
GOODS_TYPE_IDS = ("0", "20")


def _master_field_set(job, budget, api_field, csv_col, check, max_items=30):
    """商品マスタの1項目を書き換える共通の作り。items=[{"code","value","expect"}]（1回 max_items 件まで・既定30）。
    expect と違う商品が1件でもあれば何も送らない。送った後に読み直して返す。"""
    items = [{"code": str(i["code"]).strip(), "value": str(i["value"]).strip(),
              "expect": str(i.get("expect") or "").strip()} for i in job.get("items") or []]
    if not items or len(items) > max_items:
        raise ValueError(f"items は1〜{max_items}件です")
    for i in items:
        check(i["value"])
        check(i["expect"])
    codes = [i["code"] for i in items]

    def read():
        rows = search_all(budget, "api_v1_master_goods/search", ["goods_id", api_field], {"goods_id-in": ",".join(codes)})
        return {str(r["goods_id"]): str(r.get(api_field) or "") for r in rows}

    def same(a, b):
        try:
            return float(a) == float(b)
        except ValueError:
            return a == b

    before = read()
    missing = [c for c in codes if c not in before]
    moved = [i["code"] for i in items if i["code"] in before and not same(before[i["code"]], i["expect"])]
    if missing or moved:
        return {"ok": False, "error": "missing" if missing else "moved", "codes": missing or moved, "before": before}
    if job.get("dry_run"):
        return {"ok": True, "dry_run": True, "before": before}
    data = goods.build_csv([{"syohin_code": i["code"], csv_col: i["value"]} for i in items])
    res = budget.call("api_v1_master_goods/upload", {"data_type": "csv", "data": data, "wait_flag": "1"})
    que, last = str(res.get("que_id") or ""), {}
    for _ in range(20):
        time.sleep(15)
        rows = budget.call(QUE_EP, {"fields": "que_id,que_status_id,que_message", "que_id-eq": que}).get("data") or []
        last = rows[0] if rows else {}
        if str(last.get("que_status_id")) in ("2", "-1"):
            break
    after = read()
    results = [{"code": i["code"], "before": before[i["code"]], "after": after.get(i["code"]),
                "ok": same(after.get(i["code"], ""), i["value"])} for i in items]
    return {"ok": str(last.get("que_status_id")) == "2" and all(r["ok"] for r in results),
            "que_id": que, "que": last, "results": results}


def _check_type(v):
    if v not in GOODS_TYPE_IDS:
        raise ValueError("value・expect は 0/20 です")


def _check_cost(v):
    try:
        ok = 0 <= float(v) < 10_000_000
    except ValueError:
        ok = False
    if not ok:
        raise ValueError("原価・売価は0以上の数です")


def job_goods_type_set(job, budget):
    """商品区分（goods_type_id）を書き換える。value・expect は 0/20。書く列は商品一括登録の syohin_kbn"""
    return _master_field_set(job, budget, "goods_type_id", "syohin_kbn", _check_type)


def job_goods_cost_set(job, budget):
    """原価（goods_cost_price・税抜）を書き換える。書く列は商品一括登録の genka_tnk（2026-12-17 追加）"""
    return _master_field_set(job, budget, "goods_cost_price", "genka_tnk", _check_cost)


def job_goods_price_set(job, budget):
    """売価（goods_selling_price・税抜）を書き換える。書く列は商品一括登録の baika_tnk。まだ売っていない新商品の値段を直すときに使う（2026-12-23 追加）"""
    return _master_field_set(job, budget, "goods_selling_price", "baika_tnk", _check_cost)


# 発注の目安の2項目（商品一括登録の列名 → 読み直すときの search の名前）
ORDER_RULE_FIELDS = {"zaiko_teisu": "goods_stock_constant", "hachu_ten": "goods_order_point"}


def _check_order_rule(v):
    if v and not (v.isascii() and v.isdigit() and int(v) <= 999):
        raise ValueError("在庫定数・発注点は 0〜999 の整数です")


def job_goods_order_rule_set(job, budget):
    """在庫定数か発注点を書き換える（1回に1項目）。field="zaiko_teisu" か "hachu_ten"、items=[{"code","value","expect"}]（2026-12-24 追加）"""
    col = job.get("field")
    if col not in ORDER_RULE_FIELDS:
        raise ValueError("field は {} のどちらかです".format("・".join(ORDER_RULE_FIELDS)))
    if any(str(i.get("value") or "").strip() == "" for i in job.get("items") or []):
        raise ValueError("value は空にできません（0にするときは文字の \"0\"）")
    return _master_field_set(job, budget, ORDER_RULE_FIELDS[col], col, _check_order_rule)


def _check_name(v):
    if not v or any(c in v for c in "\r\n\t"):
        raise ValueError("商品名は空・改行なしです")


def job_goods_name_set(job, budget):
    """商品名（goods_name）を書き換える。書く列は商品一括登録の syohin_name。頭の印（【P】など）の付け外し・文字化けの直しに使う（2026-12-22 追加）。
    値段や区分と違い売り方が変わらないので、1回300件まで（30件ずつだとAPIの回数が10倍になる。2026-12-24）"""
    return _master_field_set(job, budget, "goods_name", "syohin_name", _check_name, max_items=300)


# 取扱区分（goods_merchandise_id）。0=取扱中 / 1=取扱中止 / 2=ﾒｰｶｰ取扱中止（master_sync の実データで確認）
MERCHANDISE_IDS = ("0", "1", "2")
# 商品マスタアップロードCSVで取扱区分を書く列名（NE商品一括登録の英語フィールド名）
MERCHANDISE_UPLOAD_FIELD = "toriatukai_kbn"
MERCHANDISE_BULK_MAX = 2000


def job_goods_merchandise_set(job, budget):
    """商品マスタの取扱区分を書き換える。items=[{"code","value","expect"}]（value・expect は 0/1/2）。
    expect（今入っているはずの値）と違う商品が1件でもあれば何も送らない（人が先に直した分を上書きしない）。
    送った後に読み直して返す。仕入先サイトとの照合で、欠品扱いのまま入荷していた・終売なのに欠品扱い、を直す。"""
    # no_stock=True の商品は、NEのフリー在庫が1以上なら変えない（仕入先が欠品でも、手元の在庫は売れるため。
    # 欠品 復活の「先回り」＝売れる商品を仕入先の欠品に合わせて取扱中止にするときに使う。2026-12-16）
    # type_value / type_expect（任意）＝同じアップロードで商品区分（0=通常 / 20=受注発注）も書く。
    # 在庫表の仕入先は「在庫あり＝受注発注＋取扱中・欠品＝通常＋取扱中止」のように2つを組で切り替える（カゴ開け表の決まり。2026-12-17）。
    # 1回のアップロードにまとめるので NE API の回数は増えない。expect と同じく、今の値が type_expect と違えば送らない
    items = [{"code": str(i["code"]).strip(), "value": str(i["value"]).strip(),
              "expect": str(i.get("expect") or "").strip(), "no_stock": bool(i.get("no_stock")),
              "type_value": str(i.get("type_value") or "").strip(), "type_expect": str(i.get("type_expect") or "").strip()}
             for i in job.get("items") or []]
    # bulk=True は在庫表をまとめて読む仕入先の分（アーテック等）。1回のアップロードにまとめてNE APIの回数を抑える
    # （読むのは200件ずつ。2026-12-16）
    cap = MERCHANDISE_BULK_MAX if job.get("bulk") else 30
    if not items or len(items) > cap:
        raise ValueError("items は1〜{}件です".format(cap))
    if any(i["value"] not in MERCHANDISE_IDS or i["expect"] not in MERCHANDISE_IDS for i in items):
        raise ValueError("value・expect は 0/1/2 です")
    with_type = any(i["type_value"] for i in items)
    if with_type and any((i["type_value"] or i["type_expect"]) and
                         (i["type_value"] not in GOODS_TYPE_IDS or i["type_expect"] not in GOODS_TYPE_IDS) for i in items):
        raise ValueError("type_value・type_expect は 0/20 です（両方そろえる）")
    field = job.get("upload_field") or MERCHANDISE_UPLOAD_FIELD
    codes = [i["code"] for i in items]

    want_stock = any(i["no_stock"] for i in items)
    free, gtype = {}, {}

    def read():
        fields = ["goods_id", "goods_merchandise_id"] + (["stock_free_quantity"] if want_stock else []) \
            + (["goods_type_id"] if with_type else [])
        rows = []
        for k in range(0, len(codes), 200):
            rows += search_all(budget, "api_v1_master_goods/search", fields, {"goods_id-in": ",".join(codes[k:k + 200])})
        if want_stock:
            free.update({str(r["goods_id"]): float(r.get("stock_free_quantity") or 0) for r in rows})
        if with_type:
            gtype.update({str(r["goods_id"]): str(r.get("goods_type_id") or "") for r in rows})
        return {str(r["goods_id"]): str(r.get("goods_merchandise_id") or "") for r in rows}

    before = read()
    type_before = dict(gtype)
    missing = [c for c in codes if c not in before]
    moved = [i["code"] for i in items if i["code"] in before and
             (before[i["code"]] != i["expect"] or (i["type_expect"] and type_before.get(i["code"]) != i["type_expect"]))]
    stocked = [i["code"] for i in items if i["no_stock"] and free.get(i["code"], 0) > 0]
    dropped = {}
    if job.get("drop_changed") and not missing and (moved or stocked):
        # 外して残りだけ送る（欠品 復活の指示。外した分は呼んだ側が「人が直していた・手元に在庫あり」として記録する）。
        # 返して出し直させると、出し直すたびに読み直しで NE API を1回ずつ使っていた（2026-12-18 1回の送信で6回）
        dropped = {"dropped_moved": moved, "dropped_stocked": [c for c in stocked if c not in set(moved)]}
        gone = set(moved) | set(stocked)
        items = [i for i in items if i["code"] not in gone]
        codes = [i["code"] for i in items]
        if not items:
            return {"ok": True, "results": [], "before": before, **dropped}
    elif missing or moved:
        return {"ok": False, "error": "missing" if missing else "moved", "codes": missing or moved, "before": before}
    elif stocked:
        return {"ok": False, "error": "stocked", "codes": stocked, "before": before}
    if job.get("dry_run"):
        return {"ok": True, "dry_run": True, "before": before, **dropped}
    if with_type:
        # 全行の列をそろえる（build_csv の決まり）。商品区分を変えない商品は今の値をそのまま入れる
        data = goods.build_csv([{"syohin_code": i["code"], "syohin_kbn": i["type_value"] or type_before[i["code"]],
                                 field: i["value"]} for i in items])
    else:
        data = goods.build_csv([{"syohin_code": i["code"], field: i["value"]} for i in items])
    res = budget.call("api_v1_master_goods/upload", {"data_type": "csv", "data": data, "wait_flag": "1"})
    que, last = str(res.get("que_id") or ""), {}
    for _ in range(20):
        time.sleep(15)
        rows = budget.call(QUE_EP, {"fields": "que_id,que_status_id,que_message", "que_id-eq": que}).get("data") or []
        last = rows[0] if rows else {}
        if str(last.get("que_status_id")) in ("2", "-1"):
            break
    after = read()
    results = []
    for i in items:
        c = i["code"]
        r = {"code": c, "before": before[c], "after": after.get(c), "ok": after.get(c) == i["value"]}
        if with_type:
            r.update(type_before=type_before.get(c), type_after=gtype.get(c))
            r["ok"] = r["ok"] and gtype.get(c) == (i["type_value"] or type_before.get(c))
        results.append(r)
    return {"ok": str(last.get("que_status_id")) == "2" and all(r["ok"] for r in results),
            "que_id": que, "que": last, "results": results, **dropped}


def job_open_rows(job, budget):
    """goods_ids の商品を含む、出荷前（受注状態50未満・キャンセルなし）の伝票の明細を全部返す（読むだけ）。
    氏名・住所は取らない。"""
    goods_ids = [str(g) for g in job.get("goods_ids") or []][:30]
    if not goods_ids:
        return {"ok": False, "error": "goods_ids がありません"}
    since = job.get("since") or (_now() - datetime.timedelta(days=30)).strftime("%Y-%m-%d")
    hit = search_all(budget, ROW_EP, ["receive_order_row_receive_order_id"],
                     {"receive_order_row_goods_id-in": ",".join(goods_ids), "receive_order_row_cancel_flag-eq": "0",
                      "receive_order_row_last_modified_date-gte": since})
    ids = sorted({str(r["receive_order_row_receive_order_id"]) for r in hit})
    orders, rows = [], []
    for i in range(0, len(ids), 200):
        chunk = ",".join(ids[i:i + 200])
        orders += search_all(budget, BASE_EP, ["receive_order_id", "receive_order_order_status_id",
                                               "receive_order_order_status_name", "receive_order_date",
                                               "receive_order_last_modified_date", "receive_order_cancel_type_id"],
                             {"receive_order_id-in": chunk, "receive_order_order_status_id-in": "0,1,2,20,30,40",
                              "receive_order_cancel_type_id-eq": "0"})
    open_ids = [str(o["receive_order_id"]) for o in orders]
    for i in range(0, len(open_ids), 200):
        rows += search_all(budget, ROW_EP, ROW_FIELDS + ["receive_order_row_unit_price"],
                           {"receive_order_row_receive_order_id-in": ",".join(open_ids[i:i + 200])})
    return {"ok": True, "since": since, "orders": orders, "rows": rows}


def job_open_orders(job, budget):
    """もらっている注文の発送方法を、変更後の配送サイズにそろえる（決まりは lib/receiving/open_orders.py）。
    ふだんは入荷登録の画面が直す。ここは試運転と、画面を通らなかった分の直し用。
    changes=[{code, old, new}]。直すのは apply_ids に書いた伝票だけ（無ければ読むだけ）。届け先は返さない。"""
    from lib.receiving import open_orders as oo
    only = {str(x) for x in job.get("apply_ids") or []}
    results = []
    for rec in oo.find(budget.call, job.get("changes") or []):
        r = oo.public(rec)
        if rec["action"] == "fix" and rec["order_id"] in only and not job.get("dry_run"):
            try:
                oo.apply_one(budget.call, rec)
                r["applied"] = True
            except Exception as exc:  # noqa: BLE001
                r.update(applied=False, error=str(exc)[:300])
        results.append(r)
    # 今月の NE API の内訳（割り振りの見直し用。NE API は呼ばない）
    used = usage._read()
    return {"ok": all(r.get("applied") is not False for r in results), "results": results,
            "ne_usage": {k: used.get(k) for k in ("month", "calls", "by", "prev_calls", "prev_by")}}


def row_update_xml(changes, recalc=False):
    """受注明細の数・キャンセルだけを書く update の data（XML）。changes: [{row_no, quantity?|cancel?}]
    recalc：同じ更新で再計算フラグも送る（明細を取り消しても、再計算を同じ更新で送らないと商品計・総合計が元のまま。
    2026-12-19 伝票203216 で確かめた。画面で取り消した 202183 は取り消した明細を除いた金額になっていた）"""
    parts = []
    for c in changes:
        inner = []
        if "quantity" in c:
            q = int(c["quantity"])
            if q < 1:
                raise ValueError("数は1以上です（減らし切るときは cancel）")
            inner.append("<receive_order_row_quantity>{}</receive_order_row_quantity>".format(q))
        if c.get("cancel"):
            inner.append("<receive_order_row_cancel_flag>1</receive_order_row_cancel_flag>")
        if not inner:
            raise ValueError("書く項目がありません")
        parts.append('<receive_order_row_no value="{}">{}</receive_order_row_no>'.format(int(c["row_no"]), "".join(inner)))
    base = "<receiveorder_base><receive_order_recalculate_flag>1</receive_order_recalculate_flag></receiveorder_base>" if recalc else ""
    return ('<?xml version="1.0" encoding="utf-8"?><root>' + base + '<receiveorder_row>'
            + "".join(parts) + "</receiveorder_row></root>")


def job_row_qty(job, budget):
    """受注明細の数を直す／行をキャンセルする。ops=[{"order_id","row_no","goods_id","expect_qty","quantity"|"cancel"}]
    今の明細の 商品コード・数 が expect と違う行が1件でもある伝票は送らない（伝票ごと）。出荷確定済みは触らない。"""
    ops = job.get("ops") or []
    if not ops or len(ops) > ROW_QTY_MAX_OPS:
        raise ValueError("ops は1〜{}件です".format(ROW_QTY_MAX_OPS))
    by_order = {}
    for op in ops:
        by_order.setdefault(str(op["order_id"]), []).append(op)
    fresh = _fresh_many(budget, list(by_order))
    rows = search_all(budget, ROW_EP, ROW_FIELDS, {"receive_order_row_receive_order_id-in": ",".join(by_order)})
    cur = {(str(r["receive_order_row_receive_order_id"]), str(r["receive_order_row_no"])): r for r in rows}
    results = []
    for oid, group in by_order.items():
        base = fresh.get(oid)
        res = {"order_id": oid, "rows": [str(g["row_no"]) for g in group]}
        bad = []
        for g in group:
            r = cur.get((oid, str(g["row_no"])))
            if (not r or str(r["receive_order_row_goods_id"]) != str(g["goods_id"])
                    or int(float(r["receive_order_row_quantity"])) != int(g["expect_qty"])
                    or str(r["receive_order_row_cancel_flag"]) != "0"):
                bad.append(str(g["row_no"]))
        if not base or str(base.get("receive_order_cancel_type_id")) != "0":
            res.update(ok=False, error="gone")
        elif int(base.get("receive_order_order_status_id") or 0) >= 50:
            res.update(ok=False, error="shipped")
        elif bad:
            res.update(ok=False, error="moved", bad_rows=bad)
        elif job.get("dry_run"):
            res.update(ok=True, dry_run=True)
        else:
            try:
                budget.call(UPDATE_EP, {"receive_order_id": oid,
                                        "receive_order_last_modified_date": base["receive_order_last_modified_date"],
                                        "data": row_update_xml([{k: v for k, v in g.items()
                                                                 if k in ("row_no", "quantity", "cancel")} for g in group],
                                                               recalc=bool(job.get("recalc")))})
                res.update(ok=True)
            except Exception as exc:  # noqa: BLE001
                res.update(ok=False, error=type(exc).__name__, detail=str(exc)[:300])
        results.append(res)
    after = []
    if not job.get("dry_run"):
        after = search_all(budget, ROW_EP, ROW_FIELDS, {"receive_order_row_receive_order_id-in": ",".join(by_order)})
    return {"ok": all(r["ok"] for r in results), "results": results, "rows_after": after}


ADD_ROW_MAX = 10


def add_row_xml(row_no, goods_id, goods_name, quantity, unit_price=0):
    """受注明細に1行足す update の data（XML）。今ある行番号より大きい番号を渡す。"""
    q = int(quantity)
    if q < 1 or q > 20:
        raise ValueError("数は1〜20です")
    return ('<?xml version="1.0" encoding="utf-8"?><root><receiveorder_row>'
            '<receive_order_row_no value="{}">'
            '<receive_order_row_goods_id>{}</receive_order_row_goods_id>'
            '<receive_order_row_goods_name>{}</receive_order_row_goods_name>'
            '<receive_order_row_quantity>{}</receive_order_row_quantity>'
            '<receive_order_row_unit_price>{}</receive_order_row_unit_price>'
            '</receive_order_row_no></receiveorder_row></root>').format(
                int(row_no), escape(str(goods_id)), escape(str(goods_name)), q, int(unit_price))


def job_add_row(job, budget):
    """受注明細に商品の行を足す（ラッピング袋の付け漏れなど）。ops=[{"order_id","goods_id","quantity"}]。
    その商品の行が既にある伝票・出荷確定済み・キャンセルの伝票には足さない（二重に足さない）。"""
    ops = job.get("ops") or []
    if not ops or len(ops) > ADD_ROW_MAX:
        raise ValueError("ops は1〜{}件です".format(ADD_ROW_MAX))
    ids = sorted({str(o["order_id"]) for o in ops})
    codes = sorted({str(o["goods_id"]) for o in ops})
    master = {str(r["goods_id"]): r for r in search_all(budget, "api_v1_master_goods/search",
                                                         ["goods_id", "goods_name"], {"goods_id-in": ",".join(codes)})}
    fresh = _fresh_many(budget, ids)
    rows = search_all(budget, ROW_EP, ROW_FIELDS, {"receive_order_row_receive_order_id-in": ",".join(ids)})
    results = []
    for op in ops:
        oid, gid = str(op["order_id"]), str(op["goods_id"])
        mine = [r for r in rows if str(r["receive_order_row_receive_order_id"]) == oid]
        base = fresh.get(oid)
        res = {"order_id": oid, "goods_id": gid}
        if gid not in master:
            res.update(ok=False, error="no_goods")
        elif not base or str(base.get("receive_order_cancel_type_id")) != "0":
            res.update(ok=False, error="gone")
        elif int(base.get("receive_order_order_status_id") or 0) >= 50:
            res.update(ok=False, error="shipped")
        elif any(str(r["receive_order_row_goods_id"]) == gid and str(r["receive_order_row_cancel_flag"]) == "0" for r in mine):
            res.update(ok=False, error="exists")
        elif job.get("dry_run"):
            res.update(ok=True, dry_run=True, next_row=max([int(r["receive_order_row_no"]) for r in mine] or [0]) + 1)
        else:
            no = max([int(r["receive_order_row_no"]) for r in mine] or [0]) + 1
            try:
                budget.call(UPDATE_EP, {"receive_order_id": oid,
                                        "receive_order_last_modified_date": base["receive_order_last_modified_date"],
                                        "data": add_row_xml(no, gid, master[gid]["goods_name"], op["quantity"])})
                res.update(ok=True, row_no=no)
            except Exception as exc:  # noqa: BLE001
                res.update(ok=False, error=type(exc).__name__, detail=str(exc)[:300])
        results.append(res)
    after = [] if job.get("dry_run") else search_all(budget, ROW_EP, ROW_FIELDS,
                                                      {"receive_order_row_receive_order_id-in": ",".join(ids)})
    return {"ok": all(r["ok"] for r in results), "results": results, "rows_after": after}


JOBS = {"stock_adjust": job_stock_adjust, "goods_items": job_goods_items, "supplier_master": job_supplier_master, "goods_item_set": job_goods_item_set, "goods_merchandise_set": job_goods_merchandise_set, "goods_register": job_goods_register, "new_item_register": job_goods_register, "goods_type_set": job_goods_type_set, "goods_cost_set": job_goods_cost_set, "goods_price_set": job_goods_price_set, "goods_order_rule_set": job_goods_order_rule_set, "goods_name_set": job_goods_name_set, "kehin_fukkatsu": job_goods_merchandise_set, "open_rows": job_open_rows, "open_orders": job_open_orders, "row_qty": job_row_qty, "add_row": job_add_row, "order_prep": job_order_prep, "order_upload": job_order_upload,
        "ping": job_ping, "snapshot": job_snapshot, "apply": job_apply, "ship": job_ship,
        "holds": job_holds, "receipted": job_receipted, "inspect": job_inspect, "fields": job_fields, "csvsrc": job_csvsrc, "history": job_history, "shipped_list": job_shipped_list, "confirm_peek": job_confirm_peek, "wait_reasons": job_wait_reasons, "confirm_stats": job_confirm_stats, "deposit_stats": job_deposit_stats, "yahoo_orders": job_yahoo_orders, "yahoo_item_peek": job_yahoo_item_peek, "yahoo_stock": job_yahoo_stock, "yahoo_item_csv": job_yahoo_item_csv, "yahoo_new_item": job_yahoo_new_item, "yahoo_upload_results": job_yahoo_upload_results, "yahoo_lib_image": job_yahoo_lib_image, "yahoo_options": job_yahoo_options, "yahoo_variants": job_yahoo_variants, "yahoo_item_text": job_yahoo_item_text, "dokon_peek": job_dokon_peek, "bundle": job_bundle, "unpaid_mall": job_unpaid_mall, "order_amounts": job_order_amounts, "order_notes": job_order_notes, "banchi": job_banchi, "confirm_master": job_confirm_master, "exit": job_exit}


def run_job(job):
    jid = str(job["id"])
    kind = job.get("kind")
    budget = Budget(int(job.get("budget") or JOB_BUDGET))
    # NE APIの内訳：処理の種類ごとに数える。ドライランと、手で動かした回（oneoff）は単発（lib/ne_api/budget_plan.py）
    usage.set_caller("土日祝出荷:{}".format(kind), oneoff=True if job.get("dry_run") or job.get("oneoff") else None)
    started = _now().isoformat(timespec="seconds")
    try:
        if kind not in JOBS:
            raise ValueError("知らない指示です: {}".format(kind))
        out = JOBS[kind](job, budget)
    except Exception as exc:  # noqa: BLE001
        out = {"ok": False, "error": type(exc).__name__, "detail": str(exc)[:300],
               "trace": traceback.format_exc()[-1500:]}
    out.update(id=jid, kind=kind, started_at=started, finished_at=_now().isoformat(timespec="seconds"),
               ne_calls=budget.used)
    _write_json("ws_result_{}.json".format(jid), out)
    # 公開ログに出すのは件数と種類だけ
    n = len(out.get("results") or out.get("orders") or [])
    print("[weekend_ship] job={} kind={} ok={} items={} ne_calls={}".format(
        jid, kind, out.get("ok"), n, budget.used), flush=True)
    return bool(out.get("exit"))


def _shared_get(name):
    """共通の置き場（GapBoard の Supabase・shared_secrets）から最新の1行を読んで復号する。
    PC（weekend-shipping）が指示と出荷日の一覧をここへ暗号化して追記する。
    ドライブを使わないのは、PCとこのリポジトリのGoogle認可がどちらも drive.file で、
    相手のアプリが作ったファイルが見えないため（2026-11-17 に確認）。"""
    import requests
    from cryptography.fernet import Fernet
    url = os.environ.get("SHARED_SECRETS_URL", "").rstrip("/")
    anon = os.environ.get("SHARED_SECRETS_ANON_KEY", "")
    key = os.environ.get("SHARED_SECRETS_KEY", "")
    if not (url and anon and key):
        raise RuntimeError("SHARED_SECRETS_* が未設定です")
    r = requests.post(url + "/rest/v1/rpc/shared_secret_get", timeout=20,
                      headers={"apikey": anon, "Authorization": "Bearer " + anon, "Content-Type": "application/json"},
                      json={"p_name": name, "p_reader": "github-actions"})
    r.raise_for_status()
    rows = r.json() or []
    if not rows:
        return None
    return json.loads(Fernet(key.encode()).decrypt(rows[0]["ciphertext"].encode()).decode("utf-8"))


def job_is_stale(job, now):
    """置かれてから時間がたちすぎた指示か（純関数）。id の先頭は PC の日時（JST）YYYYmmdd_HHMMSS。
    日時が読めない指示は古いとみなさない（今までどおり実行する）。"""
    try:
        at = datetime.datetime.strptime(str(job["id"])[:15], "%Y%m%d_%H%M%S").replace(tzinfo=JST)
    except (KeyError, ValueError):
        return False
    limit = EXIT_JOB_MAX_AGE_MINUTES if job.get("kind") == "exit" else JOB_MAX_AGE_MINUTES
    return (now - at).total_seconds() > limit * 60


def idle_action(idle_seconds, handled):
    """指示が来ていない間にどうするか（純関数）: None=待つ / "release"=席を空けて終わる。"""
    limit = RELEASE_IDLE_MINUTES if handled else NO_JOB_EXIT_MINUTES
    return "release" if idle_seconds > limit * 60 else None


def pending_jobs():
    job = _shared_get("weekend_ship_job")
    if not job or job_is_stale(job, _now()):
        return []
    done = drive_master.find_file("ws_result_{}.json".format(job["id"]), _folder())
    return [] if done else [job]


def is_ship_day(today):
    try:
        cal = _shared_get("weekend_ship_calendar") or {}
        return today in (cal.get("ship_dates") or [])
    except Exception as exc:  # noqa: BLE001
        print("[weekend_ship] 出荷日の一覧を読めません: {}".format(type(exc).__name__), flush=True)
        return False


def serve(until_hhmm, force=False):
    today = _now().strftime("%Y-%m-%d")
    if not force and not is_ship_day(today):
        print("[weekend_ship] {} は出荷日の一覧にありません。待ち受けずに終わります。".format(today), flush=True)
        return 0
    if until_hhmm == "auto":   # ジョブの上限6時間の手前まで。時刻では閉めない（2026-12-25。指示が来なければ数分で席を空ける）
        end = _now() + datetime.timedelta(hours=5, minutes=40)
    else:
        hh, mm = (int(x) for x in until_hhmm.split(":"))
        end = _now().replace(hour=hh, minute=mm, second=0, microsecond=0)
    last_job = time.time()
    handled = 0
    print("[weekend_ship] 待ち受け開始（{}まで）".format(end.strftime("%H:%M")), flush=True)
    _write_json("ws_ne_alive.json", {"at": _now().isoformat(timespec="seconds"),
                                     "until": end.isoformat(timespec="seconds"), "handled": 0})
    last_alive = time.time()
    while _now() < end:
        if time.time() - last_alive > ALIVE_EVERY:
            _write_json("ws_ne_alive.json", {"at": _now().isoformat(timespec="seconds"),
                                             "until": end.isoformat(timespec="seconds"), "handled": handled})
            last_alive = time.time()
        try:
            for job in pending_jobs():
                stop = run_job(job)
                handled += 1
                last_job = time.time()
                if stop:
                    _write_json("ws_ne_alive.json", {"at": _now().isoformat(timespec="seconds"), "ended": True,
                                                     "handled": handled, "by": "exit"})
                    print("[weekend_ship] PCの指示で待ち受けを終えます handled={}".format(handled), flush=True)
                    return 0
        except Exception as exc:  # noqa: BLE001
            print("[weekend_ship] 待ち受け中のエラー: {}".format(type(exc).__name__), flush=True)
        action = idle_action(time.time() - last_job, handled)
        if action == "release":
            _write_json("ws_ne_alive.json", {"at": _now().isoformat(timespec="seconds"), "ended": True,
                                             "handled": handled, "by": "idle"})
            print("[weekend_ship] {}分間指示が無いので席を空けます handled={}".format(
                RELEASE_IDLE_MINUTES if handled else NO_JOB_EXIT_MINUTES, handled), flush=True)
            return 0
        usage.flush()
        time.sleep(POLL_SECONDS)
    _write_json("ws_ne_alive.json", {"at": _now().isoformat(timespec="seconds"), "ended": True,
                                     "handled": handled})
    print("[weekend_ship] 待ち受け終了 handled={}".format(handled), flush=True)
    return 0


def probe():
    """使う項目が実在するかと、発送方法・受注状態の一覧を Drive に書く。ログには件数だけ。"""
    usage.set_caller("土日祝出荷:probe", oneoff=True)   # 項目の確かめ＝試験
    budget = Budget(40)
    report = {"at": _now().isoformat(timespec="seconds"), "fields": {}, "lists": {}}
    alive = list(BASE_FIELDS)
    for _ in range(10):
        try:
            data = budget.call(BASE_EP, {"fields": ",".join(alive), "limit": "50",
                                         "receive_order_order_status_id-eq": "20"}).get("data") or []
            break
        except Exception as exc:  # noqa: BLE001
            named = [f for f in alive if f in str(exc)]
            if not named:
                report["error"] = str(exc)[:300]
                data = []
                break
            for f in named:
                alive.remove(f)
                report["fields"][f] = "使えない"
    for f in alive:
        report["fields"][f] = "使える"
    # 値の分布（個人情報でない項目だけ）
    dist = {}
    for key in ("receive_order_delivery_id", "receive_order_delivery_name", "receive_order_gruoping_tag",
                "receive_order_confirm_check_id", "receive_order_shop_id"):
        if key in alive:
            c = {}
            for row in data:
                v = str(row.get(key))
                c[v] = c.get(v, 0) + 1
            dist[key] = c
    report["status20_sample"] = {"count": len(data), "distribution": dist}
    # 印刷待ち・印刷済みの全件の内訳（受注月・店舗・発送方法・確認チェック・出荷予定日の有無）。
    # 古い伝票が残っていると、受注状態だけで対象を決めたときに一緒に出荷してしまうため
    keys = ["receive_order_id", "receive_order_date", "receive_order_shop_id", "receive_order_delivery_name",
            "receive_order_confirm_check_id", "receive_order_send_plan_date", "receive_order_last_modified_date",
            "receive_order_statement_delivery_instruct_printing_date"]
    for sid in ("20", "40"):
        try:
            rows = search_all(budget, BASE_EP, keys, {"receive_order_order_status_id-eq": sid,
                                                      "receive_order_cancel_type_id-eq": "0"})
        except Exception as exc:  # noqa: BLE001
            report["status_" + sid] = "取得できません: " + str(exc)[:200]
            continue
        agg = {"total": len(rows)}
        for label, fn in (("order_month", lambda r: (r.get("receive_order_date") or "")[:7]),
                          ("modified_month", lambda r: (r.get("receive_order_last_modified_date") or "")[:7]),
                          ("shop", lambda r: r.get("receive_order_shop_id")),
                          ("delivery", lambda r: r.get("receive_order_delivery_name")),
                          ("confirm", lambda r: r.get("receive_order_confirm_check_id")),
                          ("send_plan", lambda r: (r.get("receive_order_send_plan_date") or "")[:10]),
                          ("instruct_print", lambda r: (r.get("receive_order_statement_delivery_instruct_printing_date") or "")[:10])):
            c = {}
            for r in rows:
                v = str(fn(r))
                c[v] = c.get(v, 0) + 1
            agg[label] = dict(sorted(c.items(), key=lambda kv: -kv[1])[:40])
        # 直近14日に受注したものだけの内訳
        recent = [r for r in rows if (r.get("receive_order_date") or "") >= (_now() - datetime.timedelta(days=14)).strftime("%Y-%m-%d")]
        agg["recent14_total"] = len(recent)
        c = {}
        for r in recent:
            k = "{}|{}|confirm={}".format(r.get("receive_order_shop_id"), r.get("receive_order_delivery_name"),
                                          r.get("receive_order_confirm_check_id"))
            c[k] = c.get(k, 0) + 1
        agg["recent14"] = c
        report["status_" + sid] = agg
    for name, ep in (("delivery", "api_v1_system_delivery/info"),
                     ("order_status", "api_v1_system_orderstatus/info"),
                     ("shop", "api_v1_master_shop/search")):
        try:
            params = {"fields": "shop_id,shop_name"} if name == "shop" else None
            report["lists"][name] = budget.call(ep, params).get("data")
        except Exception as exc:  # noqa: BLE001
            report["lists"][name] = "取得できません: " + str(exc)[:200]
    _write_json("ws_probe.json", report)
    print("[weekend_ship] probe: 使える項目{}個 / 使えない{}個 / 印刷待ちの見本{}件 / NE API {}回".format(
        sum(1 for v in report["fields"].values() if v == "使える"),
        sum(1 for v in report["fields"].values() if v == "使えない"), len(data), budget.used), flush=True)
    return 0


CHECK_FILE = "ws_check.json"
CHECK_DAYS = 7


def check_targets():
    """必ず使える前提で NE に渡している項目（1つでも無いと、その処理が丸ごと止まる）。"""
    from lib.receiving import open_orders as oo
    return {BASE_EP: sorted(set(BASE_FIELDS) | set(FRESH_FIELDS.split(",")) | set(CONFIRM_FIELDS)
                            | {"receive_order_consignee_address1"}),
            ROW_EP: sorted(set(ROW_FIELDS) | set(CONFIRM_ROW_FIELDS) | set(oo.ROW_FIELDS)
                           | {"receive_order_row_unit_price"})}


def check_reason(targets, last, now):
    """点検が要る理由（要らなければ空）。last は前回合格したときの記録。"""
    if not last:
        return "前回の合格の記録が無い"
    if last.get("targets") != targets:
        return "使う項目が変わった"
    if now - datetime.datetime.fromisoformat(last["at"]) >= datetime.timedelta(days=CHECK_DAYS):
        return "前回の合格から{}日たった".format(CHECK_DAYS)
    return ""


def check():
    """プログラムを直したとき（push）の自動点検（2026-12-25 ユーザーと決めた形）。

    前は直すたびに probe（NE API 6回）を走らせ、12月は60回＝360回使った。使う項目が変わったのは2回だけで、
    使えない項目があっても成功で終わっていた。今は、使う項目が変わったときか前回の合格から7日たったときだけ
    NE に2回聞き、使えない項目があれば失敗で終わる。プログラムが読み込めるかは、毎回ここを通ることで確かめる。"""
    targets = check_targets()
    f = drive_master.find_file(CHECK_FILE, _folder())
    why = check_reason(targets, _read_json(f["id"]) if f else None, _now())
    if not why:
        print("[weekend_ship] check: 使う項目は前回の合格から変わっていない（NE API 0回）", flush=True)
        return 0
    usage.set_caller("土日祝出荷:probe", oneoff=True)
    budget, bad = Budget(4), []
    for ep, fields in targets.items():
        try:
            budget.call(ep, {"fields": ",".join(fields), "limit": "1"})
        except client.NEAuthError:
            raise
        except client.NEError as exc:
            named = [x for x in fields if re.search("(?<![a-z0-9_]){}(?![a-z0-9_])".format(x), str(exc))]
            if not named:
                raise          # 通信やNE側の都合。項目の問題と決めつけない
            bad += named
    print("[weekend_ship] check: {} / 使えない項目 {} / NE API {}回".format(
        why, "、".join(bad) or "なし", budget.used), flush=True)
    if bad:
        return 1               # 合格を記録しない＝次に直したときも点検する
    _write_json(CHECK_FILE, {"at": _now().isoformat(timespec="seconds"), "targets": targets})
    return 0


def main():
    ap = argparse.ArgumentParser(description="土日祝出荷の NE API 担当")
    ap.add_argument("--probe", action="store_true")
    ap.add_argument("--check", action="store_true", help="使う項目が変わったときだけ点検する（push のとき）")
    ap.add_argument("--serve", action="store_true")
    ap.add_argument("--until", default="11:30")
    ap.add_argument("--force", action="store_true", help="出荷日の一覧に無くても待ち受ける（試験用）")
    args = ap.parse_args()
    try:
        if args.probe:
            return probe()
        if args.check:
            return check()
        if args.serve:
            return serve(args.until, args.force)
        ap.print_help()
        return 2
    finally:
        usage.flush()


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:  # noqa: BLE001
        print("[weekend_ship] FAILED: {}".format(type(exc).__name__), file=sys.stderr, flush=True)
        sys.exit(1)
