"""모드 B 클라이언트: vLLM OpenAI 호환 서버에 스트리밍 요청을 보내고
토큰 도착 시각으로 TTFT / ITL / TPOT / E2E를 잰다.

mode single: 요청을 1개씩 순서대로 (형식 확인용, 저장 안 함)
mode burst:  B개를 한꺼번에 보내 makespan 측정 (모드 A 고정 배치와 비교: E2, E3)
mode closed: 동시 요청 N개를 유지하며 정상 상태 구간의 처리량·지연 측정 (E4)
closed --procs P: 작업자를 프로세스 P개에 나눔 (이벤트 루프 1개 = 코어 1개 한계 회피)
burst/closed 결과는 <out-dir>/vllm_*.json (원본) + <out-dir>/vllm_summary.csv (한 줄 요약)에 저장.

클라이언트는 GPU 서버와 다른 기계에서 돌 수 있으므로 torch / nvidia-smi에 의존하지 않는다.
GPU 쪽 정보(인스턴스, GPU, 드라이버, 어텐션 백엔드, 서버 인자)는 --server-meta JSON으로 받아 합친다.

예:
    python loadtest/vllm_client.py --model skmbkang/tinystories-gpt2-30m-sft --n 5
    python loadtest/vllm_client.py --model skmbkang/tinystories-gpt2-30m-sft --mode burst --batch 8
    python loadtest/vllm_client.py --model skmbkang/tinystories-gpt2-30m-sft --mode closed --concurrency 16
"""
import argparse
import asyncio
import csv
import datetime
import json
import os
import platform
import random
import statistics
import time
import urllib.request
from pathlib import Path

import httpx

EOT_ID = 50256  # GPT-2 <|endoftext|>. 프롬프트에 넣지 않는다


def make_prompt(rng: random.Random, n: int) -> list[int]:
    """요청마다 다른 무작위 토큰 ID (0 ~ 50255, EOT 제외).
    같은 프롬프트를 반복하지 않으므로 prefix 재사용이 일어날 수 없다."""
    return [rng.randrange(EOT_ID) for _ in range(n)]


async def wait_ready(client: httpx.AsyncClient, base: str, model: str | None = None,
                     timeout_s: float = 600) -> float:
    """/health가 200을 줄 때까지 기다린다. 기다린 시간(초)을 돌려준다.
    model을 주면 /health?model=X: 라우터는 그 모델만 확인(다른 모델이 0대여도 기다리지 않음), vLLM은 쿼리를 무시."""
    t0 = time.perf_counter()
    while True:
        try:
            r = await client.get(f"{base}/health", params={"model": model} if model else None)
            if r.status_code == 200:
                return time.perf_counter() - t0
        except httpx.TransportError:
            pass  # 아직 포트가 안 열림 (connection refused)
        if time.perf_counter() - t0 > timeout_s:
            raise TimeoutError("server not ready")
        await asyncio.sleep(1)


async def sse_lines(resp):
    """응답을 \\n에서만 나눈다. httpx의 aiter_lines()는 U+2028·U+0085 같은 유니코드 줄바꿈에서도 나눠,
    모델이 그런 글자를 만들면 JSON 한 줄이 잘려 멀쩡한 응답을 실패로 셈 (7-5에서 수천 개 중 1개꼴로 발생)"""
    buf = b""
    async for part in resp.aiter_bytes():
        *lines, buf = (buf + part).split(b"\n")
        for line in lines:
            yield line.decode("utf-8")
    if buf:
        yield buf.decode("utf-8")


