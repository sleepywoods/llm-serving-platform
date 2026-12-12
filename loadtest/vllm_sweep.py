"""모드 B 스윕 (클라이언트 인스턴스에서 실행): 모델 하나에 대해 burst B와 closed N 조건을 차례로 측정.

조건마다 vllm_client.py를 **별도 프로세스**로 실행한다 (sweep.py와 같은 이유: 한 조건의 실패·상태가
다음 조건에 번지지 않게). 서버(모델)는 GPU 호스트에서 serve_vllm.sh로 미리 띄워 둔다.

  python loadtest/vllm_sweep.py --model skmbkang/tinystories-gpt2-30m-sft \
      --base http://<GPU 사설 IP>:8000 --server-label g6.xlarge --server-meta results/raw/server_meta_tinystories-gpt2-30m-sft.json
  python loadtest/vllm_sweep.py --model ... --dry-run      # 계획과 예상 시간만
"""
import argparse
import datetime
import json
import math
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
PER_PROC = 16   # 클라이언트 프로세스 하나가 맡을 동시 요청 수 (로컬 검증: 16개에 CPU 약 40%)


def parse_args():
    p = argparse.ArgumentParser()
    p.add_argument("--model", required=True)
    p.add_argument("--base", default="http://localhost:8000")
    p.add_argument("--bursts", nargs="*", type=int, default=[1, 8, 32])
    p.add_argument("--concurrency", nargs="*", type=int, default=[1, 4, 8, 16, 32, 64])
    p.add_argument("--warmup-s", type=float, default=10)
    p.add_argument("--measure-s", type=float, default=60)
    p.add_argument("--server-label", default=None)
    p.add_argument("--server-meta", default=None)
    p.add_argument("--out-dir", default="results/raw")
    p.add_argument("--input-len", type=int, default=128, help="7-3 길이 시나리오: 512")
    p.add_argument("--output-len", type=int, default=128, help="7-3 길이 시나리오: 256")
    p.add_argument("--dry-run", action="store_true")
    return p.parse_args()


def build_plan(args):
    plan = [("burst", b, ["--mode", "burst", "--batch", str(b)]) for b in args.bursts]
    for n in args.concurrency:
        procs = max(1, math.ceil(n / PER_PROC))
        plan.append(("closed", n, ["--mode", "closed", "--concurrency", str(n), "--procs", str(procs),
                                   "--warmup-s", str(args.warmup_s), "--measure-s", str(args.measure_s)]))
    return plan


def main():
    args = parse_args()
    plan = build_plan(args)
    closed_s = len(args.concurrency) * (args.warmup_s + args.measure_s + 5)
    print(f"{len(plan)} conditions: " + ", ".join(f"{m}{l}" for m, l, _ in plan))
    print(f"예상: closed 약 {closed_s / 60:.0f}분 + burst (모델 크기에 따라 1~5분)")
    if args.dry_run:
        return

    common = ["--model", args.model, "--base", args.base, "--out-dir", args.out_dir,
              "--input-len", str(args.input_len), "--output-len", str(args.output_len)]
    if args.server_label:
        common += ["--server-label", args.server_label]
    if args.server_meta:
        common += ["--server-meta", args.server_meta]

    ts = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    log_path = Path(args.out_dir) / f"vllm_sweep_{Path(args.model).name}_{ts}.jsonl"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    t_all = time.time()
    for i, (mode, load, extra) in enumerate(plan, 1):
        print(f"\n[{i}/{len(plan)}] {mode} {load}", flush=True)
        t0 = time.time()
        rc = subprocess.run([sys.executable, str(HERE / "vllm_client.py"), *common, *extra]).returncode
        rec = {"model": args.model, "mode": mode, "load": load, "rc": rc, "elapsed_s": round(time.time() - t0, 1)}
        with log_path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(rec) + "\n")
        if rc != 0:
            print(f"WARNING: {mode} {load} failed (rc={rc}), 다음 조건으로 진행")
    print(f"\ndone in {(time.time() - t_all) / 60:.1f} min, log: {log_path}")


if __name__ == "__main__":
    main()
