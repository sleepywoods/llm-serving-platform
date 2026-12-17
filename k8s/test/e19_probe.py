"""E19: 사용자 입장의 상시 요청 (스트리밍, 앞 요청을 기다리지 않고 일정한 간격). 클러스터 안 Job으로 실행 (e19-probe.sh)
  python e19_probe.py <주소> <모델> <초당 요청 수> <초>      키는 환경 변수 LLM_API_KEY
출력: 요청마다 "R,<시작 epoch>,<결과>,<첫 조각 ms>,<전체 ms>", 마지막에 요약. 결과 = HTTP 코드 또는 예외 이름"""
import asyncio
import collections
import os
import sys
import time

import httpx

base, model, rate, dur = sys.argv[1], sys.argv[2], float(sys.argv[3]), int(sys.argv[4])
# 약 100토큰: 최대 길이를 잘못 줄인 버전(64)이면 거절됨
BODY = {"model": model, "prompt": "Tell me a long story about a small robot who wanted to learn how to cook. " * 6,
        "max_tokens": 128, "stream": True, "ignore_eos": True, "temperature": 0}
rows = []


async def one(c):
    t, w, first = time.perf_counter(), time.time(), None
    try:
        async with c.stream("POST", f"{base}/v1/completions", json=BODY) as r:
            async for _ in r.aiter_raw():
                first = first or time.perf_counter()
            code = r.status_code
    except Exception as e:
        code = type(e).__name__
    end = time.perf_counter()
    rows.append((code, (first or end) - t))
    print(f"R,{w:.2f},{code},{((first or end) - t) * 1000:.0f},{(end - t) * 1000:.0f}", flush=True)


async def main():
    limits = httpx.Limits(max_connections=None, max_keepalive_connections=200)
    async with httpx.AsyncClient(headers={"Authorization": f"Bearer {os.environ['LLM_API_KEY']}"}, timeout=30, limits=limits) as c:
        start, tasks = time.perf_counter(), []
        for i in range(int(rate * dur)):
            await asyncio.sleep(max(0, start + i / rate - time.perf_counter()))
            tasks.append(asyncio.create_task(one(c)))
        await asyncio.gather(*tasks)
    ttfb = sorted(x for code, x in rows if code == 200)
    print("SUMMARY", dict(collections.Counter(str(c) for c, _ in rows)),
          f"ttfb p50 {ttfb[len(ttfb) // 2] * 1000:.0f} p95 {ttfb[int(len(ttfb) * .95)] * 1000:.0f} ms "
          f"slow(>500ms) {sum(x > .5 for x in ttfb)}" if ttfb else "no success")

asyncio.run(main())
