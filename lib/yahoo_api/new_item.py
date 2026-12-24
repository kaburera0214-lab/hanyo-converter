# -*- coding: utf-8 -*-
"""
Yahoo への新しい商品の出品（2026-12-17〜）。

本人の決まり：商品ページの調整・登録は、売っている全モールでそろえる。楽天にあって Yahoo に無い商品は登録する。

■ 使う type は 1（追加）だけ。必ず「その商品コードが Yahoo に無い」ことを確かめてから送る
  uploadItemFile の type=1 は、同じ商品コードがあると、CSV に書かなかった欄を消す（公式の説明）。
  既にある商品を直すときは、このモジュールではなく item_upload（type=4 項目指定）を使う。
  type=2（上書き）はストアの全商品を消して入れ替えるので、どこでも使わない（使用禁止）。
  見張り：tests/test_mall_routes.py の test_new_item_checks_absence_before_add

■ 流れ
  1. getItem でコードが無いことを確かめる（読めなかったら止める。「無い」と「読めない」を混ぜない）
  2. 画像を uploadItemImagePack（ZIP）で上げる。ファイル名で商品に付く（商品画像＝<code>.jpg、詳細画像＝<code>_1〜20.jpg）
     item-image-urls に他社（楽天GOLD）のURLを入れると U-001-0249 で弾かれる（2026-12-17 実際に弾かれた）。
     元の画像は公開のURLから取り、1枚ずつ間をあけて取る（相手のサイトに負担をかけない）
  3. 商品CSV（Shift-JIS）を type=1 で送る
  4. 呼び出し側で reservePublish（反映予約）し、getItem で読み直して確かめる
  在庫は NE のモール商品に取り込んだあと、NE の在庫連携で入る（ここでは触らない）。

公式: https://developer.yahoo.co.jp/webapi/shopping/uploadItemFile.html ・ upload_format.html（2026-12-17 確認）
"""
import csv
import io

import requests

from . import category_repair, client
from .item_upload import _base, _messages, _rate_limit, TIMEOUT

TYPE_ADD = 1          # 追加。コードが無いと確かめた商品にだけ使う

# 公式の必須（path, name, code, price, product-category）＋このツールで書く列。
# 列名を間違えると全件弾かれる（U-004-0020）。追加するときは公式の項目表で確かめる。
COLUMNS = ["path", "name", "code", "price", "product-category", "headline", "caption", "explanation",
           "jan", "options", "sub-code", "item-image-urls", "postage-set", "lead-time-instock",
           "lead-time-outstock", "taxable", "delivery", "display"]
REQUIRED = ("path", "name", "code", "price", "product-category")


class AlreadyExists(client.YahooError):
    pass


def options_and_subcodes(label, choices):
    """選択肢1つの商品の options / sub-code を組み立てる。choices=[(表示名, 個別商品コード)]
    書き方は Yahoo の商品データ（gais0002 など）の実物に合わせた（2026-12-17）：
      options  = 「種類 A B C」＋空行
      sub-code = 「種類:A=code&種類:B=code」"""
    bad = [v for v, _ in choices if not v or any(ch in v for ch in ' 　|;:&=#"\\')]
    if bad or any(ch in label for ch in ' 　|;:&=#"\\'):
        raise ValueError(f"選択肢に使えない文字があります: {bad or label}")
    opts = label + " " + " ".join(v for v, _ in choices) + "\n\n"
    sub = "&".join(f"{label}:{v}={c}" for v, c in choices)
    return opts, sub


def build_csv(item):
    """item（COLUMNS の dict）→ Shift-JIS の CSV bytes。必須が空なら止める。"""
    missing = [k for k in REQUIRED if not str(item.get(k) or "").strip()]
    if missing:
        raise ValueError(f"必須の項目が空です: {missing}")
    unknown = [k for k in item if k not in COLUMNS]
    if unknown:
        raise ValueError(f"このツールが知らない列です（公式の項目表で確かめてから COLUMNS に足す）: {unknown}")
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=COLUMNS, lineterminator="\r\n")
    w.writeheader()
    w.writerow({k: item.get(k, "") for k in COLUMNS})
    return buf.getvalue().encode("cp932")      # 変換できない文字はここで落とす（化けたまま出さない）


def ensure_absent(code):
    """Yahoo にそのコードが無いこと。ある → AlreadyExists、読めない → YahooError のまま上げる。"""
    try:
        category_repair.get_item(code)
    except category_repair.YahooItemNotFound:
        return True
    raise AlreadyExists(f"Yahoo に {code} が既にあります。新規の追加（type=1）は使えません（直すなら項目指定）")


def fetch_images(code, urls, wait=2.0):
    """公開の画像URL → ZIP（商品画像＝<code>.jpg、以降 <code>_1〜20.jpg）。1枚2MBまで・JPEGだけ。"""
    import time
    import zipfile
    buf = io.BytesIO()
    names = []
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for i, url in enumerate(urls[:21]):
            if i:
                time.sleep(wait)
            r = requests.get(url, timeout=(10, 30))
            r.raise_for_status()
            if not r.content[:3] == b"\xff\xd8\xff":
                raise ValueError(f"JPEG ではありません: {url}")
            if len(r.content) > 2 * 1024 * 1024:
                raise ValueError(f"2MBを超えています: {url}")
            name = f"{code}.jpg" if i == 0 else f"{code}_{i}.jpg"
            z.writestr(name, r.content)
            names.append(name)
    data = buf.getvalue()
    if len(data) > 25 * 1024 * 1024:
        raise ValueError("ZIPが25MBを超えています")
    return data, names


