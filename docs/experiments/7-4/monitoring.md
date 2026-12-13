# 7-4 모니터링: Prometheus + Grafana + DCGM + vLLM 대시보드 (2026-12-13)

## 구성
| 구성 요소 | 위치 | 역할 |
|---|---|---|
| kube-prometheus-stack 96.2.1 | `k8s/monitoring/values.yaml` | Prometheus(15 s 수집, 2일 보관, emptyDir), Grafana(외부 공개 없음, 무작위 비밀번호), Alertmanager, node-exporter, kube-state-metrics |
| vLLM PodMonitor | `k8s/monitoring/vllm-podmonitor.yaml` | 파드 단위 수집 (파드마다 대기열·KV 캐시가 다름) |
| DCGM Exporter 4.10.0 | `k8s/monitoring/dcgm-values.yaml` | GPU 노드에만 (DaemonSet), ServiceMonitor 포함. GPU를 쓰는 파드 이름(`exported_pod`)을 라벨로 붙여 줌 |
| vLLM 대시보드 | `k8s/monitoring/dashboards/` | 생성기(`make_vllm_dashboard.py`) → ConfigMap → Grafana sidecar가 자동 적재. 9개 패널: TTFT/TPOT p50·p95, running/waiting, tok/s·req/s, KV 캐시, GPU util·DRAM, 전력, GPU 노드 컨테이너별 CPU, 파드·노드 수 |
- EKS 컨트롤 플레인(etcd·scheduler·controller-manager)은 수집 불가 → 끔
- DCGM 4.x 지표 이름은 `_RATIO`, `_WATTS` 접미사 (예: `DCGM_FI_DEV_GPU_UTIL_RATIO`, `DCGM_FI_DEV_BOARD_POWER_WATTS`)

## 확인한 사실
- vLLM v0.35.0 `--max-num-seqs` 기본값: GPU 메모리 70 GiB 미만이면 OpenAI API 서버 **256** (`arg_utils.py` 직접 확인). T4·A10G·L4·L40S 모두 해당
  → sft30m 무릎 지점(N=32~64)보다 4~8배 큼: **waiting만 보는 KEDA는 SLO가 깨진 뒤에야 반응** → E8에서 `--max-num-seqs ≈ N*` vs `running + waiting` 비교
- **API 서버 안에서 기다리는 요청은 running에도 waiting에도 안 잡힘**: closed N=64인데 서버 running 평균 42 (2분, 최소 0은 시작 구간). 약 20개 = 88 req/s × 약 0.23 s가 엔진 밖(HTTP 수신·토큰화·SSE 송신 대기)에 있음. CPU 병목 모델은 vLLM 지표만으로 부하를 과소평가 → 라우터 쪽 진행 중 요청 수가 필요할 수 있음

## N=64 −7% 원인 추적 (sft30m, g4dn.xlarge, closed N=64, procs 2)
| 가설 | 방법 | 결과 | 판정 |
|---|---|---|---|
| 같은 노드의 쿠버네티스 에이전트가 CPU를 나눠 씀 | cAdvisor 컨테이너별 CPU | 에이전트 합계 < 0.02 코어, vllm 2.0 코어, 노드 유휴 1.8 코어 | **기각** |
| Service(kube-proxy iptables) 경유 비용 | Service vs 파드 IP 직접, 번갈아 2라운드 | 11,336 / 11,499 vs 11,600 / 11,853 → 파드 직접이 **+2.7%** | 작음 (방향은 일관) |
| Prometheus의 /metrics 수집이 API 서버 CPU를 씀 | PodMonitor 끔/켬 번갈아 2라운드 | 11,333 / 11,381 vs 11,329 / 11,532 | **기각** (±1%) |
| 인스턴스(호스트)마다 성능이 다름 | 같은 조건, 다른 날짜 노드 | 7-3 EC2 13,560 / 첫 EKS 노드 12,639 / 이번 노드 11,300~11,850 | **가장 유력** (같은 노드 비교로 확정 필요) |
- softirq 0.16 코어(네트워크 패킷 처리)는 보임: SSE가 토큰마다 작은 패킷을 보냄
- 교훈: CPU 병목 부하에서는 같은 인스턴스 종류라도 노드 간 차이가 약 ±10%. **비교 실험은 같은 노드에서 조건을 번갈아** 돌려야 함 (이번 A/B가 그 방식). 7-2·7-3 숫자와 EKS 숫자를 직접 빼서 원인을 단정하면 안 됨

## 운영 발견
- 시스템 노드 CPU **예약량(requests)** 여유가 노드당 0.93~0.98 코어 → 클라이언트 Job(요청 1코어)이 Pending. 실제 사용량은 노드당 0.07 코어
  → 스케줄러는 실제 사용량이 아니라 requests로 판단. 클라이언트 requests를 500m로 낮춤(limit 없음). 앞으로 라우터·KEDA·LB Controller가 오면 시스템 노드 3대 또는 requests 재조정 필요
- Grafana "Namespace (Pods)" No Data = 기본 namespace 변수가 빈 `default`였음

## 비용
- g4dn.xlarge 약 45분 (06:19~07:05) ≈ $0.4
