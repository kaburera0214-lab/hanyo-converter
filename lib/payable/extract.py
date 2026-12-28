# -*- coding: utf-8 -*-
"""
Claude APIで請求書(PDF/画像)から支払いに必要な項目を抽出する。

- テキスト埋め込みPDFもスキャン画像PDFも、Claudeのdocument(PDF)入力で処理可能。
- モデルは用途で使い分け(既定はhaiku、読みにくい場合はsonnetに切替)。
- 金額は「当月請求額(今回買上・当月分)」と「今回御請求額(繰越含む総額)」を
  別々に取得する。突合は当月分で行うため。
"""
import base64
import json

HAIKU = "claude-haiku-4-5"
SONNET = "claude-sonnet-4-6"

# Claudeのツール定義はプロパティのキーがASCII(^[a-zA-Z0-9_.-]{1,64}$)である
# 必要があるため、英語キーで定義し、抽出後に日本語キーへ変換する。
EXTRACT_TOOL = {
    "name": "record_invoice",
    "description": "請求書から読み取った内容を構造化して記録する",
    "input_schema": {
        "type": "object",
        "properties": {
            "document_kind": {"type": "string", "enum": ["invoice", "detail", "other"], "description": (
                "書類の種類。invoice=支払いを求める請求書(公共料金やカードの利用明細・検針票も含む)。"
                "detail=請求書に添えられた明細・納品書・内訳で、これ自体は支払いを求めていないもの"
                "(表題が『請求書明細』『納品書』等で、振込先や請求元の記載が無いことが多い)。"
                "other=どちらでもない。迷ったら invoice")},
            "company": {"type": "string", "description": "請求元(取引先)の会社名。株式会社等の法人格は付けたまま"},
            "current_amount": {"type": "integer", "description": "当月分の請求額(今回御買上・当月商品代金等、税込)。繰越を含めない当月発生分。赤伝(返品・マイナス請求)はマイナス値で返す"},
            "current_amount_extax": {"type": "integer", "description": "当月分の税抜合計(当月の商品代金＋送料の税抜金額)。繰越を含めない当月発生分の税抜額。突合用に重要。赤伝はマイナス値。無ければ0"},
            "total_amount": {"type": "integer", "description": "今回御請求額(前月繰越を含む総額、税込)。請求書の最終支払額"},
            "carryover": {"type": "integer", "description": "前月残・前回繰越額。無ければ0"},
            "tax": {"type": "integer", "description": "消費税額の合計。不明なら0"},
            "tax_breakdown": {"type": "string", "description": "税率別の内訳。軽減税率(8%)と標準税率(10%)が混在する場合は必ず分けて『10%:税抜4500/税450, 8%:税抜1000/税80』のように記載。単一税率なら『10%:税抜X/税Y』。無ければ空"},
            "reduced_tax": {"type": "boolean", "description": "軽減税率(8%等)の対象品目が含まれる場合true"},
            "bill_date": {"type": "string", "description": "請求日・締日(YYYY/MM/DD)。無ければ空"},
            "due_date": {"type": "string", "description": "支払期限(YYYY/MM/DD)。無ければ空"},
            "bank": {"type": "string", "description": "振込先の銀行名。無ければ空"},
            "branch": {"type": "string", "description": "支店名。無ければ空"},
            "account_type": {"type": "string", "enum": ["普通", "当座", ""], "description": "預金種目"},
            "account_number": {"type": "string", "description": "口座番号(数字のみ)。無ければ空"},
            "account_holder": {"type": "string", "description": "口座名義。無ければ空"},
            "multiple_accounts": {"type": "boolean", "description": "振込先口座が複数記載されている場合true"},
            "accounts": {
                "type": "array",
                "description": "振込先口座が複数ある場合、記載されている全口座を列挙する(1つだけなら省略可)",
                "items": {
                    "type": "object",
                    "properties": {
                        "bank": {"type": "string", "description": "銀行名"},
                        "branch": {"type": "string", "description": "支店名"},
                        "account_type": {"type": "string", "description": "預金種目(普通/当座)"},
                        "account_number": {"type": "string", "description": "口座番号(数字のみ)"},
                        "holder": {"type": "string", "description": "口座名義"},
                    },
                },
            },
            "note": {"type": "string", "description": "読み取りが曖昧な点・注意事項を簡潔に"},
        },
        "required": ["document_kind", "company", "current_amount", "total_amount"],
    },
}

# 英語キー -> 日本語キー(アプリ内で使う名称)
_KEY_MAP = {
    "document_kind": "書類の種類",
    "company": "会社名", "current_amount": "当月請求額",
    "current_amount_extax": "当月税抜額", "total_amount": "今回請求額",
    "carryover": "前月繰越額", "tax": "消費税額", "bill_date": "請求日",
    "due_date": "支払期日", "bank": "振込先銀行", "branch": "振込先支店",
    "account_type": "預金種目", "account_number": "口座番号",
    "account_holder": "口座名義", "multiple_accounts": "複数口座", "note": "信頼度メモ",
    "tax_breakdown": "税内訳", "reduced_tax": "軽減税率", "accounts": "口座一覧",
}


def _to_jp(data):
    """ツール出力(英語キー)を日本語キーの辞書に変換する。"""
    return {_KEY_MAP.get(k, k): v for k, v in data.items()}

SYSTEM = (
    "あなたは日本のEC事業者のバックオフィス担当として、取引先から届いた請求書を読み取ります。"
    "請求書には『前月繰越』『前回御請求額』『今回御買上』などが混在することがあります。"
    "当月分(当月発生した請求)と、繰越を含む総額(最終支払額)を必ず区別してください。"
    "金額はカンマや円記号を除いた整数で返します。読み取れない項目は空文字または0にします。"
    "食品等で軽減税率(8%)と標準税率(10%)が混在する請求書では、税率別の内訳を必ず分けて記載してください。"
)


