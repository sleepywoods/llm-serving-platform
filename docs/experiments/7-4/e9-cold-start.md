# E9 콜드 스타트 단축 (2026-12-13, 진행 중)

## 문제
KEDA 첫 확장(keda-first-scaleout.md): 확장 판단 15 s, 새 파드 Ready 7분 54초 → 그동안 TTFT p95 0.70 s로 SLO 위반 약 8분.
판단이 아니라 **공급**이 느림. 구간: 노드 약 45~53 s / **이미지 pull 313~318 s** / 엔진 준비 약 93 s

## 1단계: pull 병목 진단 (g4dn.xlarge, node-exporter 30 s 간격)
| 구간 | 네트워크 수신 | 루트 EBS 쓰기 | 디스크 busy | CPU |
|---|---|---|---|---|
| 0~2.5분 | 최대 180 MB/s → 0 (다운로드 끝) | 약 130 MB/s | 90~100% | iowait 1.3~2.8 코어 |
| 2.5~5.3분 | 0 | 95~131 MB/s | 70~100% | iowait 0.4~1.4 |
- 다운로드는 2.5분에 끝나고 나머지는 **디스크 쓰기 대기**. 압축 층 10 GB + 푼 층 36 GB ≈ 46 GB ÷ 130 MB/s ≈ 350 s ≈ 실측 318 s
- 130 MB/s = gp3 기본 처리량(125 MiB/s). 그런데 **g4dn.xlarge의 EBS 대역폭이 기본 118.75 / 최대 437.5 MB/s** (describe-instance-types) → 볼륨 처리량을 올려도 인스턴스 쪽 한도와 버스트 크레딧에 막힘
- 노드에 쓰이지 않던 로컬 NVMe(`nvme1n1`, 인스턴스 스토어) 발견

## 2단계: 인스턴스 스토어 RAID0 (`k8s/karpenter/gpu.yaml`)
- `instanceStorePolicy: RAID0` → AL2023에서 Karpenter가 `/dev/md127`로 묶어 `/var/lib/containerd`, `/var/lib/kubelet`(emptyDir 포함)에 마운트. 루트 EBS 100 → 40 GiB
- 후보 4종 모두 인스턴스 스토어 있음 (g4dn 125 GB, g5·g6·g6e 250 GB). 추가 비용 0, 노드와 함께 사라짐(임시 노드라 문제없음)
- 적용 방법이 그대로 drift 실험이 됨: EC2NodeClass 변경 → Karpenter가 기존 노드를 drift로 표시 → 새 노드 생성 → 파드 이동

| | 이전 (EBS) | RAID0 (인스턴스 스토어) |
|---|---|---|
| 노드 Launched → Ready | 약 45~53 s | 44 s |
| **이미지 pull** | **313~318 s** | **236 s (−26%)** |
| 디스크 쓰기 | 약 130 MB/s (EBS 한도) | 약 162 MB/s (로컬 NVMe, busy 100%) |
- 병목은 그대로 **디스크 쓰기**: g4dn.xlarge의 인스턴스 스토어는 물리 NVMe의 작은 조각이라 쓰기 약 160 MB/s
- g5·g6·g6e(250 GB)는 더 빠를 수 있음 → 확인 필요

## 확인한 것
- AMI에 SOCI snapshotter가 설치돼 있으나 **inactive**, containerd는 기본 설정(`discard_unpacked_layers = true`)
- KEDA 재개 함정: `paused-replicas: "0"`을 풀어도 파드 0개 → vLLM 지표 없음 → 쿼리 비어 ScaledObject Ready=False, HPA는 replicas 0이면 동작 안 함 → **0에서 영영 안 늘어남**. 재개는 주석 제거 + `kubectl scale --replicas=1`

## 다음 후보 (대가 비교)
| 방법 | 기대 | 대가 |
|---|---|---|
| SOCI 병렬 pull/압축 해제 | 디스크에 쓰는 양·순서 최적화 | EKS AL2023 지원·설정 방법 확인 필요 |
| 이미지 미리 담은 EBS 스냅샷 | pull 0 s | **스냅샷 복원 볼륨은 첫 읽기가 S3에서 느림**(지연 로딩) → Fast Snapshot Restore는 AZ당 시간 요금. vLLM 버전마다 재생성 |
| 여유 노드(warm pool) / 최소 2대 | 콜드 스타트 자체를 숨김 | GPU 유휴 비용 (g4dn $0.526/h) |
| 엔진 준비 93 s (컴파일 캐시, CUDA Graph) | 수십 초 | 캐시 볼륨 관리 |

## 2단계 설계 (2026-12-14 결정)
스트리머 적용 후 새 노드 콜드 스타트 6분 05초 = 노드 37 s(10%) + **이미지 pull 약 230 s(63%)** + vLLM 준비 88 s(24%, 모델 로딩 12.8 s 포함). 다음 개선 대상은 가장 큰 칸인 이미지 pull.

- 스트리머는 단계를 **없앤** 것이지 겹친 것이 아님(init 다운로드 44 s + 디스크 로딩 18.8 s → 스트리밍 로딩 12.8 s, 여전히 pull 뒤 직렬). 네이티브 사이드카로 겹쳐도 숨길 수 있는 건 최대 약 13 s라 제외
- 가설 위험: 스냅샷에서 만든 EBS는 **지연 로딩**(첫 읽기 때 S3에서 가져옴) → pull 0 s가 vLLM 시작 지연으로 옮겨 갈 수 있음
- 구조 변경: 인스턴스 스토어 RAID0는 매번 빈 디스크라 미리 채울 수 없음 → containerd 저장소를 스냅샷 기반 EBS로 되돌림(1단계 −26%와 맞바꿈)

| 방식 | 측정 | 대가 |
|---|---|---|
| 기준: RAID0 + 매번 pull | 6분 05초 (측정 완료) | – |
| EBS 스냅샷 (FSR 없음) | pull 0 s 여부, vLLM 시작 지연 | 스냅샷 저장 요금, vLLM 버전마다 재생성 |
| EBS 스냅샷 + FSR | 지연 로딩 제거 여부 | AZ당 시간 요금(실험 전 공식 가격 확인) |
| 여유 노드(warm pool) | 계산만: 콜드 스타트 0 | g4dn $0.526/h × 24 h |

예상 운영 답: 평소는 최소 1대(warm)로 SLO 유지 + 급증 시 확장 노드는 스냅샷으로 빠르게.
