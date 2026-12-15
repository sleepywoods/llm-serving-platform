#!/usr/bin/env bash
# E14 한 GPU에 모델 2개(shared) vs 모델별 GPU(dedicated)
#   사용: bash k8s/test/e14-run.sh <dedicated|shared> <both|sft|xl> <회차>
#   부하: sft30m N=32, gpt2-xl N=16 (입력·출력 128), 각각 Service 직접. both면 동시에
set -euo pipefail
export MSYS_NO_PATHCONV=1
MODE=$1; WHICH=$2; ROUND=$3
TAG=${CLIENT_TAG:-05bf1caf58d2-e12}
OUT=results/eks/e14; mkdir -p "$OUT"
SUF=""; [ "$MODE" = shared ] && SUF=-shared
P=e14-$MODE-$WHICH-r$ROUND   # 급증 조건: SFT_N=64 또는 XL_N=64 환경 변수
start_job() {  # 이름 서비스 모델 N procs
  kubectl -n serving delete job loadtest-$1 --ignore-not-found >/dev/null
  RUN=$1 BASE=http://$2$SUF.serving:8000 MODEL=$3 N=$4 PROCS=$5 MEASURE_S=120 SERVER_LABEL=$1 CLIENT_TAG=$TAG \
    envsubst '${RUN} ${BASE} ${MODEL} ${N} ${PROCS} ${MEASURE_S} ${SERVER_LABEL} ${CLIENT_TAG}' < k8s/test/loadtest-job.yaml \
    | sed 's/cpu: 500m/cpu: 200m/' | kubectl apply -f - >/dev/null
}
JOBS=""
T0=$(date -u +%FT%T)
[ "$WHICH" != xl ]  && { start_job $P-s sft30m skmbkang/tinystories-gpt2-30m-sft ${SFT_N:-32} 2; JOBS="$JOBS $P-s"; }
[ "$WHICH" != sft ] && { start_job $P-x gpt2-xl openai-community/gpt2-xl ${XL_N:-16} 1; JOBS="$JOBS $P-x"; }
for j in $JOBS; do
  for i in $(seq 1 60); do
    [ -n "$(kubectl -n serving get job loadtest-$j -o jsonpath='{.status.succeeded}{.status.failed}')" ] && break; sleep 5
  done
  kubectl -n serving logs job/loadtest-$j > "$OUT/$j.log"
  echo "== $j"; grep -E "closed|처리량|TTFT p50|TPOT p50" "$OUT/$j.log"
done
echo -e "mode\t$MODE\nwhich\t$WHICH\nstart\t$T0\nend\t$(date -u +%FT%T)" > "$OUT/${P}_meta.tsv"
