"""Weekly Fear & Greed DCA (적립식) bot — Upbit KRW + Bitget spot USDT.

Once per week (default Sunday 14:00 KST), for each exchange that holds cash:
  cash  = Upbit KRW balance / Bitget spot USDT balance
  buy   = MAX_KRW (all exchanges together, Upbit first) x (100 - Fear & Greed index) %, never more than cash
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
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import httpx

from bot import dca_bridge, e1
from bot.bitget_client import BitgetPrivate
from bot.telegram_notify import TelegramNotifier

logger = logging.getLogger("dca")

KST = timezone(timedelta(hours=9))
FNG_URL = "https://api.alternative.me/fng/?limit=1"
LIVE_CONFIRM_WORD = "REAL_MONEY_OK"
BITGET_API = "https://api.bitget.com"

# Share of the weekly cap = (100 - index) %, 1 % steps. Labels are display only.
FNG_LABELS: list[tuple[int, str]] = [(24, "극단적 공포"), (44, "공포"), (55, "중립"), (74, "탐욕"), (100, "극단적 탐욕")]
FNG_FAIL_MULT = 0.5
WEEKDAY_KO = ["월", "화", "수", "목", "금", "토", "일"]

# venue -> quote currency, min order (quote), cash buffer for fee/slippage
VENUES: dict[str, dict[str, Any]] = {
    "upbit": {"name": "업비트", "quote": "KRW", "min": 5000.0, "buffer": 1.001},
    "bitget": {"name": "비트겟 현물", "quote": "USDT", "min": 5.0, "buffer": 1.01},
}


def tier_for(value: int) -> tuple[float, str]:
    """Return (share of weekly cap 0..1, label)."""
    value = max(0, min(100, value))
    label = next(lab for upper, lab in FNG_LABELS if value <= upper)
    return (100 - value) / 100, label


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
    base_krw: float  # lowest weekly cap across all exchanges together (index 0 amount)
    coins: list[tuple[str, float]]
    venues: list[str]
    weekday: int  # Mon=0 .. Sun=6
    hour: int
    minute: int
    grace_hours: float
    live: bool
    paper_cash: dict[str, float]
    state_path: Path
    bridge: bool = False  # move Upbit KRW to Bitget and buy there (bot/dca_bridge.py)

    @classmethod
    def from_env(cls) -> "Settings":
        paper = os.getenv("DCA_PAPER", "true").strip().lower() not in {"false", "0", "no"}
        live = (not paper) and os.getenv("DCA_LIVE_CONFIRM", "").strip() == LIVE_CONFIRM_WORD
        default_state = "/app/data/dca_state.json" if live else "/app/data/dca_state.paper.json"
        venues = [v.strip() for v in os.getenv("DCA_VENUES", "upbit,bitget").split(",") if v.strip() in VENUES]
        return cls(
            base_krw=float(os.getenv("DCA_MAX_KRW", "100000")),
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
            bridge=os.getenv("DCA_BRIDGE", "false").strip().lower() == "true",
        )

    @property
    def max_krw(self) -> float:
        """Weekly cap. Follows deposits up from base_krw, never past DCA_AUTO_MAX_KRW, never below base_krw."""
        path = os.getenv("E1_RESERVE_PATH", "").strip()
        try:
            deposits = json.loads(Path(path).read_text(encoding="utf-8"))["deposits"].values() if path else []
        except (OSError, ValueError, KeyError):
            return self.base_krw  # the balance check reads the same file and stops the buy
        return max(self.base_krw, min(auto_cap(deposits, datetime.now(KST)), float(os.getenv("DCA_AUTO_MAX_KRW", "300000"))))


def auto_cap(deposits: Any, now: datetime) -> float:
    """Weekly DCA money from deposits: middle one of the last three 28-day sums / 4, in 10,000 won steps.

    The middle one, so a single lump sum never moves it. Weekly and monthly depositors get the same result.
    """
    sums = [0.0, 0.0, 0.0]
    for d in deposits:
        i = (now - datetime.fromisoformat(d["at"])).days // 28
        if 0 <= i < 3:
            sums[i] += d["amount"] - d["e1"]
    return math.floor(sorted(sums)[1] / 4 / 10_000) * 10_000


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

def _upbit() -> e1.SharedUpbit:
    return e1.SharedUpbit(os.environ["UPBIT_ACCESS_KEY"], os.environ["UPBIT_SECRET_KEY"])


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

def week_budget(s: Settings, mult: float) -> dict[str, float]:
    """KRW left for this week, shared by all exchanges.

    target: this week's share (cap x index share) not yet assigned.
    cap: hard limit on this week's orders, carried-over amounts included.
    """
    return {"target": s.max_krw * mult, "cap": s.max_krw}


def plan_venue(
    s: Settings, state: dict[str, Any], pool: float, venue: str, week: dict[str, float]
) -> tuple[list[tuple[str, float]], dict[str, float]]:
    """Split what is left of this week's budget across coins on one exchange.

    Takes its part out of `week`, so the next exchange only gets the rest.
    A coin share below the exchange minimum carries over to next week until it
    reaches the minimum. Short on cash: buy what fits, drop what doesn't (no backlog).
    Returns (orders, new carry per coin), both in the exchange's quote currency.
    """
    v = VENUES[venue]
    coins = [c for c, _ in s.coins]
    cash = pool / v["buffer"]
    if cash < v["min"]:
        return [], {c: 0.0 for c in coins}
    rate = 1.0 if v["quote"] == "KRW" else usdt_krw()
    # A few won can be left from rounding on the previous exchange: not worth planning.
    target = week["target"] / rate if week["target"] >= 10 else 0.0
    budget = min(cash, week["cap"] / rate)
    old = {c: float(state.setdefault("carry", {}).get(f"{venue}:{c}", 0.0)) for c in coins}
    orders: list[tuple[str, float]] = []
    carry: dict[str, float] = {}
    for coin, w in s.coins:
        owed = old[coin] + target * w
        if owed < v["min"]:
            carry[coin] = owed
            continue
        amt = min(owed, budget)
        amt = math.floor(amt) if v["quote"] == "KRW" else math.floor(amt * 100) / 100
        carry[coin] = 0.0
        if amt < v["min"]:
            continue
        orders.append((coin, amt))
        budget -= amt
    ordered = sum(a for _, a in orders)
    used = ordered + sum(carry.values()) - sum(old.values())
    week["target"] = max(0.0, week["target"] - max(0.0, used) * rate)
    week["cap"] = max(0.0, week["cap"] - ordered * rate)
    return orders, carry


def _fmt(v: float, quote: str) -> str:
    return f"{v:,.0f}원" if quote == "KRW" else f"{v:,.2f} USDT"


# --- run -------------------------------------------------------------------

def run_bridge(s: Settings, state: dict[str, Any], key: str, target: float) -> tuple[list[str], list[str]]:
    """Move KRW to Bitget first. Returns (message lines, exchanges to buy on, in order)."""
    if not (s.bridge and s.live and target > 0 and venue_ready("upbit") and venue_ready("bitget")):
        return [], s.venues
    up, bg = _upbit(), _bitget()
    try:
        lines, venues = dca_bridge.run(
            up, bg, state, lambda: save_state(s.state_path, state),
            target_krw=target, usdt_krw=usdt_krw(),
        )
        return lines, [v for v in venues if v in s.venues]
    except Exception as e:  # noqa: BLE001
        logger.exception("%s 이체 실패", key)
        # Unknown state: buy nothing, so the weekly cap and the arrival check both hold.
        return [f"이체 오류: {type(e).__name__}. 이번 주는 쉼. 업비트와 비트겟 잔고 확인 필요"], []
    finally:
        up.close()
        bg.close()


def run_slot(s: Settings, slot: datetime, notifier: TelegramNotifier) -> None:
    state = load_state(s.state_path)
    key = slot_key(slot)
    if key in state["slots"]:
        logger.info("%s 회차는 이미 처리됨", key)
        return

    fng = fetch_fng()
    mult, label = (FNG_FAIL_MULT, "지수 조회 실패 → 상한의 50%") if fng is None else tier_for(fng)
    mode = "실주문" if s.live else "모의"
    slot_rec: dict[str, Any] = {"at": datetime.now(KST).isoformat(timespec="seconds"), "fng": fng, "mult": mult, "cap": s.max_krw, "orders": []}
    # Mark the slot first so a crash can never buy twice in one week.
    state["slots"][key] = {**slot_rec, "result": "pending"}
    save_state(s.state_path, state)

    lines = [f"[적립식 {mode}] {key}", f"공포탐욕 {fng if fng is not None else '-'} ({label}) → 상한 {_fmt(s.max_krw, 'KRW')}의 {mult * 100:.0f}%"]
    week = week_budget(s, mult)
    bridge_lines, venues = run_bridge(s, state, key, week["target"])
    lines += bridge_lines
    for venue in venues:
        if s.live and not venue_ready(venue):
            continue
        v = VENUES[venue]
        try:
            pool = balance(s, state, venue, v["quote"])
            left = week["target"]
            plan, carry = plan_venue(s, state, pool, venue, week)
            for coin, amt in carry.items():
                state.setdefault("carry", {})[f"{venue}:{coin}"] = amt
            if not plan:
                if mult <= 0:
                    why = "극단적 탐욕 구간이라 쉼"
                elif pool / v["buffer"] < v["min"]:
                    why = f"잔고 부족 ({_fmt(pool, v['quote'])})"
                elif left < 10:
                    why = "이번 주 금액을 다른 거래소에서 채움"
                else:
                    why = "최소 주문 금액까지 다음 주로 넘김"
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
    logger.info(" | ".join(lines))
    try:
        report = report_text(s)
    except Exception as e:  # noqa: BLE001
        logger.exception("현황 조회 실패")
        report = f"현황 조회 실패 — {str(e)[:120]}"
    notifier.send("\n".join(lines) + "\n\n" + report)


# --- report ----------------------------------------------------------------

def venue_balances(s: Settings, state: dict[str, Any], venue: str) -> dict[str, float]:
    """Quote cash + held coins (live: real exchange balances incl. locked)."""
    quote = VENUES[venue]["quote"]
    coins = [c for c, _ in s.coins]
    if not s.live:
        out = {quote: balance(s, state, venue, quote)}
        for c in coins:
            out[c] = float(state["totals"].get(f"{venue}:{c}", {}).get("qty", 0.0))
        return out
    out = {}
    if venue == "upbit":
        cl = _upbit()
        try:
            rows = cl.accounts()
        finally:
            cl.close()
        for r in rows:
            cur = str(r.get("currency", "")).upper()
            if cur in coins or cur == quote:
                out[cur] = float(r.get("balance") or 0) + (float(r.get("locked") or 0) if cur != quote else 0)
    else:
        cl = _bitget()
        try:
            rows = cl.account_assets().get("assets") or []
        finally:
            cl.close()
        for r in rows:
            cur = str(r.get("coin", "")).upper()
            if cur in coins:
                out[cur] = float(r.get("equity") or r.get("available") or 0)
            elif cur == quote:
                out[cur] = float(r.get("available") or 0)
    return {k: out.get(k, 0.0) for k in [quote, *coins]}


def usdt_krw() -> float:
    with httpx.Client(timeout=15.0) as c:
        r = c.get("https://api.upbit.com/v1/ticker", params={"markets": "KRW-USDT"})
        r.raise_for_status()
        return float(r.json()[0]["trade_price"])


def next_run(s: Settings, state: dict[str, Any], now: datetime) -> datetime:
    slot = last_slot(s, now)
    due = slot_key(slot) not in state["slots"] and now - slot < timedelta(hours=s.grace_hours)
    return slot if due else slot + timedelta(days=7)


def _pct(a: float, b: float) -> str:
    return f"{(a / b - 1) * 100:+.1f}%" if b else "-"


def report_text(s: Settings) -> str:
    """Full picture: index, next buy, cash, holdings, value, P&L, recent buys."""
    state = load_state(s.state_path)
    now = datetime.now(KST)
    fng = fetch_fng()
    mult, label = (FNG_FAIL_MULT, "지수 조회 실패") if fng is None else tier_for(fng)
    nxt = next_run(s, state, now)
    fx = usdt_krw()
    lines = [
        f"📊 적립식 현황 ({now.strftime('%m-%d %H:%M')}, {'실주문' if s.live else '모의'})",
        f"공포탐욕 {fng if fng is not None else '-'} ({label}) → 지금이라면 상한의 {mult * 100:.0f}%"
        f" ({_fmt(s.max_krw * mult, 'KRW')})",
        f"다음 매수: {nxt.strftime('%m-%d')}({WEEKDAY_KO[nxt.weekday()]}) {nxt.strftime('%H:%M')}",
    ]
    tot_value = tot_spent = tot_bot_value = tot_cash = 0.0
    week = week_budget(s, mult)
    for venue in s.venues:
        v = VENUES[venue]
        q = v["quote"]
        to_krw = 1.0 if q == "KRW" else fx
        lines.append("")
        if s.live and not venue_ready(venue):
            lines.append(f"[{v['name']}] API 키 없음")
            continue
        try:
            bals = venue_balances(s, state, venue)
        except Exception as e:  # noqa: BLE001
            lines.append(f"[{v['name']}] 잔고 조회 실패 — {str(e)[:100]}")
            continue
        cash = bals[q]
        tot_cash += cash * to_krw
        plan, _ = plan_venue(s, state, cash, venue, week)
        plan_txt = ", ".join(f"{c} {_fmt(a, q)}" for c, a in plan) or "없음"
        lines.append(f"[{v['name']}] 현금 {_fmt(cash, q)} · 이번 주 예정 {plan_txt}")
        for coin, _w in s.coins:
            qty = bals.get(coin, 0.0)
            t = state["totals"].get(f"{venue}:{coin}", {"spent": 0.0, "qty": 0.0})
            if qty <= 0 and t["qty"] <= 0:
                continue
            p = price(venue, coin)
            value = qty * p
            bot_value = t["qty"] * p
            tot_value += value * to_krw
            tot_spent += t["spent"] * to_krw
            tot_bot_value += bot_value * to_krw
            avg = t["spent"] / t["qty"] if t["qty"] else 0
            line = f" {coin} {qty:.8g} · 평가 {_fmt(value, q)}"
            if t["qty"]:
                line += f" · 매수 {_fmt(t['spent'], q)} · 평균 {_fmt(avg, q)} · {_pct(bot_value, t['spent'])}"
            lines.append(line)
    lines.append("")
    lines.append(
        f"합계(원화 환산, 1 USDT = {fx:,.0f}원): 코인 평가 {_fmt(tot_value, 'KRW')} · 현금 {_fmt(tot_cash, 'KRW')}"
    )
    if tot_spent:
        lines.append(
            f"봇 누적 매수 {_fmt(tot_spent, 'KRW')} → 평가 {_fmt(tot_bot_value, 'KRW')}"
            f" ({_fmt(tot_bot_value - tot_spent, 'KRW')}, {_pct(tot_bot_value, tot_spent)})"
        )
    recent = sorted(state["slots"].items())[-4:]
    if recent:
        lines.append("")
        lines.append("최근 회차")
        for k, rec in reversed(recent):
            orders = rec.get("orders") or []
            if orders:
                body = ", ".join(
                    f"{VENUES[o['venue']]['name']} {o['coin']} {_fmt(o['spent'], VENUES[o['venue']]['quote'])}"
                    for o in orders
                )
            else:
                body = "매수 없음"
            lines.append(f" {k[5:]} 지수 {rec.get('fng', '-')}: {body}")
    return "\n".join(lines)


# --- telegram commands -----------------------------------------------------

HELP_TEXT = "/status 적립 현황 (잔고·보유·수익률·최근 매수)\n/settings 적립 규칙·설정\n/e1 E1 실험 현황\n그 밖의 글은 Claude에게 전달"
STATUS_CMDS = {"/status", "/현황", "/적립", "/dca"}
SETTINGS_CMDS = {"/settings", "/설정"}


def relay_to_claude(s: Settings, msg: dict[str, Any]) -> str:
    """Queue a plain message for the Claude session (scripts/claude_telegram.py reads it)."""
    data = s.state_path.parent
    text = " ".join((msg.get("text") or msg.get("caption") or "").split())
    if not text:
        return "글로 된 메시지만 Claude에게 전달할 수 있습니다."
    ref = msg.get("reply_to_message") or {}
    rec = {
        "at": datetime.now(KST).strftime("%m-%d %H:%M"),
        "text": text,
        "reply_to": " ".join((ref.get("text") or ref.get("caption") or "").split())[:200],
    }
    with open(data / "claude_inbox.jsonl", "a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    beat = data / "claude_listener"
    if beat.exists() and time.time() - beat.stat().st_mtime < 120:
        return ""  # Claude answers itself; no receipt needed
    return "지금은 Claude가 듣고 있지 않습니다. PC에서 감시가 켜지면 이 메시지부터 확인합니다."


def command_loop(s: Settings, notifier: TelegramNotifier) -> None:
    """Long-poll Telegram for /status and /settings from the configured chat only."""
    if not notifier.enabled:
        return
    api = f"https://api.telegram.org/bot{notifier.token}"
    offset: int | None = None
    with httpx.Client(timeout=70.0) as c:
        try:
            c.post(
                f"{api}/setMyCommands",
                json={"commands": [
                    {"command": "status", "description": "적립 현황"},
                    {"command": "settings", "description": "적립 규칙·설정"},
                ]},
            )
            # Skip messages sent while the bot was down.
            r = c.get(f"{api}/getUpdates", params={"offset": -1, "timeout": 0})
            res = r.json().get("result") or []
            if res:
                offset = res[-1]["update_id"] + 1
        except Exception:  # noqa: BLE001
            logger.warning("텔레그램 명령 초기화 실패")
        while True:
            try:
                params: dict[str, Any] = {"timeout": 50, "allowed_updates": json.dumps(["message"])}
                if offset is not None:
                    params["offset"] = offset
                r = c.get(f"{api}/getUpdates", params=params)
                r.raise_for_status()
                for u in r.json().get("result") or []:
                    offset = u["update_id"] + 1
                    msg = u.get("message") or {}
                    if str((msg.get("chat") or {}).get("id")) != notifier.chat_id:
                        continue
                    text = (msg.get("text") or "").strip()
                    if not text.startswith("/"):
                        # Only the owner's private chat may instruct Claude.
                        if str((msg.get("from") or {}).get("id")) == notifier.chat_id:
                            if note := relay_to_claude(s, msg):
                                notifier.send(note)
                        continue
                    cmd = text.split()[0].split("@")[0].lower()
                    if cmd in STATUS_CMDS:
                        reply = report_text(s)
                    elif cmd in SETTINGS_CMDS:
                        reply = status_text(s)
                    elif cmd == "/e1":
                        reply = e1.report_file()
                    else:
                        reply = HELP_TEXT
                    notifier.send(reply)
            except Exception as e:  # noqa: BLE001
                logger.warning("텔레그램 명령 처리 실패: %s", str(e).replace(notifier.token, "***")[:200])
                time.sleep(15)


def status_text(s: Settings) -> str:
    state = load_state(s.state_path)
    now = datetime.now(KST)
    fng = fetch_fng()
    mult, label = (FNG_FAIL_MULT, "지수 조회 실패") if fng is None else tier_for(fng)
    slot = last_slot(s, now)
    due = slot_key(slot) not in state["slots"] and now - slot < timedelta(hours=s.grace_hours)
    nxt = slot if due else slot + timedelta(days=7)
    lines = [
        f"모드: {'실주문' if s.live else '모의'}",
        f"일정: {schedule_text(s)}",
        f"코인 비율: {coins_text(s)}",
        f"주간 상한: 두 거래소 합쳐서 {_fmt(s.max_krw, 'KRW')} (업비트 먼저, 모자란 만큼 비트겟)",
        "매수 비율: 상한의 (100 − 지수)% (지수 0 → 100%, 50 → 50%, 100 → 0%)",
        f"지금 지수: {fng if fng is not None else '-'} ({label}) → 상한의 {mult * 100:.0f}% ({_fmt(s.max_krw * mult, 'KRW')})",
    ]
    if s.bridge:
        lines.append("비트겟 이체: 켜짐 (아래 업비트 금액은 비트겟으로 옮겨 매수)")
    week = week_budget(s, mult)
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
        plan, _ = plan_venue(s, state, pool, venue, week)
        plan_txt = ", ".join(f"{c} {_fmt(a, v['quote'])}" for c, a in plan) or "매수 없음"
        lines.append(f"{v['name']} 잔고 {_fmt(pool, v['quote'])} → 지금이라면 {plan_txt}")
    for k, t in state["totals"].items():
        venue, coin = k.split(":")
        lines.append(f"누적 {VENUES[venue]['name']} {coin}: {t['qty']:.8g} · {_fmt(t['spent'], VENUES[venue]['quote'])}")
    lines.append(f"다음 실행: {nxt.strftime('%Y-%m-%d %H:%M')}")
    return "\n".join(lines)


LOW_CASH_WEEKS = 4  # remind while cash is below this many weeks of the full weekly cap


def low_cash_text(s: Settings, state: dict[str, Any], slot: datetime) -> str:
    """Reminder text when cash on all exchanges is below LOW_CASH_WEEKS of buys, else ""."""
    fng = fetch_fng()
    week = s.max_krw * (FNG_FAIL_MULT if fng is None else tier_for(fng)[0])
    need = s.max_krw * LOW_CASH_WEEKS
    cash = 0.0
    for venue in s.venues:
        if s.live and not venue_ready(venue):
            continue
        v = VENUES[venue]
        krw = balance(s, state, venue, v["quote"]) * (1.0 if v["quote"] == "KRW" else usdt_krw())
        cash += krw
    if cash >= need:
        return ""
    short = math.ceil((need - cash) / 1000) * 1000
    return (
        f"[적립식] 잔고가 {LOW_CASH_WEEKS}주 치보다 적습니다\n"
        f"다음 매수: {slot.strftime('%m-%d')}({WEEKDAY_KO[slot.weekday()]}) {slot.strftime('%H:%M')}\n"
        f"이번 주 예정: {_fmt(week, 'KRW')} (공포탐욕 {fng if fng is not None else '조회 실패'})\n"
        f"지금 잔고: {_fmt(cash, 'KRW')} · {LOW_CASH_WEEKS}주 치({_fmt(need, 'KRW')})까지 {_fmt(short, 'KRW')} 더 필요"
    )


def remind_low_cash(s: Settings, now: datetime, notifier: TelegramNotifier) -> None:
    """Once per slot, within 24 h before it. Reads balances only, never orders."""
    slot = last_slot(s, now) + timedelta(days=7)
    if not notifier.enabled or slot - now > timedelta(hours=24):
        return
    state = load_state(s.state_path)
    if state.get("cash_checked") == slot_key(slot):
        return
    text = low_cash_text(s, state, slot)
    if text and not notifier.send(text):
        return  # not delivered: try again next minute
    state["cash_checked"] = slot_key(slot)
    save_state(s.state_path, state)


def loop(s: Settings, notifier: TelegramNotifier) -> None:
    import threading  # noqa: PLC0415

    threading.Thread(target=command_loop, args=(s, notifier), daemon=True).start()
    notifier.send("[적립식] 봇 시작\n" + HELP_TEXT)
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
        try:
            remind_low_cash(s, datetime.now(KST), notifier)
        except Exception as e:  # noqa: BLE001
            logger.warning("잔고 알림 실패: %s", type(e).__name__)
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
    ap.add_argument("--report", action="store_true")
    ap.add_argument("--send", action="store_true", help="send stdin (UTF-8) to the Telegram chat")
    ap.add_argument("--bridge-check", action="store_true", help="read-only check for DCA_BRIDGE; moves nothing")
    args = ap.parse_args()

    s = Settings.from_env()
    notifier = TelegramNotifier(os.getenv("TELEGRAM_BOT_TOKEN", ""), os.getenv("TELEGRAM_CHAT_ID", ""))
    if args.send:
        text = sys.stdin.buffer.read().decode("utf-8").strip()
        if not text:
            sys.exit("empty message")
        parts = [text[i : i + 4000] for i in range(0, len(text), 4000)]
        sys.exit(0 if all(notifier.send(part) for part in parts) else 1)
    if args.bridge_check:
        up, bg = _upbit(), _bitget()
        try:
            info = dca_bridge.check(up, bg)
            print(f"이체 준비됨: 수수료 {info['fee']:g} USDT, 최소 {info['min']:g} USDT, 스위치 {'켜짐' if s.bridge else '꺼짐'}")
        except httpx.HTTPStatusError as e:
            sys.exit(f"이체 불가: HTTP {e.response.status_code} {e.request.url.path}")
        except Exception as e:  # noqa: BLE001
            sys.exit(f"이체 불가: {e}")
        return
    if args.status:
        print(status_text(s))
        return
    if args.report:
        print(report_text(s))
        return
    if args.now:
        run_slot(s, datetime.now(KST).replace(second=0, microsecond=0), notifier)
        return
    logger.info("시작: %s, %s, %s", "실주문" if s.live else "모의", schedule_text(s), coins_text(s))
    loop(s, notifier)


if __name__ == "__main__":
    main()
