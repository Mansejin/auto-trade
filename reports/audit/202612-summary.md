# 월간 전략 감사 요약 (2026-12-01, 리뷰 대상: 2026-11)

## 1. 식별
- **ACTIVE_STRATEGY**: `kimchi-rich-preposition-skip-v1` (**변경 없음**)
- **`regime-engine.json` `current` 스냅샷**: `bear` @ `2026-07-27` (stale; `selected`는 `krw-btc-1h-ema-adx23-rsi55-sl3-tp45-m5-v6`)
- **`scripts/regime_select.py` 재계산 (`2026-11-30` 마감 일봉)**: **`bear`** (`close=80235000.0`, `sma50=98642060.0`, `sma200=100974825.0`, `adx=48.19`, `pdi=9.57`, `mdi=33.82`) → Policy C 선택: `strategies/krw-btc-1h-ema-adx23-rsi55-sl3-tp45-m5-v6.json` (백테스트 전용 선택기, LIVE 주문 없음)
- **이번 달 전략 수정 (한도 2건 준수, `n_trials=2`)**:
  - `v6` (`strategies/kimchi-rich-preposition-skip-v6.json`): 매수 조건 3을 레벨(`adx14.adx_pdi gte adx14.adx_mdi`) → 크로스(`cross_above`)로 1건 변경 (매도 직후 즉시 재진입 수수료 소모 완화 가설)
  - `v7` (`strategies/kimchi-rich-preposition-skip-v7.json`): 매수 조건 1을 `rsi14.rsi lt 70` → `rsi14.rsi cross_above rsi14.rsi_signal`로 1건 변경
  - 참고 대조군 (신규 수정 0건, 기존 Policy C bear 전략): `strategies/krw-btc-1h-ema-adx23-rsi55-sl3-tp45-m5-v6.json` (2026-07 스윕 이력 반영해 `n_trials=4470`으로 보수 감사)

## 2. 2026-11 달력월 toolkit stdout 인용 (`2026-11-01 ~ 2026-11-30 (UTC)`, `trading bars: 692, warmup bars: 29`)

| 전략 | Benchmark | Total Return | CAGR | MDD | Sharpe (portfolio) | Trades | Win Rate (before fees) | Profit Factor (before fees) | SL / TP / sell / final_bar | Total Fees |
|------|-----------|--------------|------|-----|--------------------|--------|------------------------|-----------------------------|----------------------------|------------|
| `kimchi-rich-preposition-skip-v1` (ACTIVE) | -21.88% | -4.49% | -43.88% | -6.92% | -2.10 | 32 | 38% | 0.90 | 2 / 1 / 29 / 0 | 31,645 |
| `kimchi-rich-preposition-skip-v6` (Edit 1: DI cross) | -21.88% | +0.57% | +7.46% | -5.51% | 0.53 | 14 | 43% | 1.45 | 0 / 0 / 14 / 0 | 14,159 |
| `kimchi-rich-preposition-skip-v7` (Edit 2: RSI cross) | -21.88% | -3.62% | -37.11% | -4.84% | -3.62 | 11 | 36% | 0.42 | 1 / 0 / 10 / 0 | 10,907 |
| `krw-btc-1h-ema-adx23-rsi55-sl3-tp45-m5-v6` (Policy C bear) | -21.88% | +1.70% | +23.62% | -1.27% | 2.62 | 3 | 33% | 2.99 | 0 / 0 / 3 / 0 | 2,992 |

## 3. 감사 게이트 결과 (`scripts/strategy_audit.py`)

기준선(`baseline`): `strategies/kimchi-rich-preposition-skip-v1.json`
- baseline 윈도우 수치: `primary` `-18.4417%` (n=282, MDD `-21.705%`, B&H `-26.3659%`) | `early_oos` `-20.4424%` (n=226, B&H `-19.8271%`) | `holdout` `-38.7513%` (n=258, B&H `37.9528%`) | `stress_shallow_bear` `-8.0127%` (n=83, B&H `-4.318%`) | `stress_deep_bear` `-8.3526%` (n=80, B&H `-25.845%`)

### A) `v6` vs `v1` (`n_trials=2`) → **`LIVE_OK_WITH_HUMAN`**
- 통과: G1(`primary trades=78 min=8`), G2(`holdout cand=-27.8721% base=-38.7513% underperform=-10.88pp`), G3(`early_oos cand=-13.3445% base=-20.4424% underperform=-7.10pp`), G4(`stress_shallow_bear cand=-0.3875% base=-8.0127%`), G5(`no complexity tax (buy=3 ind=2)`), G6(`primary |MDD| cand=9.6223% base=21.705% worse=-12.08pp`), G8(`n_trials=2 < threshold 200 — tight bar skipped`)
- 실패: 없음
- 참고 윈도우: `primary` `1.4437%` (n=78, MDD `-9.6223%`), `stress_deep_bear` `-0.2234%` (n=22, MDD `-4.8153%`)
- critiques (verbatim): `[]`

### B) `v7` vs `v1` (`n_trials=2`) → **`LIVE_OK_WITH_HUMAN`**
- 통과: G1(`primary trades=157 min=8`), G2(`holdout cand=-18.5309% base=-38.7513% underperform=-20.22pp`), G3(`early_oos cand=-9.3556% base=-20.4424% underperform=-11.09pp`), G4(`stress_shallow_bear cand=-7.8717% base=-8.0127%`), G5(`no complexity tax (buy=3 ind=2)`), G6(`primary |MDD| cand=21.2516% base=21.705% worse=-0.45pp`), G8(`n_trials=2 < threshold 200 — tight bar skipped`)
- 실패: 게이트상 실패 없음 — **단, `primary` 수익률이 `-19.7902%`로 baseline(`-18.4417%`)보다 악화됨**
- 참고 윈도우: `stress_deep_bear` `-1.308%` (n=37, MDD `-6.4216%`)
- critiques (verbatim): `[]`

