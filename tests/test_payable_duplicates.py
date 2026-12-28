# -*- coding: utf-8 -*-
"""請求書取込が確定するまで後ろの工程に進めない（2026-12-28 の二重払い寸前の再発防止）。"""
import glob
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from lib.payable import duplicates as D, matching as M  # noqa: E402
from test_page12_soufurikomi_render import _MASTER, _app_test  # noqa: E402

YM = "2026-05"
NE_CSV = ("発注伝票番号,仕入先cd,仕入先名,特記事項,金額,作成日\r\n"
          "1,a001,取引先ア,,1000,2026/05/10\r\n").encode("cp932")


def _master():
    a = dict(_MASTER["取引先ア"], 別名="株式会社ア;<UNKNOWN>", NE仕入先cd="a001", 科目="仕入")
    return [a, dict(_MASTER["社労士オ"], 別名="", NE仕入先cd="")]


def _inv(i, name, **kw):
    return {"id": i, "会社名": name, "当月請求額": 1100, "当月税抜額": 1000, "ステータス": "確認済",
            "突合状態": "一致", "軽減税率": False, "ファイルリンク": f"{i}.pdf", "複数請求OK": False,
            "口座相違フラグ": False, **kw}


LOOK = M.build_master_lookup(_master())


def test_読めなかった社名は別名にあっても取引先に結びつけない():
    for s in ("<UNKNOWN>", "unknown", "不明", "（記載なし）", "N/A"):
        assert M.normalize_name(s) == "", s
        assert M.lookup_master(LOOK, s) is None, s
    assert M.normalize_name("アンノウン商事") and M.normalize_name("Unknown Works")


def test_読めなかった社名は別名に覚えない(monkeypatch):
    from lib.payable import notion_payable as N
    monkeypatch.setattr(N, "_query_all", lambda *_: pytest.fail("覚えようとした"))
    assert N.add_alias_by_company({"支払_取引先マスタ": "x"}, "取引先ア", "<UNKNOWN>") is False


def test_読み取った社名が違っても同じ取引先なら重複():
    pair = [_inv("1", "取引先ア"), _inv("2", "株式会社ア")]
    assert list(D.unresolved(pair, LOOK)) == ["取引先ア"]
    pair[0]["複数請求OK"] = pair[1]["複数請求OK"] = True
    assert not D.unresolved(pair, LOOK)
    assert D.unresolved(pair + [_inv("3", "取引先ア")], LOOK), "後から増えた1枚を見逃した"


@pytest.mark.parametrize("kw", [{"突合状態": "対象外"}, {"突合状態": "口座振替"}, {"ステータス": "保留"}])
def test_支払わないものは数えない(kw):
    assert not D.group([_inv("1", "取引先ア"), _inv("2", "株式会社ア", **kw)], LOOK)


@pytest.fixture
def run(monkeypatch):
    from lib import auth
    from lib.payable import app_init, notion_payable as N
    updates, saved = {}, []

    def _go(page, invoices, **state):
        monkeypatch.setattr(auth, "require_role", lambda *a, **k: None)
        monkeypatch.setattr(app_init, "init_payable", lambda *a, **k: {})
        monkeypatch.setattr(N, "load_master", lambda *a, **k: _master())
        monkeypatch.setattr(N, "load_invoices", lambda *a, target_ym=None, **k: [
            dict(i, **updates.get(i["id"], {})) for i in invoices] if target_ym == YM else [])
        monkeypatch.setattr(N, "update_invoice_fields",
                            lambda _d, i, **f: updates.setdefault(i, {}).update(f))
        monkeypatch.setattr(N, "save_invoice", lambda _d, r: saved.append(r))
        monkeypatch.setattr(N, "save_transfer_history", lambda *a, **k: None)
        at = _app_test().from_file(glob.glob(os.path.join(ROOT, "pages", f"{page}_*"))[0],
                                   default_timeout=60)
        # 1ページだけ動かすテストではページ間リンクを描けないので、行き先の実在だけ見る
        import streamlit
        monkeypatch.setattr(streamlit, "page_link", lambda path, **k: (
            None if os.path.exists(os.path.join(ROOT, path)) else pytest.fail(f"無いページ: {path}")))
        at.session_state["payable_target_ym"] = YM
        for k, v in state.items():
            at.session_state[k] = v
        at.run()
        assert not at.exception, at.exception
        return at
    _go.updates, _go.saved = updates, saved
    return _go


def _btn(at, key):
    return next((b for b in at.button if b.key == key), None)


def _errors(at):
    return " ".join(e.value for e in at.error)


PAIR = [_inv("1", "取引先ア"), _inv("2", "株式会社ア")]


UNNAMED = [_inv("9", "<UNKNOWN>")]


