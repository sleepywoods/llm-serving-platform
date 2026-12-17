# 라우터 이미지: CPU만 쓰는 작은 프록시 (GPU·torch 없음)
FROM python:3.11-slim
# 베이스 이미지가 나온 뒤 배포된 보안 수정 반영 (ECR 스캔 HIGH 16: openssl, glibc, util-linux, perl)
RUN apt-get update && apt-get -y upgrade && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app.py .
ARG ROUTER_VERSION=dev
ENV ROUTER_VERSION=${ROUTER_VERSION} PYTHONUNBUFFERED=1
# perl 제거: 실행할 때 쓰지 않는데 수정판이 없는 CRITICAL(CVE-2026-151128·151129)이 나옴. 이 뒤로는 apt를 쓸 수 없음
RUN dpkg --purge --force-remove-essential --force-depends perl-base && ! command -v perl
USER 10001
EXPOSE 8080
# 워커 1개: 진행 중 요청 수(least outstanding)를 프로세스 메모리에 세므로, 워커가 여럿이면 서로 모름
#   → 늘릴 때는 워커가 아니라 라우터 파드를 늘림 (파드끼리도 모르는 것은 같음: 각자 자기 몫만 셈)
CMD ["uvicorn", "app:app", "--host", "0.0.0.0", "--port", "8080", "--workers", "1", "--no-access-log"]
