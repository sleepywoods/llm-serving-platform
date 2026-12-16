# 7단계 상세 계획: CloudGPUFit 검증 → LLM 서빙 플랫폼 → 모델 온보딩 자동화

## 목표
새 AI 모델을 요청하면 CloudGPUFit으로 후보 GPU를 거르고(미지원 모델은 전체 후보), 후보에서 부하 테스트를 돌려
SLO를 만족하는 가장 싼 인스턴스로 vLLM 서빙을 배포하고, 실제 사용자 트래픽에 따라 쿠버네티스(KEDA + Karpenter)로
오토스케일링하며, 전 과정을 모니터링하는 플랫폼을 AWS에 구축한다.

모든 실험은 **문제 → 측정(개선 전) → 개선 → 측정(개선 후) → 트레이드오프**로 기록한다. 이 기록이 포트폴리오와 면접 답변의 재료다.

## 기본 결정
| 항목 | 결정 | 이유 |
|---|---|---|
| 리전 | us-east-1 | 인스턴스 종류가 다양하고 대체로 저렴. 부하 테스트는 같은 리전 EC2에서 보내 네트워크 지연을 제외 |
| GPU 후보 | g4dn(T4), g5(A10G), g6(L4), g6e(L40S) | g7·g7e는 비용 대비 얻는 것이 적어 제외 → 7단계 이후 추가 |
| 서빙 엔진 | LLM은 vLLM, LLM 외(임베딩 등)는 필요 시 Triton | 지원 범위가 가장 넓은 기본값. SGLang·TensorRT-LLM 비교는 7단계 이후 |
| 라우터-엔진 통신 | OpenAI 호환 API | 엔진을 바꿔도 라우터 코드 유지 |
| 배치 단위 | GPU 1개 = 모델 1개 | 모델별 독립 스케일링·장애 격리 |
| IaC | Terraform | 작업 후 destroy로 비용 통제 + 코드로 재현 |
| 쿼터 요청 (us-east-1) | G and VT 온디맨드 16 vCPU, G and VT Spot 16 vCPU, Standard 32 vCPU(현재 값 확인 후) | 7-4에서 GPU xlarge 4대 동시 실행 |
| 예산 | 약 $150~220 (g7 제외) | 예산 알림 $50/$100/$200/$300, 작업 후 destroy 체크리스트 |

## 전체 단계
```
[7-1] CloudGPUFit 예측 (로컬, 비용 0)
[7-2] 부하 테스트 도구 + CloudGPUFit 신뢰도 검증 (GPU 4종 실측)
[7-3] 단일 서버 vLLM 서빙 (컨테이너 운영 기초)
[7-4] EKS 서빙 플랫폼: 라우터, 모델별 vLLM, KEDA+Karpenter 오토스케일링, 모니터링, 보안, CI/CD
[7-5] 모델 온보딩 자동화 파이프라인 (Argo Workflows + Karpenter 임시 노드 + GitOps 배포)
[정리] README, 아키텍처 다이어그램, 결과 그래프, ADR, 비용 보고서, 회고
```

---

## 7-1. CloudGPUFit 예측
- 대상 4모델: `skmbkang/tinystories-gpt2-30m-sft`(30M, 오버헤드 지배), `openai-community/gpt2-medium`(355M), `openai-community/gpt2-xl`(1.5B, 메모리 한계), `Qwen/Qwen2.5-1.5B`(검증된 구조 대조군)
  - 이유: 30M만으로는 GPU 성능이 결과를 좌우하는 영역을 검증할 수 없음. 같은 구조(GPT-2)로 크기만 바꾸고, 같은 크기의 검증 구조(Qwen2.5)로 "구조 미검증" 오차와 "예측기 자체" 오차를 분리
- 공통 조건: decoder_llm, fp16, generate, 입력 128 + 생성 128 (128+128-1=255 ≤ n_positions 256, CloudGPUFit 검증 범위 input_length 128~512 안)
- 배치 1 / 8 / 32, engine eager, aws_region us-east-1
- 확인: Generate 그래프 추출 성공 여부, validated / experimental_unvalidated 표시, 인스턴스별 median·P90·처리량
- 산출물: `docs/validation.md` 결과표의 "예측" 칸

