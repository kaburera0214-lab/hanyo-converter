# -*- coding: utf-8 -*-
"""Yahoo の注文API（orderList）が今のアプリで使えるかを確かめる（読むだけ）。

直近 DAYS 日の注文を、支払い方法×入金ステータス×決済ステータス×読み取り専用 の件数だけにして出す。
公開リポジトリなので、注文番号・氏名・住所・金額はログに出さない。
使い方: python batch/yahoo_order_probe.py [日数]
"""
from __future__ import annotations

import collections
import os
import sys
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from batch import st_shim  # noqa: E402
st_shim.install()

import requests  # noqa: E402

from lib.yahoo_api import client  # noqa: E402

URL = "https://circus.shopping.yahooapis.jp/ShoppingWebService/V1/orderList"
FIELDS = "OrderId,OrderStatus,PayStatus,PayType,PayMethod,PayMethodName,SettleStatus,IsReadOnly"


def main(days: int = 7) -> int:
    jst = timezone(timedelta(hours=9))
    now = datetime.now(jst)
    body = (f"<Req><Search><Result>2000</Result><Start>1</Start><Sort>-order_time</Sort><Condition>"
            f"<OrderTimeFrom>{(now - timedelta(days=days)):%Y%m%d%H%M%S}</OrderTimeFrom>"
            f"<OrderTimeTo>{now:%Y%m%d%H%M%S}</OrderTimeTo></Condition>"
            f"<Field>{FIELDS}</Field></Search><SellerId>{client.seller_id()}</SellerId></Req>")
    r = requests.post(URL, data=body.encode("utf-8"), timeout=(10, 30),
                      headers={"Authorization": "Bearer " + client.access_token(),
                               "Content-Type": "application/xml; charset=utf-8"})
    text = client.decode(r)
    print("HTTP", r.status_code, "X-SWS-Authorize-Status:", r.headers.get("X-SWS-Authorize-Status"))
    if r.status_code != 200:
        # エラーの本文にはコードと説明だけが入る（注文の中身は無い）
        print(text[:500])
        return 1
    root = ET.fromstring(text)
    orders = root.findall(".//OrderInfo")
    print("TotalCount:", root.findtext(".//TotalCount"), "returned:", len(orders))
    c = collections.Counter()
    for o in orders:
        c[tuple(o.findtext(f) or "" for f in ("PayMethod", "PayMethodName", "PayStatus", "PayType", "SettleStatus",
                                              "OrderStatus", "IsReadOnly"))] += 1
    print("PayMethod | PayMethodName | PayStatus | PayType | SettleStatus | OrderStatus | IsReadOnly : 件数")
    for k, v in sorted(c.items()):
        print(" | ".join(k), ":", v)
    return 0


if __name__ == "__main__":
    sys.exit(main(int(sys.argv[1]) if len(sys.argv) > 1 else 7))
