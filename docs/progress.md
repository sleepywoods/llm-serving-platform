# 진행 기록

## 현재 단계: 7. 서빙 플랫폼 완료 (7-1 완료, 7-2 진행 중: 모드 A 완료(E1/E2 분석) → 모드 B 로컬 검증 → 7-2 완료, 7-3 완료, 7-4 완료(E10 제외), 7-5 완료, 정리 완료)

## 확정된 결정
- 환경: RTX 4060 Laptop (8GB), Windows + VS Code
- 데이터: 영어 (사전학습은 TinyStories)
- 모델: GPT-2와 이름·구조가 같은 클래스를 직접 구현 → 학습 후 GPT2LMHeadModel로 가중치 변환 → HF 업로드
  - 구조(코드)는 연동 단계부터 HF GPT2LMHeadModel 사용, 가중치는 100% 직접 학습한 것
  - 졸업 프로젝트 예측기가 fx 추적하는 대상은 내 클래스가 아니라 HF GPT2LMHeadModel
- 목표: HF에 올린 모델을 졸업 프로젝트(GPU 인스턴스 추천 / 실행시간 예측)에서 검증용으로 사용
- 순서: 졸업 프로젝트 연동(7단계)을 LoRA·LLaDA보다 먼저 진행. LoRA·LLaDA는 이후 심화 과정
- 환경 분리: 졸업 프로젝트(예측, CPU torch)와 미니 LLM(학습·실측, CUDA torch)은 별도 venv
- 학습 정밀도: bf16 autocast (가중치는 fp32로 저장)
- 졸업 프로젝트는 fp16 추론 대상 → 4단계에서 fp16 변환 검증 필수
- 7단계에 "Docker로 감싸서 AWS에 배포 + latency/throughput 측정" 포함

## 환경 정보
- 미니 LLM: C:\dev\mini-llm\.venv
  - Python 3.11, torch 2.14.1+cu130 (CUDA 런타임 13.0)
- 졸업 프로젝트: CloudGPU\.venv (OneDrive 경로)
  - torch 2.14.0+cpu, transformers 4.45.1 (CPU판은 의도적 선택)
  - 백업: C:\dev\grad-project-venv-backup.txt
- 전역 Python에도 torch 2.14.0+cpu / transformers 4.45.1 설치되어 있음 (건드리지 않음)
- NVIDIA 드라이버 592.82 (지원 CUDA 최대 13.1 → cu132 대신 cu130 선택)
- 규칙: venv 안에서는 python / python -m pip만 사용. py -3.11은 venv 생성 시에만 (venv를 무시하고 전역 Python 실행함)

