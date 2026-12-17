"""E17: 전체 후보 측정 1회에서 "필터를 썼다면"을 계산해 비교 (두 번 돌리지 않음)
  python analysis/e17_filter.py results/raw/onboarding/e17/<이름>.json=<필터가 남긴 인스턴스,쉼표> ...
시간당 가격 × (GPU 파드가 노드에 배정된 때 ~ 측정 끝). 노드 생성·정리(약 1분 + 2분)는 양쪽 모두 빠져 있어 실제보다 작음"""
import json
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "onboarding"))
from decide import decide  # noqa: E402

CAT = json.loads((ROOT / "onboarding/catalog.json").read_text(encoding="utf-8"))["instances"]
ts = lambda s: datetime.fromisoformat(s.replace("Z", "+00:00"))  # noqa: E731
for arg in sys.argv[1:]:
    path, keep = arg.split("=")
    wf = json.loads(Path(path).read_text(encoding="utf-8"))
    nodes = list(wf["status"]["nodes"].values())
    inst = lambda n: next((p["value"] for p in n.get("inputs", {}).get("parameters", []) if p["name"] == "instance"), None)  # noqa: E731
    t0 = ts(wf["status"]["startedAt"])
    res, span = {}, {}
    for n in nodes:
        if n["type"] == "Pod" and n.get("templateName") == "measure":
            r = json.loads(n["outputs"]["parameters"][0]["value"])
            res[inst(n)], span[inst(n)] = r, (ts(n["startedAt"]), ts(n["finishedAt"]))
    cands = {"request": json.loads(next(p["value"] for p in wf["spec"]["arguments"]["parameters"] if p["name"] == "request"))}
    print(f"\n## {cands['request']['name']}  시작 {t0:%H:%M:%S}")
    for label, names in (("전체", sorted(res)), ("필터", [k for k in keep.split(",") if k])):
        d = decide({**cands, "candidates": names}, [res[n] for n in names], CAT)
        end = max(span[n][1] for n in names)
        cost = sum(res[n]["elapsed_s"] / 3600 * CAT[n]["usd_per_hour"] for n in names)
        print(f"{label}: {len(names)}종, 측정 끝까지 {(end - t0).total_seconds() / 60:.1f}분, 측정 구간 GPU ${cost:.3f}, "
              f"선택 {d.get('winner')} x{d.get('replicas')}")
    for e in sorted(decide({**cands, "candidates": list(res)}, list(res.values()), CAT)["evaluations"], key=lambda e: e.get("usd_per_hour", 99)):
        rows = e["rows"]
        print(f"  {e['instance']:12} N* {e['n_star']} R* {e.get('r_star')} {e.get('replicas')}대 ${e.get('usd_per_hour')} "
              f"TTFT {e.get('ttft_p95')} TPOT {e.get('tpot_p95')} | N=1 TPOT {rows[0].get('tpot_p95')} ({rows[0]['requests']}건, {rows[0].get('measure_s', 30)}s) "
              f"| 오류 {sum(r['errors'] for r in rows)} {[r['error_reasons'] for r in rows if r.get('error_reasons')]} | 측정 {res[e['instance']]['elapsed_s']:.0f}s "
              f"끝 {(span[e['instance']][1] - t0).total_seconds() / 60:.1f}분")
