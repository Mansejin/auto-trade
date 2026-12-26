"""E1 주머니: 직접 매매하는 돈을 적립 봇과 나누고, 오르면 알린다. **주문은 내지 않는다.**

  - 원화 입금이 확인될 때마다 E1_SHARE 만큼을 E1 몫으로 적는다. 나머지는 적립 봇 몫이다
  - 업비트 앱에서 직접 사고판 BTC·ETH 를 찾아 E1 장부에 옮긴다. 적립 봇이 산 것은 뺀다
  - 산 값보다 5% 오를 때마다 텔레그램으로 한 번 알린다
  - 적립 봇은 SharedUpbit 로 잔고를 읽어 E1 몫을 못 본다

  python -m bot.e1            반복 실행
  python -m bot.e1 --status   현황만 출력
"""
from __future__ import annotations

import argparse
import json
import logging
import math
import os
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import httpx

from bot.telegram_notify import TelegramNotifier
from bot.upbit_client import UpbitPrivate

logger = logging.getLogger("e1")

KST = timezone(timedelta(hours=9))
COINS = ("BTC", "ETH")
STEP = 5  # 산 값보다 5% 오를 때마다 알림 한 번


# --- 적립 봇과 나누기 ---------------------------------------------------------

def reserved(state: dict[str, Any]) -> dict[str, float]:
    return {"KRW": state["cash"], **{c: p["qty"] for c, p in state["coins"].items()}}


class SharedUpbit(UpbitPrivate):
    """적립 봇이 쓰는 업비트 연결. E1 몫을 뺀 잔고만 보인다.

    E1_RESERVE_PATH 가 있는데 파일을 못 읽으면 오류를 낸다. 적립 봇이 E1 돈을 쓰느니 그 주를 쉬는 편이 낫다.
    """

    def accounts(self) -> list[dict[str, Any]]:
        rows = super().accounts()
        path = os.getenv("E1_RESERVE_PATH", "").strip()
        if not path:
            return rows
        hold = reserved(json.loads(Path(path).read_text(encoding="utf-8")))
        return [{**r, "balance": str(max(0.0, float(r.get("balance") or 0) - hold.get(str(r.get("currency", "")).upper(), 0.0)))} for r in rows]


# --- 설정과 상태 -------------------------------------------------------------

class Settings:
    def __init__(self) -> None:
        self.share = float(os.getenv("E1_SHARE", "0.2"))
        if not 0 <= self.share <= 1:
            raise ValueError("E1_SHARE 는 0~1")
        self.end = os.getenv("E1_END", "2027-12-27")  # 이 날까지 들어온 입금만 나눈다
        self.path = Path(os.getenv("E1_STATE_PATH", "/app/data/e1_state.json"))
        self.dca_state = Path(os.getenv("DCA_STATE_PATH", "/app/data/dca_state.json"))
        self.dca = (int(os.getenv("DCA_WEEKDAY", "6")), int(os.getenv("DCA_HOUR", "14")) * 60 + int(os.getenv("DCA_MINUTE", "0")))


def load_state(s: Settings, now: datetime) -> dict[str, Any]:
    if s.path.exists():
        return json.loads(s.path.read_text(encoding="utf-8"))
    st = {"since": now.isoformat(timespec="seconds"), "cash": 0.0, "deposits": {}, "orders": [], "trades": [],
          "coins": {c: {"qty": 0.0, "cost": 0.0, "bought": None, "step": 0} for c in COINS}}
    save_state(s, st)
    return st


