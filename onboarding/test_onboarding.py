"""온보딩 로직 테스트 (네트워크·GPU 없음): python -m pytest -q onboarding"""
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from candidates import select  # noqa: E402
from decide import decide, followup, report_md, values_yaml  # noqa: E402
from measure import meets_slo, sweep  # noqa: E402

CATALOG = json.loads((HERE / "catalog.json").read_text(encoding="utf-8"))["instances"]
ARCHS = set(json.loads((HERE / "vllm_archs.json").read_text(encoding="utf-8"))["archs"])
REQ = {"name": "m", "model": "org/m", "slo": {"ttft_p95_ms": 500, "tpot_p95_ms": 50}, "traffic_rps": 20,
       "input_len": 128, "output_len": 128}
CFG = {"architectures": ["Qwen2ForCausalLM"], "num_hidden_layers": 28, "num_attention_heads": 12, "hidden_size": 1536,
       "num_key_value_heads": 2, "max_position_embeddings": 32768}


def info(params):
    return {"sha": "abc", "gated": False, "safetensors": {"parameters": {"BF16": params}}}


def row(n, req_s, ttft=100, tpot=10, errors=0, cpu=10):
    return {"n": n, "requests": 100, "errors": errors, "req_s": req_s, "tok_s": req_s * 128,
            "ttft_p95": ttft, "tpot_p95": tpot, "client_cpu_pct": cpu}


def pick(params=1.5e9, cfg=CFG, predictor=lambda r, n: {"g4dn.xlarge": 4, "g6.xlarge": 3, "g5.xlarge": 3, "g6e.xlarge": 3}, **kw):
    return select(REQ, info(int(params)), cfg, CATALOG, ARCHS, predictor, **kw)


def test_filter_keeps_cheapest_three():
    r = pick()
    assert r["candidates"] == ["g4dn.xlarge", "g6.xlarge", "g5.xlarge"] and "g6e.xlarge" in r["excluded"]


def test_known_architectures_supported():   # 7-2에서 직접 서빙한 구조 (목록을 잘못 뽑아 Qwen2가 빠진 적 있음)
    assert {"Qwen2ForCausalLM", "GPT2LMHeadModel"} <= ARCHS


def test_big_model_excludes_t4():
    r = pick(params=7.6e9)
    assert "g4dn.xlarge" not in r["candidates"] and "메모리" in r["excluded"]["g4dn.xlarge"]


def test_too_big_rejected():
    assert pick(params=70e9)["status"] == "rejected"


def test_predictor_failure_measures_all():
    def boom(*_):
        raise RuntimeError("no graph")
    assert len(pick(predictor=boom)["candidates"]) == 4


def test_unsupported_and_gated_rejected():
    assert pick(cfg={**CFG, "architectures": ["BertForMaskedLM"]})["status"] == "rejected"
    assert select(REQ, {**info(1), "gated": "manual"}, {}, CATALOG, ARCHS, None)["status"] == "rejected"


def test_sweep_retries_once_then_stops():
    calls = []

    def run(n, _s):
        calls.append(n)
        return row(n, n, ttft=900 if n >= 16 or calls == [1, 4] else 100)   # 4는 첫 번째만 잡음
    rows = sweep(run, REQ["slo"])
    assert calls == [1, 4, 4, 8, 16, 16] and [r["n"] for r in rows] == [1, 4, 8, 16]


def cands(names):
    return {"request": REQ, "candidates": names, "max_model_len": 1024, "filter": "t", "excluded": {}, "need_gib": 3}


def test_decide_by_hourly_cost_not_by_instance_price():
    # g4dn은 1대가 싸지만 3대가 필요 → g5 1대가 이김
    res = [{"instance": "g4dn.xlarge", "rows": [row(8, 10)]}, {"instance": "g5.xlarge", "rows": [row(64, 40), row(128, 45, ttft=900)]}]
    d = decide(cands(["g4dn.xlarge", "g5.xlarge", "g6.xlarge"]), res, CATALOG)
    assert (d["winner"], d["replicas"], d["max_num_seqs"], d["threshold"]) == ("g5.xlarge", 1, 64, 48)
    assert d["unmeasured"] == ["g6.xlarge"]
    assert "maxNumSeqs: 64" in values_yaml(cands([]), d) and "측정 실패" in report_md(cands([]), d)


def test_slow_model_is_measured_longer():
    calls = []

    def run(n, s):
        calls.append((n, s))
        return {**row(n, 0.2), "requests": int(0.2 * s)}
    sweep(run, REQ["slo"], [1])
    assert calls == [(1, 30), (1, 120)]   # 6개뿐 → 30개에 필요한 165초, 상한 120초


def test_one_error_in_thousands_is_allowed():
    slo = REQ["slo"]
    assert meets_slo({**row(1, 1), "requests": 3711, "errors": 1}, slo)
    assert not meets_slo({**row(1, 1), "requests": 500, "errors": 1}, slo)
    assert not meets_slo({**row(1, 1), "requests": 1000, "errors": 5}, slo)


QWEN7B = {**CFG, "num_attention_heads": 28, "hidden_size": 3584, "num_key_value_heads": 4, "vocab_size": 152064,
          "tie_word_embeddings": False}


