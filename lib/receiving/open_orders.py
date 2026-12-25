# -*- coding: utf-8 -*-
"""
もらっている注文（出荷前の受注伝票）の発送方法を、変更後の配送サイズにそろえる。

受発注の商品は、注文を受けたとき（受注自動処理onAWS が発送方法を決めるとき）に箱の大きさが分かっておらず、
入荷してから項目1が変わる。商品マスタだけ直しても、先にもらっていた注文は古い便のまま出ていた。

基準（2026-12-25 ユーザー決定）：**変更後のサイズで今注文が入ったら付く発送方法**にそろえる。
決まりの正本は decide()。平日の出荷 1,300件（2026-10〜12月）と照合して作った：
- 全部メール便サイズ → ネコポス（yuup系が1個だけなら ゆうパケット）
- 宅配サイズが1つでも入る → いちばん大きいサイズで決める
  沖縄あてはゆうパック、100以下はヤマト、120・140・160 は届け先の地域ごとに送料マスタ（NOTIQ Entry）で安いほう、同額なら佐川
送料マスタの運賃が変わったら SAGAWA_REGIONS を見直す（運賃そのものは公開リポジトリなので書かない）。

止めずに、いちばん確率の高い便に決める（2026-12-25 ユーザー決定。違っていれば「便種・個口の変更」で現場が直せる）：
今の便が旧サイズの決まりと違っても直す／便を変えるときは1個口にする／サイズが空欄の商品は60と同じ／
都道府県が住所から読めなければ郵便番号で決める
直さず画面に伝票番号を出すのは、どうしても決められないものだけ：新しい会社に無い時間帯（ヤマトの12〜14時）、
180サイズ以上（直送なので入荷登録は通らない）、住所からも郵便番号からも都道府県が分からない120サイズ以上
別の倉庫（楽天RSL・野口）から出る注文は、パピーから出さないので対象外
call(endpoint, params) は NE API を1回呼ぶ関数（画面なら lib.ne_api.client.call、バッチなら budget.call）。
"""
import datetime
import re
from pathlib import Path
from xml.sax.saxutils import escape

ROW_EP = "api_v1_receiveorder_row/search"
GOODS_EP = "api_v1_master_goods/search"
UPDATE_EP = "api_v1_receiveorder_base/update"

YAMATO, NEKOPOS, SAGAWA, YUPACK, YUPACKET = "20", "28", "17", "30", "35"
NAMES = {YAMATO: "ヤマト宅急便", NEKOPOS: "ネコポス", SAGAWA: "佐川宅配便",
         YUPACK: "ゆうパック", YUPACKET: "ゆうパケット"}
# 送り状の種類（NEは発送方法を変えても直さない。0=発払い・A=ネコポス。ほかは空）
INVOICE_OF = {YAMATO: "0", NEKOPOS: "A", SAGAWA: "", YUPACK: "", YUPACKET: ""}
# 会社ごとの時間帯コード（NE。会社ごとに違う）。10/1〜12/25 の出荷 2,767件に出た時間のうち、無いのはヤマト12〜14時の1件だけ＝人に回す
TIME_CODE = {
    YAMATO: {"午前": "0812", "14-16": "1416", "16-18": "1618", "18-20": "1820", "19-21": "1921", "18-21": "1820"},
    SAGAWA: {"午前": "01", "14-16": "14", "16-18": "16", "18-20": "18", "19-21": "19", "18-21": "04"},
    YUPACK: {"午前": "60", "14-16": "63", "16-18": "64", "18-20": "65", "19-21": "57", "18-21": "65"},
}
# コード → 時間（18〜21時を持つのは佐川だけなので、ほかの会社では先に書いた18〜20時に戻す）
_HOUR_OF = {co: {v: k for k, v in reversed(list(d.items()))} for co, d in TIME_CODE.items()}
SEALS = ["receive_order_seal{}_id".format(i) for i in range(1, 5)]
SEAL_HOUR = {"020": "午前", "023": "14-16", "024": "16-18", "025": "18-20", "026": "19-21", "021": "18-21"}