def upload_images(zip_bytes):
    from . import rakuten_badge
    rakuten_badge.refuse(zip_bytes)
    seller = client.seller_id()
    _rate_limit()
    res = requests.post(f"{_base()}/uploadItemImagePack",
                        headers={"Authorization": f"Bearer {client.access_token()}"},
                        params={"seller_id": seller}, files={"file": ("images.zip", zip_bytes, "application/zip")},
                        timeout=TIMEOUT)
    status, errors = _messages(client.decode(res))
    if res.status_code >= 400 or status.upper() != "OK":
        raise client.YahooError(f"画像のアップロードに失敗しました（HTTP {res.status_code}）: {errors or client.decode(res)[:300]}")
    return True


def add_new(item, dry_run=False, image_urls=()):
    """新しい商品を1つ Yahoo に追加する。戻り値 {"ok", "dry_run", "errors", "images"}。反映予約は呼び出し側。"""
    data = build_csv(item)
    ensure_absent(item["code"])
    if dry_run:
        return {"ok": True, "dry_run": True, "errors": [], "bytes": len(data)}
    images = []
    if image_urls:
        zip_bytes, images = fetch_images(item["code"], list(image_urls))
        upload_images(zip_bytes)
    seller = client.seller_id()
    if not seller:
        raise client.YahooNotConfigured("Secrets に YAHOO_SELLER_ID が未設定です。")
    _rate_limit()
    res = requests.post(f"{_base()}/uploadItemFile",
                        headers={"Authorization": f"Bearer {client.access_token()}"},
                        params={"seller_id": seller}, data={"type": str(TYPE_ADD)},
                        files={"file": ("new_item.csv", data, "text/csv")}, timeout=TIMEOUT)
    if res.status_code in (401, 403):
        raise client.YahooAuthError(f"Yahoo APIの認証に失敗しました（HTTP {res.status_code}）。再認可してください。")
    status, errors = _messages(client.decode(res))
    if res.status_code >= 400 or status.upper() != "OK" or errors:
        return {"ok": False, "dry_run": False, "errors": errors or [f"HTTP {res.status_code} {status}"], "images": images}
    return {"ok": True, "dry_run": False, "errors": [], "images": images}


def peek(code, max_len=2000):
    """手本にする既存の商品を getItem で読む（読むだけ）。タグ名→最初の値。max_len=None で省略なし。"""
    import xml.etree.ElementTree as ET
    seller = client.seller_id()
    category_repair._rate_limit("getItem")
    res = requests.get(f"{_base()}/getItem", headers={"Authorization": f"Bearer {client.access_token()}"},
                       params={"seller_id": seller, "item_code": code}, timeout=TIMEOUT)
    if res.status_code >= 400:
        return {"code": code, "error": f"HTTP {res.status_code}"}
    out = {}
    for el in ET.fromstring(client.decode(res)).iter():
        k = el.tag.split("}")[-1]
        v = (el.text or "").strip()
        if v and k not in out:
            out[k] = v[:max_len]
    return out


def upload_results(limit=3):
    """商品CSV（file_type=2）の取り込み結果を新しい順に読む（読むだけ）。
    uploadItemFile は受け付けたら OK を返すだけで、行ごとのエラーはここでしか分からない（2026-12-17 実際に
    OK のあと商品が現れなかった）。dataCheckHistorySummary → dataCheckHistoryDetail（error_type=0 全部）。"""
    import xml.etree.ElementTree as ET
    seller = client.seller_id()
    h = {"Authorization": f"Bearer {client.access_token()}"}

    def rows(path, params):
        category_repair._rate_limit(path)
        res = requests.get(f"{_base()}/{path}", headers=h, params={"seller_id": seller, **params}, timeout=TIMEOUT)
        if res.status_code >= 400:
            raise client.YahooError(f"{path} HTTP {res.status_code}: {client.decode(res)[:300]}")
        out = []
        for r in ET.fromstring(client.decode(res)).iter():
            if r.tag.split("}")[-1] == "Result":
                out.append({c.tag.split("}")[-1]: (c.text or "").strip() for c in r})
        return out

    checks = rows("dataCheckHistorySummary", {"file_type": 2, "start": 1, "results": limit})
    for c in checks:
        if c.get("CheckId") and c.get("ErrorNum") not in ("", "0"):
            c["errors"] = rows("dataCheckHistoryDetail", {"check_id": c["CheckId"], "error_type": 0, "start": 1, "results": 50})
    return checks


def image_results(limit=3):
    """画像の取り込み結果（v2 dataCheckHistorySummary dataType=IMAGE → Detail）を新しい順に読む（読むだけ）。
    publishStatus: 1 反映中 / 2 完了 / 3 エラー含む / 4 エラーで未反映 / 5 完了（画像は商品と未紐付け）"""
    seller = client.seller_id()
    h = {"Authorization": f"Bearer {client.access_token()}"}
    base = _base().replace("/V1", "/V2")

    def get(path, params):
        category_repair._rate_limit(path)
        res = requests.get(f"{base}/{path}", headers=h, params={"seller_id": seller, **params}, timeout=TIMEOUT)
        if res.status_code >= 400:
            raise client.YahooError(f"{path} HTTP {res.status_code}: {client.decode(res)[:300]}")
        return res.json()

    s = get("dataCheckHistorySummary", {"dataType": "IMAGE", "limit": limit, "offset": 0})
    rows = s if isinstance(s, list) else next((v for v in s.values() if isinstance(v, list)), []) if isinstance(s, dict) else []
    for r in rows[:limit]:
        bid = isinstance(r, dict) and (r.get("bulkId") or r.get("bulk_id"))
        if bid:
            try:
                r["detail"] = get("dataCheckHistoryDetail", {"bulkId": bid, "dataType": "IMAGE", "limit": 50, "offset": 0})
            except client.YahooError as exc:
                r["detail"] = str(exc)
    return {"rows": rows[:limit], "raw": None if rows else s}