async def one_request(client: httpx.AsyncClient, base: str, model: str,
                      prompt: list[int], max_tokens: int) -> dict:
    body = {
        "model": model,
        "prompt": prompt,
        "max_tokens": max_tokens,
        "temperature": 0,          # greedy: 모드 A(do_sample=False)와 같은 조건
        "ignore_eos": True,        # EOS가 나와도 max_tokens까지 생성 (모드 A의 min_new_tokens)
        "stream": True,
        "stream_options": {"include_usage": True},
        "return_token_ids": True,  # 덩어리마다 토큰 수를 정확히 세기 위해
    }
    chunks = []          # (도착 시각, 이 덩어리의 토큰 수)
    usage, finish = None, None

    t_send = time.perf_counter()
    async with client.stream("POST", f"{base}/v1/completions", json=body) as resp:
        resp.raise_for_status()
        async for line in sse_lines(resp):
            if not line.startswith("data: "):
                continue                      # SSE의 빈 줄
            data = line[len("data: "):]
            if data == "[DONE]":
                break
            t = time.perf_counter()           # 파싱 전에 시각부터 기록
            msg = json.loads(data)
            if not msg["choices"]:            # usage만 담긴 마지막 덩어리: 토큰 아님 → ITL에서 제외
                usage = msg.get("usage")
                continue
            ch = msg["choices"][0]
            ids = ch.get("token_ids")
            chunks.append((t, len(ids) if ids else 1))
            finish = ch.get("finish_reason") or finish

    times = [t for t, _ in chunks]
    n_out = sum(k for _, k in chunks)
    ttft = times[0] - t_send
    e2e = times[-1] - t_send
    return {
        "ttft_ms": ttft * 1e3,
        "e2e_ms": e2e * 1e3,
        # TPOT: 첫 토큰 이후 토큰당 평균 시간
        "tpot_ms": (e2e - ttft) / (n_out - 1) * 1e3 if n_out > 1 else float("nan"),
        # ITL: 덩어리 사이 간격 하나하나 (덩어리가 여러 토큰이면 그 간격이 토큰 여러 개 몫)
        "itl_ms": [(b - a) * 1e3 for a, b in zip(times, times[1:])],
        "n_chunks": len(chunks),
        "n_out": n_out,
        "t_send": t_send,       # perf_counter 기준 절대 시각 (closed-loop 구간 판정용)
        "chunks": chunks,       # [(도착 시각, 토큰 수)] (구간 안 토큰 처리량 계산용)
        "usage": usage,
        "finish": finish,
    }


def parse_mix(spec: str | None) -> list[tuple[int, float]] | None:
    """"16:0.8,120:0.2" → [(16, 0.8), (120, 0.2)] = 출력 16토큰 80%, 120토큰 20%"""
    return [(int(n), float(w)) for n, w in (p.split(":") for p in spec.split(","))] if spec else None


def pct(xs: list[float], q: float) -> float:
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(round(q / 100 * (len(xs) - 1))))]


# 서버 /metrics의 히스토그램 중 비교에 쓸 것 (vLLM 0.35.0에서 이름 확인)
SERVER_HISTS = {
    "ttft": "vllm:time_to_first_token_seconds",
    "queue": "vllm:request_queue_time_seconds",       # 대기열에서 기다린 시간
    "prefill": "vllm:request_prefill_time_seconds",   # 스케줄된 뒤 첫 토큰까지
    "render": "vllm:request_render_duration_seconds",  # API 서버의 요청 전처리
    "tpot": "vllm:request_time_per_output_token_seconds",
}


async def scrape(client: httpx.AsyncClient, base: str) -> dict:
    """히스토그램의 누적 _sum, _count를 읽는다. 측정 전후 차이 = 그 구간 요청들의 합계."""
    text = (await client.get(f"{base}/metrics")).text
    out = {}
    for line in text.splitlines():
        for key, name in SERVER_HISTS.items():
            for suffix in ("_sum", "_count"):
                if line.startswith(name + suffix + "{"):
                    out[key + suffix] = out.get(key + suffix, 0.0) + float(line.rsplit(" ", 1)[1])
    return out


def server_means_ms(before: dict, after: dict) -> dict:
    """구간 평균(ms) = (after_sum - before_sum) / (after_count - before_count)."""
    res = {}
    for key in SERVER_HISTS:
        n = after.get(key + "_count", 0) - before.get(key + "_count", 0)
        if n > 0:
            res[key] = (after[key + "_sum"] - before[key + "_sum"]) / n * 1e3
    return res


