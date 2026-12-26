"""E1 주머니의 AI 판단. 주 1회 기술·심리 숫자를 Gemini 에 주고 BTC·ETH 목표 비중을 받는다.

  - 가벼운 모델부터 묻고, 확신이 낮거나 답이 깨졌을 때만 위 모델로 올린다. 한 번 판단에 모델마다 한 번씩만 부른다
  - 끝까지 확신이 낮으면 None 을 돌려준다. 그때는 지금 비중을 그대로 둔다
  - 판단 기준은 bot/e1_skill.md 에 있다. 검증 결과가 바뀌면 그 문서만 고친다
  - 커뮤니티 글 원문은 보내지 않는다. 우리가 센 숫자만 보낸다(글 속 문장이 판단을 조종하지 못하게)

  - 석 달마다 판단 기록을 채점해 교훈(e1_lessons.json)을 고쳐 쓰고, 다음 판단부터 스킬 뒤에 붙인다

  python -m bot.e1_ai         지금 자료로 한 번 판단해 출력(주문·기록 없음, API 요금 발생)
"""
from __future__ import annotations

import csv
import io
import json
import logging
import os
import statistics
import sys
import time
import zipfile
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import httpx

from bot.upbit_client import UpbitPublic

logger = logging.getLogger("e1.ai")

URL = "https://generativelanguage.googleapis.com/v1beta/interactions"
COINS = ("BTC", "ETH")
SKILL = Path(__file__).with_name("e1_skill.md")
STEPS = [0, 25, 50, 75, 100]
MIN_CONFIDENCE = 60  # 모델이 스스로 매긴 값이라 거친 기준이다
SCHEMA = {
    "type": "object",
    "properties": {
        "btc": {"type": "integer", "enum": STEPS, "description": "E1 돈 중 BTC 목표 비중(%)"},
        "eth": {"type": "integer", "enum": STEPS, "description": "E1 돈 중 ETH 목표 비중(%). btc 와 합쳐 100 이하"},
        "confidence": {"type": "integer", "minimum": 0, "maximum": 100},
        "reason": {"type": "string", "description": "근거가 된 숫자를 넣은 한국어 두 문장 이내"},
        "risk": {"type": "string", "description": "이 판단이 틀릴 수 있는 까닭, 한국어 한 문장"},
    },
    "required": ["btc", "eth", "confidence", "reason", "risk"],
    "additionalProperties": False,
}
PROMPT = """너는 업비트 원화 현물 BTC·ETH 만 다루는 작은 실험 계좌의 운용 판단을 맡았다.
다음 판단은 일주일 뒤다. 아래 숫자만 보고 앞으로 일주일의 목표 비중을 정하라. 나머지는 현금이다.

- 공매도와 빌린 돈은 없다. 비중을 바꿀 때마다 거래대금의 약 0.1%가 비용으로 나간다
- <skill> 은 우리가 검증한 판단 기준이다. 순서대로 따르고, 기술 자료와 심리 자료를 빠짐없이 훑어라
- 근거가 뚜렷하지 않으면 지금 비중을 유지하라. 숫자에 없는 뉴스나 사실을 지어내지 마라
- null 은 자료가 없다는 뜻이다. 추측해 채우지 마라
- confidence 는 이 비중이 지금 비중보다 나을 확률(%)이다. 신호가 서로 엇갈리면 낮게 적어라
"""


# --- 자료 -------------------------------------------------------------------

def pct(h: list[float | None]) -> int | None:
    """마지막 값이 그 앞 값들 중 몇 %보다 큰가. 앞 값이 72개가 안 되면 None."""
    before = [x for x in h[:-1] if x is not None]
    return round(100 * sum(x < h[-1] for x in before) / len(before)) if h[-1] is not None and len(before) >= 72 else None