## 7-2. 부하 테스트 도구 + CloudGPUFit 신뢰도 검증
- 측정 도구를 **컨테이너**로 만든다 (7-5 파이프라인이 그대로 재사용)
  - 모드 A: HF transformers `generate()` 고정 배치 (CloudGPUFit과 같은 조건)
  - 모드 B: vLLM 서버 + 동시 요청 수 1/4/16/64 스윕 (TTFT, 토큰 간 시간, 처리량, 에러율)
  - 워밍업, synchronize, 반복 측정 후 median/P90, 결과는 CSV + 메타데이터(인스턴스, 드라이버, 버전)
- vLLM은 Windows 미지원 → WSL2 또는 EC2에서 개발
- GPU 4종을 한 대씩 띄워 실행 → 결과 수집 → 즉시 종료 (Terraform 또는 스크립트로 자동화)
- 작업 방식(학습 우선): EC2 명령은 내가 직접 SSH로 접속해 실행한다. Claude Code는 로컬 세션에서 스크립트 작성, 설명, 결과 해석을 맡는다
  - 코드 전달: 로컬 → GitHub(public 저장소) → EC2에서 `git clone/pull` (토큰 불필요, Secret scanning·Push protection 켜기)
  - 모델 가중치는 HF Hub에서 직접 다운로드, 측정 결과는 `scp`로 회수(이후 S3)
  - 원리를 익힌 뒤 반복 측정(대량 스윕)은 데스크탑 앱 SSH 세션으로 자동화 → "수동으로 익히고 반복 작업은 자동화" 경험

### 포트폴리오 실험
| ID | 실험 | 측정 | 결과의 쓰임 |
|---|---|---|---|
| E1 | CloudGPUFit 예측 vs HF 실측 | 인스턴스별 오차율(MAPE), 순위 상관(Spearman) | 예측기 정확도. GPT-2(미검증 구조)로 검증 범위 확장 |
| E2 | CloudGPUFit 순위 vs vLLM 실측 순위 | 순위 일치 여부 | 7-5 필터에서 상위 몇 개를 부하 테스트할지 결정(top-k) |
| E3 | HF Eager vs vLLM | 같은 조건의 지연·처리량 배율 | 서빙 엔진 효과 정량화 (CUDA Graph, PagedAttention, 연속 배칭) |
| E4 | 동시 요청 수 스윕 | 처리량-지연 곡선, SLO를 지키는 최대 동시 요청 수(무릎 지점) | GPU별 100만 토큰당 비용, 7-4 오토스케일링 기준값 |

## 7-3. 단일 서버 vLLM 서빙
- vLLM Docker 컨테이너, 헬스체크/레디니스, ALB로 외부 공개, 같은 리전 EC2에서 부하 테스트
- `/metrics` 확인 후 오토스케일링에 쓸 지표 이름 확정 (vLLM 버전마다 다를 수 있음)
- 7-2에서 넘어온 추가 측정 (인스턴스를 띄울 때 함께):
  - closed N=128·256: 강한 GPU는 N=64에서도 SLO 안·무릎 전이라 N*(SLO 한계)가 잘림 → R*와 대수 계산 보정
  - 길이 시나리오 Qwen2.5-1.5B 입력 512 / 출력 256: 128/128 기준 조건의 결론(R*, 비용 순위)이 긴 요청에서도 유지되는지 확인

### 포트폴리오 실험
| ID | 실험 | 측정 | 개선 |
|---|---|---|---|
| E5 | 컨테이너 시작 시간 분해 | 이미지 다운로드 / 모델 다운로드 / GPU 적재 / 준비 완료 각 구간 | 이미지 경량화, 모델 사전 다운로드 vs 실행 시 다운로드 비교 |
| E6 | 레디니스 체크 유무 | 모델 로딩 중 들어온 요청의 실패율 | 준비 완료 전 트래픽 차단 |
| E7 | 정상 종료(graceful shutdown) | 배포/종료 시 진행 중 요청 실패 수 | 연결 드레이닝, 종료 대기 시간 설정 |

