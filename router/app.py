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
import json
import logging
import os
import random
import re
import socket
import time
from collections import deque
from dataclasses import dataclass, field

import aiohttp
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse
from prometheus_client import CONTENT_TYPE_LATEST, Counter, Gauge, Histogram, generate_latest

VERSION = os.environ.get("ROUTER_VERSION", "dev")

# ---- 설정 (환경 변수) ----
# MODELS: JSON {"모델 이름": "헤드리스 서비스 주소:포트"}
MODELS: dict[str, str] = json.loads(os.environ.get("ROUTER_MODELS", "{}"))
API_KEYS_FILE = os.environ.get("ROUTER_API_KEYS_FILE", "/etc/router/api-keys")  # 비밀 마운트. 키 원문이 아니라 해시 (load_keys)
AUTH_DISABLED = os.environ.get("ROUTER_AUTH_DISABLED", "") == "1"                  # 로컬 테스트용
RESOLVE_INTERVAL_S = float(os.environ.get("ROUTER_RESOLVE_INTERVAL_S", "5"))
MAX_TOKENS_LIMIT = int(os.environ.get("ROUTER_MAX_TOKENS", "512"))
# API 키당 초당 요청 수 (토큰 버킷). 라우터 파드마다 따로 세므로 실제 한도 = 값 × 라우터 수
RATE_PER_KEY = float(os.environ.get("ROUTER_RATE_PER_KEY", "1000"))
BURST_PER_KEY = float(os.environ.get("ROUTER_BURST_PER_KEY", "2000"))
# 과부하 보호: 백엔드 파드 1개당 라우터가 동시에 보낼 최대 요청 수. 0 = 끔 (E13에서 켜고 비교)
MAX_INFLIGHT_PER_BACKEND = int(os.environ.get("ROUTER_MAX_INFLIGHT_PER_BACKEND", "0"))
# 공정성: 키 하나가 모델 하나에 동시에 보낼 수 있는 요청 수. 0 = 끔. 키 파일의 max_inflight가 있으면 그 값이 우선
#   E13: 파드 상한만 있으면 급증한 사용자 때문에 얌전한 사용자도 17.7% 거절됨. 이 값도 라우터 파드마다 따로 셈
MAX_INFLIGHT_PER_KEY = int(os.environ.get("ROUTER_MAX_INFLIGHT_PER_KEY", "0"))
# 스트리밍 응답에서 다음 조각을 기다리는 최대 시간(초). 첫 토큰 대기(대기열 포함)보다 충분히 길어야 함: E13 과부하 때 첫 토큰 최대 약 1.3 s
STREAM_READ_TIMEOUT_S = float(os.environ.get("ROUTER_STREAM_READ_TIMEOUT_S", "30"))
TOTAL_TIMEOUT_S = 300

# 카나리(E19): JSON {"모델 이름": {"addr": "새 버전의 헤드리스 서비스:포트", "weight": 5}}. weight = 새 버전으로 보낼 요청의 %
CANARY_CONF: dict[str, dict] = json.loads(os.environ.get("ROUTER_CANARIES", "{}"))
# 응답이 왔어도 이보다 느리면 나쁜 응답으로 셈 (SLO 보통: TTFT 500 ms, TPOT 50 ms). 스트리밍만 잼
CANARY_TTFT_S = float(os.environ.get("ROUTER_CANARY_TTFT_MS", "500")) / 1000
CANARY_TPOT_S = float(os.environ.get("ROUTER_CANARY_TPOT_MS", "50")) / 1000

# 분배 방식: least(최소 미처리 요청, 기본) | round_robin(차례대로). round_robin은 E12 비교용
LB_POLICY = os.environ.get("ROUTER_LB_POLICY", "least")

# ---- 지표 ----
REQS = Counter("router_requests_total", "요청 수", ["model", "code"])
DUR = Histogram("router_request_duration_seconds", "요청 전체 시간(스트림 끝까지)", ["model"],
                buckets=(0.05, 0.1, 0.25, 0.5, 1, 2, 5, 10, 30, 60))
TTFB = Histogram("router_time_to_first_byte_seconds", "첫 바이트까지(≈ TTFT + 라우터 지연)", ["model"],
                 buckets=(0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2, 5))