@pytest.mark.parametrize("bad", [PAIR, UNNAMED])
def test_取込が確定するまで突合にも振込CSVにも入れない(run, bad):
    at = run(11, bad)
    assert "請求書取込が確定していない" in _errors(at)
    assert not any("ネクストエンジン発注データCSV" in m.value for m in at.markdown), "突合に入れている"
    assert not at.button or _btn(at, "match_run") is None
    at = run(12, bad, payable_exec="0630", csv_done_ym=YM)
    assert "請求書取込が確定していない" in _errors(at)
    assert _btn(at, "csv_gen") is None and not at.get("download_button")


def test_取込で1枚に確定すると次へ進める(run):
    at = run(10, PAIR)
    assert _btn(at, "reg_dupbtn_1").disabled, "選ぶ前に確定できてしまう"
    at.radio(key="reg_dup_1").set_value(0).run()
    _btn(at, "reg_dupbtn_1").click().run()
    assert not at.exception, at.exception
    assert run.updates == {"2": {"ステータス": "保留", "突合対象": False, "突合状態": "対象外"}}
    assert not _errors(run(11, PAIR))
    at = run(12, PAIR, payable_exec="0630")
    _btn(at, "csv_gen").click().run()
    text = at.session_state["csv_payload"][1].decode("cp932")
    assert text.count("\r\n") == 1 and ",1100," in text


def test_複数枚で確定したら突合からやり直す(run):
    from lib.payable import duplicates_ui as DUI
    at = run(10, PAIR)
    at.radio(key="reg_dup_1").set_value(DUI.ALL_OK).run()
    _btn(at, "reg_dupbtn_1").click().run()
    assert all(u == {"複数請求OK": True, "ステータス": "読取済", "突合状態": "未突合"}
               for u in run.updates.values()) and len(run.updates) == 2


def test_複数枚で確定した取引先は合算して1行で振り込む(run):
    at = run(12, [dict(i, 複数請求OK=True) for i in PAIR], payable_exec="0630")
    _btn(at, "csv_gen").click().run()
    assert not at.exception, at.exception
    text = at.session_state["csv_payload"][1].decode("cp932")
    assert text.count("\r\n") == 1 and ",2200," in text


@pytest.mark.parametrize("page,button,state", [
    (11, "match_run", {"match_ne_bytes": NE_CSV}), (12, "csv_gen", {"payable_exec": "0630"})])
def test_開いている間に1枚増えたら止める(run, page, button, state):
    invoices = [_inv("1", "取引先ア")]
    at = run(page, invoices, **state)
    invoices.append(_inv("2", "株式会社ア"))
    _btn(at, button).click().run()
    assert not at.exception, at.exception
    assert "請求書取込が確定していない" in _errors(at)
    assert not run.updates and "csv_payload" not in at.session_state


def test_社名が読めないままでは登録できない(run):
    at = run(10, [], payable_extracted=[_read("<UNKNOWN>", "a.pdf")])
    assert "社名が読めていません" in _errors(at) and _btn(at, "payable_save_btn").disabled
    at.text_input(key="pay_comp_0").set_value("取引先ア").run()
    assert not _btn(at, "payable_save_btn").disabled


def test_OK済みの複数請求は合計で発注と比べる(run):
    half = [_inv(i, n, 当月税抜額=500, 複数請求OK=True, 突合状態="未突合", ステータス="読取済")
            for i, n in (("1", "取引先ア"), ("2", "株式会社ア"))]
    at = run(11, half, match_ne_bytes=NE_CSV)
    _btn(at, "match_run").click().run()
    assert not at.exception, at.exception
    assert {u["突合状態"] for u in run.updates.values()} == {"一致"}


def _read(name, file):
    return {"会社名": name, "_ai会社名": name, "当月請求額": 1100, "当月税抜額": 1000, "_file": file}


@pytest.mark.parametrize("registered,extracted", [
    ([], [_read("取引先ア", "a.pdf"), _read("株式会社ア", "b.pdf")]),      # 今回の2枚どうし
    ([_inv("1", "取引先ア")], [_read("株式会社ア", "b.pdf")]),             # 登録済み（確認済）と今回
])
def test_取込の時点で登録を止める(run, registered, extracted):
    at = run(10, registered, payable_extracted=extracted)
    assert "2枚の請求書" in _errors(at)
    assert _btn(at, "payable_save_btn").disabled
    at.checkbox(key="pay_dupok_取引先ア_2").check().run()
    assert not _btn(at, "payable_save_btn").disabled
    _btn(at, "payable_save_btn").click().run()
    assert not at.exception, at.exception
    assert len(run.saved) == len(extracted) and all(r["複数請求OK"] for r in run.saved)
    assert all(run.updates[r["id"]]["複数請求OK"] for r in registered)


def test_取込で突合しないを選べば登録できる(run):
    at = run(10, [], payable_extracted=[_read("取引先ア", "a.pdf"), _read("株式会社ア", "b.pdf")])
    at.checkbox(key="pay_skip_1").check().run()
    assert not _btn(at, "payable_save_btn").disabled