## 7-4. EKS 서빙 플랫폼
### 구성
- 네트워크: VPC, 퍼블릭/프라이빗 서브넷, NAT Gateway, S3 게이트웨이 엔드포인트 (NAT vs 엔드포인트 비용 비교 기록)
- EKS: CPU 노드 그룹(시스템, 라우터, 모니터링) + GPU 노드는 Karpenter NodePool (온보딩에서 결정된 인스턴스 종류)
- GPU 지원: NVIDIA 디바이스 플러그인, DCGM Exporter
- 모델 저장소: S3에 버전별 경로 (`models/<모델>/<버전>/`), 파드 시작 시 받아 로컬 디스크에 캐시
- 서빙: 모델별 vLLM Deployment + Service (sft30m, gpt2-xl)
  - 2026-12-13 변경: 두 번째 모델 gpt30m → gpt2-xl. gpt30m은 sft30m과 구조·크기가 같아 새로 배울 것이 없음. gpt2-xl은 GPU(대역폭·KV) 병목이라 CPU 병목인 sft30m의 대조군이 되고, 모델 다운로드가 커서(7-3: 72 s) S3 모델 캐시가 의미 있으며, 7-2·7-3 결론대로 모델별 인스턴스(sft30m g4dn, gpt2-xl g5)를 보여 줄 수 있음
- 라우터: FastAPI. 모델 이름 라우팅, API 키 인증, 요청량 제한(429), 요청 검증, 라우터 지표
- 진입: AWS Load Balancer Controller + ALB Ingress
- 오토스케일링: KEDA(파드, vLLM 대기 요청 수 기준) + Karpenter(노드)
- 모니터링: Prometheus + Grafana + 알림 (TTFT p50/p95, 토큰 간 시간, 초당 토큰, 대기열, KV 캐시 사용률, GPU 사용률, 파드/노드 수, 시간당 비용)
- 보안: IAM 최소 권한, 파드에서 S3 접근은 IRSA 또는 EKS Pod Identity, HF 토큰 등은 Secrets Manager, 프라이빗 서브넷, NetworkPolicy
- CI/CD: GitHub Actions + AWS OIDC(장기 액세스 키 없음), PR에서 terraform plan, 이미지 태그는 git SHA(`latest` 금지)
  - 1차 Push 방식: Actions가 이미지 빌드 → ECR(이미지 스캔) → `helm upgrade`로 배포 (Actions에 EKS 접근 권한 필요)
  - 2차 GitOps 전환: Actions는 이미지 push + Helm values의 태그 커밋까지만, Argo CD가 Git을 감시해 자동 sync(prune, selfHeal)
  - 전환 시 주의: 태그 커밋이 워크플로를 다시 실행하는 무한 루프 방지(paths 필터), 비밀 값은 Git에 넣지 않음

