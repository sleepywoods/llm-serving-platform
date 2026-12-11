"""GPU 서버(vLLM이 도는 인스턴스)에서 실행하는 수집 스크립트. 표준 라이브러리만 사용 (torch 불필요).

  meta    : 서버 메타데이터 JSON (인스턴스, CPU, GPU, 드라이버, 컨테이너 이미지·인자, 어텐션 백엔드, KV 캐시)
  monitor : 측정하는 동안 GPU 상태와 vLLM 프로세스별 CPU 사용률을 주기적으로 기록 (JSONL)

클라이언트(별도 인스턴스)의 결과에는 측정 구간의 epoch 시각이 들어 있으므로,
monitor 기록을 그 시각으로 잘라 "측정 중 GPU 사용률 / API 서버 CPU"를 붙인다 (분석 단계).

사용 예 (GPU 호스트에서):
  python3 loadtest/server_side.py meta --container vllm --out results/raw/server_meta.json
  python3 loadtest/server_side.py monitor --out results/raw/server_monitor.jsonl   # Ctrl+C로 종료
"""
import argparse
import json
import os
import platform
import re
import subprocess
import threading
import time
import urllib.request
from pathlib import Path


# ---------- meta ----------

def ec2_instance_type():
    """IMDSv2 (hf_generate.py와 같은 방식). 토큰은 출력·저장하지 않는다."""
    base = "http://169.254.169.254/latest"
    try:
        req = urllib.request.Request(f"{base}/api/token", method="PUT",
                                     headers={"X-aws-ec2-metadata-token-ttl-seconds": "60"})
        token = urllib.request.urlopen(req, timeout=0.5).read().decode()
        req = urllib.request.Request(f"{base}/meta-data/instance-type",
                                     headers={"X-aws-ec2-metadata-token": token})
        return urllib.request.urlopen(req, timeout=0.5).read().decode()
    except Exception:
        return None


def cpu_name():
    try:
        with open("/proc/cpuinfo", encoding="utf-8") as f:
            for line in f:
                if line.startswith("model name"):
                    return line.split(":", 1)[1].strip()
    except FileNotFoundError:
        pass
    return platform.processor()


def run(cmd):
    return subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace").stdout


# 서버 로그에서 뽑을 값: (키, 정규식). 문구는 vLLM 0.35.0 로그에서 확인
LOG_PATTERNS = [
    ("attention_backend", r"\battention\s*\|\s*\d+\s*\|\s*(\S+)"),   # "attention |  6 | FLASH_ATTN | ..."
    ("flash_attn_version", r"Using FlashAttention version (\d+)"),
    ("kv_cache_tokens", r"GPU KV cache size: ([\d,]+) tokens"),
    ("max_concurrency", r"Maximum concurrency for \d+ tokens per request: ([\d.]+)x"),
    ("kv_cache_gib", r"Available KV cache memory: ([\d.]+) GiB"),
    ("model_load_s", r"Model loading took [\d.]+ GiB memory and ([\d.]+) seconds"),
    ("torch_compile_s", r"torch\.compile took ([\d.]+) s in total"),
    ("graph_capture_s", r"Graph capturing finished in (\d+) secs"),
    ("engine_init_s", r"init engine \(profile, create kv cache, warmup model\) took ([\d.]+) s"),
    ("torch_threads", r"Reducing Torch threads from \d+ to (\d+)"),
    ("non_default_args", r"non-default args: (\{.*\})"),
]


def parse_logs(text: str) -> dict:
    out = {}
    for key, pat in LOG_PATTERNS:
        m = re.search(pat, text)
        if m:
            out[key] = m.group(1)
    return out


def cmd_meta(args):
    gpu = run(["nvidia-smi", "--query-gpu=name,driver_version,memory.total", "--format=csv,noheader"]).strip()
    name, driver, mem = [x.strip() for x in gpu.splitlines()[0].split(",")] if gpu else (None, None, None)
    meta = {
        "timestamp_epoch": time.time(),
        "instance_type": ec2_instance_type(),
        "cpu": cpu_name(), "cpu_count": os.cpu_count(),
        "gpu": name, "driver": driver, "gpu_memory": mem,
        "os": platform.platform(),
    }
    if args.container:
        info = json.loads(run(["docker", "inspect", args.container]) or "[{}]")[0]
        meta["image"] = info.get("Config", {}).get("Image")
        meta["server_args"] = info.get("Args")
        logs = subprocess.run(["docker", "logs", args.container], capture_output=True, text=True,
                              encoding="utf-8", errors="replace")   # Windows 기본 cp949 대비
        meta.update(parse_logs(logs.stdout + logs.stderr))   # vLLM 로그는 대부분 stderr
    try:
        meta["vllm"] = json.loads(urllib.request.urlopen(f"{args.base}/version", timeout=2).read())["version"]
    except Exception:
        meta["vllm"] = None
    text = json.dumps(meta, indent=2, ensure_ascii=False)
    print(text)
    if args.out:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(text, encoding="utf-8")


# ---------- monitor ----------

CLK = os.sysconf("SC_CLK_TCK") if hasattr(os, "sysconf") else 100


