import argparse
import csv
import datetime
import json
import os
import platform
import statistics
import subprocess
import threading
import time
import urllib.request
from pathlib import Path

import sys

import torch
import transformers
from packaging.version import Version   # transformers의 의존성이라 별도 설치 불필요
from transformers import AutoConfig, AutoModelForCausalLM


def parse_args():
    p = argparse.ArgumentParser()
    p.add_argument("--model", default="skmbkang/tinystories-gpt2-30m-sft")
    p.add_argument("--batch", type=int, default=1)
    p.add_argument("--seq-len", type=int, default=128)
    p.add_argument("--new-tokens", type=int, default=128)
    p.add_argument("--warmup", type=int, default=5)
    p.add_argument("--repeat", type=int, default=30)
    p.add_argument("--out-dir", default="results/raw")
    p.add_argument("--gpu-sample-ms", type=int, default=500)   # 0이면 GPU 샘플링 끔
    return p.parse_args()


def load_model(name):
    # 정밀도 인자 이름이 버전마다 다름: 최신은 dtype, 4.45.1 등 이전 버전은 torch_dtype.
    # 이전 버전에 dtype을 넘기면 에러 없이 무시되어 fp32로 올라갈 수 있으므로 아래에서 직접 확인한다.
    # (기준 4.56은 dtype이 도입된 버전으로 알고 있으나 확인 필요 → 틀려도 assert가 잡아냄)
    key = "dtype" if Version(transformers.__version__) >= Version("4.56") else "torch_dtype"
    model = AutoModelForCausalLM.from_pretrained(
        name, attn_implementation="eager", **{key: torch.float16}
    )
    model = model.cuda().eval()
    actual = next(model.parameters()).dtype
    assert actual == torch.float16, f"expected float16 weights, got {actual} (transformers {transformers.__version__})"
    return model


def make_inputs(vocab, batch, seq_len, seed=0):
    g = torch.Generator(device="cuda").manual_seed(seed)   # 매번 같은 입력 → 재현 가능
    input_ids = torch.randint(0, vocab, (batch, seq_len), device="cuda", generator=g)  # (B, T)
    attention_mask = torch.ones_like(input_ids)                                         # (B, T)
    return input_ids, attention_mask


def run_once(model, input_ids, attention_mask, new_tokens, pad_id):
    torch.cuda.synchronize()
    t0 = time.perf_counter()
    with torch.inference_mode():
        out = model.generate(
            input_ids=input_ids, attention_mask=attention_mask,
            max_new_tokens=new_tokens, min_new_tokens=new_tokens,
            do_sample=False, use_cache=True, pad_token_id=pad_id,
        )  # (B, T + new_tokens)
    torch.cuda.synchronize()
    return (time.perf_counter() - t0) * 1000, tuple(out.shape)


def summarize(times):
    mean = statistics.mean(times)
    return {
        "median": statistics.median(times),
        "p90": statistics.quantiles(times, n=10)[-1],   # 10등분 경계 중 마지막 = 90번째 백분위
        "min": min(times),
        "max": max(times),
        "cv": statistics.stdev(times) / mean * 100,
    }


# ---------- 측정 중 GPU 상태 샘플링 ----------

def _num(x):
    try:
        return float(x)
    except ValueError:
        return None   # "[N/A]" 같은 값


