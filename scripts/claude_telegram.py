"""적립식 봇 텔레그램 대화를 Claude 세션과 잇는다 (이 PC에서 실행).

python scripts/claude_telegram.py listen         새 메시지가 오면 출력하고 끝난다
python scripts/claude_telegram.py send "내용"    봇으로 답장한다

봇(w7)이 받은 일반 메시지는 NAS data/claude_inbox.jsonl에 한 줄씩 쌓인다.
여기서는 읽은 줄 수만 기억하므로 연결이 끊겨도 메시지를 잃지 않는다.
감시는 마지막에 켠 하나만 산다. 먼저 켠 쪽은 HANDED_OVER를 출력하고 끝난다(다시 켜지 않는다).
"""
from __future__ import annotations

import json
import subprocess
import sys
import time
import uuid
from pathlib import Path

SSH = [r"C:\Windows\System32\OpenSSH\ssh.exe", "-o", "BatchMode=yes", "-o", "ConnectTimeout=15",
       "-o", "ServerAliveInterval=15", "nas"]
DATA = "/volume1/docker/p3f8c1a2/data"
OFFSET = Path.home() / ".claude" / "telegram-notify" / "dca_inbox_lines.txt"
OWNER = OFFSET.with_name("dca_listener_owner.txt")
HIDE = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def ssh(cmd: str, stdin: bytes = b"", timeout: int = 90) -> subprocess.CompletedProcess:
    return subprocess.run([*SSH, cmd], input=stdin, capture_output=True, timeout=timeout, creationflags=HIDE)


def listen() -> int:
    seen = int(OFFSET.read_text()) if OFFSET.exists() else 0
    fails = 0
    me = uuid.uuid4().hex
    OWNER.write_text(me)
    while True:
        # Remote side waits up to ~50 s; claude_listener's mtime tells the bot someone is reading.
        cmd = (
            f"cd {DATA}; i=0; while [ $i -lt 10 ]; do touch claude_listener; "
            f"n=$(cat claude_inbox.jsonl 2>/dev/null | wc -l); "
            f"if [ $n -gt {seen} ]; then tail -n +{seen + 1} claude_inbox.jsonl; break; fi; "
            f"i=$((i+1)); sleep 5; done"
        )
        try:
            r = ssh(cmd)
            ok = r.returncode == 0
        except subprocess.TimeoutExpired:
            ok = False
        if OWNER.read_text() != me:
            print("HANDED_OVER", flush=True)
            return 0
        if not ok:
            fails += 1
            time.sleep(min(300, 10 * fails))
            continue
        fails = 0
        lines = r.stdout.decode("utf-8", "replace").splitlines()
        if not lines:
            continue
        for line in lines:
            try:
                m = json.loads(line)
                print(f"TELEGRAM ({m['at']}): {m['text']}", flush=True)
                if m.get("reply_to"):
                    print(f"REPLY_TO: {m['reply_to']}", flush=True)
            except (ValueError, KeyError):
                print("BAD_LINE", flush=True)
        OFFSET.write_text(str(seen + len(lines)))
        return 0


def send(text: str) -> int:
    r = ssh("sudo -n /usr/local/bin/docker exec -i p3f8c1a2-w7 python -m bot.dca --send", text.encode("utf-8"))
    print("보냈습니다" if r.returncode == 0 else "전송 실패")
    return r.returncode


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    if sys.argv[1:2] == ["listen"]:
        sys.exit(listen())
    if sys.argv[1:2] == ["send"] and len(sys.argv) > 2:
        sys.exit(send(" ".join(sys.argv[2:])))
    sys.exit(__doc__)
