# -*- coding: utf-8 -*-
"""
楽天の商品ページに文字で書いた金額が、今の価格と食い違っていないかを確かめる（読むだけ）。

価格改定の画面は反映のあとに自動でこれを見る。画面を通さずに価格を変えたとき
（SSの値下げ・RMSで手で直した・AIにAPIで変えてもらった など）は、変えたあとにこれを走らせる。
見ることの中身は lib/pricing/page_text_check.py が正本。AIは使わないのでトークンはかからない。

使い方（RMS_SERVICE_SECRET / RMS_LICENSE_KEY を環境変数か .streamlit/secrets.toml に置いて）:
    python tools/page_price_check.py nowo0017                 # 商品管理番号を並べる
    python tools/page_price_check.py nowo0017 --old 17980     # 変える前の価格が残っていないかも見る
    python tools/page_price_check.py --all                    # 公開中の全商品（RMSを約200回読む）

食い違い・判定できずが1件でもあれば終了コード1（0件なら0）。
"""
import argparse
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from lib.event import rms_api                    # noqa: E402
from lib.pricing import page_text_check as ptc   # noqa: E402
from lib.pricing import rakuten_price            # noqa: E402

SEARCH = "/es/2.0/items/search"


def all_items():
    out, cur = [], "*"
    while True:
        data = rms_api.get(SEARCH, params={"hits": 100, "cursorMark": cur})
        out.extend(r.get("item", r) for r in data.get("results", []))
        nxt = data.get("nextCursorMark")
        if not nxt or nxt == cur:
            break
        cur = nxt
    if not out:
        raise SystemExit("楽天の商品が0件と返った（取得できていない）")
    return [i for i in out if not i.get("hideItem")]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("manage_numbers", nargs="*")
    ap.add_argument("--old", type=int, action="append", default=[], help="変える前の価格（何度でも）")
    ap.add_argument("--all", action="store_true")
    a = ap.parse_args()
    if not rms_api.is_configured():
        print("NG: RMS_SERVICE_SECRET / RMS_LICENSE_KEY が未設定です。")
        return 2
    if not a.all and not a.manage_numbers:
        ap.error("商品管理番号か --all を指定してください")

    items = all_items() if a.all else [rakuten_price._get_item(mn) for mn in a.manage_numbers]
    # 説明文で他の商品へリンクして書いた価格（類似商品の枠など）は、リンク先の今の価格と比べる
    pool = list(items)
    if not a.all:
        have = {str(i.get("manageNumber")).lower() for i in items}
        linked = {mn for i in items for where, t in ptc.texts(i) if where in ptc.DESC_PLACES
                  for mn, _, _ in ptc.linked_prices(t)} - have
        for mn in sorted(linked):
            try:
                pool.append(rakuten_price._get_item(mn))
            except Exception:  # noqa: BLE001（楽天に無いリンク先は比べない）
                pass
    prices_of = ptc.price_map([i for i in pool if not i.get("hideItem")])
    findings, images = [], 0
    for item in items:
        findings += ptc.check_item(item, old_prices=a.old, prices_of=prices_of)
        images += ptc.image_estimate(item)["画像の枚数"]

    print(f"確認した商品: {len(items)}件 / 食い違い・判定できず: {len(findings)}件")
    for f in findings:
        actual = "" if f["実際"] is None else f" → 実際 {f['実際']:,}円"
        print(f"  [{f['種類']}] {f['商品管理番号']} {f['場所']}: {f['書いてある文']}"
              f"（書いてある {f['書いてある金額'] or '-'}円{actual}）{f['メモ']}")
    print(f"画像の中の文字は見ていません（{images:,}枚・読むなら約{images * ptc.TOKENS_PER_IMAGE:,}"
          "トークンの目安）。")
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main())