_AREA = {
    "北海道": "北海道",
    "北東北": "青森県 岩手県 秋田県",
    "南東北": "宮城県 山形県 福島県",
    "関東": "茨城県 栃木県 群馬県 埼玉県 千葉県 東京都 神奈川県 山梨県",
    "信越": "新潟県 長野県",
    "北陸": "富山県 石川県 福井県",
    "東海": "岐阜県 静岡県 愛知県 三重県",
    "関西": "滋賀県 京都府 大阪府 兵庫県 奈良県 和歌山県",
    "中国": "鳥取県 島根県 岡山県 広島県 山口県",
    "四国": "徳島県 香川県 愛媛県 高知県",
    "九州": "福岡県 佐賀県 長崎県 大分県 熊本県 宮崎県 鹿児島県",
}
AREA_OF = {p: a for a, ps in _AREA.items() for p in ps.split()}
_PREF_RE = re.compile(r"^\s*(" + "|".join(AREA_OF) + "|沖縄県)")

# サイズ → 佐川にする地域（ほかはヤマト）。送料マスタの運賃で、地域ごとに安いほう・同額なら佐川（2026-12-25 ユーザー確認）。
# 佐川には120サイズが無く、120でも140サイズの料金がかかる。120は「佐川の140」と「ヤマトの120」を比べて決める
SAGAWA_REGIONS = {
    120: {"関東"},
    140: {"北海道", "関東", "北陸", "中国", "四国", "九州"},
    160: {"北海道", "北東北", "南東北", "関東", "北陸", "関西", "中国", "四国", "九州"},
}
MAIL_RE = re.compile(r"^(nekop|yuup[123])$")
KNOWN_SIZES = {60, 80, 100, 120, 140, 160}

ROW_FIELDS = ["receive_order_row_receive_order_id", "receive_order_row_no", "receive_order_row_goods_id",
              "receive_order_row_goods_name", "receive_order_row_quantity", "receive_order_row_cancel_flag",
              "receive_order_order_status_id", "receive_order_cancel_type_id", "receive_order_last_modified_date",
              "receive_order_delivery_id", "receive_order_delivery_cut_form_note", "receive_order_gruoping_tag",
              "receive_order_worker_text", "receive_order_consignee_address1",
              "receive_order_consignee_zip_code",
              "receive_order_hope_delivery_time_slot_id", "receive_order_delivery_method_id",
              "receive_order_seal1_id", "receive_order_seal2_id", "receive_order_seal3_id", "receive_order_seal4_id"]
OPEN_STATUS = "1,2,20"          # 送り状を出す前だけ。受発注は入荷の前に送り状を出さない（2026-12-25 ユーザー確認）


def _co(delivery_id):
    """時間帯コードの持ち主。ネコポスの伝票に入っている時間はヤマトのコード。"""
    return YAMATO if delivery_id == NEKOPOS else delivery_id


def _s(v):
    return str(v if v is not None else "").strip()


def size_class(size):
    """便の決まり方が同じサイズをまとめる。旧と新で同じなら、もらっている注文の便は変わらない。"""
    s = _s(size).lower()
    if s.startswith("yuup"):
        return "yuup"
    if MAIL_RE.match(s):
        return s
    if s in ("", "60", "80", "100"):       # 空欄はAWSが宅急便にしている（2026-12 の出荷で確認）
        return "〜100"
    return s


def needs_check(old, new):
    return size_class(old) != size_class(new)


# 郵便番号 → 都道府県（日本郵便のデータ。並んだ番号が同じ都道府県の区間。「?」は2つにまたがる番号）
_ZIP = [tuple(x.split("\t")) for x in Path(__file__).with_name("zip_pref.tsv").read_text(encoding="utf-8").splitlines()
        if x and not x.startswith("#")]


def pref_of(address, zipcode=""):
    m = _PREF_RE.match(_s(address))
    if m:
        return m.group(1)
    z = re.sub(r"\D", "", _s(zipcode))
    hit = [p for a, b, p in _ZIP if a <= z <= b] if len(z) == 7 else []
    return hit[0] if hit and hit[0] != "?" else ""


