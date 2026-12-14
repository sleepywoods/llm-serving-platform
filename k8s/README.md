# k8s/: 클러스터 안에 올리는 것들

`infra/eks`(Terraform)가 AWS 쪽(클러스터, IAM, 큐)을 만들고, 여기서는 클러스터 안의 구성 요소를 설치한다.

| 경로 | 내용 | 설치 |
|---|---|---|
| `karpenter/values.yaml` | Karpenter 1.15.4 컨트롤러 | helm |
| `karpenter/gpu.yaml` | GPU EC2NodeClass + NodePool (g4dn/g5/g6/g6e xlarge, 온디맨드, cpu 8 한도) | kubectl |
| `nvidia/values.yaml` | NVIDIA device plugin 0.20.2 | helm |
| `tools/image-mirror-job.yaml` | Docker Hub → ECR 이미지 복사 Job (Pod Identity) | envsubst + kubectl |
| `test/gpu-smoke.yaml` | GPU 노드 생성 → nvidia-smi 확인 | envsubst + kubectl |
| `serving/gpt2-xl.yaml` | gpt2-xl (g5.xlarge), S3에서 vLLM이 직접 스트리밍 로드 | kubectl |
| `tools/model-mirror-job.yaml` + `tools/model_mirror.py` | HF → S3 모델 복사 (sha256 검증, manifest) | configmap + envsubst + kubectl |
| `lbc/values.yaml` | AWS Load Balancer Controller 3.7.1 (Ingress → ALB) | helm |
| `router/ingress.yaml` | 라우터 외부 진입 ALB (내 IP/32만, HTTP) | envsubst + kubectl |
| `security/networkpolicy.yaml` | serving 네트워크 정책 (기본 차단 + 허용 경로) | kubectl |
| `karpenter/gpu-ebs-cache.yaml` | E9 실험용: containerd를 EBS(스냅샷) 볼륨에 | sed + kubectl |
| `bootstrap.sh` | 위 전부를 순서대로 복원 (GPU는 0대로) | bash |

## 순서 (Git Bash, 저장소 루트)
```bash
export MSYS_NO_PATHCONV=1
aws eks update-kubeconfig --region us-east-1 --name llm-platform --profile llm-platform

# 1) Karpenter (시스템 노드에 뜸)
helm registry logout public.ecr.aws   # 공개 ECR은 비로그인 pull
helm upgrade --install karpenter oci://public.ecr.aws/karpenter/karpenter --version 1.15.4 \
  --namespace kube-system -f k8s/karpenter/values.yaml --wait
kubectl apply -f k8s/karpenter/gpu.yaml

# 2) NVIDIA device plugin (GPU 노드가 생기면 그 위에 뜸)
helm repo add nvdp https://nvidia.github.io/k8s-device-plugin
helm upgrade --install nvdp nvdp/nvidia-device-plugin --version 0.20.2 \
  --namespace kube-system -f k8s/nvidia/values.yaml

# 3) 이미지 미러링 (vLLM v0.35.0, 압축 10 GB: NAT로 받고 NAT로 올림 ≈ 20 GB × $0.045)
export REGISTRY=547476790396.dkr.ecr.us-east-1.amazonaws.com JOB_SUFFIX=vllm-v0-35-0
export SRC=docker.io/vllm/vllm-openai:v0.35.0 DST=$REGISTRY/mirror/vllm-openai:v0.35.0
envsubst '${REGISTRY} ${JOB_SUFFIX} ${SRC} ${DST}' < k8s/tools/image-mirror-job.yaml | kubectl apply -f -

# 4) GPU 확인 (g4dn.xlarge 1대가 생김 → 끝나면 2분 뒤 자동 삭제)
IMAGE=$DST envsubst '${IMAGE}' < k8s/test/gpu-smoke.yaml | kubectl apply -f -

# 5) 모니터링: Prometheus + Grafana (시스템 노드), DCGM Exporter (GPU 노드가 생기면 그 위에)
helm repo add prometheus-community https://prometheus-community.github.io/helm-charts
helm repo add gpu-helm-charts https://nvidia.github.io/dcgm-exporter/helm-charts
helm upgrade --install kps prometheus-community/kube-prometheus-stack --version 96.2.1 \
  --namespace monitoring --create-namespace -f k8s/monitoring/values.yaml --wait
helm upgrade --install dcgm gpu-helm-charts/dcgm-exporter --version 4.10.0 \
  --namespace monitoring -f k8s/monitoring/dcgm-values.yaml
kubectl apply -f k8s/monitoring/vllm-podmonitor.yaml

# 알림·비용: 기록 규칙(가격표 × 노드 → 시간당 비용)과 알림 규칙, 비용 대시보드
#   대응 절차는 docs/runbook.md, 알림 수신자는 아직 없음(Alertmanager UI에서만 확인)
kubectl apply -f k8s/monitoring/rules/
python k8s/monitoring/dashboards/make_cost_dashboard.py   # 패널을 고쳤을 때만
kubectl apply -f k8s/monitoring/dashboards/cost-dashboard.yaml
# 알림 목록: http://localhost:9093
kubectl -n monitoring port-forward svc/kps-kube-prometheus-stack-alertmanager 9093:9093

# Grafana 접속 (외부 공개 없음): http://localhost:3000, 사용자 admin
kubectl -n monitoring port-forward svc/kps-grafana 3000:80
# 비밀번호는 Secret에만 있음. 화면에 찍지 말고 클립보드로 (PowerShell):
#   kubectl -n monitoring get secret kps-grafana -o jsonpath="{.data.admin-password}" | % { [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($_)) } | Set-Clipboard
```

