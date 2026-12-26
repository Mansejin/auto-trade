"""E1 주머니: 적립 봇과 돈이 섞이지 않는지, 직접 매매를 제대로 적는지. 네트워크와 주문 없음."""
from __future__ import annotations

import inspect
import json
from datetime import datetime

import pytest

from bot import dca, e1
from bot.upbit_client import UpbitPrivate

MON = datetime(2027, 1, 4, 10, 0, tzinfo=e1.KST)


class Up:
    """가짜 업비트. 가격 100원, 수수료 0.05%."""

    def __init__(self, krw=0.0):
        self.krw, self.orders, self.deps = krw, {}, []

    def available_balance(self, c):
        return self.krw

    def deposits(self, c):
        return self.deps

    def closed_orders(self, m):
        return [{k: v for k, v in o.items() if k not in ("trades", "identifier")} for o in reversed(self.orders.values()) if o["market"] == m]

    def get_order(self, uuid_str):
        return self.orders[uuid_str]

    def user(self, id_, side, coin, qty, at, identifier=None):
        f = qty * 100.0
        self.orders[id_] = {"uuid": id_, "market": f"KRW-{coin}", "side": side, "created_at": at, "executed_volume": str(qty),
                            "paid_fee": str(f * .0005), "trades": [{"funds": str(f / 2)}] * 2, "identifier": identifier}


@pytest.fixture
def env(monkeypatch, tmp_path):
    monkeypatch.setenv("E1_STATE_PATH", str(tmp_path / "e1.json"))
    monkeypatch.setenv("DCA_STATE_PATH", str(tmp_path / "dca.json"))
    monkeypatch.setattr(e1, "price", lambda c: 100.0)
    s = e1.Settings()
    return s, e1.load_state(s, MON.replace(day=1))


def dep(id_, amount, at="2027-01-04T09:00:00+09:00"):
    return {"uuid": id_, "amount": str(amount), "done_at": at, "state": "ACCEPTED"}


def test_any_weekly_amount_is_split_once(env):
    s, st = env
    up = Up(437_000)
    up.deps = [dep("b", 300_000), dep("a", 37_000), dep("old", 100_000, "2026-12-30T09:00:00+09:00")]
    e1.tick(s, st, up, MON); e1.tick(s, st, up, MON)
    assert st["cash"] == 60_000 + 7_400 and "old" not in st["deposits"]
    up.deps = [dep("late", 100_000, "2027-12-28T09:00:00+09:00")]
    e1.tick(s, st, up, MON.replace(month=12, day=28)); assert st["cash"] == 67_400


def test_spent_deposit_is_not_claimed(env):
    s, st = env
    up = Up(5_000); up.deps = [dep("a", 100_000)]
    e1.tick(s, st, up, MON)
    assert st["cash"] == 5_000


def test_dca_never_sees_e1_money(env, monkeypatch):
    s, st = env
    st["cash"] = 20_000.0; st["coins"]["BTC"]["qty"] = 0.3; e1.save_state(s, st)
    monkeypatch.setattr(UpbitPrivate, "accounts", lambda self: [
        {"currency": "KRW", "balance": "100000", "locked": "0"}, {"currency": "BTC", "balance": "1.3", "locked": "0"}, {"currency": "XRP", "balance": "7", "locked": "0"}])
    monkeypatch.setenv("UPBIT_ACCESS_KEY", "k"); monkeypatch.setenv("UPBIT_SECRET_KEY", "s")
    monkeypatch.delenv("E1_RESERVE_PATH", raising=False)
    c = dca._upbit()
    assert c.available_balance("KRW") == 100_000
    monkeypatch.setenv("E1_RESERVE_PATH", str(s.path))
    assert [c.available_balance(x) for x in ("KRW", "BTC", "XRP")] == [80_000, pytest.approx(1.0), 7]
    monkeypatch.setenv("E1_RESERVE_PATH", str(s.path) + ".none")
    with pytest.raises(OSError):
        c.available_balance("KRW")  # 장부를 못 읽으면 적립 봇이 사지 않는다


def test_manual_trades_are_booked_and_dca_buys_are_not(env):
    s, st = env
    up = Up(); st["cash"] = 100_050.0
    s.dca_state.write_text(json.dumps({"slots": {"x": {"orders": [{"order_id": "d1"}]}, "y": {}}}), encoding="utf-8")
    up.user("old", "bid", "BTC", 5, "2026-12-31T10:00:00+09:00")
    up.user("d1", "bid", "BTC", 7, "2027-01-03T14:00:00+09:00")
    up.user("d2", "bid", "BTC", 7, "2027-01-03T14:00:00+09:00", "dca-abc")
    up.user("u1", "bid", "BTC", 1000, "2027-01-04T09:50:00+09:00")
    out = e1.tick(s, st, up, MON); assert e1.tick(s, st, up, MON) == [] and len(out) == 1
    assert st["coins"]["BTC"]["qty"] == 1000 and st["cash"] == pytest.approx(0) and st["coins"]["BTC"]["cost"] == pytest.approx(100_050)
    up.user("u2", "ask", "BTC", 400, "2027-01-05T09:00:00+09:00"); up.user("u3", "ask", "BTC", 603, "2027-01-06T09:00:00+09:00")
    out = e1.tick(s, st, up, MON.replace(day=6))
    assert any("적립한 코인" in x for x in out) and st["coins"]["BTC"]["qty"] == 0 and len(st["trades"]) == 2
    assert st["cash"] == pytest.approx(100_050 - 100)  # 넘친 3개의 돈은 E1 것이 아니다
    up.user("u4", "bid", "ETH", 2000, "2027-01-07T09:00:00+09:00")
    out = e1.tick(s, st, up, MON.replace(day=7)); assert any("적립할 돈" in x for x in out) and st["cash"] == 0


def test_each_5_percent_rise_is_told_once_even_during_dca(env, monkeypatch):
    s, st = env
    up = Up(100_000); up.deps = [dep("a", 100_000)]
    st["coins"]["BTC"].update(qty=100.0, cost=10_000.0, bought="2027-01-10")
    got = []
    for px in (104.9, 105.0, 104.0, 106.0, 110.0, 123.0, 90.0, 124.0, 125.0):
        monkeypatch.setattr(e1, "price", lambda c, px=px: px)
        got += [x.split("%")[0].split("+")[1] for x in e1.tick(s, st, up, MON.replace(day=10, hour=14))]
    assert got == ["5", "10", "20", "25"] and st["deposits"] == {}


def test_no_order_code():
    assert "place_" not in inspect.getsource(e1) and "withdraw" not in inspect.getsource(e1)
