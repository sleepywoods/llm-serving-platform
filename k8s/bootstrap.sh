#!/usr/bin/env bash
# 클러스터 안 구성 요소를 한 번에 복원한다 (infra/eks terraform apply 직후, Git Bash, 저장소 루트에서)
#   bash k8s/bootstrap.sh [API 키 해시 파일 경로]
#   라우터·모델은 Argo CD가 Git(release)의 deploy/*.yaml대로 배포함 → 이미지 태그를 인자로 받지 않음. 로컬의 커밋하지 않은 변경은 반영되지 않음
#   해시 파일(router/make_key.py가 출력한 줄들)을 주면 Secrets Manager(llm-platform/router-api-keys)에 새 버전으로 넣음. 이미 있으면 생략 가능
# - GPU는 띄우지 않는다: Git의 값이 0대/일시정지인지 먼저 확인하고, 아니면 멈춤 (ALLOW_GPU=1이면 진행)
# - 이미지 미러링은 하지 않는다: ECR(infra/registry)은 destroy 대상이 아니라 이미 있음
# - 단계별 소요 시간을 출력 (재현성 기록용)
set -euo pipefail
export MSYS_NO_PATHCONV=1
KEY_FILE=${1:-}
git fetch -q origin release
if [ "${ALLOW_GPU:-0}" != 1 ]; then
  # 모델 값 파일 전부: 일시정지이거나 0대가 아니면 GPU가 뜸
  for f in $(git ls-tree --name-only origin/release deploy/ | grep -v '^deploy/router.yaml$'); do
    git show "origin/release:$f" | grep -qE '^  paused: true|^replicas: 0' \
      || { echo "Git(release)에서 모델이 켜져 있음: $f → 부트스트랩하면 GPU가 뜸. 의도했다면 ALLOW_GPU=1"; exit 1; }
  done