## 완료 로그
<!-- 단계마다 아래 형식으로 추가
### [단계명] - YYYY-MM-DD
- 설정: 모델 크기 / 데이터 / 주요 하이퍼파라미터
- 결과: 최종 train/val loss, 생성 샘플 예시
- 배운 점:
- 막혔던 점 / 해결:
-->
1단계 결과: GPT-2 토크나이저 사용 (vocab 50257, EOT 50256), tiktoken == HF ID 일치
배운 점: 30M 설정에서 wte가 파라미터의 64%이지만 조회 연산은 거의 0. 반면 weight tying된 lm_head는 가장 큰 행렬곱
2단계 결과: 30M 모델(6층, 6헤드, 384차원) 구현, 파라미터 30,044,544로 HF GPT2LMHeadModel과 일치, 초기 loss 10.97 (기대값 10.83)
배운 점: nn.Linear는 (출력, 입력), HF Conv1D는 (입력, 출력) → 4단계에서 c_attn, c_proj, c_fc, mlp.c_proj만 전치
막혔던 점: 노트북 셀 반복 실행으로 view 에러 → 재시작. 슬라이스한 targets에 view 사용 불가 → reshape
3단계 결과: 30M, 9,000스텝(2.95억 토큰), 약 1시간 20분 / train 1.545, val 1.547 / temp 0.8 + top-k 50에서 문법적인 이야기 생성
학습 설정: micro batch 16 × K 8, bf16, lr 6e-4 → 6e-5 (warmup 200, cosine), clip 1.0, wd 0.1 (2D만)
배운 점: bf16은 학습 전체로는 1.4배 (행렬곱만 4.5배). Windows sysmem fallback으로 VRAM 초과 시 OOM 대신 급격히 느려짐. top-k 없이 높은 temperature를 쓰면 학습 안 된 토큰이 섞여 무너짐
막혔던 점: 노트북 view 에러 → 커널 재시작. Windows os.replace PermissionError → 재시도 추가. exFAT 오류 → chkdsk
4단계 결과: skmbkang/tinystories-gpt2-30m 업로드 (MIT, 데이터 CDLA-Sharing-1.0 명시). 변환 시 c_attn·attn.c_proj·c_fc·mlp.c_proj만 전치. fp32 logits 최대 차이 2.7e-05, fp16 활성값 최대 20.2 (한계 65,504), greedy 일치
졸업 프로젝트 환경(4.45.1 + CPU torch): 로드·생성·fx(511노드)·export 실제/Fake prefill(255노드)·Fake decode(256노드) 모두 성공. KV 캐시는 tuple 형식
예측기 메모: dropout·view류는 비용 0 처리, decode의 cat 12개(KV 캐시 갱신), gelu_new는 작은 원소별 연산 여러 개로 분해, lm_head는 노드 1개지만 최대 행렬곱, prefill은 연산 한계·decode는 메모리 한계 경향
큰 모델(125M/350M) 만들 때: fp16 활성값 검증 다시 실행
5단계 결과: skmbkang/tinystories-gpt2-30m-sft 업로드. lr 1e-4 → 1e-5, warmup 100, 2,000스텝(약 26만 예시), 약 20분. SFT val loss 1.548 → 1.260
평가 (valid 100개, Words만): 단어 포함률 21.0% → 65.3%, 3개 모두 1.0% → 26.0%, EOT 종료 89% → 100%
잊어버림: 사전학습 val 데이터 loss 1.586 → 1.949 (8단계 LoRA와 비교할 기준)
배운 점: SFT = 같은 다음 토큰 학습 + (조건, 답) 데이터 + 답변만 loss(-100) + 작은 lr. 데이터 쌍의 형태가 배우는 능력을 정함. 256 넘는 예시는 자르지 말고 버림(조건이 잘리면 안 됨). 형식 패턴이 내용보다 먼저 학습됨
막혔던 점: Windows 기본 인코딩 cp949로 데이터셋 읽기 실패 → hf_hub_download 후 encoding="utf-8"로 직접 읽기
6단계 결과: valid Summary 25,026개를 MiniLM(all-MiniLM-L6-v2, mean pooling)으로 인덱싱. recall@1/5/10 = 78.3/91.2/93.8%, 우리 GPT 임베딩은 43.2/63.9/71.9% (무작위 @10 0.04%)
생성 비교: 검색 문서 내용이 이야기에 반영됨. 단, 빗나간 검색(dragon, 점수 0.65)은 원래 의도를 잃게 함 → 임계값 0.5는 느슨함, 질문도 함께 넣는 방식이 필요
배운 점: 임베딩 모델의 학습 목표(대조 학습)가 검색 성능을 결정. pooling 방식은 모델과 한 세트. 검색은 관련 문서가 없어도 항상 k개를 반환. 임베딩 모델 교체 = 전체 재인덱싱
막혔던 점: GPT2LMHeadModel로 중간 출력만 필요한데 logits(128×128×50257 ≈ 3.3GB)까지 계산해서 OOM → gpt.transformer(본체만) 사용. “Sticky error”는 커널 재시작 필요
질문 + 문서 결합 실험 (질문 10개 × seed 3): 문서만 넣으면 질문 유사도 0.578 → 0.489로 의도 상실. 질문을 키워드로 Words 칸에 넣고 문서를 Summary에 넣으면 질문 유사도 0.563, 문서 유사도 0.642, 키워드 74%로 가장 균형이 좋음. 학습한 형식에 맞춰 넣는 것이 중요
7-1 결과 (2026-12-07): CloudGPUFit 예측 12건(4모델 × 배치 1/8/32) 모두 generate_request_e2e 성공, graph_breaks 0. 결과표는 docs/validation.md, 원본은 docs/experiments/e1/pred_*.json
조건 변경: seq_len 64 → 128 (검증 범위 input_length 128~512 안에 두어 E1 오차 원인을 구조 하나로 좁힘). 대상에 gpt2-medium(355M), gpt2-xl(1.5B), 대조군 Qwen2.5-1.5B(validated) 추가 (30M만으로는 GPU 성능이 좌우하는 영역을 검증할 수 없음)
예측 요약: sft30m b1 L4 724ms가 1등, L40S 769ms보다 빠름 (스텝당 커널 0.8~1.6ms vs host 2.9~3.9ms, 오버헤드 지배). gpt2-xl b1은 L40S 2,997 < L4 3,958 < A10G 4,977 < T4 6,354ms
배운 점: CloudGPUFit은 config.json만 받아 구조로 예측 (가중치 무관). eager에서는 1.5B도 host 시간이 커널 시간과 비슷해 인스턴스 CPU가 순위에 영향 (g5 host 11.1ms vs g6 7.6ms) → 대역폭만 보고 한 내 예상(A10G > L4)이 틀림
7-2에서 확인할 것: 미검증 gpt2는 보정 배율이 b1 1.5~1.86, b32 0.94~1.43이라 배치를 늘렸는데 빨라지는 예측 3건(T4 sft30m b1 1,361 → b32 868ms 등). 검증된 Qwen2.5는 단조 증가, 보정 배율 0.95~1.19 → 보정 모델의 gpt2 외삽 오류 여부. P90은 진단값(Qwen T4 b1 P90이 median의 1.9배)이라 결론에 쓰지 않음
막혔던 점: 요청 파일과 C:\dev\CloudGPUFit 클론이 실제로 없었음 → OneDrive 원본의 orchestrator/dev/requests에 생성. gpt2는 preset이 없어 model_config_preset을 비우고 HF에서 config를 받게 함. aws_region을 생략하면 기본값이 ap-northeast-2
7-2 진행 중 (2026-12-09): loadtest/hf_generate.py(모드 A) 로컬 검증. warmup 5 / repeat 30 결정, argparse·P90(quantiles)·peak 메모리·CV 경고 추가. 상세: docs/experiments/7-2_local_4060_variance.md
배운 점: gpt2-medium b1은 GPU 클럭을 780MHz로 낮춰도 median이 같음(2,529 → 2,522ms) → eager 소형 배치는 CPU의 커널 제출 속도가 시간을 결정. 클럭-시간 상관관계는 인과가 거꾸로였음(CPU가 빠르면 GPU 사용률이 올라 클럭이 오름). 상관관계만으로 원인을 정하지 말고 한 변수를 고정해 확인
AWS: 본 계정 G&VT 온디맨드 할당량 0 → 8 요청이 처음에 거절됨 → 사용 계획(1~2시간씩 한 대만 쓰고 종료, 예산 알림 $100)을 붙여 재요청 → 8 vCPU 승인. 7-4 전에 16으로 증설 요청 필요
7-2 컨테이너화 (2026-12-09): loadtest/Dockerfile (python:3.11-slim + torch 2.14.1 cu130 + transformers ARG), 층 순서로 torch 캐시 재사용(486s → 34s). 로컬 버전 A/B는 잡음(라운드 drift 18%)에 묻혀 결론 불가. 상세: docs/experiments/7-2_container_transformers_ab.md
7-2 EC2 g4dn (2026-12-09): 12조건 측정, CV 0.1~3% (노트북 1/5 이하). 오차 sft30m b1 +83%, gpt2-xl b1 +32%, gpt2-medium −2.5~+11%, Qwen +8~24%. 상세: docs/experiments/e1/hf_g4dn.md
배운 점: 큰 오차는 Decode Ridge 보정의 학습 범위(hidden 768~2048, 12~28층) 밖 모델(sft30m 384/6층, gpt2-xl 48층)에 몰림. 배치를 늘리면 빨라지는 예측은 틀렸음(실측은 단조 증가). EC2에서는 transformers 5.18이 GPU 병목에서 1~6% 빠름이 판별됨(노트북에서는 불가)
막혔던 점: Qwen만 실패 — torch 2.14가 RoPE 연산을 Triton으로 보내는데 slim 이미지에 C 컴파일러 없음 → gcc 층 추가. 조건별 프로세스 분리 덕분에 다른 조건은 영향 없음
결정: E1은 transformers 4.45.1(예측기 보정 조건), AMI ami-0bbbc42928d33e71c를 4종 공통 사용. 보정 재학습은 E2 결과를 본 뒤 판단 (대안: 학습 범위 밖 경고)
7-2 EC2 g6 (2026-12-10): 12조건, sweep 23분, CV 0.1~0.8%. 오차 sft30m +20~48%, gpt2-medium −12~−20%, gpt2-xl +4~−28%, Qwen −2~+25%. 상세: docs/experiments/e1/hf_g6.md
배운 점: GPU마다 오차 패턴이 다름(gpt2-medium이 g4dn에서는 ±11%, g6에서는 과소 예측). Decode Ridge가 GPU별로 학습되므로 외삽 방향도 GPU마다 다름. Qwen b32 +24~25%, gpt2-xl b32 과소 예측은 두 GPU에서 공통
7-2 EC2 g5 (2026-12-10): 12조건, sweep 24분, CV 0.4~1.6%. b1은 예측대로 g6이 g5보다 빠름(CPU가 결정), b32는 예측(g5 우세)과 달리 gpt2-xl만 g5가 빠름(g5는 b32도 CPU 병목, util 48% vs g6 79%). 상세: docs/experiments/e1/hf_g5.md
7-2 EC2 g6e (2026-12-10): 12조건, sweep 20분. L40S는 gpt2-xl b32에서도 util 54% → 전 조건 CPU 병목. 상세: docs/experiments/e1/hf_g6e.md
배운 점: g6과 g6e는 CPU가 같음(EPYC 7R13) → GPU만 바뀐 자연 실험. CPU 병목 조건은 ±3% 안에서 같고, L4에서 GPU 병목이던 gpt2-xl b32만 −35%. 2.3배 비싼 GPU가 eager 소형 배치에서는 거의 쓸모없음 → 비용 결정에 직접 쓰일 근거
4종 측정 총비용 약 $4 (g4dn 약 1.2h, g6·g5·g6e 각 40~50분)
7-2 E1/E2 분석 (2026-12-10): analysis/e1_e2.py. MAPE 전체 20.8% (보정 전도 20.8%), sft30m 제외 15.4% (보정 전 26.7%), 검증 Qwen 13.3% vs 미검증 gpt2 23.3%. E2 시간·비용 순위 모두 예측 top-2 = 12/12, 비용 최저는 12조건 모두 g4dn. 상세: docs/experiments/e1/analysis.md
배운 점: 보정은 보정 전이 정확했던 모델(sft30m, Qwen)에서 오차를 키우고 과소였던 모델(gpt2-medium/xl)에서 줄임 → 특정 모델을 빼는 대신 "보정 필요 여부를 구분 못 함"으로 기술. MAPE가 커도 인스턴스 간 오차 차이 < 실제 성능 차이면 순위는 유지됨. CPU 병목 부하에서는 가장 싼 GPU(T4)가 비용 1등
결정: 7-5 필터는 CloudGPUFit top-2 (모드 B vLLM에서 재확인). 남은 위험: vLLM은 병목이 GPU로 이동 가능, 표본 범위, 범위 밖 모델 표시 없음, SLO 미반영
7-2 모드 B 로컬 개발 (2026-12-11): vLLM v0.35.0 고정(T4 지원, CUDA 13.2 = R595, E1 AMI 재사용), loadtest/vllm_client.py (burst/closed, 서버 /metrics 비교, 덩어리당 토큰, 클라이언트 CPU). 상세: docs/experiments/7-2_vllm_client_local.md
결과(노트북): sft30m b1 HF 961 → vLLM 약 210 ms(4.6배), b32는 1.8~2.2배. closed N 1 → 64에서 TTFT 20배·TPOT 2.2배(TTFT가 먼저 무너짐), N=64는 토큰 묶음 전송(덩어리당 1.88)과 클라이언트 CPU 94%
교차 검증: vllm bench serve와 같은 위치(컨테이너 안)에서 ±10% 안. Windows 클라이언트는 포트 포워딩 CPU 비용으로 서버 TPOT 자체가 1.71 → 2.29 ms (처리량 −26~33%)
배운 점: 측정 도구도 측정 대상의 일부(클라이언트 위치만 바꿔 처리량 48% 차이). 서버 /metrics와 나란히 보면 '늦게 읽음'과 '실제로 느림'을 구분. vLLM은 커널 제출 병목 대신 요청·토큰 단위 서빙 처리가 새 CPU 병목
결정: temperature 0(모드 A greedy와 맞춤), prefix caching 끔, 클라이언트는 별도 인스턴스 + 다중 프로세스 옵션 추가 후 EC2
7-2 모드 B EC2 g4dn (2026-12-11): 클라이언트 c7i.xlarge($0.1785/h, 같은 서브넷, /health 왕복 1 ms), loadtest/serve_vllm.sh + vllm_sweep.py. 4모델 × 9조건 오류 0, 약 $1.1. 상세: docs/experiments/vllm/g4dn.md
결과: E3 b1 2.3~4.4배 → b32 0.94~1.85배 (gpt2-xl b32는 vLLM이 HF보다 6% 느림). N=64 처리량 sft30m 13,558 / gpt2-medium 1,724 / gpt2-xl 524 / Qwen 1,679 tok/s. T4는 TRITON_ATTN
원인: sft30m은 API 서버 CPU 99%(덩어리당 1.20, 클라-서버 TTFT 54 ms). 큰 모델은 GPU 100%, 문맥 길이만 바꾼 진단에서 B=32 스텝의 약 70%가 어텐션(대역폭 한계의 약 7배 느림). 요청당 TPOT 증가가 토큰당 KV 크기에 비례(xl/medium 3.2배 vs KV 3.1배), Qwen GQA로 gpt2-xl 대비 처리량 3.2배
배운 점: 큰 배치 비용은 파라미터 수보다 토큰당 KV 크기가 정함. GPU util 98%는 커널 효율을 말해 주지 않음. EngineCore CPU는 항상 100%(busy loop)라 병목 지표 아님. 가중치만 고려한 내 예상(N=64 0.64배)은 틀림(0.13배)
결정: 구조 지식(KV 바이트)은 최종 결정이 아니라 CloudGPUFit 필터가 후보를 잘못 버리지 않게 하는 데 사용. CloudGPUFit 개선은 7단계 마무리 후 별도 복사본에서. 다음: g6(FLASH vs TRITON 통제 조건)
7-2 모드 B EC2 g6 (2026-12-12): 중간 방식(시작·종료는 직접, SSH 측정·회수는 Claude) 첫 적용. 기본 36 + TRITON 통제 18조건 오류 0, 약 $1.5. 상세: docs/experiments/vllm/g6.md
결과: FLASH_ATTN. E3 b32도 1.8~2.3배 유지(g4dn 0.94~1.85). N=64 처리량 sft30m 18,099 / medium 6,038 / xl 1,744 / Qwen 3,064 tok/s. 요청당 TPOT 증가 xl 0.31 ms (T4 1.59)
비용 역전: N=1은 g4dn이 쌈, N=64 큰 모델은 g6이 2.2~2.3배 쌈(sft30m은 API 서버 병목이라 계속 g4dn). CloudGPUFit 비용 top-2 {g4dn, g6} 안에서 1등 유지
가설 수정: L4에서 TRITON = FLASH(±5%) → T4 약점은 Triton 커널 자체가 아니라 T4(sm75)에서의 효율(같은 커널, 요청당 비용 5.6배, 대역폭 대비 12% vs 65%)
배운 점: 통제 조건 없이 원인을 단정했으면 잘못된 결론을 기록했을 것. 비용 1등은 동시 사용자 수(SLO)에 따라 바뀜 → 7-5 결정에 SLO·예상 동시성 입력이 필수
7-2 모드 B EC2 g5 (2026-12-12): 36조건 오류 0, 약 $1.2. FLASH_ATTN, 전력 제한 없음(클럭 1,710 고정). E3 b1 3.4~7.6배(모드 A에서 CPU 병목이던 A10G가 드러남). N=64 처리량 medium 9,399 / xl 2,744 / Qwen 5,027 tok/s. 상세: docs/experiments/vllm/g5.md
E2 중간: 큰 모델 3개는 B=32·N=64에서 g5가 비용 1등인데 CloudGPUFit 비용 top-2는 12조건 모두 {g4dn, g6} → top-2 필터가 1등을 놓침(2등 선택 시 +19~30%). 원인: 예측 대상(HF eager, CPU 병목)과 서빙 엔진(vLLM, 대역폭 병목)의 병목이 다름. top-k 재결정은 g6e 후
7-2 모드 B EC2 g6e (2026-12-12): us-east-1a 용량 부족 → 서브넷 자동 지정으로 us-east-1b, 클라이언트도 같은 서브넷에 새로. 36조건 오류 0, 약 $2.2. 가장 빠름(N=64 xl 4,801 tok/s)이지만 비용 1등 없음. 355M도 N=64에서 API 서버 CPU 98%
E2 최종 (analysis/vllm_e2.py): vLLM 기준 시간 top-2 12/12 유지, 비용 top-2 5/12(평균 손해 +9.8%, 최대 +30%), top-3 12/12. 모드 B 4종 총비용 약 $6. 상세: docs/experiments/vllm/summary.md
결정: 7-5 비용 필터 top-2 → top-3 (시간 필터는 top-2 유지). validation.md의 vLLM 실측 순위 칸 채움. 서빙 엔진 기준 항(가중치·KV ÷ 대역폭)은 CloudGPUFit 개선 과제로
배운 점: 서빙 엔진을 바꾸면 병목이 CPU → GPU 대역폭으로 옮겨 비용 순위가 바뀜(eager에선 싼 T4, vLLM에선 달러당 대역폭이 좋은 A10G). 예측 대상과 운영 조건의 병목이 같아야 필터를 믿을 수 있음
7-2 SLO 결정 (2026-12-12, analysis/vllm_slo.py): 기준 SLO 보통(p95 TTFT ≤ 500 ms, TPOT ≤ 50 ms), 비교 엄격 200/25·느슨 2000/100. 상세: docs/experiments/vllm/summary.md
결정: 인스턴스 선택은 가중치 없이 SLO로 거르고 비용 최소. 실제 기준은 예상 초당 요청 수 기준 시간당 비용(⌈λ/R*⌉ × 가격), 100만 토큰당 비용은 사용률 100% 극한. 무릎 지점은 용량이 아니라 KEDA 스케일아웃 기준(E8·E9)
결과: 보통 SLO gpt2-xl은 1 req/s g4dn → 5 req/s g6 → 20·100 req/s g5. 엄격 SLO에서는 큰 모델 100만 토큰당 1등이 g6e
배운 점: 트래픽은 동시 요청 수가 아니라 초당 요청 수로 받아야 함(리틀의 법칙, 요청당 시간이 GPU마다 다름). 측정 상한 N=64 때문에 강한 GPU의 N*가 잘림 → 7-3에서 N=128·256 추가
7-2 클라이언트 컨테이너화 (2026-12-12): loadtest/Dockerfile.client (python:3.11-slim + httpx, 210 MB, 비root). 노트북 vLLM으로 bridge vs 서버 네트워크 공유 2라운드 → 차이가 라운드 간 잡음(약 10%) 안, 클라이언트 TPOT = 서버 TPOT. 상세: docs/experiments/7-2_client_container.md
배운 점: 컨테이너화로 바뀌는 것 — 네트워크 경로(NAT), IMDSv2 hop limit(인스턴스 메타데이터), os.cpu_count는 limit이 아닌 호스트 코어 수. 노트북은 작은 차이를 판별 못 하므로 최종 교차 확인은 7-3 EC2에서
7-3 준비 (2026-12-12): 로컬 CLI는 aws login 임시 자격 증명(프로필 llm-platform, default에는 예전 프로젝트 장기 키가 있어 분리). infra/single-server(Terraform: ALB·타깃 그룹·보안 그룹, allowed_account_ids), loadtest/disruption_probe.py(E6·E7), e5_startup.py(E5). 상세: docs/experiments/7-3/plan.md
로컬 사전 실험: v0.35.0은 엔진 준비 후에야 포트를 엶(/health 200 = 처리 가능). 지표 이름 확정(vllm:num_requests_waiting 등). E7: --shutdown-timeout 기본 0이면 진행 중 16개 모두 실패 + 30초 멈춤 후 SIGKILL, 25면 16개 모두 성공·4.7초 정상 종료. 단 종료 중 새 요청은 실패 → 로드밸런서가 먼저 끊어야 함
배운 점: 타깃 1개면 ALB fail-open이라 레디니스 효과가 안 보임 → 한 GPU에 서버 2개. internet-facing ALB에는 같은 VPC 클라이언트도 공인 IP로 들어옴 → 보안 그룹 참조 대신 공인 IP/32
7-3 EC2 g4dn (2026-12-12): EC2 시작·종료를 Claude가 CLI로(확인 후, 태그 한정) 시작. E5·E6·E7·클라이언트 교차 확인, 약 $1.4. 상세: docs/experiments/7-3/g4dn.md
E5: 새 노드 432초 중 이미지 pull 296초(36 GB). 캐시가 다 있어도 72~87초(CUDA Graph 녹화 등 엔진 준비 43~53초). gpt2-xl 모델 다운로드 72초 → 캐시 7초
E6: 레디니스 없음(항상-200 헬스체크)이면 재시작 약 101초 동안 요청 50% 실패(502 2,605), 있으면 약 12초 동안 6%(255)
E7: 기본 shutdown-timeout 0 → 진행 중 요청 실패 + 30초 멈춤 + SIGKILL. timeout 25만 → 진행 중은 지키지만 종료 중 새 요청 실패. 등록 해제 → 35초 대기 → stop → 5,097개 중 실패 0
배운 점: 정상 종료는 서버 설정이 아니라 순서(로드밸런서에서 먼저 빼기 → 대기 → SIGTERM)가 핵심 = k8s preStop + grace period. 컨테이너 클라이언트는 EC2에서도 ±2% 안
막혔던 점: Git Bash가 /dev/sda1, /를 Windows 경로로 바꿈 → MSYS_NO_PATHCONV=1. ssh로 띄운 백그라운드 프로세스가 ssh를 붙잡아 사건 시점이 밀림 → 서브셸 전체의 입출력을 분리
7-3 추가 측정 g5·g6e (2026-12-13): N=128·256, Qwen 512/256, 오류 0, 약 $3. g6e는 4개 AZ 용량 부족 → AZ 미지정 재시도로 1c. 상세: docs/experiments/7-3/extra.md
결과: 보통 SLO에서 N* 상한이 풀리자 100만 토큰당 1등이 g5 → g6e (gpt2-xl 0.084 vs 0.072, Qwen 0.056 vs 0.040). 100 req/s 결정도 gpt2-xl g5×5 → g6e×2. 20 req/s 이하는 g5 1대 유지
길이 512/256: R* 57~86% 감소, g6e < g5 순위 유지·엄격 SLO에서 4배 차이(g5는 prefill로 N=8에서 TTFT 초과). 20 req/s도 g6e가 이김
배운 점: 측정 범위의 상한이 결론을 만들 수 있음("강한 GPU는 비용 1등 없음"은 N=64 상한 탓). 결정 규칙은 유지되지만 승자는 요청 길이·트래픽에 따라 바뀜 → 7-5 입력에 예상 입출력 길이 추가. N*는 최대 N이 아니라 SLO 안 R* 최대 N으로 수정(무릎 너머 처리량 감소)
7-3 정리 (2026-12-13): 총비용 약 $4.5, 리소스 전부 정리 확인. 7-4에 가져갈 값(KEDA 지표, readiness /health, shutdown-timeout·preStop·grace period) 정리. 상세: docs/experiments/7-3/summary.md
막혔던 점: 종료 직전 aws login 세션 만료(12시간) → 종료 시 Terminate 설정 덕분에 OS 종료로 정리 후 재로그인해 확인
7-4 범위 결정 (2026-12-16): G&VT Spot 할당량이 계속 0이라 E10(Spot)은 이번 프로젝트에서 제외. 나머지 실험(E8·E9·E11~E16·E20) 완료. Grafana 급증 화면 캡처, 대시보드 결함 2개 수정(TPOT 버킷, GPU 비용 쿼리)

