"""라우터 로컬 테스트: 가짜 vLLM(SSE 스트리밍)을 띄우고 라우터 동작을 확인한다.

    python -m pytest router/test_app.py -q
"""
import asyncio
import hashlib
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


def fake_version(mode: str) -> int:
    """카나리 시험용 새 버전. health는 정상이지만: ok=정상, e400=요청을 거절(최대 길이 설정 오류 등), e500=오류, slow=첫 토큰이 늦음,
    stutter=토큰 사이가 늦음"""
    from fastapi.responses import JSONResponse
    v = FastAPI()

    @v.post("/v1/completions")
    async def completions(body: dict):
        if mode[0] == "e":
            return JSONResponse({"error": "bad"}, status_code=int(mode[1:]))

        async def gen():
            await asyncio.sleep(0.15 if mode == "slow" else 0)
            for _ in range(3):
                yield 'data: {"v": "new"}\n\n'
                await asyncio.sleep(0.1 if mode == "stutter" else 0.001)
        return StreamingResponse(gen(), media_type="text/event-stream")
    port = free_port()
    serve(v, port)
    return port


CANARY_MODES = ["ok", "e400", "e500", "slow", "stutter"]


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


def serve_bad() -> int:
    """고장 난 백엔드(E11 재현). 요청의 prompt에 따라: drop=응답 전에 끊음, cut=일부만 보내고 끊음, hang=일부만 보내고 조용해짐,
    slow=2초 뒤 정상 응답(비스트리밍처럼 조용하다가 끝나는 경우)"""
    srv = socket.create_server(("127.0.0.1", 0))
    part = b"HTTP/1.1 200 OK\r\ncontent-type: text/event-stream\r\ntransfer-encoding: chunked\r\n\r\n5\r\ndata:\r\n"

    def handle(c: socket.socket):
        with c:
            data = b""
            while b'"prompt"' not in data or not data.rstrip().endswith(b"}"):
                got = c.recv(65536)
                if not got:
                    return
                data += got
            if b"cut" in data:
                c.sendall(part)
            elif b"hang" in data:
                c.sendall(part)
                time.sleep(8)
            elif b"slow" in data:
                time.sleep(2)
                c.sendall(b"HTTP/1.1 200 OK\r\ncontent-length: 2\r\n\r\n{}")

    def loop():
        while True:
            threading.Thread(target=handle, args=(srv.accept()[0],), daemon=True).start()

    threading.Thread(target=loop, daemon=True).start()
    return srv.getsockname()[1]