def day_ls(coin: str, d: str) -> float | None:
    """d일(UTC) 마지막 개미 롱숏 비율. 23시 이후 값이 없으면 None. 최근 28일은 API, 그 전은 자료실."""
    sym = f"{coin}USDT"
    if (datetime.now(timezone.utc).date() - date.fromisoformat(d)).days > 28:
        z = httpx.get(f"https://data.binance.vision/data/futures/um/daily/metrics/{sym}/{sym}-metrics-{d}.zip", timeout=30.0)
        if z.status_code == 404:
            return None
        z.raise_for_status()
        with zipfile.ZipFile(io.BytesIO(z.content)) as f:
            v = {x["create_time"]: float(x["count_long_short_ratio"] or 0) for x in csv.DictReader(io.StringIO(f.read(f.namelist()[0]).decode("utf-8")))}
    else:
        t0 = int(datetime.fromisoformat(d).replace(tzinfo=timezone.utc).timestamp() * 1000)
        v = {datetime.fromtimestamp(x["timestamp"] / 1000, timezone.utc).strftime("%Y-%m-%d %H:%M:%S"): float(x["longShortRatio"])
             for x in get("https://fapi.binance.com/futures/data/globalLongShortAccountRatio", symbol=sym, period="5m", limit=500, startTime=t0, endTime=t0 + 86_399_999)}
    v = {t: x for t, x in v.items() if x > 0 and t.startswith(d)}
    return v[max(v)] if v and max(v)[11:] >= "23:00" else None


def ls_percentiles(coin: str) -> list[int | None]:
    """어제까지 7일의 90일 백분위. 받은 값은 상태 폴더에 남겨 다음 주에는 새 날만 받는다."""
    path = beside("e1_ls.json")
    cache = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    got = cache.setdefault(coin, {})
    today = datetime.now(timezone.utc).date()
    days = [(today - timedelta(n)).isoformat() for n in range(97, 0, -1)]
    for d in days:
        if got.get(d) is None:
            got[d] = day_ls(coin, d)
    cache[coin] = {d: got[d] for d in days}
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(cache), encoding="utf-8")
    h = [got[d] for d in days]
    return [pct(h[i - 90:i + 1]) for i in range(90, 97)]


def kimchi() -> dict[str, float]:
    """업비트 BTC 원화가가 해외 달러가 × 환율보다 몇 % 비싼가. 환율은 업비트 USDT 가 아니라 실제 환율."""
    fx = float(get("https://open.er-api.com/v6/latest/USD")["rates"]["KRW"])
    usd = float(get("https://api.binance.com/api/v3/ticker/price", symbol="BTCUSDT")["price"])
    t = {x["market"]: float(x["trade_price"]) for x in get("https://api.upbit.com/v1/ticker", markets="KRW-BTC,KRW-USDT")}
    return {"BTC%": round((t["KRW-BTC"] / usd / fx - 1) * 100, 2), "USDT%": round((t["KRW-USDT"] / fx - 1) * 100, 2)}


def technical(c: list[float], v: list[float]) -> dict[str, float | None]:
    """일봉 종가와 거래대금(오래된 것부터, 끝난 날까지만)."""
    chg = lambda n: round((c[-1] / c[-1 - n] - 1) * 100, 1) if len(c) > n else None
    ma = lambda n: round((c[-1] / (sum(c[-n:]) / n) - 1) * 100, 1) if len(c) >= n else None
    d = [b - a for a, b in zip(c[-15:], c[-14:])]
    up, down = sum(x for x in d if x > 0), -sum(x for x in d if x < 0)
    r = [b / a - 1 for a, b in zip(c[-21:], c[-20:])]
    return {"1일%": chg(1), "7일%": chg(7), "30일%": chg(30), "90일%": chg(90), "20일선 대비%": ma(20), "60일선 대비%": ma(60), "120일선 대비%": ma(120),
            "RSI14": round(100 * up / (up + down), 1) if up + down else 50.0, "20일 일변동성%": round(statistics.stdev(r) * 100, 2),
            "7일 수익률 90일 백분위%, 최근 7일": [pct([c[i] / c[i - 7] for i in range(len(c) - 90 - k, len(c) - k + 1)]) for k in range(7, 0, -1)] if len(c) > 104 else None,
            "최근 최고 종가 대비%": round((c[-1] / max(c) - 1) * 100, 1), "거래대금 7일/30일": round(sum(v[-7:]) / 7 / (sum(v[-30:]) / 30), 2)}


def get(url: str, **params: Any) -> Any:
    r = httpx.get(url, params=params, timeout=15.0)
    r.raise_for_status()
    return r.json()