### 0. 환경 세팅 (진행 중) - 2026-10-04 ~ 2026-10-06
- 설정: venv 격리, torch 2.14.1+cu130, numpy 설치
- 결과 (check_gpu.py, matmul 4096×4096):
  - CPU fp32 0.55 / GPU fp32 6.65 / fp16 29.96 / bf16 30.20 TFLOPS
  - VRAM total 8.59GB, free 7.44GB → 실사용 기준 ~7GB
- 배운 점:
  - nvidia-smi의 CUDA Version = 드라이버가 지원하는 최대 버전. PyTorch wheel에 CUDA 런타임 포함 → Toolkit 별도 설치 불필요
  - CUDA 연산은 비동기 → 시간 측정 시 워밍업 + torch.cuda.synchronize() 필수
  - fp16/bf16은 텐서 코어로 fp32 대비 약 4.5배
  - 4096² 정사각 행렬 = 최선의 경우. 실제 레이어는 작아서 효율 낮음 → 루프라인만으로 부족, 보정 필요
- 막혔던 점 / 해결:
  - py -3.11로 확인 시 전역 패키지가 보여 졸업 프로젝트 환경을 착각 → venv 안에서 python으로 재확인
  - torch 2.14.0 CUDA판 없음 → 2.14.1 사용 (patch 차이라 영향 없음)
  - NumPy 미설치 경고 → numpy 설치
