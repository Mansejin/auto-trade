# 공포탐욕 지수 적립식 봇 (w7)

2026-12-08부터 NAS의 매매 봇(w1, SMA200 필터)을 멈추고 이 봇으로 바꿨다.

## 규칙

- 거래소·종목: 업비트 `KRW-BTC` 시장가 매수. 팔지 않는다.
- 일정: 매주 일요일 14:00 (KST). NAS가 꺼져 있었으면 12시간 안에 켜질 때 그 주 회차를 실행한다. 한 주에 한 번만 산다.
- 기본 매수 금액: 총 투자금 ÷ 24.
- 지수: [alternative.me Crypto Fear & Greed](https://alternative.me/crypto/fear-and-greed-index/) 당일 값.

| 지수 | 구간 | 매수 배수 |
|------|------|-----------|
| 0–24 | 극단적 공포 | ×2 |
| 25–44 | 공포 | ×1.5 |
| 45–55 | 중립 | ×1 |
| 56–74 | 탐욕 | ×0.5 |
| 75–100 | 극단적 탐욕 | 쉼 |

- 지수 조회가 3번 실패하면 기본 금액(×1)으로 산다.
- 안전장치
  - 누적 매수액(수수료 포함)이 총 투자금을 넘지 않는다. 다 쓰면 멈추고 알린다.
  - 업비트 원화 잔고보다 많이 주문하지 않는다. 최소 주문 5,000원 미만이면 건너뛴다.
  - 주문 전에 회차를 기록하므로 오류·재시작으로 같은 주에 두 번 사지 않는다.
  - 실주문은 `DCA_PAPER=false`와 `DCA_LIVE_CONFIRM=REAL_MONEY_OK`가 둘 다 있어야 나간다. 하나라도 없으면 모의 매수만 기록한다.
- 매수·건너뜀·오류는 기존 텔레그램 채팅으로 알린다.

배수가 1보다 큰 구간이 많으면 24주보다 빨리, 탐욕 구간이 길면 더 늦게 투자금을 다 쓴다.

## 설정 (NAS `/volume1/docker/p3f8c1a2/.env`)

| 변수 | 기본값 | 뜻 |
|------|--------|----|
| `DCA_TOTAL_BUDGET_KRW` | 0 (미설정이면 대기) | 총 투자금 |
| `DCA_BASE_DIVISOR` | 24 | 기본 금액 = 총액 ÷ 이 값 |
| `DCA_PAPER` | true | false면 실주문 후보 |
| `DCA_LIVE_CONFIRM` | (빈 값) | `REAL_MONEY_OK`일 때만 실주문 |
| `DCA_MARKET` | KRW-BTC | 업비트 마켓 |
| `DCA_WEEKDAY` / `DCA_HOUR` / `DCA_MINUTE` | 6 / 14 / 0 | 월=0 … 일=6, KST |
| `DCA_GRACE_HOURS` | 12 | 놓친 회차를 따라잡는 시간 |

기록 파일: 실주문 `data/dca_state.json`, 모의 `data/dca_state.paper.json`.

## 운영

```sh
ssh nas
cd /volume1/docker/p3f8c1a2
D="sudo -n /usr/local/bin/docker"

# 상태 (설정·지금 지수·이번 회차 금액·다음 실행)
$D exec p3f8c1a2-w7 python -m bot.dca --status

# 로그
$D logs --tail 50 p3f8c1a2-w7

# .env 수정 뒤 반영
$D compose -p p3f8c1a2 -f docker-compose.nas.yml up -d --no-build w7

# 멈춤
$D stop p3f8c1a2-w7
```

코드 반영: `bot/dca.py`를 NAS `bot/`에 복사하고 w7을 재시작한다 (`bot/`은 읽기 전용 마운트라 이미지 재빌드는 필요 없다). GitHub Actions 배포는 동작하지 않는다.

## 기존 봇

- w1(SMA200 필터 실주문)은 2026-12-08 중지. 중지 시점 업비트 원화 23원, BTC 0, 미체결 주문 0, 비트겟 잔고·포지션 0.
- compose에서 `legacy` 프로필로 뺐다. 다시 켜려면 `--profile legacy up -d w1`.
- w3(대시보드)·w4(터널)·w6(상장 알림)은 매매하지 않으므로 그대로 둔다.
- DSM 작업 `autotrade-regime-switch-daily`(24)는 스크립트가 바로 종료하는 상태라 영향 없다.
