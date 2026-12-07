"""Weekly Fear & Greed DCA (적립식) bot — Upbit KRW + Bitget spot USDT.

Once per week (default Sunday 14:00 KST), for each exchange that holds cash:
  cash  = Upbit KRW balance / Bitget spot USDT balance
  buy   = MAX_KRW x Fear & Greed share (100/75/50/25/0 %), never more than cash
  split = COINS weights (default BTC 70%, XRP 30%)
No cash, no buy. Deposit any time; the next weekly run picks it up. Never sells.

Run:
  python -m bot.dca            # scheduler loop (container default)
  python -m bot.dca --status   # settings, balances, index, planned buys (no order)
  python -m bot.dca --now      # run a slot right now (once per day key)
"""
from __future__ import annotations

import argparse
import json
import logging
import math
import os
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import httpx

from bot.bitget_client import BitgetPrivate
from bot.telegram_notify import TelegramNotifier
from bot.upbit_client import UpbitPrivate

logger = logging.getLogger("dca")

KST = timezone(timedelta(hours=9))
FNG_URL = "https://api.alternative.me/fng/?limit=1"
LIVE_CONFIRM_WORD = "REAL_MONEY_OK"
BITGET_API = "https://api.bitget.com"

# (upper bound inclusive, multiplier, label)
FNG_TIERS: list[tuple[int, float, str]] = [
    (24, 2.0, "극단적 공포"),
    (44, 1.5, "공포"),
    (55, 1.0, "중립"),
    (74, 0.5, "탐욕"),
    (100, 0.0, "극단적 탐욕"),
]
FNG_FAIL_MULT = 1.0
WEEKDAY_KO = ["월", "화", "수", "목", "금", "토", "일"]

# venue -> quote currency, min order (quote), cash buffer for fee/slippage
VENUES: dict[str, dict[str, Any]] = {
    "upbit": {"name": "업비트", "quote": "KRW", "min": 5000.0, "buffer": 1.001},
    "bitget": {"name": "비트겟 현물", "quote": "USDT", "min": 5.0, "buffer": 1.01},
}


def tier_for(value: int) -> tuple[float, str]:
    for upper, mult, label in FNG_TIERS:
        if value <= upper:
            return mult, label
    return FNG_TIERS[-1][1], FNG_TIERS[-1][2]


def parse_coins(raw: str) -> list[tuple[str, float]]:
    out: list[tuple[str, float]] = []
    for part in raw.split(","):
        if ":" in part:
            coin, w = part.split(":", 1)
            out.append((coin.strip().upper(), float(w)))
    total = sum(w for _, w in out) or 1.0
    return [(c, w / total) for c, w in out]


@dataclass
class Settings:
    max_krw: float  # weekly cap per exchange = extreme-fear amount

    @property
    def base_krw(self) -> float:
        return self.max_krw / FNG_TIERS[0][1]

    coins: list[tuple[str, float]]
    venues: list[str]
    weekday: int  # Mon=0 .. Sun=6
    hour: int
    minute: int
    grace_hours: float
    live: bool
    paper_cash: dict[str, float]
    state_path: Path

    @classmethod
    def from_env(cls) -> "Settings":
        paper = os.getenv("DCA_PAPER", "true").strip().lower() not in {"false", "0", "no"}
        live = (not paper) and os.getenv("DCA_LIVE_CONFIRM", "").strip() == LIVE_CONFIRM_WORD
        default_state = "/app/data/dca_state.json" if live else "/app/data/dca_state.paper.json"
        venues = [v.strip() for v in os.getenv("DCA_VENUES", "upbit,bitget").split(",") if v.strip() in VENUES]
        return cls(
            max_krw=float(os.getenv("DCA_MAX_KRW", "50000")),
            coins=parse_coins(os.getenv("DCA_COINS", "BTC:0.7,XRP:0.3")),
            venues=venues,
            weekday=int(os.getenv("DCA_WEEKDAY", "6")),
            hour=int(os.getenv("DCA_HOUR", "14")),
            minute=int(os.getenv("DCA_MINUTE", "0")),
            grace_hours=float(os.getenv("DCA_GRACE_HOURS", "12")),
            live=live,
            paper_cash={
                "upbit": float(os.getenv("DCA_PAPER_KRW", "1200000")),
                "bitget": float(os.getenv("DCA_PAPER_USDT", "1000")),
            },
            state_path=Path(os.getenv("DCA_STATE_PATH", default_state)),
        )


def schedule_text(s: Settings) -> str:
    return f"매주 {WEEKDAY_KO[s.weekday]}요일 {s.hour:02d}:{s.minute:02d} (KST)"


def coins_text(s: Settings) -> str:
    return " · ".join(f"{c} {w * 100:g}%" for c, w in s.coins)