- 남은 작업: 0-5 패키지 설치 + requirements.txt, 0-6 폴더 구조 + git

## 질문 메모
- 3단계 측정: bf16 B=16 → 56.5k tok/s, 4.58GB. fp32(TF32) 대비 1.39배 (행렬곱 벤치마크 4.5배와 차이 = 메모리 한계 연산)
Windows sysmem fallback: VRAM 초과 시 OOM 대신 성능 급락 (B=48: 17배 느려짐) → 예측기/실측 시 주의
- 4단계: 최신 transformers로 저장한 모델이 transformers 4.45.1 + CPU torch(졸업 프로젝트 환경)에서 로드·fx 추적되는지 검증
- 4단계: fp32 vs fp16 logits 비교 (NaN/inf, 최대 오차, greedy 생성 일치) — bf16 학습 모델의 fp16 오버플로 확인, 30M: 통과 (활성값 최대 20, greedy 일치)
- 7단계: 모델 시리즈 크기 결정
  - 10M/30M은 오버헤드 지배 영역, 125M/350M은 연산·메모리 한계 영역 → 둘 다 포함해야 예측기 전체 검증 가능
  - 350M은 학습 부담 시 랜덤 가중치로 시간 측정만 하는 방안 검토
  - 소형 모델은 파라미터 대부분이 임베딩 → 파라미터 수와 연산량이 비례하지 않음
