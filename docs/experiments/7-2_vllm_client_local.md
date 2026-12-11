# 7-2 모드 B: vLLM 측정 클라이언트 로컬 개발 (RTX 4060 Laptop)

- 날짜: 2026-12-11
- 목적: EC2 측정 전에 vLLM 서버의 응답 형식을 확인하고, 측정 클라이언트(`loadtest/vllm_client.py`)를 만들어 검증한다
- 환경: Windows 11 + Docker Desktop(WSL2), 드라이버 610.91, `vllm/vllm-openai:v0.35.0`, sft30m, `--dtype float16 --max-model-len 256 --gpu-memory-utilization 0.5 --no-enable-prefix-caching`
- 원본: `results/local-4060/vllm/` (Windows 클라이언트), `results/local-4060/vllm/incontainer/` (컨테이너 안 클라이언트)
- **노트북 수치는 경향 확인용이다.** 같은 조건 반복에서도 처리량이 ±20% 흔들렸고, 클라이언트와 서버가 CPU를 공유한다

## 1. 버전 결정 (공식 문서, 2026-12-11 확인)
| 항목 | 내용 | 결정 |
|---|---|---|
| vLLM | 최신 v0.35.0 (12-08). 기본 빌드 CUDA 13.2, 최소 compute capability 7.5 (T4 포함) | **v0.35.0 고정** (7-3 이후 서빙도 같은 버전) |
| 드라이버 | CUDA 13.2 = R595 이상. E1 AMI 드라이버 595.112.13 | E1 AMI 재사용 가능 |
| 어텐션 | FLASH_ATTN은 sm80 이상 → T4(sm75)는 TRITON_ATTN 예상 | 기본값으로 측정 + 백엔드 기록, g6에서 TRITON_ATTN 강제 1세트로 커널 효과 분리 |
| Qwen2 | v0.35.0에서 Transformers modeling backend로 이전 | 같은 모델 내 GPU 비교(E2)에는 영향 없음, E3 해석 시 기록 |

## 2. 응답 형식 (curl로 확인)
- `/v1/completions` + `stream: true` → SSE. `data:` 한 줄에 보통 토큰 1개, 마지막 토큰에 `finish_reason: "length"`
- `stream_options.include_usage` → `choices: []`인 **별도 마지막 덩어리**에 usage(토큰 개수 집계). ITL 계산에서 제외해야 함
- `prompt`에 토큰 ID 목록을 그대로 줄 수 있음 → 입력 128토큰을 정확히 맞춤
- vLLM 기본 샘플링은 temperature 1.0 → 모드 A(greedy)와 맞추려면 **`temperature: 0`** 필요 (이 확인이 없었으면 놓쳤을 차이)

## 3. 서버 로그에서 확인한 것
- KV 캐시: 3.56 GiB = 415,040 토큰 = 6,485 블록 × 64토큰. 검산: 2 × 6층 × 384 × 2 B = 9,216 B/토큰 → 일치. 동시 상한 1,621배(256토큰 기준)
- CUDA Graph: `FULL_AND_PIECEWISE`. decode는 요청 수 1, 2, 4, 8, 16, 24, 32, …, 256 크기로 미리 녹화
- vLLM은 CUDA Graph 외에 **torch.compile(inductor) fusion**도 함 → E3 배율에 두 효과가 섞임 (`--enforce-eager` 조건으로 분리 가능)
- 시작 시간 약 48초: 모델 로드 2.1초, torch.compile 3.3초, 그래프 녹화 1초, 엔진 초기화 전체 20.9초 (E5 사전 데이터)

## 4. 클라이언트 설계
| 항목 | 결정 | 이유 |
|---|---|---|
| 프롬프트 | 요청마다 다른 무작위 토큰 ID 128개 | prefix 재사용 차단 |
| 요청 | `temperature 0`, `ignore_eos`, `max_tokens 128`, `return_token_ids`, `include_usage` | 모드 A와 같은 일 + 덩어리별 토큰 수 정확히 |
| 시각 | `json.loads` **전에** `perf_counter` | 파싱 시간이 측정값에 섞이지 않게 |
| burst 모드 | B개 동시 전송 → makespan, 워밍업 5 / 반복 30 | 모드 A 고정 배치와 비교 (E2, E3) |
| closed 모드 | 동시 N개 유지, 워밍업 10초 / 측정 60초 / drain 동안 부하 유지 | E4. 지연은 구간 안에서 시작한 요청, 처리량은 구간 안에 도착한 토큰 |
| 자기 진단 | 서버 `/metrics` 구간 평균(TTFT, queue, prefill, render, TPOT), 덩어리당 토큰 수, 클라이언트 CPU | 측정 도구가 측정값을 오염시키는지 확인 |
| 메타데이터 | 서버 `/version`, `/v1/models` + `--server-meta` JSON(GPU 쪽 정보) | 클라이언트는 GPU 없는 별도 인스턴스에서 돌 예정 |

## 5. 결과 (노트북, 참고용)
### 첫 요청이 느림
요청 [0] TTFT 272 ms → 이후 19~23 ms. 워밍업 필요. 같은 요청에서 덩어리 127개 / 토큰 128개 (묶여 온 덩어리를 `return_token_ids`로 정확히 셈)

