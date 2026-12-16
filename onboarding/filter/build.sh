#!/usr/bin/env bash
# 필터 이미지 빌드 (저장소 루트, Git Bash). CloudGPUFit 원본은 읽기만 하고, 필요한 파일만 임시 폴더로 복사
#   CLOUDGPUFIT_DIR=<CloudGPUFit 경로> bash onboarding/filter/build.sh <이미지:태그>
set -euo pipefail
IMAGE=${1:?이미지:태그}; SRC=${CLOUDGPUFIT_DIR:?CloudGPUFit 경로}
CTX=$(mktemp -d); trap 'rm -rf "$CTX"' EXIT
mkdir -p "$CTX/cloudgpufit/orchestrator/dev"
cp "$SRC"/*.py "$SRC"/*.json "$CTX/cloudgpufit/"    # cache_key.py가 상위 폴더 파일의 해시를 계산함
cp "$SRC"/orchestrator/*.py "$CTX/cloudgpufit/orchestrator/"
cp "$SRC"/orchestrator/dev/predict_from_file.py "$CTX/cloudgpufit/orchestrator/dev/"
(cd "$SRC" && tar cf - --exclude=__pycache__ --exclude=regression orchestrator/eager_runtime vram_final) | tar xf - -C "$CTX/cloudgpufit"
git -C "$SRC" rev-parse --short HEAD > "$CTX/cloudgpufit/COMMIT"
cp onboarding/candidates.py onboarding/catalog.json onboarding/vllm_archs.json "$CTX/"
docker build --provenance=false -t "$IMAGE" -f onboarding/filter/Dockerfile "$CTX"