class GpuSampler:
    """측정하는 동안 nvidia-smi 프로세스 1개를 띄워 두고, 읽기 스레드가 출력을 모은다.

    nvidia-smi를 매번 새로 실행하지 않는 이유: 프로세스 생성 비용이 CPU를 써서
    CPU 병목 측정값을 흔든다(관찰자 효과). 읽기 스레드는 한 줄 파싱만 한다(GIL 경쟁 최소화).
    """
    FIELDS = "timestamp,clocks.sm,utilization.gpu,power.draw,temperature.gpu,clocks_event_reasons.active"
    SUMMARY_KEYS = ("gpu_samples", "gpu_sm_mhz_median", "gpu_util_mean", "gpu_idle_frac")

    def __init__(self, interval_ms):
        self.interval_ms = interval_ms
        self.samples = []

    def __enter__(self):
        if self.interval_ms <= 0:
            return self
        cmd = ["nvidia-smi", f"--query-gpu={self.FIELDS}",
               "--format=csv,noheader,nounits", "-lms", str(self.interval_ms)]
        self.proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, text=True)
        self.thread = threading.Thread(target=self._read, daemon=True)
        self.thread.start()
        return self

    def _read(self):
        for line in self.proc.stdout:   # 한 줄이 올 때까지 대기 (대기 중에는 GIL을 놓음)
            parts = [x.strip() for x in line.split(",")]
            if len(parts) != 6:
                continue
            ts, sm, util, power, temp, reason = parts
            try:
                # nvidia-smi가 찍은 로컬 시각 → epoch 초 (time.time()과 같은 기준).
                # 읽은 시각을 쓰지 않는 이유: 파이프 버퍼 때문에 줄이 몰려서 도착할 수 있음
                t = datetime.datetime.strptime(ts, "%Y/%m/%d %H:%M:%S.%f").timestamp()
            except ValueError:
                t = None
            self.samples.append({"t": t, "sm_mhz": _num(sm), "util_pct": _num(util),
                                 "power_w": _num(power), "temp_c": _num(temp), "reason": reason})

    def __exit__(self, *exc):
        # 예외가 나도 실행됨 → nvidia-smi 프로세스가 남지 않음
        if self.interval_ms > 0:
            self.proc.terminate()
            self.proc.wait()
            self.thread.join(timeout=2)

    def summary(self):
        out = dict.fromkeys(self.SUMMARY_KEYS)   # 샘플링을 꺼도 CSV 열 구성은 같게
        if not self.samples:
            return out
        sm = [s["sm_mhz"] for s in self.samples if s["sm_mhz"] is not None]
        util = [s["util_pct"] for s in self.samples if s["util_pct"] is not None]
        reasons = [s["reason"] for s in self.samples if s["reason"].startswith("0x")]
        idle = sum(1 for r in reasons if int(r, 16) & 0x1)   # 여러 비트가 함께 켜질 수 있어 AND로 검사
        out.update({
            "gpu_samples": len(self.samples),
            "gpu_sm_mhz_median": statistics.median(sm) if sm else None,
            "gpu_util_mean": statistics.mean(util) if util else None,
            "gpu_idle_frac": idle / len(reasons) if reasons else None,
        })
        return out


# ---------- 메타데이터 ----------

def cpu_name():
    # Linux(EC2): /proc/cpuinfo의 model name, Windows: platform.processor()로 대체
    try:
        with open("/proc/cpuinfo", encoding="utf-8") as f:
            for line in f:
                if line.startswith("model name"):
                    return line.split(":", 1)[1].strip()
    except FileNotFoundError:
        pass
    return platform.processor()


def ec2_instance_type():
    """IMDSv2로 인스턴스 타입 조회. (값, 실패 이유)를 반환. 토큰은 출력·저장하지 않는다."""
    base = "http://169.254.169.254/latest"
    try:
        req = urllib.request.Request(f"{base}/api/token", method="PUT",
                                     headers={"X-aws-ec2-metadata-token-ttl-seconds": "60"})
        token = urllib.request.urlopen(req, timeout=0.5).read().decode()
        req = urllib.request.Request(f"{base}/meta-data/instance-type",
                                     headers={"X-aws-ec2-metadata-token": token})
        return urllib.request.urlopen(req, timeout=0.5).read().decode(), None
    except Exception as e:
        return None, f"{type(e).__name__}: {e}"   # 로컬이면 실패가 정상


def gpu_info():
    out = subprocess.run(
        ["nvidia-smi", "--query-gpu=name,driver_version", "--format=csv,noheader"],
        capture_output=True, text=True, check=True,
    ).stdout
    name, driver = [x.strip() for x in out.strip().splitlines()[0].split(",")]
    return name, driver


def collect_meta():
    gpu, driver = gpu_info()
    itype, itype_err = ec2_instance_type()
    return {
        "timestamp_utc": datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ"),
        "instance_type": itype,
        "instance_type_error": itype_err,
        "cpu": cpu_name(),
        "cpu_count": os.cpu_count(),
        "gpu": gpu,
        "driver": driver,
        "torch": torch.__version__,
        "cuda": torch.version.cuda,
        "transformers": transformers.__version__,
        "python": platform.python_version(),
        "os": platform.platform(),
    }


# ---------- 저장 ----------

