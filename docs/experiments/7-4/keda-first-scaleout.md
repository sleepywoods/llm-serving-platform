# 7-4 KEDA 첫 오토스케일링: sft30m 1 → 2 파드 (2026-12-13)

## 설계
| 항목 | 값 | 이유 |
|---|---|---|
| KEDA | 2.21.1 (`k8s/keda/values.yaml`) | 공식 지원 1.34~1.36, 클러스터 1.37은 호환표 밖 → 실제 동작 확인함(아래) |
| vLLM 파드 상한 | `--max-num-seqs=64` | 기본 256(70 GiB 미만 GPU) ≫ N*. 64 = 7-2에서 보통 SLO를 지킨 최대 N → 넘는 요청은 waiting으로 |
| 기준 지표 | `sum(running) + sum(waiting)` | **waiting만 쓰면 진동**: 파드가 늘면 waiting=0 → "1개로 충분" → 축소 → 다시 waiting. running+waiting은 파드 수와 무관한 "일의 총량" |
| threshold | 48 (AverageValue) | 원하는 파드 수 = ceil(총량 / 48). 48 = N*의 75%: API 서버 안 대기(지표에 안 잡힘, 약 20)와 콜드 스타트 동안의 증가분 여유 |
| min / max | 1 / 2 | max = G and VT 8 vCPU(g4dn.xlarge 2대) |
| 늘리기 / 줄이기 | 즉시(1분에 1개) / 5분 안정화 | 노드 생성이 수 분이라 늘리기는 망설일 이유 없음. 줄이기는 잠깐의 빈틈에 GPU를 버리지 않게 |
- KEDA 경고로 배운 것: `pollingInterval`은 0대 스케일에서만 쓰임. 1대 이상이면 **HPA가 자기 주기(15 s)로** KEDA metrics API에 물음

## 측정 (closed 부하: N=32 2분 → N=112 15분, `results/eks/keda/scale_timeline_20261213.tsv`)
| 시각 (UTC) | 사건 | 경과 |
|---|---|---|
| 07:38:34 | N=112 시작 | 0 |
| 07:38:49 | HPA 결정 1 → 2 (지표 111 > 48) | **15 s** |
| 07:38:50 | 새 파드 Pending → Karpenter NodeClaim | |
| 07:44:56 | 새 파드 배치 (노드 Ready, pull 시작은 그 전) | |
| 07:46:28 | 새 파드 Ready | **7분 54초** |
| 07:48~07:49 | 새 파드가 실제로 부하를 받기 시작 | 약 9~10분 |
| 07:54:05 | 부하 끝 | |
| 07:58:36 | HPA 2 → 1 (5분 안정화) | 부하 끝 + 4분 31초 |
| 08:01:11 | Karpenter가 빈 노드 정리 결정 (consolidateAfter 2m) | 파드 제거 + 2분 35초 |

| 구간 | 파드 | running (파드별) | waiting | TTFT p95 (서버) | 처리량 |
|---|---|---|---|---|---|
| N=32 | 1 | 32 | 0 | 58 ms | 7,900 tok/s |
| N=112, 확장 전 (07:39~07:47) | 1 | **64 고정** (= max-num-seqs) | 10~48 | **0.67~0.70 s (SLO 0.5 s 위반)** | 12,400~13,000 |
| N=112, 확장 후 (07:48~07:54) | 2 | 29~48 / 14~46 | 0 | 75~89 ms | 18,400~19,900 |
- 15분 전체: 요청 111,441개, **오류 0**, 클라이언트 TTFT p99 724 ms
- `--max-num-seqs`가 의도대로 작동: 파드 1개일 때 running이 64에서 멈추고 나머지가 waiting으로 → 지표가 "용량 부족"을 정확히 말함
- **SLO 위반 약 8~9분 = 콜드 스타트 시간** (노드 + 이미지 pull 5분 + 엔진 1.5분). 확장 판단(15 s)은 빨랐고 느린 건 공급 → E9(콜드 스타트 단축)의 동기가 숫자로 나옴

## 발견
1. **새 파드가 Ready 후 약 2분간 부하를 못 받음**: 클라이언트(httpx)는 연결을 재사용(keep-alive). kube-proxy(iptables)는 **요청이 아니라 연결(connection)** 을 파드에 나눔 → 이미 열린 연결은 옛 파드에 묶여 있고, 새 연결이 생길 때만 새 파드로 감. 확장 후에도 파드 간 running이 14 vs 48처럼 고르지 않음
   → 라우터(요청 단위 분배, 최소 미처리 요청)가 필요한 이유 = E12. 실제 사용자 트래픽(연결이 많고 짧음)은 덜하지만, 소수의 게이트웨이·라우터가 연결을 오래 유지하면 그대로 재현됨
2. 서버 TTFT 평균 비교값(queue −12.9 ms 등)은 무효: 클라이언트가 /metrics를 Service로 읽어 서로 다른 파드의 값을 뺌. 파드별 값은 Prometheus로
3. KEDA 2.21.1 + Kubernetes 1.37: ScaledObject → HPA 생성, 외부 지표, 확장·축소, paused-replicas 모두 정상 (호환표 밖이지만 이번 범위에서 문제 없음)

## 정리 방법
- `minReplicaCount: 1`이면 GPU 1대가 계속 켜짐 → 작업 끝에 `autoscaling.keda.sh/paused-replicas: "0"` 주석으로 0대 고정 (KEDA가 다시 늘리지 않음)
- 재개: `kubectl -n serving annotate scaledobject sft30m autoscaling.keda.sh/paused-replicas-` **+ `kubectl -n serving scale deploy/sft30m --replicas=1`** (주석만 지우면 0에서 안 늘어남: 지표가 없어 HPA가 판단 불가. e9-cold-start.md)

## 비용
- g4dn.xlarge 1대 07:27~08:14 + 2번째 07:39~08:08 ≈ 1.3 h ≈ $0.7

## 다음 (E8 본 실험 설계 입력)
- 비교: (a) GPU util 기준 HPA (b) waiting 기준 (c) running+waiting 기준(이번) — 같은 급증 부하에서 SLO 위반 비율·확장 시점·비용
- 콜드 스타트 8분이 결과를 지배 → E9(이미지 사전 적재 등)를 E8보다 먼저 하거나, E8은 warm 노드 조건에서 비교
