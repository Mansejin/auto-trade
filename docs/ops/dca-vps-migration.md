# 적립식 봇 개인 서버 이전 (NAS w7 → 고정 IP 서버)

퇴사하면 회사 NAS를 쓸 수 없으므로 적립식 봇(`bot/dca.py`, [규칙](dca-fear-greed.md))을 고정 공인 IP 서버로 옮긴다.
업비트 키는 허용 IP가 묶여 있어서 송신 IP가 고정된 서버가 필요하다. Cloudflare Workers에는 고정 송신 IP가 없다(Enterprise 전용 옵션만 있음).

## 서버

### 결정: AWS Lightsail 서울 (아직 만들지 않음)

- 기존 Oracle VPS(`auto-trade-bot`, 129.225.205.185)는 2026-12-08 응답 없음, OCI 계정도 분실. 쓰지 않는다.
- 이전할 때 만든다: 서울 리전 Ubuntu, IPv4 포함 최저 요금제(약 $5), Networking → Static IP를 만들어 인스턴스에 붙인다.
- 만든 뒤 `~/.ssh/config`의 `auto-trade-bot` 호스트를 새 고정 IP·키로 바꾼다. 사용자는 `ubuntu`.

### 비교한 선택지 (고정 IPv4 포함, 2026-12 기준 대략)

| 서비스 | 월 요금 | 메모 |
|--------|---------|------|
| Oracle Cloud Always Free | 0원 | 무료 계정은 사용률이 낮으면 회수됨, 재가입 제한 |
| AWS Lightsail 서울 | 약 $5 | 고정 IP 무료(인스턴스에 붙어 있을 때) |
| Vultr 서울 | 약 $5~6 | 1 vCPU 1GB. 최저가 요금제는 IPv6 전용이라 맞지 않음 |
| GCP e2-micro | 약 $3~4 | 무료 VM은 미국 리전뿐이고 고정 IPv4는 따로 과금 |

봇은 메모리 100MB 안팎이라 가장 작은 요금제로 충분하다.

## 서버 준비 (Docker)

```sh
ssh auto-trade-bot
curl -s -4 ifconfig.me          # 공인 IP 확인 → 업비트·비트겟 키에 등록
sudo apt-get update && sudo apt-get install -y docker.io docker-compose-v2 git
sudo usermod -aG docker $USER   # 다시 접속하면 sudo 없이 docker 사용

git clone https://github.com/Mansejin/auto-trade.git ~/auto-trade
cd ~/auto-trade
cp deploy/vps/dca.env.example .env && chmod 600 .env   # 키 입력, 처음엔 DCA_PAPER=true
mkdir -p data && sudo chown -R 10001:10001 data
docker compose -f docker-compose.dca.yml build
docker compose -f docker-compose.dca.yml run --rm dca python -m bot.dca --status
docker compose -f docker-compose.dca.yml run --rm dca python -m bot.dca --report
```

- NAS w7이 도는 동안에는 `up -d`로 상시 실행하지 않는다. 상시 실행은 텔레그램 명령(`/status`, `/settings`)을 같은 토큰으로 롱폴링하므로 w7과 충돌한다. `--status`·`--report` 한 번 실행은 명령을 받지 않아 괜찮다.
- 컨테이너는 이미지 안의 `bot` 사용자(uid 10001)로 돈다. `data/` 소유자를 맞추지 않으면 상태 파일을 못 쓴다.
- 코드 갱신: `git pull && docker compose -f docker-compose.dca.yml up -d --build`

## 키

- **업비트**: 허용 IP를 바꾸려면 키를 새로 발급해야 한다. 업비트 → Open API 관리에서 새 서버 IP로 키를 만들고(자산조회·주문하기), 새 키를 서버 `.env`에 넣는다. 기존 NAS용 키는 이전이 끝나면 삭제한다.
- **비트겟**: API 관리에서 키의 IP 제한과 만료일을 확인한다. IP를 묶어 두었으면 새 서버 IP를 추가한다. IP 제한 없는 키에는 만료가 붙을 수 있으니 새 서버 IP로 묶는다.
- 텔레그램: 그대로 쓴다.

### 업비트 키 1년마다 교체

업비트 키는 발급일로부터 1년 뒤 만료된다. 고정 IP는 그대로이므로 키만 바꾼다.

1. 업비트 → Open API 관리에서 같은 서버 IP로 새 키 발급(자산조회·주문하기)
2. 서버 `.env`의 `UPBIT_ACCESS_KEY`, `UPBIT_SECRET_KEY` 두 줄 교체
3. `docker compose -f docker-compose.dca.yml up -d` 후 `docker exec dca python -m bot.dca --status`로 업비트 잔고가 읽히는지 확인
4. 옛 키 삭제

## 이전 순서

두 곳에서 동시에 돌면 같은 주에 두 번 살 수 있다. 반드시 아래 순서를 지킨다.

1. 새 서버에서 `run --rm ... --status`·`--report`로 잔고·지수가 나오는지 본다(위 서버 준비). 업비트 새 키가 잔고를 읽으면 IP 등록이 된 것이다.
2. 일요일 14:00 회차 직전·직후(토 14:00 ~ 일 다음날 02:00)는 피한다. 따라잡기 시간 12시간 안에 넘기면 회차가 겹칠 수 있다.
3. NAS w7을 멈춘다.
   ```sh
   ssh nas
   sudo -n /usr/local/bin/docker stop p3f8c1a2-w7
   sudo -n /usr/local/bin/docker update --restart=no p3f8c1a2-w7
   ```
4. 상태 파일을 옮긴다. NAS 파일은 root 소유라 임시로 복사해서 내려받는다.
   ```sh
   ssh nas 'sudo -n cp /volume1/docker/p3f8c1a2/data/dca_state.json /tmp/ && sudo -n chown $(id -u) /tmp/dca_state.json'
   scp -O nas:/tmp/dca_state.json .
   scp dca_state.json auto-trade-bot:/tmp/
   ssh auto-trade-bot 'sudo install -o 10001 -g 10001 -m 600 /tmp/dca_state.json ~/auto-trade/data/dca_state.json'
   ssh nas 'rm /tmp/dca_state.json'
   ```
   NAS에 `dca_state.json`이 없으면(첫 회차 전) 건너뛴다. 2026-12-08에는 아직 없었다.
5. 새 서버 `.env`를 실주문으로 바꾸고 다시 띄운다.
   ```sh
   # .env: DCA_PAPER=false, DCA_LIVE_CONFIRM=REAL_MONEY_OK
   docker compose -f docker-compose.dca.yml up -d
   docker exec dca python -m bot.dca --status   # "실주문", 다음 실행 확인
   docker exec dca python -m bot.dca --report   # 누적 매수·최근 회차가 NAS와 같은지 확인
   ```
6. 텔레그램에 시작 알림이 오고 `/status`에 응답하는지 본다. 다음 일요일 매수 알림까지 확인하면 끝이다.
7. NAS 쪽 정리: 업비트 옛 키 삭제, NAS `.env`의 `DCA_LIVE_CONFIRM` 비우기. compose의 w7은 다시 켜지지 않게 그대로 멈춰 둔다.

## 운영

```sh
ssh auto-trade-bot
cd ~/auto-trade
docker exec dca python -m bot.dca --report      # 현황 보고서
docker exec dca python -m bot.dca --status      # 규칙·설정
docker logs --tail 50 dca
docker compose -f docker-compose.dca.yml up -d     # .env 수정 뒤 반영
docker stop dca                                     # 멈춤
```
