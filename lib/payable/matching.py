# -*- coding: utf-8 -*-
"""
ネクストエンジン発注データと請求書の突合。

NE発注データの列(可変だが代表):
  発注伝票番号, 仕入先cd, 仕入先名, 発行者, 希望納期, 特記事項, 金額, 作成日, 状態
  - 仕入先cd  : 安定キー(n001 等)
  - 仕入先名  : 【Z11/M2】株式会社野中製作所【0】 のように接頭コード・●・株式会社付き
  - 金額      : カンマ付き文字列
  - 作成日    : 発注日(YYYY/MM/DD)。締め=作成日の1日〜末日で月を判定

突合方針(確定):
  - NEは仕入先cd単位で対象月内の金額を合算
  - 請求書(会社名+当月請求額)を、マスタの「会社名/別名/NE仕入先cd」経由でNE合算額に突合
  - 会社名+金額(許容誤差設定可)。一致=突合OK、金額差/発注なし=突合エラー
"""
import re
import unicodedata


# AIが社名を読めなかったときに返す文字。社名として扱うと、別名に覚えたとたん
# 『社名の読めない請求書』が全部その取引先に結びつく（2026-12-28 に発生）。
_UNREADABLE = re.compile(
    r"[<\[(]?\s*(unknown|none|null|n/?a|不明|会社名不明|記載なし|記載無し|読取不可|判読不能)\s*[>\])]?",
    re.IGNORECASE)


def is_unreadable_name(s):
    return bool(_UNREADABLE.fullmatch(unicodedata.normalize("NFKC", str(s or "")).strip()))


def normalize_name(s):
    """会社名の表記ゆれを吸収した突合キー。NE仕入先名の接頭コードも除去。"""
    if not s or is_unreadable_name(s):
        return ""
    s = unicodedata.normalize("NFKC", str(s)).strip()
    # 先頭・末尾の【...】(倉庫コード/個口数など)を除去
    s = re.sub(r"【.*?】", "", s)
    # 装飾記号
    s = re.sub(r"[●○◆★☆▲△■□※]", "", s)
    # 法人格
    s = s.replace("株式会社", "").replace("有限会社", "").replace("合同会社", "")
    s = s.replace("(株)", "").replace("(有)", "")
    # 全角カッコ内の補足・末尾※注記
    s = re.sub(r"[（(].*?[)）]", "", s)
    s = re.sub(r"※.*$", "", s)
    # 空白・記号
    s = re.sub(r"[\s　・．\.,，]", "", s)
    return s.lower()


def name_keys(s):
    """
    会社名から突合キーの候補を複数作る（カッコ内の別称も拾うため）。

    normalize_name はカッコ内を補足とみなして捨てるため、
    NE仕入先名『株式会社 加藤製本（クルーシャル）』のように
    **カッコの中が請求元の屋号**というケースを取りこぼしていた。
    そこで
      - カッコ内を捨てた本体   : 加藤製本
      - カッコ記号だけ外した全体: 加藤製本クルーシャル
      - カッコの中身そのもの   : クルーシャル
    の3系統をキーにして、どれかが一致すれば同一取引先とみなす。
    """
    if not s:
        return set()
    t = unicodedata.normalize("NFKC", str(s)).strip()
    t = re.sub(r"【.*?】", "", t)
    keys = {normalize_name(t), normalize_name(re.sub(r"[（()）]", " ", t))}
    for inner in re.findall(r"[（(]([^（()）]*)[)）]", t):
        k = normalize_name(inner)
        # 『（A）』『（一般）』のような短い注記は誤紐付けの元になるので採用しない
        if len(k) >= 3 and not k.isdigit():
            keys.add(k)
    keys.discard("")
    return keys


