"""모드 B (vLLM) 결과 정리: GPU 한 종의 클라이언트 결과 + 서버 monitor를 측정 구간으로 붙이고, 모드 A(HF)와 비교.

  python analysis/vllm_report.py g4dn
  python analysis/vllm_report.py g6 triton      # 통제 조건: client/triton, server_meta_*_triton.json
입력:  results/ec2-vllm/<gpu>/client/raw/vllm_*.json   (클라이언트 결과, summary에 window_start/end_epoch)
       results/ec2-vllm/<gpu>/server/raw/server_monitor.jsonl, server_meta_*.json
       results/ec2/<gpu>/summary.csv                    (모드 A, transformers 4.45.1 행만)
출력:  표준 출력(마크다운 표) + results/ec2-vllm/<gpu>/joined.csv
"""
import csv
import json
import statistics
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MODELS = ["tinystories-gpt2-30m-sft", "gpt2-medium", "gpt2-xl", "Qwen2.5-1.5B"]
SHORT = {"tinystories-gpt2-30m-sft": "sft30m", "gpt2-medium": "gpt2-medium", "gpt2-xl": "gpt2-xl", "Qwen2.5-1.5B": "Qwen2.5-1.5B"}


def load_monitor(path):
    rows = [json.loads(l) for l in open(path, encoding="utf-8")]
    return rows


def window_stats(mon, t0, t1):
    """측정 구간 [t0, t1] 안의 monitor 평균. 프로세스 CPU는 이름별 합 (코어 1개 = 100%)."""
    rs = [r for r in mon if t0 <= r["t"] <= t1]
    if not rs:
        return {}
    g = lambda k: statistics.fmean((r["gpu"].get(k) or 0) for r in rs)
    procs = defaultdict(float)
    for r in rs:
        for k, v in r["procs"].items():
            procs[k.split(":")[0]] += v / len(rs)
    return {"n_samples": len(rs), "gpu_util": g("gpu_util"), "sm_mhz": g("sm_mhz"), "power_w": g("power_w"),
            "api_cpu": procs.get("api_server", 0.0), "engine_cpu": procs.get("VLLM", 0.0)}


def load_hf(gpu):
    """모드 A median (4.45.1). 같은 조건이 여러 번이면 median의 중앙값."""
    p = ROOT / "results" / "ec2" / gpu / "summary.csv"
    acc = defaultdict(list)
    for r in csv.DictReader(open(p, encoding="utf-8")):
        if r["transformers"] == "4.45.1":
            acc[(r["model"].split("/")[-1], int(r["batch"]))].append(float(r["median"]))
    return {k: statistics.median(v) for k, v in acc.items()}


def main():
    gpu = sys.argv[1] if len(sys.argv) > 1 else "g4dn"
    sub = sys.argv[2] if len(sys.argv) > 2 else "raw"          # client/<sub>
    suffix = "" if sub == "raw" else f"_{sub}"                  # 메타·출력 파일 접미사
    base = ROOT / "results" / "ec2-vllm" / gpu
    mon = load_monitor(base / "server" / "raw" / "server_monitor.jsonl")
    hf = load_hf(gpu)

    rows = []
    for f in sorted((base / "client" / sub).glob("vllm_*.json")):
        d = json.load(open(f, encoding="utf-8"))
        s, cfg = d["summary"], d["config"]
        model = cfg["model"].split("/")[-1]
        mode = cfg["mode"]
        w = window_stats(mon, s["window_start_epoch"], s["window_end_epoch"])
        rows.append({"model": model, "mode": mode, "load": s["load"], "errors": s["errors"],
                     "makespan": s.get("makespan_median"), "tok_s": s["tok_s"],
                     "ttft_p50": s["ttft_p50"], "tpot_p50": s["tpot_p50"], "itl_p99": s["itl_p99"],
                     "server_ttft": s["server_ttft_mean"], "server_queue": s["server_queue_mean"],
                     "tok_per_chunk": s["tok_per_chunk"], "client_cpu": s["client_cpu_pct"],
                     **{k: w.get(k) for k in ["gpu_util", "sm_mhz", "power_w", "api_cpu", "engine_cpu", "n_samples"]},
                     "file": f.name})
    order = {m: i for i, m in enumerate(MODELS)}
    rows.sort(key=lambda r: (order.get(r["model"], 99), r["mode"] != "burst", r["load"]))

    out = base / f"joined{suffix}.csv"
    with open(out, "w", newline="", encoding="utf-8") as fh:
        wr = csv.DictWriter(fh, fieldnames=list(rows[0]))
        wr.writeheader()
        wr.writerows(rows)

    f1 = lambda x, n=1: "-" if x is None else f"{x:,.{n}f}"
    print(f"## {gpu}: 서버 메타")
    print("| 모델 | 백엔드 | KV 토큰 | 최대 동시 | 준비 s | 엔진 초기화 s |")
    print("|---|---|---|---|---|---|")
    for m in MODELS:
        p = base / "server" / "raw" / f"server_meta_{m}{suffix}.json"
        if p.exists():
            md = json.load(open(p, encoding="utf-8"))
            print(f"| {SHORT[m]} | {md.get('attention_backend')} | {md.get('kv_cache_tokens')} | {md.get('max_concurrency')} "
                  f"| {md.get('ready_s')} | {md.get('engine_init_s')} |")

    print(f"\n## {gpu}: E3 HF eager(4.45.1) vs vLLM burst (makespan ms)")
    print("| 모델 | B | HF | vLLM | 배율 |")
    print("|---|---|---|---|---|")
    for r in rows:
        if r["mode"] == "burst":
            h = hf.get((r["model"], r["load"]))
            ratio = f"{h / r['makespan']:.2f}" if h else "-"
            print(f"| {SHORT[r['model']]} | {r['load']} | {f1(h, 0)} | {f1(r['makespan'], 0)} | {ratio} |")

    print(f"\n## {gpu}: 조건별 결과 + 서버 monitor (측정 구간 평균)")
    print("| 모델 | 조건 | tok/s | TTFT p50 | TPOT p50 | ITL p99 | 서버 queue | 덩어리당 | GPU util % | SM MHz | W | API CPU % | Engine CPU % | 클라 CPU % |")
    print("|---|---|---|---|---|---|---|---|---|---|---|---|---|---|")
    for r in rows:
        print(f"| {SHORT[r['model']]} | {r['mode']} {r['load']} | {f1(r['tok_s'], 0)} | {f1(r['ttft_p50'])} | {f1(r['tpot_p50'], 2)} "
              f"| {f1(r['itl_p99'])} | {f1(r['server_queue'], 2)} | {r['tok_per_chunk']:.2f} | {f1(r['gpu_util'])} | {f1(r['sm_mhz'], 0)} "
              f"| {f1(r['power_w'])} | {f1(r['api_cpu'], 0)} | {f1(r['engine_cpu'], 0)} | {f1(r['client_cpu'], 0)} |")

    print(f"\n## {gpu}: closed 스윕의 요청당 TPOT 증가 (N=1 → 64)")
    for m in MODELS:
        c = {r["load"]: r for r in rows if r["model"] == m and r["mode"] == "closed"}
        if 1 in c and 64 in c:
            slope = (c[64]["tpot_p50"] - c[1]["tpot_p50"]) / 63
            print(f"- {SHORT[m]}: TPOT {c[1]['tpot_p50']:.2f} → {c[64]['tpot_p50']:.2f} ms, 요청당 +{slope:.3f} ms, "
                  f"처리량 {c[1]['tok_s']:,.0f} → {c[64]['tok_s']:,.0f} tok/s")
    print(f"\njoined: {out.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
