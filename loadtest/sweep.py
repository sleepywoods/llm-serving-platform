"""여러 측정 조건(모델 × 배치)을 차례로 실행하는 스윕.

조건마다 hf_generate.py를 **별도 프로세스**로 실행한다.
- 격리: 조건이 끝날 때마다 프로세스가 종료되어 GPU 메모리가 완전히 반환된다.
- 장애 분리: 한 조건이 OOM 등으로 실패해도 나머지 조건은 계속 진행한다.
- 같은 출발점: 매 조건이 새 프로세스라 이전 조건의 캐시나 상태가 남지 않는다.
  (모델을 매번 다시 로드하는 비용이 들지만, 가중치는 HF 캐시에서 읽으므로 다운로드는 처음 한 번뿐)

사용 예:
  python loadtest/sweep.py --dry-run
  python loadtest/sweep.py --models sft30m gpt2-medium --batches 1 8 --warmup 2 --repeat 5
  (이 스크립트가 모르는 인자 --warmup, --repeat 등은 hf_generate.py로 그대로 전달된다)
"""
import argparse
import datetime
import json
import random
import subprocess
import sys
import time
from pathlib import Path

MODELS = {
    "sft30m": "skmbkang/tinystories-gpt2-30m-sft",
    "gpt2-medium": "openai-community/gpt2-medium",
    "gpt2-xl": "openai-community/gpt2-xl",
    "qwen2.5-1.5b": "Qwen/Qwen2.5-1.5B",
}
HERE = Path(__file__).resolve().parent


def parse_args():
    p = argparse.ArgumentParser()
    p.add_argument("--models", nargs="+", default=list(MODELS), choices=list(MODELS))
    p.add_argument("--batches", nargs="+", type=int, default=[1, 8, 32])
    p.add_argument("--rounds", type=int, default=1)   # 전체 조건을 몇 바퀴 돌지
    p.add_argument("--seed", type=int, default=0)     # 순서 섞기 재현용
    p.add_argument("--out-dir", default="results/raw")
    p.add_argument("--dry-run", action="store_true")  # 실행 계획만 출력
    return p.parse_known_args()   # (스윕 인자, hf_generate.py로 넘길 나머지 인자)


def build_plan(models, batches, rounds, seed):
    """라운드마다 조건 순서를 섞는다.

    순서를 고정하면 시간에 따른 환경 변화(클럭, 발열, 이웃 부하)가 특정 조건에만
    몰린다. 섞으면 그 영향이 조건들에 고르게 퍼진다 (관찰자 효과 실험에서 배운 것).
    """
    rng = random.Random(seed)
    plan = []
    for r in range(rounds):
        conds = [(m, b) for m in models for b in batches]
        rng.shuffle(conds)
        plan += [(r, m, b) for m, b in conds]
    return plan


def main():
    args, passthrough = parse_args()
    plan = build_plan(args.models, args.batches, args.rounds, args.seed)

    print(f"plan: {len(plan)} conditions, passthrough args: {passthrough or '(none)'}")
    for i, (r, m, b) in enumerate(plan, 1):
        print(f"  {i:2d}. round {r}  {m:13s} b{b}")
    if args.dry_run:
        return

    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    # JSON Lines: 조건이 끝날 때마다 한 줄씩 추가 → 스윕이 중간에 끊겨도 끝난 조건의 기록은 남음
    log_path = out_dir / f"sweep_{stamp}.jsonl"

    failed = []
    t_sweep = time.time()
    for i, (r, m, b) in enumerate(plan, 1):
        cmd = [sys.executable, str(HERE / "hf_generate.py"),
               "--model", MODELS[m], "--batch", str(b), "--out-dir", args.out_dir, *passthrough]
        print(f"\n===== [{i}/{len(plan)}] round {r}  {m} b{b} =====", flush=True)
        t0 = time.time()
        proc = subprocess.run(cmd)   # 자식 출력은 그대로 터미널에 보임
        entry = {"i": i, "round": r, "model": MODELS[m], "batch": b,
                 "returncode": proc.returncode, "elapsed_s": round(time.time() - t0, 1)}
        with log_path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(entry) + "\n")
        if proc.returncode != 0:
            failed.append(f"{m} b{b} (round {r})")
            print(f"!!! FAILED: {m} b{b}, returncode {proc.returncode}", flush=True)

    total_min = (time.time() - t_sweep) / 60
    print(f"\nsweep done: {len(plan) - len(failed)}/{len(plan)} ok, {total_min:.1f} min, log: {log_path}")
    if failed:
        print("failed:", ", ".join(failed))
        sys.exit(1)   # 실패가 있으면 0이 아닌 코드로 종료 → 자동화에서 실패를 감지할 수 있음


if __name__ == "__main__":
    main()