### 포트폴리오 실험
| ID | 실험 | 비교 대상 | 측정 |
|---|---|---|---|
| E8 | 스케일링 기준 지표 | GPU 사용률 기준 HPA vs 대기 요청 수 기준 KEDA | 급증 부하에서 SLO 위반 비율, 스케일아웃 시점, 비용 |
| E9 | 콜드 스타트 단축 | 개선 전 vs 이미지 사전 적재·경량화 / 모델 로컬 캐시 / 여유 노드(warm pool) / 최소 대수 | 노드 생성 → 준비 완료 시간, 그동안 SLO 위반 요청 수 |
| E10 (제외, 2026-12-16: Spot 할당량 0, 증설 미승인) | Spot vs 온디맨드 | 온디맨드만 vs Spot 혼합 | 비용 절감률, Spot 회수 시 복구 시간과 실패 요청 수 |
| E11 | 장애 주입 | vLLM 파드 강제 종료, GPU 노드 종료 | 복구 시간, 실패 요청 수, PodDisruptionBudget 효과 |
| E12 | 로드밸런싱 방식 | 라운드로빈 vs 최소 미처리 요청(least outstanding requests) | 생성 길이가 제각각인 요청에서 p95 지연 |
| E13 | 과부하 보호 | 요청량 제한 없음 vs 라우터 429 | 과부하 시 기존 사용자 지연, 전체 에러율 |
| E14 | 한 GPU에 모델 2개 vs 모델별 GPU | 두 배치 방식 | 비용, 서로의 지연 간섭(noisy neighbor) |
| E15 | 장애 대응 훈련 | 알림 발생 → 대시보드로 원인 파악 → 조치 | 탐지·복구 시간, 런북(runbook) 작성 |
| E16 | 비용 가시화 | 모델별 비용 배분, 유휴 비용 | 100만 토큰당 비용, 0대 축소(scale to zero) 시 비용 vs 첫 요청 지연 |
| E20 | 배포 방식 | Push 방식(Actions → helm upgrade) vs GitOps(Argo CD) | Actions가 가진 권한 범위(클러스터 권한 제거), 롤백 절차·시간(`git revert`), 수동 변경(drift) 자동 복구 |

## 7-5. 모델 온보딩 자동화 파이프라인
```
입력: HF 모델 ID + SLO(TTFT, 토큰 간 시간) + 예상 트래픽(초당 요청 수) + 예상 입력·출력 길이 (7-3: 길이·트래픽에 따라 비용 1등이 바뀜)
① 호환성 검사 (vLLM 지원 구조인가)
② CloudGPUFit 호출 → 후보 (E2에서 정한 top-k) / 미지원이면 GPU 4종 전체
③ 후보마다 Karpenter로 임시 GPU 노드 → vLLM → 7-2 측정 컨테이너 실행 → 결과 저장 → 노드 삭제
④ 결정: SLO 만족 후보 중 100만 토큰당 비용 최소 + 필요 대수 + KEDA 기준값(N*의 75%. 처음 계획은 E4의 무릎 지점이었으나 SLO로 정한 N*로 대체)
⑤ 배포 설정(Helm values) 생성 → Git PR → 사람 승인 → Argo CD가 EKS에 배포
⑥ 라우터에 모델 등록 → 호출 가능
```
- 도구: Argo Workflows(또는 GitHub Actions), Karpenter, Argo CD
- CloudGPUFit 연결: 처음엔 별도 EC2(CPU)에 현재 구조 그대로 띄우고 API 호출. VRAM 예측기가 docker 명령으로 xmem-cpu 컨테이너를 호출하므로, 쿠버네티스 내부 실행은 후순위 개선 과제

### 포트폴리오 실험
| ID | 실험 | 측정 |
|---|---|---|
| E17 | 필터 효과 | CloudGPUFit 필터 사용 vs 전체 후보 부하 테스트: 온보딩 시간, 벤치마크 비용, 최종 선택이 같은지 |
| E18 | 온보딩 리드타임 | 수동 절차 vs 자동 파이프라인: 소요 시간, 사람이 개입한 횟수 |
| E19 | 배포 안전장치 | 문제 있는 모델 버전 배포 → 카나리/롤백: 탐지·롤백 시간 |

### 시연 시나리오
| 시나리오 | 보여주는 것 |
|---|---|
| sft30m 온보딩 | 내가 만든 모델의 자동 선정·배포 |
| OPT-125m 또는 Qwen2-0.5B 온보딩 | CloudGPUFit 검증 구조 → 필터 정상 작동 |
| CloudGPUFit 미지원 모델 | 필터 생략 → 전체 부하 테스트 경로 |
| 트래픽 급증 | 요청 증가 → 대기열 → 파드 → 노드 → 지연 회복이 이어지는 Grafana 화면 녹화 |

---

## 7단계 이후 확장 계획 (2026-12-16 합의)
7단계(E17~E19, 정리)를 마친 뒤 진행. 가격은 us-east-1 온디맨드(2026-12-16 AWS Price List API).

