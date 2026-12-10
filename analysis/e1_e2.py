"""E1/E2 분석: CloudGPUFit 예측 vs HF 실측 (모드 A).

1단계: 예측과 실측을 조건(모델, 배치, 인스턴스)별로 짝지어 표로 출력한다.
  - 예측: docs/experiments/e1/pred_*.json (CloudGPUFit 원본, 반올림 전 값)
  - 실측: results/ec2/<인스턴스>/summary.csv (transformers 4.45.1 행만, 같은 조건이 여러 번이면 첫 측정)

실행 (저장소 루트에서): python analysis/e1_e2.py
"""
import csv
import json
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PRED_DIR = ROOT / "docs" / "experiments" / "e1"
MEAS_DIR = ROOT / "results" / "ec2"

# HF 모델 ID → 표에 쓸 짧은 이름 (예측 JSON과 실측 CSV 모두 HF ID를 쓴다)
SHORT = {
    "skmbkang/tinystories-gpt2-30m-sft": "sft30m",
    "openai-community/gpt2-medium": "gpt2-medium",
    "openai-community/gpt2-xl": "gpt2-xl",
    "Qwen/Qwen2.5-1.5B": "qwen2.5-1.5b",
}
MODELS = list(SHORT.values())
INSTANCES = ["g4dn.xlarge", "g5.xlarge", "g6.xlarge", "g6e.xlarge"]
TRANSFORMERS = "4.45.1"   # 예측기 보정 조건과 같은 버전만 E1에 사용
TS_FMT = "%Y%m%dT%H%M%SZ"  # hf_generate.py / sweep.py의 UTC 시각 형식
GPU_BOUND_UTIL = 80       # GPU util(%) 이상이면 GPU 병목, 미만이면 CPU(host) 병목으로 분류
# us-east-1 온디맨드 $/h. 출처: CloudGPUFit aws_pricing.py의 AWS Pricing API 캐시(us-east-1.json), 외부 추적 사이트와 일치
PRICE = {"g4dn.xlarge": 0.526, "g5.xlarge": 1.006, "g6.xlarge": 0.8048, "g6e.xlarge": 1.861}
TOKENS_OUT = 128          # 요청 1번(배치 1개)당 생성 토큰 수 = 배치 × 128


def load_predictions():
    """{(model, batch, instance): {...}} — 보정 후 예측과 보정 전(Decode Ridge 미적용) 예측을 함께 담는다."""
    preds = {}
    for f in sorted(PRED_DIR.glob("pred_*.json")):
        runtime = json.loads(f.read_text(encoding="utf-8"))["eager"]["runtime"]
        model = SHORT[runtime["model"]]
        for p in runtime["predictions"]:
            corr = p.get("decode_correction") or {}
            median = p["predicted_median_ms"]
            # 보정 전 = 전체 예측에서 decode 부분만 보정 전 값으로 되돌린 것 (prefill 등은 그대로)
            no_ridge = median
            if corr.get("applied"):
                no_ridge = median - corr["corrected_decode_ms"] + corr["baseline_decode_ms"]
            key = (model, p["batch_size"], p["target_instance"])
            preds[key] = {
                "pred": median,
                "pred_no_ridge": no_ridge,
                "ridge_ratio": corr.get("mean_correction_ratio"),
                "arch_status": p["architecture_validation_status"],
            }
    return preds


def sweep_windows(inst_dir):
    """sweep 로그마다 (시작, 끝) 시각. 시작은 파일 이름, 끝은 시작 + 조건별 소요 시간 합 + 여유 60초."""
    windows = []
    for f in sorted(inst_dir.glob("sweep_*.jsonl")):
        start = datetime.strptime(f.stem.removeprefix("sweep_"), TS_FMT)
        lines = [json.loads(l) for l in f.read_text(encoding="utf-8").splitlines() if l.strip()]
        windows.append((start, start + timedelta(seconds=sum(l["elapsed_s"] for l in lines) + 60)))
    return windows


def load_measurements():
    """{(model, batch, instance): {...}} — summary.csv의 한 행.
    규칙: sweep 안에서 잰 행만 사용(단독 시험 실행 제외), 같은 조건이 여러 번이면 가장 먼저 잰 sweep 행(본 측정).
    """
    meas = {}
    for f in sorted(MEAS_DIR.glob("*/summary.csv")):
        windows = sweep_windows(f.parent)
        with open(f, encoding="utf-8", newline="") as fh:
            rows = sorted(csv.DictReader(fh), key=lambda r: r["timestamp_utc"])
        for r in rows:
            if r["transformers"] != TRANSFORMERS:
                continue   # g4dn 버전 A/B의 5.18.0 행 제외
            t = datetime.strptime(r["timestamp_utc"], TS_FMT)
            if not any(a <= t <= b for a, b in windows):
                continue   # sweep 밖 = 단독 시험 실행
            key = (SHORT[r["model"]], int(r["batch"]), r["instance_type"])
            meas.setdefault(key, {
                "meas": float(r["median"]),
                "cv": float(r["cv"]),
                "util": float(r["gpu_util_mean"]),
            })
    return meas


