"""온보딩 1·2단계: 이 모델을 어떤 GPU에서 측정할지 정한다.

  ① vLLM이 지원하는 구조인가 (vllm_archs.json = v0.35.0 레지스트리에서 뽑은 목록). 아니면 중단
  ② GPU 메모리에 들어가는가 (fp16 가중치 + 최대 길이 요청 1개의 KV 캐시 + 여유). 안 들어가면 제외
  ③ 메모리 대역폭만으로 계산한 TPOT 하한이 SLO를 넘는가 (혼자 써도 못 지킴). 넘으면 제외
  ④ CloudGPUFit으로 시간을 예측해 비용 상위 top_k개만 남김 (7-2 E2: vLLM 기준 top-3이 비용 1등을 12/12 포함)
     예측할 수 없는 구조이거나 실패하면 ③을 통과한 전부를 측정. --no-filter는 ③·④를 건너뜀 (E17 비교용)

출력(JSON): candidates(측정할 인스턴스), excluded(제외한 것과 이유), prediction, model 정보
  python onboarding/candidates.py --request onboarding/requests/qwen25-05b.json --out candidates.json
"""
import argparse
import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
CLOUDGPUFIT = Path(os.environ.get("CLOUDGPUFIT_HOME", "/opt/cloudgpufit/orchestrator"))
MEMORY_UTILIZATION = 0.9    # vLLM이 쓰는 GPU 메모리 비율보다 크지 않게 잡음
OVERHEAD_GIB = 1.5          # CUDA 컨텍스트 + 활성값 + CUDA Graph. 넉넉히 잡은 가정 (측정값 아님)
# 공개 사양 대비 실제로 쓸 수 있는 대역폭의 상한. 지금까지 N=1 실측 21건(5개 모델, GPU 4종)의 최대가 0.84 → 여유를 둔 0.9
# (1.0이면 Qwen2.5-7B + L4가 47 ms로 계산돼 통과하지만 실측은 56 ms)
BANDWIDTH_EFFICIENCY = 0.9
MOE_KEYS = ("num_local_experts", "num_experts", "n_routed_experts")
DTYPE_BYTES = {"F64": 8, "F32": 4, "F16": 2, "BF16": 2, "float32": 4, "float16": 2, "bfloat16": 2}


