#!/usr/bin/env bash
# 클러스터 안 구성 요소를 한 번에 복원한다 (infra/eks terraform apply 직후, Git Bash, 저장소 루트에서)
#   bash k8s/bootstrap.sh <라우터 이미지 태그> <API 키 파일 경로(git 밖)>
# - GPU는 띄우지 않는다: sft30m은 replicas 0 + KEDA 일시 정지(0대)로 올림. 실험할 때 README의 "재개"로 1대
# - 이미지 미러링은 하지 않는다: ECR(infra/registry)은 destroy 대상이 아니라 이미 있음
# - 단계별 소요 시간을 출력 (재현성 기록용)
set -euo pipefail
export MSYS_NO_PATHCONV=1
ROUTER_TAG=$1
KEY_FILE=$2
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
kubectl apply -f k8s/monitoring/dashboards/vllm-dashboard.yaml >/dev/null

step "AWS Load Balancer Controller 3.7.1"
"$HELM" repo add eks https://aws.github.io/eks-charts --force-update >/dev/null
"$HELM" upgrade --install aws-load-balancer-controller eks/aws-load-balancer-controller --version 3.7.1 \
  -n kube-system -f k8s/lbc/values.yaml --set vpcId="$(cd infra/eks && terraform output -raw vpc_id)" --wait >/dev/null

step "KEDA 2.21.1"
"$HELM" upgrade --install keda kedacore/keda --version 2.21.1 \
  --namespace keda --create-namespace -f k8s/keda/values.yaml --wait >/dev/null

step "서빙 sft30m (replicas 0, KEDA 일시 정지)"
sed 's/^  replicas: 1 /  replicas: 0 /' k8s/serving/sft30m.yaml | kubectl apply -f - >/dev/null
kubectl apply -f k8s/monitoring/vllm-podmonitor.yaml >/dev/null   # serving 네임스페이스가 생긴 뒤
kubectl annotate -f k8s/keda/sft30m-scaledobject.yaml --local -o yaml \
  autoscaling.keda.sh/paused-replicas=0 | kubectl apply -f - >/dev/null

step "서빙 gpt2-xl (replicas 0, 모델은 S3에서 스트리밍)"
sed 's/^  replicas: 1$/  replicas: 0/' k8s/serving/gpt2-xl.yaml | kubectl apply -f - >/dev/null

step "라우터 ($ROUTER_TAG)"
kubectl -n serving create secret generic router-api-keys --from-file=api-keys="$KEY_FILE" \
  --dry-run=client -o yaml | kubectl apply -f - >/dev/null
ROUTER_TAG=$ROUTER_TAG envsubst '${ROUTER_TAG}' < k8s/router/router.yaml | kubectl apply -f - >/dev/null
kubectl -n serving rollout status deploy/router --timeout=180s >/dev/null

step "Ingress (ALB, 내 IP만) + readiness gate"
# readiness gate는 파드가 생길 때 웹훅이 넣는데, 그때 TargetGroupBinding이 있어야 함 → Ingress 뒤 라우터 재시작
kubectl label namespace serving elbv2.k8s.aws/pod-readiness-gate-inject=enabled --overwrite >/dev/null
MY_IP=$(curl -s https://checkip.amazonaws.com) envsubst '${MY_IP}' < k8s/router/ingress.yaml | kubectl apply -f - >/dev/null
until kubectl -n serving get targetgroupbindings --no-headers 2>/dev/null | grep -q router; do sleep 3; done
kubectl -n serving rollout restart deploy/router >/dev/null
kubectl -n serving rollout status deploy/router --timeout=300s >/dev/null
echo "  ALB: http://$(kubectl -n serving get ingress router -o jsonpath='{.status.loadBalancer.ingress[0].hostname}')"

step "완료"
kubectl get pods -A --no-headers | awk '{print $1}' | sort | uniq -c
