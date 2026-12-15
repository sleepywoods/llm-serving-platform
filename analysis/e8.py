"""E8 스케일링 지표 비교 분석.

조건마다(results/eks/e8/<variant>_meta.tsv의 시간 범위) Prometheus에서 15 s 간격으로 읽어
- SLO 위반 시간: 서버 TTFT p95 > 0.5 s 또는 TPOT p95 > 0.05 s 인 구간 길이 (부하 구간 안)
- 확장 시점: 급증 시작 → HPA 2 결정 → 2번째 파드 Ready (타임라인 tsv)
- 진동: 부하 구간 안 HPA desired 변화 횟수
- GPU 노드·시간: GPU 노드 수 적분 (부하 시작 ~ 관찰 끝), 비용 = 노드·시간 × g4dn 가격
실행: Prometheus port-forward(9090) 상태에서 python analysis/e8.py
"""
import csv
import json
import sys
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

PROM = "http://localhost:9090"
OUT = Path("results/eks/e8")
MODEL = 'model_name="skmbkang/tinystories-gpt2-30m-sft"'
STEP = 15
G4DN = 0.526  # $/h, us-east-1 온디맨드 (Price List API, 7-4 cost-rules.yaml)
SURGE_START_S = 180  # 단계 1 길이 (e8-run.sh)

Q = {
    "ttft_p95": f"histogram_quantile(0.95, sum by (le) (rate(vllm:time_to_first_token_seconds_bucket{{{MODEL}}}[1m])))",
    "tpot_p95": f"histogram_quantile(0.95, sum by (le) (rate(vllm:request_time_per_output_token_seconds_bucket{{{MODEL}}}[1m])))",
    "running": f"sum(vllm:num_requests_running{{{MODEL}}})",
    "waiting": f"sum(vllm:num_requests_waiting{{{MODEL}}})",
    "tok_s": f"sum(rate(vllm:generation_tokens_total{{{MODEL}}}[1m]))",
    "gpu_nodes": 'count(kube_node_labels{label_karpenter_sh_nodepool="gpu"})',
}


def ts(s: str) -> float:
    return datetime.fromisoformat(s).replace(tzinfo=timezone.utc).timestamp()


def query_range(q: str, start: float, end: float) -> dict[float, float]:
    url = f"{PROM}/api/v1/query_range?" + urllib.parse.urlencode(
        {"query": q, "start": start, "end": end, "step": STEP})
    with urllib.request.urlopen(url, timeout=30) as r:
        res = json.load(r)["data"]["result"]
    if not res:
        return {}
    return {float(t): float(v) for t, v in res[0]["values"]}


def read_meta(variant: str) -> dict[str, str]:
    p = OUT / f"{variant}_meta.tsv"
    return dict(line.rstrip("\n").split("\t", 1) for line in p.open(encoding="utf-8"))


def timeline(variant: str) -> list[dict]:
    with (OUT / f"{variant}_timeline.tsv").open(encoding="utf-8") as f:
        return list(csv.DictReader(f, delimiter="\t"))


def analyze(variant: str) -> dict:
    m = read_meta(variant)
    t0, t1, tend = ts(m["load_start"]), ts(m["load_end"]), ts(m["end"])
    series = {k: query_range(q, t0, tend) for k, q in Q.items()}

    # SLO 위반: 부하 구간 안, 값이 있는 시점만 (트래픽 없으면 NaN)
    viol = 0
    total = 0
    for t in series["ttft_p95"]:
        if not (t0 + 60 <= t <= t1):  # rate 창 1분 채운 뒤부터
            continue
        total += 1
        ttft = series["ttft_p95"].get(t, float("nan"))
        tpot = series["tpot_p95"].get(t, float("nan"))
        if ttft > 0.5 or tpot > 0.05:
            viol += 1

    tl = timeline(variant)
    # 급증 시작: 단계 2 Job을 띄운 시각 (없으면 단계 1 길이로 추정). +10 s = 클라이언트 워밍업 전 연결 시작 여유 없음, 그대로 사용
    surge = ts(m["phase2_start"]) if "phase2_start" in m else t0 + SURGE_START_S
    t_decide = t_ready2 = None
    pods_at_surge = None  # 급증 시작 때 이미 원하는 대수 (2면 급증 전에 미리 늘어난 것: decide/ready 값은 의미 없음)
    changes = 0
    prev = None
    for row in tl:
        t = ts(row["utc"])
        d = row["hpa_desired"]
        if prev is not None and d != prev and t0 <= t <= t1:
            changes += 1
        prev = d
        if pods_at_surge is None and t >= surge:
            pods_at_surge = d
        if t_decide is None and t >= surge and d == "2":
            t_decide = t
        if t_ready2 is None and t >= surge and row["deploy_ready"] == "2":
            t_ready2 = t

    p3 = ts(m["phase3_start"]) if "phase3_start" in m else None
    d3 = [int(r["hpa_desired"]) for r in tl if r["hpa_desired"] and p3 and p3 + 360 <= ts(r["utc"]) <= t1]
    nodes = series["gpu_nodes"]
    node_h = sum(nodes.values()) * STEP / 3600
    tok = series["tok_s"]
    return {
        "variant": variant,
        "threshold": m["threshold"],
        "slo_violation_min": round(viol * STEP / 60, 1),
        "slo_violation_pct": round(100 * viol / total, 1) if total else None,
        "pods_at_surge": pods_at_surge,
        "decide_s": round(t_decide - surge) if t_decide else None,
        "ready2_s": round(t_ready2 - surge) if t_ready2 else None,
        "hpa_changes_during_load": changes,
        "desired_at_n32_end": round(sum(d3) / len(d3), 2) if d3 else None,
        "gpu_node_hours": round(node_h, 3),
        "gpu_cost_usd": round(node_h * G4DN, 3),
        "max_waiting": max(series["waiting"].values(), default=None),
        "mean_tok_s": round(sum(tok.values()) / len(tok)) if tok else None,
    }


if __name__ == "__main__":
    variants = sys.argv[1:] or [p.name.split("_meta")[0] for p in sorted(OUT.glob("*_meta.tsv"))]
    rows = [analyze(v) for v in variants]
    keys = list(rows[0])
    print("\t".join(keys))
    for r in rows:
        print("\t".join(str(r[k]) for k in keys))
    (OUT / "summary.json").write_text(json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8")
