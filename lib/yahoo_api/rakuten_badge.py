# -*- coding: utf-8 -*-
"""楽天の受賞マークが入った写真を Yahoo に送らないための見分け（2026-12-24 決定：Yahoo からは外す・楽天は残す）。

楽天の先頭写真をそのまま使うと、ほかのモールの名前が Yahoo に出る。見本（badge/*.png。幅180に縮めたときのマークの部分）を
写真の上のほうに重ねて比べる。AI は使わない。見本と判定は aupay-sync の src/badge.py と同じ（直すときは両方）。
"""
import io
import zipfile
from pathlib import Path

LIMIT = 35  # 1画素の差の平均（0〜255）。マークありは28以下、無しは41以上


def distance(raw):
    import numpy as np
    from PIL import Image
    im = Image.open(io.BytesIO(raw)).convert("RGB")
    a = np.asarray(im.resize((180, max(60, round(im.height * 180 / im.width))), Image.LANCZOS), dtype=np.int16)
    best = 255.0
    for f in sorted((Path(__file__).parent / "badge").glob("badge_*.png")):
        t = np.asarray(Image.open(f).convert("RGB"), dtype=np.int16)
        h, w = t.shape[:2]
        for y in range(0, min(10, a.shape[0] - h) + 1):
            for x in range(0, a.shape[1] - w + 1):
                if x <= 8 or x >= a.shape[1] - w - 8:
                    best = min(best, float(np.abs(a[y:y + h, x:x + w] - t).mean()))
    return best


def refuse(zip_bytes):
    """ZIP の中にマーク入りの写真があれば、送る前に止める。"""
    with zipfile.ZipFile(io.BytesIO(zip_bytes)) as z:
        bad = [n for n in z.namelist() if distance(z.read(n)) < LIMIT]
    if bad:
        raise ValueError("楽天の受賞マークが入った写真は Yahoo に送れません（マークの無い写真に替える）: " + ", ".join(bad))
