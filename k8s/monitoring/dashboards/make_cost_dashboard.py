"""비용 대시보드 생성기 (지표는 k8s/monitoring/rules/cost-rules.yaml의 기록 규칙).

    python k8s/monitoring/dashboards/make_cost_dashboard.py
    kubectl apply -f k8s/monitoring/dashboards/cost-dashboard.yaml

질문 3개에 답하도록 구성:
  1) 지금 시간당 얼마, 이 구간에 얼마 썼나       → 상단 숫자(stat)
  2) 그 돈이 어디로 가나 (고정·시스템·모델·빈 노드) → 쌓은 시계열
  3) 쓴 돈만큼 일했나 (100만 토큰당 비용, 유휴)    → 모델별 효율
"""
import json
from pathlib import Path

DS = {"type": "prometheus", "uid": "prometheus"}

# 구간 누적 비용: 시간당 비용의 구간 평균 × 구간 시간(h). 기록 간격과 무관하게 정확
# 식(sum 등)에는 [범위]를 바로 못 붙이므로 서브쿼리 [범위:간격]을 쓴다 (없으면 parse error → No data)
RANGE_COST = "avg_over_time(({q})[$__range:30s]) * $__range_s / 3600"


def stat(title, expr, unit, desc, x, w=6, decimals=3):
    return {"type": "stat", "title": title, "description": desc, "datasource": DS,
            "gridPos": {"x": x, "y": 0, "w": w, "h": 5},
            "fieldConfig": {"defaults": {"unit": unit, "decimals": decimals}, "overrides": []},
            "options": {"reduceOptions": {"calcs": ["lastNotNull"]}, "colorMode": "value", "graphMode": "area"},
            "targets": [{"refId": "A", "datasource": DS, "expr": expr, "instant": False}]}


def series(title, targets, unit, desc, x, y, w=12, h=9, stack=False):
    custom = {"fillOpacity": 60 if stack else 10, "stacking": {"mode": "normal" if stack else "none"}}
    return {"type": "timeseries", "title": title, "description": desc, "datasource": DS,
            "gridPos": {"x": x, "y": y, "w": w, "h": h},
            "fieldConfig": {"defaults": {"unit": unit, "custom": custom}, "overrides": []},
            "targets": [{"refId": chr(65 + i), "datasource": DS, "expr": e, "legendFormat": l}
                        for i, (e, l) in enumerate(targets)]}


def build() -> dict:
    panels = [
        stat("지금 시간당 비용", "llm:cluster_hourly_cost_usd", "currencyUSD",
             "고정(EKS·NAT·ALB) + 떠 있는 모든 노드 × 온디맨드 가격", 0),
        stat("이 구간에 쓴 비용", RANGE_COST.format(q="llm:cluster_hourly_cost_usd"), "currencyUSD",
             "대시보드 시간 범위 동안 누적. EBS·S3·데이터 전송 요금 제외 → Cost Explorer보다 약간 낮음", 6),
        stat("이 구간 GPU 비용", RANGE_COST.format(q='sum(llm:node_hourly_cost_usd{nodepool="gpu"}) or vector(0)'),
             "currencyUSD", "GPU NodePool 노드 비용만", 12),
        stat("이 구간 빈 GPU 노드 비용", RANGE_COST.format(q="llm:gpu_unallocated_hourly_cost_usd"), "currencyUSD",
             "GPU 파드가 없는 GPU 노드 = 부팅 중(파드 배치 전) + 삭제 대기(WhenEmpty 2분). 콜드 스타트·정리 정책의 비용", 18),
        series("시간당 비용 구성 (쌓음)", [
            ("llm:fixed_hourly_cost_usd", "고정: EKS + NAT + ALB"),
            ('sum(llm:node_hourly_cost_usd{nodepool=""})', "시스템 노드"),
            ("llm:model_hourly_cost_usd", "GPU: {{model}}"),
            ("llm:gpu_unallocated_hourly_cost_usd", "GPU: 빈 노드"),
        ], "currencyUSD", "맨 위 선이 '지금 시간당 비용'과 같아야 함(검산). 스케일아웃 시 계단처럼 오름", 0, 5, stack=True),
        series("모델별 100만 출력 토큰당 비용", [
            ("llm:model_cost_per_1m_tokens_usd", "{{model}}"),
        ], "currencyUSD",
            "모델 GPU 비용 ÷ 실제 생성 토큰. 7-2 표의 값은 사용률 100% 극한이라 이보다 낮음. "
            "요청이 적으면 이 값이 치솟음 = 유휴 비용이 토큰당 비용으로 드러남 (E16)", 12, 5),
        series("모델별 생성 토큰/s vs 시간당 비용", [
            ("llm:model_generation_tokens:rate5m", "tok/s {{model}}"),
            ("llm:model_hourly_cost_usd * 1000", "비용 ×1000 $/h {{model}}"),
        ], "short", "비용은 노드가 떠 있는 동안 일정, 토큰은 부하에 따라 변함. 두 선의 간격 = 효율", 0, 14),
        {"type": "table", "title": "노드별 시간당 비용", "datasource": DS,
         "description": "가격표에 없는 인스턴스 종류는 여기 안 나옴 → LLMNodePriceUnknown 알림",
         "gridPos": {"x": 12, "y": 14, "w": 12, "h": 9},
         "fieldConfig": {"defaults": {"unit": "currencyUSD", "decimals": 4}, "overrides": []},
         "options": {"showHeader": True},
         "transformations": [{"id": "labelsToFields", "options": {"mode": "columns"}},
                             {"id": "organize", "options": {"excludeByName": {"Time": True, "__name__": True}}}],
         "targets": [{"refId": "A", "datasource": DS, "expr": "llm:node_hourly_cost_usd",
                      "instant": True, "format": "table"}]},
    ]
    for i, p in enumerate(panels):
        p["id"] = i + 1
    return {
        "uid": "llm-cost", "title": "LLM serving cost (7-4)", "schemaVersion": 39, "refresh": "30s",
        "time": {"from": "now-3h", "to": "now"}, "tags": ["llm-serving-platform"],
        "panels": panels,
    }


def main() -> None:
    head = """# Grafana 대시보드 ConfigMap (생성 파일: 직접 고치지 말고 make_cost_dashboard.py를 고친 뒤 다시 실행)
apiVersion: v1
kind: ConfigMap
metadata:
  name: dashboard-llm-cost
  namespace: monitoring
  labels:
    grafana_dashboard: "1"
data:
  llm-cost.json: |
"""
    body = "\n".join("    " + line for line in json.dumps(build(), ensure_ascii=False, indent=2).splitlines())
    out = Path(__file__).with_name("cost-dashboard.yaml")
    out.write_text(head + body + "\n", encoding="utf-8")
    print(f"wrote {out}")


if __name__ == "__main__":
    main()
