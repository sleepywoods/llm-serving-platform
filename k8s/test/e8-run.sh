#!/usr/bin/env bash
# E8 한 조건 실행: 같은 급증 부하에서 스케일링 지표(VARIANT)만 바꿔 비교
#   사용: bash k8s/test/e8-run.sh <gpu|waiting|total> <QUERY> <THRESHOLD>
#   부하: N=32 180 s (평소) → N=112 720 s (급증) → N=32 480 s (회복, 축소·진동 확인) → 무부하 420 s 관찰
#   시작 조건: sft30m 1대 Ready, GPU 노드 1대 (2번째 노드는 콜드 스타트로 생기게)
#         START_NODES=2 : 여유 노드(e9-spare-node.yaml)를 켠 조건
#   기록: results/eks/e8/<VARIANT>_timeline.tsv (5 s마다 HPA·파드·노드), <VARIANT>_p<n>.log (클라이언트 요약)
#   분석: 끝난 뒤 Prometheus 범위 질의 (analysis/e8.py)
set -euo pipefail
export MSYS_NO_PATHCONV=1
VARIANT=$1; QUERY=$2; THRESHOLD=$3
CLIENT_TAG=${CLIENT_TAG:-33783cb6d7db}
OUT=results/eks/e8; mkdir -p "$OUT"
TL=$OUT/${VARIANT}_timeline.tsv

log() { echo "[$(date -u +%H:%M:%S)] $*"; }

# 1) 지표 적용
VARIANT=$VARIANT QUERY=$QUERY THRESHOLD=$THRESHOLD \
  envsubst '${VARIANT} ${QUERY} ${THRESHOLD}' < k8s/test/e8-scaledobject.yaml | kubectl apply -f - >/dev/null
# 이전에 붙인 고정 주석(paused-replicas)은 apply로 안 지워짐 → 직접 제거
kubectl -n serving annotate scaledobject sft30m autoscaling.keda.sh/paused-replicas- >/dev/null 2>&1 || true
log "ScaledObject $VARIANT (threshold $THRESHOLD)"

# 2) 시작 조건 대기: 파드 1대 Ready + GPU 노드 1대 (앞 조건의 2번째 노드가 정리될 때까지)
for i in $(seq 1 120); do
  ready=$(kubectl -n serving get deploy sft30m -o jsonpath='{.status.readyReplicas}' 2>/dev/null || echo 0)
  spec=$(kubectl -n serving get deploy sft30m -o jsonpath='{.spec.replicas}')
  nc=$(kubectl get nodeclaims --no-headers 2>/dev/null | wc -l)
  [ "${ready:-0}" = "1" ] && [ "$spec" = "1" ] && [ "$nc" = "${START_NODES:-1}" ] && break
  [ $((i % 6)) = 0 ] && log "대기: ready=${ready:-0} spec=$spec nodeclaims=$nc"
  sleep 10
done
log "시작 조건 OK"

# 3) 타임라인 기록 (백그라운드)
printf "utc\thpa_desired\thpa_current\tdeploy_spec\tdeploy_ready\tnodeclaims\tpods\n" > "$TL"
(
  while :; do
    d=$(kubectl -n serving get hpa keda-hpa-sft30m -o jsonpath='{.status.desiredReplicas}' 2>/dev/null)
    c=$(kubectl -n serving get hpa keda-hpa-sft30m -o jsonpath='{.status.currentReplicas}' 2>/dev/null)
    s=$(kubectl -n serving get deploy sft30m -o jsonpath='{.spec.replicas}' 2>/dev/null)
    r=$(kubectl -n serving get deploy sft30m -o jsonpath='{.status.readyReplicas}' 2>/dev/null)
    n=$(kubectl get nodeclaims --no-headers 2>/dev/null | wc -l)
    p=$(kubectl -n serving get pods -l app=sft30m --no-headers 2>/dev/null | awk '{printf "%s:%s:%s ", substr($1,length($1)-4), $2, $3}')
    printf "%s\t%s\t%s\t%s\t%s\t%s\t%s\n" "$(date -u +%FT%T)" "${d:-}" "${c:-}" "${s:-}" "${r:-0}" "$n" "$p" >> "$TL"
    sleep 5
  done
) </dev/null >/dev/null 2>&1 &
REC=$!
trap 'kill $REC 2>/dev/null || true' EXIT

# 4) 부하 단계 (Job을 차례로: 단계 사이 공백은 파드 시작 수 초)
run_phase() {  # 번호 N 초
  local idx=$1 n=$2 secs=$3 procs=$(( ($2 + 15) / 16 ))
  local run=e8-${VARIANT}-p${idx}
  kubectl -n serving delete job loadtest-$run --ignore-not-found >/dev/null
  RUN=$run BASE=http://sft30m.serving:8000 MODEL=skmbkang/tinystories-gpt2-30m-sft N=$n PROCS=$procs \
    MEASURE_S=$secs SERVER_LABEL=e8-$VARIANT CLIENT_TAG=$CLIENT_TAG \
    envsubst '${RUN} ${BASE} ${MODEL} ${N} ${PROCS} ${MEASURE_S} ${SERVER_LABEL} ${CLIENT_TAG}' \
    < k8s/test/loadtest-job.yaml | kubectl apply -f - >/dev/null
  log "단계 $idx: N=$n ${secs}s 시작"
  echo -e "phase${idx}_start\t$(date -u +%FT%T)" >> "$OUT/${VARIANT}_phases.tsv"
  # 끝날 때까지 (kubectl wait는 긴 대기 중 토큰 만료로 끊긴 적이 있어 폴링)
  while :; do
    st=$(kubectl -n serving get job loadtest-$run -o jsonpath='{.status.succeeded}{.status.failed}' 2>/dev/null || true)
    [ -n "$st" ] && break
    sleep 10
  done
  kubectl -n serving logs job/loadtest-$run > "$OUT/${VARIANT}_p${idx}.log" 2>&1 || true
  log "단계 $idx 끝 (status=$st)"
}
T0=$(date -u +%FT%T)
: > "$OUT/${VARIANT}_phases.tsv"
run_phase 1 32 180
run_phase 2 112 720
run_phase 3 32 480
T1=$(date -u +%FT%T)
log "부하 끝, 축소 관찰 420 s"
sleep 420
echo -e "variant\t$VARIANT\nthreshold\t$THRESHOLD\nload_start\t$T0\nload_end\t$T1\nend\t$(date -u +%FT%T)\nquery\t$QUERY" > "$OUT/${VARIANT}_meta.tsv"
cat "$OUT/${VARIANT}_phases.tsv" >> "$OUT/${VARIANT}_meta.tsv"
log "완료: $TL"
