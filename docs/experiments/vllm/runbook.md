# 모드 B (vLLM) EC2 측정 runbook

E2(vLLM 순위) · E3(HF 대비 배율) · E4(동시 요청 스윕)를 한 번에 측정한다. GPU 4종을 한 대씩 바꿔 가며 같은 절차를 반복한다.

## 구성
```
[클라이언트 c7i.xlarge]  --사설 IP:8000-->  [GPU g*.xlarge: vLLM 컨테이너 + server_side.py monitor]
 vllm_sweep.py (--procs 자동)                   E1 AMI ami-0bbbc42928d33e71c (드라이버 595)
            └──────────────── 같은 서브넷(AZ) ────────────────┘
```

| 항목 | 값 |
|---|---|
| 리전 / AZ | us-east-1, 두 인스턴스를 **같은 서브넷**에 |
| GPU 서버 | g4dn / g5 / g6 / g6e .xlarge, E1 AMI, 루트 볼륨 넉넉히 (vLLM 이미지 디스크 36 GB + 모델) |
| 클라이언트 | c7i.xlarge ($0.1785/h), Ubuntu 24.04, 4 vCPU |
| vLLM | `vllm/vllm-openai:v0.35.0`, fp16, max-model-len 256, prefix caching 끔, gpu-memory-utilization 기본(0.9) |
| 요청 | 무작위 토큰 128 + 출력 128 (ignore_eos), temperature 0, 스트리밍 |
| 스윕 (모델마다) | burst B=1/8/32 (워밍업 5, 반복 30) + closed N=1/4/8/16/32/64 (워밍업 10초, 측정 60초, 프로세스 = ⌈N/16⌉) |
| 통제 조건 | g6에서 sft30m, gpt2-xl을 `--attention-backend TRITON_ATTN`으로 1세트 더 |

## 예상 시간과 비용 (온디맨드, 확인 2026-12-11)
- 모델당 약 11~13분 (closed 약 8분 + burst 1~5분 + 서버 시작 1~2분) → GPU 한 종에 약 1시간 (이미지 pull 포함)
- 시간당: g4dn 0.526 / g5 1.006 / g6 0.8048 / g6e 1.861 + 클라이언트 0.1785
- 합계 예상: 약 $5~6 (g6는 TRITON 세트로 약 25분 추가)

## 보안 그룹
- `bench-client`: 인바운드 SSH(22) — 내 IP만
- `bench-gpu`: 인바운드 SSH(22) — 내 IP만, **TCP 8000 — 소스 = `bench-client` 보안 그룹** (인터넷에 열지 않음)

## 0. 시작 전 (로컬)
- G and VT 할당량 8 vCPU: GPU 1대 + 클라이언트(Standard 할당량 32)는 동시에 가능
- 코드가 GitHub에 push되어 있는지 확인

## 1. 클라이언트 인스턴스 준비 (처음 한 번)
```bash
sudo apt-get update && sudo apt-get install -y python3-venv git tmux
git clone https://github.com/sleepywoods/llm-serving-platform.git && cd llm-serving-platform
python3 -m venv .venv && .venv/bin/pip install httpx==0.28.1
chronyc tracking | grep -E "Reference|System time"   # 시계 동기화 확인 (monitor 기록과 맞추기 위해)
```

## 2. GPU 인스턴스 준비 (GPU 종류마다)
```bash
git clone https://github.com/sleepywoods/llm-serving-platform.git && cd llm-serving-platform
nvidia-smi --query-gpu=name,driver_version --format=csv
docker pull vllm/vllm-openai:v0.35.0          # 수 분
chronyc tracking | grep -E "Reference|System time"
sudo shutdown -h +150                          # 안전장치 (Shutdown behavior = Terminate)
hostname -I                                    # 사설 IP → 클라이언트의 --base에 사용
```

## 3. GPU 인스턴스: monitor (tmux 창 1, 측정 내내 켜 둠)
```bash
tmux new -s mon
python3 loadtest/server_side.py monitor --out results/raw/server_monitor.jsonl
# Ctrl+b d 로 빠져나옴
```

## 4. 모델마다 반복
**GPU 인스턴스 (tmux 창 2)**
```bash
bash loadtest/serve_vllm.sh skmbkang/tinystories-gpt2-30m-sft
# ready in XXs, attention_backend, kv_cache_tokens 확인
```
**클라이언트 (tmux)**
```bash
tmux new -s sweep
.venv/bin/python loadtest/vllm_sweep.py --model skmbkang/tinystories-gpt2-30m-sft \
    --base http://<GPU 사설 IP>:8000 --server-label g6.xlarge
```
- 모델 순서: `skmbkang/tinystories-gpt2-30m-sft` → `openai-community/gpt2-medium` → `openai-community/gpt2-xl` → `Qwen/Qwen2.5-1.5B`
- 확인: 각 조건의 errors 0, 클라이언트 CPU 경고 없음, 덩어리당 토큰
- g6 통제 조건: `TAG=triton bash loadtest/serve_vllm.sh <모델> --attention-backend TRITON_ATTN` + 클라이언트 `--server-label g6.xlarge-triton`

## 5. 회수 (로컬 PowerShell)
```powershell
scp -i <키> -r ubuntu@<클라이언트 공인 IP>:~/llm-serving-platform/results/raw results\ec2-vllm\<gpu>\client
scp -i <키> -r ubuntu@<GPU 공인 IP>:~/llm-serving-platform/results/raw results\ec2-vllm\<gpu>\server
```
서버 메타(`server_meta_<모델>.json`)와 monitor 기록은 GPU 쪽 폴더에 있다. 분석 단계에서 클라이언트 결과의 `server_label` + 모델, 그리고 `window_start_epoch`~`window_end_epoch`로 붙인다.

## 6. 정리
- GPU 인스턴스 종료(terminate) → 볼륨 삭제 확인
- 클라이언트: 그날 다음 GPU 측정이 이어지면 유지, 아니면 종료
- 콘솔에서 EC2, EBS, 탄력적 IP 잔여 확인