## 복원 (destroy 후 다시 만들 때)
`infra/eks`에서 `terraform apply` → 저장소 루트에서 `bash k8s/bootstrap.sh <라우터 태그> [API 키 파일]` (약 20분 + 4분)

## 정리
```bash
kubectl delete ingress --all -A      # ALB·보안 그룹은 LB Controller가 만든 것 → 컨트롤러가 살아 있을 때 지워야 함
aws elbv2 describe-load-balancers --profile llm-platform --region us-east-1 --query 'LoadBalancers[].LoadBalancerName'   # 빈 목록 확인
kubectl delete pod gpu-smoke --ignore-not-found
kubectl delete nodepool gpu          # Karpenter가 만든 노드를 Karpenter가 지움 (destroy 전에 반드시)
kubectl get nodeclaims               # 비었는지 확인
# 그다음 infra/eks에서 terraform destroy
```
`terraform destroy`를 먼저 하면 Karpenter·LB Controller가 사라져 GPU EC2·ALB가 고아로 남을 수 있다 → 위 순서가 중요.
destroy가 서브넷 DependencyViolation으로 멈추면: VPC 안 `available` 상태 ENI(`aws-K8S-i-...`, 종료된 노드의 VPC CNI 것)와 남은 보안 그룹을 확인해 지우고 다시 destroy

## 라우터 (k8s/router/router.yaml)
API 키 원본은 Secrets Manager `llm-platform/router-api-keys` (infra/registry). 키는 git 밖에서 만들고 출력하지 않는다:
```
python -c "import secrets;print('sk-'+secrets.token_urlsafe(32))" > <scratch>/router-api-key
aws secretsmanager put-secret-value --profile llm-platform --secret-id llm-platform/router-api-keys --secret-string file://<scratch>/router-api-key
ROUTER_TAG=<git sha> envsubst '${ROUTER_TAG}' < k8s/router/router.yaml | kubectl apply -f -
```
- 파드(SA router) → Pod Identity → Secrets Store CSI 드라이버 + AWS 프로바이더가 `/etc/router/api-keys`로 마운트 (쿠버네티스 Secret 없음)
- 키 교체: `put-secret-value` → `kubectl -n serving rollout restart deploy/router` (라우터는 시작할 때만 읽음, 드라이버 자동 갱신 끔)
- 부하 테스트를 라우터 경유로: `BASE=http://router.serving` (Job의 SA loadtest가 같은 비밀을 마운트해 LLM_API_KEY로 씀)

## 네트워크 정책 (k8s/security/networkpolicy.yaml)
- serving 들어오는 트래픽 기본 차단. 허용: ALB(퍼블릭 서브넷)·loadtest·monitoring → router:8080, router·loadtest·monitoring → vLLM:8000
- 라우터 나가는 트래픽은 DNS와 vLLM만. 확인: `bash k8s/security/np-test.sh <ALB 주소> <키 파일>`
- 새 파드가 vLLM에 직접 붙어야 하면 라벨 `app: loadtest`를 주거나 정책에 추가 (아니면 조용히 연결 시간 초과)

## KEDA 일시 정지 / 재개
- 정지(GPU 0대): `kubectl -n serving annotate scaledobject sft30m autoscaling.keda.sh/paused-replicas="0" --overwrite`
- 재개: 주석 제거 후 직접 1대 (0대에서는 지표가 없어 HPA가 늘리지 못함)
  `kubectl -n serving annotate scaledobject sft30m autoscaling.keda.sh/paused-replicas-` → `kubectl -n serving scale deploy/sft30m --replicas=1`
