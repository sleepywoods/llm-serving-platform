"""온보딩 3단계: 후보 GPU 1종에 떠 있는 vLLM을 동시 요청 수를 늘려 가며 측정 (CPU 노드에서 실행).

7-2의 vllm_client.py를 조건마다 그대로 쓰고, SLO를 넘으면 멈춘다 (더 올려도 SLO 안의 최대값 N*는 바뀌지 않음).
한 번 넘은 조건은 잡음일 수 있어 한 번 더 잰다. 결과는 조건별 요약 JSON 하나 (Argo 출력 파라미터 한도 256 KB 안).
  python onboarding/measure.py --request '<JSON>' --instance g5.xlarge --base http://<파드 IP>:8000 --out /tmp/result.json
"""
import argparse
import json
import math
import subprocess
import sys
import tempfile
import time
from pathlib import Path

CLIENT = Path(__file__).resolve().parent.parent / "loadtest" / "vllm_client.py"
LEVELS = [1, 4, 8, 16, 32, 64, 128]
PER_PROC = 16          # 클라이언트 프로세스 1개가 맡을 동시 요청 수 (7-2와 같음)
MAX_ERROR_RATE = 0.001 # 0.1%까지 허용. 0개 기준이면 수천 개 중 우연한 1개로 탈락 (요청이 1,000개보다 적으면 사실상 0개 기준)
MIN_REQUESTS = 30      # 이보다 적으면 p95가 최댓값과 같아짐 → 더 길게 다시 잼
MAX_MEASURE_S = 120
CLIENT_CPU_LIMIT = 90  # 넘으면 서버가 아니라 측정 도구의 한계일 수 있음


def pct(xs, q):
    """선형 보간 백분위수 (analysis/vllm_slo.py와 같음)"""
    xs = sorted(xs)
    k = (len(xs) - 1) * q
    lo, hi = math.floor(k), math.ceil(k)
    return xs[lo] + (xs[hi] - xs[lo]) * (k - lo)


def summarize(record):
    """vllm_client.py 결과 → 결정에 필요한 값만. p95는 완료된 요청에서 직접 계산 (지표 히스토그램은 구간이 넓어 부정확)"""
    s, reqs = record["summary"], record["requests"]
    row = {"n": s["load"], "requests": len(reqs), "errors": s["errors"], "req_s": round(s["req_s"], 3),
           "tok_s": round(s["tok_s"], 1), "client_cpu_pct": round(s.get("client_cpu_pct") or 0, 1)}
    if s["errors"]:
        row["error_reasons"] = [str(x)[:200] for x in s.get("error_reasons", [])[:3]]   # 파드 로그는 성공하면 지워짐
    if reqs:
        row["ttft_p95"] = round(pct([r["ttft_ms"] for r in reqs], 0.95), 1)
        row["tpot_p95"] = round(pct([r["tpot_ms"] for r in reqs], 0.95), 2)
    return row


def meets_slo(row, slo):
    limit = slo.get("max_error_rate", MAX_ERROR_RATE)
    return bool(row["requests"]) and row["errors"] <= limit * (row["requests"] + row["errors"]) \
        and row["ttft_p95"] <= slo["ttft_p95_ms"] and row["tpot_p95"] <= slo["tpot_p95_ms"]


def sweep(run_level, slo, levels=LEVELS, measure_s=30):
    """run_level(n, 측정 초) → 요약 한 줄"""
    rows = []
    for n in levels:
        row, retried = run_level(n, measure_s), False
        if 0 < row["requests"] < MIN_REQUESTS:   # 느린 모델: 표본이 모일 시간을 계산해 다시 (재시도를 겸함)
            longer = min(MAX_MEASURE_S, math.ceil(measure_s * MIN_REQUESTS / row["requests"] * 1.1))
            row, retried = run_level(n, longer), True
            row["measure_s"] = longer
        if not retried and not meets_slo(row, slo):
            again = run_level(n, measure_s)
            row = again if meets_slo(again, slo) else row
            row["retried"] = True
        rows.append(row)
        if not meets_slo(row, slo):
            break
    return rows


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--request", required=True)
    p.add_argument("--instance", required=True)
    p.add_argument("--base", required=True)
    p.add_argument("--out", required=True)
    p.add_argument("--warmup-s", type=float, default=10)
    p.add_argument("--measure-s", type=float, default=30)
    p.add_argument("--max-n", type=int, default=128)
    a = p.parse_args()
    request = json.loads(a.request)

    def run_level(n, measure_s):
        with tempfile.TemporaryDirectory() as d:
            rc = subprocess.run([sys.executable, str(CLIENT), "--base", a.base, "--model", request["model"],
                                 "--mode", "closed", "--concurrency", str(n), "--procs", str(max(1, math.ceil(n / PER_PROC))),
                                 "--input-len", str(request["input_len"]), "--output-len", str(request["output_len"]),
                                 "--warmup-s", str(a.warmup_s), "--measure-s", str(measure_s),
                                 "--server-label", a.instance, "--out-dir", d]).returncode
            files = list(Path(d).glob("vllm_*_closed*.json"))
            if rc or not files:
                return {"n": n, "requests": 0, "errors": 1, "req_s": 0, "tok_s": 0, "client_cpu_pct": 0}
            return summarize(json.loads(files[0].read_text(encoding="utf-8")))

    t0 = time.time()
    rows = sweep(run_level, request["slo"], [n for n in LEVELS if n <= a.max_n], a.measure_s)
    result = {"instance": a.instance, "rows": rows, "elapsed_s": round(time.time() - t0, 1)}
    Path(a.out).write_text(json.dumps(result), encoding="utf-8")
    print(json.dumps(result, indent=1))


if __name__ == "__main__":
    main()