def company_keys(master_row, extra=None):
    """マスタ1行（会社名＋別名）と追加表記から、突合キー集合を作る。"""
    keys = set()
    if isinstance(master_row, dict):
        keys |= name_keys(master_row.get("会社名", ""))
        for alias in re.split(r"[;,、/／]", master_row.get("別名", "") or ""):
            if alias.strip():
                keys |= name_keys(alias)
    for e in (extra or []):
        keys |= name_keys(e)
    keys.discard("")
    return keys


def find_candidates(name, master_rows, limit=6, threshold=0.4):
    """
    会社名(name)に部分一致・類似する取引先候補を返す(マスタ未登録時の補正用)。
    会社名・別名の両方を対象に、部分一致(包含)と類似度でスコアリング。
    戻り値: [会社名,...] スコア降順。
    """
    import difflib
    nks = name_keys(name)
    if not nks or not master_rows:
        return []
    scored = []
    for mst in master_rows:
        if not isinstance(mst, dict):
            continue  # 想定外の型(列名文字列等)は無視
        best = 0.0
        for ncn in company_keys(mst):
            if not ncn:
                continue
            for nn in nks:
                if nn == ncn:
                    best = 1.0
                elif nn in ncn or ncn in nn:
                    best = max(best, 0.9)
                best = max(best, difflib.SequenceMatcher(None, nn, ncn).ratio())
        if best >= threshold:
            scored.append((best, mst.get("会社名", "")))
    scored.sort(key=lambda x: x[0], reverse=True)
    seen, out = set(), []
    for _, nm in scored:
        if nm and nm not in seen:
            seen.add(nm)
            out.append(nm)
        if len(out) >= limit:
            break
    return out


def parse_amount(v):
    """ '12,600' '950円(税抜)' 等 → int。数字が無ければ0。"""
    if v is None:
        return 0
    s = unicodedata.normalize("NFKC", str(v))
    m = re.findall(r"-?\d+", s.replace(",", ""))
    return int(m[0]) if m else 0


def parse_soryo(tokki):
    """特記事項から送料金額を抽出。例『950円送料』『送料1,210』→ int。無ければ0。"""
    if not tokki:
        return 0
    s = unicodedata.normalize("NFKC", str(tokki))
    m = re.search(r"([\d,]+)\s*円?\s*送料", s) or re.search(r"送料\s*([\d,]+)", s)
    if m:
        try:
            return int(m.group(1).replace(",", ""))
        except ValueError:
            return 0
    return 0


def _ym(date_str):
    """ '2026/05/29' → (2026,5)。失敗時 None。"""
    s = unicodedata.normalize("NFKC", str(date_str))
    m = re.match(r"\s*(\d{4})\D+(\d{1,2})", s)
    if m:
        return int(m.group(1)), int(m.group(2))
    return None


def read_ne_rows(file_or_bytes):
    """NE発注CSV(cp932/utf-8どちらも許容)を辞書リストで返す。列名は正規化。"""
    import csv
    import io
    if isinstance(file_or_bytes, (bytes, bytearray)):
        raw = bytes(file_or_bytes)
    elif hasattr(file_or_bytes, "read"):
        raw = file_or_bytes.read()
        if isinstance(raw, str):
            raw = raw.encode("utf-8")
    else:
        with open(file_or_bytes, "rb") as fp:
            raw = fp.read()
    text = None
    for enc in ("cp932", "utf-8-sig", "utf-8"):
        try:
            text = raw.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    if text is None:
        text = raw.decode("cp932", errors="replace")
    reader = csv.DictReader(io.StringIO(text))
    rows = []
    for row in reader:
        rows.append({(k or "").strip(): (v or "").strip() for k, v in row.items()})
    return rows


def _col(row, *candidates):
    """列名ゆらぎ吸収。candidatesのうち最初に見つかった列の値。"""
    for c in candidates:
        if c in row:
            return row[c]
    # 部分一致
    for k in row:
        for c in candidates:
            if c in k:
                return row[k]
    return ""


