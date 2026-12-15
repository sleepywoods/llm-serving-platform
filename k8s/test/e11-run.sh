#!/usr/bin/env bash
# E11 장애 주입: sft30m 2대(노드 2대)가 서비스 중일 때 장애를 넣고 실패 요청·복구 시간을 잰다
#   사용: bash k8s/test/e11-run.sh <podkill|nodekill|crash|nodehard|drain-nopdb|drain-pdb>
#   부하: 라우터 경유(실제 사용자 경로) closed N=64, 600 s(MEASURE_S로 변경). 시작 120 s 뒤 장애 주입
#   - podkill    : vLLM 파드 1개 강제 삭제 (grace 0). 실측에서 요청 실패 0 → 갑작스러운 죽음의 재현이 아님
#   - nodekill   : 파드 1개가 있는 GPU 노드의 EC2를 종료 (OS 종료 절차를 거침 = 파드도 정리할 시간이 있음)
#   - crash      : vLLM 컨테이너 안 프로세스에 SIGKILL (엔진 크래시·OOM kill과 비슷, 정리할 시간 없음)
#   - nodehard   : EC2를 OS 종료 절차 없이 종료 (--skip-os-shutdown, 하드웨어 장애와 비슷, 쿠버네티스는 사후에 알게 됨)
#   - drain-*    : GPU 노드 2대를 동시에 삭제 → Karpenter가 drain(파드 퇴거)한 뒤 EC2 종료 (노드 교체·AMI 업그레이드 상황)
#                  pdb면 PodDisruptionBudget(minAvailable 1)이 두 번째 퇴거를 첫 대체 파드 Ready까지 막음
#   기록: results/eks/e11/<시나리오>_timeline.tsv, _client.log, _meta.tsv
set -euo pipefail
export MSYS_NO_PATHCONV=1
SC=$1
CLIENT_TAG=${CLIENT_TAG:-33783cb6d7db}
OUT=${OUT:-results/eks/e11}; mkdir -p "$OUT"
TL=$OUT/${SC}_timeline.tsv
log() { echo "[$(date -u +%H:%M:%S)] $*"; }

# 0) 2대 고정 (KEDA가 장애 중에 대수를 바꾸지 않게)
kubectl -n serving annotate scaledobject sft30m autoscaling.keda.sh/paused-replicas=2 --overwrite >/dev/null
if [ "$SC" = "drain-pdb" ]; then
  kubectl apply -f - >/dev/null <<'EOF'
apiVersion: policy/v1
kind: PodDisruptionBudget
metadata: { name: sft30m, namespace: serving }
spec:
  minAvailable: 1
  selector: { matchLabels: { app: sft30m } }
EOF
else
  kubectl -n serving delete pdb sft30m --ignore-not-found >/dev/null
fi

# 1) 시작 조건: 파드 2대 Ready, 서로 다른 GPU 노드
OK=0
for i in $(seq 1 150); do
  r=$(kubectl -n serving get deploy sft30m -o jsonpath='{.status.readyReplicas}')
  nn=$(kubectl -n serving get pods -l app=sft30m -o jsonpath='{range .items[*]}{.spec.nodeName}{"\n"}{end}' | sort -u | grep -c . || true)
  [ "${r:-0}" = "2" ] && [ "$nn" = "2" ] && OK=1 && break
  [ $((i % 6)) = 0 ] && log "대기: ready=${r:-0} nodes=$nn"
  sleep 10
done
[ "$OK" = 1 ] || { log "시작 조건 실패: 중단"; exit 1; }
log "시작 조건 OK"

# 2) 타임라인
printf "utc\tready\tpods\tnodeclaims\n" > "$TL"
( while :; do
    r=$(kubectl -n serving get deploy sft30m -o jsonpath='{.status.readyReplicas}' 2>/dev/null)
    p=$(kubectl -n serving get pods -l app=sft30m --no-headers 2>/dev/null | awk '{printf "%s:%s:%s ", substr($1,length($1)-4), $2, $3}')
    n=$(kubectl get nodeclaims --no-headers 2>/dev/null | awk '{printf "%s:%s ", $1, $6}')
    printf "%s\t%s\t%s\t%s\n" "$(date -u +%FT%T)" "${r:-0}" "$p" "$n" >> "$TL"
    sleep 5
  done ) </dev/null >/dev/null 2>&1 &
