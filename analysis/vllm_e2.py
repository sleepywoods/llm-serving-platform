"""E2 최종: CloudGPUFit 예측 순위(모드 A 기준) vs vLLM 실측 순위 (GPU 4종).

- 예측: docs/experiments/e1/pred_*.json (e1_e2.load_predictions 재사용)
- vLLM 실측: results/ec2-vllm/<gpu>/joined.csv (analysis/vllm_report.py가 만든 표)
  - burst B=1/8/32의 makespan → 예측과 같은 조건(고정 배치)의 시간·비용
  - closed N=1..64의 처리량 → 서빙 조건(동시 요청)의 비용

실행 (저장소 루트에서): python analysis/vllm_e2.py
"""
import csv
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from e1_e2 import PRICE, load_predictions  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
GPUS = {"g4dn": "g4dn.xlarge", "g6": "g6.xlarge", "g5": "g5.xlarge", "g6e": "g6e.xlarge"}
NAME = {"tinystories-gpt2-30m-sft": "sft30m", "gpt2-medium": "gpt2-medium", "gpt2-xl": "gpt2-xl", "Qwen2.5-1.5B": "qwen2.5-1.5b"}
MODELS = list(NAME.values())
SHORT_GPU = {v: k for k, v in GPUS.items()}


def load_vllm():
    """{(model, mode, load, instance): row}"""
    out = {}
    for g, inst in GPUS.items():
        for r in csv.DictReader(open(ROOT / "results" / "ec2-vllm" / g / "joined.csv", encoding="utf-8")):
            out[(NAME[r["model"]], r["mode"], int(r["load"]), inst)] = r
    return out


def cost_from_tok_s(tok_s, inst):
    return PRICE[inst] / (tok_s * 3600) * 1e6


def order(d):
    """{inst: value} → 값이 작은 순서의 인스턴스 목록"""
    return sorted(d, key=d.get)


def fmt_order(o):
    return "<".join(SHORT_GPU[i] for i in o)


def rank_compare(title, pred_vals, meas_vals):
    """pred_vals, meas_vals: {(model, B): {inst: value}} (작을수록 좋음)"""
    print(f"\n## {title}")
    print("| 모델 | B | 예측 순서 | vLLM 실측 순서 | top-1 | top-2 | top-2 선택 시 손해 |")
    print("|---|---|---|---|---|---|---|")
    hit1 = hit2 = n = 0
    regrets = []
    for key in sorted(meas_vals, key=lambda k: (MODELS.index(k[0]), k[1])):
        p, m = pred_vals[key], meas_vals[key]
        po, mo = order(p), order(m)
        best = mo[0]
        h1, h2 = po[0] == best, best in po[:2]
        # top-2를 실측해서 그중 싼 쪽을 고른다고 가정 → 손해 = 그 값 / 실측 1등 − 1
        chosen = min(po[:2], key=m.get)
        regret = m[chosen] / m[best] - 1
        hit1 += h1; hit2 += h2; n += 1; regrets.append(regret)
        print(f"| {key[0]} | {key[1]} | {fmt_order(po)} | {fmt_order(mo)} | {'O' if h1 else 'x'} | {'O' if h2 else 'x'} | {regret:+.0%} |")
    print(f"\ntop-1 {hit1}/{n}, top-2 {hit2}/{n}, 평균 손해 {sum(regrets) / n:+.1%}, 최대 {max(regrets):+.0%}")


def main():
    preds = load_predictions()
    vl = load_vllm()
    insts = list(GPUS.values())

    pred_t, meas_t, pred_c, meas_c = {}, {}, {}, {}
    for model in MODELS:
        for b in (1, 8, 32):
            pt = {i: preds[(model, b, i)]["pred"] for i in insts}
            mt = {i: float(vl[(model, "burst", b, i)]["makespan"]) for i in insts}
            pred_t[(model, b)] = pt
            meas_t[(model, b)] = mt
            # 비용 = 시간 × 시간당 가격 (토큰 수는 GPU 간 같으므로 순위에는 영향 없음)
            pred_c[(model, b)] = {i: pt[i] * PRICE[i] for i in insts}
            meas_c[(model, b)] = {i: mt[i] * PRICE[i] for i in insts}

    rank_compare("E2 시간 순위: 예측(모드 A) vs vLLM burst makespan", pred_t, meas_t)
    rank_compare("E2 비용 순위: 예측(모드 A) vs vLLM burst (시간 × 가격)", pred_c, meas_c)

    print("\n## vLLM closed: 동시 요청 수별 100만 출력 토큰당 비용 ($), 1등 굵게")
    for model in MODELS:
        print(f"\n### {model}")
        print("| N | " + " | ".join(SHORT_GPU[i] for i in insts) + " | 1등 | 예측 top-2 포함 |")
        print("|---|" + "---|" * (len(insts) + 2))
        pred_top2 = order(pred_c[(model, 32)])[:2]   # 가장 큰 배치의 예측 비용 top-2
        for n in (1, 4, 8, 16, 32, 64):
            c = {i: cost_from_tok_s(float(vl[(model, "closed", n, i)]["tok_s"]), i) for i in insts}
            best = order(c)[0]
            cells = [f"**{c[i]:.3f}**" if i == best else f"{c[i]:.3f}" for i in insts]
            print(f"| {n} | " + " | ".join(cells) + f" | {SHORT_GPU[best]} | {'O' if best in pred_top2 else 'x'} |")
        print(f"(예측 비용 top-2, B=32 기준: {', '.join(SHORT_GPU[i] for i in pred_top2)})")


if __name__ == "__main__":
    main()
