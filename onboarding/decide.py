"""온보딩 4단계: 측정 결과 → 인스턴스·대수·KEDA 기준값 결정 → 배포 값 파일과 PR 설명 생성.

규칙 (7-2·7-3에서 정한 것):
  N* = SLO를 지킨 동시 요청 수 중 초당 완료 요청(R)이 가장 큰 N. R* = 그때의 R
  필요 대수 = ceil(예상 초당 요청 수 ÷ (R* × 0.75)),  비용 = 대수 × 시간당 가격 → 가장 싼 것
    0.75 = KEDA가 늘리기 시작하는 지점(threshold = N*의 75%)과 같은 여유. 평소 트래픽에서 이미 확장 중이면 안 됨
  추가 측정: 필터가 순위로 뺀 후보 중 "1대 가격 < 지금까지의 최저 비용"인 것만. 1대 가격이 이미 더 비싸면 재도 이길 수 없음
    (E17: gpt2-xl에서 top-3만 재면 g5 2대 $2.012, 뺀 g6e는 1대 $1.861로 감당 가능했음)
  비용이 같으면 대수가 많은 쪽 (1대가 죽어도 남음)
  python onboarding/decide.py --candidates candidates.json --results results.json --out-dir <폴더>
"""
import argparse
import json
import math
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from measure import CLIENT_CPU_LIMIT, meets_slo  # noqa: E402

HEADROOM = 0.75
MAX_SERVING_REPLICAS = 3   # 할당량 16 vCPU = xlarge 4대 중 1대는 교체용 (E11)


def evaluate(result, request, price, headroom=HEADROOM):
    """후보 1종의 N*, R*, 대수, 비용. SLO를 지킨 조건이 없으면 n_star=None"""
    ok = [r for r in result["rows"] if meets_slo(r, request["slo"])]
    out = {"instance": result["instance"], "usd_per_hour_each": price, "rows": result["rows"], "n_star": None}
    if not ok:
        return out
    best = max(ok, key=lambda r: r["req_s"])
    count = math.ceil(request["traffic_rps"] / (best["req_s"] * headroom))
    out.update(n_star=best["n"], r_star=best["req_s"], replicas=count, usd_per_hour=round(count * price, 4),
               usd_per_1m_tokens=round(price / (best["tok_s"] * 3600) * 1e6, 4),
               ttft_p95=best["ttft_p95"], tpot_p95=best["tpot_p95"],
               capped=best["n"] == result["rows"][-1]["n"],   # 마지막 조건까지 통과 = 실제 한계는 더 높을 수 있음
               client_limited=best["client_cpu_pct"] > CLIENT_CPU_LIMIT)
    return out


def decide(cands, results, catalog):
    request = cands["request"]
    evals = [evaluate(r, request, catalog[r["instance"]]["usd_per_hour"]) for r in results]
    missing = sorted(set(cands["candidates"]) - {r["instance"] for r in results})
    fits = [e for e in evals if e["n_star"]]
    deployable = [e for e in fits if e["replicas"] <= MAX_SERVING_REPLICAS]
    base = {"request": request, "evaluations": evals, "unmeasured": missing}
    if not fits:
        return {**base, "status": "none", "reason": "SLO를 지키는 후보가 없음"}
    if not deployable:
        return {**base, "status": "none", "reason": f"필요 대수가 할당량(서빙 {MAX_SERVING_REPLICAS}대)을 넘음"}
    win = min(deployable, key=lambda e: (e["usd_per_hour"], -e["replicas"]))
    return {**base, "status": "ok", "winner": win["instance"], "replicas": win["replicas"],
            "max_num_seqs": win["n_star"], "threshold": max(1, int(win["n_star"] * HEADROOM))}


def followup(cands, d, catalog):
    """1차 측정 뒤 추가로 잴 인스턴스"""
    best = min((e["usd_per_hour"] for e in d["evaluations"] if e["instance"] == d.get("winner")), default=math.inf)
    return [n for n in cands.get("ranked_out") or [] if catalog[n]["usd_per_hour"] < best]


def values_yaml(cands, d):
    win = next(e for e in d["evaluations"] if e["instance"] == d["winner"])
    r = cands["request"]
    seqs = max(2, d["max_num_seqs"])   # 차트가 threshold < maxNumSeqs를 요구 → N*가 1이면 2
    return f"""# 온보딩 파이프라인이 만든 파일 (onboarding/decide.py). 근거: docs/onboarding/{r['name']}.md
model:
  id: {r['model']}
instanceType: {d['winner']}   # SLO를 지키는 가장 싼 조합: {d['replicas']}대, ${win['usd_per_hour']:.3f}/h
vllm:
  maxModelLen: {cands['max_model_len']}
  maxNumSeqs: {seqs}          # 측정한 N*
autoscaling:
  enabled: true
  minReplicas: {d['replicas']}          # 예상 {r['traffic_rps']:g} req/s ÷ (R* {win['r_star']:.1f} × {HEADROOM})
  maxReplicas: {MAX_SERVING_REPLICAS}
  threshold: {min(d['threshold'], seqs - 1)}           # N*의 75%
"""


