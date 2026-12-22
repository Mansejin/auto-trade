"""Optional step for the DCA bot: move Upbit KRW to Bitget so coins are bought there.

Upbit KRW -> buy TRX -> withdraw to the owner's Bitget address -> sell TRX for USDT.
Off unless DCA_BRIDGE=true. Every outcome leaves the money in one known place:
  - refused before sending (HTTP 4xx): TRX is sold back to KRW, coins are bought on Upbit
  - sent but late or unclear: nothing is re-sent or re-bought; the next run picks it up
"""
from __future__ import annotations

import logging
import math
import os
import time
from typing import Any, Callable

import httpx

logger = logging.getLogger("dca.bridge")

COIN = "TRX"
NET = "TRX"
MIN_KRW = 10_000.0  # below this the withdrawal fee is not worth it
WAIT_SEC = 30 * 60
POLL_SEC = 20


def whitelist_address() -> str:
    return (os.getenv("TRANSFER_WHITELIST_BITGET_TRX") or os.getenv("TRANSFER_WHITELIST_BITGET_USDT") or "").strip()


def withdraw_chance(up: Any) -> dict[str, Any]:
    """Upbit's fee, minimum and whether this key may withdraw TRX (read only)."""
    query = {"currency": COIN, "net_type": NET}
    resp = up._client.get("/v1/withdraws/chance", params=query, headers=up._auth_header(query))
    resp.raise_for_status()
    raw = resp.json()
    limit = raw.get("withdraw_limit") or {}
    return {
        "fee": float((raw.get("currency") or {}).get("withdraw_fee") or 0),
        "min": float(limit.get("minimum") or 0),
        "can": bool(limit.get("can_withdraw", True)),
    }


def check(up: Any, bg: Any) -> dict[str, Any]:
    """Everything that must hold before money moves. Raises RuntimeError with the reason."""
    addr = whitelist_address()
    if not addr:
        raise RuntimeError("비트겟 입금 주소가 설정에 없음")
    own = str(bg.deposit_address(COIN, NET).get("address") or "").strip()
    if own != addr:
        raise RuntimeError("설정된 주소가 내 비트겟 TRX 입금 주소와 다름")
    info = withdraw_chance(up)
    if not info["can"]:
        raise RuntimeError("업비트가 지금 TRX 출금을 막고 있음")
    return {**info, "address": addr}


def _sell_on_bitget(bg: Any, qty: float, precision: int) -> float:
    before = bg.spot_available("USDT")
    q = math.floor(qty * 10**precision) / 10**precision
    bg.place_order(category="SPOT", symbol=f"{COIN}USDT", side="sell", order_type="market", qty=f"{q:.{precision}f}")
    time.sleep(3)
    return bg.spot_available("USDT") - before


def _arrived(bg: Any, pend: dict[str, Any]) -> bool:
    return bg.spot_available(COIN) - pend["bitget_before"] >= pend["amount"] * 0.99


def _wait(bg: Any, pend: dict[str, Any]) -> bool:
    deadline = time.monotonic() + WAIT_SEC
    while True:
        try:
            if _arrived(bg, pend):
                return True
        except Exception as e:  # noqa: BLE001
            logger.warning("비트겟 입금 확인 실패, 재시도: %s", type(e).__name__)
        if time.monotonic() >= deadline:
            return False
        time.sleep(POLL_SEC)


def run(
    up: Any,
    bg: Any,
    state: dict[str, Any],
    save: Callable[[], None],
    *,
    target_krw: float,
    usdt_krw: float,
    trx_precision: int,
) -> tuple[list[str], list[str]]:
    """Return (message lines, exchanges allowed to buy this week)."""
    lines: list[str] = []
    pend = state.get("bridge")
    if pend:
        if pend["stage"] != "sent":
            return ["이체: 지난번에 산 TRX가 업비트에 남아 있을 수 있음. 확인 전까지 이체를 쉬고 업비트에서 매수"], ["upbit", "bitget"]
        if not _arrived(bg, pend):
            return [f"이체: 지난번에 보낸 {pend['amount']:g} TRX가 아직 비트겟에 없음. 확인 필요"], ["upbit", "bitget"]
        got = _sell_on_bitget(bg, pend["amount"], trx_precision)
        state["bridge"] = None
        save()
        lines.append(f"이체: 지난번에 보낸 TRX 도착 → {got:,.2f} USDT")

    need = target_krw - bg.spot_available("USDT") * usdt_krw
    spend = math.floor(min(need, up.available_balance("KRW") / 1.001))
    if spend < MIN_KRW:
        if need >= MIN_KRW:
            lines.append("이체: 업비트 원화가 1만 원보다 적어 쉼")
        # Small remainders are bought on Upbit only when nothing sits on Bitget.
        return lines, ["bitget"] if need < MIN_KRW else ["bitget", "upbit"]

    try:
        info = check(up, bg)
    except Exception as e:  # noqa: BLE001
        reason = str(e) if isinstance(e, RuntimeError) else type(e).__name__
        return [*lines, f"이체 안 함: {reason[:100]}. 업비트에서 매수"], ["upbit", "bitget"]

    trx_before = up.available_balance(COIN)
    state["bridge"] = {"stage": "buying", "krw": spend}
    save()
    order = up.place_market_buy(f"KRW-{COIN}", spend, identifier=up.make_identifier("dcabridge"))
    up.wait_order(uuid_str=order.get("uuid"), timeout_sec=20)
    time.sleep(2)
    bought = up.available_balance(COIN) - trx_before
    amount = math.floor((bought - info["fee"]) * 1e6) / 1e6

    refused = ""
    if amount <= 0 or amount < info["min"]:
        refused = "출금 최소 수량보다 적음"
    else:
        pend = {"stage": "sent", "amount": amount, "krw": spend, "bitget_before": bg.spot_available(COIN)}
        # Saved before the request: after a crash the bot must assume it was sent.
        state["bridge"] = pend
        save()
        try:
            up.withdraw_coin(currency=COIN, amount=amount, address=info["address"], net_type=NET)
        except httpx.HTTPStatusError as e:
            if e.response.status_code >= 500:
                logger.exception("출금 응답 불명확")
            else:
                refused = f"업비트가 출금을 거절함({e.response.status_code})"
        except httpx.HTTPError:
            logger.exception("출금 응답 불명확")

    if refused:
        state["bridge"] = {"stage": "rollback", "krw": spend}
        save()
        order = up.place_market_sell(f"KRW-{COIN}", bought, identifier=up.make_identifier("dcaback"))
        up.wait_order(uuid_str=order.get("uuid"), timeout_sec=20)
        state["bridge"] = None
        save()
        return [*lines, f"이체 안 함: {refused}. TRX를 원화로 되돌리고 업비트에서 매수"], ["upbit", "bitget"]

    if not _wait(bg, pend):
        lines.append(f"이체: {amount:g} TRX를 보냈지만 30분 안에 도착하지 않음. 다음 회차에 이어서 처리")
        return lines, ["bitget"]
    got = _sell_on_bitget(bg, amount, trx_precision)
    state["bridge"] = None
    save()
    lines.append(f"이체: 업비트 {spend:,.0f}원 → 비트겟 {got:,.2f} USDT")
    return lines, ["bitget"]
