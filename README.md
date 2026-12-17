# LLM 서빙 플랫폼

직접 학습한 언어 모델을 AWS에 실제 서비스처럼 배포하고 운영하는 플랫폼입니다.
새 모델의 요청 파일을 넣으면 **GPU 후보를 실제로 부하 테스트해 응답 속도 기준을 지키는 가장 싼 서버를 고르고**, 승인을 받아 쿠버네티스에 배포합니다.

개인 프로젝트이며 2026년 12월에 구축하고 측정했습니다. 비용 때문에 클러스터는 실험할 때만 켜며, 지금은 내려가 있습니다. 전체 비용은 약 $68였습니다([비용 보고서](docs/cost/README.md)).

![플랫폼 구조](docs/architecture/overview.svg)

## 핵심 결과

| 한 일 | 이전 | 이후 |
|---|---|---|
| 요청을 거절하는 잘못된 버전 배포 ([E19](docs/experiments/7-5/e19-canary.md)) | 14,138건 실패, 11분 47초 장애 | 카나리 10%: 사용자 실패 **0건** |
| 노드 2대를 동시에 교체 ([E11](docs/experiments/7-4/e11-fault-injection.md)) | 약 12분 45초 중단 | PodDisruptionBudget: 중단 **없음** |
| 처리 능력을 넘는 요청 ([E13](docs/experiments/7-4/e13-overload.md)) | 첫 토큰까지 p50 1,015 ms | 초과분 거절(429): **116 ms**, 처리량 −5% |
| 새 GPU 서버 준비 시간, gpt2-xl ([E9](docs/experiments/7-4/e9-cold-start.md)) | 367초 | 이미지 사전 적재: **208~226초** |
| 라우터의 CPU 사용량 ([라우터](docs/experiments/7-4/router.md)) | 0.90코어 | 프로파일링 후 HTTP 클라이언트 교체: **0.25코어** |

온보딩 파이프라인은 OPT-125m의 요청부터 공개까지 54분 걸렸습니다. 자동 진행이 약 24분이고, 나머지는 승인 대기와 CI 장애입니다. 사람이 한 일은 명령 2개와 승인 2번입니다. ([E18](docs/experiments/7-5/e18-lead-time.md))

대부분 조건마다 1~3회 측정한 값입니다. 측정 조건과 한계는 각 보고서에 있습니다.

![잘못된 버전을 배포했을 때 카나리 유무에 따른 사용자 실패](docs/charts/canary.png)

## 새 모델을 올리는 과정

![온보딩 흐름](docs/architecture/onboarding.svg)

요청에는 모델 이름, 응답 속도 기준(SLO), 예상 트래픽을 적습니다. 같은 파이프라인이 모델에 따라 다른 답을 냅니다.

| 모델 | 예상 트래픽 | 선택 | 이유 |
|---|---|---|---|
| Qwen2.5-0.5B | 초당 20요청 | g4dn 1대, $0.526/시간 | 측정한 후보가 모두 1대로 충분해 가장 싼 서버가 이김 |
| Qwen2.5-7B | 초당 5요청 | g6e 1대, $1.861/시간 | 시간당 가격은 가장 비싸지만, 더 싼 g5는 여러 대가 필요함 |

기준은 p95로 첫 토큰까지 500 ms 이하, 토큰 간격 50 ms 이하입니다. 입력과 출력은 각각 128토큰입니다.

같은 모델도 트래픽에 따라 답이 달라집니다. 그래서 요청에 예상 트래픽을 함께 적습니다.

![gpt2-xl의 트래픽별 서버 대수와 비용](docs/charts/cost-by-traffic.png)

후보를 거를 때 쓰는 CloudGPUFit은 AI 모델의 실행 시간을 예측해 GPU 서버를 추천하는 졸업 팀 프로젝트이고, 저는 실행 시간 예측을 맡았습니다. 그 코드는 이 저장소에 없습니다.

## 트래픽이 늘었을 때

동시 요청을 갑자기 112개로 늘린 실험입니다. 파드가 1대에서 3대로 늘면서 첫 토큰까지의 시간이 회복됐습니다.

<img src="docs/experiments/7-4/e15-surge.png" alt="급증 실험: 첫 토큰 시간, 요청 수, 파드와 노드 수, 시간당 비용" width="720">

확장 결정은 42초 만에 났지만 새 GPU 서버가 준비되는 데 몇 분이 걸려, 약 7분 동안 응답 속도 기준을 넘었습니다. 그동안 별도로 계속 보낸 일반 사용자 요청 5,700건은 실패하지 않았습니다. ([E15](docs/experiments/7-4/e15-incident-drill.md))

이 준비 시간을 줄이려고 컨테이너 이미지를 디스크 스냅샷에 미리 담았습니다. 그대로 쓰면 오히려 더 느렸고, 디스크를 빠르게 초기화하도록 설정하자 약 40% 줄었습니다. 이 설정은 실험으로만 확인했고 기본 구성에는 넣지 않았습니다. ([E9](docs/experiments/7-4/e9-cold-start.md))

![서버 준비 시간의 구간별 비교](docs/charts/cold-start.png)

## 주요 결정