INFLIGHT = Gauge("router_inflight_requests", "백엔드별 진행 중 요청", ["model", "backend"])
KEY_INFLIGHT = Gauge("router_key_inflight_requests", "API 키별 진행 중 요청", ["model", "key"])
BACKENDS = Gauge("router_backends", "모델별 Ready 백엔드 수", ["model"])
REJECTED = Counter("router_rejected_total", "거절한 요청", ["model", "reason"])
UPSTREAM_ERR = Counter("router_upstream_errors_total", "백엔드 연결 실패·응답 중단", ["model"])
# 이미 200 헤더를 보낸 뒤 끊긴 응답. 사용자에게는 실패지만 HTTP 코드로는 안 보이므로 따로 셈 (requests_total에는 502로 기록)
CANARY_REQS = Counter("router_canary_requests_total", "카나리 중인 모델의 버전별 결과", ["model", "track", "result"])
CANARY_TRIPPED = Gauge("router_canary_tripped", "1 = 새 버전이 나빠서 차단함", ["model"])
CANARY_BACKENDS = Gauge("router_canary_backends", "새 버전의 Ready 파드 수", ["model"])
ABORTED = Counter("router_stream_aborted_total", "응답 도중 백엔드가 끊긴 요청", ["model"])


@dataclass
class Pool:
    """모델 하나의 백엔드 파드 목록과 각 파드의 진행 중 요청 수."""
    host: str
    port: int
    backends: list[str] = field(default_factory=list)
    inflight: dict[str, int] = field(default_factory=dict)
    rr: int = 0   # round_robin 순번

    def pick(self, exclude: set[str] = frozenset()) -> str | None:
        """least outstanding requests: 진행 중 요청이 가장 적은 파드. 같으면 무작위(한쪽 쏠림 방지)."""
        cands = [b for b in self.backends if b not in exclude]
        if not cands:
            return None
        if LB_POLICY == "round_robin":
            self.rr += 1
            return cands[self.rr % len(cands)]
        low = min(self.inflight.get(b, 0) for b in cands)
        return random.choice([b for b in cands if self.inflight.get(b, 0) == low])

    def capacity_full(self) -> bool:
        if MAX_INFLIGHT_PER_BACKEND <= 0:
            return False
        return sum(self.inflight.get(b, 0) for b in self.backends) >= MAX_INFLIGHT_PER_BACKEND * len(self.backends)


class Canary:
    """새 버전에 요청 일부만 보내고, 기존 버전보다 나쁘면 스스로 차단한다.

    /health는 "켜졌는가"만 알려 준다. 켜졌지만 오류를 내거나 느린 버전은 실제 요청을 보내 봐야 드러난다.
    기존 버전과 비교하는 이유: 트래픽이 몰려 둘 다 느린 것을 새 버전 탓으로 돌리지 않기 위함.
    차단은 이 라우터 프로세스의 메모리에만 있음 → 라우터가 재시작되면 다시 시험함. Git에서 되돌리는 것은 사람 몫(알림)."""
    WINDOW, MIN_SAMPLES, MIN_BAD, MARGIN = 100, 10, 3, 0.10

    def __init__(self, model: str, pool: Pool, weight: float):
        self.model, self.pool, self.weight, self.tripped = model, pool, weight, False
        self.recent = {t: deque(maxlen=self.WINDOW) for t in ("stable", "canary")}   # True = 나쁨
        CANARY_TRIPPED.labels(model).set(0)

    def choose(self) -> bool:
        return not self.tripped and bool(self.pool.backends) and not self.pool.capacity_full() \
            and random.random() * 100 < self.weight

    def bad_rate(self, track: str) -> float:
        r = self.recent[track]
        return sum(r) / len(r) if r else 0.0

    def record(self, track: str, result: str) -> None:
        """result: ok | error | slow"""
        CANARY_REQS.labels(self.model, track, result).inc()
        self.recent[track].append(result != "ok")
        mine = self.recent["canary"]
        if track == "canary" and not self.tripped and len(mine) >= self.MIN_SAMPLES and sum(mine) >= self.MIN_BAD \
                and self.bad_rate("canary") > self.bad_rate("stable") + self.MARGIN:
            self.tripped = True
            CANARY_TRIPPED.labels(self.model).set(1)
            log.error("canary blocked: model=%s bad %d/%d, stable %.0f%%", self.model, sum(mine), len(mine),
                      100 * self.bad_rate("stable"))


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
CANARIES: dict[str, Canary] = {}
for name, c in CANARY_CONF.items():
    if name not in POOLS or not 0 <= c["weight"] <= 100:   # 잘못된 설정으로 조용히 뜨지 않게 시작을 막음
        raise ValueError(f"bad canary config: {name}")
    h, p = c["addr"].rsplit(":", 1)
    CANARIES[name] = Canary(name, Pool(h, int(p)), c["weight"])