def proc_stat(pid):
    """(ppid, comm, utime+stime 틱). comm에 공백·괄호가 있을 수 있어 마지막 ')' 기준으로 자른다."""
    with open(f"/proc/{pid}/stat") as f:
        s = f.read()
    comm = s[s.index("(") + 1:s.rindex(")")]
    rest = s[s.rindex(")") + 2:].split()
    return int(rest[1]), comm, int(rest[11]) + int(rest[12])   # ppid, utime(14번째)+stime(15번째)


def vllm_pids():
    """'vllm serve'로 시작한 프로세스와 그 자손 전체 {pid: 이름}.
    API 서버(루트)와 VLLM::EngineCore(자식)를 따로 봐야 어느 쪽 CPU가 포화인지 알 수 있다."""
    procs = {}
    for d in os.listdir("/proc"):
        if not d.isdigit():
            continue
        try:
            ppid, comm, _ = proc_stat(d)
            cmd = open(f"/proc/{d}/cmdline", "rb").read().replace(b"\0", b" ").decode(errors="ignore")
            procs[int(d)] = (ppid, comm, cmd)
        except (FileNotFoundError, ProcessLookupError, ValueError):
            continue
    roots = [p for p, (_, _, cmd) in procs.items() if "vllm serve" in cmd or "vllm.entrypoints" in cmd]
    out = {r: "api_server" for r in roots}
    changed = True
    while changed:                                  # 자손을 차례로 추가
        changed = False
        for p, (ppid, comm, _) in procs.items():
            if ppid in out and p not in out:
                out[p] = comm
                changed = True
    return out


def host_cpu():
    """(busy, total) 틱. /proc/stat 첫 줄: user nice system idle iowait irq softirq steal ..."""
    with open("/proc/stat") as f:
        v = [int(x) for x in f.readline().split()[1:]]
    idle = v[3] + v[4]
    return sum(v) - idle, sum(v)


class GpuReader:
    """nvidia-smi 프로세스 1개를 띄워 두고 최신 샘플만 유지 (매번 실행하면 CPU를 써서 측정을 흔든다)."""
    FIELDS = "utilization.gpu,utilization.memory,clocks.sm,memory.used,power.draw"

    def __init__(self, interval_ms):
        self.latest = {}
        self.proc = subprocess.Popen(["nvidia-smi", f"--query-gpu={self.FIELDS}",
                                      "--format=csv,noheader,nounits", "-lms", str(interval_ms)],
                                     stdout=subprocess.PIPE, text=True)
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self):
        keys = ["gpu_util", "mem_util", "sm_mhz", "mem_used_mib", "power_w"]
        for line in self.proc.stdout:
            vals = [x.strip() for x in line.split(",")]
            if len(vals) == len(keys):
                self.latest = {k: (float(v) if v.replace(".", "", 1).isdigit() else None) for k, v in zip(keys, vals)}

    def close(self):
        self.proc.terminate()


def cmd_monitor(args):
    """interval마다 한 줄: {"t": epoch, "gpu": {...}, "host_cpu_pct": .., "procs": {"api_server:1": %, ...}}
    프로세스 CPU%는 코어 1개 = 100% (4 vCPU 전체 = 400%)."""
    gpu = GpuReader(int(args.interval * 1000))
    pids = vllm_pids()
    prev = {}
    for p in pids:
        try:
            prev[p] = proc_stat(p)[2]
        except FileNotFoundError:
            pass
    hb0, ht0 = host_cpu()
    t_prev = time.time()
    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    print(f"monitoring {len(pids)} vLLM processes: {pids} → {args.out} (Ctrl+C로 종료)")
    try:
        with open(args.out, "a", encoding="utf-8") as f:
            while True:
                time.sleep(args.interval)
                now = time.time()
                if not pids or int(now) % 10 == 0:          # 서버를 다시 띄웠을 수 있으므로 주기적으로 다시 찾기
                    pids = vllm_pids()
                cur, row = {}, {}
                for p, name in pids.items():
                    try:
                        cur[p] = proc_stat(p)[2]
                    except FileNotFoundError:
                        continue
                    if p in prev:
                        row[f"{name}:{p}"] = round((cur[p] - prev[p]) / CLK / (now - t_prev) * 100, 1)
                hb, ht = host_cpu()
                rec = {"t": round(now, 3), "gpu": gpu.latest,
                       "host_cpu_pct": round((hb - hb0) / max(1, ht - ht0) * 100, 1),   # 전체 코어 평균
                       "procs": row}
                f.write(json.dumps(rec) + "\n")
                f.flush()
                prev, hb0, ht0, t_prev = cur, hb, ht, now
    except KeyboardInterrupt:
        pass
    finally:
        gpu.close()


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    m = sub.add_parser("meta")
    m.add_argument("--container", default="vllm", help="vLLM 컨테이너 이름 (없으면 '')")
    m.add_argument("--base", default="http://localhost:8000")
    m.add_argument("--out", default=None)
    n = sub.add_parser("monitor")
    n.add_argument("--interval", type=float, default=0.5)
    n.add_argument("--out", default="results/raw/server_monitor.jsonl")
    args = ap.parse_args()
    cmd_meta(args) if args.cmd == "meta" else cmd_monitor(args)


if __name__ == "__main__":
    main()