def test_同じファイルの読み直しは重複にしない(run):
    at = run(10, [_inv("1", "取引先ア", ステータス="読取済", ファイルリンク="a.pdf")],
             payable_extracted=[_read("取引先ア", "a.pdf")])
    assert not _btn(at, "payable_save_btn").disabled


def test_対象外は確認済のままでも振込に入れない(run):
    at = run(12, [_inv("1", "取引先ア"), _inv("2", "株式会社ア", 突合状態="対象外")])
    assert not at.exception, at.exception
    assert any("合計 1,100 円" in m.value for m in at.markdown)
    assert any("振込対象：1件" in m.value for m in at.markdown)


@pytest.mark.parametrize("name", ["<UNKNOWN>", "", "不明"])
def test_社名が読めなければ上位モデルで読み直す(monkeypatch, name):
    from lib.payable import extract as E
    monkeypatch.setattr(E, "extract_invoice", lambda b, f, model: {
        "会社名": name if model == E.HAIKU else "取引先ア"})
    assert E.extract_with_fallback(b"", "a.pdf")["会社名"] == "取引先ア"


# ── 明細・納品書を自動で外す ──
def _detail(**kw):
    return dict(_read("<UNKNOWN>", "明細.pdf"), 書類の種類="detail", 口座番号="", **kw)


def _shown(at):
    return " ".join(m.value for m in at.markdown)


@pytest.mark.parametrize("registered,extracted", [
    ([], [_read("取引先ア", "本体.pdf"), _detail()]),
    ([], [_detail(), _read("取引先ア", "本体.pdf")]),
    ([_inv("1", "取引先ア", ファイルリンク="本体.pdf")], [_detail()]),
])
def test_明細は自動で外し_何をなぜ外したか見せる(run, registered, extracted):
    at = run(10, registered, payable_extracted=extracted)
    assert "自動で外した書類：1件" in _shown(at)
    assert "明細.pdf" in _shown(at) and "本体は 取引先ア 1,100円（本体.pdf）" in _shown(at)
    assert not at.error and not at.warning
    _btn(at, "payable_save_btn").click().run()
    assert not at.exception, at.exception
    row = next(r for r in run.saved if r["ファイルリンク"] == "明細.pdf")
    assert (row["ステータス"], row["突合状態"]) == ("保留", "対象外")
    assert row["抽出メモ"].startswith("【自動で対象外】明細・納品書のため。本体は 取引先ア")


def test_自動で外した書類は請求書に戻せる(run):
    i = 1
    at = run(10, [], payable_extracted=[_read("取引先ア", "本体.pdf"), _detail()])
    _btn(at, f"pay_restore_{i}").click().run()
    assert "自動で外した書類：0件" in _shown(at)
    assert _btn(at, "payable_save_btn").disabled, "戻した明細は社名が無いので確定できないはず"


@pytest.mark.parametrize("extracted", [
    [_detail()],                                                       # 明細しか届いていない
    [_detail(), dict(_read("取引先ア", "本体.pdf"), 当月請求額=9999)],     # 金額が違う
])
def test_本体の請求書が無ければ明細でも外さない(run, extracted):
    at = run(10, [], payable_extracted=extracted)
    assert "自動で外した書類：0件" in _shown(at)
    assert any("同じ金額の請求書が見つからない" in w.value for w in at.warning)
    assert _btn(at, "payable_save_btn").disabled


def test_本体まで外したら払い漏れを知らせる(run):
    at = run(10, [], payable_extracted=[_read("取引先ア", "本体.pdf"), _detail()])
    at.checkbox(key="pay_skip_0").check().run()
    assert any("払い漏れ" in w.value for w in at.warning)


def test_口座の書いてある書類は明細と言われても請求書として扱う(run):
    at = run(10, [], payable_extracted=[
        _read("取引先ア", "本体.pdf"), dict(_read("株式会社ア", "b.pdf"), 書類の種類="detail", 口座番号="1")])
    assert "自動で外した書類：0件" in _shown(at)


def test_登録した後も対象外の一覧に自動か手動かが出る(run):
    at = run(10, [_inv("1", "<UNKNOWN>", ステータス="保留", 突合状態="対象外",
                       抽出メモ="【自動で対象外】明細・納品書のため。本体は 取引先ア\n元のメモ"),
                  _inv("2", "取引先ア", ステータス="保留", 突合状態="対象外", 抽出メモ="")])
    assert "この月に対象外にした書類：2件" in _shown(at)
    assert "🤖 自動" in _shown(at) and "✋ 手動" in _shown(at)


def test_明細は社名が無くても読み直さない(monkeypatch):
    from lib.payable import extract as E
    calls = []
    monkeypatch.setattr(E, "extract_invoice", lambda b, f, model: calls.append(model) or {
        "会社名": "<UNKNOWN>", "書類の種類": "detail"})
    E.extract_with_fallback(b"", "a.pdf")
    assert calls == [E.HAIKU]
