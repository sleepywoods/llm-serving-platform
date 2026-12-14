# 7-4 알림 규칙 + 비용 패널 (2026-12-14)

## 문제
- 대시보드는 사람이 보고 있을 때만 쓸모가 있음. SLO 위반·실패·돈 낭비를 사람이 안 볼 때도 알아야 함
- Prometheus에는 "돈" 지표가 없음. 그런데 7-2·7-3의 결정(100만 토큰당 비용, 0대 축소 E16)은 모두 비용 기준

## 설계
### 비용: 기록 규칙 (`k8s/monitoring/rules/cost-rules.yaml`)
```
가격표 (상수 지표, instance_type 라벨)          llm:instance_price_usd_per_hour
  × kube_node_labels (인스턴스 종류·NodePool)     → llm:node_hourly_cost_usd
  + 고정(EKS 0.10 + NAT 0.045 + ALB 0.0225)       → llm:cluster_hourly_cost_usd
GPU 요청 파드 → 올라간 노드 가격 → 파드 app 라벨  → llm:model_hourly_cost_usd
어느 GPU 파드에도 배분 안 된 GPU 노드             → llm:gpu_unallocated_hourly_cost_usd (부팅 중·삭제 대기)
모델 GPU 비용 ÷ 실제 생성 토큰                     → llm:model_cost_per_1m_tokens_usd
```
- 가격: us-east-1 온디맨드, AWS Price List API로 확인 (g4dn 0.526, g5 1.006, g6 0.8048, g6e 1.861, m7i-flex.large 0.09576, ALB 0.0225/h, NAT 0.045/h)
- 전제: kube-state-metrics가 노드·파드 라벨을 내보내야 함 → `metricLabelsAllowlist` 추가 (기본은 카디널리티 보호로 꺼져 있음)
  - 부수 효과: 기존 vLLM 대시보드의 "GPU 노드" 패널(`label_karpenter_sh_nodepool`)이 지금까지 비어 있었음 → 함께 고쳐짐
- 모델 구분은 파드 `app` 라벨(sft30m, gpt2-xl). vLLM `model_name`과 라우터 `model`은 HF ID라 알림은 그쪽으로 묶음
- 한계: Spot도 온디맨드 가격으로 계산(E10에서 반영), EBS·S3·ECR·데이터 전송 요금 제외 → 청구액보다 약간 낮음

### 알림 (`k8s/monitoring/rules/alert-rules.yaml`), 대응은 `docs/runbook.md`
| 알림 | 조건 | for | 심각도 | 기준값 근거 |
|---|---|---|---|---|
| LLMTTFTSLOBreach | TTFT p95 > 500 ms | 5m | warning | SLO 보통 (7-2) |
| LLMTPOTSLOBreach | TPOT p95 > 50 ms | 5m | warning | SLO 보통 |
| LLMQueueNotDraining | waiting > 0 | 10m | warning | 콜드 스타트 약 6분(E9)보다 길면 확장 실패 |
| LLMKVCacheSaturated | KV 캐시 > 90% | 5m | info | 원인 보조 |
| LLMRouterHighErrorRate | 5xx 비율 > 5% | 5m | critical | 사용자 실패 |
| LLMModelNoBackend | 백엔드 0대 + no_backend 거절 | 1m | warning | KEDA는 0대에서 못 깨움(E9) |
| LLMScrapeTargetDown | serving `up == 0` | 2m | warning | KEDA도 같은 지표 사용 |
| LLMGPUIdle | GPU 비용 > 0, 토큰 0 | 30m | warning | 유휴 비용(E16) |
| LLMClusterCostHigh | 시간당 > $2.5 | 15m | warning | 8 vCPU 안 정상 최대 약 $2.4 |
| LLMNodePriceUnknown | 가격표에 없는 노드 | 10m | info | 비용 계산 누락 감지 |

원칙: 증상(SLO·오류율)을 먼저 알리고 원인(대기열·KV·타깃)은 보조. `for`로 순간 튐을 거름. 트래픽이 없으면 `histogram_quantile`이 NaN이라 SLO 알림이 오탐하지 않음.

## 결과
### 비용 기록 규칙
- GPU 0대 상태 `llm:cluster_hourly_cost_usd` = **\$0.359/h** (시스템 노드 2 × 0.09576 + 고정 0.1675) = 손으로 계산한 \$0.36/h와 일치
- Grafana "LLM serving cost (7-4)" 대시보드: 지금 시간당 비용, 구간 누적(`avg_over_time × 구간 시간`), GPU·빈 노드 비용, 비용 구성(쌓음), 모델별 100만 토큰당 비용, 노드 표
- GPU 경로(모델별 비용·토큰당 비용·유휴)는 식만 검증(오류 없이 평가). 실제 값은 다음 GPU 실험(E8)에서 확인

