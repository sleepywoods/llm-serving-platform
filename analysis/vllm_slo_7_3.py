"""7-3 추가 측정 반영: N*가 64에서 잘렸던 강한 GPU(g5, g6e)에 N=128·256을 더하고, 긴 요청(입력 512/출력 256)에서도 결론이 유지되는지 본다.

- 데이터: 7-2 closed N=1~64 (results/ec2-vllm/<gpu>/client/raw) + 7-3 N=128·256 (results/ec2-7-3/<gpu>/n128_256)
  - 7-3은 같은 종류의 다른 인스턴스에서 측정 (인스턴스 간 차이는 7-2에서 CV 1~2% 수준)
- 길이 시나리오: Qwen2.5-1.5B 입력 512/출력 256, --max-model-len 768, N=1~256 (results/ec2-7-3/<gpu>/len512_256)
  - g5·g6e에서만 측정 → 두 GPU 사이의 순위만 비교 가능
- 비용 정의는 analysis/vllm_slo.py와 같음. N*만 "SLO 안에서 R*가 최대인 N"으로 수정 (무릎 너머에서 처리량이 감소하므로)
- 표의 N* 뒤 '+'는 측정한 최대 N에서도 SLO 안이었다는 뜻 (실제 한계는 더 클 수 있음)

실행 (저장소 루트에서): python analysis/vllm_slo_7_3.py [λ ...]
"""
import json
import math
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from e1_e2 import PRICE  # noqa: E402
from vllm_slo import SLOS, pct  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
GPUS = {"g4dn": "g4dn.xlarge", "g6": "g6.xlarge", "g5": "g5.xlarge", "g6e": "g6e.xlarge"}
MODELS = {"gpt2-xl": "gpt2-xl", "Qwen2.5-1.5B": "qwen2.5-1.5b"}


def read(files, rows):
    for f in files:
        d = json.loads(f.read_text(encoding="utf-8"))
        s, reqs = d["summary"], d["requests"]
        rows[s["load"]] = {"tok_s": s["tok_s"], "req_s": s["req_s"],
                           "ttft_p95": pct([r["ttft_ms"] for r in reqs], 0.95),
                           "tpot_p95": pct([r["tpot_ms"] for r in reqs], 0.95)}


def load(scenario):
    """{(model, gpu): {N: row}}. scenario = 'base'(128/128) 또는 'len512'"""
    out = {}
    for g in GPUS:
        for k, m in MODELS.items():
            rows = {}
            if scenario == "base":
                read(sorted((ROOT / "results" / "ec2-vllm" / g / "client" / "raw").glob(f"vllm_{k}_closed*_*.json")), rows)
                read(sorted((ROOT / "results" / "ec2-7-3" / g / "n128_256").glob(f"vllm_{k}_closed*_*.json")), rows)
            else:
                read(sorted((ROOT / "results" / "ec2-7-3" / g / "len512_256").glob(f"vllm_{k}_closed*_*.json")), rows)
            if rows:
                out[(m, g)] = rows
    return out


def operating_point(rows, slo):
    # 7-3 수정: "SLO를 지키는 최대 N"이 아니라 "SLO를 지키는 N 중 R*(초당 완료 요청)가 가장 큰 N".
    # N=256처럼 무릎을 넘으면 처리량이 오히려 줄어(예: g5 Qwen 512/256, N=128 17.1 → 256 16.4 req/s) 최대 N이 손해가 됨
    ok = [n for n in rows if rows[n]["ttft_p95"] <= slo["ttft"] and rows[n]["tpot_p95"] <= slo["tpot"]]
    return max(ok, key=lambda n: rows[n]["req_s"]) if ok else None


def report(title, data, users):
    print(f"\n# {title}")
    for m in MODELS.values():
        gs = [g for g in GPUS if (m, g) in data]
        if not gs:
            continue
        loads = sorted({n for g in gs for n in data[(m, g)]})
        print(f"\n### {m}: p95 TTFT / p95 TPOT (ms) / tok/s")
        print("| N | " + " | ".join(gs) + " |\n|---|" + "---|" * len(gs))
        for n in loads:
            cells = []
            for g in gs:
                r = data[(m, g)].get(n)
                cells.append(f"{r['ttft_p95']:.0f} / {r['tpot_p95']:.1f} / {r['tok_s']:,.0f}" if r else "-")
            print(f"| {n} | " + " | ".join(cells) + " |")
    for name, slo in SLOS.items():
        print(f"\n## SLO {name}: p95 TTFT ≤ {slo['ttft']} ms, p95 TPOT ≤ {slo['tpot']} ms")
        print("| 모델 | GPU | N* | R* (req/s) | tok/s | $/1M 출력 토큰 | " + " | ".join(f"{u:g} req/s (대수, $/h)" for u in users) + " |")
        print("|---|---|---|---|---|---|" + "---|" * len(users))
        for m in MODELS.values():
            for g, inst in GPUS.items():
                rows = data.get((m, g))
                if not rows:
                    continue
                n = operating_point(rows, slo)
                if n is None:
                    print(f"| {m} | {g} | 불가 |  |  |  | " + " | ".join("-" for _ in users) + " |")
                    continue
                top = max(rows)
                r = rows[n]
                c = PRICE[inst] / (r["tok_s"] * 3600) * 1e6
                uc = [f"{math.ceil(u / r['req_s'])}대, ${math.ceil(u / r['req_s']) * PRICE[inst]:.2f}" for u in users]
                print(f"| {m} | {g} | {n}{'+' if n == top and n == max(x for x in rows if rows[x]['ttft_p95'] <= slo['ttft'] and rows[x]['tpot_p95'] <= slo['tpot']) else ''} | {r['req_s']:.1f} | {r['tok_s']:,.0f} | {c:.3f} | " + " | ".join(uc) + " |")


def main():
    users = [float(x) for x in sys.argv[1:]] or [1.0, 5.0, 20.0, 100.0]
    report("기준 128/128: 7-2 N≤64 + 7-3 N=128·256 (g5, g6e)", load("base"), users)
    report("길이 시나리오 512/256 (Qwen, g5·g6e)", load("len512"), users)


if __name__ == "__main__":
    main()