def community() -> dict[str, Any] | None:
    """수집기(auto-trading/edge)의 최근 24시간 집계. 폴더가 없으면 None."""
    folder = os.getenv("E1_EDGE_DIR", "").strip()
    if not folder:
        return None
    if folder not in sys.path:
        sys.path.append(folder)
    import mood  # noqa: PLC0415
    files = sorted(p for p in (Path(folder) / "data").glob("20??-??-??.jsonl"))[-9:]  # 위키 조회는 앞 7일과 비교한다
    m = mood.analyze(mood.read_rows(files), mood.coin_finder([]), {})
    if m is None:
        return None
    pick = lambda w: w and {"강세어 비율": {g: x["share"] for g, x in w["words"].items()}, "글 수": w["posts"], "코인니스 투표 강세 비율": w["vote"]["share"]}
    at = {k: v for k, v in m["attention"].items() if k not in ("trending", "fng")}
    return {"기록 시간": m["hours"], "최근 24시간": pick(m["now"]), "그 전 24시간": pick(m["prev"]), "선물": m["futures"], "관심": at,
            "업비트 유의·주의 종목 수": [len(m["upbit"][k] or []) for k in ("warn", "caution")]}


def gather(weights: dict[str, int]) -> dict[str, Any]:
    """기술 자료를 못 받으면 오류를 내고, 심리 자료는 하나가 빠져도 null 로 두고 간다."""
    def soft(f: Any) -> Any:
        try:
            return f()
        except Exception as e:  # noqa: BLE001
            logger.warning("심리 자료 하나를 못 받음: %s", type(e).__name__)
            return None

    out: dict[str, Any] = {"지금 비중%": weights, "기술": {}, "심리": {}}
    pub, fapi = UpbitPublic(), "https://fapi.binance.com"
    try:
        for c in COINS:
            k = pub.candles(f"KRW-{c}", "1d", 200)[:-1]  # 오늘 봉은 아직 안 끝났다
            out["기술"][c] = technical([float(x["trade_price"]) for x in k], [float(x["candle_acc_trade_price"]) for x in k])
    finally:
        pub.close()
    for c in COINS:
        q = {"symbol": f"{c}USDT", "period": "1d", "limit": 30}
        oi = soft(lambda: [float(x["sumOpenInterest"]) for x in get(f"{fapi}/futures/data/openInterestHist", **q)])
        tk = soft(lambda: [float(x["buySellRatio"]) for x in get(f"{fapi}/futures/data/takerlongshortRatio", **q)])
        fd = soft(lambda: [float(x["fundingRate"]) for x in get(f"{fapi}/fapi/v1/fundingRate", symbol=f"{c}USDT", limit=21)])
        out["심리"][c] = {
            "개미 롱숏 90일 백분위%, 최근 7일": soft(lambda: ls_percentiles(c)),
            "미결제약정 7일%": round((oi[-1] / oi[-8] - 1) * 100, 1) if oi and len(oi) > 7 else None,
            "시장가 매수/매도 7일 평균": round(sum(tk[-7:]) / len(tk[-7:]), 3) if tk else None,
            "펀딩비 7일 평균%": round(sum(fd) / len(fd) * 100, 4) if fd else None}
    fng = soft(lambda: [int(x["value"]) for x in get("https://api.alternative.me/fng/", limit=30)["data"]])
    out["심리"]["공포탐욕"] = fng and {"오늘": fng[0], "7일 전": fng[7], "30일 평균": round(sum(fng) / len(fng))}
    out["심리"]["김치프리미엄"] = soft(kimchi)
    out["심리"]["수집기"] = soft(community)
    return out


# --- 판단 -------------------------------------------------------------------

def ladder() -> list[tuple[str, str]]:
    """'모델:생각 단계' 를 가벼운 것부터. 모델이 바뀌면 E1_MODELS 만 고친다."""
    text = os.getenv("E1_MODELS", "").strip() or "gemini-helium:low,gemini-4-neon:medium,gemini-4-carbon:medium"
    return [(m.strip(), lv.strip() or "medium") for m, _, lv in (x.partition(":") for x in text.split(","))]


