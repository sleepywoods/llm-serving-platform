"""LLM 라우터: 사용자 앞의 단일 입구. OpenAI 호환 API를 그대로 받아 모델별 vLLM 파드로 넘긴다.

왜 필요한가 (7-4 측정에서 나온 이유 포함)
  1. 모델 이름 라우팅: 사용자는 주소 하나만 알고 "model" 필드로 모델을 고름
  2. 요청 단위 분배: kube-proxy(Service)는 "연결" 단위로 나눔 → keep-alive 연결이 옛 파드에 묶여
     확장 후 새 파드가 약 2분간 부하를 못 받았음(keda-first-scaleout.md). 라우터는 파드 목록을 직접 보고
     요청마다 "진행 중 요청이 가장 적은 파드"(least outstanding requests)를 고름
  3. 인증(API 키), 요청량 제한(429), 요청 검증, 라우터 지표

파드 목록은 헤드리스 Service의 DNS로 얻는다: Ready인 파드의 IP만 A 레코드로 나옴(readiness가 그대로 반영).
쿠버네티스 API 권한(RBAC)이 필요 없다는 장점. 대신 DNS TTL(CoreDNS 기본 5 s)만큼 늦게 반영됨.
"""
from __future__ import annotations

import asyncio
import contextlib
import hashlib
import hmac
import json
import os
import random
import socket
import time
from dataclasses import dataclass, field

import aiohttp
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse
from prometheus_client import CONTENT_TYPE_LATEST, Counter, Gauge, Histogram, generate_latest

VERSION = os.environ.get("ROUTER_VERSION", "dev")

# ---- 설정 (환경 변수) ----
# MODELS: JSON {"모델 이름": "헤드리스 서비스 주소:포트"}
MODELS: dict[str, str] = json.loads(os.environ.get("ROUTER_MODELS", "{}"))
API_KEYS_FILE = os.environ.get("ROUTER_API_KEYS_FILE", "/etc/router/api-keys")  # Secret 마운트, 한 줄에 키 하나
AUTH_DISABLED = os.environ.get("ROUTER_AUTH_DISABLED", "") == "1"                  # 로컬 테스트용
RESOLVE_INTERVAL_S = float(os.environ.get("ROUTER_RESOLVE_INTERVAL_S", "5"))
MAX_TOKENS_LIMIT = int(os.environ.get("ROUTER_MAX_TOKENS", "512"))
# API 키당 초당 요청 수 (토큰 버킷). 라우터 파드마다 따로 세므로 실제 한도 = 값 × 라우터 수
RATE_PER_KEY = float(os.environ.get("ROUTER_RATE_PER_KEY", "1000"))
BURST_PER_KEY = float(os.environ.get("ROUTER_BURST_PER_KEY", "2000"))
# 과부하 보호: 백엔드 파드 1개당 라우터가 동시에 보낼 최대 요청 수. 0 = 끔 (E13에서 켜고 비교)
MAX_INFLIGHT_PER_BACKEND = int(os.environ.get("ROUTER_MAX_INFLIGHT_PER_BACKEND", "0"))

# ---- 지표 ----
REQS = Counter("router_requests_total", "요청 수", ["model", "code"])
DUR = Histogram("router_request_duration_seconds", "요청 전체 시간(스트림 끝까지)", ["model"],
                buckets=(0.05, 0.1, 0.25, 0.5, 1, 2, 5, 10, 30, 60))
TTFB = Histogram("router_time_to_first_byte_seconds", "첫 바이트까지(≈ TTFT + 라우터 지연)", ["model"],
                 buckets=(0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2, 5))
INFLIGHT = Gauge("router_inflight_requests", "백엔드별 진행 중 요청", ["model", "backend"])
BACKENDS = Gauge("router_backends", "모델별 Ready 백엔드 수", ["model"])
REJECTED = Counter("router_rejected_total", "거절한 요청", ["model", "reason"])
UPSTREAM_ERR = Counter("router_upstream_errors_total", "백엔드 연결 실패", ["model"])


