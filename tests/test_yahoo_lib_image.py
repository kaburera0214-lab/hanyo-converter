# -*- coding: utf-8 -*-
"""Yahoo の追加画像の部分差し替え：控えと違う写真は送らない・範囲の外は変えない。"""
import base64
import hashlib
import io

import pytest

pytest.importorskip("PIL")
from PIL import Image  # noqa: E402

from lib.yahoo_api import lib_image as li  # noqa: E402


def _img(color, size, fmt="JPEG"):
    b = io.BytesIO()
    Image.new("RGB", size, color).save(b, fmt)
    return b.getvalue()


RAW = _img((200, 0, 0), (100, 100))
PATCH = _img((255, 255, 255), (20, 10), "PNG")


def _item(**kw):
    return {"name": "a_top.jpg", "sha256": hashlib.sha256(RAW).hexdigest(), "box": [80, 0],
            "patch": base64.b64encode(PATCH).decode(), **kw}


@pytest.fixture
def sent(monkeypatch):
    out = []
    monkeypatch.setattr(li, "current", lambda name: RAW)
    monkeypatch.setattr(li, "upload_pack", lambda files, directory=None: out.append(files))
    return out


def test_only_the_box_changes(sent):
    r = li.replace_parts([_item()], dry_run=False)
    assert r["ok"] and r["sent"] == ["a_top.jpg"]
    im = Image.open(io.BytesIO(sent[0]["a_top.jpg"]))
    assert im.size == (100, 100) and min(im.getpixel((95, 4))) > 240 and im.getpixel((20, 60))[1] < 15


def test_dry_run_does_not_send(sent):
    assert li.replace_parts([_item()])["sent"] == ["a_top.jpg"] and sent == []


@pytest.mark.parametrize("bad", [{"sha256": "0" * 64}, {"name": "../x.jpg"}, {"box": [90, 0]}])
def test_skips_when_not_sure(sent, bad):
    r = li.replace_parts([_item(**bad)], dry_run=False)
    assert not r["ok"] and r["skipped"] and sent == []
