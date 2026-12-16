"""E15 급증 훈련 그래프: results/raw/e15/surge-prom.json → docs/experiments/7-4/e15-surge.png"""
import json, datetime as dt
import matplotlib; matplotlib.use("Agg")
import matplotlib.pyplot as plt, matplotlib.dates as md
plt.rcParams.update({"font.family": "Malgun Gothic", "axes.unicode_minus": False, "font.size": 10,
                     "axes.spines.top": False, "axes.spines.right": False, "axes.grid": True, "grid.color": "#e6e6e6"})
d = json.load(open("results/raw/e15/surge-prom.json", encoding="utf-8"))
KST = dt.timezone(dt.timedelta(hours=9))
def xy(k, m=1):
    v = [(dt.datetime.fromtimestamp(t, KST), float(x) * m) for t, x in d[k] if x != "NaN"]
    return zip(*v)
t = lambda h, m, s=0: dt.datetime(2026, 12, 16, h, m, s, tzinfo=KST)
fig, ax = plt.subplots(4, 1, figsize=(10, 10), sharex=True)
ax[0].plot(*xy("ttft_p95", 1000), color="#c2410c", lw=2); ax[0].axhline(500, color="#555", ls="--", lw=1)
ax[0].text(t(13, 44), 515, "SLO 500 ms", ha="right", color="#555"); ax[0].set_ylabel("ms"); ax[0].set_title("첫 토큰까지 시간 (TTFT p95)", loc="left")
ax[1].plot(*xy("running"), color="#1d4ed8", lw=2, label="처리 중"); ax[1].plot(*xy("waiting"), color="#d97706", lw=2, label="대기 중")
ax[1].legend(frameon=False, loc="upper right"); ax[1].set_ylabel("요청 수"); ax[1].set_title("요청", loc="left")
ax[2].step(*xy("want"), color="#9ca3af", lw=2, ls="--", where="post", label="KEDA가 원하는 파드"); ax[2].step(*xy("gpu_nodes"), color="#7c3aed", lw=2, where="post", label="GPU 노드")
ax[2].step(*xy("ready"), color="#15803d", lw=2.5, where="post", label="준비된 파드"); ax[2].legend(frameon=False, loc="lower right"); ax[2].set_ylim(0, 3.5); ax[2].set_ylabel("대"); ax[2].set_title("파드와 노드", loc="left")
ax[3].plot(*xy("cost_h"), color="#374151", lw=2); ax[3].set_ylim(0); ax[3].set_ylabel("$/시간"); ax[3].set_title("클러스터 비용", loc="left")
for a in ax:
    a.axvspan(t(13, 26, 19), t(13, 39, 11), color="#fde68a", alpha=.25, lw=0)
ax[3].xaxis.set_major_formatter(md.DateFormatter("%H:%M", tz=KST)); ax[3].set_xlabel("2026-12-16 (KST), 노란 구간 = 동시 요청 112개 급증")
fig.tight_layout(); fig.savefig("docs/experiments/7-4/e15-surge.png", dpi=130)
