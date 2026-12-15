"""E16 0대 축소: 유휴 → 0대 → 첫 요청 → 첫 응답까지의 시간을 CYCLES번 잰다.

한 번의 사이클: (파드 0대 + GPU 노드 0대 대기) → 5 s마다 요청(503이면 Retry-After처럼 재시도) → 200 → 트래픽 중단
전제: k8s/test/e16-scaledobject.yaml 적용, 라우터 port-forward (localhost:8080)
실행: python k8s/test/e16_run.py <API 키 파일> [CYCLES]      결과: results/eks/e16/events.tsv
"""
import json
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

KEY = Path(sys.argv[1]).read_text(encoding="utf-8").split()[0]   # 출력하지 않음
CYCLES = int(sys.argv[2]) if len(sys.argv) > 2 else 2
MODEL = "skmbkang/tinystories-gpt2-30m-sft"
OUT = Path("results/eks/e16")
OUT.mkdir(parents=True, exist_ok=True)
EVENTS = (OUT / "events.tsv").open("w", encoding="utf-8")


def ev(cycle: int, name: str, detail: str = "") -> float:
    t = time.time()
    line = f"{datetime.fromtimestamp(t, timezone.utc):%FT%T}\t{cycle}\t{name}\t{detail}"
    print(line, flush=True)
    EVENTS.write(line + "\n")
    EVENTS.flush()
    return t


def kubectl(*args: str) -> str:
    return subprocess.run(["kubectl", *args], capture_output=True, text=True, encoding="utf-8").stdout.strip()


def state() -> tuple[int, int, int]:
    """(원하는 파드 수, Ready 파드 수, GPU nodeclaim 수)"""
    d = json.loads(kubectl("-n", "serving", "get", "deploy", "sft30m", "-o", "json"))
    nc = kubectl("get", "nodeclaims", "--no-headers", "-o", "name")
    return d["spec"].get("replicas", 0), d["status"].get("readyReplicas", 0), len(nc.splitlines())


def request() -> tuple[str, float]:
    body = json.dumps({"model": MODEL, "prompt": "Story:\n", "max_tokens": 16}).encode()
    req = urllib.request.Request("http://localhost:8080/v1/completions", data=body,
                                 headers={"Authorization": f"Bearer {KEY}", "Content-Type": "application/json"})
    t0 = time.time()
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            r.read()
            return str(r.status), time.time() - t0
    except urllib.error.HTTPError as e:
        return str(e.code), time.time() - t0
    except Exception as e:  # 연결 실패 등
        return type(e).__name__, time.time() - t0


def wait_zero(cycle: int) -> None:
    seen_spec0 = False
    deadline = time.time() + 1500
    while time.time() < deadline:
        spec, _, nc = state()
        if spec == 0 and not seen_spec0:
            seen_spec0 = True
            ev(cycle, "pod_zero")
        if spec == 0 and nc == 0:
            ev(cycle, "node_zero")
            return
        time.sleep(5)
    raise SystemExit("0대로 줄지 않음 (25분 초과): 중단")


wait_zero(0)
for c in range(1, CYCLES + 1):
    time.sleep(90)   # 이전 요청이 increase[1m] 창에서 빠지도록
    t0 = ev(c, "first_request")
    prev, n_fail, marks = None, 0, {}
    while True:
        code, dt = request()
        if code != prev:
            ev(c, "status", f"{code} ({dt:.2f}s)")
            prev = code
        if code == "200":
            ev(c, "first_success", f"{time.time() - t0:.0f}s after first request, {n_fail} failed tries")
            break
        n_fail += 1
        spec, ready, nc = state()
        for name, hit in (("scaled_to_1", spec >= 1), ("nodeclaim", nc >= 1), ("pod_ready", ready >= 1)):
            if hit and name not in marks:
                marks[name] = ev(c, name, f"+{time.time() - t0:.0f}s")
        if time.time() - t0 > 900:
            ev(c, "timeout")
            raise SystemExit("15분 안에 응답 없음: 중단")
        time.sleep(5)
    wait_zero(c)
print("done")