def check(r: dict, output_len: int) -> bool:
    """조건 검증: 출력이 정확히 output_len 토큰이고 길이 제한으로 끝났는가."""
    u = r["usage"] or {}
    return r["n_out"] == output_len and u.get("completion_tokens") == output_len and r["finish"] == "length"


async def run_single(client, args, rng) -> None:
    """요청을 1개씩 순서대로 보낸다 (구현 2단계와 같음)."""
    for i in range(args.n):
        r = await one_request(client, args.base, args.model, make_prompt(rng, args.input_len), args.output_len)
        itl = r["itl_ms"]
        print(f"[{i}] TTFT {r['ttft_ms']:7.2f} ms | TPOT {r['tpot_ms']:6.2f} ms | "
              f"ITL p50 {statistics.median(itl):6.2f} p99 {pct(itl, 99):6.2f} max {max(itl):6.2f} ms | "
              f"E2E {r['e2e_ms']:8.1f} ms | chunks {r['n_chunks']} tokens {r['n_out']} | "
              f"usage {r['usage']} | finish {r['finish']}")


async def burst_once(client, args, rng) -> tuple[float, list, int]:
    """서로 다른 프롬프트 B개를 한꺼번에 보내고 마지막 요청이 끝날 때까지의 시간(makespan)을 잰다.
    모드 A의 "배치 B개 generate() 1회"에 대응한다."""
    prompts = [make_prompt(rng, args.input_len) for _ in range(args.batch)]
    t0 = time.perf_counter()
    results = await asyncio.gather(
        *(one_request(client, args.base, args.model, p, args.output_len) for p in prompts),
        return_exceptions=True,          # 한 요청이 실패해도 나머지 결과는 받는다
    )
    makespan_ms = (time.perf_counter() - t0) * 1e3
    ok = [r for r in results if isinstance(r, dict) and check(r, args.output_len)]
    return makespan_ms, ok, len(results) - len(ok)


def latency_stats(reqs: list[dict]) -> dict:
    """요청별 결과 → 지연 백분위 + 평균(서버 /metrics와 비교용) + 덩어리당 토큰 수."""
    ttft = [r["ttft_ms"] for r in reqs]
    tpot = [r["tpot_ms"] for r in reqs]
    e2e = [r["e2e_ms"] for r in reqs]
    itl = [x for r in reqs for x in r["itl_ms"]]
    out = {"n_requests": len(reqs)}
    for name, xs in (("ttft", ttft), ("tpot", tpot), ("itl", itl), ("e2e", e2e)):
        for q in (50, 90, 95, 99):
            out[f"{name}_p{q}"] = pct(xs, q)
    out["ttft_mean"] = statistics.mean(ttft)
    out["tpot_mean"] = statistics.mean(tpot)
    # 1.0이면 덩어리마다 토큰 1개. 커지면 서버가 토큰을 묶어 보내는 중 (API 서버가 못 따라감)
    out["tok_per_chunk"] = sum(r["n_out"] for r in reqs) / sum(r["n_chunks"] for r in reqs)
    return out


def compact(r: dict, t_ref: float) -> dict:
    """JSON 원본에 남길 요청별 값 (ITL 전체 목록은 너무 커서 요약만)."""
    itl = r["itl_ms"]
    return {"t_send_s": round(r["t_send"] - t_ref, 4), "ttft_ms": round(r["ttft_ms"], 3),
            "tpot_ms": round(r["tpot_ms"], 4), "e2e_ms": round(r["e2e_ms"], 2),
            "n_out": r["n_out"], "n_chunks": r["n_chunks"],
            "itl_p50_ms": round(statistics.median(itl), 3), "itl_max_ms": round(max(itl), 3)}


