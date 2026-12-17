"""AWS 청구액을 항목별·단계별로 묶고 그래프를 그린다. 저장소 루트에서: python analysis/cost_report.py
원자료 docs/cost/daily-usage.csv: Cost Explorer의 날짜(UTC) × 사용 유형별 금액. 크레딧 적용 전, us-east-1, 2026-12-07~16
"""
import csv
from collections import defaultdict

from result_charts import BLUE, INK, ROOT, SUB, plt, save

GROUPS = [   # (항목, 사용 유형에 들어 있는 글자). 위에서부터 먼저 맞는 것
    ("GPU 서버", ("BoxUsage:g",)),
    ("클러스터 기본 (EKS, CPU 노드, NAT·ALB 시간)", ("BoxUsage:m7i", "EKS-Hours", "NatGateway-Hours", "LoadBalancerUsage", "LCUUsage")),
    ("데이터 전송 (NAT 통과, AZ 간, 공인 IP)", ("NatGateway-Bytes", "Regional-Bytes")),
    ("이미지 사전 적재 실험 (스냅샷)", ("VolumeInitialization", "FastSnapshotRestore", "SnapshotUsage")),
    ("부하 발생 서버", ("BoxUsage:c7i",)),
    ("디스크, 공인 IP, 저장소, 기타", ("",)),
]
STAGES = [("7-1~7-3", "2026-12-07", "2026-12-12"), ("7-4", "2026-12-13", "2026-12-15"), ("7-4 마무리 + 7-5 파이프라인", "2026-12-16", "2026-12-16")]


def main():
    rows = list(csv.DictReader(open(ROOT / "docs/cost/daily-usage.csv", encoding="utf-8")))
    by, stage = defaultdict(float), defaultdict(lambda: defaultdict(float))
    for r in rows:
        c = float(r["cost_usd"])
        g = next(name for name, keys in GROUPS if any(k in r["usage_type"] for k in keys))
        s = next(n for n, a, b in STAGES if a <= r["date_utc"] <= b)
        by[g] += c
        stage[s][g] += c
    total = sum(by.values())
    for g, _ in GROUPS:
        print(f"{by[g]:6.2f} {by[g] / total:4.0%}  {g}")
    print(f"{total:6.2f}")
    for s, v in stage.items():
        print(s, f"{sum(v.values()):.2f}", {k.split(" (")[0]: round(x, 2) for k, x in v.items()})

    names = sorted((g for g, _ in GROUPS), key=lambda g: -by[g])
    fig, ax = plt.subplots(figsize=(9, 3.9))
    ax.barh(range(len(names)), [by[g] for g in names], height=0.55, color=BLUE)
    for i, g in enumerate(names):
        ax.text(by[g] + total * 0.008, i, f"${by[g]:.2f}  ({by[g] / total:.0%})", va="center", color=INK)
    ax.set_yticks(range(len(names)), names)
    ax.tick_params(axis="y", length=0, colors=SUB)
    ax.set_xlim(0, max(by.values()) * 1.25)
    ax.invert_yaxis(); ax.set_xticks([]); ax.spines["bottom"].set_visible(False)
    fig.subplots_adjust(left=0.40, right=0.99, top=0.80, bottom=0.03)
    save(fig, "cost-breakdown", "비용의 절반은 GPU 서버, 나머지 절반은 그 주변에서 나갔다",
         f"2026-12-07~16 청구액 ${total:.2f} (크레딧 적용 전)")


if __name__ == "__main__":
    main()