def get_json(url):
    req = urllib.request.Request(url, headers={"User-Agent": "onboarding-filter"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r)


def weight_bytes_fp16(info, config):
    """fp16으로 올렸을 때 가중치 크기. 저장소의 파일 크기가 아니라 파라미터 수 기준 (fp32로 저장된 모델은 절반이 됨)"""
    params = (info.get("safetensors") or {}).get("parameters")
    if params:
        return 2 * sum(params.values())
    # safetensors 정보가 없는 옛 모델: 가중치 파일 크기 ÷ 저장 자료형 바이트
    files = [s for s in info.get("siblings", []) if s["rfilename"].endswith(".bin") and "pytorch_model" in s["rfilename"]]
    size = sum(s.get("size") or 0 for s in files)
    if not size:
        raise ValueError("가중치 크기를 알 수 없음 (safetensors 정보도 pytorch_model*.bin도 없음)")
    return int(size / DTYPE_BYTES.get(config.get("torch_dtype") or "float32", 4) * 2)


def kv_bytes_per_token(c):
    """토큰 1개의 KV 캐시(fp16) = 2(K, V) × 층 × KV 헤드 × 헤드 차원 × 2바이트"""
    layers = c.get("num_hidden_layers") or c["n_layer"]
    heads = c.get("num_attention_heads") or c["n_head"]
    hidden = c.get("hidden_size") or c["n_embd"]
    return 2 * layers * (c.get("num_key_value_heads") or heads) * (c.get("head_dim") or hidden // heads) * 2


def tpot_floor_ms(weights, config, inst):
    """토큰 1개를 만들 때 읽는 가중치 ÷ 대역폭. 요청이 하나뿐이어도 이보다 빠를 수 없음. 계산할 수 없으면 None
    입력 임베딩은 한 줄만 읽으므로 뺌 (출력층과 공유한다고 명시된 경우는 출력층 계산에서 전부 읽으므로 빼지 않음)"""
    if any(config.get(k) for k in MOE_KEYS):   # 전문가 일부만 읽음 → 전체 가중치로 계산하면 멀쩡한 GPU를 버리게 됨
        return None
    if config.get("tie_word_embeddings") is not True:
        weights -= 2 * (config.get("vocab_size") or 0) * (config.get("hidden_size") or config.get("n_embd") or 0)
    return weights / (inst["bandwidth_gb_s"] * 1e9 * BANDWIDTH_EFFICIENCY) * 1000


def serving_len(request, config):
    """vLLM --max-model-len. 요청에 없으면 예상 길이의 2배(최소 1024), 모델 한계까지"""
    need = request["input_len"] + request["output_len"]
    limit = config.get("max_position_embeddings") or config.get("n_positions") or 10 ** 9
    if need > limit:
        raise ValueError(f"입력+출력 {need}토큰이 모델 한계 {limit}을 넘음")
    return min(request.get("max_model_len") or max(1024, 2 * need), limit)


def memory_filter(need_gib, catalog):
    ok, excluded = [], {}
    for name, inst in catalog.items():
        usable = inst["memory_mib"] / 1024 * MEMORY_UTILIZATION
        if need_gib <= usable:
            ok.append(name)
        else:
            excluded[name] = f"메모리 부족: 필요 {need_gib:.1f} GiB > 사용 가능 {usable:.1f} GiB ({inst['gpu']})"
    return ok, excluded


def predict(request, instances, batch):
    """CloudGPUFit을 별도 프로세스로 실행 (그래프 추출이 죽어도 전체 측정으로 넘어갈 수 있게)"""
    spec = {"model": request["model"], "type": "decoder_llm", "dtype": "fp16", "batch_size": batch,
            "params": {"mode": "generate", "seq_len": request["input_len"], "max_new_tokens": request["output_len"]},
            "engine_mode": "eager", "vram_required_gb": 0.0, "aws_region": "us-east-1", "instances": instances}
    with tempfile.TemporaryDirectory() as d:
        req, out = Path(d) / "req.json", Path(d) / "out.json"
        req.write_text(json.dumps(spec), encoding="utf-8")
        p = subprocess.run([sys.executable, "dev/predict_from_file.py", str(req), "--json", str(out)],
                           cwd=CLOUDGPUFIT, capture_output=True, text=True, timeout=1200)
        if not out.exists():
            raise RuntimeError("예측 실패: " + (p.stderr or p.stdout).strip()[-300:])
        runtime = (json.loads(out.read_text(encoding="utf-8"))["eager"].get("runtime") or {})
    preds = {}
    for r in runtime.get("predictions") or []:
        # prefill만 예측된 결과(generate_prefill_fallback)는 생성 시간이 빠져 있어 쓰지 않음
        if r.get("status") == "ok" and r.get("prediction_scope") != "generate_prefill_fallback" \
                and r.get("prediction_complete", True) is not False:
            preds[r["target_instance"]] = r["predicted_median_ms"]
    missing = sorted(set(instances) - set(preds))
    if missing:
        raise RuntimeError(f"예측이 없는 인스턴스: {missing} ({runtime.get('error_message') or '그래프 추출 실패'})")
    return preds


def rank_by_cost(preds, catalog, top_k):
    """요청 1묶음의 비용 = 예측 시간 × 시간당 가격. 싼 순서로 top_k개"""
    order = sorted(preds, key=lambda n: preds[n] * catalog[n]["usd_per_hour"])
    return order[:top_k], order[top_k:]


def select(request, info, config, catalog, archs, predictor, top_k=3, use_filter=True):
    result = {"request": request, "revision": info.get("sha"), "filter": None, "prediction_ms": None}
    arch = (config.get("architectures") or [None])[0]
    result["arch"] = arch
    if info.get("gated"):
        return {**result, "status": "rejected", "reason": "접근 승인이 필요한(gated) 모델. 이 파이프라인은 HF 토큰을 쓰지 않음"}
    if arch not in archs:
        return {**result, "status": "rejected", "reason": f"vLLM이 지원하지 않는 구조: {arch}"}
    try:
        weights, kv, max_len = weight_bytes_fp16(info, config), kv_bytes_per_token(config), serving_len(request, config)
    except (ValueError, KeyError) as e:
        return {**result, "status": "rejected", "reason": f"메모리를 계산할 수 없음: {e}"}
    need = (weights + kv * max_len) / 2 ** 30 + OVERHEAD_GIB
    fits, excluded = memory_filter(need, catalog)
    result.update(max_model_len=max_len, weights_gib=round(weights / 2 ** 30, 2), kv_kib_per_token=round(kv / 1024, 1),
                  need_gib=round(need, 2), excluded=excluded)
    if not fits:
        return {**result, "status": "rejected", "reason": f"모든 후보 GPU에서 메모리 부족 (필요 {need:.1f} GiB)"}
    if use_filter:
        limit = request["slo"]["tpot_p95_ms"]
        floors = {n: tpot_floor_ms(weights, config, catalog[n]) for n in fits}
        for n, ms in floors.items():
            if ms is not None and ms > limit:
                excluded[n] = f"TPOT 하한 {ms:.1f} ms > SLO {limit} ms (가중치 ÷ 대역폭 {catalog[n]['bandwidth_gb_s']} GB/s의 {BANDWIDTH_EFFICIENCY:.0%})"
        fits = [n for n in fits if n not in excluded]
        result["tpot_floor_ms"] = {n: None if ms is None else round(ms, 1) for n, ms in floors.items()}
        if not fits:
            return {**result, "status": "rejected", "reason": "모든 후보 GPU에서 TPOT 하한이 SLO를 넘음"}
    result.update(status="ok", candidates=fits)
    if not use_filter:
        result["filter"] = "사용 안 함 (--no-filter)"
    elif len(fits) <= top_k:
        result["filter"] = f"메모리·대역폭 계산을 통과한 후보가 {len(fits)}개(≤ top-{top_k})라 예측 생략"
    else:
        try:
            preds = predictor(request, fits)
        except Exception as e:   # 예측기는 보조 수단: 실패하면 전부 측정
            result["filter"] = f"CloudGPUFit 예측 불가 → 전체 측정 ({e})"
        else:
            keep, drop = rank_by_cost(preds, catalog, top_k)
            for n in drop:
                excluded[n] = f"CloudGPUFit 예측 비용 {len(keep) + drop.index(n) + 1}위 (top-{top_k} 밖)"
            result["ranked_out"] = drop   # 못 쓰는 것이 아니라 순위로 미룬 것 → 결정 단계가 필요하면 추가로 잼 (decide.followup)
            result.update(candidates=keep, prediction_ms={k: round(v, 1) for k, v in preds.items()},
                          filter=f"CloudGPUFit 예측 비용 top-{top_k}")
    return result


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--request", required=True, help="요청 JSON 파일 또는 JSON 문자열")
    p.add_argument("--out", required=True)
    p.add_argument("--top-k", type=int, default=3)
    p.add_argument("--batch", type=int, default=8, help="예측에 쓸 배치 크기")
    p.add_argument("--no-filter", action="store_true")
    a = p.parse_args()
    text = a.request if a.request.lstrip().startswith("{") else Path(a.request).read_text(encoding="utf-8")
    request = json.loads(text)
    t0 = time.time()
    info = get_json(f"https://huggingface.co/api/models/{request['model']}?blobs=true")
    config = {} if info.get("gated") else get_json(f"https://huggingface.co/{request['model']}/resolve/{info['sha']}/config.json")
    result = select(request, info, config or info.get("config", {}),
                    json.loads((HERE / "catalog.json").read_text(encoding="utf-8"))["instances"],
                    set(json.loads((HERE / "vllm_archs.json").read_text(encoding="utf-8"))["archs"]),
                    lambda req, names: predict(req, names, a.batch), a.top_k, not a.no_filter)
    result["elapsed_s"] = round(time.time() - t0, 1)
    Path(a.out).write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False, indent=2))
    sys.exit(0 if result["status"] == "ok" else 1)


if __name__ == "__main__":
    main()
