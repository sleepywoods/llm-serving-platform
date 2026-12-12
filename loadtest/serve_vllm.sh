#!/usr/bin/env bash
# GPU 호스트에서 vLLM 서버를 (다시) 띄우고, 준비될 때까지 기다린 뒤 서버 메타데이터를 저장한다.
#
#   bash loadtest/serve_vllm.sh <HF 모델 ID> [추가 vllm serve 인자...]
#   예) bash loadtest/serve_vllm.sh skmbkang/tinystories-gpt2-30m-sft
#       bash loadtest/serve_vllm.sh openai-community/gpt2-xl --attention-backend TRITON_ATTN
#
# 공통 조건 (모든 GPU·모델 동일):
#   --dtype float16           모드 A와 같은 정밀도 (T4는 bf16 미지원)
#   --max-model-len 256       sft30m의 n_positions. 4모델 공통 (입력 128 + 출력 128)
#   --no-enable-prefix-caching  요청마다 prefill을 실제로 하게 함
#   gpu-memory-utilization은 기본값(0.9) 그대로 → 4종 동일 조건
#
# 환경 변수 (7-3 추가, 기본값이면 7-2와 같은 동작):
#   MAX_LEN=256   긴 요청 시나리오(Qwen 입력 512 + 출력 256)는 MAX_LEN=768
#   NAME=vllm PORT=8000   한 GPU에 서버 2개를 띄울 때 (E6: NAME=vllm-b PORT=8002, 추가 인자 --gpu-memory-utilization 0.4)
set -euo pipefail

MODEL="${1:?usage: serve_vllm.sh <model> [extra args]}"
shift
IMAGE="vllm/vllm-openai:v0.35.0"
NAME="${NAME:-vllm}"
PORT="${PORT:-8000}"
MAX_LEN="${MAX_LEN:-256}"
OUT_DIR="${OUT_DIR:-results/raw}"
SHORT="$(basename "$MODEL")"
TAG="${TAG:-}"            # 예: TAG=triton → 메타 파일 이름에 붙임

docker rm -f "$NAME" >/dev/null 2>&1 || true   # 이전 모델 서버 정리 (GPU 메모리 반환)

t0=$(date +%s.%N)
# --network host: 호스트의 8000 포트로 바로 받음 (클라이언트는 사설 IP:8000으로 접속)
docker run -d --name "$NAME" --gpus all --ipc=host --network host \
  -v "$HOME/.cache/huggingface:/root/.cache/huggingface" \
  "$IMAGE" "$MODEL" \
  --port "$PORT" --dtype float16 --max-model-len "$MAX_LEN" --no-enable-prefix-caching "$@" >/dev/null

echo "waiting for /health ($MODEL) ..."
until curl -sf -o /dev/null "http://localhost:$PORT/health"; do
  if ! docker ps --format '{{.Names}}' | grep -qx "$NAME"; then
    echo "ERROR: container exited. last logs:"; docker logs --tail 40 "$NAME"; exit 1
  fi
  sleep 1
done
t1=$(date +%s.%N)
ready_s=$(python3 -c "print(round($t1 - $t0, 1))")
echo "ready in ${ready_s}s (docker run → /health 200)"   # E5 사전 데이터

mkdir -p "$OUT_DIR"
META="$OUT_DIR/server_meta_${SHORT}${TAG:+_$TAG}.json"   # 같은 모델 서버 2개면 TAG로 구분
python3 loadtest/server_side.py meta --container "$NAME" --base "http://localhost:$PORT" --out "$META" >/dev/null
# 준비 시간도 메타에 넣는다
python3 - "$META" "$ready_s" <<'EOF'
import json, sys
p, s = sys.argv[1], float(sys.argv[2])
d = json.load(open(p, encoding="utf-8")); d["ready_s"] = s
open(p, "w", encoding="utf-8").write(json.dumps(d, indent=2, ensure_ascii=False))
EOF
echo "meta: $META"
grep -E '"(gpu|attention_backend|kv_cache_tokens|max_concurrency|engine_init_s)"' "$META"