def _media_type(filename):
    fn = (filename or "").lower()
    if fn.endswith(".pdf"):
        return "application/pdf"
    if fn.endswith(".png"):
        return "image/png"
    if fn.endswith((".jpg", ".jpeg")):
        return "image/jpeg"
    if fn.endswith(".webp"):
        return "image/webp"
    if fn.endswith(".gif"):
        return "image/gif"
    return "application/pdf"


def _content_block(file_bytes, media_type):
    b64 = base64.standard_b64encode(file_bytes).decode("ascii")
    if media_type == "application/pdf":
        return {"type": "document",
                "source": {"type": "base64", "media_type": media_type, "data": b64}}
    return {"type": "image",
            "source": {"type": "base64", "media_type": media_type, "data": b64}}


_IMG_PDF_EXT = (".pdf", ".png", ".jpg", ".jpeg", ".webp", ".gif")


def _zip_member_name(info):
    """ZIP内ファイル名を正しくデコード(Windows製cp932・UTF-8フラグ両対応)。"""
    if info.flag_bits & 0x800:  # UTF-8フラグ
        return info.filename
    try:
        return info.filename.encode("cp437").decode("cp932")
    except (UnicodeDecodeError, UnicodeEncodeError):
        return info.filename


def iter_files_from_uploads(uploaded_files):
    """
    アップロード(複数)から (表示名, bytes) のリストを作る。
    .zip は展開して中のPDF/画像を取り出す(サブフォルダ可)。__MACOSX等は除外。
    """
    import io
    import zipfile
    out = []
    for uf in uploaded_files or []:
        name = uf.name
        low = name.lower()
        if low.endswith(".zip"):
            try:
                z = zipfile.ZipFile(io.BytesIO(uf.getvalue()))
            except Exception:  # noqa: BLE001
                continue
            for info in z.infolist():
                if info.is_dir():
                    continue
                fn = _zip_member_name(info)
                base = fn.rsplit("/", 1)[-1]
                if "__MACOSX" in fn or base.startswith(".") or base.startswith("._"):
                    continue
                if not fn.lower().endswith(_IMG_PDF_EXT):
                    continue
                try:
                    out.append((fn, z.read(info)))
                except Exception:  # noqa: BLE001
                    continue
        elif low.endswith(_IMG_PDF_EXT):
            out.append((name, uf.getvalue()))
    return out


_IMG_EXT = (".png", ".jpg", ".jpeg", ".webp", ".gif")


def render_preview_images(file_bytes, filename, max_pages=5, zoom=1.6):
    """
    プレビュー用に画像(PNG bytes)のリストを返す。端末依存を避けるため
    PDFはサーバ側で画像化(PyMuPDF)。画像ファイルはそのまま返す。
    PyMuPDF未導入やPDF破損時は空リスト(呼び出し側でDLボタンにフォールバック)。
    """
    low = (filename or "").lower()
    if low.endswith(_IMG_EXT):
        return [file_bytes]
    if low.endswith(".pdf"):
        try:
            import fitz  # PyMuPDF
        except Exception:  # noqa: BLE001
            return []
        try:
            doc = fitz.open(stream=file_bytes, filetype="pdf")
        except Exception:  # noqa: BLE001
            return []
        imgs = []
        mat = fitz.Matrix(zoom, zoom)
        for i, page in enumerate(doc):
            if i >= max_pages:
                break
            try:
                imgs.append(page.get_pixmap(matrix=mat).tobytes("png"))
            except Exception:  # noqa: BLE001
                continue
        doc.close()
        return imgs
    return []


def get_client():
    import streamlit as st
    import anthropic
    key = "".join(c for c in st.secrets["ANTHROPIC_API_KEY"]
                  if c.isprintable() and ord(c) < 128)
    return anthropic.Anthropic(api_key=key)


def extract_invoice(file_bytes, filename, model=HAIKU):
    """
    請求書1ファイルから項目を抽出して dict を返す。
    失敗時は {"_error": "..."} を含む dict。
    """
    client = get_client()
    media_type = _media_type(filename)
    try:
        msg = client.messages.create(
            model=model,
            max_tokens=1024,
            system=SYSTEM,
            tools=[EXTRACT_TOOL],
            tool_choice={"type": "tool", "name": "record_invoice"},
            messages=[{
                "role": "user",
                "content": [
                    _content_block(file_bytes, media_type),
                    {"type": "text", "text": "この請求書を record_invoice ツールで記録してください。"},
                ],
            }],
        )
    except Exception as e:  # noqa: BLE001
        return {"_error": f"AI呼び出しエラー: {e}", "_model": model}

    for block in msg.content:
        if getattr(block, "type", None) == "tool_use":
            data = _to_jp(dict(block.input))
            data["_model"] = model
            data["_file"] = filename
            return data
    return {"_error": "構造化出力が得られませんでした", "_model": model,
            "_raw": "".join(getattr(b, "text", "") for b in msg.content)}


def extract_with_fallback(file_bytes, filename):
    """haikuで試し、エラーや会社名欠落ならsonnetで再試行する。"""
    from .matching import normalize_name  # 「<UNKNOWN>」なども社名欠落として扱う
    from .detail_docs import is_detail
    data = extract_invoice(file_bytes, filename, model=HAIKU)
    if not data.get("_error") and is_detail(data):
        return data  # 明細には社名が無くて当たり前。読み直しても出てこない
    if data.get("_error") or not normalize_name(data.get("会社名")):
        data2 = extract_invoice(file_bytes, filename, model=SONNET)
        if not data2.get("_error"):
            return data2
    return data