@pytest.fixture(scope="module")
def router_url(tmp_path_factory):
    up = free_port()
    serve(fake, up)
    keys = tmp_path_factory.mktemp("k") / "api-keys"
    h = lambda k: "sha256:" + hashlib.sha256(k.encode()).hexdigest()
    keys.write_text(f"# comment\nt1 {h('test-key-1')}\nheavy {h('test-key-2')} max_inflight=3\nold-plain-key\n", encoding="utf-8")
    os.environ.update({
        # m0: 해석되지 않는 주소 = 0대로 줄인 모델(헤드리스 Service DNS가 NXDOMAIN)
        "ROUTER_MODELS": json.dumps({"m1": f"127.0.0.1:{up}", "m0": "scaled-to-zero.invalid:8000",
                                     "bad": f"127.0.0.1:{serve_bad()}",
                                     **{f"c-{m}": f"127.0.0.1:{up}" for m in [*CANARY_MODES, "split", "down"]}}),
        "ROUTER_CANARIES": json.dumps({**{f"c-{m}": {"addr": f"127.0.0.1:{fake_version(m)}", "weight": 100} for m in CANARY_MODES},
                                       "c-split": {"addr": f"127.0.0.1:{fake_version('ok')}", "weight": 20},
                                       "c-down": {"addr": "no-canary.invalid:8000", "weight": 100}}),
        "ROUTER_CANARY_TTFT_MS": "100", "ROUTER_CANARY_TPOT_MS": "50",
        "ROUTER_STREAM_READ_TIMEOUT_S": "1",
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


def test_round_robin_pick(router_url, monkeypatch):
    """차례대로: 진행 중 요청 수와 무관하게 고르게 돌아감 (E12 비교용)"""
    _, mod = router_url
    monkeypatch.setattr(mod, "LB_POLICY", "round_robin")
    p = mod.Pool("x", 1, backends=["a", "b", "c"], inflight={"a": 9})
    assert sorted(p.pick() for _ in range(6)) == ["a", "a", "b", "b", "c", "c"]


def test_health_per_model(router_url):
    """0대 모델(m0)이 있어도 다른 모델과 라우터 전체는 healthy. 0대 모델만 503."""
    url, _ = router_url
    r = httpx.get(f"{url}/health")
    assert r.status_code == 200 and {k: v for k, v in r.json()["models"].items() if k[:2] != "c-"} == {"m1": True, "m0": False, "bad": True}
    assert httpx.get(f"{url}/health", params={"model": "m1"}).status_code == 200
    assert httpx.get(f"{url}/health", params={"model": "m0"}).status_code == 503
    assert httpx.get(f"{url}/health", params={"model": "nope"}).status_code == 404


def _call(url, mod, prompt, stream=True):
    mod.BUCKETS.clear()
    t = time.time()
    try:
        r = httpx.post(f"{url}/v1/completions", headers=H, timeout=10,
                       json={"model": "bad", "prompt": prompt, "stream": stream})
        return r.status_code, time.time() - t
    except httpx.TransportError as e:
        return type(e).__name__, time.time() - t


def _leaked(mod) -> int:
    time.sleep(0.3)
    return sum(mod.POOLS["bad"].inflight.values())


def test_backend_drops_before_response(router_url):
    """연결 후 응답 전에 끊김 → 500이 아니라 502, 자리 누수 없음 (E11 crash)"""
    url, mod = router_url
    assert _call(url, mod, "drop")[0] == 502
    assert _leaked(mod) == 0


def test_backend_dies_mid_stream(router_url):
    """일부를 보낸 뒤 끊김 → 정상 완료처럼 보이면 안 되고, 지표에 남아야 함"""
    url, mod = router_url
    assert _call(url, mod, "cut")[0] == "RemoteProtocolError"
    assert _leaked(mod) == 0
    m = httpx.get(f"{url}/metrics").text
    assert 'router_stream_aborted_total{model="bad"} 1.0' in m


def test_backend_hangs_mid_stream(router_url):
    """조용해진 스트림 → 300초가 아니라 조각 사이 제한(테스트 1초)에서 끊음 (E11 nodehard)"""
    url, mod = router_url
    code, dt = _call(url, mod, "hang")
    assert code == "RemoteProtocolError" and dt < 4
    assert _leaked(mod) == 0


def test_silent_non_stream_is_not_cut(router_url):
    """비스트리밍은 다 만들 때까지 조용한 것이 정상 → 조각 사이 제한을 적용하지 않음"""
    url, mod = router_url
    assert _call(url, mod, "slow", stream=False)[0] == 200
    assert _leaked(mod) == 0


def test_client_leaves_early(router_url):
    """사용자가 중간에 나가도 자리를 돌려줌"""
    url, mod = router_url
    mod.BUCKETS.clear()
    with httpx.stream("POST", f"{url}/v1/completions", headers=H,
                      json={"model": "m1", "max_tokens": 300, "stream": True}) as r:
        next(r.iter_bytes())
    time.sleep(1)
    assert sum(mod.POOLS["m1"].inflight.values()) == 0


def test_keys_are_hashed(router_url):
    """파일에는 해시만 있고, 해시 자체나 옛 형식(원문 줄)으로는 통과하지 못함"""
    url, mod = router_url
    get = lambda k: httpx.get(f"{url}/v1/models", headers={"Authorization": f"Bearer {k}"}).status_code
    assert get("test-key-1") == 200 and get("test-key-2") == 200
    digest = hashlib.sha256(b"test-key-1").hexdigest()
    assert get(digest) == get(f"sha256:{digest}") == get("old-plain-key") == 401
    assert "test-key-1" not in repr(mod.KEYS)


def test_key_cap_is_per_key(router_url):
    """heavy(상한 3)가 5개를 열면 2개는 429, 그동안 다른 키는 영향 없음. 끝나면 자리가 돌아옴 (E13 공정성)"""
    url, mod = router_url
    mod.BUCKETS.clear()
    heavy = {"Authorization": "Bearer test-key-2"}
    body = {"model": "m1", "max_tokens": 100, "stream": True}

    async def run():
        async with httpx.AsyncClient(timeout=10) as c:
            hs = [asyncio.create_task(c.post(f"{url}/v1/completions", headers=heavy, json=body)) for _ in range(5)]
            await asyncio.sleep(0.4)
            other = await c.post(f"{url}/v1/completions", headers=H, json={"model": "m1", "max_tokens": 1})
            return [r.status_code for r in await asyncio.gather(*hs)], other.status_code

    codes, other = asyncio.run(run())
    assert sorted(codes) == [200, 200, 200, 429, 429] and other == 200
    time.sleep(0.3)
    assert mod.KEY_USE[("heavy", "m1")] == 0
    assert 'reason="key_overload"} 2.0' in httpx.get(f"{url}/metrics").text


def _canary_calls(url, mod, model, n, **extra):
    mod.BUCKETS.clear()
    out = []
    with httpx.Client(headers=H, timeout=10) as c:
        for _ in range(n):
            mod.BUCKETS.clear()
            r = c.post(f"{url}/v1/completions", json={"model": model, "max_tokens": 3, "stream": True, **extra})
            out.append((r.status_code, '"v": "new"' in r.text))
    time.sleep(0.2)
    return out


def test_canary_good_version_keeps_traffic(router_url):
    url, mod = router_url
    assert _canary_calls(url, mod, "c-ok", 20) == [(200, True)] * 20
    assert not mod.CANARIES["c-ok"].tripped


@pytest.mark.parametrize("mode", ["e400", "e500"])
def test_canary_errors_hidden_then_blocked(router_url, mode):
    """오류를 내는 새 버전: 사용자는 전부 기존 버전의 정상 응답을 받고, 10개째에 차단"""
    url, mod = router_url
    assert _canary_calls(url, mod, f"c-{mode}", 20) == [(200, False)] * 20
    c = mod.CANARIES[f"c-{mode}"]
    assert c.tripped and len(c.recent["canary"]) == 10
    assert sum(c.pool.inflight.values()) == 0
    assert f'router_canary_tripped{{model="c-{mode}"}} 1.0' in httpx.get(f"{url}/metrics").text


@pytest.mark.parametrize("mode", ["slow", "stutter"])
def test_canary_slow_is_blocked(router_url, mode):
    url, mod = router_url
    got = _canary_calls(url, mod, f"c-{mode}", 15)
    assert got == [(200, True)] * 10 + [(200, False)] * 5


def test_canary_weight_and_missing_pods(router_url):
    url, mod = router_url
    new = sum(n for _, n in _canary_calls(url, mod, "c-split", 200))
    assert 20 <= new <= 62   # 기대 40, 표준편차 5.7
    assert _canary_calls(url, mod, "c-down", 5) == [(200, False)] * 5   # 새 버전 파드가 없으면 전부 기존으로


def test_canary_not_blamed_for_shared_problems(router_url):
    """기존 버전도 똑같이 나쁘면 차단하지 않음"""
    _, mod = router_url
    c = mod.Canary("shared", mod.Pool("x", 1), 10)
    for i in range(100):
        c.record("stable", "slow" if i % 2 else "ok")
        c.record("canary", "slow" if i % 2 else "ok")
    assert not c.tripped


def test_bad_request_is_not_canary_fault(router_url, monkeypatch):
    """두 버전 모두 거절하는 요청은 사용자의 잘못 → 새 버전의 실패로 세지 않음"""
    url, mod = router_url
    c = mod.CANARIES["c-e400"]
    c.tripped = False
    c.recent["canary"].clear()
    monkeypatch.setattr(mod.POOLS["c-e400"], "port", c.pool.port)   # 기존 버전도 같은 가짜 서버(400)를 보게
    time.sleep(0.5)   # 주소 갱신 주기 0.2초
    assert _canary_calls(url, mod, "c-e400", 12) == [(400, False)] * 12
    assert len(c.recent["canary"]) == 0 and not c.tripped
