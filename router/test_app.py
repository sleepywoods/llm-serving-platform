"""라우터 로컬 테스트: 가짜 vLLM(SSE 스트리밍)을 띄우고 라우터 동작을 확인한다.

    python -m pytest router/test_app.py -q
"""
import asyncio
import json
import os
import socket
import threading
import time

import httpx
import pytest
import uvicorn
from fastapi import FastAPI
from fastapi.responses import StreamingResponse


def free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


fake = FastAPI()


@fake.post("/v1/completions")
async def fake_completions(body: dict):
    async def gen():
        for i in range(body.get("max_tokens", 3)):
            yield f"data: {json.dumps({'choices': [{'text': str(i)}]})}\n\n"
            await asyncio.sleep(0.01)
        yield "data: [DONE]\n\n"
    return StreamingResponse(gen(), media_type="text/event-stream")


def serve(app, port):
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error"))
    threading.Thread(target=server.run, daemon=True).start()
    for _ in range(100):
        try:
            httpx.get(f"http://127.0.0.1:{port}/docs", timeout=0.2)
            return server
        except httpx.TransportError:
            time.sleep(0.05)
    raise RuntimeError("server did not start")


@pytest.fixture(scope="module")
def router_url(tmp_path_factory):
    up = free_port()
    serve(fake, up)
    keys = tmp_path_factory.mktemp("k") / "api-keys"
    keys.write_text("# comment\ntest-key-1\n", encoding="utf-8")
    os.environ.update({
        # m0: 해석되지 않는 주소 = 0대로 줄인 모델(헤드리스 Service DNS가 NXDOMAIN)
        "ROUTER_MODELS": json.dumps({"m1": f"127.0.0.1:{up}", "m0": "scaled-to-zero.invalid:8000"}),
        "ROUTER_API_KEYS_FILE": str(keys),
        "ROUTER_RESOLVE_INTERVAL_S": "0.2",
        "ROUTER_RATE_PER_KEY": "1", "ROUTER_BURST_PER_KEY": "5",
    })
    import app as router_app   # 환경 변수를 설정한 뒤 처음 import (설정은 import 시점에 읽음)
    rp = free_port()
    serve(router_app.app, rp)
    time.sleep(0.5)   # 첫 DNS 해석
    return f"http://127.0.0.1:{rp}", router_app


H = {"Authorization": "Bearer test-key-1"}


def test_auth_and_validation(router_url):
    url, _ = router_url
    assert httpx.post(f"{url}/v1/completions", json={"model": "m1"}).status_code == 401
    assert httpx.post(f"{url}/v1/completions", json={"model": "m1"},
                      headers={"Authorization": "Bearer wrong"}).status_code == 401
    assert httpx.post(f"{url}/v1/completions", json={"model": "nope"}, headers=H).status_code == 404
    assert httpx.post(f"{url}/v1/completions", json={"model": "m1", "max_tokens": 0}, headers=H).status_code == 422


def test_stream_passthrough(router_url):
    url, _ = router_url
    time.sleep(1.1)  # 버킷 회복
    r = httpx.post(f"{url}/v1/completions", json={"model": "m1", "max_tokens": 4, "stream": True}, headers=H)
    assert r.status_code == 200
    events = [l for l in r.text.splitlines() if l.startswith("data:")]
    assert len(events) == 5 and events[-1] == "data: [DONE]"
    m = httpx.get(f"{url}/metrics").text
    assert 'router_requests_total{code="200",model="m1"}' in m


def test_rate_limit_429(router_url):
    url, _ = router_url
    time.sleep(5.1)  # 버킷 가득 (초당 1개 회복, 최대 5)
    with httpx.Client(headers=H) as c:   # 연결 재사용: 요청마다 새 연결이면 느려서 버킷이 회복됨
        rs = [c.post(f"{url}/v1/completions", json={"model": "m1", "max_tokens": 1}) for _ in range(12)]
    codes = [r.status_code for r in rs]
    assert codes[:5] == [200] * 5          # 버스트 5개는 통과
    assert codes.count(429) >= 5           # 그 뒤는 거절
    assert next(r for r in rs if r.status_code == 429).headers.get("retry-after") == "1"


def test_least_outstanding_pick(router_url):
    _, mod = router_url
    p = mod.Pool("x", 1, backends=["a", "b", "c"], inflight={"a": 3, "b": 0, "c": 1})
    assert p.pick() == "b"
    assert p.pick(exclude={"b"}) == "c"
    p.inflight["b"] = 5
    assert p.pick() == "c"


def test_health_per_model(router_url):
    """0대 모델(m0)이 있어도 다른 모델과 라우터 전체는 healthy. 0대 모델만 503."""
    url, _ = router_url
    r = httpx.get(f"{url}/health")
    assert r.status_code == 200 and r.json()["models"] == {"m1": True, "m0": False}
    assert httpx.get(f"{url}/health", params={"model": "m1"}).status_code == 200
    assert httpx.get(f"{url}/health", params={"model": "m0"}).status_code == 503
    assert httpx.get(f"{url}/health", params={"model": "nope"}).status_code == 404
