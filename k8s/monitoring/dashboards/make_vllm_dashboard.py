"""vLLM 서빙 대시보드 생성기.

패널 정의(제목, 단위, PromQL)만 사람이 읽고 고치고, Grafana JSON과 ConfigMap은 이 스크립트가 만든다.
    python k8s/monitoring/dashboards/make_vllm_dashboard.py
    kubectl apply -f k8s/monitoring/dashboards/vllm-dashboard.yaml
Grafana sidecar가 라벨 grafana_dashboard=1인 ConfigMap을 찾아 자동으로 읽어 들인다.
"""
import json
from pathlib import Path

DS = {"type": "prometheus", "uid": "prometheus"}  # kube-prometheus-stack 기본 데이터 소스
M = 'model_name=~"$model"'

# (제목, 단위, [(PromQL, 범례)], 설명)
PANELS = [
    ("TTFT p50 / p95 (SLO 500 ms)", "s", [
        (f'histogram_quantile(0.5, sum by (le) (rate(vllm:time_to_first_token_seconds_bucket{{{M}}}[1m])))', "p50"),
        (f'histogram_quantile(0.95, sum by (le) (rate(vllm:time_to_first_token_seconds_bucket{{{M}}}[1m])))', "p95")],
     "첫 토큰까지 시간. 히스토그램(구간별 counter)이라 15초 사이 끝난 요청이 모두 반영됨"),
    ("TPOT p50 / p95 (SLO 50 ms)", "s", [
        (f'histogram_quantile(0.5, sum by (le) (rate(vllm:request_time_per_output_token_seconds_bucket{{{M}}}[1m])))', "p50"),
        (f'histogram_quantile(0.95, sum by (le) (rate(vllm:request_time_per_output_token_seconds_bucket{{{M}}}[1m])))', "p95"),
        (f'sum(rate(vllm:request_time_per_output_token_seconds_sum{{{M}}}[1m])) / sum(rate(vllm:request_time_per_output_token_seconds_count{{{M}}}[1m]))', "평균")],
     "요청별 출력 토큰당 시간. 가장 작은 버킷이 10 ms라 그보다 빠르면 p50·p95는 5·9.5 ms로 고정된 추정값 → 평균을 볼 것"),
    ("요청 수: 처리 중 / 대기 (파드별)", "short", [
        (f'sum by (pod) (vllm:num_requests_running{{{M}}})', "running {{pod}}"),
        (f'sum by (pod) (vllm:num_requests_waiting{{{M}}})', "waiting {{pod}}")],
     "gauge. waiting은 running이 --max-num-seqs(T4 기본 256)를 넘거나 KV 캐시가 차야 생김 → KEDA 기준 설계 시 주의"),
    ("처리량: 생성 토큰/s, 완료 요청/s", "short", [
        (f'sum(rate(vllm:generation_tokens_total{{{M}}}[1m]))', "tok/s"),
        (f'sum(rate(vllm:request_success_total{{{M}}}[1m]))', "req/s (R)")],
     "counter의 rate = 1분 평균"),
    ("KV 캐시 사용률 (파드별)", "percentunit", [
        (f'max by (pod) (vllm:kv_cache_usage_perc{{{M}}})', "{{pod}}")],
     "1이면 새 요청이 대기열로 감(선점 가능)"),
    ("GPU 사용률 · DRAM 대역폭 사용률", "percentunit", [
        ('avg by (exported_pod) (DCGM_FI_DEV_GPU_UTIL_RATIO{exported_namespace="serving"})', "GPU util {{exported_pod}}"),
        ('avg by (exported_pod) (DCGM_FI_PROF_DRAM_UTIL_RATIO{exported_namespace="serving"})', "DRAM {{exported_pod}}")],
     "7-2 교훈: util 높음 ≠ 커널 효율. DRAM 사용률을 같이 봄"),
    ("GPU 전력", "watt", [
        ('avg by (exported_pod) (DCGM_FI_DEV_BOARD_POWER_WATTS{exported_namespace="serving"})', "W {{exported_pod}}")],
     "T4 전력 한도 70 W에 붙으면 클럭이 내려감(7-2)"),
    ("GPU 노드 CPU: 컨테이너별 (코어)", "short", [
        ('sum by (namespace, container) (rate(container_cpu_usage_seconds_total{container!="", node=~"$gpunode"}[1m]))',
         "{{namespace}}/{{container}}")],
     "sft30m은 API 서버 CPU가 병목(7-2). 같은 노드의 에이전트가 얼마나 나눠 쓰는지"),
    ("파드 · 노드 수", "short", [
        ('count(kube_pod_status_ready{namespace="serving", condition="true", pod=~"sft30m.*"} == 1)', "Ready vLLM 파드"),
        ('count(kube_node_labels{label_karpenter_sh_nodepool="gpu"})', "GPU 노드")],
     "스케일아웃이 어디까지 진행됐는지 (대기열 → 파드 → 노드)"),
]


def build() -> dict:
    panels = []
    for i, (title, unit, targets, desc) in enumerate(PANELS):
        panels.append({
            "id": i + 1, "type": "timeseries", "title": title, "description": desc, "datasource": DS,
            "gridPos": {"x": (i % 3) * 8, "y": (i // 3) * 8, "w": 8, "h": 8},
            "fieldConfig": {"defaults": {"unit": unit}, "overrides": []},
            "targets": [{"refId": chr(65 + j), "datasource": DS, "expr": e, "legendFormat": l}
                        for j, (e, l) in enumerate(targets)],
        })
    var = lambda name, query: {"name": name, "type": "query", "datasource": DS, "query": query,
                               "includeAll": True, "multi": True,
                               "current": {"text": "All", "value": "$__all"}, "refresh": 2}
    return {
        "uid": "vllm-serving", "title": "vLLM serving (7-4)", "schemaVersion": 39, "refresh": "15s",
        "time": {"from": "now-30m", "to": "now"}, "tags": ["llm-serving-platform"],
        "templating": {"list": [
            var("model", "label_values(vllm:num_requests_running, model_name)"),
            var("gpunode", 'label_values(kube_node_labels{label_karpenter_sh_nodepool="gpu"}, node)'),
        ]},
        "panels": panels,
    }


def main() -> None:
    head = """# Grafana 대시보드 ConfigMap (생성 파일: 직접 고치지 말고 make_vllm_dashboard.py를 고친 뒤 다시 실행)
apiVersion: v1
kind: ConfigMap
metadata:
  name: dashboard-vllm
  namespace: monitoring
  labels:
    grafana_dashboard: "1"
data:
  vllm.json: |
"""
    body = "\n".join("    " + line for line in json.dumps(build(), ensure_ascii=False, indent=2).splitlines())
    out = Path(__file__).with_name("vllm-dashboard.yaml")
    out.write_text(head + body + "\n", encoding="utf-8")
    print(f"wrote {out} ({len(PANELS)} panels)")


if __name__ == "__main__":
    main()