| 결정 | 근거 |
|---|---|
| GPU 사용률이 아니라 **요청 수**(처리 중 + 대기)로 확장 | GPU 사용률 기준은 설정값에 따라 평소에도 2대를 쓰거나, 기준을 어겨도 늘지 않음 ([E8](docs/experiments/7-4/e8-scaling-metric.md)) |
| 예상 트래픽을 감당할 **서버 대수까지 계산해** 비용 비교 | 같은 모델도 트래픽에 따라 가장 싼 GPU가 달라짐 ([측정](docs/experiments/vllm/summary.md)) |
| CI가 클러스터에 직접 배포하지 않고 **Argo CD가 Git을 읽음** | CI에 클러스터 권한을 주거나 API를 공개할 필요가 없음 ([E20](docs/experiments/7-4/e20-deploy.md)) |
| 직접 만든 라우터가 **가장 한가한 파드**로 전달 | 길이가 섞인 요청에서 긴 요청의 p95가 차례대로 나눌 때보다 짧음: 17.0초 → 13.2초 ([E12](docs/experiments/7-4/e12-load-balancing.md)) |
| GPU 1대에 모델 1개 | 함께 쓰면 비용은 34% 줄지만 gpt2-xl의 처리량도 25% 줄어듦 ([E14](docs/experiments/7-4/e14-gpu-sharing.md)) |

검토한 방법과 감수한 점까지 정리한 전체 결정은 [결정 기록(ADR) 9건](docs/adr/README.md)에 있습니다.

## 예상이 틀렸던 것

- **예측으로 고른 상위 2개면 충분할 것이다.** 예측은 일반 PyTorch 실행을 기준으로 하는데, 서빙 엔진 vLLM에서는 병목이 CPU에서 GPU 메모리로 옮겨 갔습니다. 비용 1등이 상위 2개에 든 것은 12개 조건 중 5개뿐이어서 3개로 늘렸습니다. ([E2](docs/experiments/vllm/summary.md))
- **상위 3개면 충분할 것이다.** gpt2-xl에서 후보에 없던 g6e가 8% 더 싼 것으로 계산됐습니다. 측정 오차로 순위가 바뀔 수 있는 차이지만, 예측 순위만으로는 1등을 놓칠 수 있다는 뜻이어서 1대 가격이 현재 최저 비용보다 싼 후보는 추가로 측정하게 바꿨습니다. ([E17](docs/experiments/7-5/e17-filter.md))
- **모델을 S3에 두면 빨리 켜질 것이다.** 병목이 네트워크가 아니라 디스크 쓰기여서 빨라지지 않았습니다. 디스크를 거치지 않고 GPU로 바로 올리자 재시작이 125초에서 81초로 줄었습니다. ([S3 저장소](docs/experiments/7-4/s3-model-store.md))

전체 회고는 [프로젝트 회고](docs/retrospective.md)에, 실제로 겪은 문제는 장애 회고 2건([배포 중단](docs/postmortems/2026-12-17-release-blocked.md), [라우터 결함](docs/postmortems/2026-12-15-router-dead-node.md))에 정리했습니다.

## 저장소 구성

| 경로 | 내용 |
|---|---|
| [`router/`](router) | 요청을 모델별 서버로 보내는 API 라우터 (인증, 요청량 제한, 카나리) |
| [`onboarding/`](onboarding) | 후보 선정, 측정, 결정, 배포 제안 |
| [`loadtest/`](loadtest) | 부하 테스트 도구 |
| [`charts/`](charts), [`deploy/`](deploy) | Helm 차트와 모델별 배포 값 |
| [`infra/`](infra) | Terraform (VPC, EKS, IAM, 이미지·모델 저장소) |
| [`k8s/`](k8s) | Karpenter, KEDA, Argo CD, 모니터링 설정과 실험 스크립트 |
| [`docs/experiments/`](docs/experiments) | 실험 보고서 |
| [`docs/adr/`](docs/adr) | 주요 결정과 이유 (ADR) |
| [`docs/cost/`](docs/cost) | 비용 보고서: 실제 지출, 아낀 방법, 상시 운영 비용 |
| [`docs/postmortems/`](docs/postmortems) | 장애 회고 |
| [`docs/runbook.md`](docs/runbook.md) | 알림별 대응 절차 |

**사용 기술:** vLLM, Kubernetes(EKS), Karpenter, KEDA, Argo CD, Argo Workflows, Prometheus, Grafana, Terraform, Helm, GitHub Actions, FastAPI

**직접 학습한 모델:** [tinystories-gpt2-30m](https://huggingface.co/skmbkang/tinystories-gpt2-30m) (사전학습), [tinystories-gpt2-30m-sft](https://huggingface.co/skmbkang/tinystories-gpt2-30m-sft) (파인튜닝)

## 실행

AWS 없이 테스트만 실행하려면 (Docker, Python 필요):

```bash
bash router/run_tests.sh
python -m pip install pytest && python -m pytest onboarding
```

클러스터를 만들고 지우는 순서는 [`k8s/README.md`](k8s/README.md)에 있습니다. **AWS 요금이 발생합니다.** GPU 없이 켜 두기만 해도 시간당 약 $0.36입니다. 이미지 주소와 버킷 이름에 제 AWS 계정이 들어 있어, 다른 계정에서는 먼저 바꿔야 합니다.

## 한계

- 카나리는 오류와 느린 응답만 감지하고, 답의 품질은 판단하지 못합니다.
- 스팟 인스턴스는 AWS 할당량을 받지 못해 실험하지 못했습니다.
- HTTPS와 도메인을 설정하지 않았고, 외부 접속은 제 IP로만 제한했습니다.
- 추가 측정으로 최종 선택이 바뀌는 경우는 단위 테스트로만 확인했습니다. 당시 AWS에 g6e 재고가 없었습니다.
