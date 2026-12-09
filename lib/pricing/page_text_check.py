# -*- coding: utf-8 -*-
"""
価格を変えたあと、商品ページの「文字で書いた金額」が新しい価格と食い違っていないかを見る。

【なぜ必要か】
価格はAPIで正しく変わっても、選択肢名・商品名・キャッチコピー・説明文に人が書いた
金額は文字なので、誰も直さないまま残る。お客様は書いてある金額と違う金額を払う。

  実例（2026-10-26 #1295 → 2026-12-04 発覚）: 電動トーマス nowo0017 の値上げで、
  単品とA〜Lのセット13SKUの価格は上げたが、選択肢名「A：アニー(+3190円)」などの
  差額は値上げ前のまま。実際は +4,015円（Lは表記 +26,780円・実際 +37,510円）で、
  5週間そのまま売っていた。

うち独自の書き方に合わせたものではなく、商品ページの一般論として次を見る。

【見ること（どれもAIを使わない。トークンも費用もかからない）】
1. 選択肢の差額  「(+3190円)」「(+398)」のような書き方を、同じページの「+0円」のSKUとの
                  実際の差額と比べる（販売価格・当店通常価格のどちらかと合えばよい）
2. 旧価格の記載  変える前の価格が、ページのどこかの文字に残っていないか
                  （商品名・キャッチコピー・PC/スマホ/PC販売説明文・選択肢・項目選択肢）
3. 金額の記載    商品名・キャッチコピー・選択肢・項目選択肢にある 1,000円以上の金額のうち、
                  今のどのSKUの価格・差額とも合わないもの（要確認。送料無料の線などは合わなくて当然）

【見ないこと】
- 画像の中の文字（第1画像の「○○円」など）。読むにはAIが要り、枚数に比例してトークンを使う。
  image_estimate() で枚数と目安を出すので、読むかどうかは人が決める
- 特集ページ・GOLDのページなど、商品ページの外に書いた金額

判定できなかったもの（「+0円」のSKUが無い選択肢など）は、合っていることにしないで
「判定できず」として返す（0件と取得できなかったを分ける原則）。
"""
from __future__ import annotations

import re
import unicodedata

DIFF = "選択肢の差額"
OLD = "旧価格の記載"
AMOUNT = "金額の記載（要確認）"
UNKNOWN = "判定できず"

# 画像1枚を読むのに使うトークンの目安（楽天の商品画像は700px前後の正方形が多い）。予測値
TOKENS_PER_IMAGE = 1000

# 「(+3190円)」「（＋398）」。円は無いこともある（hb0003 は「(+398)」）
_PLUS = re.compile(r"[(（]\s*[+＋]\s*([\d,]+)\s*円?\s*[)）]")
# 「17,980円」「17980 円」「¥17,980」「￥17980」
_YEN = re.compile(r"(?<![\d,.])(\d{1,3}(?:,\d{3})+|\d+)\s*円|[¥￥]\s*(\d{1,3}(?:,\d{3})+|\d+)(?![\d,])")
_TAG = re.compile(r"<[^>]+>")


def _norm(text) -> str:
    """全角数字・全角記号をそろえ、HTMLタグを落とす。"""
    return _TAG.sub(" ", unicodedata.normalize("NFKC", str(text or "")))


def _num(s) -> int:
    return int(str(s).replace(",", ""))


def plus_amount(label):
    """選択肢の表示から「(+N円)」の合計を返す。書いていなければ None。"""
    hits = _PLUS.findall(_norm(label))
    return sum(_num(h) for h in hits) if hits else None


# 値引き額（「最大9552円OFF」「500円引き」「1,000円割引」）は価格ではない。
# 2026-12-09: 類似商品の枠に出た商品名「SS限定！最大9552円OFF」を matu7003 の価格と読み、誤検知が3件出た
_DISCOUNT_AFTER = re.compile(r"\s*(?:OFF|オフ|引|割引|値引|クーポン)", re.I)
_DISCOUNT_BEFORE = re.compile(r"(?:最大|最高)\s*$")


def _yen_hits(text):
    """値引き額を除いた金額の一致を順に返す。"""
    for m in _YEN.finditer(text):
        if _DISCOUNT_AFTER.match(text, m.end()) or _DISCOUNT_BEFORE.search(text[max(0, m.start() - 4):m.start()]):
            continue
        yield m


def amounts(text):
    """文中の金額（円・¥つき）を全部返す。値引き額は除く。"""
    return [_num(m.group(1) or m.group(2)) for m in _yen_hits(_norm(text))]


def _int(v):
    try:
        return int(float(str(v).replace(",", "")))
    except (TypeError, ValueError):
        return None


