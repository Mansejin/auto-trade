"""DCA bridge (Upbit KRW -> Bitget USDT) against fake exchanges. No network."""
from __future__ import annotations

import httpx
import pytest

from bot import dca, dca_bridge

USDT_KRW, FEE = 1354.0, 0.5


class World:
    def __init__(self, krw=0.0, usdt=0.0, withdraw="ok", arrives=True, own="ADDR"):
        self.krw, self.uusdt, self.usdt = krw, 0.0, usdt
        self.withdraw, self.arrives, self.own = withdraw, arrives, own
        self.sent = 0
        self.spent = 0.0  # KRW value of BTC/XRP bought


class Up:
    make_identifier = staticmethod(lambda p: p)

    def __init__(self, w):
        self.w = w

    def available_balance(self, c):
        return {"KRW": self.w.krw, "USDT": self.w.uusdt}.get(c, 0.0)

    def place_market_buy(self, market, krw, identifier=None):
        assert krw * 1.0005 <= self.w.krw
        self.w.krw -= krw * 1.0005
        if market == "KRW-USDT":
            self.w.uusdt += krw / USDT_KRW
        else:
            self.w.spent += krw
        return {"uuid": "1"}

    def place_market_sell(self, market, qty, identifier=None):
        self.w.uusdt -= qty
        self.w.krw += qty * USDT_KRW * 0.9995
        return {"uuid": "2"}

    def wait_order(self, **_):
        return {}

    def withdraw_coin(self, *, currency, amount, address, net_type):
        assert (currency, address, net_type) == ("USDT", "ADDR", "TRX")
        self.w.sent += 1
        if self.w.withdraw == "refused":
            req = httpx.Request("POST", "https://x")
            raise httpx.HTTPStatusError("no", request=req, response=httpx.Response(400, request=req))
        assert amount + FEE <= self.w.uusdt + 1e-6
        self.w.uusdt -= amount + FEE
        if self.w.arrives:
            self.w.usdt += amount
        if self.w.withdraw == "timeout":
            raise httpx.ReadTimeout("t")

    def close(self):
        pass


class Bg:
    def __init__(self, w):
        self.w = w

    def spot_available(self, c):
        return {"USDT": self.w.usdt}.get(c, 0.0)

    def deposit_address(self, coin, chain):
        assert (coin, chain) == ("USDT", "TRC20")
        return {"address": self.w.own}

    def place_order(self, *, category, symbol, side, order_type, qty):
        assert side == "buy" and symbol in ("BTCUSDT", "XRPUSDT")
        usd = float(qty) * 100.0
        assert usd <= self.w.usdt
        self.w.usdt -= usd
        self.w.spent += usd * USDT_KRW
        return {"orderId": "3"}

    def close(self):
        pass


class Note:
    def __init__(self):
        self.sent = []

    def send(self, text):
        self.sent.append(text)
        return True


@pytest.fixture
def run(monkeypatch, tmp_path):
    for k in ("UPBIT_ACCESS_KEY", "UPBIT_SECRET_KEY", "BITGET_API_KEY", "BITGET_SECRET_KEY"):
        monkeypatch.setenv(k, "x")
    monkeypatch.setenv("TRANSFER_WHITELIST_BITGET_USDT", "ADDR")
    monkeypatch.setattr(dca.time, "sleep", lambda *_: None)
    monkeypatch.setattr(dca_bridge, "WAIT_SEC", 0)
    monkeypatch.setattr(dca_bridge, "withdraw_chance", lambda up: {"fee": FEE, "min": 2.0, "can": True})
    monkeypatch.setattr(dca, "fetch_fng", lambda: 0)
    monkeypatch.setattr(dca, "usdt_krw", lambda: USDT_KRW)
    monkeypatch.setattr(dca, "price", lambda v, c: 100.0)
    monkeypatch.setattr(dca, "bitget_qty_precision", lambda c: 4)
    monkeypatch.setattr(dca, "report_text", lambda s: "")

    def go(w, day=1, bridge=True):
        monkeypatch.setattr(dca, "_upbit", lambda: Up(w))
        monkeypatch.setattr(dca, "_bitget", lambda: Bg(w))
        s = dca.Settings(100000, [("BTC", 0.7), ("XRP", 0.3)], ["upbit", "bitget"], 6, 14, 0, 12, True, {},
                         tmp_path / "s.json", bridge)
        n = Note()
        before = w.spent
        dca.run_slot(s, dca.datetime(2027, 1, day, 14, tzinfo=dca.KST), n)
        return w.spent - before, dca.load_state(s.state_path), n.sent[0]

    return go


def test_off_by_default_never_withdraws(run, monkeypatch):
    monkeypatch.delenv("DCA_BRIDGE", raising=False)
    assert dca.Settings.from_env().bridge is False
    w = World(krw=500000)
    spent, _, _ = run(w, bridge=False)
    assert w.sent == 0 and w.usdt == 0 and 99000 < spent <= 100000


def test_moves_and_buys_on_bitget(run):
    w = World(krw=500000)
    spent, st, _ = run(w)
    assert w.sent == 1 and st["bridge"] is None
    assert 96000 < spent <= 100000
    assert w.krw == pytest.approx(500000 - 100000 * 1.0005)
    assert all(k.startswith("bitget:") for k in st["totals"])


def test_enough_usdt_skips_transfer(run):
    w = World(krw=500000, usdt=200)
    spent, _, _ = run(w)
    assert w.sent == 0 and w.krw == 500000 and spent <= 100000


def test_refused_withdrawal_rolls_back_and_buys_on_upbit(run):
    w = World(krw=500000, withdraw="refused")
    spent, st, msg = run(w)
    assert w.uusdt == pytest.approx(0) and st["bridge"] is None
    assert 99000 < spent <= 100000 and "거절" in msg


def test_wrong_address_moves_nothing(run):
    w = World(krw=500000, own="OTHER")
    spent, _, _ = run(w)
    assert w.sent == 0 and w.uusdt == 0 and 99000 < spent <= 100000


def test_late_arrival_is_not_resent_and_is_used_next_week(run):
    w = World(krw=500000, usdt=10, arrives=False)
    spent, st, _ = run(w)
    assert spent == 0 and w.sent == 1 and st["bridge"]["stage"] == "sent"
    w.usdt += st["bridge"]["amount"]
    spent, st, _ = run(w, day=8)
    assert st["bridge"] is None and 96000 < spent <= 100000
    assert w.krw > 390000 and w.sent == 1  # did not pull another 100,000


def test_unclear_response_counts_as_sent(run):
    w = World(krw=500000, withdraw="timeout")
    spent, _, _ = run(w)
    assert w.sent == 1 and 96000 < spent <= 100000


def test_no_cash(run):
    w = World(krw=23)
    spent, _, _ = run(w)
    assert spent == 0 and w.sent == 0


def test_still_missing_next_week_leaves_bitget_alone(run):
    w = World(krw=500000, usdt=10, arrives=False)
    run(w)
    spent, st, msg = run(w, day=8)
    assert w.sent == 1 and w.usdt == 10 and st["bridge"]["stage"] == "sent"
    assert 99000 < spent <= 100000 and "확인 필요" in msg
