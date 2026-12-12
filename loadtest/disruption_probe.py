"""E6(레디니스)·E7(정상 종료) 측정: 일정한 부하를 유지하는 동안 서버 쪽 사건(재시작, 종료, 등록 해제)을 일으키고
요청 하나하나의 결과를 시각과 함께 기록한다.

7-2의 vllm_client.py는 "얼마나 빠른가"(정상 상태)를 재고, 이 도구는 "사건이 생겼을 때 몇 개가 실패하는가"를 잰다.
  - 부하: 동시 N개 스트리밍 요청을 계속 유지 (closed loop, vllm_client.one_request 재사용)
  - 사건: --event-at 초에 --event-cmd를 실행 (예: docker stop, ssh로 원격 재시작, terraform apply로 등록 해제)
  - 결과: 요청마다 (보낸 시각, 끝난 시각, 결과, 받은 토큰 수). 실패는 종류별로 나눈다
      ok          : max_tokens까지 다 받음
      truncated   : 200으로 시작했지만 토큰을 덜 받고 끝남 (서버가 진행 중 요청을 중단)
      http_<코드> : 오류 응답 (ALB의 502/503, 서버의 503 등)
      <예외 이름> : 연결 거부·끊김 등 (ConnectError, RemoteProtocolError, ReadError ...)
  - 요약: 사건 시점에 "진행 중이던 요청"과 "사건 뒤에 새로 보낸 요청"의 결과를 따로 센다
      E7의 핵심 지표 = 진행 중이던 요청의 실패 수, E6의 핵심 지표 = 준비 전 구간에 보낸 요청의 실패 수

사용 예 (로컬): python loadtest/disruption_probe.py --base http://localhost:8000 \\
                 --model skmbkang/tinystories-gpt2-30m-sft --concurrency 16 --duration 60 \\
                 --event-at 20 --event-cmd "docker stop -t 30 vllm" --out results/raw/e7_local.json
"""
import argparse
import asyncio
import json
import random
import shlex
import subprocess
import time
from collections import Counter
from pathlib import Path

import httpx

from vllm_client import make_prompt, one_request

LIMITS = httpx.Limits(max_connections=1024, max_keepalive_connections=1024)
TIMEOUT = httpx.Timeout(connect=5.0, read=60.0, write=10.0, pool=10.0)


def classify(r: dict, max_tokens: int) -> str:
    return "ok" if r["n_out"] >= max_tokens else "truncated"


async def run(args) -> dict:
    rng = random.Random(args.seed)
    t0 = time.perf_counter()
    epoch0 = time.time()
    end = t0 + args.duration
    records = []
    event = {}

    async def worker(client):
        while time.perf_counter() < end:
            t_send = time.perf_counter()
            rec = {"t_send": t_send - t0}
            try:
                r = await one_request(client, args.base, args.model,
                                      make_prompt(rng, args.input_len), args.output_len)
                rec.update(result=classify(r, args.output_len), n_out=r["n_out"], finish=r["finish"])
            except httpx.HTTPStatusError as e:
                rec.update(result=f"http_{e.response.status_code}", n_out=0)
            except KeyError:        # 스트림 안에 choices 대신 오류 객체가 옴 (서버가 종료 중에 받은 요청을 중단)
                rec.update(result="stream_error", n_out=None)
            except Exception as e:  # 연결 거부, 스트림 도중 끊김, 타임아웃 등
                rec.update(result=type(e).__name__, n_out=None)
            rec["t_end"] = time.perf_counter() - t0
            records.append(rec)
            if rec["result"] != "ok":
                await asyncio.sleep(args.retry_sleep)   # 실패가 바로 반복되며 루프가 폭주하지 않게

    async def trigger():
        if not args.event_cmd:
            return
        await asyncio.sleep(args.event_at)
        event["t_start"] = time.perf_counter() - t0
        # 명령이 끝날 때까지 기다리되 부하 루프는 막지 않는다 (docker stop은 최대 -t초 걸림)
        proc = await asyncio.create_subprocess_exec(*shlex.split(args.event_cmd),
                                                    stdout=asyncio.subprocess.PIPE,
                                                    stderr=asyncio.subprocess.STDOUT)
        out, _ = await proc.communicate()
        event.update(t_end=time.perf_counter() - t0, rc=proc.returncode,
                     output=out.decode(errors="replace")[-500:])

    async with httpx.AsyncClient(timeout=TIMEOUT, limits=LIMITS) as client:
        await asyncio.gather(trigger(), *(worker(client) for _ in range(args.concurrency)))

    return {"epoch0": epoch0, "event": event, "records": sorted(records, key=lambda r: r["t_send"])}


