# -*- coding: utf-8 -*-
"""Yahoo!ショッピング 注文検索API（orderList）を読む（読むだけ）。

入金ステータス PayStatus：0=入金待ち・1=入金済み。Yahoo!ショッピングが提供する支払い方法（PayPay残高・
クレジットカード等）は、お客様の支払いに応じて Yahoo 側で自動的に遷移する（注文詳細APIの説明）。
IsReadOnly：1=注文後10分のお客様がキャンセルできる間（読み取り専用）／0=お客様からはキャンセルできない状態。
根拠: https://developer.yahoo.co.jp/webapi/shopping/orderList.html ・ orderInfo.html（最後に確認した日 2026-12-16）
"""
from __future__ import annotations

import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone

import requests

from lib.yahoo_api import client

URL = "https://circus.shopping.yahooapis.jp/ShoppingWebService/V1/orderList"
JST = timezone(timedelta(hours=9))


class YahooOrderError(RuntimeError):
    pass


def list_orders(start: datetime, end: datetime, fields: list[str], extra_condition: str = "") -> list[dict]:
    """start〜end（JST）に注文された注文の fields。2000件を超えたら次のページも読む。"""
    out, first = [], 1
    while True:
        body = (f"<Req><Search><Result>2000</Result><Start>{first}</Start><Sort>+order_time</Sort><Condition>"
                f"<OrderTimeFrom>{start:%Y%m%d%H%M%S}</OrderTimeFrom><OrderTimeTo>{end:%Y%m%d%H%M%S}</OrderTimeTo>"
                f"{extra_condition}</Condition><Field>{','.join(fields)}</Field></Search>"
                f"<SellerId>{client.seller_id()}</SellerId></Req>")
        r = requests.post(URL, data=body.encode("utf-8"), timeout=(10, 30),
                          headers={"Authorization": "Bearer " + client.access_token(),
                                   "Content-Type": "application/xml; charset=utf-8"})
        text = client.decode(r)
        if r.status_code != 200:
            raise YahooOrderError(f"orderList HTTP {r.status_code}: {text[:300]}")
        root = ET.fromstring(text)
        rows = [{f: (o.findtext(f) or "") for f in fields} for o in root.findall(".//OrderInfo")]
        out += rows
        total = int(root.findtext(".//TotalCount") or 0)
        if len(rows) < 2000 or len(out) >= total:
            return out
        first += 2000


def recent(days: int, fields: list[str]) -> list[dict]:
    now = datetime.now(JST)
    return list_orders(now - timedelta(days=days), now, fields)
