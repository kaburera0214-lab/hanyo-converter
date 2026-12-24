# -*- coding: utf-8 -*-
"""楽天の受賞マーク入りの写真は、Yahoo へ送る前に止まる。"""
import io
import zipfile
from pathlib import Path

import pytest

pytest.importorskip("PIL")
from PIL import Image  # noqa: E402

from lib.yahoo_api import new_item, rakuten_badge as rb  # noqa: E402


def _zip(mark):
    im = Image.new("RGB", (180, 180), "white")
    if mark:
        t = Image.open(Path(rb.__file__).parent / "badge" / "badge_right.png").convert("RGB")
        im.paste(t, (180 - t.width - 3, 2))
    j, z = io.BytesIO(), io.BytesIO()
    im.save(j, "JPEG", quality=95)
    with zipfile.ZipFile(z, "w") as f:
        f.writestr("a.jpg", j.getvalue())
    return z.getvalue()


def test_marked_image_is_refused_before_sending(monkeypatch):
    monkeypatch.setattr(new_item.requests, "post", lambda *a, **k: pytest.fail("送ってはいけない"))
    with pytest.raises(ValueError, match="受賞マーク"):
        new_item.upload_images(_zip(True))


def test_plain_image_passes():
    rb.refuse(_zip(False))


def test_lib_image_is_refused_too(monkeypatch):
    from lib.yahoo_api import lib_image
    monkeypatch.setattr(lib_image.requests, "post", lambda *a, **k: pytest.fail("送ってはいけない"))
    raw = zipfile.ZipFile(io.BytesIO(_zip(True))).read("a.jpg")
    with pytest.raises(ValueError, match="受賞マーク"):
        lib_image.upload_pack({"a.jpg": raw})