### 1) 후보 인스턴스 늘리기
이유: 지금은 후보 4종 중 3종을 측정해 필터의 효과가 작다. 후보가 늘수록 필터가 줄여 주는 측정이 많아진다.

| 순위 | 인스턴스 | GPU | 시간당 | 추가하는 이유 / 확인할 것 |
|---|---|---|---|---|
| 1 | g7.2xlarge | RTX PRO 4500 32GB | $2.52 | CloudGPUFit이 이미 예측 지원 |
| 1 | g7e.2xlarge | RTX PRO 6000 96GB | $3.36 | 이미 예측 지원, 큰 모델용 |
| 2 | g6.2xlarge | L4 24GB, vCPU 8 | $0.98 | CPU 병목 모델(sft30m)에서 g6.xlarge와 비교 |
| 3 | p5.4xlarge | H100 80GB | $6.88 | 고성능 기준점. P 계열 할당량이 따로 필요 |
| 4 | g6f.xlarge | L4 일부(약 3GB) | $0.24 | 30M급 모델용. 나눠 쓰는 GPU에서 vLLM 동작 확인 필요 |
| 5 | inf2.xlarge | Inferentia2 32GB | $0.76 | AWS 자체 칩. 별도 SDK(Neuron)라 작업량이 큼 |
| 보류 | gr6.4xlarge | L4 24GB, vCPU 16 | $1.54 | 예측 데이터는 있으나 CloudGPUFit 팀이 2026-11에 제외. GPU는 g6과 같음 |

- 추가할 곳: `onboarding/catalog.json`, Karpenter GPU NodePool, 비용 규칙의 가격표. vCPU 할당량 증설도 필요
- CloudGPUFit 쪽: 동시성·KV 캐시를 반영한 예측으로 바꾸면 측정 대상을 top-3보다 줄일 수 있음 (원본이 아닌 복사본에서 작업)

### 2) 서빙 엔진 비교
같은 모델·인스턴스·부하로 vLLM과 비교하고, 엔진을 바꾸면 인스턴스 비용 순위도 바뀌는지 본다 (7-2에서 HF → vLLM으로 바꾸자 순위가 바뀌었음).

| 순서 | 엔진 | 역할 |
|---|---|---|
| 1 | SGLang | vLLM과 같은 역할, OpenAI 호환 API라 교체가 쉬움 |
| 2 | TensorRT-LLM | NVIDIA GPU 전용 최적화 엔진 |
| 3 | Triton Inference Server | 엔진을 담는 서버. LLM이 아닌 모델(임베딩 등)까지 서빙할 때 |

---

## 공통 산출물 (포트폴리오)
- [ ] GitHub 저장소: Terraform, Helm 차트, 라우터, 측정 도구, 파이프라인 정의
- [ ] README: 문제 정의, 아키텍처 다이어그램, 시연 영상/GIF, 핵심 결과 요약
- [ ] `docs/validation.md`: 예측 / HF 실측 / vLLM 실측 결과표, 오차·순위 분석
- [ ] 실험 보고서 E1~E20: 각각 문제 → 측정 → 개선 → 결과 → 트레이드오프
- [ ] ADR(Architecture Decision Record): vLLM 선택, Push CD → GitOps 전환, KEDA 지표, Karpenter, NAT vs VPC 엔드포인트, GPU 1개 = 모델 1개, 반자동 승인 단계
- [ ] 런북: 알림별 대응 절차
- [ ] 장애 회고(postmortem): 프로젝트 중 실제로 겪은 문제 1~2건
- [ ] 비용 보고서: 단계별 실제 지출, 100만 토큰당 비용, 절감 실험 결과

## 운영 규칙
- 작업 종료 시: `terraform destroy` → 콘솔에서 EC2, EBS, 로드밸런서, NAT, 탄력적 IP, EKS 잔여 확인
- 측정 시 같은 리전 EC2에서 요청, 측정 조건·버전을 결과 파일에 함께 기록
