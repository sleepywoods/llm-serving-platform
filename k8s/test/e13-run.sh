#!/usr/bin/env bash
# E13 과부하 보호: 라우터의 백엔드당 진행 중 요청 상한(ROUTER_MAX_INFLIGHT_PER_BACKEND) 없음 vs 64
#   사용: bash k8s/test/e13-run.sh <cap>   (0 = 끔)
#   상황: sft30m 파드 1대 고정(KEDA paused 1 = 확장으로 해결할 수 없는 과부하, 예: 최대 대수 도달·할당량 한도)
#         기존 사용자 A: N=32 (용량 안) + 급증 B: N=128 을 동시에 300 s, 둘 다 라우터 경유
#         합계 160 > 파드 용량 64(--max-num-seqs)
#   보는 것: A의 TTFT·TPOT(기존 사용자가 피해를 보는가), A·B의 429 비율, 합계 처리량
#   클라이언트는 429면 Retry-After(1 s)만큼 기다렸다 재시도 (loadtest-client 05bf1caf58d2-e13 이상)
set -euo pipefail
export MSYS_NO_PATHCONV=1
CAP=$1
CLIENT_TAG=${CLIENT_TAG:-05bf1caf58d2-e13}
OUT=results/eks/e13; mkdir -p "$OUT"
log() { echo "[$(date -u +%H:%M:%S)] $*"; }

kubectl -n serving annotate scaledobject sft30m autoscaling.keda.sh/paused-replicas=1 --overwrite >/dev/null
kubectl -n serving set env deploy/router ROUTER_MAX_INFLIGHT_PER_BACKEND=$CAP >/dev/null
kubectl -n serving rollout status deploy/router --timeout=300s >/dev/null
OK=0
for i in $(seq 1 90); do
  [ "$(kubectl -n serving get deploy sft30m -o jsonpath='{.status.readyReplicas}')" = "1" ] && \
  [ "$(kubectl -n serving get deploy sft30m -o jsonpath='{.spec.replicas}')" = "1" ] && OK=1 && break
  sleep 10
done
[ "$OK" = 1 ] || { log "시작 조건 실패: 중단"; exit 1; }
sleep 20   # 라우터가 백엔드 목록(헤드리스 DNS, 5 s 주기)을 채울 시간
log "cap=$CAP, 라우터·파드 준비"

# CPU 예약 200m: Job 2개가 시스템 노드의 남은 예약량에 들어가게 (limit 없음 → 실제 사용은 더 가능)
start_job() {  # 이름 N procs
  kubectl -n serving delete job loadtest-$1 --ignore-not-found >/dev/null
  RUN=$1 BASE=http://router.serving MODEL=skmbkang/tinystories-gpt2-30m-sft N=$2 PROCS=$3 \
    MEASURE_S=300 SERVER_LABEL=e13-cap$CAP CLIENT_TAG=$CLIENT_TAG \
    envsubst '${RUN} ${BASE} ${MODEL} ${N} ${PROCS} ${MEASURE_S} ${SERVER_LABEL} ${CLIENT_TAG}' \
    < k8s/test/loadtest-job.yaml | sed 's/cpu: 500m/cpu: 200m/' | kubectl apply -f - >/dev/null
}
A=e13-cap$CAP-a; B=e13-cap$CAP-b
T0=$(date -u +%FT%T)
start_job $A 32 2
start_job $B 128 8
log "A(N=32)·B(N=128) 시작"
for j in $A $B; do
  while [ -z "$(kubectl -n serving get job loadtest-$j -o jsonpath='{.status.succeeded}{.status.failed}' 2>/dev/null)" ]; do sleep 10; done
  kubectl -n serving logs job/loadtest-$j > "$OUT/cap${CAP}_$(echo $j | tail -c 2).log" 2>&1 || true
done
echo -e "cap\t$CAP\nstart\t$T0\nend\t$(date -u +%FT%T)" > "$OUT/cap${CAP}_meta.tsv"
log "완료"