async def run_burst(client, args, rng) -> tuple[dict, dict]:
    for i in range(args.warmup):        # 버리는 실행: 연결 수립, 첫 실행 경로 초기화
        await burst_once(client, args, rng)

    before = await scrape(client, args.base)
    epoch0 = time.time()                 # 서버 쪽 monitor 기록을 이 구간으로 자르기 위한 실제 시각
    cpu0, wall0 = time.process_time(), time.perf_counter()
    makespans, reqs, errors = [], [], 0
    for i in range(args.repeat):
        ms, ok, err = await burst_once(client, args, rng)
        makespans.append(ms)
        reqs.extend(ok)
        errors += err
    client_cpu = (time.process_time() - cpu0) / (time.perf_counter() - wall0) * 100
    epoch1 = time.time()
    after = await scrape(client, args.base)

    med = statistics.median(makespans)
    summary = {
        "load": args.batch, "errors": errors,
        "makespan_median": med, "makespan_p90": pct(makespans, 90),
        "makespan_min": min(makespans), "makespan_max": max(makespans),
        "cv": statistics.stdev(makespans) / statistics.mean(makespans) * 100 if len(makespans) > 1 else 0.0,
        "tok_s": args.batch * args.output_len / (med / 1e3),
        "req_s": args.batch / (med / 1e3),
    }
    if reqs:
        summary.update(latency_stats(reqs))
    summary.update(server_summary(before, after))
    summary["client_cpu_pct"] = client_cpu
    summary["window_start_epoch"], summary["window_end_epoch"] = epoch0, epoch1
    raw = {"makespans_ms": makespans, "requests": [compact(r, wall0) for r in reqs]}
    return summary, raw


LIMITS = httpx.Limits(max_connections=256, max_keepalive_connections=256)  # 동시 요청이 많아도 새 연결을 맺지 않도록
TIMEOUT = httpx.Timeout(300.0)
# 라우터 경유 측정(7-4): API 키는 인자가 아니라 환경 변수로 (명령줄·결과 파일에 남지 않게)
HEADERS = {"Authorization": f"Bearer {os.environ['LLM_API_KEY'].strip()}"} if os.environ.get("LLM_API_KEY") else {}


