# 월간 전략 감사 요약 (2027-01-01, 리뷰 대상: 2026-12)

## 1. 식별
- **ACTIVE_STRATEGY**: `kimchi-rich-preposition-skip-v1` (**변경 없음**)
- **`regime-engine.json` `current` 스냅샷**: `bear` @ `2026-07-27` (stale; `selected`는 `krw-btc-1h-ema-adx23-rsi55-sl3-tp45-m5-v6`)
- **`scripts/regime_select.py` 재계산 (`2026-12-31` 마감 일봉)**: **`transition`** (`close=66748000.0`, `sma50=72771260.0`, `sma200=94752340.0`, `adx=28.44`, `pdi=23.28`, `mdi=21.14`) → Policy C 선택: `strategies/regime-bull-trend-4h-v2.json` (백테스트 전용 선택기, LIVE 주문 없음)
- **이번 달 전략 수정 (한도 2건 준수, `n_trials=2`)**:
  - `v8` (`strategies/kimchi-rich-preposition-skip-v8.json`): 매수 조건 3을 레벨(`adx14.adx_pdi gte adx14.adx_mdi`) → 크로스(`cross_above`)로 1건 변경. 2026-12 미병합 PR의 `v6`와 동일 규칙이며, 12월에도 재진입 과매매가 남아 재검증함.
  - `v9` (`strategies/kimchi-rich-preposition-skip-v9.json`): 매도에서 `rsi14.rsi cross_below rsi14.rsi_signal` 조건을 제거하고 DI 매도만 유지 (12월 ACTIVE 청산 44회 중 `sell` 41회).
  - 참고 대조군 (신규 수정 0건): Policy C transition 선택 `strategies/regime-bull-trend-4h-v2.json`

## 2. 2026-12 달력월 toolkit stdout 인용 (`2026-12-01 ~ 2026-12-31 (UTC)`)

| 전략 | Benchmark | Total Return | CAGR | MDD | Sharpe (portfolio) | Trades | Win Rate (before fees) | Profit Factor (before fees) | SL / TP / sell / final_bar | Total Fees |
|------|-----------|--------------|------|-----|--------------------|--------|------------------------|-----------------------------|----------------------------|------------|
| `kimchi-rich-preposition-skip-v1` (ACTIVE) | -14.39% | -3.95% | -38.74% | -11.12% | -1.34 | 44 | 43% | 1.01 | 0 / 3 / 41 / 0 | 42,745 |
| `kimchi-rich-preposition-skip-v8` (Edit 1: DI cross) | -14.39% | -0.56% | -6.66% | -5.22% | -0.18 | 21 | 43% | 1.15 | 0 / 2 / 19 / 0 | 21,122 |
| `kimchi-rich-preposition-skip-v9` (Edit 2: drop RSI sell) | -14.39% | -0.69% | -8.12% | -12.14% | -0.06 | 27 | 33% | 1.11 | 1 / 4 / 22 / 0 | 26,583 |
| `regime-bull-trend-4h-v2` (Policy C transition, 4h) | -15.48% | -9.39% | -69.89% | -12.74% | -3.26 | 6 | 0% | 0.00 | 0 / 0 / 6 / 0 | 5,645 |

ACTIVE 12월 창: `trading bars: 721, warmup bars: 29`. Policy C 4h 창: `trading bars: 181, warmup bars: 20`. 타임프레임이 달라 Benchmark 수치도 다름.

## 3. 감사 게이트 결과 (`scripts/strategy_audit.py`)

기준선(`baseline`): `strategies/kimchi-rich-preposition-skip-v1.json`
- baseline 윈도우 수치: `primary` `-18.4417%` (n=282, MDD `-21.705%`, B&H `-26.3659%`) | `early_oos` `-20.4424%` (n=226, B&H `-19.8271%`) | `holdout` `-38.7513%` (n=258, B&H `37.9528%`) | `stress_shallow_bear` `-8.0127%` (n=83, B&H `-4.318%`) | `stress_deep_bear` `-8.3526%` (n=80, B&H `-25.845%`)

### A) `v8` vs `v1` (`n_trials=2`) → **`LIVE_OK_WITH_HUMAN`**
- 통과: G1(`primary trades=78 min=8`), G2(`holdout cand=-27.8721% base=-38.7513% underperform=-10.88pp`), G3(`early_oos cand=-13.3445% base=-20.4424% underperform=-7.10pp`), G4(`stress_shallow_bear cand=-0.3875% base=-8.0127%`), G5(`no complexity tax (buy=3 ind=2)`), G6(`primary |MDD| cand=9.6223% base=21.705% worse=-12.08pp`), G8(`n_trials=2 < threshold 200 — tight bar skipped`)
- 실패: 없음
- 참고 윈도우: `primary` `1.4437%` (n=78, MDD `-9.6223%`), `stress_deep_bear` `-0.2234%` (n=22, MDD `-4.8153%`)
- critiques (verbatim): `[]`