def beside(name: str) -> Path:
    return Path(os.getenv("E1_STATE_PATH", "/app/data/e1_state.json")).with_name(name)


def lessons() -> list[str]:
    path = beside("e1_lessons.json")
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else []


def call(model: str, level: str, text: str, schema: dict[str, Any]) -> tuple[Any, int]:
    r = httpx.post(URL, timeout=180.0, headers={"x-goog-api-key": os.environ["GEMINI_API_KEY"], "Api-Revision": "2026-05-20"}, json={
        "model": model, "input": text, "store": False,
        "generation_config": {"thinking_level": level, "max_output_tokens": 8000},  # 생각까지 합친 상한
        "response_format": {"type": "text", "mime_type": "application/json", "schema": schema}})
    r.raise_for_status()
    body = r.json()
    if body.get("status") != "completed":
        raise ValueError(f"status {body.get('status')}")
    out = "".join(c.get("text") or "" for s in body["steps"] if s.get("type") == "model_output" for c in s.get("content") or [])
    return json.loads(out), int((body.get("usage") or {}).get("total_tokens") or 0)


def ask(model: str, level: str, data: dict[str, Any]) -> tuple[dict[str, Any], int]:
    learned = "\n".join(f"- {x}" for x in lessons()) or "- 아직 없음"
    d, tokens = call(model, level, f"{PROMPT}\n<skill>\n{SKILL.read_text(encoding='utf-8')}\n## 지난 석 달 점검에서 얻은 교훈 (위 내용과 부딪히면 위를 따른다)\n{learned}\n</skill>\n\n<data>\n{json.dumps(data, ensure_ascii=False)}\n</data>", SCHEMA)
    return valid(d), tokens


def valid(d: dict[str, Any]) -> dict[str, Any]:
    if type(d["btc"]) is not int or type(d["eth"]) is not int or d["btc"] not in STEPS or d["eth"] not in STEPS or d["btc"] + d["eth"] > 100:
        raise ValueError("비중이 규칙을 벗어남")
    if type(d["confidence"]) is not int or not 0 <= d["confidence"] <= 100:
        raise ValueError("확신 값이 규칙을 벗어남")
    return {"btc": d["btc"], "eth": d["eth"], "confidence": d["confidence"], "reason": str(d["reason"])[:400], "risk": str(d["risk"])[:200]}


def decide(data: dict[str, Any]) -> dict[str, Any]:
    """{'tries': [...], 'pick': 마지막 답 또는 None}. pick 이 None 이면 비중을 바꾸지 않는다."""
    tries: list[dict[str, Any]] = []
    for model, level in ladder():
        try:
            d, tokens = ask(model, level, data)
        except (httpx.HTTPError, ValueError, KeyError, TypeError) as e:
            why = f"HTTP {e.response.status_code}" if isinstance(e, httpx.HTTPStatusError) else type(e).__name__
            logger.warning("%s 판단 실패: %s", model, why)
            tries.append({"model": model, "error": why})
            continue
        tries.append({"model": model, "tokens": tokens, **d})
        if d["confidence"] >= MIN_CONFIDENCE:
            return {"tries": tries, "pick": tries[-1]}
    return {"tries": tries, "pick": None}


# --- 석 달 점검 ---------------------------------------------------------------

REVIEW_SCHEMA = {
    "type": "object",
    "properties": {
        "summary": {"type": "string", "description": "잘한 점과 못한 점, 한국어 세 문장 이내"},
        "lessons": {"type": "array", "maxItems": 5, "items": {"type": "string", "description": "다음 판단에서 지킬 것 한 문장. 근거가 된 주 수를 괄호로 적는다"}},
    },
    "required": ["summary", "lessons"],
    "additionalProperties": False,
}
REVIEW = """너는 작은 실험 계좌의 매매 일지를 석 달마다 점검한다. <score> 는 코드가 계산한 성적이고 <journal> 은 주별 판단과 그 뒤 일주일 결과다.
못한 판단에서 되풀이된 잘못을 찾아 <lessons> 를 고쳐 써라. 새 목록이 옛 목록을 통째로 대신한다.

- 석 달은 열세 주뿐이다. 한두 번 틀린 것은 운이다. 같은 잘못이 네 주 이상 나왔을 때만 교훈으로 적어라. 없으면 빈 목록이 맞다
- 옛 교훈도 이번 기록이 뒷받침하지 않으면 지워라
- <skill> 의 검증 결과를 뒤집는 교훈은 쓰지 마라. 특정 날짜나 가격에만 맞는 교훈도 쓰지 마라
- 결과가 나빴어도 근거가 옳았으면 잘못이 아니다. 결과가 좋았어도 스킬을 어겼으면 잘못이다
"""


