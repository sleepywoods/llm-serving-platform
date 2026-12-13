#!/usr/bin/env bash
# 라우터 데이터 경로 벤치마크 (Docker, Linux). 가짜 vLLM → 라우터(CPU 1개 제한) ← 부하기
#   bash run_bench.sh <라우터 이미지> [N=64] [초=30] [라우터 추가 docker 인자...]
# 출력: 직접(부하기 → 가짜 vLLM) / 라우터 경유 처리량, 라우터 CPU 사용률, 1천 토큰당 라우터 CPU ms
set -eu
export MSYS_NO_PATHCONV=1
IMG=$1; N=${2:-64}; SEC=${3:-30}; shift $(( $# < 3 ? $# : 3 )); EXTRA="$*"
B="$(cd "$(dirname "$0")" && pwd -W 2>/dev/null || pwd)"
docker rm -f rb-up rb-router >/dev/null 2>&1 || true
docker network create rbench >/dev/null 2>&1 || true
docker run -d --name rb-up --network rbench -v "$B:/b:ro" rb-loadgen python /b/fake_upstream.py >/dev/null
docker run -d --name rb-router --network rbench --cpus=1 $EXTRA \
  -e ROUTER_MODELS='{"skmbkang/tinystories-gpt2-30m-sft": "rb-up:9000"}' -e ROUTER_AUTH_DISABLED=1 \
  -e ROUTER_RATE_PER_KEY=1000000 -e ROUTER_BURST_PER_KEY=1000000 "$IMG" >/dev/null
sleep 4
LG="docker run --rm --network rbench -v $B:/b:ro rb-loadgen python /b/loadgen.py"
echo "direct : $($LG http://rb-up:9000 $N 4 $SEC)"
cpu() { docker exec rb-router cat /sys/fs/cgroup/cpu.stat | awk '/usage_usec/{print $2}'; }
c0=$(cpu); t0=$(date +%s.%N)
out=$($LG http://rb-router:8080 $N 4 $SEC); echo "router : $out"
c1=$(cpu); t1=$(date +%s.%N)
python_tok=$(echo "$out" | sed -E 's/.*\| ([0-9,]+) tok\/s.*/\1/' | tr -d ,)
awk -v c=$((c1-c0)) -v t0=$t0 -v t1=$t1 -v tok=$python_tok 'BEGIN{w=t1-t0; printf "router CPU %.2f cores | %.3f CPU-ms per 1k tokens\n", c/1e6/w, (c/1e3)/(tok*w/1000)}'
docker rm -f rb-up rb-router >/dev/null