def save_results(args, meta, warm, times, run_t0, gpu_samples, summary):
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    tag = f"{args.model.split('/')[-1]}_b{args.batch}_{meta['timestamp_utc']}"

    record = {"meta": meta, "config": vars(args),
              "warmup_ms": warm, "runs_ms": times, "run_t0": run_t0,
              "gpu_samples": gpu_samples, "summary": summary}
    (out_dir / f"{tag}.json").write_text(json.dumps(record, indent=2), encoding="utf-8")

    row = {"timestamp_utc": meta["timestamp_utc"], "instance_type": meta["instance_type"],
           "gpu": meta["gpu"], "transformers": meta["transformers"],
           "model": args.model, "batch": args.batch,
           **{k: (round(v, 2) if isinstance(v, float) else v) for k, v in summary.items()},
           "file": f"{tag}.json"}
    csv_path = out_dir / "summary.csv"
    if csv_path.exists():
        # 열 구성이 바뀌었으면 기존 파일을 옆으로 옮기고 새로 시작 (원본 JSON에서 언제든 재생성 가능)
        with csv_path.open(encoding="utf-8") as f:
            header = f.readline().strip().split(",")
        if header != list(row):
            csv_path.rename(out_dir / f"summary_old_{meta['timestamp_utc']}.csv")
    is_new = not csv_path.exists()
    with csv_path.open("a", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(row))
        if is_new:
            w.writeheader()   # 파일이 처음 생길 때만 헤더
        w.writerow(row)
    return out_dir / f"{tag}.json"


def check_length(args):
    """입력 + 생성 길이가 모델의 최대 위치 수를 넘으면 모델을 올리기 전에 바로 실패한다(fail fast).

    넘긴 채로 실행하면 위치 임베딩 조회가 범위를 벗어나 CUDA device-side assert가 대량으로
    찍히고, 원인과 무관한 위치에서 에러가 보고된다(CUDA 에러는 비동기로 보고됨).
    """
    config = AutoConfig.from_pretrained(args.model)   # 가중치 없이 config.json만 받음
    max_pos = getattr(config, "max_position_embeddings", None)   # gpt2는 n_positions의 별칭
    total = args.seq_len + args.new_tokens - 1   # 마지막 생성 토큰은 입력으로 다시 들어가지 않음
    if max_pos is not None and total > max_pos:
        sys.exit(f"ERROR: seq_len {args.seq_len} + new_tokens {args.new_tokens} - 1 = {total} "
                 f"> max_position_embeddings {max_pos} ({args.model})")


def main():
    args = parse_args()
    check_length(args)
    meta = collect_meta()
    model = load_model(args.model)
    vocab = model.config.vocab_size
    pad_id = model.config.eos_token_id   # gpt2: 50256, Qwen2.5: 151643
    input_ids, attention_mask = make_inputs(vocab, args.batch, args.seq_len)

    # 1) 워밍업: 통계에서 빼지만 값은 남긴다 (콜드 스타트 참고용)
    warm = [run_once(model, input_ids, attention_mask, args.new_tokens, pad_id)[0]
            for _ in range(args.warmup)]

    # 2) 측정: 이 구간의 최대 VRAM만 보기 위해 peak 통계를 초기화
    torch.cuda.reset_peak_memory_stats()
    times, run_t0 = [], []
    with GpuSampler(args.gpu_sample_ms) as sampler:
        for _ in range(args.repeat):
            run_t0.append(time.time())   # 샘플 시각과 같은 기준(epoch 초)
            ms, shape = run_once(model, input_ids, attention_mask, args.new_tokens, pad_id)
            times.append(ms)
    peak_gb = torch.cuda.max_memory_allocated() / 1e9

    s = summarize(times)
    tok_s = args.batch * args.new_tokens / (s["median"] / 1000)
    gpu = sampler.summary()
    print(f"model={args.model} B={args.batch} out={shape}")
    print(f"warmup: {' '.join(f'{w:.0f}' for w in warm)} ms")
    print(f"median {s['median']:.1f}  p90 {s['p90']:.1f}  min {s['min']:.1f}  "
          f"max {s['max']:.1f}  CV {s['cv']:.1f}%  |  {tok_s:.0f} tok/s  peak {peak_gb:.2f} GB")
    print("runs:", " ".join(f"{t:.0f}" for t in times))
    if gpu["gpu_samples"]:
        print(f"gpu: samples {gpu['gpu_samples']}  sm {gpu['gpu_sm_mhz_median']} MHz  "
              f"util {gpu['gpu_util_mean']:.0f}%  idle_frac {gpu['gpu_idle_frac']:.2f}")
    if s["cv"] > 10:
        print(f"WARNING: CV {s['cv']:.1f}% > 10%, check power mode / thermals / background load")

    summary = {**s, "tok_s": tok_s, "peak_gb": peak_gb, **gpu}
    path = save_results(args, meta, warm, times, run_t0, sampler.samples, summary)
    print(f"saved: {path}")


if __name__ == "__main__":
    main()
