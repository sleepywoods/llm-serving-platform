"""README와 보고서의 결과 그래프 4장. 저장소 루트에서: python analysis/result_charts.py
  cost-by-traffic  gpt2-xl, 트래픽별 GPU 비용     원자료 results/ec2-vllm, results/ec2-7-3
  load-curve       gpt2-xl, 처리량과 TTFT p95     같음
  canary           E19 요청 결과의 시간 변화      docs/experiments/7-5/e19-timeline.csv (10초 단위 집계)
  cold-start       E9 2단계 구간별 시간           docs/experiments/7-4/e9-cold-start.md의 표
"""
import csv
import math
import sys
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import Patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from e1_e2 import PRICE  # noqa: E402
from vllm_slo import SLOS  # noqa: E402
from vllm_slo_7_3 import GPUS, load, operating_point  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "docs" / "charts"
INK, SUB, GRID = "#191919", "#666666", "#e6e6e6"
BLUE, ORANGE, AQUA, YELLOW, RED, REST = "#257de0", "#f47230", "#00b894", "#f2a600", "#ec4647", "#c9ced6"
NAMES = {"g4dn": "g4dn (T4)", "g6": "g6 (L4)", "g5": "g5 (A10G)", "g6e": "g6e (L40S)"}
SLO = next(v for k, v in SLOS.items() if k.startswith("보통"))
HEADROOM = 0.75      # onboarding/decide.py와 같은 여유
plt.rcParams.update({"font.family": "Malgun Gothic", "axes.unicode_minus": False, "font.size": 11, "text.color": INK,
                     "axes.labelcolor": SUB, "xtick.color": SUB, "ytick.color": SUB, "axes.edgecolor": GRID,
                     "axes.spines.top": False, "axes.spines.right": False, "grid.color": GRID, "axes.axisbelow": True})


def save(fig, name, title, sub):
    h = fig.get_figheight()
    fig.text(0.02, 1 - 0.12 / h, title, fontsize=15, fontweight="bold", va="top")
    fig.text(0.02, 1 - 0.47 / h, sub, fontsize=10.5, color=SUB, va="top")
    OUT.mkdir(exist_ok=True)
    fig.savefig(OUT / f"{name}.png", dpi=150, facecolor="white")
    plt.close(fig)


def cost_by_traffic(data):
    cap = {g: data[g][operating_point(data[g], SLO)]["req_s"] for g in GPUS}
    fig, axes = plt.subplots(1, 4, figsize=(11, 3.7))
    for ax, rps in zip(axes, (1, 5, 15, 100)):
        n = {g: math.ceil(rps / (cap[g] * HEADROOM)) for g in GPUS}
        cost = {g: n[g] * PRICE[GPUS[g]] for g in GPUS}
        best = min(cost, key=cost.get)
        print(rps, {g: (n[g], round(cost[g], 2)) for g in GPUS}, "→", best)
        ax.barh(range(4), list(cost.values()), height=0.5, color=[BLUE if g == best else REST for g in GPUS])
        for i, g in enumerate(GPUS):
            ax.text(cost[g] + max(cost.values()) * 0.04, i, f"${cost[g]:.2f}", va="center", fontsize=10.5,
                    color=INK if g == best else SUB, fontweight="bold" if g == best else "normal")
        ax.set_yticks(range(4), [f"{NAMES[g].split()[0]} × {n[g]}" for g in GPUS])
        ax.set_xlim(0, max(cost.values()) * 1.42); ax.invert_yaxis(); ax.set_xticks([])
        ax.spines["bottom"].set_visible(False); ax.tick_params(length=0)
        ax.set_title(f"초당 {rps}요청", loc="left", fontsize=12, color=INK)
    fig.subplots_adjust(left=0.085, right=0.99, top=0.70, bottom=0.04, wspace=0.62)
    save(fig, "cost-by-traffic", "트래픽에 따라 가장 싼 GPU가 달라진다",
         "gpt2-xl에 필요한 서버 대수와 시간당 비용. 파란색이 가장 싼 조합. 칸마다 막대의 눈금이 다름")


def load_curve(data):
    fig, ax = plt.subplots(figsize=(9, 5.2))
    off = {"g4dn": (-4, 10, "left"), "g6": (0, 16, "center"), "g5": (10, 0, "left"), "g6e": (-4, 14, "center")}
    for g, c in zip(GPUS, (BLUE, ORANGE, AQUA, YELLOW)):
        ns = sorted(data[g])
        x, y = [data[g][n]["tok_s"] for n in ns], [data[g][n]["ttft_p95"] for n in ns]
        ax.plot(x, y, color=c, lw=2, marker="o", ms=8, mec="white", mew=1.5, label=NAMES[g])
        dx, dy, ha = off[g]
        ax.annotate(f"{NAMES[g]}, 동시 {ns[-1]}", (x[-1], y[-1]), (dx, dy), textcoords="offset points", ha=ha, fontsize=10.5)
    ax.axhline(SLO["ttft"], color=SUB, lw=1.5, ls=(0, (4, 2.7)), zorder=1)
    ax.text(7900, SLO["ttft"] + 15, f"기준 {SLO['ttft']} ms", ha="right", color=SUB, fontsize=10.5)
    ax.set_xlim(0, 7900); ax.set_ylim(0, 1200); ax.grid(axis="y")
    ax.xaxis.set_major_formatter(lambda v, _: f"{v:,.0f}"); ax.yaxis.set_major_formatter(lambda v, _: f"{v:,.0f}")
    ax.set_xlabel("처리량 (초당 생성 토큰)"); ax.set_ylabel("첫 토큰까지 p95 (ms)"); ax.tick_params(length=0)
    ax.legend(frameon=False, loc="upper right")
    fig.subplots_adjust(left=0.09, right=0.98, top=0.83, bottom=0.11)
    save(fig, "load-curve", "강한 GPU는 더 많이 처리하면서 기준도 지킨다",
         "gpt2-xl. 점은 왼쪽부터 동시 요청 1, 4, 8, 16, 32, 64개. g5와 g6e는 128, 256개까지 측정")