### C) `m5-v6` (기존 Policy C bear) vs `v1` (`n_trials=4470`) → **`LIVE_OK_WITH_HUMAN`**
- 통과: G1(`primary trades=26 min=8`), G2(`holdout cand=-1.5024% base=-38.7513% underperform=-37.25pp`), G3(`early_oos cand=-3.3097% base=-20.4424% underperform=-17.13pp`), G4(`stress_shallow_bear cand=-1.2224% base=-8.0127%`), G5(`no complexity tax (buy=3 ind=4)`), G6(`primary |MDD| cand=2.0299% base=21.705% worse=-19.68pp`), G8(`n_trials=4470>= 200; tight underperform max=3.0pp on holdout+early_oos; checks=[True, True]`)
- 실패: 없음
- 참고 윈도우: `primary` `17.8842%` (n=26, MDD `-2.0299%`), `stress_deep_bear` `6.5639%` (n=12, MDD `-2.0299%`)
- critiques (verbatim): `[]`

## 4. 낙관이 부적절한 이유 (감사팀 비판)
1. **약한 기준선(weak-baseline) 착시**: `v1`의 ConditionGroup 단독 성과가 전 구간 큰 손실(`primary -18.4417%`, `early_oos -20.4424%`, `holdout -38.7513%`)이므로 상대 게이트를 통과해도 절대 성과가 양호하다는 뜻이 아님. 실제로 `v6`도 `early_oos -13.3445%`, `holdout -27.8721%`이며 `v7`은 전 구간 음수(심지어 `primary -19.7902%`로 `v1`보다 열위)임.
2. **상승장(holdout) 대규모 열위 (G7 벤치마크 정직성)**: `holdout` (`2024-11-03..2025-04-24`)에서 B&H가 `+37.9528%`일 때 `v1` `-38.7513%`, `v6` `-27.8721%`, `v7` `-18.5309%`, `m5-v6` `-1.5024%`로 모두 벤치마크에 크게 뒤짐. 어떤 후보에도 알파 지속성을 주장할 수 없음.
3. **11월 소표본 및 스윕 인샘플 주의**: `m5-v6`는 11월 거래가 단 `3`회(승률 `33%`, 단 1건 `+3.04%` 거래에 의존)에 불과하며, `primary`(`2026-01-26..2026-07-26`) `+17.8842%`는 2026-07 약 4,470회 탐색의 인샘플 구간임. 또한 5년 검증(`regime-engine.json`)에서 단일 전략 `always-v6`는 기각(`-14.18%` vs B&H `+117.89%`)되어 있어 bear 레짐 밖에서는 부적합.
4. **외부 시그널 미배선 및 고정 윈도우 경과**: `kimchi-rich-preposition-skip-v1`의 김치 프리미엄 스킵 규칙(`>= 0.004563`)은 ConditionGroup JSON에 포함되지 않은 외부 레이어 규칙이며, `audit-policy.json`의 고정 윈도우는 `2026-07-26`에 종료되어 최근 4개월이 포함되지 않음.
5. **체결·비용 모델 한계**: 슬리피지, 호가 유동성, 부분체결은 백테스트에 반영되지 않음.

## 5. 명시적 판정
- **스크립트 공식 판정 (`scripts/strategy_audit.py`)**: `v6`=`LIVE_OK_WITH_HUMAN`, `v7`=`LIVE_OK_WITH_HUMAN`, `m5-v6`=`LIVE_OK_WITH_HUMAN` (`critiques=[]`)
- **감사팀 운영 판정 (보수 유지 / HOLD 지향)**:
  - **`strategies/ACTIVE_STRATEGY`는 `kimchi-rich-preposition-skip-v1`로 유지** (자동 변경하지 않음).
  - `v7`은 `primary` 열위 및 전 구간 손실로 사실상 **보류/폐기 권고**.
  - `v6`는 `v1`의 과매매(282→78회, 11월 32→14회)를 구조적으로 줄였으나 `early_oos`/`holdout` 손실이 여전하므로 연구 후보 JSON으로만 보관.
  - 현재 일봉 레짐이 강한 `bear`(`ADX 48.19`)이므로 Policy C의 `m5-v6` 전환 여부는 반드시 사람이 보고서와 5년/레짐 전환 리스크를 검토한 뒤 수동 결정해야 함.
- **원격 봇 `STRATEGY_PATH` / SSH 배포**: **미실행**
- **`daytrade-bb-rsi-div` 10분 자동화 브랜치/작업**: **미접촉**

## 6. 산출물
- `strategies/kimchi-rich-preposition-skip-v6.json`
- `strategies/kimchi-rich-preposition-skip-v7.json`
- `reports/audit/202612-kimchi-v6-vs-v1-audit.json`
- `reports/audit/202612-kimchi-v7-vs-v1-audit.json`
- `reports/audit/202612-m5-v6-vs-kimchi-v1-audit.json`
- `reports/audit/202612-summary.md`
- `reports/regime-current.json`

## Disclaimer
- 본 보고서의 백테스트 결과는 과거 데이터에 기반하며, 미래 성과나 실거래에서의 동일·유사한 결과를 보장하지 않습니다.
- 슬리피지, 유동성, 부분체결은 모델링되지 않았습니다.
- `upbit-strategy-toolkit`은 백테스트 전용 도구이며 LIVE 거래를 지원하지 않습니다. 본 문서는 투자 조언이 아닙니다.
