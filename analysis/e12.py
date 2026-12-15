"""E12 분배 방식 비교: 클라이언트 로그 + Prometheus(파드별 처리 중 요청, 라우터·노드 CPU)를 한 표로.
실행: Prometheus port-forward(9090) 상태에서 python analysis/e12.py"""
import json
import re
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

OUT = Path("results/eks/e12")


def q(expr: str, a: float, b: float) -> list[list[float]]:
    u = "http://localhost:9090/api/v1/query_range?" + urllib.parse.urlencode({"query": expr, "start": a, "end": b, "step": 15})
    with urllib.request.urlopen(u, timeout=30) as r:
        return [[float(v) for _, v in s["values"]] for s in json.load(r)["data"]["result"]]


def mean(xs): return sum(xs) / len(xs) if xs else float("nan")


for meta in sorted(OUT.glob("*_meta.tsv"), key=lambda p: p.read_text(encoding="utf-8").split("start\t")[1]):
    m = dict(l.split("\t") for l in meta.read_text(encoding="utf-8").splitlines())
    a, b = (datetime.fromisoformat(m[k]).replace(tzinfo=timezone.utc).timestamp() for k in ("start", "end"))
    a, b = a + 45, b - 15                       # 시작(워밍업)·끝(drain) 제외
    log = (OUT / meta.name.replace("_meta.tsv", ".log")).read_text(encoding="utf-8")
    head = re.search(r"처리량 ([\d,]+) tok/s \| ([\d.]+) req/s", log)
    err = re.search(r"errors (\d+)", log)
    lens = {n: (t95, e50, e95, e99) for n, t95, e50, e95, e99 in re.findall(
        r"\[출력 (\d+)토큰\].*?TTFT p50 [\d.]+ p95 ([\d.]+).*?E2E p50 ([\d.]+) p95 ([\d.]+) p99 ([\d.]+)", log)}
    pods = q('vllm:num_requests_running{model_name="openai-community/gpt2-xl"}', a, b)
    spread = mean([max(v) - min(v) for v in zip(*pods)])
    router = [max(s) for s in q('sum by (pod)(rate(container_cpu_usage_seconds_total{namespace="serving",pod=~"router.*",container="router"}[1m]))', a, b)]
    node = [max(s) for s in q('1 - avg by (instance)(rate(node_cpu_seconds_total{mode="idle"}[1m])) and on(instance) count by (instance)(node_cpu_seconds_total{mode="idle"}) == 2', a, b)]
    cpu = re.search(r"클라이언트 CPU 최대 (\d+)%", log)
    print(f"{meta.name[:-9]:28} err {err[1]:>3} | {head[1]:>7} tok/s {head[2]:>7} req/s | 파드 간 running 차이 {spread:5.1f} | "
          f"라우터 CPU {max(router, default=0):.2f} 노드 CPU 최대 {max(node, default=0):.0%} 클라 {cpu[1]}%")
    for n, v in lens.items():
        print(f"{'':28}   출력 {n:>3}: TTFT p95 {v[0]:>6} | E2E p50 {v[1]:>6} p95 {v[2]:>6} p99 {v[3]:>6} ms")