def decide(items, pref):
    """今注文が入ったら付く発送方法。items: [(項目1, 個数)]。返り値 (発送方法ID, 決められない理由)。"""
    if not items:
        return "", "商品がありません"
    sizes = [_s(s).lower() or "60" for s, _ in items]      # 空欄はAWSも宅急便にしている
    if all(MAIL_RE.match(s) for s in sizes):
        single = len(items) == 1 and int(items[0][1]) == 1
        return (YUPACKET if single and sizes[0].startswith("yuup") else NEKOPOS), ""
    boxes = []
    for s in sizes:
        if MAIL_RE.match(s):
            continue
        if not s.isdigit() or int(s) not in KNOWN_SIZES:
            return "", "サイズが「{}」の商品がある".format(s)
        boxes.append(int(s))
    if pref == "沖縄県":
        return YUPACK, ""        # 沖縄あての宅配便はゆうパック（2026-12-25 ユーザー確認）
    big = max(boxes)
    if big <= 100:
        return YAMATO, ""
    area = AREA_OF.get(pref)
    if not area:
        return "", "届け先の都道府県が読めない"
    return (SAGAWA if area in SAGAWA_REGIONS[big] else YAMATO), ""


def _other_warehouse(o):
    tag = _s(o.get("receive_order_gruoping_tag"))
    return "RSL" in tag or "野口出荷" in tag


def linked_fields(o, to):
    """発送方法と一緒に直す項目。NEは発送方法を変えても、時間帯などのコードを新しい会社に合わせてくれない。

    時間帯は新しい会社の同じ時間に読み替える（2026-12-25 ユーザー確認）。ヤマトとゆうパックに無い
    佐川の18〜21時は18〜20時にする。メール便は時間を指定できないので、値はそのまま（2026-12-16 ユーザー決定）。
    佐川のシール（配達指定日・時間帯指定）は佐川だけのものなので、時間を読み取ってから消す。
    """
    f = {"receive_order_delivery_id": to, "receive_order_invoice_id": INVOICE_OF[to]}
    seals = [_s(o.get(k)) for k in SEALS]
    f.update({k: "" for k, v in zip(SEALS, seals) if v})
    if _s(o.get("receive_order_delivery_cut_form_note")):
        f["receive_order_delivery_cut_form_note"] = ""       # 個口数。残すと送り状が枚数分出る
    if _s(o.get("receive_order_delivery_method_id")):
        f["receive_order_delivery_method_id"] = ""
    if to in (NEKOPOS, YUPACKET):
        return f
    frm = _s(o.get("receive_order_delivery_id"))
    code = _s(o.get("receive_order_hope_delivery_time_slot_id"))
    hour = _HOUR_OF.get(_co(frm), {}).get(code) or next((SEAL_HOUR[s] for s in seals if s in SEAL_HOUR), "")
    if _co(frm) != _co(to) and (code or hour):
        f["receive_order_hope_delivery_time_slot_id"] = TIME_CODE[to].get(hour, "")
    return f


def plan_orders(rows, sizes, changes):
    """出荷前の明細から、直す伝票と、人が見る伝票を決める（純関数・テスト対象）。

    rows: ROW_FIELDS の行（伝票の全明細）／ sizes: {商品コード小文字: 今の項目1} ／
    changes: {商品コード小文字: (旧項目1, 新項目1)}
    返り値 [{order_id, action: fix|manual|same, from, to, reason, row}]
    """
    by = {}
    for r in rows:
        if _s(r.get("receive_order_row_cancel_flag")) not in ("", "0"):
            continue
        if _s(r.get("receive_order_cancel_type_id")) not in ("", "0"):
            continue
        by.setdefault(_s(r["receive_order_row_receive_order_id"]), []).append(r)
    out = []
    for oid in sorted(by):
        lines = [r for r in by[oid] if not _s(r.get("receive_order_row_goods_name")).startswith("ラッピング")]
        codes = [_s(r["receive_order_row_goods_id"]).lower() for r in lines]
        if not any(c in changes for c in codes):
            continue
        if _other_warehouse(lines[0]):
            continue
        o, qty = lines[0], [int(float(r.get("receive_order_row_quantity") or 0)) for r in lines]
        pref = pref_of(o.get("receive_order_consignee_address1"), o.get("receive_order_consignee_zip_code"))
        new = [(changes[c][1] if c in changes else sizes.get(c, ""), q) for c, q in zip(codes, qty)]
        frm = _s(o.get("receive_order_delivery_id"))
        to, why = decide(new, pref)
        rec = {"order_id": oid, "from": frm, "to": to, "reason": why, "row": o, "action": "manual"}
        out.append(rec)
        if to and frm == to:
            rec["action"] = "same"
            continue
        if not to:
            continue
        if linked_fields(o, to).get("receive_order_hope_delivery_time_slot_id") == "":
            rec["reason"] = "新しい会社に無い時間帯の指定がある"       # お客様の指定を黙って消さない
            continue
        rec["action"] = "fix"
    return out


