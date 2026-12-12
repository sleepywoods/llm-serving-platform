# 7-3 단일 서버 vLLM 서빙: 준비와 로컬 사전 실험 (2026-12-12)

7-2가 "얼마나 빠른가"였다면 7-3은 "서비스로 안정적인가"다. 7-4에서 쿠버네티스가 대신 해 줄 일
(readiness probe, preStop·graceful shutdown, 콜드 스타트)을 서버 한 대에서 손으로 해 보며 원리를 확인한다.

## 1. 준비한 것
| 파일 | 역할 |
|---|---|
| `infra/single-server/` | Terraform: ALB + 리스너 80 + 타깃 그룹 + 보안 그룹 2개. EC2는 만들지 않음(중간 방식대로 콘솔에서 띄우고 `targets` 변수로 등록) |
| `loadtest/disruption_probe.py` | E6·E7 측정: 동시 N개 부하를 유지하며 정해진 시각에 사건 명령 실행, 요청별 결과(ok/truncated/http 코드/연결 오류)와 "사건 시점에 진행 중이던 요청"의 결과를 따로 집계 |
| `loadtest/e5_startup.py` | E5 측정: 이미지 pull / 컨테이너 부팅 / 모델 적재 / torch.compile / 엔진 준비 / API 시작 / `/health` 200을 `docker logs -t` 시각으로 분해. cold·image_only·warm 조건 |

### Terraform 설계 포인트
- **인증**: provider에 `profile = "llm-platform"`(`aws login` 임시 자격 증명) + `allowed_account_ids`. 로컬 `default` 프로필에는 예전 프로젝트의 장기 키가 있어, 프로필을 안 적으면 다른 계정에 만들어질 위험 → 계정이 다르면 Terraform이 실행을 거부
- **변수 값 분리**: 계정 ID·내 IP는 `terraform.tfvars`(git 제외), 예시만 커밋
- **ALB 보안 그룹**: 80을 허용 IP에서만(vLLM은 인증이 없음). 같은 VPC의 클라이언트 EC2도 internet-facing ALB에는 공인 IP로 들어오므로 보안 그룹 참조가 아니라 클라이언트 공인 IP/32를 추가해야 함
- **타깃 보안 그룹**: 8000~8002를 ALB 보안 그룹에서만. Terraform은 새 보안 그룹의 기본 egress(전체 허용)를 지우므로, GPU 인스턴스는 기존 `bench-gpu`(SSH, egress 허용)와 이 그룹을 함께 붙인다
- **타깃 2개 구조**: 타깃이 1개면 ALB는 모든 타깃이 unhealthy일 때 전부에게 보내는 fail-open이라 레디니스 효과가 안 보인다 → 한 GPU에 sft30m vLLM 2개(8000, 8002)를 띄워 타깃 2개로 등록
- `terraform plan` 확인: 리소스 8개(타깃 등록 시 10개) 생성, 기존 리소스 변경·삭제 없음

## 2. 로컬 사전 실험 (RTX 4060, vLLM v0.35.0, sft30m, 비용 0)
### 2-1. `/health`와 준비 상태 (원본: 스크래치, 요약만 기록)
- 컨테이너 시작 후 약 60초 동안 `/health`, `/v1/models`, completion 요청 **모두 연결 실패**, 그 뒤 **세 가지가 동시에 200**
- 즉 v0.35.0은 **엔진 준비가 끝난 뒤에야 HTTP 포트를 연다** → "포트는 열렸는데 모델은 준비 안 됨" 구간이 없다. `/health` 200 = 요청 처리 가능
- 따라서 E6의 위험은 "준비 안 된 서버가 요청을 받는 것"보다 **"아직 포트도 안 연 서버로 로드밸런서가 요청을 보내는 것"**이다. 그래서 "레디니스 없음" 조건은 프로세스 생존만 보는 항상-200 응답기(8001)로 만든다 (쿠버네티스에서 readiness 없이 liveness만 두는 것과 같은 상황)
- 참고: Windows Docker Desktop은 포트 포워더가 연결을 받은 뒤 끊어서 "거부" 대신 RemoteProtocolError가 난다. EC2 `--network host`에서는 connection refused 예상