BUCKETS: dict[str, TokenBucket] = {}


@dataclass(frozen=True)
class ApiKey:
    name: str            # 지표·요청량 제한의 단위 (비밀 아님)
    max_inflight: int    # 모델당 동시 요청 상한, 0 = 없음


KEYS: dict[str, ApiKey] = {}                     # 키의 SHA-256 → 정보. 키 원문은 메모리에도 없음
KEY_USE: dict[tuple[str, str], int] = {}         # (키 이름, 모델) → 진행 중 요청 수
KEY_LINE = re.compile(r"([a-z0-9][a-z0-9-]{0,30}) sha256:([0-9a-f]{64})(?: max_inflight=(\d+))?")
log = logging.getLogger("uvicorn.error")


def load_keys() -> None:
    """한 줄 = "<이름> sha256:<해시> [max_inflight=N]" (router/make_key.py가 만듦).
    비밀 저장소나 파드 파일이 새도 해시로는 API를 호출할 수 없다. 형식이 틀린 줄은 무시(= 그 키는 거절)하고 줄 번호만 남긴다:
    옛 형식이면 그 줄이 키 원문이므로 내용을 로그에 찍으면 안 됨."""
    KEYS.clear()
    try:
        with open(API_KEYS_FILE, encoding="utf-8") as f:
            for n, line in enumerate(f, 1):
                line = line.strip()
                if not line or line.startswith("#"):
                    continue
                m = KEY_LINE.fullmatch(line)
                if m is None:
                    log.error("api key file line %d: bad format, ignored", n)
                    continue
                KEYS[m[2]] = ApiKey(m[1], int(m[3]) if m[3] is not None else MAX_INFLIGHT_PER_KEY)
    except FileNotFoundError:
        pass
    if not KEYS and not AUTH_DISABLED:
        log.error("no valid api key loaded: every request will get 401")


def check_key(auth: str | None) -> ApiKey | None:
    """Authorization: Bearer <키> → 키 정보. 틀리면 None.
    해시로 사전을 찾으므로 응답 시간으로 키를 한 글자씩 알아낼 수 없음(입력이 조금만 달라도 해시가 전부 달라짐)."""
    if AUTH_DISABLED:
        return ApiKey("noauth", MAX_INFLIGHT_PER_KEY)
    if not auth or not auth.startswith("Bearer "):
        return None
    return KEYS.get(hashlib.sha256(auth[7:].strip().encode()).hexdigest())


def make_socket(addr_info) -> socket.socket:
    """백엔드 연결 소켓. 상대 노드가 갑자기 사라진 것을 커널이 알아채게 한다.

    노드가 죽으면 연결 종료(FIN/RST)가 오지 않아, 라우터는 '느린 것'과 '죽은 것'을 구분하지 못하고 계속 기다린다(E11 nodehard).
    - keepalive: 조용한 연결에 5초 뒤부터 3초마다 확인 패킷, 3번 무응답이면 끊음 → 약 14초 안에 감지
      살아 있는 커널은 앱이 바빠도 답하므로, 오래 생각하는(대기열이 긴) 정상 서버를 끊지 않음
    - TCP_USER_TIMEOUT: 보낸 데이터가 15초 동안 확인(ACK)되지 않으면 끊음 (요청을 보내는 순간 노드가 죽은 경우)
    """
    family, type_, proto, _, _ = addr_info
    s = socket.socket(family, type_, proto)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
    for opt, val in (("TCP_KEEPIDLE", 5), ("TCP_KEEPINTVL", 3), ("TCP_KEEPCNT", 3), ("TCP_USER_TIMEOUT", 15_000)):
        if hasattr(socket, opt):   # Windows(로컬 테스트)에는 일부가 없음
            s.setsockopt(socket.IPPROTO_TCP, getattr(socket, opt), val)
    return s


async def resolve_loop() -> None:
    """헤드리스 Service DNS를 주기적으로 다시 풀어 Ready 파드 목록을 갱신."""
    loop = asyncio.get_running_loop()
    while True:
        targets = [(n, p, BACKENDS) for n, p in POOLS.items()] + [(n, c.pool, CANARY_BACKENDS) for n, c in CANARIES.items()]
        for name, pool, gauge in targets:
            try:
                infos = await loop.getaddrinfo(pool.host, pool.port, type=socket.SOCK_STREAM)
                ips = sorted({i[4][0] for i in infos})
            except socket.gaierror:
                ips = []   # 파드 0개면 NXDOMAIN
            pool.backends = [f"{ip}:{pool.port}" for ip in ips]
            gauge.labels(name).set(len(ips))
        await asyncio.sleep(RESOLVE_INTERVAL_S)