### burst (모드 A HF eager 노트북과 비교)
| B | vLLM makespan | HF eager | 배율 | client TTFT 평균 | server TTFT 평균 |
|---|---|---|---|---|---|
| 1 | 207~232 ms | 961 ms | 약 4.6× | 18.3 ms | 9.9 ms |
| 32 | 458~558 ms | 1,001 ms | 약 1.8~2.2× | 114.0 ms | 31.1 ms |

- HF는 b1 ≈ b32 (CPU가 커널 제출: 층 수에 비례, 배치와 무관). vLLM은 b32가 2.2~2.7배 (CPU가 요청·토큰 단위 서빙 처리: 요청 수 × 토큰 수에 비례)
- B=32 TTFT 증가분의 대부분(83 ms)이 엔진 TTFT 바깥 → 서빙 계층(HTTP, 스트림) + 노트북 CPU 경합

### closed (Windows 클라이언트)
| N | 처리량 | TTFT p50 | TPOT p50 | 덩어리당 토큰 | 클라이언트 CPU |
|---|---|---|---|---|---|
| 1 | 650 tok/s | 12 ms | 1.38 ms | – | – |
| 16 | 5,433~5,769 tok/s | 57~64 ms | 2.27~2.34 ms | 1.03 | 68% |
| 64 | 11,483~11,953 tok/s | 247~262 ms | 3.10~3.25 ms | **1.88** | **94%** |

- Little's law(N = req/s × E2E)로 검산: N=16 → 15.5, N=64 → 59.6 (평균 E2E가 p50보다 커서 약간 작게 나옴) → 측정 일관
- N을 키우면 TTFT가 먼저 무너짐 (1 → 64에서 TTFT 20배, TPOT 2.2배)
- N=64에서 **서버가 토큰을 묶어 보냄** (덩어리당 1.88) → ITL p50(5.4 ms) > TPOT p50(3.2 ms)의 원인. ITL SLO는 덩어리 단위인지 토큰 단위인지 먼저 정해야 함
- N=64는 클라이언트 CPU 94% → 노트북 N=64 수치는 서버 성능으로 쓰지 않음

## 6. 교차 검증: `vllm bench serve` (N=16, 1,000요청)
| 지표 | bench (컨테이너 안) | 우리 도구 (Windows) | 우리 도구 (컨테이너 안) |
|---|---|---|---|
| 처리량 | 7,308 tok/s | 5,433 (−26%) | **8,066 (+10%)** |
| TTFT p50 | 32.7 ms | 63.7 | **34.2 (+5%)** |
| TPOT p50 | 1.87 ms | 2.34 | **1.70 (−9%)** |
| ITL p50 | 1.63 ms | 2.14 | **1.62 (−1%)** |
| E2E p50 | 269 ms | 357 | **248 (−8%)** |
| server TPOT 평균 | – | 2.29 ms | 1.71 ms |

- 같은 위치(컨테이너 안)에서는 ±10% 안 (처리량만 +10.4%로 경계). 우리 도구가 약간 좋게 나오는 방향은 정의 차이와 맞음: bench는 워밍업 0 + 시작 burst와 끝의 부하 감소 구간을 포함, 우리는 정상 상태 구간만 집계. 나머지는 노트북 변동 범위 → **계산 방식 검증 통과로 판단**
- Windows 클라이언트는 서버 TPOT 자체가 1.71 → 2.29 ms로 느려짐 → 측정 오차가 아니라 **Windows ↔ WSL2 포트 포워딩 경로의 CPU 비용이 엔진을 실제로 느리게 함** (sft30m decode는 CPU에 민감)
- 컨테이너 안에서도 client TTFT(33.9) − server TTFT(18.4) = 15 ms가 엔진 TTFT 바깥에 남음 → EC2에서 분해 대상

## 7. 배운 점
- 측정 도구도 측정 대상의 일부다. 같은 서버, 같은 도구라도 클라이언트 위치만 바꾸면 처리량이 48% 달라졌다
- 서버 `/metrics`와 나란히 비교하면 "클라이언트가 늦게 읽은 것"과 "서버가 실제로 느린 것"을 구분할 수 있다 (이번에는 서버 TPOT이 실제로 느려진 것을 잡음)
- vLLM은 커널 제출 병목을 없앤 대신, 요청·토큰 단위 서빙 처리가 새 CPU 병목으로 드러난다 (HF와 배치에 대한 반응이 반대)

## 8. 결정과 남은 일
- 클라이언트는 별도 인스턴스(B안). 이벤트 루프 1개는 N=16에서 이미 68~75% → **EC2 전에 작업자를 여러 프로세스로 나누는 옵션 추가**
- GPU 서버 쪽 메타데이터·GPU 사용률 수집 스크립트 (`--server-meta`, nvidia-smi 샘플링)
- EC2 스윕: burst B=1/8/32 + closed N=1/4/8/16/32/64 (무릎 지점 위해 8, 32 추가), g6에서 TRITON_ATTN 1세트
