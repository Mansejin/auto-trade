"""E1 주머니: 적립 봇과 돈이 섞이지 않는지, AI 가 자기 몫만 사고파는지. 네트워크와 실제 주문 없음."""
from __future__ import annotations

import json
from datetime import datetime, timedelta

import httpx
import pytest

from bot import dca, e1, e1_ai
from bot.upbit_client import UpbitPrivate

MON = datetime(2027, 1, 4, 10, 0, tzinfo=e1.KST)


class Up:
    """가짜 업비트. 가격 100원, 수수료 0.05%."""

    def __init__(self, krw=0.0):
        self.krw, self.coin, self.orders, self.deps, self.sent, self.fail = krw, 1e9, {}, [], [], False

    def available_balance(self, c):
        return self.krw if c == "KRW" else self.coin

    def key_expiry(self):
        return "2027-07-29T15:07:42+09:00"

    make_identifier = staticmethod(UpbitPrivate.make_identifier)

    def wait_order(self, **k):
        return {}

    def _send(self, m, side, qty, id_):
        self.sent.append((m[4:], side, qty))
        self.user(id_, side, m[4:], qty, "2027-01-04T09:30:01+09:00", id_)
        if self.fail:
            raise httpx.ReadTimeout("x")

    def place_market_buy(self, m, krw, identifier):
        self._send(m, "bid", krw / 100, identifier)

    def place_market_sell(self, m, v, identifier):
        self._send(m, "ask", v, identifier)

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
    e1.tick(s, st, up, MON.replace(month=12, day=28)); assert st["cash"] == 67_400 and st["deposits"]["late"]["e1"] == 0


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


def ai(monkeypatch, *answers):
    asked = []
    it = iter(answers)

    def ask(model, level, data):
        asked.append(model)
        a = next(it)
        if isinstance(a, Exception):
            raise a
        return e1_ai.valid({"reason": "r", "risk": "k", **a}), 10
    monkeypatch.setenv("GEMINI_API_KEY", "x"); monkeypatch.delenv("E1_MODELS", raising=False)
    monkeypatch.setattr(e1_ai, "ask", ask); monkeypatch.setattr(e1_ai, "gather", lambda w: {"지금 비중%": w})
    return asked


def test_escalates_only_when_unsure(monkeypatch):
    sure = {"btc": 50, "eth": 0, "confidence": 80}
    asked = ai(monkeypatch, sure)
    assert e1_ai.decide({})["pick"]["btc"] == 50 and asked == ["gemini-helium"]
    asked = ai(monkeypatch, {**sure, "confidence": 40}, {**sure, "eth": 75}, sure)  # 낮은 확신, 합계 125%, 정상
    assert e1_ai.decide({})["pick"]["model"] == "gemini-4-carbon" and len(asked) == 3
    ai(monkeypatch, *[{**sure, "confidence": 40}] * 3)
    assert e1_ai.decide({})["pick"] is None


def test_proposal_only_by_default(env, monkeypatch):
    s, st = env
    up = Up(1e6); st["cash"] = 100_000.0
    asked = ai(monkeypatch, *[{"btc": 100, "eth": 0, "confidence": 90}] * 2)
    assert not s.live and "제안" in e1.tick(s, st, up, MON)[0]
    e1.tick(s, st, up, MON.replace(hour=11)); e1.tick(s, st, up, MON.replace(day=5))
    assert up.sent == [] and len(asked) == 1  # 일주일에 한 번만 묻는다
    monkeypatch.setenv("E1_LIVE", "true"); assert not e1.Settings().live  # 확인 문구가 없으면 제안만


def test_live_trades_only_its_own_money(env, monkeypatch):
    s, st = env
    s.live = True
    up = Up(1e6); st["cash"] = 100_000.0; st["deposits"]["a"] = {"at": "", "amount": 5e5, "e1": 200_000}
    st["coins"]["BTC"].update(qty=1000.0, cost=100_000.0, bought="2027-01-02")
    ai(monkeypatch, {"btc": 0, "eth": 75, "confidence": 90})
    out = e1.tick(s, st, up, MON)
    assert [x[:2] for x in up.sent] == [("BTC", "ask"), ("ETH", "bid")] and up.sent[0][2] == 1000.0
    assert up.sent[1][2] * 100 <= 150_000 and st["coins"]["BTC"]["qty"] == 0 and 49_000 < st["cash"] < 51_000
    assert sum("AI" in x for x in out) == 2 and len((s.path.with_name("e1_ai.jsonl")).read_text(encoding="utf-8").splitlines()) == 1


def test_live_unclear_order_is_not_repeated(env, monkeypatch):
    s, st = env
    s.live = True; up = Up(1e6); up.fail = True; st["cash"] = 100_000.0
    ai(monkeypatch, *[{"btc": 100, "eth": 0, "confidence": 90}] * 2)
    e1.tick(s, st, up, MON)
    st = json.loads(s.path.read_text(encoding="utf-8")); e1.tick(s, st, up, MON.replace(minute=1))
    assert len(up.sent) == 1 and st["coins"]["BTC"]["qty"] == up.sent[0][2]