def aggregate_ne(rows, year, month):
    """
    対象年月(作成日基準)でNE発注を仕入先cd単位に合算。
    戻り値: {仕入先cd: {"合算額":int, "件数":int, "仕入先名":str,
                        "正規名":str, "伝票":[番号...]}}
    仕入先cdが空の行は正規化した仕入先名をキーにする。
    """
    agg = {}
    for row in rows:
        d = _col(row, "作成日")
        ym = _ym(d)
        if not ym or ym != (year, month):
            continue
        cd = _col(row, "仕入先cd", "仕入先CD", "仕入先コード").strip()
        name = _col(row, "仕入先名", "仕入先")
        amt = parse_amount(_col(row, "金額"))
        soryo = parse_soryo(_col(row, "特記事項", "特記"))
        denpyo = _col(row, "発注伝票番号", "伝票番号")
        key = cd or ("name:" + normalize_name(name))
        a = agg.setdefault(key, {
            "仕入先cd": cd, "合算額": 0, "送料": 0, "件数": 0,
            "仕入先名": name, "正規名": normalize_name(name),
            "名候補": name_keys(name), "伝票": [],
        })
        a["合算額"] += amt
        a["送料"] += soryo
        a["件数"] += 1
        if denpyo:
            a["伝票"].append(denpyo)
        if name and not a["仕入先名"]:
            a["仕入先名"] = name
    return agg


def build_master_lookup(master_rows):
    """
    取引先マスタ(payable_master_seed.csv相当の辞書リスト)から、
    会社名突合用の索引を作る。
    戻り値: {
      "by_cd": {NE仕入先cd: master_row},
      "by_norm": {正規化会社名/別名: master_row},
    }
    """
    by_cd = {}
    by_exact = {}  # 会社名そのもの(完全一致用)
    ranked = {}  # 正規化キー -> (優先度, master_row) 小さいほど優先

    def _put(key, row, prio):
        if not key:
            return
        cur = ranked.get(key)
        if cur is None or prio < cur[0]:
            ranked[key] = (prio, row)

    for m in master_rows:
        if not isinstance(m, dict):
            continue
        name = m.get("会社名", "")
        cd = (m.get("NE仕入先cd", "") or "").strip()
        if cd:
            by_cd[cd] = m
        # 『野中製作所』と『野中製作所(コンテナ30％)』は正規化すると同じキーになる。
        # 注記なしの本体行を優先しないと、口座の入っていない補助行を引いてしまう。
        if name:
            by_exact.setdefault(str(name).strip(), m)
            _put(normalize_name(name), m, 0 if not re.search(r"[（(]", str(name)) else 1)
        for alias in re.split(r"[;,、/／]", m.get("別名", "") or ""):
            alias = alias.strip()
            if alias:
                _put(normalize_name(alias), m, 2)
        for k in company_keys(m):
            _put(k, m, 3)  # カッコ内別称などの派生キーは最後
    return {"by_cd": by_cd, "by_exact": by_exact,
            "by_norm": {k: v[1] for k, v in ranked.items()}}


def lookup_master(master_lookup, name):
    """
    会社名からマスタ行を引く。会社名の完全一致を最優先し、無ければ正規化キー。
    『野中製作所』と『野中製作所(コンテナ30％)』のように正規化すると同じになる
    取引先を取り違えないための入口。
    """
    if not name:
        return None
    return (master_lookup.get("by_exact", {}).get(str(name).strip())
            or master_lookup["by_norm"].get(normalize_name(name)))


def find_ne_candidates(company, ne_agg, master_row=None, limit=5, threshold=0.45):
    """
    NE発注データの中から、この取引先らしい仕入先の候補を返す（未紐付けの手当て用）。
    戻り値: [(仕入先cd, 仕入先名, スコア), ...] スコア降順。
    """
    import difflib
    keys = company_keys(master_row, extra=[company])
    if not keys or not ne_agg:
        return []
    out = []
    for key, v in ne_agg.items():
        nk = v.get("名候補") or name_keys(v.get("仕入先名", ""))
        best = 0.0
        for a in keys:
            for b in nk:
                if not a or not b:
                    continue
                if a == b:
                    best = 1.0
                elif a in b or b in a:
                    best = max(best, 0.85)
                best = max(best, difflib.SequenceMatcher(None, a, b).ratio())
        if best >= threshold:
            out.append((v.get("仕入先cd", "") or key, v.get("仕入先名", ""), best))
    out.sort(key=lambda x: x[2], reverse=True)
    return out[:limit]


