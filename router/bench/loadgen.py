"""닫힌 부하(closed loop): 동시 스트림 N개를 유지하며 D초 동안 요청. 여러 프로세스로 나눠 부하기 자체가 병목이 되지 않게.
출력: 완료 요청 수, 초당 토큰(요청 × max_tokens), 첫 바이트 시간 p50/p99
    python loadgen.py <base> <N> <procs> <seconds>
"""
import asyncio
import multiprocessing as mp
import statistics
import sys
import time

import httpx

MAX_TOKENS = 128


def worker_proc(base: str, n: int, seconds: float, q) -> None:
    async def run():
        done, ttfb = 0, []
        end = time.perf_counter() + seconds
        limits = httpx.Limits(max_connections=n, max_keepalive_connections=n)
        async with httpx.AsyncClient(timeout=60, limits=limits) as c:
            async def one():
                nonlocal done
                body = {"model": "skmbkang/tinystories-gpt2-30m-sft", "prompt": "x", "max_tokens": MAX_TOKENS, "stream": True}
                while time.perf_counter() < end:
                    t0 = time.perf_counter()
                    first = None
                    async with c.stream("POST", f"{base}/v1/completions", json=body) as r:
                        async for _ in r.aiter_raw():
                            if first is None:
                                first = time.perf_counter() - t0
                    done += 1
                    ttfb.append(first)
            await asyncio.gather(*(one() for _ in range(n)))
        q.put((done, ttfb))
    asyncio.run(run())


if __name__ == "__main__":
    base, n, procs, seconds = sys.argv[1], int(sys.argv[2]), int(sys.argv[3]), float(sys.argv[4])
    q = mp.Queue()
    ps = [mp.Process(target=worker_proc, args=(base, n // procs, seconds, q)) for _ in range(procs)]
    t0 = time.perf_counter()
    for p in ps:
        p.start()
    res = [q.get() for _ in ps]
    for p in ps:
        p.join()
    wall = time.perf_counter() - t0
    done = sum(r[0] for r in res)
    tt = sorted(x for r in res for x in r[1])
    print(f"requests {done} | {done * MAX_TOKENS / wall:,.0f} tok/s | "
          f"TTFB p50 {statistics.median(tt) * 1000:.1f} p99 {tt[int(len(tt) * 0.99)] * 1000:.1f} ms | wall {wall:.1f}s")
