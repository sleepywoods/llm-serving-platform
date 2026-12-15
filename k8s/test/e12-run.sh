#!/usr/bin/env bash
# E12 분배 방식: 출력 길이가 제각각인 요청을 gpt2-xl 3대(g4dn)에 나눌 때 p95 지연 비교
#   사용: bash k8s/test/e12-run.sh <least|round_robin|service> <회차> [N]
#   - least / round_robin : 라우터 경유 (ROUTER_LB_POLICY)
#   - service             : 라우터 없이 Service 직접 (kube-proxy, 연결 단위 무작위)
#   모델: 처음엔 sft30m으로 쟀으나 초당 260건이 넘어 부하 발생기 노드 CPU가 100% → 무효. 요청당 수 초인 gpt2-xl로 변경
#   부하: closed N, 출력 16토큰 80% + 256토큰 20% (긴 요청이 한 파드에 몰리면 그 파드의 짧은 요청이 늦어짐)
#   전제: 라우터·클라이언트 이미지 05bf1caf58d2-e12, 파드 3대 Ready
set -euo pipefail
export MSYS_NO_PATHCONV=1
POL=$1; ROUND=$2; N=${3:-48}
TAG=${CLIENT_TAG:-05bf1caf58d2-e12}
OUT=results/eks/e12; mkdir -p "$OUT"
log() { echo "[$(date -u +%H:%M:%S)] $*"; }
[ "$(kubectl -n serving get deploy gpt2-xl -o jsonpath='{.status.readyReplicas}')" = "3" ] || { log "파드 3대가 아님: 중단"; exit 1; }
if [ "$POL" = service ]; then BASE=http://gpt2-xl.serving:8000; else
  BASE=http://router.serving
  kubectl -n serving set env deploy/router ROUTER_LB_POLICY=$POL >/dev/null
  kubectl -n serving rollout status deploy/router --timeout=300s >/dev/null
  sleep 15
fi
R=e12-$(echo $POL | tr _ -)-n$N-r$ROUND
kubectl -n serving delete job loadtest-$R --ignore-not-found >/dev/null
T0=$(date -u +%FT%T)
RUN=$R BASE=$BASE MODEL=openai-community/gpt2-xl N=$N PROCS=3 MEASURE_S=180 SERVER_LABEL=$R CLIENT_TAG=$TAG \
  envsubst '${RUN} ${BASE} ${MODEL} ${N} ${PROCS} ${MEASURE_S} ${SERVER_LABEL} ${CLIENT_TAG}' < k8s/test/loadtest-job.yaml \
  | sed 's/"--no-save"\]/"--no-save", "--output-mix", "16:0.8,256:0.2"]/; s/cpu: 500m/cpu: 200m/' | kubectl apply -f - >/dev/null
for i in $(seq 1 60); do
  [ -n "$(kubectl -n serving get job loadtest-$R -o jsonpath='{.status.succeeded}{.status.failed}')" ] && break; sleep 5
done
kubectl -n serving logs job/loadtest-$R > "$OUT/$R.log"
echo -e "policy\t$POL\nn\t$N\nstart\t$T0\nend\t$(date -u +%FT%T)" > "$OUT/${R}_meta.tsv"
log "$R 완료"