# 백엔드로 가는 연결 풀. 연결은 재사용하되 "어느 파드로 보낼지"는 요청마다 라우터가 정함
# aiohttp: C로 된 HTTP 파서 + 호스트별 연결 풀. httpx(httpcore)는 요청마다 풀 전체를 훑어 CPU의 약 18%를 씀(py-spy, router/bench)
CLIENT: aiohttp.ClientSession | None = None


@contextlib.asynccontextmanager
async def lifespan(_app):
    global CLIENT
    load_keys()
    CLIENT = aiohttp.ClientSession(   # 이벤트 루프 안에서 만들어야 함
        connector=aiohttp.TCPConnector(limit=1024, limit_per_host=0, keepalive_timeout=30, socket_factory=make_socket),
        timeout=aiohttp.ClientTimeout(total=TOTAL_TIMEOUT_S, sock_connect=3),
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


class Lease:
    """파드 하나에 보낸 요청 1개의 자리. 어떤 경로로 끝나든 정확히 한 번만 돌려준다.

    이전에는 예상한 예외에서만 inflight를 줄여, 그 밖의 예외가 나면 영원히 남았음(E11 crash: 6개 누수)
    → least outstanding 분배와 과부하 상한이 틀어짐."""

    def __init__(self, pool: Pool, model: str, backend: str, key: str):
        self.pool, self.backend = pool, backend
        self.use, self.key_gauge = (key, model), KEY_INFLIGHT.labels(model, key)
        KEY_USE[self.use] = KEY_USE.get(self.use, 0) + 1
        self.key_gauge.inc()
        self.gauge, self.open = INFLIGHT.labels(model, backend), True
        pool.inflight[backend] = pool.inflight.get(backend, 0) + 1
        self.gauge.inc()

    def release(self) -> None:
        if self.open:
            self.open = False
            self.pool.inflight[self.backend] -= 1
            self.gauge.dec()
            KEY_USE[self.use] -= 1
            self.key_gauge.dec()


class ProxyResponse(StreamingResponse):
    """전송이 끝나면(정상·오류·사용자 이탈 모두) on_close를 부른다.
    제너레이터의 finally만으로는 부족: 첫 조각 전에 사용자가 나가면 제너레이터가 시작되지 않아 finally도 실행되지 않음."""

    def __init__(self, *args, on_close, **kwargs):
        super().__init__(*args, **kwargs)
        self.on_close = on_close

    async def __call__(self, scope, receive, send):
        try:
            await super().__call__(scope, receive, send)
        finally:
            self.on_close()


@app.post("/v1/completions")
@app.post("/v1/chat/completions")
async def proxy(request: Request):
    key = check_key(request.headers.get("authorization"))
    if key is None:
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

    bucket = BUCKETS.setdefault(key.name, TokenBucket(RATE_PER_KEY, BURST_PER_KEY))
    if not bucket.take():
        return _reject(model, "rate_limit", 429, "rate limit exceeded", {"Retry-After": "1"})
    if not pool.backends:
        return _reject(model, "no_backend", 503, "no ready backend", {"Retry-After": "5"})
    # 검사부터 자리 잡기(Lease)까지 await가 없어 다른 요청이 끼어들지 못함 → 상한을 넘지 않음
    # 키별 상한을 먼저 봄: 급증한 사용자가 자기 몫에서 걸려야 모델 전체 상한까지 차지하지 않음
    if key.max_inflight and KEY_USE.get((key.name, model), 0) >= key.max_inflight:
        return _reject(model, "key_overload", 429, "too many concurrent requests for this api key", {"Retry-After": "1"})
    if pool.capacity_full():
        return _reject(model, "overload", 429, "model is at capacity", {"Retry-After": "1"})

    t0 = time.perf_counter()
    tried: set[str] = set()
    path = request.url.path
    # 조각 사이 제한은 스트리밍에만: 비스트리밍은 생성이 다 끝날 때까지 조용한 것이 정상 (죽은 노드는 keepalive가 잡음)
    timeout = aiohttp.ClientTimeout(total=TOTAL_TIMEOUT_S, sock_connect=3,
                                    sock_read=STREAM_READ_TIMEOUT_S if body.get("stream") else None)

    def fail(code: int, msg: str) -> JSONResponse:
        REQS.labels(model, str(code)).inc()
        return JSONResponse({"error": msg}, status_code=code)

    canary = CANARIES.get(model)
    to_canary = canary is not None and canary.choose()
    canary_failed = False   # 새 버전이 실패해 기존 버전으로 다시 보낸 요청인가
    while True:
        if to_canary:
            backend = canary.pool.pick()
            lease = Lease(canary.pool, model, backend, key.name)
            try:
                upstream = await CLIENT.post(f"http://{backend}{path}", json=body, timeout=timeout)
                if upstream.status < 400:
                    break
                upstream.close()
            except (aiohttp.ClientError, asyncio.TimeoutError, OSError):
                UPSTREAM_ERR.labels(model).inc()
            except BaseException:
                lease.release()
                raise
            # 아직 사용자에게 보낸 것이 없으므로 기존 버전으로 다시 보냄 → 사용자는 실패를 겪지 않음
            # 4xx도 다시 보냄: 새 버전의 설정 오류(예: 최대 길이)인지 요청이 잘못된 것인지는 기존 버전의 답을 봐야 앎
            lease.release()
            to_canary, canary_failed = False, True
            continue
        backend = pool.pick(tried)
        if backend is None:
            return fail(502, "all backends failed")
        tried.add(backend)
        lease = Lease(pool, model, backend, key.name)
        try:
            upstream = await CLIENT.post(f"http://{backend}{path}", json=body, timeout=timeout)
            break
        except (aiohttp.ClientError, asyncio.TimeoutError, OSError) as e:
            lease.release()
            UPSTREAM_ERR.labels(model).inc()
            # 연결은 됐는데 답이 없는 시간 초과는 재시도하지 않음: 이미 오래 기다렸고, 느린 서버에 일을 두 배로 주게 됨
            if isinstance(e, asyncio.TimeoutError) and not isinstance(e, aiohttp.ConnectionTimeoutError):
                return fail(504, "upstream timeout")
            # 연결 실패·응답 시작 전 끊김: 사용자에게 아직 아무것도 안 보냈고 생성 요청은 다시 해도 부작용이 없음 → 다른 파드로 한 번 더
            if len(tried) >= 2:
                return fail(502, "upstream connection failed")
        except BaseException:   # 취소 등: 자리만 돌려주고 그대로 올림
            lease.release()
            raise

    if canary_failed and upstream.status < 400:   # 기존 버전은 처리함 = 새 버전의 문제
        canary.record("canary", "error")
    first_at = last_at = 0.0
    events = 0

    def judge() -> None:
        """카나리 중이면 이 응답이 좋았는지 버전별로 기록"""
        if canary is None or outcome == "499" or (outcome[0] == "4"):   # 사용자가 끊음·잘못된 요청은 버전 탓이 아님
            return
        if outcome[0] == "5":
            result = "error"
        elif body.get("stream") and (first_at - t0 > CANARY_TTFT_S and not canary_failed   # 다시 보낸 시간은 빼 줌
                                     or events > 1 and (last_at - first_at) / (events - 1) > CANARY_TPOT_S):
            result = "slow"
        else:
            result = "ok"
        canary.record("canary" if to_canary else "stable", result)

    outcome = "499"   # 끝까지 못 가고 오류도 아니면 = 사용자가 먼저 끊음

    async def relay():
        nonlocal outcome, first_at, last_at, events
        first = True
        try:
            async for chunk in upstream.content.iter_any():   # 도착한 만큼 바로 (토큰 지연을 늘리지 않음)
                if first:
                    TTFB.labels(model).observe(time.perf_counter() - t0)
                    first = False
                    first_at = time.perf_counter()
                if canary is not None:
                    last_at = time.perf_counter()
                    events += chunk.count(b"data:")
                yield chunk
            outcome = str(upstream.status)
        except (aiohttp.ClientError, asyncio.TimeoutError, OSError):
            # 이미 일부를 보냈으므로 재시도 불가(토큰이 중복됨). 예외를 그대로 올려 연결을 비정상 종료시킴
            # → 사용자가 잘린 응답을 정상 완료로 착각하지 않음
            outcome = "502"
            UPSTREAM_ERR.labels(model).inc()
            ABORTED.labels(model).inc()
            raise

    def on_close() -> None:
        if outcome in ("499", "502"):
            upstream.close()     # 덜 읽은 연결은 재사용하지 않음
        else:
            upstream.release()
        lease.release()
        judge()
        DUR.labels(model).observe(time.perf_counter() - t0)
        REQS.labels(model, outcome).inc()

    return ProxyResponse(relay(), status_code=upstream.status, on_close=on_close,
                         media_type=upstream.headers.get("content-type", "application/json"))
