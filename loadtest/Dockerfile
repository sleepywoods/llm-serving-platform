# 모드 A 측정 컨테이너 (HF transformers generate() 고정 배치)
#
# 층 구조:
#   ① NVIDIA 드라이버      → 호스트(EC2/Windows). 실행 시 --gpus all로 연결됨. 이미지에 넣지 않음
#   ② CUDA 런타임·cuBLAS   → torch wheel 안에 포함. 그래서 CUDA 베이스 이미지가 필요 없음
#   ③ Python·라이브러리·코드 → 이 Dockerfile이 만드는 부분
#
# 빌드 (저장소 루트에서):
#   docker build -f loadtest/Dockerfile --build-arg TRANSFORMERS_VERSION=4.45.1 -t loadtest-hf:tf4.45.1 .
FROM python:3.11-slim

ENV PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    HF_HOME=/hf-cache \
    NVIDIA_VISIBLE_DEVICES=all \
    NVIDIA_DRIVER_CAPABILITIES=compute,utility
# PYTHONUNBUFFERED: 출력을 바로 내보냄 (docker logs, sweep 진행 표시가 늦게 찍히지 않게)
# PIP_NO_CACHE_DIR: pip 다운로드 캐시를 이미지에 남기지 않음 (이미지 크기 절약)
# HF_HOME: 모델 가중치 캐시 위치. 실행 시 볼륨을 마운트해 조건마다 다시 받지 않게 함
# NVIDIA_DRIVER_CAPABILITIES: compute(CUDA) + utility(nvidia-smi, GPU 샘플러에 필요)

# --- 1층: torch (가장 크고 잘 안 바뀜 → 먼저 설치해야 캐시를 재사용) ---
ARG TORCH_VERSION=2.14.1
ARG TORCH_INDEX_URL=https://download.pytorch.org/whl/cu130
RUN pip install torch==${TORCH_VERSION} --index-url ${TORCH_INDEX_URL}

# torch 2.14는 일부 연산(예: Qwen2 RoPE의 bmm outer product)을 Triton 커널로 보낸다.
# Triton은 처음 실행할 때 작은 C 모듈을 컴파일하므로 C 컴파일러가 필요하다 (slim 이미지에는 없음).
# torch 층 뒤에 두어, 이 층을 바꿔도 torch 층 캐시는 유지되게 한다.
RUN apt-get update && apt-get install -y --no-install-recommends gcc libc6-dev \
    && rm -rf /var/lib/apt/lists/*

# --- 2층: transformers (버전을 바꿔 가며 비교할 대상) ---
# ARG를 이 위치에 선언해야 버전을 바꿔도 위의 torch 층은 캐시에서 재사용된다
ARG TRANSFORMERS_VERSION=4.45.1
RUN pip install transformers==${TRANSFORMERS_VERSION}

# --- 3층: 측정 코드 (가장 자주 바뀜 → 마지막) ---
WORKDIR /app
COPY loadtest/ loadtest/

CMD ["python", "loadtest/sweep.py", "--dry-run"]