def pair(preds, meas):
    """예측·실측이 모두 있는 조건만 짝짓고, 한쪽에만 있는 조건은 경고로 알린다."""
    keys = sorted(set(preds) | set(meas),
                  key=lambda k: (MODELS.index(k[0]), k[1], INSTANCES.index(k[2])))
    rows, missing = [], []
    for k in keys:
        if k in preds and k in meas:
            rows.append({"model": k[0], "batch": k[1], "instance": k[2], **preds[k], **meas[k]})
        else:
            missing.append((k, "pred" if k in preds else "meas"))
    return rows, missing


def ape(pred, meas):
    """절대 백분율 오차 |예측 − 실측| / 실측. 실측을 기준(분모)으로 쓴다."""
    return abs(pred - meas) / meas


def mape_table(rows):
    """그룹별 MAPE (보정 후 / 보정 전). 그룹: 전체, 모델, 인스턴스, 병목 유형, 구조 검증 여부."""
    groups = {"all": lambda r: "all",
              "model": lambda r: r["model"],
              "instance": lambda r: r["instance"],
              "bottleneck": lambda r: "gpu" if r["util"] >= GPU_BOUND_UTIL else "cpu(host)",
              "architecture": lambda r: r["arch_status"]}
    print(f"\n{'group':<13}{'value':<28}{'n':>3}{'MAPE':>8}{'no_ridge':>10}{'max APE':>9}")
    for gname, keyfn in groups.items():
        buckets = {}
        for r in rows:
            buckets.setdefault(keyfn(r), []).append(r)
        for value, rs in buckets.items():
            a = [ape(r["pred"], r["meas"]) for r in rs]
            a_nr = [ape(r["pred_no_ridge"], r["meas"]) for r in rs]
            print(f"{gname:<13}{value:<28}{len(rs):>3}{sum(a) / len(a):>8.1%}"
                  f"{sum(a_nr) / len(a_nr):>10.1%}{max(a):>9.1%}")


def ranks(values):
    """작은 값이 1등. 예: [30, 10, 20] → [3, 1, 2]. (실측 median은 연속값이라 동률은 가정하지 않음)"""
    order = sorted(range(len(values)), key=lambda i: values[i])
    r = [0] * len(values)
    for rank, i in enumerate(order, start=1):
        r[i] = rank
    return r


def spearman(x, y):
    """순위 상관: 두 값 목록을 각각 순위로 바꾼 뒤 1 − 6Σd² / (n(n² − 1)).
    d = 같은 인스턴스의 예측 순위 − 실측 순위. 순서가 완전히 같으면 1, 완전히 반대면 −1."""
    rx, ry = ranks(x), ranks(y)
    n = len(x)
    d2 = sum((a - b) ** 2 for a, b in zip(rx, ry))
    return 1 - 6 * d2 / (n * (n * n - 1))


def usd_per_mtok(ms, instance, batch):
    """생성 토큰 100만 개당 비용($). = (시간 × 시간당 가격) / 생성 토큰 수 × 1e6"""
    return ms / 3.6e6 * PRICE[instance] / (batch * TOKENS_OUT) * 1e6