def timeline():
    """원자료가 있으면 10초 단위로 다시 집계"""
    path = ROOT / "docs/experiments/7-5/e19-timeline.csv"
    raw = {k: ROOT / f"results/raw/onboarding/{f}.log" for k, f in (("none", "e19-d"), ("canary", "e19-b"))}
    if all(p.exists() for p in raw.values()):
        with open(path, "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f, lineterminator="\n"); w.writerow(["run", "start_s", "ok", "failed"])
            for k, p in raw.items():
                r = [x[x.index("R,"):].split(",") for x in p.read_text(encoding="utf-8").splitlines() if "R," in x]
                r = [(float(x[1]), x[2] == "200") for x in r]
                t0 = min(t for t, _ in r); bins = {}
                for t, ok in r:
                    bins.setdefault(int((t - t0) // 10) * 10, [0, 0])[0 if ok else 1] += 1
                for b, (ok, bad) in sorted(bins.items()):
                    w.writerow([k, b, ok, bad])
    return list(csv.DictReader(open(path, encoding="utf-8")))


def canary():
    rows = timeline()
    fig, axes = plt.subplots(2, 1, figsize=(9, 5.4), sharex=True, sharey=True)
    for ax, k, title in zip(axes, ("none", "canary"), ("한 번에 전부 교체", "카나리로 10%만 먼저 보냄")):
        r = [x for x in rows if x["run"] == k][:-1]      # 마지막 10초는 일부만 측정됨
        x = [int(i["start_s"]) / 60 for i in r]
        ok, bad = [int(i["ok"]) / 10 for i in r], [int(i["failed"]) / 10 for i in r]
        total = sum(int(i["failed"]) for i in rows if i["run"] == k)
        print(k, "실패", total, "전체", sum(int(i["ok"]) + int(i["failed"]) for i in rows if i["run"] == k))
        ax.bar(x, ok, width=1 / 6, align="edge", color=BLUE, lw=0)
        ax.bar(x, bad, width=1 / 6, align="edge", bottom=ok, color=RED, lw=0)
        ax.set_title(f"{title}: 사용자 실패 {total:,}건", loc="left", fontsize=12, color=INK)
        at, what = (3.2, "git revert 푸시") if k == "none" else (10.95, "라우터가 새 버전 차단")    # 05:40:39, 05:16:20 UTC
        ax.plot([at, at], [0, 22], color=INK, lw=1.5); ax.text(at + 0.1, 21.2, what, fontsize=10.5)
        ax.set_ylim(0, 25); ax.set_yticks([0, 10, 20]); ax.grid(axis="y"); ax.tick_params(length=0)
        ax.set_ylabel("초당 요청")
    axes[1].set_xlabel("측정 시작부터 지난 시간 (분)"); axes[1].set_xlim(0, 14.5)
    fig.legend(handles=[Patch(color=BLUE, label="성공"), Patch(color=RED, label="실패")], frameon=False, ncol=2,
               loc="upper right", bbox_to_anchor=(0.985, 0.89))
    fig.subplots_adjust(left=0.08, right=0.98, top=0.80, bottom=0.10, hspace=0.32)
    save(fig, "canary", "같은 잘못된 배포, 카나리에서는 실패가 없었다",
         "요청을 거절하는 버전을 배포하는 동안 사용자가 받은 응답. 초당 20요청")


def cold_start():
    rows = [("이미지를 매번 내려받음", 41, 225, 89, 367), ("스냅샷만 사용", 90, 0, 815, 905),
            ("스냅샷 + 빠른 초기화", 65, 0, 125.5, 217)]        # 마지막 행은 2회(208, 226초)의 평균
    parts = (("GPU 서버 준비", BLUE), ("이미지 내려받기", ORANGE), ("vLLM 시작", AQUA), ("그 밖의 대기", REST))
    fig, ax = plt.subplots(figsize=(9, 3.5))
    for i, (_, node, pull, start, total) in enumerate(rows):
        left = 0
        for v, (_, c) in zip((node, pull, start, total - node - pull - start), parts):
            ax.barh(i, v, left=left, height=0.46, color=c, edgecolor="white", lw=1.5); left += v
        ax.text(total + 10, i, f"{total}초", va="center", fontweight="bold")
    ax.set_yticks(range(3), [r[0] for r in rows]); ax.tick_params(axis="y", labelcolor=INK)
    ax.invert_yaxis(); ax.set_xlim(0, 990); ax.grid(axis="x"); ax.tick_params(length=0); ax.set_xlabel("초")
    ax.spines["bottom"].set_visible(False)
    fig.legend(handles=[Patch(color=c, label=n) for n, c in parts], frameon=False, ncol=4, loc="upper left", bbox_to_anchor=(0.01, 0.80))
    fig.subplots_adjust(left=0.21, right=0.98, top=0.68, bottom=0.15)
    save(fig, "cold-start", "이미지를 미리 담아 두어도, 초기화가 느리면 더 늦어진다",
         "gpt2-xl이 GPU 서버 0대에서 준비될 때까지. 스냅샷만 쓴 경우는 시간 초과로 두 번 재시작함")


if __name__ == "__main__":
    xl = {g: rows for (m, g), rows in load("base").items() if m == "gpt2-xl"}
    cost_by_traffic(xl); load_curve(xl); canary(); cold_start()
