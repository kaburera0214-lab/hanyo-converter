# -*- coding: utf-8 -*-
"""在庫数の加減算（weekend_ship_ne の stock_adjust）。NEへは送らず、偽物で確かめる。"""
import pytest

from batch import weekend_ship_ne as w


class Fake:
    def __init__(self, free=5):
        self.q, self.free, self.sent, self.used = {"kA1": 6, "kA2": 6}, free, [], 0

    def call(self, ep, params=None):
        self.used += 1
        if ep.endswith("master_goods/search"):
            return {"data": [{"goods_id": c, "stock_quantity": str(n), "stock_free_quantity": str(self.free)}
                             for c, n in self.q.items()]}
        if ep.endswith("master_goods/upload"):
            self.sent.append(params["data"])
            for line in params["data"].split("\r\n")[1:]:
                if line:
                    code, d, _ = line.split(",")
                    self.q[code] += int(d)
            return {"que_id": "9"}
        return {"data": [{"que_id": "9", "que_status_id": "2", "que_message": ""}]}


JOB = {"items": [{"code": "kA1", "delta": -1, "expect": 6}, {"code": "kA2", "delta": -1, "expect": 6}], "reason": "在庫調整"}


@pytest.fixture(autouse=True)
def _no_sleep(monkeypatch):
    monkeypatch.setattr(w.time, "sleep", lambda s: None)


def test_minus_one_sends_delta_once():
    f = Fake()
    out = w.job_stock_adjust(JOB, f)
    assert out["ok"] and [r["after"] for r in out["results"]] == [5, 5]
    assert f.sent == ["syohin_code,zaiko_su,nyusyukko_riyu\r\nkA1,-1,在庫調整\r\nkA2,-1,在庫調整\r\n"]
    assert f.used == 4


def test_dry_run_sends_nothing():
    f = Fake()
    assert w.job_stock_adjust({**JOB, "dry_run": True}, f)["ok"] and not f.sent


def test_missing_or_short_stops_everything():
    f = Fake()
    out = w.job_stock_adjust({**JOB, "items": JOB["items"] + [{"code": "nai", "delta": -1, "expect": 6}]}, f)
    assert out["error"] == "missing" and not f.sent
    f = Fake(free=0)
    assert w.job_stock_adjust(JOB, f)["error"] == "short" and not f.sent


@pytest.mark.parametrize("bad", [{"items": []}, {"reason": ""}, {"items": [{"code": "kA1", "delta": 0, "expect": 6}]},
                                 {"items": [{"code": "kA1", "delta": -21, "expect": 6}]},
                                 {"items": [{"code": "kA1", "delta": -1, "expect": 6}, {"code": "KA1", "delta": -1, "expect": 6}]}])
def test_bad_input_is_rejected(bad):
    f = Fake()
    with pytest.raises(ValueError):
        w.job_stock_adjust({**JOB, **bad}, f)
    assert not f.sent


def test_same_job_twice_does_not_reduce_twice():
    f = Fake()
    assert w.job_stock_adjust(JOB, f)["ok"]
    assert w.job_stock_adjust(JOB, f)["error"] == "moved" and len(f.sent) == 1