def _prices(variant):
    """そのSKUの価格の候補（販売価格と、あれば当店通常価格）。"""
    out = []
    p = _int((variant or {}).get("standardPrice"))
    if p:
        out.append(p)
    ref = (variant or {}).get("referencePrice") or {}
    if ref.get("displayType") == "REFERENCE_PRICE" and str(ref.get("type")) == "1":
        r = _int(ref.get("value"))
        if r and r not in out:
            out.append(r)
    return out


def _regular(variant):
    """当店通常価格があればそれ、無ければ販売価格。"""
    p = _prices(variant)
    return p[-1] if p else None


def _diffs(variant, base):
    """2つのSKUの差額。販売価格どうし（セール中の差）と、通常価格どうし（セール前の差）の2通り。"""
    out = []
    for a, b in ((_int(variant.get("standardPrice")), _int(base.get("standardPrice"))),
                 (_regular(variant), _regular(base))):
        if a and b and (a - b) not in out:
            out.append(a - b)
    return out


def _sku_label(variant):
    values = (variant or {}).get("selectorValues") or {}
    return "／".join(str(v) for v in values.values() if v) if isinstance(values, dict) else ""


def texts(item):
    """ページの文字の置き場所ごとに (場所, 文字) を返す。"""
    out = [("商品名", item.get("title")), ("キャッチコピー", item.get("tagline"))]
    pd = item.get("productDescription") or {}
    out += [("PC用商品説明文", pd.get("pc")), ("スマホ用商品説明文", pd.get("sp")),
            ("PC用販売説明文", item.get("salesDescription"))]
    for sel in item.get("variantSelectors") or []:
        for v in sel.get("values") or []:
            out.append((f"選択肢「{sel.get('displayName') or ''}」", v.get("displayValue")))
    for opt in item.get("customizationOptions") or []:
        out.append(("項目選択肢の見出し", opt.get("displayName")))
        for s in opt.get("selections") or []:
            out.append((f"項目選択肢「{_norm(opt.get('displayName'))[:20]}」", s.get("displayValue")))
    return [(where, t) for where, t in out if t]


SHORT_PLACES = ("商品名", "キャッチコピー", "選択肢", "項目選択肢")


def _selector_diffs(mn, variants):
    """選択肢の「(+N円)」と実際の差額を比べる。軸が複数あっても、ほかの軸が同じSKUどうしで比べる。"""
    findings = []
    rows = []
    for sku, v in variants.items():
        values = (v or {}).get("selectorValues") or {}
        if not isinstance(values, dict):
            continue
        rows.append((str(sku), v, values))
    axes = sorted({k for _, _, vals in rows for k in vals})
    for axis in axes:
        if not any(plus_amount(vals.get(axis)) is not None for _, _, vals in rows):
            continue
        groups = {}
        for sku, v, vals in rows:
            other = tuple((k, vals.get(k)) for k in axes if k != axis)
            groups.setdefault(other, []).append((sku, v, vals))
        for members in groups.values():
            bases = [m for m in members if plus_amount(m[2].get(axis)) == 0]
            if not bases:
                # 「なし」「単品」のように金額を書いていない選択肢を +0円 とみなす。
                # 何種類かあっても、価格が全部同じなら基準は1つに決まる（popo0008 の車両違い）
                plain = [m for m in members if plus_amount(m[2].get(axis)) is None]
                if plain and len({tuple(_diffs(m[1], plain[0][1])) for m in plain}) == 1 \
                        and all(d == 0 for d in _diffs(plain[-1][1], plain[0][1])):
                    bases = plain
            for sku, v, vals in members:
                label = str(vals.get(axis) or "")
                want = plus_amount(label)
                if want is None or want == 0 or v.get("hidden"):
                    continue
                if not bases:
                    findings.append({"商品管理番号": mn, "種類": UNKNOWN, "場所": f"選択肢（SKU {sku}）",
                                     "書いてある文": label, "書いてある金額": want, "実際": None,
                                     "メモ": "比べる元の「+0円」のSKUが同じ並びに無い"})
                    continue
                base_v = bases[0][1]
                actual = _diffs(v, base_v)
                if want in actual:
                    continue
                findings.append({"商品管理番号": mn, "種類": DIFF, "場所": f"選択肢（SKU {sku}）",
                                 "書いてある文": label, "書いてある金額": want,
                                 "実際": actual[0] if actual else None,
                                 "メモ": f"「{_sku_label(base_v)}」との差"})
    return findings


# 説明文の「類似商品」「よく一緒に買われている商品」の枠（EC-UPなど）は、リンク先の商品の価格を書いている。
# 「リンク → 次のリンクまでに出てくる最初の金額」を、その商品の価格として扱う
_LINK = re.compile(r"item\.rakuten\.co\.jp/[^/\"'\s]+/([\w\-]+)")