def update_xml(rec, note):
    """発送方法と、それに連動する項目・作業用欄だけを書く。作業用欄は先頭に足す（前のメモを消さない）。"""
    old = _s(rec["row"].get("receive_order_worker_text"))
    f = linked_fields(rec["row"], rec["to"])
    f["receive_order_worker_text"] = note + ("\n" + old if old else "")
    return ('<?xml version="1.0" encoding="utf-8"?><root><receiveorder_base>'
            + "".join("<{0}>{1}</{0}>".format(k, escape(v)) for k, v in f.items())
            + "</receiveorder_base></root>")


def _search(call, endpoint, fields, filters, page=10000):
    out, offset = [], 0
    while True:
        params = {"fields": ",".join(fields), "limit": str(page), "offset": str(offset)}
        params.update(filters)
        data = call(endpoint, params).get("data") or []
        out.extend(data)
        if len(data) < page:
            return out
        offset += page


def find(call, changes):
    """changes: [{code, old, new}] → plan_orders の結果。便が変わらないサイズ変更ならNEを呼ばない。"""
    ch = {_s(c["code"]).lower(): (_s(c.get("old")), _s(c["new"])) for c in changes
          if needs_check(c.get("old"), c["new"])}
    if not ch:
        return []
    names = [_s(c["code"]) for c in changes if _s(c["code"]).lower() in ch]
    hit = _search(call, ROW_EP, ["receive_order_row_receive_order_id"],
                  {"receive_order_row_goods_id-in": ",".join(names), "receive_order_row_cancel_flag-eq": "0",
                   "receive_order_cancel_type_id-eq": "0", "receive_order_order_status_id-in": OPEN_STATUS})
    ids = sorted({_s(r["receive_order_row_receive_order_id"]) for r in hit})
    if not ids:
        return []
    rows = []
    for i in range(0, len(ids), 200):
        rows += _search(call, ROW_EP, ROW_FIELDS, {"receive_order_row_receive_order_id-in": ",".join(ids[i:i + 200])})
    others = sorted({_s(r["receive_order_row_goods_id"]) for r in rows
                     if _s(r["receive_order_row_goods_id"]).lower() not in ch})
    sizes = {}
    for i in range(0, len(others), 200):
        for g in _search(call, GOODS_EP, ["goods_id", "goods_1_item"], {"goods_id-in": ",".join(others[i:i + 200])}):
            sizes[_s(g["goods_id"]).lower()] = _s(g.get("goods_1_item"))
    return plan_orders(rows, sizes, ch)


def apply_one(call, rec, today=None):
    """1伝票を直す。読んだあとにNEで更新されていれば、NEが断る（上書きしない）。"""
    day = today or (datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(hours=9)).date()
    note = "【入荷登録 {:%m/%d}】配送サイズの変更で {}→{}".format(day, NAMES[rec["from"]], NAMES[rec["to"]])
    call(UPDATE_EP, {"receive_order_id": rec["order_id"],
                     "receive_order_last_modified_date": rec["row"]["receive_order_last_modified_date"],
                     "data": update_xml(rec, note)})


def public(rec):
    """画面・記録に出してよい分だけ（届け先・メモは出さない）。"""
    return {"order_id": rec["order_id"], "action": rec["action"], "from": NAMES.get(rec["from"], rec["from"]),
            "to": NAMES.get(rec["to"], ""), "reason": rec["reason"]}