async def closed_group(args, n_workers: int, seed: int, W0: float, W1: float) -> dict:
    """작업자 n_workers개가 '보내고 → 끝나면 바로 다음'을 반복한다 (프로세스 하나 몫).

    W0, W1은 측정 구간 경계(epoch 초, time.time()). 프로세스마다 perf_counter의 기준점이 달라도
    되도록 epoch 시각을 받아 이 프로세스의 perf_counter로 바꿔 쓴다.
    """
    offset = time.perf_counter() - time.time()
    w0, w1 = W0 + offset, W1 + offset
    rng = random.Random(seed)            # 프로세스마다 다른 seed → 프롬프트가 겹치지 않음
    counted, all_results = [], []
    pending_counted = 0                  # 측정 구간에서 시작했지만 아직 안 끝난 요청 수
    errors = 0
    rejected = 0                         # 429 (라우터 과부하 보호·요청량 제한): 오류와 따로 셈 (E13)
    reasons = []                         # 오류 이유 (개수만 세면 서버 문제인지 검증 실패인지 알 수 없음, 7-5)
    marks = {}

    mix = parse_mix(args.output_mix)

    async def worker(client):
        nonlocal pending_counted, errors, rejected
        while True:
            now = time.perf_counter()
            if now > w1 and pending_counted == 0:
                return                                   # 측정 구간이 끝났고 꼬리도 다 끝남
            in_window = w0 <= now <= w1
            out_len = rng.choices([n for n, _ in mix], [w for _, w in mix])[0] if mix else args.output_len
            if in_window:
                pending_counted += 1
            try:
                r = await one_request(client, args.base, args.model,
                                      make_prompt(rng, args.input_len), out_len)
                all_results.append(r)
                if in_window:
                    if check(r, out_len):
                        counted.append(r)
                    else:
                        errors += 1
                        reasons.append(f"검증 실패: 받은 토큰 {r['n_out']}, usage {(r['usage'] or {}).get('completion_tokens')}, "
                                       f"finish {r['finish']}, 기대 {out_len}")
            except httpx.HTTPStatusError as e:
                if e.response.status_code == 429:
                    # 실제 클라이언트처럼 Retry-After만큼 기다렸다 다시 (안 기다리면 거절이 초당 수만 건 쏟아짐)
                    if in_window:
                        rejected += 1
                        pending_counted -= 1
                        in_window = False
                    await asyncio.sleep(float(e.response.headers.get("Retry-After", "1")))
                elif in_window:
                    errors += 1
                    reasons.append(f"HTTP {e.response.status_code}")
            except Exception as e:
                if in_window:
                    errors += 1
                    reasons.append(f"{type(e).__name__}: {e}"[:200])
            finally:
                if in_window:
                    pending_counted -= 1

    async def cpu_marker():
        """측정 구간 동안 이 프로세스가 쓴 CPU 시간 / 경과 시간."""
        await asyncio.sleep(max(0.0, w0 - time.perf_counter()))
        marks["cpu0"], marks["wall0"] = time.process_time(), time.perf_counter()
        await asyncio.sleep(max(0.0, w1 - time.perf_counter()))
        marks["cpu1"], marks["wall1"] = time.process_time(), time.perf_counter()

    async with httpx.AsyncClient(timeout=TIMEOUT, limits=LIMITS, headers=HEADERS) as client:
        await asyncio.gather(cpu_marker(), *(worker(client) for _ in range(n_workers)))

    # 처리량용: 구간 안에 도착한 토큰 (어느 요청 것이든). chunks는 커서 부모에게 넘기지 않는다
    tokens_in_win = sum(k for r in all_results for t, k in r["chunks"] if w0 <= t <= w1)
    slim = []
    for r in counted:
        r = {k: v for k, v in r.items() if k != "chunks"}
        r["t_send"] -= w0                # 측정 구간 시작 기준 상대 시각 (프로세스 간 비교 가능)
        slim.append(r)
    return {"counted": slim, "tokens_in_win": tokens_in_win, "errors": errors, "rejected": rejected, "reasons": reasons,
            "cpu_pct": (marks["cpu1"] - marks["cpu0"]) / (marks["wall1"] - marks["wall0"]) * 100,
            "end_epoch": time.time()}


def _closed_child(args, n_workers: int, seed: int, W0: float, W1: float) -> dict:
    """자식 프로세스 진입점 (최상위 함수여야 spawn 방식에서 pickle로 전달 가능)."""
    return asyncio.run(closed_group(args, n_workers, seed, W0, W1))


