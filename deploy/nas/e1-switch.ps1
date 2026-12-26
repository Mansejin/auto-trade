# E1 주문 스위치. 사용자가 직접 실행한다.
#   e1-switch.ps1 on    이 PC의 Gemini 키를 NAS .env 로 옮기고 실주문을 켠다
#   e1-switch.ps1 off   실주문을 끈다(제안만). 보유 코인은 그대로 둔다
param([Parameter(Mandatory)][ValidateSet('on', 'off')][string]$Mode, [string]$KeyFile = "$HOME\Projects\auto_script\.env")
$ErrorActionPreference = 'Stop'
$m = Select-String -Path $KeyFile -Pattern '^\s*GEMINI_API_KEY\s*=\s*(\S+)' | Select-Object -First 1
if (-not $m) { throw "GEMINI_API_KEY not found: $KeyFile" }
$lines = @("GEMINI_API_KEY=$($m.Matches[0].Groups[1].Value.Trim([char]34, [char]39))")
if ($Mode -eq 'on') { $lines += 'E1_LIVE=true', 'E1_LIVE_CONFIRM=REAL_MONEY_OK' }
# 키는 명령줄이 아니라 표준 입력으로 보낸다
$lines | ssh nas 'cd /volume1/docker/p3f8c1a2 && umask 077 && grep -vE ''^(GEMINI_API_KEY|E1_LIVE|E1_LIVE_CONFIRM)='' .env > .env.tmp && tr -d ''\r'' >> .env.tmp && mv .env.tmp .env && sudo -n /usr/local/bin/docker compose -f docker-compose.nas.yml up -d --no-deps w8 && sleep 6 && sudo -n /usr/local/bin/docker logs --tail 3 p3f8c1a2-w8 2>&1'
if ($LASTEXITCODE) { throw "NAS step failed ($LASTEXITCODE)" }
