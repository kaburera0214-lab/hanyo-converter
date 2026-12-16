# -*- coding: utf-8 -*-
"""
NE商品マスタの更新（api_v1_master_goods/upload）と参照（search）。

アップロードCSVの列名は**英語フィールド名**（NE画面DLの日本語ヘッダとは別物）:
  syohin_code=商品コード / location=ロケーション / org1=項目1 / baika_tnk=売価 / genka_tnk=原価
部分更新OK: syohin_code＋更新したい列だけのCSVでよい。
空値の挙動は未定義のため「空値を送らない」（全行同一キー・値必須をここで強制する）。

uploadは非同期でque_idが返る → api_v1_system_que/search で完了(-1=失敗/2=完了)を確認する。
"""
import csv
import io
import math
import time

from . import client

# goods_id-in にまとめて渡す件数。NEのsearchは limit=10000 まで実績がある
# （master_sync.fetch_master が10万件を10数回で取得）が、リクエストが長くなり過ぎない
# ようこの単位で分割する。
SEARCH_CHUNK = 500


def build_csv(rows):
    """rows: [{フィールド名: 値}] → NEアップロード用CSV文字列。
    全行が同一のキー集合であること・空値が無いことを検証する（空値を送らない設計）。"""
    if not rows:
        raise ValueError("アップロードする行がありません")
    fields = list(rows[0].keys())
    if "syohin_code" not in fields:
        raise ValueError("syohin_code（商品コード）が必要です")
    for r in rows:
        if list(r.keys()) != fields:
            raise ValueError(f"行ごとに列が違います: {list(r.keys())} != {fields}")
        for k, v in r.items():
            if str(v).strip() == "":
                raise ValueError(f"空値は送れません（{r.get('syohin_code')} の {k}）")
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=fields, lineterminator="\r\n")
    w.writeheader()
    w.writerows({k: str(v) for k, v in r.items()} for r in rows)
    return buf.getvalue()


def upload_goods(rows):
    """商品マスタの部分更新CSVをアップロードし、que_id を返す（反映は非同期）。"""
    data = build_csv(rows)
    result = client.call("api_v1_master_goods/upload",
                         {"data_type": "csv", "data": data, "wait_flag": "1"})
    que_id = str(result.get("que_id", "")).strip()
    if not que_id:
        raise client.NEError(f"que_id が取得できませんでした: {result}")
    return que_id


def que_status(que_id):
    """アップロードキューの状態を返す: (status_id:int|None, message:str)。"""
    result = client.call("api_v1_system_que/search",
                         {"que_id-eq": str(que_id),
                          "fields": "que_id,que_status_id,que_message"})
    data = result.get("data") or []
    if not data:
        return None, f"キュー {que_id} が見つかりません"
    row = data[0]
    try:
        status = int(row.get("que_status_id"))
    except (TypeError, ValueError):
        status = None
    return status, str(row.get("que_message") or "")


def wait_policy(n_rows):
    """行数に応じたキュー待ちの (timeout, interval)。

    大量アップロードはNE側の処理に時間がかかるので待ち時間を延ばす（短いと成功して
    いるのにタイムアウトで失敗表示になる）。同時に、ポーリングもAPI課金の対象なので
    件数が多いほど間隔を広げて呼び出し回数を抑える。
    """
    if n_rows > 200:
        return 900, 20
    if n_rows > 50:
        return 300, 10
    return 120, 5


def call_estimate(n_rows):
    """商品マスタ更新1回で使うNE API呼び出し回数の見積り（画面表示用）。
    存在確認（一括・SEARCH_CHUNK件ごと）＋ upload 1回 ＋ キュー完了待ち 数回。"""
    if not n_rows:
        return 0
    _, interval = wait_policy(n_rows)
    polls = 2 if interval <= 5 else 3          # 実測ベースのざっくり値
    return math.ceil(n_rows / SEARCH_CHUNK) + 1 + polls


FIRST_WAIT = 8   # upload 直後は NE がまだ処理していないことが多い。最初の確認の前に待つ秒数
# 2026-12-16 3→8（本人採用）：3秒だと平均1.4回聞いていた。待ちを延ばして1回で済ませ、NE API の回数を減らす


def wait_que(que_id, timeout=120, interval=5, first_wait=FIRST_WAIT):
    """キュー完了までポーリングする。返り値: (成功:bool, メッセージ:str)。
    que_status_id: 0=待機 / 1=処理中 / 2=完了 / -1=失敗（理由は que_message）
    ※ポーリングもAPI呼び出し（課金対象）のため間隔はやや広め。
    upload の直後にすぐ聞くと「処理中」で1回むだになるので、first_wait 秒待ってから聞く
    （2026-12-14。入荷登録は1回あたり 確認1＋upload1＋待ち平均1.4回 だった）。"""
    if first_wait:
        time.sleep(first_wait)
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        status, message = que_status(que_id)
        last = (status, message)
        if status == 2:
            return True, message or "完了"
        if status == -1:
            return False, message or "NE側で処理が失敗しました"
        time.sleep(interval)
    return False, (f"タイムアウト（{timeout}秒）: 状態={last}。"
                   f"NE側で処理中の可能性があります（キューID {que_id} をNE画面で確認してください）")


