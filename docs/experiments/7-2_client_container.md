# 7-2 모드 B 클라이언트 컨테이너화 (2026-12-12)

- 목적: 7-5 파이프라인이 부하 테스트 클라이언트를 Job으로 그대로 실행할 수 있게 이미지로 만든다. EC2마다 git clone·venv·pip 설치를 반복하지 않고, 어디서 돌려도 버전이 같게
- 파일: `loadtest/Dockerfile.client` (모드 A 이미지 `loadtest/Dockerfile`과 분리)
- 원본: `results/local-4060/vllm/container-client/{bridge,netns}_r{1,2}/`

## 설계
| 항목 | 결정 | 이유 |
|---|---|---|
| 베이스 | `python:3.11-slim` + httpx 0.28.1만 | 클라이언트는 GPU·torch·토크나이저 불필요(프롬프트는 무작위 토큰 ID). 모드 A 이미지(torch 수 GB)와 분리 → **210 MB** |
| 층 순서 | 의존성 → 코드 2개(`vllm_client.py`, `vllm_sweep.py`) | 코드만 바뀌면 의존성 층 캐시 재사용 |
| 실행 | ENTRYPOINT `vllm_sweep.py`, 인자는 `docker run` 뒤에 | 모델·서버 주소·조건을 실행 시 지정 |
| 결과 | `/app/results`를 볼륨으로 꺼냄 (7-5에서는 S3 업로드로 교체) | 컨테이너는 지워져도 결과는 남게 |
| 사용자 | root가 아닌 `bench`(uid 10001) | 보안 기본기, 7-4 파드 보안 컨텍스트와 연결 |
| 비밀 | `.dockerignore`가 `loadtest/` 외 전부 제외 | `.env`·자격 증명이 이미지에 들어갈 여지 차단 |

## 컨테이너가 되면서 주의할 점
- **네트워크**: 기본 bridge는 NAT를 한 번 더 거친다 → 아래에서 측정
- **IMDS**: EC2에서 IMDSv2 hop limit이 1이면 bridge 컨테이너가 인스턴스 종류를 못 읽는다(결과에 `null`). `--network host`로 실행하거나 hop limit을 2로. 쿠버네티스 파드도 같은 문제
- **CPU 수**: 컨테이너 안 `os.cpu_count()`는 CPU limit이 아니라 호스트 코어 수(노트북에서 16). 7-4에서 파드에 CPU limit을 걸면 메타데이터와 "클라이언트 CPU %" 해석을 고쳐야 함

## 검증: 노트북 vLLM(sft30m)에 두 네트워크 경로로 2라운드
- bridge: 사용자 정의 네트워크로 서버 컨테이너 이름(`http://vllm:8000`)에 접속 (7-5 파드→Service와 비슷한 경로)
- netns: 서버 컨테이너의 네트워크를 공유(`--network container:vllm`, `localhost:8000`) = NAT 없는 기준. 7-2 로컬 개발의 "컨테이너 안 클라이언트"와 같은 위치
- 조건: burst B=8, closed N=1·16 (warmup 5초, 측정 30초), 오류 0

| 조건 | 지표 | bridge r1 / r2 | netns r1 / r2 |
|---|---|---|---|
| closed 1 | 처리량 tok/s | 643 / 581 | 643 / 659 |
| closed 1 | TTFT p50 ms | 11.1 / 11.4 | 11.0 / 10.9 |
| closed 16 | 처리량 tok/s | 7,061 / 7,120 | 6,615 / 7,087 |
| closed 16 | TPOT p50 / 서버 TPOT ms | 1.93 / 1.92, 1.93 / 1.90 | 2.02 / 2.04, 1.92 / 1.91 |
| burst 8 | 처리량 tok/s | 4,149 / 4,121 | 4,244 / 4,479 |

- **두 경로의 차이는 같은 경로의 라운드 간 차이(최대 약 10%) 안** → 이 규모에서 bridge NAT 비용은 측정되지 않음. 클라이언트 TPOT와 서버 `/metrics` TPOT가 모든 조건에서 일치 → 클라이언트가 늦게 읽어서 생긴 지연 없음
- 노트북은 서버와 클라이언트가 CPU를 공유하고 라운드 간 ±10~20% 흔들리므로 **작은 차이는 판별 불가**. 최종 확인은 7-3 EC2(전용 클라이언트)에서 venv vs 컨테이너(host) 같은 조건 1세트
- N=16 한 프로세스에서 클라이언트 CPU 85~88% → `PER_PROC=16`이 상한 근처. 컨테이너에서도 다중 프로세스 분할이 그대로 동작해야 함(EC2 N=64에서 확인)

## 다음
- 7-3: EC2 클라이언트에서 이 이미지로 N=128·256과 Qwen 512/256 측정 (venv 결과와 1세트 교차 확인 포함)
- 7-4/7-5: ECR에 git SHA 태그로 올리고 Job으로 실행, 결과는 S3
