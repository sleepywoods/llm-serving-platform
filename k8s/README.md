# k8s/: 클러스터 안에 올리는 것들

`infra/eks`(Terraform)가 AWS 쪽(클러스터, IAM, 큐)을 만들고, 여기서는 클러스터 안의 구성 요소를 설치한다.

| 경로 | 내용 | 설치 |
|---|---|---|
| `karpenter/values.yaml` | Karpenter 1.15.4 컨트롤러 | helm |
| `karpenter/gpu.yaml` | GPU EC2NodeClass + NodePool (g4dn/g5/g6/g6e xlarge, 온디맨드, cpu 16 한도) | kubectl |
| `nvidia/values.yaml` | NVIDIA device plugin 0.20.2 | helm |
| `tools/image-mirror-job.yaml` | Docker Hub → ECR 이미지 복사 Job (Pod Identity) | envsubst + kubectl |
| `test/gpu-smoke.yaml` | GPU 노드 생성 → nvidia-smi 확인 | envsubst + kubectl |
| `tools/model-mirror-job.yaml` + `tools/model_mirror.py` | HF → S3 모델 복사 (sha256 검증, manifest) | configmap + envsubst + kubectl |
| `lbc/values.yaml` | AWS Load Balancer Controller 3.7.1 (Ingress → ALB) | helm |
| `security/np-test.sh` | 네트워크 정책 적용 전/후 확인 | bash |
| `../charts/model` + `../deploy/<모델>.yaml` | 모델 1개 = 릴리스 1개 (vLLM, Service, KEDA, PDB) | helm |
| `../charts/router` + `../deploy/router.yaml` | 라우터, ALB Ingress, serving 공통 정책(NetworkPolicy, 지표 수집) | helm |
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
`infra/eks`에서 `terraform apply` → 저장소 루트에서 `bash k8s/bootstrap.sh [API 키 해시 파일]` (약 16분 + 10분). 라우터·모델은 Argo CD가 Git `release` 브랜치대로 배포

## 정리
```bash
kubectl -n argocd delete applicationset models   # 가장 먼저: 남아 있으면 지운 모델 앱을 다시 만듦 (모델 앱도 함께 지워짐)
kubectl -n argocd delete app --all     # 먼저: 남아 있으면 아래에서 지운 Ingress를 Argo CD가 몇 초 만에 되살림 (앱만 지워지고 자원은 남음)
kubectl delete ingress --all -A      # ALB·보안 그룹은 LB Controller가 만든 것 → 컨트롤러가 살아 있을 때 지워야 함
aws elbv2 describe-load-balancers --profile llm-platform --region us-east-1 --query 'LoadBalancers[].LoadBalancerName'   # 빈 목록 확인
kubectl delete pod gpu-smoke --ignore-not-found
kubectl delete nodepool --all        # Karpenter가 만든 노드를 Karpenter가 지움 (destroy 전에 반드시)
kubectl get nodeclaims               # 비었는지 확인
# 그다음 infra/eks에서 terraform destroy
```
`terraform destroy`를 먼저 하면 Karpenter·LB Controller가 사라져 GPU EC2·ALB가 고아로 남을 수 있다 → 위 순서가 중요.
destroy가 서브넷 DependencyViolation으로 멈추면: VPC 안 `available` 상태 ENI(`aws-K8S-i-...`, 종료된 노드의 VPC CNI 것)와 남은 보안 그룹을 확인해 지우고 다시 destroy

## 배포 (Argo CD, 2026-12-16부터)
`deploy/*.yaml` 수정 → main에 푸시 → CI 통과 → CI가 `release` 브랜치를 옮김 → Argo CD가 반영 (약 2~4분). 되돌리기는 `git revert`.
- `argocd/values.yaml`(설치, 읽기 권한 축소), `argocd/rbac.yaml`(쓰기는 serving만), `argocd/apps.yaml`(무엇을 어디에)
- 상태: `kubectl -n argocd get app`. UI: `kubectl -n argocd port-forward svc/argocd-server 8081:80` → http://localhost:8081 (admin, 비밀번호는 Secret `argocd-initial-admin-secret`)
- 모델 켜기/끄기도 Git으로: sft30m은 `autoscaling.paused`, gpt2-xl은 `replicas`

## 차트를 직접 다룰 때 (Argo CD가 없는 클러스터)
```bash
helm upgrade --install sft30m charts/model -n serving -f deploy/sft30m.yaml
helm upgrade --install router charts/router -n serving -f deploy/router.yaml \
  --set-string image.tag=<git sha 12자> --set-string ingress.inboundCidr=<내 IP>/32
helm history sft30m -n serving        # 배포 이력
helm rollback sft30m <번호> -n serving
```
- **모델 추가**: `deploy/<이름>.yaml` 작성 + `deploy/router.yaml`의 `models`에 한 줄. 네트워크 정책·지표 수집은 파드 라벨 `role: vllm`으로 자동 적용
- 잘못된 값(오타, `latest`, 종료 시간 부족, KEDA 기준 ≥ 동시 처리 상한)은 배포 전에 거부됨
- 라우터를 배포할 때 `--set` 두 값을 매번 함께 넣어야 함 (빠지면 스키마 검사에서 실패)

### 모델 켜기 / 끄기
- KEDA 모델 끄기: `helm upgrade sft30m charts/model -n serving -f deploy/sft30m.yaml --set autoscaling.paused=true`
- 켜기: 같은 명령에서 `--set`만 뺌. 0대에서 1대로 안 늘면 `kubectl -n serving scale deploy/sft30m --replicas=1` (0대에는 지표가 없어 HPA가 늘리지 못함)
- KEDA가 없는 모델: `--set replicas=0` 또는 `1`

## API 키
라우터 비밀에는 키의 **해시만** 둔다. 원문은 만들 때 한 번 파일로 나오고, 그 파일을 사용자에게 안전하게 전달한 뒤 지운다.
```bash
python router/make_key.py alice <git 밖 경로>/alice.key 32 >> <git 밖 경로>/router-key-hashes   # 마지막 숫자 = 모델당 동시 요청 상한(생략 가능)
aws secretsmanager put-secret-value --profile llm-platform --secret-id llm-platform/router-api-keys --secret-string file://<...>/router-key-hashes
kubectl -n serving rollout restart deploy/router     # 라우터는 시작할 때만 읽음
```
- 해시 파일은 전체 목록이다. 한 줄을 빼고 다시 넣으면 그 키는 폐기됨
- 부하 테스트 Job은 자기 키 원문을 `llm-platform/loadtest-api-key`에서 읽는다 (이름 `loadtest`로 만들어 해시는 라우터 비밀에, 원문은 이 비밀에)

## 네트워크 정책 (charts/router/templates/networkpolicy.yaml)
- 들어오는 트래픽 기본 차단. 허용: ALB(퍼블릭 서브넷)·loadtest·monitoring → router:8080, router·loadtest·monitoring → vLLM:8000
- 나가는 트래픽: 라우터는 DNS·vLLM만. vLLM은 DNS·인터넷 443(S3, HF)·Pod Identity 에이전트만 (사설 대역과 인스턴스 메타데이터 차단)
- 확인: `bash k8s/security/np-test.sh <ALB 주소> <키 원문 파일>`
- 위반은 오류가 아니라 연결 시간 초과로 보임