def search_goods(codes, fields="goods_id,goods_name"):
    """商品コードで商品マスタを検索する（接続テスト・更新後検証用）。"""
    result = client.call("api_v1_master_goods/search",
                         {"goods_id-in": ",".join(str(c) for c in codes),
                          "fields": fields, "limit": str(max(len(codes), 1))})
    return result.get("data") or []


def find_existing(codes):
    """商品コード群がNEに存在するか確認し、{入力コード小文字: NEの正確な商品コード} を返す。

    商品マスタuploadは「商品コードが既存と一致すれば更新（商品コードのみ必須）／
    一致しなければ新規登録（売価・原価等が必須）」で動く。マスタ(Drive)とNEで
    商品コードの大文字小文字や表記がずれていると新規登録扱いになりエラーになるため、
    事前にNEへ問い合わせて存在確認し、NEが実際に持つ正確なコードへ置き換える。

    NE APIは**呼び出し回数で課金**される（無料枠1000回/月）。1件ずつ引くと商品数ぶんの
    呼び出しになり、取扱数の多い取引先（1500商品など）だと1回の価格改定で無料枠を
    使い切ってしまうため、まず goods_id-in で SEARCH_CHUNK 件ずつ**一括**確認する
    （1500商品なら3回。2026-08-20 修正。旧実装は1500〜4500回）。
    一括でヒットしなかったコードだけ、従来の1件ずつ（大文字小文字ゆらぎ・部分一致）で救済する。
    """
    uniq = []
    seen = set()
    for c in codes:
        s = str(c).strip()
        if s and s.lower() not in seen:
            seen.add(s.lower())
            uniq.append(s)

    found = {}
    for i in range(0, len(uniq), SEARCH_CHUNK):
        chunk = uniq[i:i + SEARCH_CHUNK]
        try:
            rows = client.call("api_v1_master_goods/search",
                               {"goods_id-in": ",".join(chunk),
                                "fields": "goods_id",
                                "limit": str(len(chunk))}).get("data") or []
        except client.NEAuthError:
            raise
        except Exception:  # noqa: BLE001（一括が使えない環境なら下の1件ずつで拾う）
            rows = []
        for row in rows:
            gid = str(row.get("goods_id", "")).strip()
            if gid and gid.lower() in seen:
                found[gid.lower()] = gid        # 入力コード → NEの正確なコード

    # 一括で見つからなかったぶんだけ1件ずつ（表記ゆらぎの救済）。通常は0件。
    for code in uniq:
        if code.lower() not in found:
            gid = _search_one_code(code)
            if gid:
                found[code.lower()] = gid
    return found


def split_by_existence(rows, found):
    """NE更新行を「存在する／しない」に分ける（find_existing の結果を当てる・純関数）。
    rows: [{syohin_code, ...}] / found: {商品コード小文字: NEの正確な商品コード}
    存在する行は syohin_code をNEの正確なコードに置換して返す（大文字小文字ずれの吸収）。
    返り値: (存在する行list, 見つからなかった商品コードlist)"""
    ok, missing = [], []
    for r in rows:
        gid = found.get(str(r["syohin_code"]).strip().lower())
        if gid:
            ok.append({**r, "syohin_code": gid})
        else:
            missing.append(r["syohin_code"])
    return ok, missing


def _search_one_code(code):
    """1つの商品コードをNEで探し、NEが実際に持つ正確な商品コードを返す（無ければNone）。
    完全一致(-eq)で見つからないNE環境があるため、部分一致(-like)でも探し、
    大文字小文字を無視して同じコードを採用する（NE商品管理UIの前方一致と同じ考え方）。"""
    # ① 完全一致（入力どおり・大文字・小文字）
    for variant in dict.fromkeys([code, code.upper(), code.lower()]):
        try:
            rows = client.call("api_v1_master_goods/search",
                               {"goods_id-eq": variant,
                                "fields": "goods_id", "limit": "1"}).get("data") or []
        except client.NEAuthError:
            raise
        except Exception:  # noqa: BLE001
            rows = []
        if rows:
            gid = str(rows[0].get("goods_id", "")).strip()
            if gid:
                return gid
    # ② 部分一致（-like）で探し、大文字小文字を無視して完全一致する候補を採用
    try:
        rows = client.call("api_v1_master_goods/search",
                           {"goods_id-like": code,
                            "fields": "goods_id", "limit": "100"}).get("data") or []
    except client.NEAuthError:
        raise
    except Exception:  # noqa: BLE001
        rows = []
    for row in rows:
        gid = str(row.get("goods_id", "")).strip()
        if gid.lower() == code.strip().lower():
            return gid
    return None