def summarize(data: dict, bin_s: float) -> dict:
    recs, ev = data["records"], data["event"]
    s = {"total": dict(Counter(r["result"] for r in recs))}
    if ev:
        te = ev["t_start"]
        inflight = [r for r in recs if r["t_send"] < te < r["t_end"]]
        after = [r for r in recs if r["t_send"] >= te]
        s["inflight_at_event"] = dict(Counter(r["result"] for r in inflight))
        s["sent_after_event"] = dict(Counter(r["result"] for r in after))
        fails = [r for r in after if r["result"] != "ok"]
        oks = [r for r in after if r["result"] == "ok"]
        # 사건 뒤 마지막 실패 → 첫 성공: 서비스가 다시 정상 응답하기까지 걸린 시간 (E6 재시작 실험용)
        s["last_fail_after_event_s"] = round(max(r["t_end"] for r in fails) - te, 2) if fails else None
        s["first_ok_sent_after_event_s"] = round(min(r["t_send"] for r in oks) - te, 2) if oks else None
    # 초 단위 시간표: 언제 실패가 몰렸는지 (끝난 시각 기준)
    bins = {}
    for r in recs:
        b = int(r["t_end"] // bin_s)
        bins.setdefault(b, Counter())[("ok" if r["result"] == "ok" else "fail")] += 1
    s["timeline"] = [{"t": b * bin_s, "ok": c["ok"], "fail": c["fail"]} for b, c in sorted(bins.items())]
    return s


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", required=True)
    ap.add_argument("--model", required=True)
    ap.add_argument("--concurrency", type=int, default=16)
    ap.add_argument("--duration", type=float, default=60, help="부하를 유지하는 시간(초)")
    ap.add_argument("--event-at", type=float, default=20, help="사건 명령을 실행할 시각(초)")
    ap.add_argument("--event-cmd", default="", help="사건 명령. 비우면 사건 없이 기준선만 잰다")
    ap.add_argument("--input-len", type=int, default=128)
    ap.add_argument("--output-len", type=int, default=128)
    ap.add_argument("--retry-sleep", type=float, default=0.2)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--bin-s", type=float, default=2.0)
    ap.add_argument("--label", default="", help="결과 파일에 남길 조건 설명")
    ap.add_argument("--out", required=True)
    args = ap.parse_args()

    data = asyncio.run(run(args))
    summary = summarize(data, args.bin_s)
    out = {"config": vars(args), "summary": summary, **data}
    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    Path(args.out).write_text(json.dumps(out, indent=1), encoding="utf-8")

    print(f"[{args.label}] total {summary['total']}")
    if data["event"]:
        ev = data["event"]
        print(f"event at {ev['t_start']:.1f}s → cmd done at {ev.get('t_end', float('nan')):.1f}s (rc {ev.get('rc')})")
        print(f"  진행 중이던 요청: {summary['inflight_at_event']}")
        print(f"  사건 뒤 보낸 요청: {summary['sent_after_event']}")
        print(f"  사건 뒤 마지막 실패 +{summary['last_fail_after_event_s']}s, 첫 성공 요청 전송 +{summary['first_ok_sent_after_event_s']}s")
    print(f"saved {args.out}")


if __name__ == "__main__":
    main()