@dataclass
class Pool:
    """모델 하나의 백엔드 파드 목록과 각 파드의 진행 중 요청 수."""
    host: str
    port: int
    backends: list[str] = field(default_factory=list)
    inflight: dict[str, int] = field(default_factory=dict)

    def pick(self, exclude: set[str] = frozenset()) -> str | None:
        """least outstanding requests: 진행 중 요청이 가장 적은 파드. 같으면 무작위(한쪽 쏠림 방지)."""
        cands = [b for b in self.backends if b not in exclude]
        if not cands:
            return None
        low = min(self.inflight.get(b, 0) for b in cands)
        return random.choice([b for b in cands if self.inflight.get(b, 0) == low])

    def capacity_full(self) -> bool:
        if MAX_INFLIGHT_PER_BACKEND <= 0:
            return False
        return sum(self.inflight.get(b, 0) for b in self.backends) >= MAX_INFLIGHT_PER_BACKEND * len(self.backends)


class TokenBucket:
    def __init__(self, rate: float, burst: float):
        self.rate, self.burst = rate, burst
        self.tokens, self.t = burst, time.monotonic()

    def take(self) -> bool:
        now = time.monotonic()
        self.tokens = min(self.burst, self.tokens + (now - self.t) * self.rate)
        self.t = now
        if self.tokens >= 1:
            self.tokens -= 1
            return True
        return False


POOLS: dict[str, Pool] = {}
for name, addr in MODELS.items():
    h, p = addr.rsplit(":", 1)
    POOLS[name] = Pool(h, int(p))
BUCKETS: dict[str, TokenBucket] = {}
KEYS: dict[str, str] = {}  # 키 → 지표용 식별자(해시 앞 8자, 키 자체는 지표·로그에 남기지 않음)


def load_keys() -> None:
    KEYS.clear()
    try:
        with open(API_KEYS_FILE, encoding="utf-8") as f:
            for line in f:
                k = line.strip()
                if k and not k.startswith("#"):
                    KEYS[k] = hashlib.sha256(k.encode()).hexdigest()[:8]
    except FileNotFoundError:
        pass


def check_key(auth: str | None) -> str | None:
    """Authorization: Bearer <키> → 키 식별자. 틀리면 None. 비교는 상수 시간(타이밍 공격 방지)."""
    if AUTH_DISABLED:
        return "noauth"
    if not auth or not auth.startswith("Bearer "):
        return None
    given = auth[7:].strip()
    for k, kid in KEYS.items():
        if hmac.compare_digest(given, k):
            return kid
    return None


async def resolve_loop() -> None:
    """헤드리스 Service DNS를 주기적으로 다시 풀어 Ready 파드 목록을 갱신."""
    loop = asyncio.get_running_loop()
    while True:
        for name, pool in POOLS.items():
            try:
                infos = await loop.getaddrinfo(pool.host, pool.port, type=socket.SOCK_STREAM)
                ips = sorted({i[4][0] for i in infos})
            except socket.gaierror:
                ips = []   # 파드 0개면 NXDOMAIN
            pool.backends = [f"{ip}:{pool.port}" for ip in ips]
            BACKENDS.labels(name).set(len(ips))
        await asyncio.sleep(RESOLVE_INTERVAL_S)


# 백엔드로 가는 연결 풀. 연결은 재사용하되 "어느 파드로 보낼지"는 요청마다 라우터가 정함
# aiohttp: C로 된 HTTP 파서 + 호스트별 연결 풀. httpx(httpcore)는 요청마다 풀 전체를 훑어 CPU의 약 18%를 씀(py-spy, router/bench)
CLIENT: aiohttp.ClientSession | None = None


@contextlib.asynccontextmanager
async def lifespan(_app):
    global CLIENT
    load_keys()
    CLIENT = aiohttp.ClientSession(   # 이벤트 루프 안에서 만들어야 함
        connector=aiohttp.TCPConnector(limit=1024, limit_per_host=0, keepalive_timeout=30),
        timeout=aiohttp.ClientTimeout(total=300, sock_connect=3),
        auto_decompress=False)
    task = asyncio.create_task(resolve_loop())
    yield
    task.cancel()
    await CLIENT.close()


app = FastAPI(title="llm-router", version=VERSION, lifespan=lifespan)


@app.get("/healthz")
async def healthz():
    return {"ok": True}