# --- state -----------------------------------------------------------------

def load_state(path: Path) -> dict[str, Any]:
    if path.exists():
        st = json.loads(path.read_text(encoding="utf-8"))
        st.setdefault("totals", {})
        st.setdefault("slots", {})
        return st
    return {"totals": {}, "slots": {}}


def save_state(path: Path, state: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def add_total(state: dict[str, Any], venue: str, coin: str, spent: float, qty: float) -> None:
    t = state["totals"].setdefault(f"{venue}:{coin}", {"spent": 0.0, "qty": 0.0})
    t["spent"] += spent
    t["qty"] += qty


# --- schedule --------------------------------------------------------------

def last_slot(s: Settings, now: datetime) -> datetime:
    days_back = (now.weekday() - s.weekday) % 7
    slot = (now - timedelta(days=days_back)).replace(hour=s.hour, minute=s.minute, second=0, microsecond=0)
    if slot > now:
        slot -= timedelta(days=7)
    return slot


def slot_key(slot: datetime) -> str:
    return slot.strftime("%Y-%m-%d")


# --- market data -----------------------------------------------------------

def fetch_fng() -> int | None:
    for attempt in range(3):
        try:
            with httpx.Client(timeout=15.0) as c:
                r = c.get(FNG_URL)
                r.raise_for_status()
                return int(r.json()["data"][0]["value"])
        except Exception as e:  # noqa: BLE001
            logger.warning("공포탐욕 지수 조회 실패 (%d/3): %s", attempt + 1, e)
            time.sleep(5)
    return None


def price(venue: str, coin: str) -> float:
    with httpx.Client(timeout=15.0) as c:
        if venue == "upbit":
            r = c.get("https://api.upbit.com/v1/ticker", params={"markets": f"KRW-{coin}"})
            r.raise_for_status()
            return float(r.json()[0]["trade_price"])
        r = c.get(f"{BITGET_API}/api/v3/market/tickers", params={"category": "SPOT", "symbol": f"{coin}USDT"})
        r.raise_for_status()
        return float(r.json()["data"][0]["lastPrice"])


def bitget_qty_precision(coin: str) -> int:
    with httpx.Client(timeout=15.0) as c:
        r = c.get(f"{BITGET_API}/api/v3/market/instruments", params={"category": "SPOT", "symbol": f"{coin}USDT"})
        r.raise_for_status()
        return int(r.json()["data"][0]["quantityPrecision"])


# --- exchanges -------------------------------------------------------------

def _upbit() -> UpbitPrivate:
    return UpbitPrivate(os.environ["UPBIT_ACCESS_KEY"], os.environ["UPBIT_SECRET_KEY"])


def _bitget() -> BitgetPrivate:
    return BitgetPrivate(
        os.environ["BITGET_API_KEY"], os.environ["BITGET_SECRET_KEY"], os.environ.get("BITGET_PASSPHRASE", "")
    )


def venue_ready(venue: str) -> bool:
    if venue == "upbit":
        return bool(os.getenv("UPBIT_ACCESS_KEY") and os.getenv("UPBIT_SECRET_KEY"))
    return bool(os.getenv("BITGET_API_KEY") and os.getenv("BITGET_SECRET_KEY"))


def balance(s: Settings, state: dict[str, Any], venue: str, currency: str) -> float:
    if not s.live:
        if currency != VENUES[venue]["quote"]:
            return 0.0
        spent = sum(t["spent"] for k, t in state["totals"].items() if k.startswith(venue + ":"))
        return max(0.0, s.paper_cash[venue] - spent)
    if venue == "upbit":
        c = _upbit()
        try:
            return c.available_balance(currency)
        finally:
            c.close()
    c = _bitget()
    try:
        return c.spot_available(currency)
    finally:
        c.close()


def buy(s: Settings, state: dict[str, Any], venue: str, coin: str, amount: float) -> dict[str, Any]:
    """Market-buy `amount` of quote currency worth of coin. Returns fill info."""
    quote = VENUES[venue]["quote"]
    if not s.live:
        p = price(venue, coin)
        return {"spent": amount, "qty": amount / p * (1 - 0.001), "price": p}
    before_q = balance(s, state, venue, quote)
    before_c = balance(s, state, venue, coin)
    if venue == "upbit":
        c = _upbit()
        try:
            order = c.place_market_buy(f"KRW-{coin}", amount, identifier=c.make_identifier("dca"))
            c.wait_order(uuid_str=order.get("uuid"), timeout_sec=20)
            oid = order.get("uuid")
        finally:
            c.close()
    else:
        p = price(venue, coin)
        prec = bitget_qty_precision(coin)
        qty = math.floor(amount / p * 10**prec) / 10**prec
        c = _bitget()
        try:
            order = c.place_order(category="SPOT", symbol=f"{coin}USDT", side="buy", order_type="market", qty=f"{qty:.{prec}f}")
            oid = order.get("orderId")
        finally:
            c.close()
    time.sleep(3)
    spent = before_q - balance(s, state, venue, quote)
    got = balance(s, state, venue, coin) - before_c
    return {"spent": spent, "qty": got, "order_id": oid, "price": spent / got if got else 0}


# --- planning --------------------------------------------------------------

def base_amount(s: Settings, venue: str) -> float:
    """Weekly base in the venue's quote currency (Bitget: KRW base converted at Upbit KRW-USDT)."""
    if VENUES[venue]["quote"] == "KRW":
        return s.base_krw
    with httpx.Client(timeout=15.0) as c:
        r = c.get("https://api.upbit.com/v1/ticker", params={"markets": "KRW-USDT"})
        r.raise_for_status()
        return s.base_krw / float(r.json()[0]["trade_price"])


def plan_venue(
    s: Settings, state: dict[str, Any], pool: float, venue: str, mult: float, base: float
) -> tuple[list[tuple[str, float]], dict[str, float]]:
    """Split this week's buy across coins.

    A coin share below the exchange minimum carries over to next week until it
    reaches the minimum. Short on cash: buy what fits, drop what doesn't (no backlog).
    Returns (orders, new carry per coin).
    """
    v = VENUES[venue]
    carry_all = state.setdefault("carry", {})
    budget = pool / v["buffer"]
    orders: list[tuple[str, float]] = []
    carry: dict[str, float] = {}
    for coin, w in s.coins:
        owed = float(carry_all.get(f"{venue}:{coin}", 0.0)) + base * mult * w
        if mult <= 0 or owed < v["min"]:
            carry[coin] = owed
            continue
        amt = min(owed, budget)
        amt = math.floor(amt) if v["quote"] == "KRW" else math.floor(amt * 100) / 100
        carry[coin] = 0.0
        if amt < v["min"]:
            continue
        orders.append((coin, amt))
        budget -= amt
    return orders, carry


def _fmt(v: float, quote: str) -> str:
    return f"{v:,.0f}원" if quote == "KRW" else f"{v:,.2f} USDT"


# --- run -------------------------------------------------------------------

def run_slot(s: Settings, slot: datetime, notifier: TelegramNotifier) -> None:
    state = load_state(s.state_path)
    key = slot_key(slot)
    if key in state["slots"]:
        logger.info("%s 회차는 이미 처리됨", key)
        return

    fng = fetch_fng()
    mult, label = (FNG_FAIL_MULT, "지수 조회 실패 → 기본 금액") if fng is None else tier_for(fng)
    mode = "실주문" if s.live else "모의"
    slot_rec: dict[str, Any] = {"at": datetime.now(KST).isoformat(timespec="seconds"), "fng": fng, "mult": mult, "orders": []}
    # Mark the slot first so a crash can never buy twice in one week.
    state["slots"][key] = {**slot_rec, "result": "pending"}
    save_state(s.state_path, state)

    lines = [f"[적립식 {mode}] {key}", f"공포탐욕 {fng if fng is not None else '-'} ({label}) → ×{mult:g}"]
    for venue in s.venues:
        if s.live and not venue_ready(venue):
            continue
        v = VENUES[venue]
        try:
            pool = balance(s, state, venue, v["quote"])
            plan, carry = plan_venue(s, state, pool, venue, mult, base_amount(s, venue))
            for coin, amt in carry.items():
                state["carry"][f"{venue}:{coin}"] = amt
            if not plan:
                if mult <= 0:
                    why = "극단적 탐욕 구간이라 쉼"
                elif any(carry.values()):
                    why = "최소 주문 금액까지 다음 주로 넘김"
                else:
                    why = f"잔고 부족 ({_fmt(pool, v['quote'])})"
                lines.append(f"{v['name']}: {why}")
                continue
            for coin, amt in plan:
                fill = buy(s, state, venue, coin, amt)
                add_total(state, venue, coin, fill["spent"], fill["qty"])
                slot_rec["orders"].append({"venue": venue, "coin": coin, "planned": amt, **fill})
                save_state(s.state_path, {**state, "slots": {**state["slots"], key: {**slot_rec, "result": "pending"}}})
                lines.append(f"{v['name']} {coin}: {_fmt(fill['spent'], v['quote'])} → {fill['qty']:.8g} {coin}")
        except Exception as e:  # noqa: BLE001
            logger.exception("%s 매수 실패", venue)
            slot_rec.setdefault("errors", []).append(f"{venue}: {e}")
            lines.append(f"{v['name']}: 오류 — {str(e)[:120]}")

    slot_rec["result"] = "done"
    state["slots"][key] = slot_rec
    save_state(s.state_path, state)
    for k, t in state["totals"].items():
        venue, coin = k.split(":")
        q = VENUES[venue]["quote"]
        avg = t["spent"] / t["qty"] if t["qty"] else 0
        lines.append(f"누적 {VENUES[venue]['name']} {coin}: {t['qty']:.8g} · {_fmt(t['spent'], q)} · 평균 {_fmt(avg, q)}")
    notifier.send("\n".join(lines))
    logger.info(" | ".join(lines))


def status_text(s: Settings) -> str:
    state = load_state(s.state_path)
    now = datetime.now(KST)
    fng = fetch_fng()
    mult, label = (FNG_FAIL_MULT, "지수 조회 실패") if fng is None else tier_for(fng)
    slot = last_slot(s, now)
    due = slot_key(slot) not in state["slots"] and now - slot < timedelta(hours=s.grace_hours)
    nxt = slot if due else slot + timedelta(days=7)
    los = [0] + [t[0] + 1 for t in FNG_TIERS[:-1]]
    tiers = "\n".join(
        f"  {lo}–{hi} {lab}: 상한의 {m / FNG_TIERS[0][1] * 100:g}% ({_fmt(s.base_krw * m, 'KRW')})" for (hi, m, lab), lo in zip(FNG_TIERS, los)
    )
    lines = [
        f"모드: {'실주문' if s.live else '모의'}",
        f"일정: {schedule_text(s)}",
        f"코인 비율: {coins_text(s)}",
        f"주간 상한: 거래소마다 {_fmt(s.max_krw, 'KRW')} (비트겟은 USDT 환산, 잔고가 모자라면 있는 만큼)",
        f"구간별 금액:\n{tiers}",
        f"지금 지수: {fng if fng is not None else '-'} ({label}) → ×{mult:g}",
    ]
    for venue in s.venues:
        v = VENUES[venue]
        if s.live and not venue_ready(venue):
            lines.append(f"{v['name']}: API 키 없음")
            continue
        try:
            pool = balance(s, state, venue, v["quote"])
        except Exception as e:  # noqa: BLE001
            lines.append(f"{v['name']}: 잔고 조회 실패 — {str(e)[:100]}")
            continue
        plan, _ = plan_venue(s, json.loads(json.dumps(state)), pool, venue, mult, base_amount(s, venue))
        plan_txt = ", ".join(f"{c} {_fmt(a, v['quote'])}" for c, a in plan) or "매수 없음"
        lines.append(f"{v['name']} 잔고 {_fmt(pool, v['quote'])} → 지금이라면 {plan_txt}")
    for k, t in state["totals"].items():
        venue, coin = k.split(":")
        lines.append(f"누적 {VENUES[venue]['name']} {coin}: {t['qty']:.8g} · {_fmt(t['spent'], VENUES[venue]['quote'])}")
    lines.append(f"다음 실행: {nxt.strftime('%Y-%m-%d %H:%M')}")
    return "\n".join(lines)


def loop(s: Settings, notifier: TelegramNotifier) -> None:
    try:
        notifier.send("[적립식] 봇 시작\n" + status_text(s))
    except Exception:  # noqa: BLE001
        logger.exception("시작 상태 조회 실패")
    while True:
        try:
            now = datetime.now(KST)
            slot = last_slot(s, now)
            if now - slot < timedelta(hours=s.grace_hours):
                run_slot(s, slot, notifier)
        except Exception:  # noqa: BLE001
            logger.exception("회차 실행 오류")
            notifier.send("[적립식] 오류 발생 — 로그 확인 필요")
            time.sleep(600)
        time.sleep(60)


def main() -> None:
    logging.basicConfig(
        level=os.getenv("LOG_LEVEL", "INFO"),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    logging.getLogger("httpx").setLevel(logging.WARNING)
    ap = argparse.ArgumentParser()
    ap.add_argument("--status", action="store_true")
    ap.add_argument("--now", action="store_true")
    args = ap.parse_args()

    s = Settings.from_env()
    notifier = TelegramNotifier(os.getenv("TELEGRAM_BOT_TOKEN", ""), os.getenv("TELEGRAM_CHAT_ID", ""))
    if args.status:
        print(status_text(s))
        return
    if args.now:
        run_slot(s, datetime.now(KST).replace(second=0, microsecond=0), notifier)
        return
    logger.info("시작: %s, %s, %s", "실주문" if s.live else "모의", schedule_text(s), coins_text(s))
    loop(s, notifier)


if __name__ == "__main__":
    main()