def test_bandwidth_floor_drops_l4_for_7b():   # 실측: L4 N=1 TPOT 56 ms (탈락), A10G 32 ms
    r = pick(params=7615616512, cfg=QWEN7B)
    assert r["candidates"] == ["g5.xlarge", "g6e.xlarge"] and "하한" in r["excluded"]["g6.xlarge"]
    assert "g6.xlarge" in pick(params=7615616512, cfg=QWEN7B, use_filter=False)["candidates"]


def test_bandwidth_floor_skipped_for_moe():
    assert "g6.xlarge" in pick(params=7615616512, cfg={**QWEN7B, "num_experts": 60})["candidates"]


def test_errors_or_slo_miss_never_win():
    res = [{"instance": "g4dn.xlarge", "rows": [row(1, 99, errors=1)]}, {"instance": "g5.xlarge", "rows": [row(1, 99, tpot=80)]}]
    assert decide(cands(["g4dn.xlarge", "g5.xlarge"]), res, CATALOG)["status"] == "none"


def test_over_quota_is_not_deployed():
    d = decide(cands(["g4dn.xlarge"]), [{"instance": "g4dn.xlarge", "rows": [row(1, 2)]}], CATALOG)
    assert d["status"] == "none" and "할당량" in d["reason"]


def test_route_line_is_added_inside_models_block():
    from publish import add_route
    out = add_route("image:\n  tag: \"a\"\nmodels:\n  org/a: a\n# 주석\nreplicas: 1\n", "org/b", "b")
    assert out == "image:\n  tag: \"a\"\nmodels:\n  org/a: a\n  org/b: b\n# 주석\nreplicas: 1\n"


def test_decide_outputs_skips_step_groups():
    from publish import decide_outputs
    nodes = {"g": {"type": "StepGroup", "displayName": "[2]"},
             "d": {"type": "Pod", "templateName": "decide", "outputs": {"parameters": [{"name": "values", "value": "x"}]}}}
    assert decide_outputs(nodes) == {"values": "x"}


def test_unicode_line_separators_do_not_split_events():
    """모델이 U+2028 같은 글자를 만들어도 한 줄로 읽고, 글자가 조각 사이에서 잘려도 복원"""
    import ast
    import asyncio
    src = (HERE.parent / "loadtest" / "vllm_client.py").read_text(encoding="utf-8")   # httpx 없이 이 함수만 꺼내 시험
    fn = next(n for n in ast.parse(src).body if getattr(n, "name", "") == "sse_lines")
    ns = {}
    exec(compile(ast.Module([fn], []), "vllm_client", "exec"), ns)
    raw = 'data: {"t": "a\u2028b\x85c"}\n\ndata: [DONE]\n'.encode()

    class Resp:
        async def aiter_bytes(self):
            for i in range(len(raw)):
                yield raw[i:i + 1]

    async def run():
        return [x async for x in ns["sse_lines"](Resp())]
    assert asyncio.run(run()) == ['data: {"t": "a\u2028b\x85c"}', "", "data: [DONE]"]


def test_followup_only_when_it_could_win():
    c = {**cands(["g4dn.xlarge", "g5.xlarge"]), "ranked_out": ["g6e.xlarge"]}
    one = [{"instance": "g4dn.xlarge", "rows": [row(128, 42)]}]                  # g4dn 1대 $0.526 < g6e 1대
    two = [{"instance": "g5.xlarge", "rows": [row(128, 25.6)]}]                  # g5 2대 $2.012 > g6e 1대 $1.861 (gpt2-xl 실제 값)
    none = [{"instance": "g5.xlarge", "rows": [row(1, 1, tpot=99)]}]
    assert followup(c, decide(c, one, CATALOG), CATALOG) == []
    assert followup(c, decide(c, two, CATALOG), CATALOG) == followup(c, decide(c, none, CATALOG), CATALOG) == ["g6e.xlarge"]


def test_second_round_results_are_merged(tmp_path, monkeypatch):
    import decide as mod
    c = {**cands(["g5.xlarge"]), "ranked_out": ["g6e.xlarge"], "excluded": {"g6e.xlarge": "4위"}}
    first = [json.dumps({"instance": "g5.xlarge", "rows": [row(128, 25.6)]})]
    second = [json.dumps({"instance": "g6e.xlarge", "rows": [row(128, 49)]})]
    for name, v in {"c": json.dumps(c), "r": json.dumps(first), "r2": json.dumps(second), "r0": json.dumps(["{}"])}.items():
        (tmp_path / name).write_text(v, encoding="utf-8")

    def run(r2):
        monkeypatch.setattr(sys, "argv", ["x", "--candidates", f"{tmp_path}/c", "--results", f"{tmp_path}/r",
                                          "--results-2", f"{tmp_path}/{r2}", "--out-dir", f"{tmp_path}/o"])
        mod.main()
        return json.loads((tmp_path / "o" / "decision.json").read_text(encoding="utf-8"))
    assert run("r2")["winner"] == "g6e.xlarge"
    d = run("r0")   # 추가 측정이 실패한 경우: 1차 결과로 결정하되 못 잰 것을 기록
    assert d["winner"] == "g5.xlarge" and d["unmeasured"] == ["g6e.xlarge"]
