#!/usr/bin/env bash
# 사용: bash k8s/test/e9-cold-start-run.sh <라벨>  (저장소 루트). 결과: results/e9/<라벨>/summary.json
# E9 2단계 한 회 측정: GPU 노드 0대 상태에서 gpt2-xl 1대 → 새 노드 → Ready 까지 구간 분해
#   bash e9_run.sh <라벨>
set -uo pipefail
export MSYS_NO_PATHCONV=1
L=$1
OUT=results/e9/$L
mkdir -p "$OUT"
n=$(kubectl get nodeclaims --no-headers 2>/dev/null | wc -l)
[ "$n" -eq 0 ] || { echo "GPU nodeclaim exists ($n) - wait"; exit 1; }
T0=$(date -u +%s)
echo "t0 $(date -u +%FT%TZ)" > "$OUT/t0"
kubectl -n serving scale deploy/gpt2-xl --replicas=1 >/dev/null
kubectl -n serving wait --for=condition=Ready pod -l app=gpt2-xl --timeout=900s >/dev/null
T1=$(date -u +%s)
POD=$(kubectl -n serving get pod -l app=gpt2-xl -o jsonpath='{.items[0].metadata.name}')
NODE=$(kubectl -n serving get pod "$POD" -o jsonpath='{.spec.nodeName}')
kubectl -n serving get pod "$POD" -o json > "$OUT/pod.json"
kubectl get node "$NODE" -o json > "$OUT/node.json"
kubectl get nodeclaims -o json > "$OUT/nodeclaims.json"
kubectl -n serving get events --field-selector involvedObject.name="$POD" -o json > "$OUT/events.json"
kubectl -n serving logs "$POD" > "$OUT/vllm.log" 2>&1
echo "total $((T1-T0)) s  pod=$POD node=$NODE"
python - "$OUT" <<'EOF'
import json, sys, datetime as dt, re, io
o = sys.argv[1]
ts = lambda s: dt.datetime.strptime(s, "%Y-%m-%dT%H:%M:%SZ").timestamp()
t0 = ts(io.open(f"{o}/t0").read().split()[1])
pod = json.load(io.open(f"{o}/pod.json"))
node = json.load(io.open(f"{o}/node.json"))
nc = [c for c in json.load(io.open(f"{o}/nodeclaims.json"))["items"]]
ev = json.load(io.open(f"{o}/events.json"))["items"]
r = {}
r["nodeclaim_created"] = min(ts(c["metadata"]["creationTimestamp"]) for c in nc) - t0
r["node_created"] = ts(node["metadata"]["creationTimestamp"]) - t0
r["node_ready"] = next(ts(c["lastTransitionTime"]) for c in node["status"]["conditions"] if c["type"] == "Ready") - t0
for e in ev:
    k = e["reason"]; t = e.get("lastTimestamp") or e.get("eventTime", "")[:19] + "Z"
    if k in ("Pulling", "Pulled", "Started", "Created"):
        r[f"ev_{k}"] = ts(t) - t0
        if k == "Pulled": r["pulled_msg"] = e["message"][:160]
cs = pod["status"]["containerStatuses"][0]
r["container_started"] = ts(cs["state"]["running"]["startedAt"]) - t0
r["pod_ready"] = next(ts(c["lastTransitionTime"]) for c in pod["status"]["conditions"] if c["type"] == "Ready") - t0
r["instance_type"] = node["metadata"]["labels"].get("node.kubernetes.io/instance-type")
r["zone"] = node["metadata"]["labels"].get("topology.kubernetes.io/zone")
log = io.open(f"{o}/vllm.log", encoding="utf-8", errors="replace").read()
for pat, name in [(r"Model loading took ([\d.]+) GiB (?:memory )?and ([\d.]+) seconds", "model_load"),
                  (r"init engine .*? took ([\d.]+) seconds", "engine_init"),
                  (r"Graph capturing finished in ([\d.]+) secs", "cuda_graph"),
                  (r"torch.compile takes ([\d.]+) s", "compile")]:
    m = re.search(pat, log)
    if m: r[name] = m.groups()
print(json.dumps(r, indent=1))
json.dump(r, io.open(f"{o}/summary.json", "w"), indent=1)
EOF
