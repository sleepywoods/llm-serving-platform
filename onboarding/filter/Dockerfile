# CloudGPUFit 실행시간 예측기(CPU) + 후보 선정 스크립트. 온보딩 파이프라인의 filter 단계
#   CloudGPUFit 코드는 이 저장소에 넣지 않음(별도 저장소) → build.sh가 필요한 부분만 임시 폴더에 복사해 빌드
#   VRAM 예측기(xMem)는 넣지 않음: docker로 다른 컨테이너를 호출하는 구조라 파드 안에서 못 씀 → 메모리는 candidates.py가 계산
# 버전은 예측기가 보정된 환경과 같게 고정 (transformers 4.45.1이 달라지면 예측값이 달라짐)
FROM python:3.11-slim
ENV PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 HF_HUB_DISABLE_TELEMETRY=1
RUN apt-get update && apt-get -y upgrade && apt-get install -y --no-install-recommends libgomp1 && rm -rf /var/lib/apt/lists/*
RUN pip install --index-url https://download.pytorch.org/whl/cpu torch==2.14.0 torchvision==0.29.0
RUN pip install transformers==4.45.1 lightgbm==4.7.0 pandas==3.0.6 numpy==2.4.6 requests pydantic
RUN useradd --create-home --uid 10001 app
COPY cloudgpufit/ /opt/cloudgpufit/
COPY candidates.py catalog.json vllm_archs.json /app/
USER app
WORKDIR /app
ENTRYPOINT ["python", "/app/candidates.py"]
