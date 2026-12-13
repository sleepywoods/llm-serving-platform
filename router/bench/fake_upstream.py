"""가짜 vLLM: /v1/completions 요청마다 vLLM과 비슷한 크기의 SSE 이벤트를 max_tokens개 보낸다.
라우터 비용만 재기 위해 가볍게(asyncio 스트림 직접, 프레임워크 없음) 만든다.
토큰 간격 TOK_INTERVAL_S(기본 2 ms) = 스트림 하나당 500 tok/s → 동시 64면 32k tok/s를 공급(라우터보다 충분히 큼)
"""
import asyncio
import json
import os

EVENT = ("data: " + json.dumps({
    "id": "cmpl-0123456789abcdef", "object": "text_completion", "created": 0,
    "model": "skmbkang/tinystories-gpt2-30m-sft",
    "choices": [{"index": 0, "text": " word", "logprobs": None, "finish_reason": None, "stop_reason": None}],
}) + "\n\n").encode()   # 실제 vLLM 이벤트와 비슷한 약 250 B
DONE = b"data: [DONE]\n\n"
TOK_INTERVAL = float(os.environ.get("TOK_INTERVAL_S", "0.002"))


async def handle(r: asyncio.StreamReader, w: asyncio.StreamWriter) -> None:
    try:
        while True:   # keep-alive: 연결 하나로 요청 여러 개
            head = await r.readuntil(b"\r\n\r\n")
            cl = 0
            for line in head.split(b"\r\n"):
                if line.lower().startswith(b"content-length:"):
                    cl = int(line.split(b":", 1)[1])
            body = json.loads(await r.readexactly(cl)) if cl else {}
            if b"GET /" in head[:8]:
                w.write(b"HTTP/1.1 200 OK\r\ncontent-length: 2\r\n\r\nok")
                await w.drain()
                continue
            w.write(b"HTTP/1.1 200 OK\r\ncontent-type: text/event-stream\r\ntransfer-encoding: chunked\r\n\r\n")
            for _ in range(int(body.get("max_tokens", 128))):
                w.write(b"%x\r\n%s\r\n" % (len(EVENT), EVENT))
                await w.drain()
                await asyncio.sleep(TOK_INTERVAL)
            w.write(b"%x\r\n%s\r\n0\r\n\r\n" % (len(DONE), DONE))
            await w.drain()
    except (asyncio.IncompleteReadError, ConnectionError):
        pass
    finally:
        w.close()


async def main() -> None:
    server = await asyncio.start_server(handle, "0.0.0.0", 9000, backlog=1024)
    async with server:
        await server.serve_forever()

asyncio.run(main())