### 알림 발화 검증 (GPU 없이, 비용 0)
sft30m 0대 상태에서 ALB로 약 0.7 req/s, 8분 → 319건 모두 503(no_backend)

| 알림 | pending | firing (Alertmanager 도착) | 해소 |
|---|---|---|---|
| LLMModelNoBackend | 09:15:40 | 09:16:40 (for 1m) | 09:28 경 (트래픽 종료 약 09:22:40 후 5~6분 = rate 5m 창) |
| LLMRouterHighErrorRate | 09:15:40 | 09:20:40 (for 5m) | 〃 |

- 트래픽 시작 → pending까지 약 1분: 수집 간격 15 s + 규칙 평가 간격 30 s + rate 창에 샘플 2개 필요
- 둘 다 Alertmanager의 receiver `null`로 감 = 발화는 되지만 **아무에게도 전달되지 않음** (수신자 미설정)

### 덤으로 발견: 기본 알림 KubeCPUOvercommit (firing)
- 시스템 노드 CPU requests 합 2.84 코어 / 할당 가능 3.86 코어. 노드 1대가 죽으면 남은 1.93 코어에 다 못 올라감
- = "노드 1대 장애를 견디지 못하는 구성"이라는 실제 신호. E11(장애 주입)에서 확인할 대상. 지금은 조용히 끄지 않고 기록

## Slack 연결 (2026-12-14 오후)
- 경로: Slack 수신 웹훅 URL → Secrets Manager(`llm-platform/alertmanager-slack-webhook`, infra/registry) → Pod Identity 역할 `llm-platform-alertmanager`(이 비밀만) → Secrets Store CSI 파일 → `slack_configs.api_url_file`
  - URL이 Git·Helm values·k8s Secret(etcd)·Helm 릴리스 기록 어디에도 없음. 값은 사람이 `Read-Host`로 넣음(명령 기록에도 안 남음)
- 경로(route): critical·warning → Slack(해소 포함), info·Watchdog → null. group_by [alertname, model, model_name], group_wait 30s, group_interval 5m, repeat_interval 4h
- 설정 검증: 렌더링한 설정을 실행 중인 Alertmanager의 `amtool check-config`(표준 입력)로 확인 (이미지에 셸 없음)
- 주의: 비밀에 값이 없으면 CSI 마운트 실패로 Alertmanager가 멈춤 → bootstrap은 값이 있을 때만 적용

| 검증 | 결과 |
|---|---|
| 수동 테스트 알림(API POST, 3분 뒤 해소) | 전송 2건(테스트 + 기존 KubeCPUOvercommit), 실패 0 |
| 0대 모델 시나리오 (09:59:06~10:06:06, 281건) | pending 09:59:48 → NoBackend firing 10:00:55, 5xx 비율 firing 10:04:48 → 해소 10:11:12 |
| Slack 도착 | 발화 4 + 해소 3 = 7건 모두 도착 (수동 테스트만 한글 깨짐: Windows curl -d 인자가 cp949) |

- 해소 메시지는 해소 시점이 아니라 다음 group_interval(최대 5분) 때 나감 → "끝났다" 알림이 늦을 수 있음
- 남은 것: Watchdog을 외부 heartbeat로 보내 감시 시스템 자체의 죽음 감지

## 배운 점
- 비용은 별도 시스템 없이 "가격표 × 이미 있는 상태 지표"로 만들 수 있음. 단, 상태 지표에 필요한 라벨이 기본으로 꺼져 있을 수 있음(빈 패널을 오래 못 알아챔)
- 알림 지연 = 수집 간격 + 평가 간격 + rate 창 + for. `for`를 줄이면 빠르지만 순간 튐에 깨움 → 증상별로 다르게(0대 1m, 오류율 5m, 확장 실패 10m, 유휴 30m)
- 알림 규칙이 발화해도 receiver가 없으면 전달되지 않음 → "알림이 잘 간다"는 Watchdog(항상 발화)으로 경로 전체를 검사해야 함

## 다음
- Watchdog → 외부 heartbeat 서비스 (감시 시스템 자체의 장애 감지)
- E8에서 GPU 경로 비용 값 확인, E16(0대 축소 비용 vs 첫 요청 지연)에 비용 패널 사용
