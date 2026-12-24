# -*- coding: utf-8 -*-
"""
Yahoo の追加画像（/lib/ の写真）の、決めた範囲だけを差し替える（2026-12-24〜）。

■ 守ること
  ・差し替える前に今の写真を読み、呼び出し側の控え（sha256）と同じときだけ送る。
    違えば何もしない（控えの無い写真を消さない・無い名前の写真を新しく作らない）
  ・送るのは同じファイル名・同じ大きさの JPEG。商品との結び付きは変わらない
  ・削除API（deleteLibImage）は使わない

公式: https://developer.yahoo.co.jp/webapi/shopping/uploadLibImagePack.html（2026-12-24 確認）
  POST multipart file=ZIP（25MBまで・1枚2MBまで）、seller_id はクエリ。10,000枚/時まで。登録と同時に本番へ反映。
  directory を省くと「パーツ」に入る。同名のときの扱いは書かれていないので、最初の1枚で確かめてから広げる。
"""
import base64
import hashlib
import io
import re
import zipfile

import requests

from . import client
from .item_upload import _base, _messages, _rate_limit, TIMEOUT

NAME = re.compile(r"^[0-9A-Za-z_.\-]+\.jpg$")
MAX_BYTES = 2 * 1024 * 1024
MAX_ZIP = 25 * 1024 * 1024


class SkipImage(Exception):
    """この1枚だけ見送る理由。"""


def patch_image(raw, sha256, box, patch):
    """今の写真 raw の box=(x, y) に patch（画像の bytes）を貼った JPEG を返す。控えと違えば SkipImage。"""
    from PIL import Image
    if hashlib.sha256(raw).hexdigest() != sha256:
        raise SkipImage("今の写真が控えと違います")
    im = Image.open(io.BytesIO(raw))
    if im.format != "JPEG":
        raise SkipImage("JPEG ではありません")
    icc = im.info.get("icc_profile")
    p = Image.open(io.BytesIO(patch)).convert("RGB")
    x, y = int(box[0]), int(box[1])
    if x < 0 or y < 0 or x + p.width > im.width or y + p.height > im.height:
        raise SkipImage("貼る場所が写真からはみ出します")
    out = im.convert("RGB")
    out.paste(p, (x, y))
    extra = {"icc_profile": icc} if icc else {}
    for quality in (95, 90, 85):
        buf = io.BytesIO()
        out.save(buf, "JPEG", quality=quality, subsampling=0, **extra)
        if buf.tell() <= MAX_BYTES:
            return buf.getvalue()
    raise SkipImage("2MBに収まりません")


def current(name):
    """今 Yahoo に出ている写真。"""
    r = requests.get(f"https://shopping.c.yimg.jp/lib/{client.seller_id()}/{name}", timeout=TIMEOUT)
    if r.status_code != 200 or r.content[:3] != b"\xff\xd8\xff":
        raise SkipImage(f"今の写真を読めません（HTTP {r.status_code}）")
    return r.content


def upload_pack(files, directory=None):
    """{ファイル名: bytes} を ZIP で送る。"""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_STORED) as z:
        for name, data in files.items():
            z.writestr(name, data)
    if buf.tell() > MAX_ZIP:
        raise ValueError("ZIPが25MBを超えています")
    from . import rakuten_badge
    rakuten_badge.refuse(buf.getvalue())
    _rate_limit()
    data = {"directory": directory} if directory else None
    res = requests.post(f"{_base()}/uploadLibImagePack",
                        headers={"Authorization": f"Bearer {client.access_token()}"},
                        params={"seller_id": client.seller_id()}, data=data,
                        files={"file": ("images.zip", buf.getvalue(), "application/zip")}, timeout=(10, 120))
    status, errors = _messages(client.decode(res))
    if res.status_code >= 400 or status.upper() != "OK":
        raise client.YahooError(f"追加画像を送れません（HTTP {res.status_code}）: {errors or client.decode(res)[:300]}")
    return errors


def info(name):
    """追加画像の一覧から、その名前の1件を読む（読むだけ）。無ければ None。"""
    import xml.etree.ElementTree as ET
    _rate_limit()
    res = requests.get(f"{_base()}/libImageList", headers={"Authorization": f"Bearer {client.access_token()}"},
                       params={"seller_id": client.seller_id(), "query": name.rsplit(".", 1)[0], "results": 100},
                       timeout=TIMEOUT)
    if res.status_code >= 400:
        raise client.YahooError(f"libImageList HTTP {res.status_code}: {client.decode(res)[:300]}")
    found = []
    for r in ET.fromstring(client.decode(res)).iter():
        if r.tag.split("}")[-1] == "Result":
            row = {c.tag.split("}")[-1]: (c.text or "").strip() for c in r.iter() if c is not r}
            if row.get("Name") == name:
                found.append(row)
    return found


def replace_parts(items, dry_run=True, directory=None):
    """items=[{"name","sha256","box":[x,y],"patch":base64}] → {"ok","sent":[…],"skipped":{name:理由}}"""
    files, skipped, sent, size = {}, {}, [], 0
    for it in items:
        name = str(it.get("name") or "")
        try:
            if not NAME.match(name):
                raise SkipImage("ファイル名が決まりと違います")
            data = patch_image(current(name), it["sha256"], it["box"], base64.b64decode(it["patch"]))
        except SkipImage as exc:
            skipped[name] = str(exc)
            continue
        if files and size + len(data) > MAX_ZIP - 1024 * 1024:
            if not dry_run:
                upload_pack(files, directory)
            sent += list(files)
            files, size = {}, 0
        files[name] = data
        size += len(data)
    if files:
        if not dry_run:
            upload_pack(files, directory)
        sent += list(files)
    return {"ok": not skipped, "dry_run": dry_run, "sent": sent, "skipped": skipped}