def report_md(cands, d):
    r, slo = cands["request"], cands["request"]["slo"]
    lines = [f"# 온보딩: {r['model']}", "",
             f"- 요청: p95 TTFT ≤ {slo['ttft_p95_ms']} ms, p95 TPOT ≤ {slo['tpot_p95_ms']} ms, "
             f"{r['traffic_rps']:g} req/s, 입력 {r['input_len']} / 출력 {r['output_len']} 토큰",
             f"- 모델 리비전: `{cands.get('revision')}`, 필요 메모리(계산) {cands.get('need_gib')} GiB",
             f"- 후보 선정: {cands['filter']}", ""]
    if d["status"] == "ok":
        win = next(e for e in d["evaluations"] if e["instance"] == d["winner"])
        lines += [f"**선택: {d['winner']} {d['replicas']}대, ${win['usd_per_hour']:.3f}/h** (승인하면 이 요금이 나가기 시작함)", ""]
    else:
        lines += [f"**배포하지 않음: {d['reason']}**", ""]
    lines += ["| 인스턴스 | N* | R* (req/s) | p95 TTFT | p95 TPOT | 필요 대수 | 시간당 비용 | 100만 토큰당 |",
              "|---|---|---|---|---|---|---|---|"]
    for e in sorted(d["evaluations"], key=lambda e: e.get("usd_per_hour", math.inf)):
        if not e["n_star"]:
            lines.append(f"| {e['instance']} | SLO 안 조건 없음 | | | | | | |")
            continue
        star = f"{e['n_star']}{'+' if e['capped'] else ''}{' (클라이언트 한계)' if e['client_limited'] else ''}"
        lines.append(f"| {e['instance']} | {star} | {e['r_star']:.1f} | {e['ttft_p95']:.0f} ms | {e['tpot_p95']:.1f} ms "
                     f"| {e['replicas']} | ${e['usd_per_hour']:.3f} | ${e['usd_per_1m_tokens']:.3f} |")
    lines += [f"| {n} | 측정 실패 | | | | | | |" for n in d["unmeasured"]]
    lines += [f"| {n} | 측정 안 함: {why} | | | | | | |" for n, why in (cands.get("excluded") or {}).items()]
    lines += ["", "`+`: 측정한 최대 조건까지 SLO를 지킴 (실제 한계는 더 높을 수 있음). 대수는 R*의 75%만 쓰는 기준.", ""]
    return "\n".join(lines)


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--candidates", required=True)
    p.add_argument("--results", required=True, help="측정 결과 목록 JSON")
    p.add_argument("--catalog", default=str(Path(__file__).resolve().parent / "catalog.json"))
    p.add_argument("--results-2", help="추가 측정 결과 목록 JSON (없거나 빈 목록이면 무시)")
    p.add_argument("--followup-only", action="store_true", help="추가로 잴 인스턴스 목록만 followup.json에 씀")
    p.add_argument("--out-dir", required=True)
    a = p.parse_args()
    read = lambda f: json.loads(Path(f).read_text(encoding="utf-8"))  # noqa: E731
    cands, results = read(a.candidates), read(a.results)
    results = [json.loads(r) if isinstance(r, str) else r for r in results]   # Argo는 문자열 목록으로 모아 줌
    catalog = read(a.catalog)["instances"]
    out = Path(a.out_dir)
    out.mkdir(parents=True, exist_ok=True)
    if a.followup_only:
        more = followup(cands, decide(cands, results, catalog), catalog)
        (out / "followup.json").write_text(json.dumps(more), encoding="utf-8")
        print("추가 측정:", more or "없음")
        return
    more = followup(cands, decide(cands, results, catalog), catalog)   # 추가 측정이 실패했으면 '측정 실패'로 보고서에 남게
    if a.results_2:
        text = Path(a.results_2).read_text(encoding="utf-8").strip()
        second = json.loads(text) if text.startswith("[") else []      # 추가 측정이 없으면 Argo가 값을 채우지 않음
        results += [json.loads(r) if isinstance(r, str) else r for r in second]
        cands = {**cands, "candidates": cands["candidates"] + more,
                 "excluded": {k: v for k, v in (cands.get("excluded") or {}).items() if k not in more}}
    d = decide(cands, results, catalog)
    (out / "decision.json").write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
    (out / "report.md").write_text(report_md(cands, d), encoding="utf-8", newline="\n")
    if d["status"] == "ok":
        (out / "values.yaml").write_text(values_yaml(cands, d), encoding="utf-8", newline="\n")
    print(report_md(cands, d))


if __name__ == "__main__":
    main()
