"""E5: vLLM 컨테이너 시작 시간을 구간별로 나눈다. GPU 호스트에서 실행 (python3 표준 라이브러리만 사용).

구간 (각 구간 경계는 docker 명령 시각 + `docker logs -t`의 vLLM 로그 시각):
  pull        : docker pull 시작 → 끝 (이미지가 이미 있으면 거의 0)
  boot        : docker run → 첫 로그 (컨테이너·Python·vLLM import)
  pre_engine  : 첫 로그 → 엔진 초기화 시작 (설정 해석, 프로세스 생성)
  model_load  : "Loading model" → "Model loading took" (HF 다운로드 + 가중치 GPU 적재)
  compile     : torch.compile (캐시가 있으면 짧아짐)
  engine_rest : 모델 적재 끝 → "init engine ... took" 끝 (KV 캐시 프로파일·할당, CUDA Graph 녹화, 워밍업)
  api_up      : 엔진 준비 → "Starting vLLM server" (API 서버 시작)
  health      : API 서버 시작 → /health 200 (ALB 헬스체크가 볼 수 있는 시점)

조건 (--state):
  cold        : 이미지·HF 캐시·컴파일 캐시 모두 지움 = 새 노드에 처음 뜨는 경우 (E9의 최악)
  image_only  : 이미지는 있고 HF·컴파일 캐시 없음 = 이미지를 노드에 미리 받아 둔 경우
  warm        : 셋 다 있음 = 같은 노드에서 재시작

사용: python3 loadtest/e5_startup.py --model skmbkang/tinystories-gpt2-30m-sft --state cold --out results/raw/e5_<...>.json
주의: cold는 이미지(약 36 GB, 압축 해제 기준)를 지우고 다시 받는다. 받는 동안 EC2 시간이 그대로 비용이 된다.
"""
import argparse
import json
import re
import shutil
import subprocess
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

IMAGE = "vllm/vllm-openai:v0.35.0"
HF_CACHE = Path.home() / ".cache" / "huggingface"
VLLM_CACHE = Path.home() / ".cache" / "vllm"     # torch.compile 캐시. 마운트해 두면 재시작 때 재사용

MARKERS = {   # 로그 한 줄에서 찾을 문자열 → 이름 (처음 나온 시각을 쓴다)
    "engine_init_start": "Initializing a V1 LLM engine",
    "model_load_start": "Loading model",
    "model_load_end": "Model loading took",
    "compile_start": "Starting torch.compile",
    "compile_end": "torch.compile took",
    "graph_end": "Graph capturing finished",
    "engine_ready": "init engine (profile, create kv cache, warmup model) took",
    "api_start": "Starting vLLM server",
}


def sh(cmd: str, check=True) -> str:
    return subprocess.run(cmd, shell=True, check=check, capture_output=True, text=True).stdout


def parse_ts(s: str) -> float:
    # docker logs -t: 2026-12-12T11:47:44.544005464Z (나노초 → 마이크로초로 자름)
    m = re.match(r"(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(\.\d+)?Z", s)
    frac = (m.group(2) or ".0")[:7]
    return datetime.strptime(m.group(1) + frac, "%Y-%m-%dT%H:%M:%S.%f").replace(tzinfo=timezone.utc).timestamp()


def health_ok(base: str) -> bool:
    try:
        return urllib.request.urlopen(f"{base}/health", timeout=1).status == 200
    except Exception:
        return False


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", required=True)
    ap.add_argument("--state", choices=["cold", "image_only", "warm"], required=True)
    ap.add_argument("--extra", default="", help="vllm serve에 덧붙일 인자")
    ap.add_argument("--base", default="http://localhost:8000")
    ap.add_argument("--timeout", type=float, default=1800)
    ap.add_argument("--out", required=True)
    args = ap.parse_args()

    sh("docker rm -f vllm", check=False)
    if args.state == "cold":
        sh(f"docker rmi -f {IMAGE}", check=False)
    if args.state in ("cold", "image_only"):
        # 이 모델의 HF 캐시와 컴파일 캐시만 지운다 (다른 모델 캐시는 유지)
        repo_dir = HF_CACHE / "hub" / ("models--" + args.model.replace("/", "--"))
        shutil.rmtree(repo_dir, ignore_errors=True)
        sh(f"sudo rm -rf {VLLM_CACHE}", check=False)
    VLLM_CACHE.mkdir(parents=True, exist_ok=True)

    t = {}
    t["pull_start"] = time.time()
    sh(f"docker pull -q {IMAGE}")
    t["pull_end"] = time.time()

    t["run"] = time.time()
    sh(f"docker run -d --name vllm --gpus all --ipc=host --network host "
       f"-v {HF_CACHE}:/root/.cache/huggingface -v {VLLM_CACHE}:/root/.cache/vllm "
       f"{IMAGE} {args.model} --dtype float16 --max-model-len 256 --no-enable-prefix-caching {args.extra}")
    while not health_ok(args.base):
        if time.time() - t["run"] > args.timeout:
            raise SystemExit("timeout waiting for /health")
        if sh("docker inspect -f '{{.State.Running}}' vllm").strip() != "true":
            print(sh("docker logs --tail 30 vllm 2>&1", check=False))
            raise SystemExit("container exited")
        time.sleep(0.25)
    t["health_ok"] = time.time()

    logs = sh("docker logs -t vllm 2>&1").splitlines()
    t["first_log"] = parse_ts(logs[0].split(" ", 1)[0]) if logs else None
    for line in logs:
        ts_str, _, msg = line.partition(" ")
        for name, needle in MARKERS.items():
            if name not in t and needle in msg:
                t[name] = parse_ts(ts_str)

    def seg(a, b):
        return round(t[b] - t[a], 2) if t.get(a) and t.get(b) else None

    segments = {
        "pull": seg("pull_start", "pull_end"),
        "boot": seg("run", "first_log"),
        "pre_engine": seg("first_log", "engine_init_start"),
        "model_load": seg("model_load_start", "model_load_end"),
        "compile": seg("compile_start", "compile_end"),
        "engine_rest": seg("model_load_end", "engine_ready"),
        "api_up": seg("engine_ready", "api_start"),
        "health": seg("api_start", "health_ok"),
        "run_to_ready": seg("run", "health_ok"),
        "total_incl_pull": seg("pull_start", "health_ok"),
    }
    image_bytes = sh(f"docker image inspect -f '{{{{.Size}}}}' {IMAGE}").strip()
    out = {"model": args.model, "state": args.state, "extra": args.extra, "image": IMAGE,
           "image_size_bytes": int(image_bytes) if image_bytes.isdigit() else None,
           "segments_s": segments, "timestamps": t}
    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    Path(args.out).write_text(json.dumps(out, indent=1), encoding="utf-8")
    print(json.dumps(segments, indent=1))


if __name__ == "__main__":
    main()