def match_invoice(company, amount, master_lookup, ne_agg, tolerance=0):
    """
    請求書1件を突合する。
    company   : 請求書から読み取った会社名
    amount    : 当月請求額(int)
    返り値 dict: {
      "状態": "一致"/"金額不一致"/"発注なし"/"マスタ未登録",
      "会社名": マスタ会社名 or 入力,
      "NE合算額": int or None, "差額": int or None,
      "NE件数": int, "NE仕入先cd": str, "突合詳細": str,
    }
    """
    norm = normalize_name(company)
    m = master_lookup["by_norm"].get(norm)
    result = {
        "状態": "マスタ未登録", "会社名": company, "NE合算額": None, "NE送料": 0,
        "NE合計": None, "差額": None, "NE件数": 0, "NE仕入先cd": "", "突合詳細": "",
        "NE伝票": [], "NE仕入先名": "", "紐付け方法": "",
    }
    if not m:
        result["突合詳細"] = "会社名がマスタに見つかりません(別名登録で解決可)"
        return result
    result["会社名"] = m.get("会社名", company)
    cd = (m.get("NE仕入先cd", "") or "").strip()
    result["NE仕入先cd"] = cd

    # NE合算を引く: 仕入先cd優先。無ければ名称で照合する。
    # 名称はマスタの会社名だけでなく、別名(旧名称・請求書表記ゆれ)と
    # 請求書上の表記そのものも許容(NE側が旧名称のままでも拾えるように)。
    # さらに name_keys でカッコ内の別称も突合キーにする
    # (例: NE『株式会社 加藤製本（クルーシャル）』⇔ マスタ『クルーシャル』)。
    accept_norms = company_keys(m, extra=[company])
    ne = None
    if cd and cd in ne_agg:
        ne = ne_agg[cd]
        result["紐付け方法"] = "仕入先cd"
    else:
        for v in ne_agg.values():
            nk = v.get("名候補") or name_keys(v.get("仕入先名", ""))
            if (nk & accept_norms) or (cd and v.get("仕入先cd") == cd):
                ne = v
                result["紐付け方法"] = "名称"
                break
    if ne is None:
        result["状態"] = "発注なし"
        result["突合詳細"] = "対象月のNE発注が見つかりません"
        return result
    result["NE仕入先名"] = ne.get("仕入先名", "")
    if not cd and ne.get("仕入先cd"):
        result["NE仕入先cd"] = ne["仕入先cd"]  # 名称一致で判明したcd(マスタ登録用)

    soryo = int(ne.get("送料", 0))
    ne_total = int(ne["合算額"]) + soryo  # 発注金額＋送料で突合
    result["NE合算額"] = ne["合算額"]
    result["NE送料"] = soryo
    result["NE合計"] = ne_total
    result["NE件数"] = ne["件数"]
    result["NE伝票"] = list(ne.get("伝票", []))
    diff = int(amount) - ne_total
    result["差額"] = diff
    soryo_txt = f"+送料{soryo:,}" if soryo else ""
    if abs(diff) <= int(tolerance):
        result["状態"] = "一致"
        result["突合詳細"] = f"NE{ne['件数']}件合算{soryo_txt}と一致(差{diff:+,}円)"
    else:
        result["状態"] = "金額不一致"
        result["突合詳細"] = (f"請求{int(amount):,}円 - NE合算{ne['合算額']:,}{soryo_txt}"
                          f"({ne_total:,}) = {diff:+,}円")
    return result
