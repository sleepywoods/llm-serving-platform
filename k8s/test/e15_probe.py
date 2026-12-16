"""E15: 사용자 입장의 상시 요청. 초당 RATE건을 ALB로 보내고 초 단위로 성공/실패와 지연을 기록
  python k8s/test/e15_probe.py <ALB 주소> <키 파일> <초> <결과 csv>
키는 출력하지 않음. 요청은 앞 요청의 완료를 기다리지 않고 일정한 간격으로 보냄 (open loop)"""
import sys, time, threading, urllib.request, urllib.error, json, csv
base, keyf, dur, out = sys.argv[1], sys.argv[2], int(sys.argv[3]), sys.argv[4]
RATE = 5
key = open(keyf, encoding="utf-8").readline().strip()
body = json.dumps({"model": "skmbkang/tinystories-gpt2-30m-sft", "prompt": "Once upon a time", "max_tokens": 16}).encode()
rows, lock = [], threading.Lock()
def one():
    t = time.time()
    req = urllib.request.Request(base + "/v1/completions", body, {"Authorization": "Bearer " + key, "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            r.read(); code = r.status
    except urllib.error.HTTPError as e:
        code = e.code
    except Exception as e:
        code = type(e).__name__
    with lock:
        rows.append((round(t, 2), code, round((time.time() - t) * 1000)))
start = time.time(); th = []
for i in range(dur * RATE):
    time.sleep(max(0, start + i / RATE - time.time()))
    x = threading.Thread(target=one, daemon=True); x.start(); th.append(x)
for x in th: x.join(25)
rows.sort()
with open(out, "w", newline="", encoding="utf-8") as f:
    csv.writer(f).writerows([("time", "code", "ms")] + rows)
from collections import Counter
print(Counter(r[1] for r in rows), "p95 ms", sorted(r[2] for r in rows)[int(len(rows) * .95)])