def score(rows: list[dict[str, Any]]) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """주마다 고른 비중의 다음 주 수익(비용 전)을 비교 상대와 나란히 잰다. 마지막 주는 결과가 없어 뺀다."""
    weeks = []
    for a, b in zip(rows, rows[1:]):
        ret = {c: b["price"][c] / a["price"][c] - 1 for c in COINS}
        gain = lambda w: round(100 * sum(w[c] / 100 * ret[c] for c in COINS), 2)
        d, now = a["pick"], a["data"]["지금 비중%"]
        trend = {c: ((a["data"].get("기술", {}).get(c) or {}).get("7일 수익률 90일 백분위%, 최근 7일") or [None])[-1] for c in COINS}
        weeks.append({"날": a["t"][:10], "고른 비중": {"BTC": d["btc"], "ETH": d["eth"]} if d else now, "확신": d and d["confidence"], "근거": d and d["reason"],
                      "다음 주 코인 수익%": {c: round(100 * ret[c], 1) for c in COINS}, "판단 수익%": gain({"BTC": d["btc"], "ETH": d["eth"]} if d else now),
                      "반반 보유%": gain({"BTC": 50, "ETH": 50}), "추세 규칙만%": gain({c: 50 if (trend[c] or 0) >= 90 else 0 for c in COINS})})
    names = ("판단 수익%", "반반 보유%", "추세 규칙만%")
    total = {"주 수": len(weeks), **{f"합계 {n}": round(sum(w[n] for w in weeks), 2) for n in names},
             "손해 본 주": sum(w["판단 수익%"] < 0 for w in weeks), "유지한 주(확신 낮음)": sum(w["확신"] is None for w in weeks)}
    return total, weeks


def review(since: str) -> tuple[dict[str, Any], dict[str, Any]] | None:
    """since 뒤의 기록을 채점하고 교훈을 바꾼다. 여덟 주가 안 되면 None. 가장 높은 모델을 한 번만 부른다."""
    path = beside("e1_ai.jsonl")
    rows = [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()] if path.exists() else []
    rows = [x for x in rows if x["t"] >= since and any("btc" in t for t in x["tries"])]
    if len(rows) < 9:
        return None
    total, weeks = score(rows)
    old = lessons()
    model, level = ladder()[-1]
    d, _ = call(model, level, f"{REVIEW}\n<skill>\n{SKILL.read_text(encoding='utf-8')}\n</skill>\n<lessons>\n{json.dumps(old, ensure_ascii=False)}\n</lessons>\n"
                f"<score>\n{json.dumps(total, ensure_ascii=False)}\n</score>\n<journal>\n{json.dumps(weeks, ensure_ascii=False)}\n</journal>", REVIEW_SCHEMA)
    new = {"summary": str(d["summary"])[:600], "lessons": [str(x)[:300] for x in list(d["lessons"])[:5]]}
    with open(beside("e1_reviews.jsonl"), "a", encoding="utf-8") as fh:  # 옛 교훈까지 남겨 되돌릴 수 있게
        fh.write(json.dumps({"since": since, "model": model, "score": total, "old": old, **new}, ensure_ascii=False) + "\n")
    beside("e1_lessons.json").write_text(json.dumps(new["lessons"], ensure_ascii=False, indent=1), encoding="utf-8")
    return total, new


if __name__ == "__main__":
    logging.basicConfig(level="WARNING")
    t0 = time.time()
    g = gather({"BTC": 0, "ETH": 0})
    print(json.dumps(g, ensure_ascii=False, indent=1))
    print(json.dumps(decide(g), ensure_ascii=False, indent=1), f"{time.time() - t0:.0f}초")