def test_live_no_buy_after_end(env, monkeypatch):
    s, st = env
    s.live = True; up = Up(1e6); st["cash"] = 100_000.0; s.end = "2027-01-03"
    ai(monkeypatch, {"btc": 100, "eth": 0, "confidence": 90})
    assert any("기간" in x for x in e1.tick(s, st, up, MON)) and up.sent == []


def test_blocked_api_is_asked_again_two_hours_later(env, monkeypatch):
    s, st = env
    s.live = True; up = Up(1e6); st["cash"] = 100_000.0
    asked = ai(monkeypatch, *[httpx.ConnectError("x")] * 3, {"btc": 50, "eth": 0, "confidence": 90})
    assert "다시" in e1.tick(s, st, up, MON)[0]
    e1.tick(s, st, up, MON.replace(hour=11)); assert len(asked) == 3
    e1.tick(s, st, up, MON.replace(hour=12)); e1.tick(s, st, up, MON.replace(hour=15))
    assert len(asked) == 4 and len(up.sent) == 1


def test_percentile_is_strict_and_needs_72_days():
    assert e1_ai.pct([float(i) for i in range(90)] + [9.0]) == 10
    assert e1_ai.pct([1.0] * 71 + [None] * 19 + [2.0]) is None and e1_ai.pct([1.0] * 90 + [None]) is None


def test_technical():
    t = e1_ai.technical([100.0 + i for i in range(150)], [1.0] * 150)
    assert t["RSI14"] == 100 and t["최근 최고 종가 대비%"] == 0 and t["1일%"] == 0.4 and t["거래대금 7일/30일"] == 1
    assert t["7일 수익률 90일 백분위%, 최근 7일"] == [0] * 7  # 오르는 속도가 줄기만 한다


def test_review_scores_by_code_and_replaces_lessons(env, monkeypatch):
    s, st = env
    up = Up()
    rows = [{"t": f"2027-02-{i + 1:02d}T09:30:00+09:00", "price": {"BTC": 100.0 * 1.1 ** i, "ETH": 100.0}, "data": {"지금 비중%": {"BTC": 0, "ETH": 0}},
             "tries": [{"btc": 50}], "pick": {"btc": 50, "eth": 0, "confidence": 70, "reason": "r"} if i else None} for i in range(10)]
    s.path.with_name("e1_ai.jsonl").write_text("\n".join(json.dumps(x) for x in rows), encoding="utf-8")
    seen = []
    monkeypatch.setattr(e1_ai, "call", lambda m, lv, text, schema: (seen.append((m, text)), ({"summary": "s", "lessons": [f"L{i}" for i in range(9)]}, 1))[1])
    assert e1.quarterly(s, st, MON.replace(month=2)) == [] and not seen
    out = e1.quarterly(s, st, MON.replace(month=4, day=12))
    assert "합계 판단 수익%: 40.0" in out[0] and "합계 반반 보유%: 45.0" in out[0] and seen[0][0] == "gemini-4-carbon"
    assert e1_ai.lessons() == ["L0", "L1", "L2", "L3", "L4"] and e1.quarterly(s, st, MON.replace(month=4, day=19)) == []
    seen.clear()
    monkeypatch.setattr(e1_ai, "valid", lambda d: d); e1_ai.ask("m", "low", {}); assert "- L4" in seen[0][1]


def test_key_expiry_warning(env):
    assert e1.key_expiry(Up(), MON) == [] and "18일" in e1.key_expiry(Up(), MON.replace(month=7, day=11))[0]


def test_dca_cap_follows_steady_deposits_not_lumps(env, monkeypatch):
    s, st = env
    now = datetime.now(e1.KST)
    dep = lambda days, amount: {"at": (now - timedelta(days=days)).isoformat(), "amount": amount, "e1": amount * 0.2}
    assert dca.auto_cap([dep(3, 72_000_000)], now) == 0  # 목돈 한 번
    assert dca.auto_cap([dep(d, 250_000) for d in range(1, 80, 7)], now) == 200_000  # 매주
    assert dca.auto_cap([dep(d, 1_000_000) for d in (5, 35, 65)], now) == 200_000  # 매달
    monkeypatch.setenv("E1_RESERVE_PATH", str(s.path)); monkeypatch.setenv("DCA_MAX_KRW", "100000")
    d = dca.Settings.from_env(); assert d.max_krw == 100_000
    for amount, cap in ((250_000, 200_000), (9_000_000, 300_000), (50_000, 100_000)):
        st["deposits"] = {str(i): dep(i, amount) for i in range(1, 80, 7)}; e1.save_state(s, st)
        assert d.max_krw == cap
    s.path.write_text("{", encoding="utf-8"); assert d.max_krw == 100_000