fi
HELM=${HELM:-$(command -v helm || ls "$LOCALAPPDATA"/Microsoft/WinGet/Packages/Helm.Helm_*/*/helm.exe | head -1)}
T0=$(date +%s)
step() { echo "[$(( $(date +%s) - T0 ))s] $*"; }

step "kubeconfig"
aws eks update-kubeconfig --region us-east-1 --name llm-platform --profile llm-platform >/dev/null

step "Karpenter 1.15.4 + GPU NodePool"
"$HELM" registry logout public.ecr.aws >/dev/null 2>&1 || true
"$HELM" upgrade --install karpenter oci://public.ecr.aws/karpenter/karpenter --version 1.15.4 \
  --namespace kube-system -f k8s/karpenter/values.yaml --wait >/dev/null
kubectl apply -f k8s/karpenter/gpu.yaml >/dev/null

step "NVIDIA device plugin 0.20.2"
"$HELM" repo add nvdp https://nvidia.github.io/k8s-device-plugin --force-update >/dev/null
"$HELM" repo add prometheus-community https://prometheus-community.github.io/helm-charts --force-update >/dev/null
"$HELM" repo add gpu-helm-charts https://nvidia.github.io/dcgm-exporter/helm-charts --force-update >/dev/null
"$HELM" repo add kedacore https://kedacore.github.io/charts --force-update >/dev/null
"$HELM" upgrade --install nvdp nvdp/nvidia-device-plugin --version 0.20.2 \
  --namespace kube-system -f k8s/nvidia/values.yaml >/dev/null

step "kube-prometheus-stack 96.2.1 + DCGM 4.10.0 + PodMonitor + 대시보드"
"$HELM" upgrade --install kps prometheus-community/kube-prometheus-stack --version 96.2.1 \
  --namespace monitoring --create-namespace -f k8s/monitoring/values.yaml --wait >/dev/null
"$HELM" upgrade --install dcgm gpu-helm-charts/dcgm-exporter --version 4.10.0 \
  --namespace monitoring -f k8s/monitoring/dcgm-values.yaml >/dev/null
kubectl apply -f k8s/monitoring/dashboards/vllm-dashboard.yaml -f k8s/monitoring/dashboards/cost-dashboard.yaml >/dev/null
kubectl apply -f k8s/monitoring/rules/ >/dev/null   # 비용 기록 규칙 + 알림 규칙 (PrometheusRule)

step "AWS Load Balancer Controller 3.7.1"
"$HELM" repo add eks https://aws.github.io/eks-charts --force-update >/dev/null
"$HELM" upgrade --install aws-load-balancer-controller eks/aws-load-balancer-controller --version 3.7.1 \
  -n kube-system -f k8s/lbc/values.yaml --set vpcId="$(cd infra/eks && terraform output -raw vpc_id)" --wait >/dev/null

step "Secrets Store CSI 드라이버 + AWS 프로바이더 (ASCP 차트 3.2.0)"
"$HELM" repo add aws-secrets-manager https://aws.github.io/secrets-store-csi-driver-provider-aws --force-update >/dev/null
"$HELM" upgrade --install secrets-provider-aws aws-secrets-manager/secrets-store-csi-driver-provider-aws --version 3.2.0 \
  -n kube-system --wait >/dev/null

step "Alertmanager → Slack (웹훅 URL이 Secrets Manager에 있을 때만)"
# 값이 없으면 CSI 마운트 실패로 Alertmanager가 멈추므로 건너뜀 (알림은 UI에서만 보임)
if aws secretsmanager get-secret-value --profile llm-platform --region us-east-1 --secret-id llm-platform/alertmanager-slack-webhook \
     --query VersionId --output text >/dev/null 2>&1; then
  kubectl apply -f k8s/monitoring/alertmanager-slack.yaml >/dev/null
  "$HELM" upgrade kps prometheus-community/kube-prometheus-stack --version 96.2.1 -n monitoring \
    -f k8s/monitoring/values.yaml -f k8s/monitoring/alertmanager-slack-values.yaml --wait >/dev/null
else
  echo "  웹훅 비밀에 값이 없음 → 건너뜀"
fi

step "KEDA 2.21.1"
"$HELM" upgrade --install keda kedacore/keda --version 2.21.1 \
  --namespace keda --create-namespace -f k8s/keda/values.yaml --wait >/dev/null

step "serving 네임스페이스"
kubectl create namespace serving --dry-run=client -o yaml | kubectl apply -f - >/dev/null
# 파드가 ALB 타깃에서 healthy가 되어야 Ready로 치는 readiness gate (E6)
kubectl label namespace serving elbv2.k8s.aws/pod-readiness-gate-inject=enabled --overwrite >/dev/null

step "Argo CD 3.6.6 (차트 10.20.12)"
"$HELM" repo add argo https://argoproj.github.io/argo-helm --force-update >/dev/null
"$HELM" upgrade --install argocd argo/argo-cd --version 10.20.12 -n argocd --create-namespace \
  -f k8s/argocd/values.yaml --wait --timeout 5m >/dev/null
kubectl apply -f k8s/argocd/rbac.yaml >/dev/null

step "온보딩: Argo Workflows 4.1.7 (차트 2.0.22) + 측정용 노드풀 + 워크플로"
kubectl apply -f k8s/onboarding/base.yaml >/dev/null
"$HELM" upgrade --install argo-workflows argo/argo-workflows --version 2.0.22 -n onboarding \
  -f k8s/onboarding/argo-values.yaml --wait >/dev/null
kubectl apply -f k8s/onboarding/workflow.yaml >/dev/null

step "라우터 + 모델 (Argo CD가 Git대로 배포)"
if [ -n "$KEY_FILE" ]; then   # 값은 출력하지 않음
  aws secretsmanager put-secret-value --profile llm-platform --region us-east-1 \
    --secret-id llm-platform/router-api-keys --secret-string "file://$KEY_FILE" >/dev/null
fi
MY_IP=$(curl -s https://checkip.amazonaws.com | tr -d '\r\n')
INBOUND_CIDR="$MY_IP/32" envsubst '${INBOUND_CIDR}' < k8s/argocd/apps.yaml | kubectl apply -f - >/dev/null
# readiness gate는 파드가 생길 때 웹훅이 넣는데, 그때 TargetGroupBinding이 있어야 함 → 생긴 뒤 라우터 재시작
until kubectl -n serving get targetgroupbindings --no-headers 2>/dev/null | grep -q router; do sleep 3; done
kubectl -n serving rollout restart deploy/router >/dev/null
kubectl -n serving rollout status deploy/router --timeout=300s >/dev/null
echo "  ALB: http://$(kubectl -n serving get ingress router -o jsonpath='{.status.loadBalancer.ingress[0].hostname}')"
kubectl -n argocd get app --no-headers

step "완료"
kubectl get pods -A --no-headers | awk '{print $1}' | sort | uniq -c