- 7단계: 4060 루프라인 값은 3~5회 측정 중앙값 사용, 행렬 크기별 효율 측정
- 장기: 졸업 프로젝트 venv를 OneDrive 밖으로 옮기는 것 검토 (동기화 부하)7-4 기반 (2026-12-13): VPC + EKS 1.37 + Karpenter 1.15.4 + NVIDIA device plugin + ECR 미러(별도 스택 infra/registry). Terraform 직접 작성, 권한은 모두 Pod Identity(Karpenter, 미러 Job). 상세: docs/experiments/7-4/platform-base.md
결과: GPU 파드 Pending → g4dn.xlarge Ready 49초, 그 뒤 이미지 pull 5분 16초(86%) → E9 기준값. 빈 노드는 2분 뒤 Karpenter가 자동 삭제
NAT 측정: ECR pull 10 GB 중 NAT 0.06 GB(S3 게이트웨이 엔드포인트 가설 확인), ECR push는 NAT 10.4 GB. Docker Hub pull도 NAT를 거의 안 지남(가설: Docker Hub 층이 us-east-1 S3)
결정: G&VT 8 vCPU 동안 GPU NodePool cpu 한도 8(xlarge 2대), AMI 버전 고정, WhenEmpty 정리, IMDS hop 1, 레지스트리는 destroy 대상에서 분리
7-4 sft30m 서빙 (2026-12-13): Deployment + Service, 7-3 값(/health 프로브, shutdown-timeout 25, preStop 15, grace 60). 상세: docs/experiments/7-4/serving-sft30m.md
결과: apply → Ready 8분 4초 (노드 53 s, pull 313 s, 엔진 93 s). 클러스터 안 처리량은 EC2 직접 대비 N=1 +1%, N=16 −2%, N=64 −7%(서버 TPOT +5.6% → 노드 에이전트 CPU 경합 가설). 부하 중 롤링 업데이트 요청 31,164개 실패 0
막혔던 점: Windows Docker 자격 증명 저장소가 ECR 토큰을 거부("stub received bad data") → 임시 DOCKER_CONFIG에 auth를 직접 쓰고 push 후 삭제
7-4 모니터링 (2026-12-13): kube-prometheus-stack + vLLM PodMonitor + DCGM Exporter + vLLM 대시보드(생성기 → ConfigMap). 상세: docs/experiments/7-4/monitoring.md
확인: v0.35.0 --max-num-seqs 기본 256(70 GiB 미만 GPU) ≫ N* → waiting만으로는 KEDA가 늦음(E8 설계 입력). API 서버 안 대기 요청은 running·waiting 어디에도 안 잡힘(N=64에서 running 평균 42)
N=64 −7% 추적: 노드 에이전트 CPU 기각(<0.02 코어), Service 경유 +2.7%, /metrics 수집 기각(±1%) → 인스턴스 간 차이(±10%)가 가장 유력. 비교는 같은 노드에서 번갈아
배운 점: 스케줄링은 실제 사용량이 아니라 requests 기준(시스템 노드 실제 0.07 코어인데 1코어 Job이 Pending)
7-4 KEDA 첫 확장 (2026-12-13): KEDA 2.21.1(1.37은 호환표 밖, 동작 확인), --max-num-seqs=64(=N*), 지표 running+waiting(waiting만이면 진동), threshold 48. 상세: docs/experiments/7-4/keda-first-scaleout.md
결과: N=112에서 확장 결정 15 s, 새 파드 Ready 7분 54초. 그동안 running 64 고정 + waiting 최대 48, TTFT p95 0.70 s로 SLO 위반 약 8분. 확장 후 waiting 0, TTFT p95 0.08 s, 처리량 12.5k → 19.3k tok/s. 오류 0. 축소 4분 31초 뒤, 노드 정리 2분 35초 뒤
배운 점: 판단은 빠르고 공급(콜드 스타트)이 느림 → E9가 E8 결과를 지배. kube-proxy는 요청이 아니라 연결을 분배 → keep-alive 클라이언트는 새 파드로 약 2분간 안 감(E12, 라우터 필요)
E9 1단계 (2026-12-13): pull 318 s의 병목 = 루트 EBS 쓰기 130 MB/s (다운로드는 2.5분에 끝남, g4dn.xlarge EBS 대역폭 기본 118.75 MB/s). 인스턴스 스토어 RAID0로 pull 236 s(−26%), 새 병목은 로컬 NVMe 쓰기 162 MB/s. 상세: docs/experiments/7-4/e9-cold-start.md
막혔던 점: KEDA paused-replicas 0을 풀어도 0에서 안 늘어남(지표 없음 + HPA는 0대 대상 무시) → 수동 scale 1 필요
7-4 라우터 1차 (2026-12-13): FastAPI 프록시(모델 라우팅, API 키, 429, 검증, 지표, 헤드리스 Service DNS로 요청 단위 least outstanding). 기능 확인. 상세: docs/experiments/7-4/router.md
결과: sft30m N=64에서 라우터 1개 처리량 −27%, p99 1.56 s (CPU 0.90 코어 = 워커 1개 한계), 2개 −9%. 부하 중 새 파드: 라우터는 고르게 나누지만 합계 처리량 10.2k vs Service 16.7k. Service 직접도 새 파드가 15 s 안에 부하를 받아 KEDA 실험의 2분 지연은 재현 안 됨(삭제는 연결을 끊음)
배운 점: 파이썬 스트리밍 프록시는 초당 청크 수(≈ tok/s)에 비례해 CPU를 씀 → 작은 모델일수록 라우터가 병목. 분배 품질보다 데이터 경로 성능이 먼저. 실험 중 KEDA가 N=64(>48)에 반응해 GPU가 2대로 늘어남 → 측정 조건에 오토스케일러 상태도 기록해야 함
E9 재현: RAID0 노드에서 두 번째 노드 pull도 236 s
7-4 1차 정리 (2026-12-13): GPU NodePool 삭제 → infra/eks terraform destroy. ECR(infra/registry: mirror/vllm-openai, loadtest-client, router)만 유지. 남은 작업과 예상 시간은 Notion "7-4" 페이지와 router.md 다음 항목
막혔던 점: destroy가 서브넷 DependencyViolation으로 멈춤 → 종료된 GPU 노드의 VPC CNI ENI 2개(aws-K8S-i-..., available)와 EKS 클러스터 SG가 남아 있었음 → 수동 삭제 후 destroy 재실행으로 완료. 다음 destroy 체크리스트에 "VPC 안 available ENI 확인" 추가
7-4 라우터 v2 + E12 (2026-12-13 오후): py-spy로 라우터 CPU의 약 40%가 httpx(연결 풀 검사 18%)임을 찾고 aiohttp로 교체 → 로컬 1코어 9.0k → 23.5k(N=64)/42.8k(N=128) tok/s. 클러스터에서 라우터 경유 = Service 직접(±4%), 라우터 CPU 0.90 → 0.25 코어. 상세: docs/experiments/7-4/router.md
E12 확장 시나리오: 라우터 vs Service 직접 모두 새 파드가 약 20 s 안에 절반씩 받음 → 오전의 "2분 지연"은 재현 안 됨(두 번째). 분배를 라우터의 근거로 쓰지 않음, 원인은 연결 수 기록으로 확인할 과제
재생성: apply 16분 20초 + bootstrap.sh 4분 6초 = 약 20분 30초. 콜드 스타트 확장 → Ready 6분 8초(E9 전 7분 54초)
배운 점: uvloop(추측)은 5%, 프로파일로 찾은 httpx 교체는 62%. 한 번 본 현상(2분 지연)을 설계 근거로 삼기 전에 대조 실험으로 재현부터
7-4 ALB 진입 (2026-12-13): AWS Load Balancer Controller 3.7.1(Pod Identity, region·vpcId로 IMDS 미사용) + 라우터 Ingress(internet-facing, target-type ip, 내 IP/32, HTTP). preStop 15 s + deregistration 30 s(E7), pod readiness gate(E6). 노트북 → ALB 왕복 약 200 ms. 상세: docs/experiments/7-4/alb-ingress.md
막혔던 점: readiness gate는 파드 생성 시 TargetGroupBinding이 있어야 주입 → Ingress 뒤 라우터 재시작. destroy 전 Ingress 삭제 필수(고아 ALB·SG)
7-4 S3 모델 저장소 + gpt2-xl (2026-12-13): 버킷(infra/registry, models/<ID>/<sha>/), HF→S3 복사 Job(디스크 없이 스트리밍 + sha256 검증 + manifest), Pod Identity 쓰기/읽기 분리. gpt2-xl g5.xlarge, 라우터에 2번째 모델. 상세: docs/experiments/7-4/s3-model-store.md
결과: 같은 노드 다운로드는 HF 31 s < S3 35~38 s → "S3가 빠르다" 기각, 둘 다 로컬 디스크 쓰기(170~205 MB/s) 병목(S3 → /dev/null 590 MB/s). vLLM runai_streamer로 S3 → GPU 직접 로드하자 재시작 125 → 81 s(−35%), 콜드 스타트 7분 1초 → 6분 5초. N=64 2,732 tok/s(7-2 EC2 2,744와 같음)
배운 점: 병목이 디스크면 원본을 바꿔도 소용없고 디스크를 건너뛰어야 함. S3의 근거는 속도가 아니라 NAT 비용·HF 의존 제거·불변 리비전
막혔던 점: 라우터 /health가 "모든 모델 백엔드 있음"이라 sft30m 0대일 때 503 → 측정 클라이언트 대기. 모델별 헬스로 수정 필요. GPU 디플로이먼트 템플릿 변경이 롤링(maxSurge 1)으로 GPU 한 대를 더 띄움
E9 2단계 + 라우터 모델별 헬스 (2026-12-14): 라우터 /health?model=X(0대 모델이 전체를 503으로 만들던 문제 해결, ALB로 확인). 이미지 사전 적재 실험(g5, gpt2-xl): 기준 RAID0 367 s, 빈 EBS 496 s, 스냅샷 지연 로딩 905 s(startup probe 초과로 2회 재시작), 스냅샷 + 초기화 300 MiB/s 208/226 s(−38~43%, 노드당 $0.13), FSR 약 145 s(AZ당 $0.75/h, AZ 고정 시 g5 용량 부족 발생). 상세: docs/experiments/7-4/e9-cold-start.md
배운 점: "이미지가 이미 있음"이 빠름을 뜻하지 않음(스냅샷 블록은 첫 읽기 때 S3에서 옴). 지연 로딩은 pull보다 나쁠 수 있고, 초기화 속도 지정(저렴)이 FSR(상시 요금)의 대부분 효과를 냄. 노드 Ready도 데몬셋 이미지 지연 로딩으로 41 → 64~90 s
7-4 보안 1차 (2026-12-14): 라우터 API 키를 Secrets Manager(infra/registry) + Secrets Store CSI(ASCP 3.2.0, Pod Identity)로 → 쿠버네티스 Secret 제거, 키 200/401 확인. VPC CNI 네트워크 정책 에이전트 켜고 serving 기본 차단 + 허용 경로(ALB 퍼블릭 서브넷·loadtest·monitoring → router, router·loadtest·monitoring → vLLM), 라우터 나가는 트래픽은 DNS·vLLM만. 적용 전/후 검사로 우회 경로 4개 차단·정상 경로 유지 확인. 상세: docs/experiments/7-4/security.md
배운 점: enableNetworkPolicy 없이는 NetworkPolicy가 조용히 무효. 위반은 오류가 아니라 시간 초과로 보임 → 전/후 검사 스크립트. 지운 Secret을 optional로 읽던 부하 테스트 Job처럼 놓친 의존 경로 찾기가 핵심
7-4 알림 + 비용 패널 (2026-12-14): 기록 규칙으로 가격표(Price List API) × kube_node_labels → 노드·클러스터·모델별 시간당 비용, 100만 토큰당 비용, 빈 GPU 노드 비용. 알림 10개(SLO 2, 대기열·KV, 5xx 비율, 0대 백엔드, 수집 실패, GPU 유휴, 비용 상한, 가격 미등록) + docs/runbook.md. 상세: docs/experiments/7-4/alerts-cost.md
결과: GPU 0대 \$0.359/h(손 계산과 일치). sft30m 0대에 요청 → LLMModelNoBackend 1분, LLMRouterHighErrorRate 5분 만에 firing, Alertmanager 도착 확인(수신자 null = 전달 안 됨)
배운 점: kube-state-metrics는 노드·파드 라벨을 기본으로 안 내보냄 → 기존 "GPU 노드" 패널이 계속 비어 있었음. 알림 지연 = 수집 15 s + 평가 30 s + rate 창 + for. 기본 알림 KubeCPUOvercommit = 시스템 노드 1대 장애를 못 견딤(E11 대상)
7-4 Slack 알림 (2026-12-14): 웹훅 URL을 Secrets Manager + Pod Identity + CSI 파일(api_url_file)로 → Git·values·k8s Secret에 없음. critical·warning만 Slack(해소 포함). 0대 모델 시나리오에서 발화 1분/5분, 해소 트래픽 종료 5분 뒤, 전송 6건 실패 0. 남은 것: Watchdog 외부 heartbeat
7-4 GPU 실험 묶음 (2026-12-15): E8·E9 3단계·E11·E12·E13·E14·E16. G&VT 온디맨드 할당량 8 → 16 vCPU 확인(Spot은 0). 상세: docs/experiments/7-4/{e8-scaling-metric,e9-cold-start,e11-fault-injection,e12-load-balancing,e13-overload,e14-gpu-sharing,e16-scale-to-zero}.md
E8: running+waiting이 가장 나음(SLO 위반 4.2분 ≈ 콜드 스타트). waiting만 보면 진동(6.8분), GPU 사용률은 0.55면 평소에도 2대·0.75면 12.8분 위반에도 확장 안 함(sft30m은 CPU 병목)
E9 3단계: 여유 노드로 2번째 파드 Ready 245 → 134 s, 위반 4.2 → 2.8분. 단일 모델이면 같은 비용의 2대 상시가 나음
E11: PDB 없이 노드 2대 동시 drain하면 12분 45초 중단, 있으면 실패 0. 할당량을 다 쓰면 교체 노드가 9분 넘게 거절됨 → 복구 13분, 16 vCPU 뒤 3분 19초. 서빙은 합계 3대까지, 1대분은 교체용
라우터 결함 2개 수정(미커밋 이미지 05bf1caf58d2-fix1/-e12): 죽은 노드를 300초 기다림 → TCP keepalive 약 14초 + 스트리밍 조각 사이 30초, inflight 누수 → 어떤 경로로 끝나도 한 번만 반환. 장애 뒤 처리량 62 → 91 req/s
E12: 길이가 섞이면 최소 미처리가 라운드로빈보다 긴 요청 p95 13.2 vs 17.0 s, 짧은 요청 0.96 vs 1.21 s. 중앙값은 비슷
E13: 과부하(160 > 64)에서 상한 64로 TTFT p50 1,015 → 116 ms, 처리량 −5%. 기존 사용자도 17.7% 거절됨 → 키별 상한 필요
E14: g5 1장 공유로 비용 −34%, 둘 다 SLO 안. GPU 병목인 gpt2-xl만 처리량 −25%, 운영 기본은 모델별 GPU
E16: 0대 → 첫 응답 295/231 s. 깨울 때마다 약 $0.24 → 공백이 약 27분보다 길 때만 이득
배운 점: 실패 0이라는 결과는 장애가 의도대로 들어갔는지부터 의심(강제 삭제는 크래시가 아니었음). 측정 도중 조건이 바뀔 수 있음(할당량 증가가 해석을 흐림 → 재측정). 부하 발생기 CPU 100%인 결과는 좋아 보여도 버림(E12 첫 시도)
막혔던 점: Git Bash의 grep -P는 로캘 문제로 실패 → 대기 루프가 조건을 못 봄. GPU 공유 파드 2개를 동시에 띄우면 Karpenter는 새 노드의 GPU를 1개로 봄 → 차례로 띄움
남은 7-4: Helm 전환 → GitHub Actions+OIDC → 보안 잔여(vLLM egress, 키 해시, 키별 상한) → E20(Push → Argo CD) → E15 장애 훈련, E10은 Spot 할당량 승인 뒤
7-4 Helm 전환 + 보안 2차 + CI 코드 (2026-12-15): charts/{model,router} + deploy/*.yaml, 이전 YAML과 값 단위 비교로 의도한 차이만 확인 후 삭제. API 키 해시, 키별 동시 요청 상한, vLLM 나가는 트래픽 제한, 부하 테스트 키 분리. GitHub Actions + OIDC는 네 번째 실행에서 통과, 이미지 router:d6f597927f61·loadtest-client:4069851c7892 push. 상세: docs/experiments/7-4/{helm-charts,security,ci}.md
발견: ECR 스캔 결과는 buildx가 만든 목록(index)의 안쪽 이미지에만 붙어 태그로는 조회되지 않았음(처음엔 "스캔 안 됨"으로 잘못 해석). PDB가 실험 스크립트에만 있고 운영 YAML에는 없었음. 새 GitHub 저장소는 OIDC sub에 숫자 ID가 붙음
다음: C 단계(클러스터 재생성 → 차트·네트워크 정책 확인 → E20 → E15)
7-4 C 단계 (2026-12-16): 클러스터 재생성(apply 16분 15초 + bootstrap 9분 19초) → B 단계 변경 확인 → E20 → E15. 상세: docs/experiments/7-4/{e20-deploy,e15-incident-drill}.md
확인: 일시정지 해제 시 20초 만에 1대, 배포해도 KEDA가 늘린 대수 유지, 네트워크 정책 14개 경로 의도대로, 폐기한 키 401
E20: Push는 EKS API를 모든 IP에 열어야 했음(실험 뒤 닫고 역할 삭제). GitOps로 결정. 근거는 속도(비슷함)가 아니라 API 비공개·CI에 클러스터 권한 없음·drift 4~5초 복구. Argo CD 권한은 serving 쓰기 + Secret 제외 읽기로 축소
E15: 급증 시 SLO 위반 7분, 사용자 실패 0. 오타 배포로 요청 1,198/3,300 실패, 254초 → CI 통과 커밋만 올라가는 release 브랜치로 바꿔 같은 오타에 실패 0
배운 점: 롤백이 "성공"으로 표시돼도 되돌아가지 않을 수 있음(이전 릴리스 값 재사용). 시작값을 확인하지 않은 측정(4초 롤백)은 버림. Argo CD의 Synced/Healthy는 서비스 정상을 뜻하지 않음
라우터 이미지에 OS 보안 업데이트 추가: HIGH 16 → 5
7-5 온보딩 파이프라인 1~3 (2026-12-16): 요청 파일 → 후보(CloudGPUFit top-3) → 임시 GPU에서 동시 측정(Argo Workflows) → 결정 → PR → Argo CD 배포 → 라우터 등록 PR. 상세: docs/experiments/7-5/onboarding-pipeline.md
결과: Qwen2.5-0.5B(20 req/s)는 g4dn 1대 $0.526/h(16분, $0.69), 배포 뒤 처리량이 측정과 같음(23.48 vs 23.47 req/s). Qwen2.5-7B(5 req/s)는 g6e 1대 $1.861/h(20분, 서버 $1.11 + NAT 약 $2 추정), 배포는 안 함
배운 점: 7B는 L4가 N=1에서도 TPOT 56 ms로 탈락. (정정 2026-12-17: "가중치 ÷ 대역폭 50.8 ms만으로 뺄 수 있다"는 틀림. 입력 임베딩을 빼면 47.1 ms, 실측 효율을 반영한 90% 기준으로 52.4 ms.) 작은 모델은 가장 싼 GPU, 큰 모델은 가장 비싼 GPU가 비용 1등
남은 7-5: E17(필터 효과), E18(리드타임), E19(카나리/롤백). 7단계 이후 계획(g7·g7e 등 인스턴스, SGLang·TensorRT-LLM·Triton)은 stage7_plan.md

7-5 E17~E19 (2026-12-17): 상세: docs/experiments/7-5/{e17-filter,e18-lead-time,e19-canary}.md. 서버 $9.96 + NAT 약 $4
E17: 필터를 써도 0.5B·7B는 선택이 같고, gpt2-xl은 top-3이 최적(g6e 1대)을 빼서 +8% (단, g6 R*가 경계값 13.33 근처라 측정에 따라 바뀜) → 1대 가격이 지금까지 최저보다 싼 후보만 추가 측정하게 개선. 대역폭 TPOT 하한을 필터에 추가(7B에서 g6 제외, 실측도 탈락)
E18: 요청 → 공개 54분 = 자동 약 24분 + 사람 대기 15분 + CI 장애 15분. 사람은 명령 2개, 승인 2번
E19: 라우터 카나리(비율 분배, 실패하면 기존 버전으로 다시 보냄, 자동 차단). 같은 잘못된 배포에서 실패 14,138건·11분 47초 → 0건
배운 점: 검증 지표(토큰당 비용)와 결정 지표(대수를 올림한 시간당 비용)가 다르면 필터가 맞다는 결론도 틀릴 수 있음. 되돌리기가 빨라도 GPU 파드는 약 10분 뒤에 돌아옴 → 배포 전에 일부만 시험하는 것이 빠른 롤백보다 중요. Merge는 배포가 아님(CI가 막으면 release가 멈춤)
막혔던 점: 어제의 "가중치 ÷ 대역폭만으로 g6을 뺄 수 있었다"는 틀림(입력 임베딩을 빼면 47 ms) → 실측 효율을 반영해 90%. 원인 모를 1건 실패는 측정 도구 버그(유니코드 줄바꿈). 새 CVE로 CI가 막힘 → 쓰지 않는 perl 제거
남은 것: main CI 실패 알림, g6e 추가 측정의 실제 확인(재고 없음), 품질 감지는 카나리 범위 밖

7단계 정리 (2026-12-17): README·구조도, 결과 그래프, ADR 9건(docs/adr), 비용 보고서(docs/cost), 회고(docs/retrospective.md)와 장애 회고 2건(docs/postmortems) 완료 → 7단계 끝. main CI 실패 Slack 알림 추가·실제 전송 확인
비용: 12/7~16 청구액 $53.36 + 12/17 추정 약 $14.6 = 약 $68 (예산 $150~220). GPU 51%, 클러스터 기본 20%, 데이터 전송 16%
배운 점: GPU 요금만 계산하면 절반만 본 것. 같은 리전 안의 전송 요금($4.26)은 실험 중에 계산하지 않았고 청구서에서 처음 봄. 12/17 청구액이 확정되면 추정값과 비교할 것
