# 7-4 서빙 1단계: sft30m vLLM Deployment (2026-12-13)

## 구성 (`k8s/serving/sft30m.yaml`, `k8s/test/loadtest-job.yaml`)
- Deployment 1개 + Service(ClusterIP). 이미지 `mirror/vllm-openai:v0.35.0`(ECR), 모델은 HF Hub에서 시작 시 다운로드(emptyDir)
- 7-3 값: readiness/startup/liveness `/health`, `--shutdown-timeout=25`, preStop 내장 sleep 15 s, grace 60 s
- 롤링 업데이트 `maxSurge 1, maxUnavailable 0`: 새 파드가 Ready가 된 뒤에 옛 파드를 지움 (GPU 노드 2대 순간 사용, 할당량 8 vCPU 안)
- 클라이언트: `loadtest-client:46a11e2f4acc`(git SHA 태그, ECR `loadtest-client`), CPU 노드에서 Job으로 실행 → Service DNS `sft30m.serving:8000`

## 1) 시작 시간 (apply → Ready)
| 구간 | 시간 |
|---|---|
| Pending → GPU 노드 Ready (Karpenter, g4dn.xlarge) | 53 s |
| 이미지 pull (ECR 10 GB) | 313 s (5분 13초) |
| 컨테이너 시작 → 엔진 시작 (import 등) | 약 42 s |
| 모델 다운로드 (HF Hub) | 1.1 s |
| 엔진 준비 (프로파일·KV 캐시·워밍업·CUDA Graph) | 51 s (컴파일 5.9 s) |
| **합계** | **약 8분 4초** (스모크 테스트와 같은 패턴: pull이 65%) |
- 7-3 E5 cold(432 s, Docker Hub pull 296 s)보다 김: 노드 생성 53 s가 더해졌고 pull은 줄지 않음 → E9 대상은 확실히 이미지

## 2) 클러스터 안 처리량: EC2 직접 연결(7-3 교차 확인) vs EKS Service 경유
| closed N | 7-3 EC2 (c7i → g4dn, 4회 평균) | EKS (CPU 노드 Job → Service → 파드) | 차이 |
|---|---|---|---|
| 1 | 507 tok/s (7-2) | 511 tok/s, TPOT 1.86 ms | +1% |
| 16 | 5,600 tok/s, TPOT 2.59 | 5,492 tok/s, TPOT 2.58 | −2% |
| 64 | 13,560 tok/s, TPOT 3.94, 덩어리당 1.22 | 12,639 tok/s, TPOT 4.16, 덩어리당 1.43 | **−7%** |
- N=64에서만 차이. **서버 쪽 TPOT 자체가 5.6% 늘고** 토큰 묶음이 늘어남 → 네트워크(Service·VPC CNI) 경로가 아니라 **서버 측 CPU**(API 서버 병목, 7-2) 문제로 보임
- 가설: 같은 노드(4 vCPU)에서 kubelet·aws-node·kube-proxy·device plugin·pod identity agent가 CPU를 나눠 씀. 확인은 Prometheus(노드 CPU) 설치 후. 대안: 클라이언트 procs 2(EC2는 4) 차이도 배제 필요(클라이언트 CPU 71%라 가능성 낮음)
- 결론: sft30m처럼 API 서버가 병목인 모델은 쿠버네티스 노드 에이전트의 CPU 몫이 처리량에 직접 반영됨. 큰 모델(GPU 병목)은 영향이 작을 것으로 예상 → 확인 필요

## 3) 부하 중 롤링 업데이트 (7-3 E7의 쿠버네티스판)
- closed N=16을 12분 거는 동안 `kubectl rollout restart` (04:45:52)
- 새 파드: 새 GPU 노드(04:46:38 배치) → pull → Ready 04:53:34 → 옛 파드 종료 시작 04:53:39
- **요청 31,164개, 실패 0**, 처리량 5,541 tok/s (평상시와 같음), E2E p99 481 ms(평상시 431)
- 7-3에서 ALB 등록 해제 → 35 s 대기 → stop을 손으로 해야 얻은 결과를 readiness + preStop + grace period 설정만으로 얻음
- 서버 지표 비교가 nan: 클라이언트가 Service 주소로 `/metrics`를 읽어 업데이트 중 다른 파드를 봄 → 파드별 지표는 Prometheus로

## 4) 비용 (이 단위)
| 항목 | 비용 |
|---|---|
| g4dn.xlarge 3대 합계 약 1시간 (스모크 18분, 첫 파드 37분, 롤링용 2번째 약 20분 남짓) | 약 $0.5 |
| ECR loadtest-client 약 0.07 GB | 무시 가능 |

## 다음
- E9 개선 전 기준값 확보됨(노드 53 s + pull 313 s + 엔진 93 s)
- S3 모델 저장소(파드 시작 시 받기) → 지금은 HF Hub 다운로드가 1 s라 sft30m에선 효과가 없고, gpt2-xl(7-3: 72 s)에서 의미
- Prometheus로 노드 CPU·vLLM 파드별 지표 → N=64 −7% 원인 확인
