#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
日次バッチ: Yahoo の全商品の発送日情報（在庫あり時・在庫切れ時の管理番号）を取り、Drive に置く。読み取りだけ。

使い道: ローカルの「楽天納期 NE区分照合」（AIworkspace/rakuten-nouki-guard）が Drive から読み、
NE の商品区分と食い違う商品を業務 集約デスクに出す（2026-12-14〜）。
鍵を PC に置かない決まりなので、Yahoo の取得はここ（GitHub Actions）でやる。

流れ（公式: downloadRequest → downloadList → downloadSubmit。生成は非同期）:
  1. downloadRequest type=1（商品データ・全商品）
  2. downloadList で、要求より後に作られた data.csv が出るまで待つ（最大 WAIT_MINUTES 分）
  3. downloadSubmit type=1 で CSV を取り、照合に要る列だけ残して Drive に版数付きで保存する
     （yahoo_leadtime_YYYYMMDD_NNN.csv・上書きしない）

このリポジトリは公開なので、商品の中身はログにもリポジトリにも出さない（件数と列名だけ出す）。
CSV の列はストアエディター「商品管理 → CSVダウンロード項目の選択」の設定で決まる。
発送日の列が無ければ失敗にする（「食い違いなし」に丸めないため）。

必要な環境変数: GOOGLE_* / YAHOO_CLIENT_ID / YAHOO_CLIENT_SECRET / YAHOO_SELLER_ID / PRODUCT_MASTER_FOLDER_ID
"""
import csv
import io
import os
import sys
import time
from datetime import datetime, timedelta, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from batch import st_shim                          # noqa: E402
st_shim.install()

import requests                                    # noqa: E402

from lib import master_store                       # noqa: E402
from lib.invoice import drive_master               # noqa: E402
from lib.yahoo_api import client                   # noqa: E402
from lib.yahoo_api import items as yitems          # noqa: E402

TAG = "[yahoo_leadtime_dump]"
WAIT_MINUTES = 40
PREFIX = "yahoo_leadtime"
# 残す列（無いものは飛ばす）。発送日の列は名前の揺れに備えて「lead-time」を含む列を全部残す
KEEP = ("code", "sub-code", "name", "display", "options")


def _get(path, params):
    time.sleep(1.1)                                # 1クエリー/秒
    r = requests.get(f"{yitems._base()}{path}", headers=yitems._headers(), params=params, timeout=300)
    return r


def _created_files(seller):
    r = _get("/downloadList", {"seller_id": seller, "type": 1})
    if r.status_code >= 400:
        raise RuntimeError(f"downloadList HTTP {r.status_code}: {client.decode(r)[:300]}")
    text = client.decode(r)
    import xml.etree.ElementTree as ET
    out = []
    for res in ET.fromstring(text).iter():
        if yitems._strip_ns(res.tag) != "Result":
            continue
        row = {yitems._strip_ns(c.tag): (c.text or "").strip() for c in res}
        if row.get("CreateTime"):
            out.append(row)
    return out


def _parse_time(s):
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


def main():
    seller = client.seller_id()
    if not seller:
        raise RuntimeError("YAHOO_SELLER_ID が未設定です")
    asked = datetime.now(timezone.utc) - timedelta(minutes=1)
    try:
        yitems._post("/downloadRequest", {"seller_id": seller, "type": 1})
    except yitems.YahooHTTPError as e:
        # pm-06004 = 準備中（前の要求がまだ作られている）。そのまま待つ
        if "pm-06004" not in str(e):
            raise
        print(f"{TAG} 前の要求の準備中。できるまで待つ", flush=True)
    deadline = time.time() + WAIT_MINUTES * 60
    while True:
        ready = [f for f in _created_files(seller) if _parse_time(f["CreateTime"]) >= asked - timedelta(minutes=30)]
        if ready:
            break
        if time.time() > deadline:
            raise RuntimeError(f"{WAIT_MINUTES}分待っても商品データが作られませんでした")
        time.sleep(30)
    r = _get("/downloadSubmit", {"seller_id": seller, "type": 1})
    if r.status_code >= 400:
        raise RuntimeError(f"downloadSubmit HTTP {r.status_code}: {client.decode(r)[:300]}")
    raw = r.content
    for enc in ("utf-8-sig", "cp932"):
        try:
            text = raw.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    else:
        raise RuntimeError("商品データの文字コードを読めません")
    rows = list(csv.DictReader(io.StringIO(text)))
    header = list(rows[0].keys()) if rows else []
    print(f"{TAG} 列名: {header}", flush=True)
    lead = [h for h in header if "lead-time" in h.lower() or "leadtime" in h.lower()]
    if not rows:
        raise RuntimeError("商品データが0件でした")
    if not lead:
        raise RuntimeError("発送日の列がありません。ストアエディター「CSVダウンロード項目の選択」で"
                           "発送日（在庫あり時・在庫切れ時）を選んでください")
    cols = [h for h in header if h in KEEP] + lead
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=cols, extrasaction="ignore", lineterminator="\n")
    w.writeheader()
    w.writerows(rows)
    name = drive_master.upload_versioned(buf.getvalue().encode("utf-8"), PREFIX, master_store.folder_id())
    print(f"{TAG} {len(rows)}商品・列 {cols} を {name} に保存", flush=True)
    dump_stock(rows)


STOCK_PREFIX = "yahoo_stock"


def dump_stock(rows):
    """公開中の商品の在庫数を getStock で読み、Drive に置く（読み取りだけ）。
    使い道: ローカルの「モール在庫 NE連携照合」（AIworkspace/stock-sync-watch）が NE の在庫と突き合わせ、
    NE から在庫が届いていない商品を見つける（2026-12-18〜。Qoo10 が1週間届いていなかったのを受けて）。
    個別商品コードがある商品は「商品コード:個別商品コード」で問い合わせる（そうしないと親の1行しか返らない）。"""
    codes = []
    for r in rows:
        if str(r.get("display") or "") != "1":
            continue
        subs = [p.rsplit("=", 1)[1].strip() for p in (r.get("sub-code") or "").split("&") if "=" in p]
        codes += [f"{r['code']}:{s}" for s in subs] if subs else [r["code"]]
    got, errors = [], []
    for i in range(0, len(codes), 1000):
        time.sleep(1.1)
        _, res, err = yitems.get_stock(codes[i:i + 1000])
        got += res
        errors += err
    if errors:
        raise RuntimeError(f"在庫参照でエラー {len(errors)} 件: {errors[:3]}")
    if len(got) < len(codes):
        raise RuntimeError(f"在庫を読み切れません（問い合わせ {len(codes)} / 返り {len(got)}）")
    cols = ["ItemCode", "SubCode", "Quantity", "AllowOverdraft", "StockClose", "UpdateTime"]
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=cols, extrasaction="ignore", lineterminator="\n")
    w.writeheader()
    w.writerows(got)
    name = drive_master.upload_versioned(buf.getvalue().encode("utf-8"), STOCK_PREFIX, master_store.folder_id())
    print(f"{TAG} 在庫 {len(got)}SKU を {name} に保存", flush=True)


if __name__ == "__main__":
    main()