def rank_table(rows, pred_key="pred", by_cost=False):
    """E2: 조건(모델, 배치)마다 인스턴스 4개의 예측 순위 vs 실측 순위.
    - by_cost=False: 시간 순위 (가장 빠른 인스턴스)
    - by_cost=True : 비용 순위 (시간 × 가격, 같은 조건 안에서는 100만 토큰당 비용과 순서가 같음) — 7-5의 실제 결정 기준
    - top-k: 실측 1등이 예측 상위 k개 안에 있는가 (7-5에서 몇 개를 부하 테스트할지)
    - regret: 예측 1등을 골랐을 때 실측 1등보다 얼마나 손해인가 (시간 순위면 느린 정도, 비용 순위면 더 드는 비용)"""
    print(f"\n[E2 {'cost' if by_cost else 'time'} rank, prediction = {pred_key}]")
    print(f"{'model':<13}{'B':>3}  {'pred order':<24}{'meas order':<24}{'rho':>6}{'top1':>5}{'top2':>5}"
          f"{'top3':>5}{'regret':>8}")
    conds = sorted({(r["model"], r["batch"]) for r in rows}, key=lambda c: (MODELS.index(c[0]), c[1]))
    stats = []
    for m, b in conds:
        rs = sorted([r for r in rows if r["model"] == m and r["batch"] == b],
                    key=lambda r: INSTANCES.index(r["instance"]))
        w = [PRICE[r["instance"]] if by_cost else 1.0 for r in rs]   # 비용 순위면 가격을 곱함
        pred = [r[pred_key] * wi for r, wi in zip(rs, w)]
        meas = [r["meas"] * wi for r, wi in zip(rs, w)]
        names = [r["instance"].split(".")[0] for r in rs]
        p_rank = ranks(pred)
        true_best = min(range(len(rs)), key=lambda i: meas[i])
        pred_best = min(range(len(rs)), key=lambda i: pred[i])
        hit = {k: p_rank[true_best] <= k for k in (1, 2, 3)}
        regret = meas[pred_best] / meas[true_best] - 1
        rho = spearman(pred, meas)
        stats.append((rho, hit, regret))
        fmt = lambda vals: "<".join(names[i] for i in sorted(range(len(vals)), key=lambda i: vals[i]))
        print(f"{m:<13}{b:>3}  {fmt(pred):<24}{fmt(meas):<24}{rho:>6.2f}"
              + "".join(f"{'O' if hit[k] else 'x':>5}" for k in (1, 2, 3)) + f"{regret:>+8.1%}")
    n = len(stats)
    print(f"{'summary':<16}{'':<48}{sum(s[0] for s in stats) / n:>6.2f}"
          + "".join(f"{sum(s[1][k] for s in stats) / n:>5.0%}" for k in (1, 2, 3))
          + f"{sum(s[2] for s in stats) / n:>+8.1%}   (rho mean, top-k hit rate, mean regret; max regret "
          + f"{max(s[2] for s in stats):+.1%})")
    return stats


def print_pairs(rows):
    print(f"{'model':<13}{'B':>3} {'instance':<12}{'pred':>8}{'meas':>8}{'err':>8}"
          f"{'no_ridge':>10}{'err_nr':>8}{'ratio':>7}{'util':>6}{'cv':>6}")
    for r in rows:
        err = r["pred"] / r["meas"] - 1          # 예측/실측 − 1: +면 과대 예측
        err_nr = r["pred_no_ridge"] / r["meas"] - 1
        print(f"{r['model']:<13}{r['batch']:>3} {r['instance']:<12}{r['pred']:>8.0f}{r['meas']:>8.0f}"
              f"{err:>+8.1%}{r['pred_no_ridge']:>10.0f}{err_nr:>+8.1%}{r['ridge_ratio']:>7.2f}"
              f"{r['util']:>6.0f}{r['cv']:>6.2f}")


def main():
    rows, missing = pair(load_predictions(), load_measurements())
    print_pairs(rows)
    print(f"\npaired: {len(rows)} / expected {len(MODELS) * 3 * len(INSTANCES)}")
    for k, only in missing:
        print(f"WARNING: only {only}: {k}")
    mape_table(rows)   # E1
    rank_table(rows, "pred")            # E2: CloudGPUFit 공식 예측 (Decode Ridge 보정 후)
    rank_table(rows, "pred_no_ridge")   # 참고: 보정 전 예측으로 골랐다면
    rank_table(rows, "pred", by_cost=True)            # 7-5 결정 기준: 비용 순위
    rank_table(rows, "pred_no_ridge", by_cost=True)
    cost_table(rows)


def cost_table(rows):
    """실측 기준 100만 토큰당 비용($): 조건별로 인스턴스 4개를 나란히."""
    print(f"\n[measured $ per 1M generated tokens]")
    print(f"{'model':<13}{'B':>3}" + "".join(f"{i.split('.')[0]:>9}" for i in INSTANCES) + "   cheapest")
    conds = sorted({(r["model"], r["batch"]) for r in rows}, key=lambda c: (MODELS.index(c[0]), c[1]))
    for m, b in conds:
        cost = {r["instance"]: usd_per_mtok(r["meas"], r["instance"], b)
                for r in rows if r["model"] == m and r["batch"] == b}
        best = min(cost, key=cost.get)
        print(f"{m:<13}{b:>3}" + "".join(f"{cost[i]:>9.2f}" for i in INSTANCES) + f"   {best.split('.')[0]}")


if __name__ == "__main__":
    main()