@app.get("/health")      # 측정 클라이언트(vllm_client.py)가 시작 전에 확인하는 주소
async def health(model: str | None = None):
    """모델별 준비 상태.
    - ?model=X: 그 모델에 Ready 파드가 1개 이상이면 200 (클라이언트는 자기가 쓸 모델만 기다림)
    - 인자 없음: 어느 모델이든 하나라도 처리 가능하면 200
    이전에는 "모든 모델"이 준비돼야 200이라, 0대로 줄인 모델(scale to zero) 하나 때문에 라우터 전체가 503이었음.
    파드 수 대신 준비 여부만 돌려줌 (인증 없는 주소라 내부 규모를 드러내지 않음)."""
    status = {m: bool(p.backends) for m, p in POOLS.items()}
    if model is not None:
        if model not in status:
            return JSONResponse({"ok": False, "error": f"unknown model: {model}"}, status_code=404)
        ready = status[model]
    else:
        ready = any(status.values())
    return JSONResponse({"ok": ready, "models": status}, status_code=200 if ready else 503)


@app.get("/version")
async def version():
    return {"version": f"router-{VERSION}"}


@app.get("/metrics")
async def metrics():
    return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)


@app.get("/v1/models")
async def list_models(request: Request):
    if check_key(request.headers.get("authorization")) is None:
        return JSONResponse({"error": "invalid api key"}, status_code=401)
    return {"object": "list", "data": [{"id": m, "object": "model"} for m in POOLS]}


def _reject(model: str, reason: str, code: int, msg: str, headers: dict | None = None) -> JSONResponse:
    REJECTED.labels(model, reason).inc()
    REQS.labels(model, str(code)).inc()
    return JSONResponse({"error": msg}, status_code=code, headers=headers)


@app.post("/v1/completions")
@app.post("/v1/chat/completions")
async def proxy(request: Request):
    kid = check_key(request.headers.get("authorization"))
    if kid is None:
        return _reject("-", "auth", 401, "invalid api key")

    try:
        body = await request.json()
    except json.JSONDecodeError:
        return _reject("-", "bad_json", 400, "body must be JSON")
    model = body.get("model")
    pool = POOLS.get(model)
    if pool is None:
        return _reject("-", "unknown_model", 404, f"unknown model: {model}")
    mt = body.get("max_tokens", 16)
    if not isinstance(mt, int) or not 1 <= mt <= MAX_TOKENS_LIMIT:
        return _reject(model, "max_tokens", 422, f"max_tokens must be 1..{MAX_TOKENS_LIMIT}")

    bucket = BUCKETS.setdefault(kid, TokenBucket(RATE_PER_KEY, BURST_PER_KEY))
    if not bucket.take():
        return _reject(model, "rate_limit", 429, "rate limit exceeded", {"Retry-After": "1"})
    if not pool.backends:
        return _reject(model, "no_backend", 503, "no ready backend", {"Retry-After": "5"})
    if pool.capacity_full():
        return _reject(model, "overload", 429, "model is at capacity", {"Retry-After": "1"})

    t0 = time.perf_counter()
    tried: set[str] = set()
    path = request.url.path
    while True:
        backend = pool.pick(tried)
        if backend is None:
            UPSTREAM_ERR.labels(model).inc()
            REQS.labels(model, "502").inc()
            return JSONResponse({"error": "all backends failed"}, status_code=502)
        tried.add(backend)
        pool.inflight[backend] = pool.inflight.get(backend, 0) + 1
        INFLIGHT.labels(model, backend).inc()
        try:
            upstream = await CLIENT.post(f"http://{backend}{path}", json=body)
            break
        except aiohttp.ClientConnectorError:
            # 연결 단계 실패(파드가 막 종료됨 등)는 아직 아무것도 보내지 않았으므로 다른 파드로 한 번 더
            pool.inflight[backend] -= 1
            INFLIGHT.labels(model, backend).dec()
            UPSTREAM_ERR.labels(model).inc()
            if len(tried) >= 2:
                REQS.labels(model, "502").inc()
                return JSONResponse({"error": "upstream connect failed"}, status_code=502)

    async def relay():
        first = True
        try:
            async for chunk in upstream.content.iter_any():   # 도착한 만큼 바로 (토큰 지연을 늘리지 않음)
                if first:
                    TTFB.labels(model).observe(time.perf_counter() - t0)
                    first = False
                yield chunk
        finally:
            upstream.release()
            pool.inflight[backend] -= 1
            INFLIGHT.labels(model, backend).dec()
            DUR.labels(model).observe(time.perf_counter() - t0)
            REQS.labels(model, str(upstream.status)).inc()

    return StreamingResponse(relay(), status_code=upstream.status,
                             media_type=upstream.headers.get("content-type", "application/json"))
