"""SLO 후보별 GPU 운영 지점과 비용 (7-2 모드 B closed 스윕 결과 사용).

운영 지점 N* = 측정한 동시 요청 수(1/4/8/16/32/64) 중 p95 TTFT와 p95 TPOT가 모두 SLO 안인 최대 N.
  - 64에서도 만족하면 "64+" (측정 범위 밖이라 실제 한계는 더 클 수 있음 → 비용은 보수적으로 64 기준)
  - p95는 측정 구간 안에서 끝난 요청(results JSON의 requests)으로 직접 계산 (요약에는 p90/p99만 있음)
비용:
  - 100만 출력 토큰당 = 시간당 가격 / (N*의 처리량 × 3600) × 1e6  (사용률 100% 가정 = 트래픽이 클 때의 극한)
  - 예상 트래픽 λ(초당 요청 수)를 받기 위한 대수 = ceil(λ / R*), R* = N*에서 측정한 초당 완료 요청 수
    시간당 총비용 = 대수 × 가격 → 실제 결정 기준
  - 트래픽을 동시 요청 수가 아니라 초당 요청 수로 받는 이유: 동시 요청 수 = λ × 요청당 시간(리틀의 법칙)이고
    요청당 시간이 GPU마다 달라서, 같은 트래픽이라도 GPU마다 동시 요청 수가 다르다
  - 한계: 측정한 N 단계(1/4/8/16/32/64)에서만 고르므로 R*는 보수적(실제 한계는 다음 단계 사이 어딘가)

실행 (저장소 루트에서): python analysis/vllm_slo.py [λ ...]   (기본 λ = 1 5 20 100 req/s)
"""
import json
import math
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from e1_e2 import PRICE  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
GPUS = {"g4dn": "g4dn.xlarge", "g6": "g6.xlarge", "g5": "g5.xlarge", "g6e": "g6e.xlarge"}
MODELS = {"tinystories-gpt2-30m-sft": "sft30m", "gpt2-medium": "gpt2-medium",
          "gpt2-xl": "gpt2-xl", "Qwen2.5-1.5B": "qwen2.5-1.5b"}
LOADS = [1, 4, 8, 16, 32, 64]

# SLO 후보 (ms). 업계 표준 수치가 아니라 서비스 성격별 예시값
SLOS = {
    "엄격 (실시간 대화)": {"ttft": 200, "tpot": 25},
    "보통 (일반 챗봇)": {"ttft": 500, "tpot": 50},
    "느슨 (백그라운드 생성)": {"ttft": 2000, "tpot": 100},
}


def pct(xs, q):
    """선형 보간 백분위수 (numpy 기본 방식과 같음)"""
    xs = sorted(xs)
    k = (len(xs) - 1) * q
    lo, hi = math.floor(k), math.ceil(k)
    return xs[lo] + (xs[hi] - xs[lo]) * (k - lo)


def load_closed():
    """{(model, gpu): {N: {"tok_s", "ttft_p95", "tpot_p95"}}}"""
    out = {}
    for g in GPUS:
        for f in sorted((ROOT / "results" / "ec2-vllm" / g / "client" / "raw").glob("vllm_*_closed*_*.json")):
            d = json.loads(f.read_text(encoding="utf-8"))
            s, reqs = d["summary"], d["requests"]
            model = next(v for k, v in MODELS.items() if f.name.startswith(f"vllm_{k}_closed"))
            out.setdefault((model, g), {})[s["load"]] = {
                "tok_s": s["tok_s"],
                "req_s": s["req_s"],
                "ttft_p95": pct([r["ttft_ms"] for r in reqs], 0.95),
                "tpot_p95": pct([r["tpot_ms"] for r in reqs], 0.95),
            }
    return out


def operating_point(rows, slo):
    ok = [n for n in LOADS if rows[n]["ttft_p95"] <= slo["ttft"] and rows[n]["tpot_p95"] <= slo["tpot"]]
    return max(ok) if ok else None


def main():
    users = [float(x) for x in sys.argv[1:]] or [1.0, 5.0, 20.0, 100.0]
    data = load_closed()

    print("## 측정값: p95 TTFT / p95 TPOT (ms), 처리량 (tok/s)")
    for m in MODELS.values():
        print(f"\n### {m}")
        print("| N | " + " | ".join(GPUS) + " |")
        print("|---|" + "---|" * len(GPUS))
        for n in LOADS:
            cells = [f"{data[(m, g)][n]['ttft_p95']:.0f} / {data[(m, g)][n]['tpot_p95']:.1f} / {data[(m, g)][n]['tok_s']:,.0f}"
                     for g in GPUS]
            print(f"| {n} | " + " | ".join(cells) + " |")

    for name, slo in SLOS.items():
        print(f"\n## SLO {name}: p95 TTFT ≤ {slo['ttft']} ms, p95 TPOT ≤ {slo['tpot']} ms")
        hdr = "| 모델 | " + " | ".join(f"{g} N* / R* / $/1M" for g in GPUS) + " | $/1M 1등 | " + \
              " | ".join(f"{u:g} req/s 1등 (대수, $/h)" for u in users) + " |"
        print(hdr)
        print("|---|" + "---|" * (len(GPUS) + 1 + len(users)))
        for m in MODELS.values():
            cells, cost, hourly = [], {}, {u: {} for u in users}
            for g, inst in GPUS.items():
                rows = data[(m, g)]
                n = operating_point(rows, slo)
                if n is None:
                    cells.append("불가")
                    continue
                c = PRICE[inst] / (rows[n]["tok_s"] * 3600) * 1e6
                cost[g] = c
                r = rows[n]["req_s"]
                for u in users:
                    k = math.ceil(u / r)
                    hourly[u][g] = (k * PRICE[inst], k)
                cells.append(f"{'64+' if n == 64 else n} / {r:.1f} / {c:.3f}")
            best = min(cost, key=cost.get) if cost else "-"
            ucells = []
            for u in users:
                if hourly[u]:
                    g = min(hourly[u], key=lambda x: hourly[u][x][0])
                    ucells.append(f"{g} ({hourly[u][g][1]}대, ${hourly[u][g][0]:.2f})")
                else:
                    ucells.append("-")
            print(f"| {m} | " + " | ".join(cells) + f" | {best} | " + " | ".join(ucells) + " |")


if __name__ == "__main__":
    main()