### 2-2. 오토스케일링 지표 이름 확정 (`results/local-4060/vllm/7-3/metric_names_v0.35.0.txt`, 40개)
| 용도 | 지표 | 종류 |
|---|---|---|
| KEDA 스케일아웃 1순위 | `vllm:num_requests_waiting` | gauge |
| 처리 중 요청 수 (N과 같은 의미) | `vllm:num_requests_running` | gauge |
| KV 캐시 포화 | `vllm:kv_cache_usage_perc` | gauge |
| SLO 감시 | `vllm:time_to_first_token_seconds`, `vllm:inter_token_latency_seconds`, `vllm:request_time_per_output_token_seconds` | histogram |
| 대기 원인 | `vllm:num_requests_waiting_by_reason{reason=capacity|deferred}` | gauge |
| 과부하 거절 | `vllm:admission_rejections_total` | counter |

### 2-3. E7 사전 실험: 부하 중 `docker stop -t 30` (동시 16, 원본 `results/local-4060/vllm/7-3/e7_timeout*.json`)
`vllm serve --help`에서 **`--shutdown-timeout` (기본 0 = 진행 중 요청 즉시 중단, >0 = 기다림)** 확인

| 조건 | SIGTERM 시점 진행 중 요청 16개 | 컨테이너 종료 | 사건 뒤 새로 보낸 요청 |
|---|---|---|---|
| `--shutdown-timeout 0` (기본) | **16개 모두 실패**. 끊기지도 않고 31초 멈춰 있다가 SIGKILL 때 오류 | 30초 안에 안 끝나 **SIGKILL** | (모두 멈춘 요청에 묶여 새 요청 없음) |
| `--shutdown-timeout 25` | **16개 모두 성공** (끝까지 생성) | 4.7초 만에 정상 종료 | 195개 모두 실패: 연결 거부 112, 스트림 오류·중단 36, 끊김 47 |

- 기본값은 최악: 진행 중 요청이 실패하는 데다, 클라이언트는 30초 동안 응답 없이 기다린다
- `--shutdown-timeout`은 **이미 받은 요청**만 지켜 준다. 종료 중에도 새 요청이 들어와서 실패한다 → **로드밸런서가 먼저 새 요청을 끊어야 한다**(ALB 등록 해제 → 드레이닝 → 그다음 SIGTERM). 쿠버네티스의 preStop + terminationGracePeriod가 하는 일
- EC2에서 확인할 조합: (a) 기본값 + 바로 stop, (b) shutdown-timeout만, (c) 등록 해제 → deregistration delay 대기 → shutdown-timeout으로 stop

### 2-4. E5 사전 실험: 시작 시간 (이미지·HF 캐시 있음, 컴파일 캐시 없음)
| 구간 | 노트북 |
|---|---|
| 첫 로그 → 엔진 초기화 시작 (import·설정) | 18.5 s |
| 모델 적재 (30M) | 2.0 s |
| torch.compile | 4.0 s |
| 모델 적재 끝 → 엔진 준비 (KV 할당, CUDA Graph, 워밍업) | 20.3 s |
| 엔진 준비 → API 서버 시작 | 1.3 s |
| docker run → `/health` 200 | 약 60 s |
- 컴파일 결과를 `/root/.cache/vllm`에 저장하는데 7-2에서는 마운트하지 않아 **재시작마다 다시 컴파일**했다 → `e5_startup.py`는 이 경로를 마운트해 warm 조건에서 재사용 효과를 잰다 (E9 개선 후보)
- 이미지가 압축 해제 기준 약 36 GB → 새 노드의 cold start는 pull이 지배할 것으로 예상 (EC2에서 측정)

## 3. EC2 실행 계획 (비용이 드는 단계는 실행 전 확인)
| 순서 | 내용 | 리소스 | 예상 시간·비용 |
|---|---|---|---|
| 0 | `terraform apply` (ALB 등) | ALB $0.0225/h + LCU + 공인 IPv4 약 $0.01/h | 실험 내내 |
| 1 | g4dn.xlarge + c7i.xlarge 시작 (콘솔, 같은 AZ, GPU에 `bench-gpu` + `tf-7-3-vllm-target`) | $0.526 + $0.1785/h | 2~3 h, 약 $2 |
| 2 | E5: cold → image_only → warm (sft30m, gpt2-xl) | | 30~40분 (cold pull 포함) |
| 3 | 타깃 2개(8000, 8002) 등록, E6: 레디니스 있음/없음에서 한쪽 재시작 | `terraform apply -var targets=...` | 20분 |
| 4 | E7: 조합 (a)(b)(c) | | 20분 |
| 5 | venv vs 컨테이너 클라이언트 교차 확인 1세트 | | 10분 |
| 6 | g4dn 종료 → `terraform destroy` | | |
| 7 | g5, g6e 각각: N=128·256 (gpt2-xl, Qwen), Qwen 512/256 | $1.006, $1.861/h | 각 30~40분, 약 $2 |
