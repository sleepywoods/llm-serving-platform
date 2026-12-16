#!/usr/bin/env bash
# 온보딩 측정 실행 (Git Bash, 저장소 루트). 후보마다 임시 GPU 노드가 뜸 = 요금 발생
#   bash onboarding/run.sh onboarding/requests/qwen25-05b.json [--no-filter]
# 끝나면: python onboarding/publish.py <워크플로 이름>   → 배포 제안 브랜치
set -euo pipefail
export MSYS_NO_PATHCONV=1
REQ=${1:?요청 파일}; FILTER=${2:---top-k=3}
REG=547476790396.dkr.ecr.us-east-1.amazonaws.com
# 이미지 태그 = 그 이미지 파일을 마지막으로 바꾼 커밋 (CI와 같은 규칙)
CLIENT_TAG=$(git log -1 --format=%H -- loadtest/vllm_client.py loadtest/vllm_sweep.py loadtest/Dockerfile.client onboarding/measure.py onboarding/decide.py onboarding/catalog.json | cut -c1-12)
FILTER_TAG=$(git log -1 --format=%H -- onboarding/filter onboarding/candidates.py onboarding/catalog.json onboarding/vllm_archs.json | cut -c1-12)
WF=$(python - "$REQ" "$FILTER" "$REG/loadtest-client:$CLIENT_TAG" "$REG/onboarding-filter:$FILTER_TAG" <<'PY' | kubectl create -f - -o jsonpath='{.metadata.name}'
import json, sys
req = json.load(open(sys.argv[1], encoding="utf-8"))
params = {"request": json.dumps(req), "filter-args": sys.argv[2], "client-image": sys.argv[3], "filter-image": sys.argv[4]}
print(json.dumps({"apiVersion": "argoproj.io/v1alpha1", "kind": "Workflow",
                  "metadata": {"generateName": f"onboard-{req['name']}-", "namespace": "onboarding"},
                  "spec": {"workflowTemplateRef": {"name": "onboard"},
                           "arguments": {"parameters": [{"name": k, "value": v} for k, v in params.items()]}}}))
PY
)
echo "$WF"
