# -*- coding: utf-8 -*-
"""依頼を送っている最中に自動の読み直しが来ても、押したことが消えず、二重にも送らない（2026-12-25）。"""
import glob
import json
import os
import re
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from tests.test_page24_change_restart import setup  # noqa: E402,F401

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WS_PAGE = glob.glob(os.path.join(ROOT, "pages", "*土日祝出荷.py"))[0]


def _drive(monkeypatch):
    """ドライブの代わり。1回目の保存の最中に、自動の読み直しと同じ要求を本物の仕組みへ入れる。"""
    from streamlit.runtime.scriptrunner import get_script_run_ctx
    from streamlit.runtime.scriptrunner_utils.script_requests import RerunData
    from lib import master_store
    from lib.invoice import drive_master
    out = []

    def upload(data, name, folder, mimetype=""):
        out.append(json.loads(data.decode("utf-8")))
        if len(out) == 1:
            get_script_run_ctx().script_requests.request_rerun(RerunData())
    monkeypatch.setattr(drive_master, "upload_bytes", upload)
    monkeypatch.setattr(drive_master, "get_or_create_folder", lambda *a, **k: "F")
    monkeypatch.setattr(master_store, "folder_id", lambda *a, **k: "R")
    return out


def _state(**kw):
    now = time.time()
    return dict({"requests": {}, "started_ts": now - 3600, "published_ts": now}, **kw)


def _click(at, label):
    [b for b in at.button if b.label == label][0].click()
    return at.run()


def _md(at):
    return " ".join(e.value for e in list(at.markdown) + list(at.info))


def test_個口変更_確かめるを送る最中に読み直しが来ても新しい依頼に替わる(setup, monkeypatch):  # noqa: F811
    at, box = setup
    sent = _drive(monkeypatch)
    box["state"] = _state(requests={"old": {"status": "done", "message": "前の完了"}})
    at.session_state["chg_req"] = {"req_id": "old", "order_id": "100001", "delivery_id": "20", "boxes": 2,
                                   "sent_ts": time.time() - 60}
    at.run()
    _click(at, "確かめる")
    assert not at.exception, at.exception
    assert [x["cmd"] for x in sent] == ["check"]
    assert at.session_state["chg_req"]["req_id"] == sent[0]["req_id"]
    assert "1個口" in _md(at) and "確かめています" in _md(at)
    assert "前の完了" not in " ".join(e.value for e in at.success)


def test_個口変更_実行を送る最中に読み直しが来ても一度だけ送る(setup, monkeypatch):  # noqa: F811
    at, box = setup
    sent = _drive(monkeypatch)
    box["state"] = _state(requests={"r1": {"status": "checked", "ng": [], "warn": [], "plan": ["x"]}})
    at.session_state["chg_req"] = {"req_id": "r1", "order_id": "100001", "delivery_id": "20", "boxes": 2,
                                   "sent_ts": time.time() - 60}
    at.run()
    _click(at, "実行")
    at.run()
    assert not at.exception, at.exception
    assert [x["cmd"] for x in sent] == ["run"]
    assert "実行しています" in _md(at)
    assert not [b for b in at.button if b.label == "実行"]


def test_土日祝出荷_ボタンを送る最中に読み直しが来ても一度だけ送る(setup, monkeypatch):  # noqa: F811
    from tests.test_page12_soufurikomi_render import _app_test
    at0, box = setup
    sent = _drive(monkeypatch)
    at = _app_test().from_file(WS_PAGE, default_timeout=30)
    for k in ("SHARED_SECRETS_URL", "SHARED_SECRETS_ANON_KEY", "SHARED_SECRETS_KEY"):
        at.secrets[k] = at0.secrets[k]
    box["state"] = _state(run_id="1", step="start", title="始める", text="", button="始める", who="staff",
                          status="waiting", steps=[], progress=[])
    at.run()
    _click(at, "始める")
    at.run()
    assert not at.exception, at.exception
    assert [(x["cmd"], x["step"]) for x in sent] == [("press", "start")]
    assert "確かめています" in _md(at)


def test_自動で読み直すページは押した記録をsession_stateに直接書かない():
    bad = []
    for p in glob.glob(os.path.join(ROOT, "pages", "*.py")):
        src = open(p, encoding="utf-8").read()
        if "st_autorefresh(" in src and re.search(r"\n\s+send\([^\n]*\n\s+st\.session_state\[", src):
            bad.append(os.path.basename(p))
    assert not bad, "lib/sure_button.py を使ってください：" + ", ".join(bad)
