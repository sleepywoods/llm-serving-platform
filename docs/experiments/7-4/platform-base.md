# 7-4 기반: VPC + EKS + Karpenter GPU 노드 + ECR 미러 (2026-12-13)

## 무엇을 만들었나
| 단위 | 위치 | 내용 |
|---|---|---|
| 1 VPC | `infra/eks/vpc.tf` | 3 AZ, 퍼블릭 /24 ×3, 프라이빗 /19 ×3, NAT 1개(1a), S3 게이트웨이 엔드포인트 |
| 2 EKS | `infra/eks/eks.tf` | 1.37, access entry(API) 인증, API 공개 주소는 내 IP만, 시스템 노드 m7i-flex.large ×2(온디맨드), 관리형 애드온 4개 |
| 3 Karpenter | `infra/eks/karpenter.tf`, `k8s/karpenter/` | 1.15.4, 컨트롤러 권한은 Pod Identity, 중단 알림 SQS + EventBridge 5종, GPU NodePool(g4dn/g5/g6/g6e xlarge, 온디맨드, cpu 8 한도) |
| GPU | `k8s/nvidia/` | NVIDIA device plugin 0.20.2 (NFD 없이 NodePool 라벨 `nvidia.com/gpu.present=true`로 배치) |
| 레지스트리 | `infra/registry/` (따로 둠) | ECR `mirror/vllm-openai` (IMMUTABLE, 푸시 시 스캔). infra/eks를 destroy해도 이미지는 남음 |
| 미러링 | `infra/eks/mirror.tf`, `k8s/tools/` | crane Job이 Docker Hub → ECR 복사. 권한은 Pod Identity(mirror/* 저장소에 push만) |

## 측정
### 클러스터 생성
- `terraform apply` 33개: EKS 컨트롤 플레인 10분 9초, 노드 그룹 1분 30초. 전체 약 13분
- 파드는 노드와 같은 VPC 대역의 IP를 따로 받음 (예: 노드 10.0.126.190, coredns 10.0.116.123) = VPC CNI

### Karpenter GPU 노드 (g4dn.xlarge, 스모크 테스트)
| 시점 (UTC) | 사건 | 경과 |
|---|---|---|
| 04:06:39 | 파드 생성 (`nvidia.com/gpu: 1` 요청) → Pending | 0 s |
| 04:06:45 | Karpenter가 NodeClaim 생성 (후보 4종 중 최저가 g4dn.xlarge) | 6 s |
| 04:06:47 | EC2 실행 | 8 s |
| 04:07:08 | 노드 등록 (access entry EC2_LINUX) | 29 s |
| 04:07:28 | 노드 Ready + 파드 배치 | 49 s |
| 04:12:45 | 이미지 pull 완료 (ECR, 10 GB 압축) | 366 s (pull 5분 16초) |
| 04:12:45 | nvidia-smi: Tesla T4, 드라이버 580.196.11, CUDA 13.2 | |
| 04:15:57 | 파드 삭제 후 빈 노드 → Karpenter가 정리 결정 (consolidateAfter 2m) | |
| 04:16:02 | EC2 종료 시작 | |

- 노드 준비는 49초, **이미지 pull이 5분 16초로 86%**. E5(7-3)의 "콜드 스타트는 이미지가 결정한다"가 EKS에서도 그대로 재현됨 → E9 개선 전 기준값
- ECR(같은 리전, S3 엔드포인트)로 바꿔도 7-3의 Docker Hub pull(296 s)보다 빠르지 않음 → 병목은 네트워크 경로가 아니라 **압축 해제·쓰기**일 가능성. E9에서 확인 (후보: 이미지 사전 적재 스냅샷, SOCI 지연 로딩, 이미지 경량화)

### NAT 바이트 (CloudWatch AWS/NATGateway, 5분 합계)
| 구간 (UTC) | 작업 | NAT 들어옴 (BytesInFromDestination) | NAT 나감 (BytesOutToDestination) |
|---|---|---|---|
| 04:00~04:05 | 미러링: Docker Hub pull + ECR push (각 10 GB) | 0.15 GB | **10.40 GB** |
| 04:05~04:10 | GPU 노드가 ECR에서 10 GB pull | 0.06 GB | 0.00 GB |

- **ECR pull → S3 게이트웨이 엔드포인트 가설 확인**: 10 GB를 받았는데 NAT는 0.06 GB(인증·매니페스트만)
- **ECR push는 NAT를 지남** (10.4 GB): 업로드는 S3로 직접 가지 않고 ECR API 엔드포인트로 감. 미러링 1회 NAT 비용 약 $0.47
- **예상 밖**: Docker Hub에서 10 GB를 받았는데 NAT 들어옴이 0.15 GB. 가설: Docker Hub 층 저장소가 us-east-1 S3라서 리다이렉트 URL이 S3로 가고, S3 게이트웨이 엔드포인트로 빠짐. 확인 필요(crane `-v`로 리다이렉트 호스트 기록)
- 결론: 이미지를 ECR에 한 번 올려 두면 이후 노드마다 받는 비용은 NAT 0. push 쪽을 줄이려면 ECR 인터페이스 엔드포인트(시간당 요금)가 있지만 미러링은 드물어 불필요

## 의사결정
- **레지스트리를 별도 스택으로**: EKS는 시간당 비용이라 작업마다 destroy, 이미지는 GB-월 요금이라 남김. 다시 복사하는 비용(NAT·시간)보다 보관이 쌈 (10 GB × $0.10/GB-월 = 약 $1/월, 가격 확인 필요)
- **AMI 버전 고정** `al2023@v20261210`: `@latest`면 새 AMI가 나올 때 Karpenter가 노드를 교체(drift)해 실험 중 vLLM이 재시작될 수 있음
- **GPU NodePool cpu 한도 8**: G and VT 온디맨드 할당량 8 vCPU = xlarge 2대. 한도가 없으면 Karpenter가 3번째 노드를 시도하다 할당량 오류. 16 승인 시 `cpu: "16"`
- **consolidationPolicy WhenEmpty**: 사용 중인 GPU 노드를 비용 때문에 옮기면 vLLM 재시작(1분 이상)이 생김 → 빈 노드만 정리
- **IMDS hop limit 1**: 파드는 노드 역할을 빌려 쓸 수 없음 → AWS 권한은 Pod Identity로만
- **ZonalShift 끔**: 단일 NAT 구조라 AZ 장애 시 이점이 작고 권한을 하나 줄임
- **Spot 미사용**: Spot 할당량 0 (증설 요청 중). E10에서 추가

## 발견·메모
- CoreDNS 2개가 같은 노드에 뜸 (기본 배치) → 그 노드가 죽으면 DNS 전체 중단. 보안·안정성 단계에서 topologySpreadConstraints 또는 PDB 확인
- g4dn 종료가 몇 분간 shutting-down에 머묾. NodeClaim은 EC2가 terminated가 될 때까지 남음(finalizer)
- 노드 역할의 CNI 권한은 vpc-cni만 Pod Identity로 옮기는 것이 최소 권한 (개선 후보)

## 비용 (이 단위)
| 항목 | 비용 |
|---|---|
| EKS + 시스템 노드 2 + NAT (시간당 약 $0.35) | 켜 둔 시간만큼 |
| g4dn.xlarge 약 10분 | 약 $0.09 |
| NAT 데이터 약 10.6 GB | 약 $0.48 |
| ECR 저장 10 GB | 월 약 $1 (확인 필요) |