def split(n: int, parts: int) -> list[int]:
    """작업자 n개를 프로세스 parts개에 최대한 고르게 나눈다. 예: split(64, 3) = [22, 21, 21]"""
    return [n // parts + (1 if i < n % parts else 0) for i in range(parts)]


async def run_closed(client, args, rng) -> tuple[dict, dict]:
    """동시 요청 수 N을 계속 유지한다 (closed-loop).

    시간축:  |-- warmup_s --|======== measure_s ========|-- drain --|
                ramp-up        측정 구간 [W0, W1]            counted 요청이 끝날 때까지 부하 유지
    - 지연 통계: 측정 구간 안에서 '시작한' 요청만 (counted)
    - 처리량: 측정 구간 안에 '도착한' 토큰 수 / 구간 길이
    - --procs P: 작업자 N개를 프로세스 P개에 나눈다. 이벤트 루프 1개(코어 1개)가 클라이언트 병목이 되는 것을 막기 위함.
      drain은 프로세스별로 자기 counted가 끝날 때까지라서, 먼저 끝난 프로세스만큼 꼬리 부하가 약간 줄어든다 (drain은 1~2초).
    """
    N, P = args.concurrency, max(1, min(args.procs, args.concurrency))
    spawn_margin = 3.0 if P > 1 else 0.0           # 자식 프로세스 시작(import) 시간. warmup에 더해 둔다
    W0 = time.time() + spawn_margin + args.warmup_s
    W1 = W0 + args.measure_s
    seeds = [args.seed * 1000 + i for i in range(P)]

    async def server_marker():
        """구간 시작·끝에 서버 /metrics. 서버 평균은 '그 사이 끝난 요청' 기준이라 counted와 완전히 같지는 않다 (근사)."""
        await asyncio.sleep(max(0.0, W0 - time.time()))
        before = await scrape(client, args.base)
        await asyncio.sleep(max(0.0, W1 - time.time()))
        return before, await scrape(client, args.base)

    if P == 1:
        marker = asyncio.create_task(server_marker())
        groups = [await closed_group(args, N, seeds[0], W0, W1)]
    else:
        import concurrent.futures
        import multiprocessing
        loop = asyncio.get_running_loop()
        with concurrent.futures.ProcessPoolExecutor(max_workers=P, mp_context=multiprocessing.get_context("spawn")) as ex:
            futs = [loop.run_in_executor(ex, _closed_child, args, n, sd, W0, W1) for n, sd in zip(split(N, P), seeds)]
            marker = asyncio.create_task(server_marker())
            groups = await asyncio.gather(*futs)
    before, after = await marker

    counted = [r for g in groups for r in g["counted"]]
    cpus = [g["cpu_pct"] for g in groups]
    summary = {"load": N, "procs": P, "errors": sum(g["errors"] for g in groups),
               "rejected": sum(g.get("rejected", 0) for g in groups),
               "error_reasons": [x for g in groups for x in g.get("reasons", [])][:20],
               "tok_s": sum(g["tokens_in_win"] for g in groups) / args.measure_s,
               "req_s": len(counted) / args.measure_s,
               "drain_s": max(g["end_epoch"] for g in groups) - W1}
    if counted:
        summary.update(latency_stats(counted))
    if args.output_mix and counted:      # 길이별: 짧은 요청이 긴 요청 때문에 늦어지는지 (E12)
        summary["by_len"] = {n: latency_stats([r for r in counted if r["n_out"] == n])
                             for n in sorted({r["n_out"] for r in counted})}
    summary.update(server_summary(before, after))
    summary["client_cpu_pct"] = max(cpus)           # 가장 바쁜 프로세스 기준 (병목 판단)
    summary["client_cpu_pcts"] = cpus
    summary["window_start_epoch"], summary["window_end_epoch"] = W0, W1   # 서버 monitor 기록과 맞추는 기준
    raw = {"requests": [compact(r, 0.0) for r in counted]}
    return summary, raw


def server_summary(before: dict, after: dict) -> dict:
    sm = server_means_ms(before, after)
    return {f"server_{k}_mean": sm.get(k) for k in SERVER_HISTS}


def print_summary(args, s: dict) -> None:
    nan = float("nan")
    g = lambda k: s.get(k) if s.get(k) is not None else nan
    if args.mode == "burst":
        print(f"burst B={s['load']} warmup={args.warmup} repeat={args.repeat} | errors {s['errors']}")
        print(f"  makespan median {s['makespan_median']:8.1f} p90 {s['makespan_p90']:8.1f} "
              f"min {s['makespan_min']:8.1f} max {s['makespan_max']:8.1f} ms | CV {s['cv']:.1f}%")
    else:
        print(f"closed N={s['load']} procs {s['procs']} warmup {args.warmup_s:.0f}s measure {args.measure_s:.0f}s "
              f"(drain {s['drain_s']:.1f}s) | errors {s['errors']} | rejected(429) {s.get('rejected', 0)}")
    print(f"  처리량 {s['tok_s']:,.0f} tok/s | {s['req_s']:.2f} req/s | 요청 {s.get('n_requests', 0)}개")
    if not s.get("n_requests"):
        return
    for name, unit in (("ttft", "ms"), ("tpot", "ms"), ("itl", "ms"), ("e2e", "ms")):
        print(f"  {name.upper():4} p50 {s[name + '_p50']:8.2f} p90 {s[name + '_p90']:8.2f} p95 {s[name + '_p95']:8.2f} p99 {s[name + '_p99']:8.2f} {unit}")
    for n, b in (s.get("by_len") or {}).items():
        print(f"  [출력 {n}토큰] {b['n_requests']}개 | TTFT p50 {b['ttft_p50']:.1f} p95 {b['ttft_p95']:.1f} p99 {b['ttft_p99']:.1f} | "
              f"E2E p50 {b['e2e_p50']:.1f} p95 {b['e2e_p95']:.1f} p99 {b['e2e_p99']:.1f} ms")
    print(f"  [평균 비교] TTFT client {s['ttft_mean']:7.2f} | server {g('server_ttft_mean'):7.2f} "
          f"(queue {g('server_queue_mean'):.2f}, prefill {g('server_prefill_mean'):.2f}, render {g('server_render_mean'):.2f}) ms")
    print(f"  [평균 비교] TPOT client {s['tpot_mean']:7.2f} | server {g('server_tpot_mean'):7.2f} ms")
    cpus = s.get("client_cpu_pcts") or [s["client_cpu_pct"]]
    print(f"  덩어리당 토큰 {s['tok_per_chunk']:.3f} | 클라이언트 CPU 최대 {s['client_cpu_pct']:.0f}% "
          f"(프로세스별 {', '.join(f'{c:.0f}' for c in cpus)}, 코어 1개 = 100%)")


# ---------- 메타데이터 ----------

def cpu_name() -> str:
    try:
        with open("/proc/cpuinfo", encoding="utf-8") as f:
            for line in f:
                if line.startswith("model name"):
                    return line.split(":", 1)[1].strip()
    except FileNotFoundError:
        pass
    return platform.processor()


def ec2_instance_type():
    """IMDSv2로 인스턴스 타입 조회 (hf_generate.py와 같은 방식). 토큰은 출력·저장하지 않는다."""
    base = "http://169.254.169.254/latest"
    try:
        req = urllib.request.Request(f"{base}/api/token", method="PUT",
                                     headers={"X-aws-ec2-metadata-token-ttl-seconds": "60"})
        token = urllib.request.urlopen(req, timeout=0.5).read().decode()
        req = urllib.request.Request(f"{base}/meta-data/instance-type",
                                     headers={"X-aws-ec2-metadata-token": token})
        return urllib.request.urlopen(req, timeout=0.5).read().decode()
    except Exception:
        return None   # 로컬이면 실패가 정상


async def collect_meta(client, args) -> dict:
    version = (await client.get(f"{args.base}/version")).json().get("version")
    models = (await client.get(f"{args.base}/v1/models")).json()["data"]
    served = next((m for m in models if m["id"] == args.model), {})
    server = {"vllm": version, "max_model_len": served.get("max_model_len")}
    if args.server_meta:   # GPU 서버에서 따로 모은 정보 (GPU, 드라이버, 인스턴스, 어텐션 백엔드, 서버 인자)
        server.update(json.loads(Path(args.server_meta).read_text(encoding="utf-8")))
    return {
        "timestamp_utc": datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ"),
        "client": {"instance_type": ec2_instance_type(), "cpu": cpu_name(), "cpu_count": os.cpu_count(),
                   "python": platform.python_version(), "httpx": httpx.__version__, "os": platform.platform()},
        "server": server,
    }


# ---------- 저장 ----------

CSV_KEYS = ["timestamp_utc", "server_label", "vllm", "model", "mode", "load", "n_requests", "errors",
            "tok_s", "req_s", "makespan_median", "cv",
            "ttft_p50", "ttft_p90", "ttft_p99", "tpot_p50", "tpot_p90", "tpot_p99",
            "itl_p50", "itl_p99", "e2e_p50", "e2e_p99", "procs",
            "ttft_mean", "server_ttft_mean", "server_queue_mean", "server_prefill_mean",
            "tpot_mean", "server_tpot_mean", "tok_per_chunk", "client_cpu_pct", "file"]


def save(args, meta, summary, raw) -> Path:
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    tag = f"vllm_{args.model.split('/')[-1]}_{args.mode}{summary['load']}_{meta['timestamp_utc']}"
    record = {"meta": meta, "config": vars(args), "summary": summary, **raw}
    (out_dir / f"{tag}.json").write_text(json.dumps(record, indent=1), encoding="utf-8")

    flat = {**summary, "timestamp_utc": meta["timestamp_utc"], "server_label": args.server_label,
            "vllm": meta["server"]["vllm"], "model": args.model, "mode": args.mode, "file": f"{tag}.json"}
    row = {k: (round(v, 3) if isinstance(v, float) else v) for k, v in ((k, flat.get(k)) for k in CSV_KEYS)}
    csv_path = out_dir / "vllm_summary.csv"
    if csv_path.exists():
        # 열 구성이 바뀌었으면 기존 파일을 옆으로 옮기고 새로 시작 (원본 JSON에서 언제든 재생성 가능)
        with csv_path.open(encoding="utf-8") as f:
            header = f.readline().strip().split(",")
        if header != CSV_KEYS:
            csv_path.rename(out_dir / f"vllm_summary_old_{meta['timestamp_utc']}.csv")
    is_new = not csv_path.exists()
    with csv_path.open("a", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=CSV_KEYS)
        if is_new:
            w.writeheader()
        w.writerow(row)
    return out_dir / f"{tag}.json"


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://localhost:8000")
    ap.add_argument("--model", required=True)
    ap.add_argument("--mode", choices=["single", "burst", "closed"], default="single")
    ap.add_argument("--input-len", type=int, default=128)
    ap.add_argument("--output-len", type=int, default=128)
    ap.add_argument("--output-mix", default=None, help="closed: 출력 길이 섞기, 예: 16:0.8,120:0.2 (--output-len 대신)")
    ap.add_argument("--n", type=int, default=5, help="single: 순서대로 보낼 요청 수")
    ap.add_argument("--batch", type=int, default=1, help="burst: 한꺼번에 보낼 요청 수 B")
    ap.add_argument("--warmup", type=int, default=5, help="burst: 버리는 반복 수 (모드 A와 같음)")
    ap.add_argument("--repeat", type=int, default=30, help="burst: 측정 반복 수 (모드 A와 같음)")
    ap.add_argument("--concurrency", type=int, default=1, help="closed: 유지할 동시 요청 수 N")
    ap.add_argument("--warmup-s", type=float, default=10, help="closed: 집계하지 않는 시작 구간(초)")
    ap.add_argument("--measure-s", type=float, default=60, help="closed: 측정 구간 길이(초)")
    ap.add_argument("--procs", type=int, default=1, help="closed: 클라이언트 프로세스 수 (작업자 N개를 나눠 맡음)")
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--out-dir", default="results/raw")
    ap.add_argument("--server-label", default=None, help="결과 구분용 이름 (예: g6.xlarge, local-4060)")
    ap.add_argument("--server-meta", default=None, help="GPU 서버에서 모은 메타데이터 JSON 파일")
    ap.add_argument("--no-save", action="store_true")
    args = ap.parse_args()

    rng = random.Random(args.seed)
    async with httpx.AsyncClient(timeout=TIMEOUT, limits=LIMITS, headers=HEADERS) as client:
        waited = await wait_ready(client, args.base, args.model)
        print(f"ready (waited {waited:.1f}s)")
        if args.mode == "single":
            await run_single(client, args, rng)
            return
        meta = await collect_meta(client, args)
        summary, raw = await (run_burst if args.mode == "burst" else run_closed)(client, args, rng)
        print_summary(args, summary)
        if summary["errors"]:
            print(f"WARNING: errors {summary['errors']} {summary.get('error_reasons', [])}")
        if args.mode == "burst" and summary["cv"] > 10:
            print(f"WARNING: CV {summary['cv']:.1f}% > 10%")
        if summary.get("client_cpu_pct", 0) > 80:
            print("WARNING: 클라이언트 CPU > 80% → 클라이언트가 병목일 수 있음")
        if not args.no_save:
            print(f"saved: {save(args, meta, summary, raw)}")


if __name__ == "__main__":
    asyncio.run(main())
