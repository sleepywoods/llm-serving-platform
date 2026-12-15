#!/usr/bin/env bash
# NetworkPolicy 확인: 같은 검사를 정책 적용 전/후에 돌려 비교 (저장소 루트, Git Bash)
#   bash k8s/security/np-test.sh <ALB 주소> <API 키 파일>
# 각 줄: 경로 → 결과 (OK = 연결됨/HTTP 코드, BLOCKED = 3초 안에 연결 안 됨)
set -uo pipefail
export MSYS_NO_PATHCONV=1
ALB=$1
KEY=$(head -1 "$2" | tr -d '\r\n')   # 출력하지 않음
IMG=public.ecr.aws/docker/library/busybox:1.37
probe() {  # <이름> <네임스페이스> <라벨> <URL>
  local out
  out=$(kubectl run "np-$RANDOM" -n "$2" --rm -i --restart=Never --quiet --image=$IMG --labels="$3" \
        --overrides='{"spec":{"affinity":{"nodeAffinity":{"requiredDuringSchedulingIgnoredDuringExecution":{"nodeSelectorTerms":[{"matchExpressions":[{"key":"karpenter.sh/nodepool","operator":"DoesNotExist"}]}]}}}}}' \
        -- sh -c "wget -q -T 3 -O /dev/null '$4' && echo OK || echo BLOCKED" 2>/dev/null | tail -1)
  printf '%-48s %s\n' "$1" "$out"
}
probe "default ns 파드 → vLLM sft30m:8000"            default  app=np-test  http://sft30m.serving:8000/health
probe "serving 아무 파드 → vLLM :8000"                 serving  app=np-test  http://sft30m.serving:8000/health
probe "serving loadtest 라벨 → vLLM :8000"             serving  app=loadtest http://sft30m.serving:8000/health
probe "default ns 파드 → router:80 (/healthz)"         default  app=np-test  http://router.serving/healthz
probe "monitoring ns 파드 → vLLM /metrics"             monitoring app=np-test http://sft30m.serving:8000/metrics
# 라우터 파드에서 나가는 트래픽 (라우터 이미지의 python)
RP=$(kubectl -n serving get pod -l app=router -o jsonpath='{.items[0].metadata.name}')
for u in http://sft30m-pods.serving.svc.cluster.local:8000/health https://checkip.amazonaws.com; do
  r=$(kubectl -n serving exec "$RP" -- python -c "import urllib.request as u;u.urlopen('$u',timeout=3);print('OK')" 2>/dev/null || echo BLOCKED)
  printf '%-48s %s\n' "router 파드 → $u" "$r"
done
# vLLM 파드에서 나가는 트래픽: 모델 저장소·자격 증명은 되고, 클러스터 안 다른 곳·인스턴스 메타데이터는 막혀야 함
VP=$(kubectl -n serving get pod -l role=vllm --field-selector=status.phase=Running -o jsonpath='{.items[0].metadata.name}')
for t in huggingface.co:443 s3.us-east-1.amazonaws.com:443 169.254.170.23:80 \
         router.serving:80 kps-grafana.monitoring:80 kubernetes.default:443 169.254.169.254:80; do
  r=$(kubectl -n serving exec "$VP" -- python3 -c "import socket;socket.create_connection(('${t%:*}',${t#*:}),3);print('OK')" 2>/dev/null || echo BLOCKED)
  printf '%-48s %s\n' "vLLM 파드 → $t" "$r"
done
# 외부(노트북) → ALB → router → vLLM
c=$(curl -s -o /dev/null -w '%{http_code}' -m 20 -H "Authorization: Bearer $KEY" -H 'Content-Type: application/json' \
    -d '{"model":"skmbkang/tinystories-gpt2-30m-sft","prompt":"Once upon a time","max_tokens":8}' "$ALB/v1/completions")
printf '%-48s %s\n' "노트북 → ALB → router → vLLM (생성)" "HTTP $c"
kubectl -n serving get pods -l 'app in (router,sft30m)' --no-headers | awk '{printf "%-48s %s restarts=%s\n", "파드 상태 "$1, $2, $4}'