REC=$!
trap 'kill $REC 2>/dev/null || true' EXIT

# 3) 부하 (라우터 경유)
RUN=e11-$SC
kubectl -n serving delete job loadtest-$RUN --ignore-not-found >/dev/null
RUN=$RUN BASE=http://router.serving MODEL=skmbkang/tinystories-gpt2-30m-sft N=64 PROCS=4 \
  MEASURE_S=${MEASURE_S:-600} SERVER_LABEL=e11-$SC CLIENT_TAG=$CLIENT_TAG \
  envsubst '${RUN} ${BASE} ${MODEL} ${N} ${PROCS} ${MEASURE_S} ${SERVER_LABEL} ${CLIENT_TAG}' \
  < k8s/test/loadtest-job.yaml | kubectl apply -f - >/dev/null
T0=$(date -u +%FT%T); log "부하 시작"
sleep 120

# 4) 장애 주입
TF=$(date -u +%FT%T)
case $SC in
  podkill)
    pod=$(kubectl -n serving get pods -l app=sft30m -o jsonpath='{.items[0].metadata.name}')
    kubectl -n serving delete pod "$pod" --grace-period=0 --force >/dev/null 2>&1
    log "파드 강제 삭제: $pod" ;;
  crash)
    pod=$(kubectl -n serving get pods -l app=sft30m -o jsonpath='{.items[0].metadata.name}')
    kubectl -n serving exec "$pod" -- bash -c 'kill -9 -1' >/dev/null 2>&1 || true   # PID 1을 뺀 모든 프로세스(엔진)
    log "프로세스 SIGKILL: $pod" ;;
  nodehard)
    node=$(kubectl -n serving get pods -l app=sft30m -o jsonpath='{.items[0].spec.nodeName}')
    iid=$(kubectl get node "$node" -o jsonpath='{.spec.providerID}' | awk -F/ '{print $NF}')
    aws ec2 terminate-instances --skip-os-shutdown --profile llm-platform --region us-east-1 --instance-ids "$iid" >/dev/null
    log "EC2 즉시 종료: $node ($iid)" ;;
  nodekill)
    node=$(kubectl -n serving get pods -l app=sft30m -o jsonpath='{.items[0].spec.nodeName}')
    iid=$(kubectl get node "$node" -o jsonpath='{.spec.providerID}' | awk -F/ '{print $NF}')
    aws ec2 terminate-instances --profile llm-platform --region us-east-1 --instance-ids "$iid" >/dev/null
    log "EC2 종료: $node ($iid)" ;;
  drain-nopdb|drain-pdb)
    nodes=$(kubectl -n serving get pods -l app=sft30m -o jsonpath='{range .items[*]}{.spec.nodeName}{" "}{end}')
    kubectl delete node $nodes --wait=false >/dev/null
    log "노드 동시 삭제(drain): $nodes" ;;
esac

# 5) 부하 끝까지
while [ -z "$(kubectl -n serving get job loadtest-$RUN -o jsonpath='{.status.succeeded}{.status.failed}' 2>/dev/null)" ]; do sleep 10; done
kubectl -n serving logs job/loadtest-$RUN > "$OUT/${SC}_client.log" 2>&1 || true
T1=$(date -u +%FT%T)
# 복구 대기 기록 (2대 Ready로 돌아올 때까지, 최대 10분)
for i in $(seq 1 60); do
  [ "$(kubectl -n serving get deploy sft30m -o jsonpath='{.status.readyReplicas}')" = "2" ] && break; sleep 10
done
echo -e "scenario\t$SC\nload_start\t$T0\nfault\t$TF\nload_end\t$T1\nend\t$(date -u +%FT%T)" > "$OUT/${SC}_meta.tsv"
log "완료"