### B) `v9` vs `v1` (`n_trials=2`) → **`LIVE_OK_WITH_HUMAN`**
- 통과: G1(`primary trades=109 min=8`), G2(`holdout cand=-22.7077% base=-38.7513% underperform=-16.04pp`), G3(`early_oos cand=-10.826% base=-20.4424% underperform=-9.62pp`), G4(`stress_shallow_bear cand=3.3146% base=-8.0127%`), G5(`no complexity tax (buy=3 ind=2)`), G6(`primary |MDD| cand=13.6314% base=21.705% worse=-8.07pp`), G8(`n_trials=2 < threshold 200 — tight bar skipped`)
- 실패: 없음
- 참고 윈도우: `primary` `-5.7104%` (n=109, MDD `-13.6314%`), `early_oos` `-10.826%` (n=92), `holdout` `-22.7077%` (n=114), `stress_deep_bear` `-7.152%` (n=35)
- critiques (verbatim): `[]`

## 4. 낙관이 부적절한 이유 (감사팀 비판)
1. **약한 기준선(weak-baseline) 착시**: `v1` ConditionGroup 단독 성과가 `primary -18.4417%`, `early_oos -20.4424%`, `holdout -38.7513%`이므로 상대 게이트 통과는 절대 성과가 양호하다는 뜻이 아님. `v8`도 `early_oos -13.3445%`, `holdout -27.8721%`이고, `v9`는 `primary -5.7104%`로 여전히 음수임.
2. **상승장(holdout) 대규모 열위 (G7 벤치마크 정직성)**: `holdout` (`2024-11-03..2025-04-24`)에서 B&H가 `+37.9528%`일 때 `v1` `-38.7513%`, `v8` `-27.8721%`, `v9` `-22.7077%`. 어떤 후보에도 알파 지속성을 주장할 수 없음.
3. **12월 달력월도 손실**: ACTIVE `-3.95%`, `v8` `-0.56%`, `v9` `-0.69%`. `v8`/`v9`가 거래 횟수와 수수료를 줄였어도 12월 Total Return은 음수임. `v9` 12월 MDD `-12.14%`는 ACTIVE `-11.12%`보다 큼.
4. **현재 레짐 선택기의 12월 결과**: Policy C가 고른 `regime-bull-trend-4h-v2`는 12월 Total Return `-9.39%`, Trades `6`, Win Rate `0%`. 레짐 라벨이 `transition`으로 바뀌었다고 해서 해당 JSON을 LIVE로 올릴 근거가 되지 않음.
5. **고정 감사 윈도우 경과 및 외부 시그널 미배선**: `audit-policy.json` 윈도우는 `2026-07-26`에 끝나 최근 5개월이 게이트에 없음. `kimchi-rich-preposition-skip-v1`의 김치 프리미엄 스킵은 ConditionGroup JSON에 없음.
6. **`v8`는 2026-12 미병합 `v6` 재검증**: 동일 규칙이 지난달에도 게이트를 통과했으나 사람이 ACTIVE를 바꾸지 않았음. 12월 재검증만으로 승격 사유가 추가되지 않음.
7. **체결·비용 모델 한계**: 슬리피지, 호가 유동성, 부분체결은 백테스트에 반영되지 않음.

## 5. 명시적 판정
- **스크립트 공식 판정 (`scripts/strategy_audit.py`)**: `v8`=`LIVE_OK_WITH_HUMAN`, `v9`=`LIVE_OK_WITH_HUMAN` (`critiques=[]`)
- **감사팀 운영 판정 (보수 유지 / HOLD 지향)**:
  - **`strategies/ACTIVE_STRATEGY`는 `kimchi-rich-preposition-skip-v1`로 유지** (자동 변경하지 않음).
  - `v8`/`v9`는 상대 게이트를 통과했으나 holdout·early_oos·12월이 모두 손실이거나 벤치마크에 크게 뒤지므로 **연구 후보 JSON으로만 보관**.
  - 현재 일봉 레짐 `transition`의 Policy C 선택 `regime-bull-trend-4h-v2`는 12월 Win Rate `0%`이므로 자동 전환하지 않음.
- **원격 봇 `STRATEGY_PATH` / SSH 배포**: **미실행**
- **`daytrade-bb-rsi-div` 10분 자동화 브랜치/작업**: **미접촉**

## 6. 산출물
- `strategies/kimchi-rich-preposition-skip-v8.json`
- `strategies/kimchi-rich-preposition-skip-v9.json`
- `reports/audit/202701-kimchi-v8-vs-v1-audit.json`
- `reports/audit/202701-kimchi-v9-vs-v1-audit.json`
- `reports/audit/202701-summary.md`
- `reports/regime-current.json`

## Disclaimer
> 슬리피지, 호가창 유동성, 부분 체결은 반영되지 않으며 다음 캔들 시가에 전량 체결로 가정합니다.

> 백테스트 결과는 과거 데이터를 기초로 한 것이며, 장래 또는 실제 거래에서 동일하거나 유사한 투자 성과로 이어질 것임을 보장하지 않습니다.

- `upbit-strategy-toolkit`은 백테스트 전용 도구이며 LIVE 거래를 지원하지 않습니다. 본 문서는 투자 조언이 아닙니다.
