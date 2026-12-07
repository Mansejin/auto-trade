"""Weekly Fear & Greed DCA (적립식) bot for Upbit.

Buys once per week (default Sunday 14:00 KST). The amount is
TOTAL_BUDGET / BASE_DIVISOR, scaled by the crypto Fear & Greed index.
Never sells. Never spends more than the total budget.

Run:
  python -m bot.dca            # scheduler loop (container default)
  python -m bot.dca --status   # show settings, index, next buy (no order)
  python -m bot.dca --now      # run this week's slot immediately (respects once-per-week)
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

from bot.telegram_notify import TelegramNotifier
from bot.upbit_client import UpbitPrivate, UpbitPublic

logger = logging.getLogger("dca")

KST = timezone(timedelta(hours=9))
FNG_URL = "https://api.alternative.me/fng/?limit=1"
UPBIT_MIN_ORDER_KRW = 5000
UPBIT_FEE = 0.0005
LIVE_CONFIRM_WORD = "REAL_MONEY_OK"

# (upper bound inclusive, multiplier, label)
FNG_TIERS: list[tuple[int, float, str]] = [
    (24, 2.0, "극단적 공포"),
    (44, 1.5, "공포"),
    (55, 1.0, "중립"),
    (74, 0.5, "탐욕"),
    (100, 0.0, "극단적 탐욕"),
]
FNG_FAIL_MULT = 1.0


def tier_for(value: int) -> tuple[float, str]:
    for upper, mult, label in FNG_TIERS:
        if value <= upper:
            return mult, label
    return FNG_TIERS[-1][1], FNG_TIERS[-1][2]


@dataclass
class Settings:
    total_budget: int
    divisor: int
    market: str
    weekday: int  # Python weekday: Mon=0 .. Sun=6
    hour: int
    minute: int
    grace_hours: float
    live: bool
    state_path: Path

    @property
    def base_amount(self) -> int:
        return int(self.total_budget // self.divisor) if self.divisor > 0 else 0

    @classmethod
    def from_env(cls) -> "Settings":
        paper = os.getenv("DCA_PAPER", "true").strip().lower() not in {"false", "0", "no"}
        confirmed = os.getenv("DCA_LIVE_CONFIRM", "").strip() == LIVE_CONFIRM_WORD
        live = (not paper) and confirmed
        default_state = "/app/data/dca_state.json" if live else "/app/data/dca_state.paper.json"
        return cls(
            total_budget=int(float(os.getenv("DCA_TOTAL_BUDGET_KRW", "0") or 0)),
            divisor=int(os.getenv("DCA_BASE_DIVISOR", "24")),
            market=os.getenv("DCA_MARKET", "KRW-BTC").strip().upper(),
            weekday=int(os.getenv("DCA_WEEKDAY", "6")),
            hour=int(os.getenv("DCA_HOUR", "14")),
            minute=int(os.getenv("DCA_MINUTE", "0")),
            grace_hours=float(os.getenv("DCA_GRACE_HOURS", "12")),
            live=live,
            state_path=Path(os.getenv("DCA_STATE_PATH", default_state)),
        )


WEEKDAY_KO = ["월", "화", "수", "목", "금", "토", "일"]


def schedule_text(s: Settings) -> str:
    return f"매주 {WEEKDAY_KO[s.weekday]}요일 {s.hour:02d}:{s.minute:02d} (KST)"


# --- state -----------------------------------------------------------------

def load_state(path: Path) -> dict[str, Any]:
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    return {"spent_krw": 0, "coin_bought": 0.0, "slots": {}}


def save_state(path: Path, state: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


# --- schedule --------------------------------------------------------------

def last_slot(s: Settings, now: datetime) -> datetime:
    """Most recent scheduled time <= now (KST)."""
    days_back = (now.weekday() - s.weekday) % 7
    slot = (now - timedelta(days=days_back)).replace(hour=s.hour, minute=s.minute, second=0, microsecond=0)
    if slot > now:
        slot -= timedelta(days=7)
    return slot


def slot_key(slot: datetime) -> str:
    return slot.strftime("%Y-%m-%d")


# --- index -----------------------------------------------------------------

def fetch_fng() -> tuple[int | None, str]:
    for attempt in range(3):
        try:
            with httpx.Client(timeout=15.0) as c:
                r = c.get(FNG_URL)
                r.raise_for_status()
                row = r.json()["data"][0]
                return int(row["value"]), str(row.get("timestamp", ""))
        except Exception as e:  # noqa: BLE001
            logger.warning("공포탐욕 지수 조회 실패 (%d/3): %s", attempt + 1, e)
            time.sleep(5)
    return None, ""


def plan_amount(s: Settings, state: dict[str, Any], fng: int | None) -> tuple[int, float, str]:
    """Return (krw amount before balance cap, multiplier, tier label)."""
    if fng is None:
        mult, label = FNG_FAIL_MULT, "지수 조회 실패 → 기본 금액"
    else:
        mult, label = tier_for(fng)
    remaining = max(0, s.total_budget - int(state.get("spent_krw", 0)))
    # spent_krw includes the fee, so leave room for it within the budget.
    amount = min(int(math.floor(s.base_amount * mult)), int(math.floor(remaining / (1 + UPBIT_FEE))))
    return amount, mult, label


# --- run -------------------------------------------------------------------

def _krw(v: float) -> str:
    return f"{int(round(v)):,}원"


def run_slot(s: Settings, slot: datetime, notifier: TelegramNotifier) -> None:
    state = load_state(s.state_path)
    key = slot_key(slot)
    if key in state["slots"]:
        logger.info("%s 회차는 이미 처리됨: %s", key, state["slots"][key].get("result"))
        return

    fng, _ = fetch_fng()
    amount, mult, label = plan_amount(s, state, fng)
    mode = "실주문" if s.live else "모의"
    rec: dict[str, Any] = {
        "at": datetime.now(KST).isoformat(timespec="seconds"),
        "fng": fng,
        "tier": label,
        "mult": mult,
        "planned_krw": amount,
        "mode": mode,
    }

    if s.live:
        up = UpbitPrivate(os.environ["UPBIT_ACCESS_KEY"], os.environ["UPBIT_SECRET_KEY"])
        try:
            krw = up.available_balance("KRW")
        finally:
            up.close()
        cap = int(math.floor(krw / (1 + UPBIT_FEE)))
        if amount > cap:
            rec["balance_capped_from"] = amount
            amount = cap
        rec["krw_balance"] = krw

    if amount < UPBIT_MIN_ORDER_KRW:
        if mult == 0:
            reason = "극단적 탐욕 구간이라 이번 주는 쉼"
        elif s.total_budget - int(state.get("spent_krw", 0)) < UPBIT_MIN_ORDER_KRW:
            reason = "총 투자금 소진"
        elif s.live and rec.get("krw_balance", 0) < UPBIT_MIN_ORDER_KRW * (1 + UPBIT_FEE):
            reason = "원화 잔고 부족"
        else:
            reason = f"주문 금액 {_krw(amount)} < 최소 {_krw(UPBIT_MIN_ORDER_KRW)}"
        rec["result"] = "skip"
        rec["reason"] = reason
        state["slots"][key] = rec
        save_state(s.state_path, state)
        notifier.send(
            f"[적립식 {mode}] {key} 매수 안 함\n"
            f"공포탐욕 {fng if fng is not None else '-'} ({label})\n사유: {reason}"
        )
        logger.info("skip %s: %s", key, reason)
        return

    # Mark the slot before ordering so a crash can never cause a second buy this week.
    rec["result"] = "pending"
    state["slots"][key] = rec
    save_state(s.state_path, state)

    if s.live:
        up = UpbitPrivate(os.environ["UPBIT_ACCESS_KEY"], os.environ["UPBIT_SECRET_KEY"])
        try:
            ident = up.make_identifier("dca")
            order = up.place_market_buy(s.market, amount, identifier=ident)
            done = up.wait_order(uuid_str=order.get("uuid"), timeout_sec=20)
        finally:
            up.close()
        trades = done.get("trades") or []
        funds = sum(float(t.get("funds") or 0) for t in trades) or float(amount)
        volume = float(done.get("executed_volume") or 0)
        fee = float(done.get("paid_fee") or 0)
        rec.update(order_uuid=order.get("uuid"), state=done.get("state"), funds=funds, volume=volume, fee=fee)
    else:
        pub = UpbitPublic()
        try:
            price = float(pub.candles(s.market, "1m", 1)[-1]["trade_price"])
        finally:
            pub.close()
        funds = float(amount)
        volume = funds / price
        fee = funds * UPBIT_FEE
        rec.update(price=price, funds=funds, volume=volume, fee=fee)

    rec["result"] = "bought"
    state["spent_krw"] = int(state.get("spent_krw", 0)) + int(round(funds + fee))
    state["coin_bought"] = float(state.get("coin_bought", 0.0)) + volume
    state["slots"][key] = rec
    save_state(s.state_path, state)

    remaining = max(0, s.total_budget - state["spent_krw"])
    avg = state["spent_krw"] / state["coin_bought"] if state["coin_bought"] else 0
    coin = s.market.split("-")[-1]
    notifier.send(
        f"[적립식 {mode}] {key} 매수 완료\n"
        f"공포탐욕 {fng if fng is not None else '-'} ({label}) → ×{mult:g}\n"
        f"매수 {_krw(funds)} · {volume:.8f} {coin}\n"
        f"누적 {_krw(state['spent_krw'])} / {_krw(s.total_budget)} · 남은 {_krw(remaining)}\n"
        f"평균 단가 {_krw(avg)}"
    )
    logger.info("bought %s: %s KRW, %.8f %s", key, funds, volume, coin)


def status_text(s: Settings) -> str:
    state = load_state(s.state_path)
    now = datetime.now(KST)
    fng, _ = fetch_fng()
    amount, mult, label = plan_amount(s, state, fng)
    nxt = last_slot(s, now) + timedelta(days=7)
    cur_key = slot_key(last_slot(s, now))
    if cur_key not in state["slots"] and now - last_slot(s, now) < timedelta(hours=s.grace_hours):
        nxt = last_slot(s, now)
    tiers = "\n".join(
        f"  {lo}–{hi} {lab}: ×{m:g} ({_krw(s.base_amount * m)})"
        for (hi, m, lab), lo in zip(FNG_TIERS, [0] + [t[0] + 1 for t in FNG_TIERS[:-1]])
    )
    return (
        f"모드: {'실주문' if s.live else '모의'}\n"
        f"거래소·종목: 업비트 {s.market}\n"
        f"총 투자금: {_krw(s.total_budget)}\n"
        f"기본 매수: {_krw(s.base_amount)} (총액의 1/{s.divisor})\n"
        f"일정: {schedule_text(s)}\n"
        f"구간별 금액:\n{tiers}\n"
        f"누적 매수: {_krw(state.get('spent_krw', 0))} · {state.get('coin_bought', 0):.8f}\n"
        f"지금 지수: {fng if fng is not None else '-'} ({label}) → 이번 회차 예정 {_krw(amount)}\n"
        f"다음 실행: {nxt.strftime('%Y-%m-%d %H:%M')}\n"
        f"상태 파일: {s.state_path}"
    )


def loop(s: Settings, notifier: TelegramNotifier) -> None:
    notifier.send("[적립식] 봇 시작\n" + status_text(s))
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
    if s.total_budget <= 0 or s.base_amount < UPBIT_MIN_ORDER_KRW:
        msg = "DCA_TOTAL_BUDGET_KRW 미설정(또는 1회 금액이 5,000원 미만) — 대기"
        logger.warning(msg)
        if args.now:
            sys.exit(msg)
        while True:  # idle so the container stays up until configured
            time.sleep(3600)
    if args.now:
        run_slot(s, datetime.now(KST).replace(second=0, microsecond=0), notifier)
        return
    loop(s, notifier)


if __name__ == "__main__":
    main()
