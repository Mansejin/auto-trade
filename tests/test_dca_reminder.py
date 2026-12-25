"""Reminder the day before the weekly buy while cash is under 4 weeks of the cap. No network, no orders."""
from __future__ import annotations

from datetime import datetime

import pytest

from bot import dca

SAT = datetime(2026, 12, 26, 14, 0, tzinfo=dca.KST)


class Notifier:
    enabled = True

    def __init__(self, ok=True):
        self.ok, self.sent = ok, []

    def send(self, text):
        self.sent.append(text)
        return self.ok


@pytest.fixture
def env(monkeypatch, tmp_path):
    cash = {"upbit": 23.0, "bitget": 0.0}
    monkeypatch.setattr(dca, "fetch_fng", lambda: 15)
    monkeypatch.setattr(dca, "usdt_krw", lambda: 1348.0)
    monkeypatch.setattr(dca, "venue_ready", lambda v: True)
    monkeypatch.setattr(dca, "balance", lambda s, st, v, c: cash[v])
    monkeypatch.setattr(dca, "buy", lambda *a: pytest.fail("reminder must not order"))
    s = dca.Settings(100_000, [("BTC", 0.7), ("XRP", 0.3)], ["upbit", "bitget"], 6, 14, 0, 12, True, {}, tmp_path / "s.json")
    return s, cash


def test_sends_once_in_the_last_24h(env):
    s, _ = env
    n = Notifier()
    dca.remind_low_cash(s, SAT.replace(hour=13, minute=59), n)
    assert n.sent == []
    dca.remind_low_cash(s, SAT, n)
    dca.remind_low_cash(s, SAT.replace(hour=20), n)
    assert len(n.sent) == 1
    assert "12-27(일) 14:00" in n.sent[0] and "이번 주 예정: 85,000원" in n.sent[0] and "4주 치(400,000원)까지 400,000원 더 필요" in n.sent[0]
    assert dca.load_state(s.state_path)["slots"] == {}  # Sunday's buy still runs


@pytest.mark.parametrize("upbit,bitget,count", [(400_000, 0, 0), (399_000, 0, 1), (200_000, 150, 0)])
def test_enough_cash_is_quiet(env, upbit, bitget, count):
    s, cash = env
    cash.update(upbit=upbit, bitget=bitget)
    n = Notifier()
    dca.remind_low_cash(s, SAT, n)
    assert len(n.sent) == count


def test_retries_when_not_delivered(env):
    s, _ = env
    dca.remind_low_cash(s, SAT, Notifier(ok=False))
    n = Notifier()
    dca.remind_low_cash(s, SAT, n)
    assert len(n.sent) == 1
