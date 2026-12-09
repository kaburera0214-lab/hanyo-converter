# -*- coding: utf-8 -*-
from lib.pricing import page_text_check as ptc


def _v(label, price, ref=None, hidden=False, axis="オプション"):
    v = {"selectorValues": {axis: label}, "standardPrice": str(price), "hidden": hidden}
    if ref:
        v["referencePrice"] = {"displayType": "REFERENCE_PRICE", "type": 1, "value": str(ref)}
    return v


def _item(variants, **kw):
    return {"manageNumber": "t001", "title": "テスト商品", "variants": variants, **kw}


def test_plus_label_matches_actual_difference_is_ok():
    item = _item({"1": _v("単品(+0円)", 26180), "2": _v("A：アニー(+4015円)", 30195)})
    assert ptc.check_item(item) == []


def test_plus_label_left_from_before_price_raise_is_reported():
    """nowo0017 の実例。単品とセットの価格は上げたが、選択肢名の差額が値上げ前のまま。"""
    item = _item({"1": _v("単品(+0円)", 26180), "2": _v("A：アニー(+3190円)", 30195),
                  "3": _v("L：大満足セット(+26780円)", 63690)})
    got = {f["書いてある金額"]: f["実際"] for f in ptc.check_item(item) if f["種類"] == ptc.DIFF}
    assert got == {3190: 4015, 26780: 37510}


def test_label_ok_against_regular_price_during_sale():
    """セール中は販売価格の差が変わるが、通常価格どうしの差と合っていればよい（hb0003）。"""
    item = _item({"1": _v("なし(+0円)", 13230, ref=14800), "2": _v("100個(+2900円)", 15930, ref=17700)})
    assert ptc.check_item(item) == []


def test_unlabeled_choice_is_used_as_base():
    """「(+0円)」と書いていない選択肢でも、価格が同じなら基準にする（popo0008）。"""
    item = _item({"1": _v("ぬりペタ", 8477), "2": _v("こまち", 8477),
                  "3": _v("はやぶさ＆こまち(+2178円)", 10875)})
    [f] = ptc.check_item(item)
    assert (f["種類"], f["書いてある金額"], f["実際"]) == (ptc.DIFF, 2178, 2398)


def test_no_base_is_reported_as_unknown_not_ok():
    """比べる元が決まらないものを合っていることにしない。"""
    item = _item({"1": _v("赤", 1000), "2": _v("青", 1200), "3": _v("セット(+500円)", 1500)})
    [f] = ptc.check_item(item)
    assert f["種類"] == ptc.UNKNOWN


def test_multi_axis_compares_within_same_color():
    item = {"manageNumber": "t", "variants": {
        "1": {"selectorValues": {"色": "赤", "ボール": "なし(+0円)"}, "standardPrice": "1000"},
        "2": {"selectorValues": {"色": "赤", "ボール": "あり(+500円)"}, "standardPrice": "1500"},
        "3": {"selectorValues": {"色": "黒", "ボール": "なし(+0円)"}, "standardPrice": "2000"},
        "4": {"selectorValues": {"色": "黒", "ボール": "あり(+500円)"}, "standardPrice": "2600"}}}
    [f] = ptc.check_item(item)
    assert (f["場所"], f["実際"]) == ("選択肢（SKU 4）", 600)


def test_hidden_sku_is_not_reported():
    item = _item({"1": _v("単品(+0円)", 1000), "2": _v("A(+100円)", 9999, hidden=True)})
    assert ptc.check_item(item) == []


def test_old_price_left_in_description_is_reported():
    item = _item({"1": _v("単品(+0円)", 26180)},
                 productDescription={"pc": "<p>今なら<b>17,980円</b>でお届け</p>", "sp": ""})
    [f] = ptc.check_item(item, old_prices=[17980])
    assert (f["種類"], f["場所"]) == (ptc.OLD, "PC用商品説明文")


def test_fullwidth_and_yen_mark_are_read():
    assert ptc.amounts("１７，９８０円 と ¥3,980") == [17980, 3980]
    assert ptc.plus_amount("追加（＋3980）") == 3980


def test_amount_in_title_not_matching_any_price_needs_check():
    """kuri0002-4 の実例。商品名に「1000円ポッキリ」、価格は1,200円。"""
    item = {"manageNumber": "k", "title": "ふきん 1000円 ポッキリ", "standardPrice": "1200",
            "variants": {"k": {"standardPrice": "1200"}}}
    [f] = ptc.check_item(item)
    assert (f["種類"], f["書いてある金額"]) == (ptc.AMOUNT, 1000)


def test_amount_equal_to_current_price_is_ok():
    item = {"manageNumber": "k", "title": "ふきん 1,200円", "variants": {"k": {"standardPrice": "1200"}}}
    assert ptc.check_item(item) == []


def test_image_estimate_counts_item_and_sku_images():
    item = {"images": [{}, {}], "variants": {"a": {"images": [{}]}}}
    assert ptc.image_estimate(item) == {"画像の枚数": 3, "トークンの目安": 3 * ptc.TOKENS_PER_IMAGE}


_SIMILAR = ('<div class="ecup_ssim"><div><a href="https://item.rakuten.co.jp/shop/kuri0004">'
            '<img src="https://image.rakuten.co.jp/shop/cabinet/k.jpg"></a>BOSベビー用<span>1,200円</span></div>'
            '<div><a href="https://item.rakuten.co.jp/shop/kuri0006"><img src="x.jpg"></a>BOS<span>1,200円</span></div></div>')


def test_price_of_other_item_in_similar_block_is_not_old_price_of_this_item():
    """kuri0002-4 を 1,200→1,000円にしたとき、類似商品の枠の「kuri0004 1,200円」を旧価格と取り違えない。"""
    item = {"manageNumber": "kuri0002-4", "variants": {"k": {"standardPrice": "1000"}},
            "productDescription": {"pc": _SIMILAR}}
    assert ptc.check_item(item, old_prices=[1200]) == []


def test_price_of_linked_item_is_compared_with_its_current_price():
    item = {"manageNumber": "kuri0002-4", "variants": {"k": {"standardPrice": "1000"}},
            "productDescription": {"pc": _SIMILAR}}
    got = ptc.check_item(item, prices_of={"kuri0004": {1000}, "kuri0006": {1200}})
    assert [(f["種類"], f["書いてある文"], f["書いてある金額"], f["実際"]) for f in got] == [
        (ptc.LINKED, "kuri0004 へのリンク", 1200, 1000)]


def test_price_map_skips_hidden_skus():
    items = [{"manageNumber": "A1", "variants": {"1": {"standardPrice": "100"},
                                                  "2": {"standardPrice": "50", "hidden": True}}}]
    assert ptc.price_map(items) == {"a1": {100}}


def test_値引き額は価格として読まない():
    from lib.pricing import page_text_check as ptc
    html = ('<a href="https://item.rakuten.co.jp/babygoodsfactory/matu7003/">'
            '<img src="x.jpg"></a> SS限定！最大9552円OFF★ 数量限定！レ… 23,244円～')
    assert ptc.linked_prices(html)[0][:2] == ("matu7003", 23244)
    assert ptc.amounts("最大9552円OFF 500円引き 1,000円割引 本体 12,800円") == [12800]
