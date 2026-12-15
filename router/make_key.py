"""API 키를 새로 만든다. 원문은 사용자에게 줄 파일에만, 라우터 비밀에는 해시 줄만 넣는다.

    python router/make_key.py <이름> <원문을 저장할 파일(git 밖)> [동시 요청 상한]
출력(비밀 아님): 라우터 비밀 llm-platform/router-api-keys에 추가할 한 줄
    <이름> sha256:<해시> [max_inflight=<N>]
"""
import hashlib
import re
import secrets
import sys
from pathlib import Path

if len(sys.argv) not in (3, 4) or not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,30}", sys.argv[1]):
    sys.exit(__doc__)
name, out = sys.argv[1], Path(sys.argv[2])
if out.exists():
    sys.exit(f"이미 있는 파일은 덮어쓰지 않음: {out}")
key = "sk-" + secrets.token_urlsafe(32)      # 256비트 무작위 → 추측·사전 공격이 불가능하므로 솔트 없는 SHA-256으로 충분 (사람이 정한 비밀번호라면 부족)
out.write_text(key, encoding="utf-8")
cap = f" max_inflight={int(sys.argv[3])}" if len(sys.argv) == 4 else ""
print(f"{name} sha256:{hashlib.sha256(key.encode()).hexdigest()}{cap}")