def save_state(s: Settings, st: dict[str, Any]) -> None:
    s.path.parent.mkdir(parents=True, exist_ok=True)
    tmp = s.path.with_suffix(".tmp")
    tmp.write_text(json.dumps(st, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(s.path)


def price(coin: str) -> float:
    with httpx.Client(timeout=15.0) as c:
        r = c.get("https://api.upbit.com/v1/ticker", params={"markets": f"KRW-{coin}"})
        r.raise_for_status()
        return float(r.json()[0]["trade_price"])


# --- 입금 나누기 -------------------------------------------------------------

def split_deposits(s: Settings, st: dict[str, Any], up: UpbitPrivate) -> list[str]:
    """시작한 뒤에 끝난 원화 입금마다 한 번씩 E1 몫을 뗀다. 시작 전에 있던 돈은 적립 봇 것이다."""
    lines = []
    for r in reversed(up.deposits("KRW")):
        done = r.get("done_at")
        if r.get("state") != "ACCEPTED" or not done or r["uuid"] in st["deposits"]:
            continue
        if datetime.fromisoformat(done) < datetime.fromisoformat(st["since"]) or done[:10] > s.end:
            continue
        amount = float(r["amount"])
        # 이미 쓴 돈을 E1 몫으로 적지 않는다
        take = max(0, min(math.floor(amount * s.share), math.floor(up.available_balance("KRW") - st["cash"])))
        st["cash"] += take
        st["deposits"][r["uuid"]] = {"at": done, "amount": amount, "e1": take}
        save_state(s, st)
        lines.append(f"입금 {amount:,.0f}원 → 적립 {amount - take:,.0f}원 · E1 {take:,.0f}원 (E1 현금 {st['cash']:,.0f}원)")
    return lines


# --- 직접 매매 기록 -----------------------------------------------------------

def dca_orders(s: Settings) -> set[str]:
    if not s.dca_state.exists():
        return set()
    slots = json.loads(s.dca_state.read_text(encoding="utf-8")).get("slots", {})
    return {o["order_id"] for r in slots.values() for o in r.get("orders") or [] if o.get("order_id")}


def book(st: dict[str, Any], coin: str, side: str, funds: float, fee: float, qty: float, day: str) -> list[str]:
    pot = st["coins"][coin]
    if side == "bid":
        spent = funds + fee
        over = spent - st["cash"]
        pot.update(qty=pot["qty"] + qty, cost=pot["cost"] + spent, bought=pot["bought"] or day, step=0)
        st["cash"] = max(0.0, -over)
        avg = pot["cost"] / pot["qty"]
        lines = [f"{coin} 직접 매수 확인: {spent:,.0f}원 · E1 보유 {pot['qty']:.8f} {coin} · 평균 {avg:,.0f}원"]
        if over > 1:
            lines.append(f"주의: E1 현금보다 {over:,.0f}원 더 썼습니다. 적립할 돈에서 나간 것입니다")
        return lines
    if pot["qty"] <= 0:
        return [f"주의: E1 보유가 없는데 {coin} {qty:.8f} 이 팔렸습니다. 적립한 코인에서 나간 것입니다"]
    mine = min(qty, pot["qty"])
    got, cost, left = (funds - fee) * mine / qty, pot["cost"] * mine / pot["qty"], pot["qty"] - mine
    st["cash"] += got
    st["trades"].append({"coin": coin, "in": pot["bought"], "out": day, "cost": round(cost), "got": round(got)})
    pot.update(qty=left, cost=pot["cost"] - cost)
    if left < 1e-8:
        pot.update(qty=0.0, cost=0.0, bought=None, step=0)
    lines = [f"{coin} 직접 매도 확인: {got:,.0f}원 (산 값 {cost:,.0f}원, {got - cost:+,.0f}원, {got / cost - 1:+.1%})"]
    if qty - mine > 1e-8:
        lines.append(f"주의: E1 수량보다 {qty - mine:.8f} {coin} 더 팔렸습니다. 적립한 코인에서 나간 것입니다")
    return lines


def find_orders(s: Settings, st: dict[str, Any], up: UpbitPrivate) -> list[str]:
    """시작한 뒤 앱에서 직접 낸 BTC·ETH 주문을 시간 순서로 장부에 옮긴다."""
    new = []
    for coin in COINS:
        for r in up.closed_orders(f"KRW-{coin}"):
            if r["uuid"] not in st["orders"] and float(r.get("executed_volume") or 0) > 0 \
                    and datetime.fromisoformat(r["created_at"]) >= datetime.fromisoformat(st["since"]):
                new.append((r["created_at"], coin, r["uuid"]))
    lines: list[str] = []
    dca = dca_orders(s) if new else set()
    for at, coin, uid in sorted(new):
        o = up.get_order(uuid_str=uid)
        if uid not in dca and not str(o.get("identifier") or "").startswith("dca"):
            funds = sum(float(t["funds"]) for t in o.get("trades") or [])
            lines += book(st, coin, o["side"], funds, float(o.get("paid_fee") or 0), float(o["executed_volume"]), at[:10])
        st["orders"] = [*st["orders"], uid][-500:]
        save_state(s, st)
    return lines


# --- 급등 알림 ---------------------------------------------------------------

def rise_alerts(s: Settings, st: dict[str, Any]) -> list[str]:
    """산 값(수수료 포함) 대비 오른 폭이 새 5% 구간에 닿으면 한 번 알린다. 여러 구간을 건너뛰면 가장 높은 것만."""
    lines = []
    for coin, pot in st["coins"].items():
        if pot["qty"] <= 0:
            continue
        px = price(coin)
        gain = pot["qty"] * px / pot["cost"] - 1
        step = math.floor(gain * 100 / STEP + 1e-9)
        if step > pot["step"]:
            pot["step"] = step
            save_state(s, st)
            lines.append(f"🚀 {coin} +{step * STEP}% 돌파 (지금 {gain:+.1%})\n현재가 {px:,.0f}원 · 이익 {pot['qty'] * px - pot['cost']:+,.0f}원\nE1 수량 {pot['qty']:.8f} {coin}")
    return lines


def tick(s: Settings, st: dict[str, Any], up: UpbitPrivate, now: datetime) -> list[str]:
    lines: list[str] = []
    minute = now.hour * 60 + now.minute
    # 적립 봇은 앞뒤 잔고 차이로 산 양을 잰다. 그동안 E1 몫을 바꾸지 않는다
    if not (now.weekday() == s.dca[0] and -10 <= minute - s.dca[1] < 40):
        lines += find_orders(s, st, up)
        if minute % 10 == 0:
            lines += split_deposits(s, st, up)
    return lines + rise_alerts(s, st)


# --- 현황 -------------------------------------------------------------------

def report(st: dict[str, Any]) -> str:
    lines = [f"[E1] {st['since'][:10]} 시작 · 입금에서 뗀 돈 {sum(x['e1'] for x in st['deposits'].values()):,.0f}원", f"현금 {st['cash']:,.0f}원"]
    total = st["cash"]
    for c, p in st["coins"].items():
        if p["qty"]:
            value = p["qty"] * price(c)
            total += value
            lines.append(f"{c} {p['qty']:.8f} · 평가 {value:,.0f}원 ({value / p['cost'] - 1:+.1%}, {p['bought']} 매수)")
    n = len(st["trades"])
    lines.append(f"합계 {total:,.0f}원 · 끝난 거래 {n}건" + (f", 거래당 {sum(t['got'] / t['cost'] - 1 for t in st['trades']) / n:+.2%}" if n else ""))
    return "\n".join(lines)


def report_file() -> str:
    path = os.getenv("E1_RESERVE_PATH", "").strip()
    return report(json.loads(Path(path).read_text(encoding="utf-8"))) if path else "E1이 켜져 있지 않습니다"


def main() -> None:
    logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"), format="%(asctime)s %(levelname)s %(name)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    ap = argparse.ArgumentParser()
    ap.add_argument("--status", action="store_true")
    s = Settings()
    if ap.parse_args().status:
        print(report(json.loads(s.path.read_text(encoding="utf-8"))) if s.path.exists() else "아직 시작하지 않았습니다")
        return
    notifier = TelegramNotifier(os.getenv("TELEGRAM_BOT_TOKEN", ""), os.getenv("TELEGRAM_CHAT_ID", ""))
    up = UpbitPrivate(os.environ["UPBIT_ACCESS_KEY"], os.environ["UPBIT_SECRET_KEY"])
    st = load_state(s, datetime.now(KST))
    logger.info("시작: 입금의 %.0f%%, %s까지", s.share * 100, s.end)
    failed = ""
    while True:
        try:
            lines = tick(s, st, up, datetime.now(KST))
            if lines:
                logger.info(" | ".join(lines))
                notifier.send("[E1]\n" + "\n".join(lines))
            failed = ""
        except Exception as e:  # noqa: BLE001
            why = f"{e.response.status_code} {e.request.url.path}" if isinstance(e, httpx.HTTPStatusError) else type(e).__name__
            logger.warning("오류: %s", why)
            # 잠깐 끊긴 것은 알리지 않는다. 같은 오류가 두 번 이어지면 한 번만 알린다
            if failed == why:
                hint = "\n업비트 API 키에 자산조회·주문조회·입금조회 권한이 있는지 확인하세요" if why[:3] in {"401", "403"} else ""
                notifier.send(f"[E1] 오류: {why}. 1분마다 다시 시도합니다{hint}")
                failed = why + " 알림"
            elif failed != why + " 알림":
                failed = why
        time.sleep(60)


if __name__ == "__main__":
    main()