def linked_prices(html):
    """説明文から [(リンク先の商品管理番号, 書いてある金額, 位置(始め,終わり))] を返す。"""
    text = unicodedata.normalize("NFKC", str(html or ""))
    links = list(_LINK.finditer(text))
    out = []
    for i, m in enumerate(links):
        end = links[i + 1].start() if i + 1 < len(links) else min(len(text), m.end() + 600)
        if links[i + 1:] and links[i + 1].group(1) == m.group(1):
            continue      # 画像と文字で同じ商品へ2回リンクしているときは、あとのほうで拾う
        seg = _TAG.sub(" ", text[m.end():end])
        hit = next(_yen_hits(seg), None)
        if hit:
            out.append((m.group(1).lower(), _num(hit.group(1) or hit.group(2)), (m.start(), end)))
    return out


LINKED = "他の商品の価格の記載"
DESC_PLACES = ("PC用商品説明文", "スマホ用商品説明文", "PC用販売説明文")


def check_item(item, old_prices=(), prices_of=None):
    """
    商品1件（RMS Item API 2.0 の item）を見て、食い違いを返す。

    old_prices: 今回の変更の前の価格（1,000円以上だけ使う）。分からなければ空でよい
    prices_of:  {商品管理番号小文字: {今の価格}}。渡すと、説明文で他の商品へリンクして書いた価格も
                その商品の今の価格と比べる（類似商品の枠など）。渡さなければその部分は見ない
    返り値: [{商品管理番号, 種類, 場所, 書いてある文, 書いてある金額, 実際, メモ}]
    """
    mn = str(item.get("manageNumber") or "")
    variants = item.get("variants") or {}
    if not isinstance(variants, dict):
        variants = {}
    findings = _selector_diffs(mn, variants)

    live = [v for v in variants.values() if isinstance(v, dict) and not v.get("hidden")]
    now = {p for v in live for p in _prices(v)}
    item_price = _int(item.get("standardPrice"))
    if item_price:
        now.add(item_price)
    diffs = {abs(a - b) for a in now for b in now}
    old = {int(p) for p in old_prices if p and int(p) >= 1000} - now

    for where, text in texts(item):
        if where in DESC_PLACES:
            # 他の商品へのリンクに付いた金額は、この商品の旧価格・金額の確認から外し、リンク先と比べる
            norm = unicodedata.normalize("NFKC", str(text))
            pieces, last = [], 0
            for other, amt, (s, e) in linked_prices(norm):
                pieces.append(norm[last:s])
                last = e
                if prices_of is None or other == mn.lower() or other not in prices_of:
                    continue
                if amt not in prices_of[other]:
                    findings.append({"商品管理番号": mn, "種類": LINKED, "場所": where,
                                     "書いてある文": f"{other} へのリンク", "書いてある金額": amt,
                                     "実際": min(prices_of[other]) if prices_of[other] else None,
                                     "メモ": "リンク先の商品の今の価格と違う"})
            pieces.append(norm[last:])
            text = "".join(pieces)
        found = amounts(text)
        plain = _norm(text)
        for amt in dict.fromkeys(found):
            if amt in old:
                findings.append({"商品管理番号": mn, "種類": OLD, "場所": where,
                                 "書いてある文": _around(plain, amt), "書いてある金額": amt,
                                 "実際": None, "メモ": "変える前の価格が残っている"})
            elif (where.startswith(SHORT_PLACES) and amt >= 1000 and amt not in now
                  and amt not in diffs and plus_amount(text) is None):
                findings.append({"商品管理番号": mn, "種類": AMOUNT, "場所": where,
                                 "書いてある文": _around(plain, amt), "書いてある金額": amt,
                                 "実際": None, "メモ": "今のどのSKUの価格・差額とも合わない"})
    return findings


def price_map(items):
    """商品の一覧から {商品管理番号小文字: {今の価格（販売価格・通常価格。非表示SKUは除く）}} を作る。"""
    out = {}
    for it in items:
        vs = [v for v in (it.get("variants") or {}).values() if isinstance(v, dict) and not v.get("hidden")]
        ps = {p for v in vs for p in _prices(v)}
        if ps:
            out[str(it.get("manageNumber") or "").lower()] = ps
    return out


def _around(text, amount, width=30):
    """金額のまわりだけを切り出す（説明文は長いので）。"""
    for form in (f"{amount:,}", str(amount)):
        i = text.find(form)
        if i >= 0:
            s = max(i - width, 0)
            return ("…" if s else "") + text[s:i + len(form) + width].strip() + "…"
    return text[:width * 2]


def image_estimate(item):
    """画像の中の金額まで見るときの、画像の枚数とトークンの目安（予測値）。"""
    n = len(item.get("images") or [])
    n += sum(len((v or {}).get("images") or []) for v in (item.get("variants") or {}).values()
             if isinstance(v, dict))
    return {"画像の枚数": n, "トークンの目安": n * TOKENS_PER_IMAGE}
