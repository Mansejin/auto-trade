# 공포탐욕 지수 적립식 봇 (w7)

2026-12-08부터 NAS의 매매 봇(w1, SMA200 필터)을 멈추고 이 봇으로 바꿨다.
정해진 총 투자금은 없다. 남는 돈을 아무 때나 넣어 두면 매주 상한 안에서 사고, 돈이 없으면 그 주는 넘어간다. 팔지 않는다.

## 규칙

- 대상 계좌
  - 업비트 원화(KRW) → `KRW-BTC`, `KRW-XRP`
  - 비트겟 현물 USDT → `BTCUSDT`, `XRPUSDT` (통합계정 UTA 잔고)
- 코인 비율: BTC 70% · XRP 30%
- 일정: 매주 일요일 14:00 (KST). NAS가 꺼져 있었으면 12시간 안에 켜질 때 그 주 회차를 실행한다. 한 주에 한 번만 산다.
- 주간 상한: **두 거래소를 합쳐** 10만 원. 업비트에서 먼저 사고, 원화가 모자란 만큼만 비트겟에서 산다(USDT는 업비트 시세로 환산). 이월분을 합쳐도 한 주 주문은 10만 원을 넘지 않는다.
- 지수: [alternative.me Crypto Fear & Greed](https://alternative.me/crypto/fear-and-greed-index/) 당일 값.

- 매수 비율: 상한의 (100 − 지수)%, 1% 단위. 지수 0 → 10만 원, 6 → 94,000원, 50 → 5만 원, 80 → 2만 원, 100 → 0원.

- 잔고가 모자라면 있는 만큼만 산다(수수료 여유: 업비트 0.1%, 비트겟 1%). 밀린 금액을 나중에 몰아서 사지 않는다.
- 주문당 최소 금액: 업비트 5,000원, 비트겟 5 USDT. 코인별 몫이 이보다 작으면 다음 주로 넘겨 모았다가 산다(예: 지수 90이면 XRP 3,000원 → 다음 주 몫과 합쳐 매수). 그 거래소에 최소 주문 금액만큼의 돈도 없으면 이월하지 않는다.
- 지수 조회가 3번 실패하면 상한의 50%로 산다.
- 주문 전에 회차를 기록하므로 오류·재시작으로 같은 주에 두 번 사지 않는다.
- 실주문은 `DCA_PAPER=false`와 `DCA_LIVE_CONFIRM=REAL_MONEY_OK`가 둘 다 있어야 나간다.
- 매수·건너뜀·오류는 기존 텔레그램 채팅으로 알린다. 매수 알림 뒤에 현황 보고서가 붙는다.

## 텔레그램

- `/status` (또는 `/현황`, `/적립`): 현황 보고서
  - 지금 지수와 이번 주 예정 금액, 다음 매수 시각
  - 거래소별 현금, 보유 코인 수량·평가액, 봇 누적 매수액·평균 단가·수익률
  - 원화 환산 합계, 최근 4회차 매수 내역
- `/settings` (또는 `/설정`): 규칙·설정
- 설정된 채팅(`TELEGRAM_CHAT_ID`)에서 온 명령만 받는다. 기존 w1의 명령(`/자산` 등)은 w1 중지로 응답하지 않는다.
- 같은 토큰으로 명령을 받는 봇은 하나만 있어야 한다. w1을 다시 켜면 w7과 명령 수신이 충돌한다.

### 비트겟에서 매수하기 (이체, 기본 꺼짐)

업비트에 원화만 넣어 두면 비트겟에서 코인을 사게 하는 기능이다. `bot/dca_bridge.py`

- 회차마다: 그 주 금액에서 비트겟 USDT 잔고를 뺀 만큼 업비트에서 USDT 매수 → 트론망으로 내 비트겟 주소에 출금 → 도착하면 BTC·XRP 매수
- 주간 상한 10만 원은 그대로다. 1만 원보다 적으면 옮기지 않는다. USDT 트론망 출금 수수료는 0원(2026-12-23 업비트 API 조회, TRX로 보내면 0.9 TRX). 바뀔 수 있어 회차마다 다시 조회한다. 매매 수수료는 따로 든다.
- 보내기 전에 설정 주소가 비트겟이 알려 주는 내 USDT(트론) 입금 주소와 같은지 매번 대조한다. 다르면 보내지 않는다.
- 업비트가 출금을 거절하면 USDT를 원화로 되돌리고 그 주는 업비트에서 산다. 원화 입금 직후에는 업비트가 출금을 막을 수 있다.
- 보냈는데 30분 안에 안 오거나 응답이 불명확하면 다시 보내지 않는다. 그 주 매수는 쉬고, 다음 회차에 도착분을 이어서 쓴다.
- 점검(돈은 안 움직임): `docker exec p3f8c1a2-w7 python -m bot.dca --bridge-check`
- 켜기: NAS `.env`에 `DCA_BRIDGE=true`를 넣고 `up -d w7`. 코인 출금이 걸려 있어 사용자가 직접 켠다.
- 2026-12-23 기준 가짜 거래소 테스트(`tests/test_dca_bridge.py`)와 점검만 통과했고, 실제 이체는 한 번도 하지 않았다.

### Claude에게 지시하기

- `/`로 시작하지 않는 글은 NAS `data/claude_inbox.jsonl`에 쌓이고, 이 PC의 Claude 대화가 읽어 처리한 뒤 같은 봇으로 답한다. 주인 개인 대화방의 글만 받는다.
- 감시: `python scripts/claude_telegram.py listen`을 Claude 대화에서 백그라운드로 실행한다. 메시지가 오면 끝나며 대화를 깨운다. 처리하고 다시 실행한다. 한 번에 한 대화에서만 켠다.
- 분류: 다른 작업 이야기면 듣고 있는 대화가 맡을 세션을 골라 원문 그대로 전달하고, 어디로 보냈는지 답한다. 애매할 때만 묻는다.
- 나중에 켠 감시가 이어받고, 먼저 켠 쪽은 `HANDED_OVER`를 출력하고 끝난다.
- 답장: `python scripts/claude_telegram.py send "내용"`
- PC나 Claude 앱이 꺼져 있으면 봇이 그렇게 답하고, 메시지는 감시를 다시 켤 때 처리한다.
- 매매·송금, 상한이나 실주문 설정 변경, 삭제, 외부 발송은 텔레그램 말만으로 하지 않고 Claude 앱에서 확인받는다.

## 설정 (NAS `/volume1/docker/p3f8c1a2/.env`)

| 변수 | 기본값 | 뜻 |
|------|--------|----|
| `DCA_PAPER` | true | false면 실주문 후보 (현재 false) |
| `DCA_LIVE_CONFIRM` | (빈 값) | `REAL_MONEY_OK`일 때만 실주문 (현재 설정됨) |
| `DCA_MAX_KRW` | 100000 | 두 거래소 합계 주간 상한 |
| `DCA_BRIDGE` | false | 업비트 원화를 비트겟으로 옮겨 매수 |
| `DCA_VENUES` | upbit,bitget | 쓸 거래소 |
| `DCA_COINS` | BTC:0.7,XRP:0.3 | 코인과 비율 |
| `DCA_WEEKDAY` / `DCA_HOUR` / `DCA_MINUTE` | 6 / 14 / 0 | 월=0 … 일=6, KST |
| `DCA_GRACE_HOURS` | 12 | 놓친 회차를 따라잡는 시간 |

기록 파일: 실주문 `data/dca_state.json`, 모의 `data/dca_state.paper.json`.

## 운영

```sh
ssh nas
cd /volume1/docker/p3f8c1a2
D="sudo -n /usr/local/bin/docker"

# 현황 보고서 / 규칙·설정
$D exec p3f8c1a2-w7 python -m bot.dca --report
$D exec p3f8c1a2-w7 python -m bot.dca --status

# 로그
$D logs --tail 50 p3f8c1a2-w7

# .env 수정 뒤 반영
$D compose -p p3f8c1a2 -f docker-compose.nas.yml up -d --no-build w7

# 멈춤
$D stop p3f8c1a2-w7
```

코드 반영: `bot/dca.py`를 NAS `bot/`에 복사하고 w7을 재시작한다 (`bot/`은 읽기 전용 마운트라 이미지 재빌드는 필요 없다). GitHub Actions 배포는 동작하지 않는다.

개인 고정 IP 서버로 옮기는 절차: [dca-vps-migration.md](dca-vps-migration.md)

## 키 만료

- 업비트 API 키: 2027-07-29 만료 (API로 확인). 허용 IP가 묶여 있어서 실행 위치를 옮기면 새 IP로 다시 등록해야 한다.
- 비트겟 API 키: API로 만료일을 조회할 수 없다. 비트겟 웹 → API 관리에서 확인한다.
- 텔레그램 봇 토큰: 만료 없음.

## 기존 봇

- w1(SMA200 필터 실주문)은 2026-12-08 중지. 중지 시점 업비트 원화 23원, BTC 0, 미체결 주문 0, 비트겟 잔고·포지션 0.
- compose에서 `legacy` 프로필로 뺐다. 다시 켜려면 `--profile legacy up -d w1`.
- w3(대시보드)·w4(터널)·w6(상장 알림)은 매매하지 않으므로 그대로 둔다.
- DSM 작업 `autotrade-regime-switch-daily`(24)는 스크립트가 바로 종료하는 상태라 영향 없다.
