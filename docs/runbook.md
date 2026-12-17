# 런북 (runbook): 알림별 대응 절차

알림 규칙: `k8s/monitoring/rules/alert-rules.yaml`, 대시보드: Grafana "vLLM serving (7-4)", "LLM serving cost (7-4)".
각 항목은 **의미 → 먼저 볼 것 → 흔한 원인 → 조치** 순서. 실제로 겪은 사례는 항목 끝에 기록해 나간다 (E15).

공통 준비
```bash
kubectl -n monitoring port-forward svc/kps-grafana 3000:80            # Grafana
kubectl -n monitoring port-forward svc/kps-kube-prometheus-stack-alertmanager 9093:9093   # 알림 목록
kubectl get pods -n serving -o wide; kubectl get nodeclaims
```

## 조치는 Git으로 (Argo CD, 2026-12-16부터)
- `serving`의 자원은 Argo CD가 Git `release` 브랜치(main 중 CI를 통과한 커밋)의 `deploy/*.yaml`과 같게 유지함. `kubectl scale`·`set env`·`edit`는 **몇 초 만에 되돌려짐** (Git에 적힌 필드일 때)
- 값 바꾸기: `deploy/<이름>.yaml` 수정 → 커밋 → 푸시 (CI 포함 약 3~4분). 되돌리기: `git revert <커밋>` → 푸시
- 상태: `kubectl -n argocd get app` (Synced = Git과 같음, Healthy = 파드 정상). 마지막 배포 커밋: `kubectl -n argocd get app router -o jsonpath='{.status.sync.revision}'`
- 급해서 손으로 고쳐야 하면 그 앱의 자동 맞춤을 먼저 끔: `kubectl -n argocd patch app router --type merge -p '{"spec":{"syncPolicy":{"automated":null}}}'`. 끝나면 `k8s/argocd/apps.yaml`을 다시 적용해 켬 (꺼 둔 채 잊으면 이후 배포가 조용히 멈춤)

## LLMTTFTSLOBreach
- 의미: 한 모델의 TTFT p95가 500 ms를 5분 넘게 초과. 사용자가 첫 글자를 늦게 봄
- 먼저 볼 것: vLLM 대시보드 "요청 수: 처리 중 / 대기", 파드·노드 수
- 흔한 원인
  1. 부하 > 용량: running이 max-num-seqs(sft30m 64)에 붙고 waiting > 0 → KEDA가 확장 중인지 확인
  2. 확장 중 콜드 스타트: 새 파드 Ready까지 약 6분(E9). 그동안 위반은 예상된 동작
  3. 긴 입력(prefill): 7-3 길이 시나리오처럼 입력이 길면 g5는 N=8에서도 TTFT 초과
- 조치: 확장이 막혔으면 아래 LLMQueueNotDraining. 반복되면 KEDA 기준값을 낮추거나 최소 대수(minReplicaCount) 상향(E9 트레이드오프)

## LLMTPOTSLOBreach
- 의미: 토큰 사이 시간 p95 > 50 ms. 글자가 끊겨 나옴
- 먼저 볼 것: running 수, GPU DRAM 사용률(대역폭 포화), GPU 노드 CPU(sft30m은 API 서버 CPU 병목, 7-2)
- 조치: 동시 요청 수가 N*를 넘는 구조라면 max-num-seqs를 낮춰 대기열로 돌리고(TTFT로 비용 이동) 확장 기준을 앞당김

## LLMQueueNotDraining
- 의미: waiting > 0이 10분 지속 = 콜드 스타트(약 6분)로 설명되지 않음 → 확장 실패
- 먼저 볼 것
  ```bash
  kubectl get scaledobject -n serving; kubectl get hpa -n serving        # 원하는 대수, maxReplicaCount 도달 여부
  kubectl get pods -n serving | grep Pending; kubectl describe pod <pending>
  kubectl get nodeclaims; kubectl describe nodeclaim <이름>               # InsufficientInstanceCapacity, vCPU 할당량
  ```
- 흔한 원인: maxReplicaCount 도달, G&VT vCPU 할당량(8) 초과, AZ 용량 부족(7-2·E9에서 여러 번), NodePool cpu 한도 8
- 조치: 할당량이면 다른 모델을 줄이거나 증설 요청. 용량 부족이면 인스턴스 종류 후보 추가(g5 ↔ g6)

## LLMRouterHighErrorRate
- 의미: 라우터 응답 중 5xx > 5% (critical). 사용자가 실패를 받음
- 먼저 볼 것: `router_rejected_total` reason, `router_upstream_errors_total`
  - 503 no_backend → 모델 0대 (아래 LLMModelNoBackend)
  - 502 → vLLM 연결 실패: 파드 재시작·OOM·노드 삭제(Spot 회수, E10·E11) 확인 `kubectl get events -n serving`
- 조치: 파드 문제면 로그(`kubectl logs -n serving <pod> --previous`), 노드 문제면 nodeclaim 이벤트

## LLMModelNoBackend
- 의미: 0대로 줄인 모델에 요청이 와서 503으로 거절 중
- 원인: KEDA는 0대에서 지표(vLLM /metrics)가 없어 스스로 깨우지 못함(E9 기록), HPA도 0대 대상은 무시
- **먼저 확인**: 파드가 정상인데도 이 알림이 오면 라우터의 모델 이름(`deploy/router.yaml`의 `models`)이 틀렸을 수 있음 → 최근 커밋 확인 후 `git revert`
- 조치: `deploy/<모델>.yaml`에서 `replicas: 1`(KEDA 모델은 `paused` 삭제) → 푸시 → 약 6분 뒤 Ready. 반복되면 minReplicaCount 1 또는 라우터 요청 수 기반 깨우기(라우터 지표로 KEDA 트리거) 검토 = E16 "0대 축소 비용 vs 첫 요청 지연"
- 사례: 2026-12-14 알림 검증 때 sft30m 0대에 1 req/s → 발화 확인 (docs/experiments/7-4/alerts-cost.md)

## LLMHighBadRequestRate
모델이 요청을 400으로 거절함. 파드는 Ready이고 5xx도 없어 다른 알림은 울리지 않는다.
1. 최근에 배포했는지: `git log -3 -- deploy/`. 배포 직후라면 `maxModelLen`이 줄었는지 보고 `git revert`
2. 배포가 없었다면 한 사용자의 잘못된 요청일 수 있음: vLLM 로그의 거절 이유 확인
3. 되돌려도 새 파드가 뜰 때까지 약 10분 걸린다(E19) → 값을 바꾸는 배포는 카나리로

## LLMCanaryBlocked
새 버전이 실제 요청에서 오류를 내거나 느려서 라우터가 차단함. 트래픽은 이미 기존 버전으로 가고 있어 급하지 않다. 다만 새 버전의 GPU 요금은 계속 나간다.
1. 무엇이 나빴는지: `sum by (track, result) (increase(router_canary_requests_total[30m]))` → error면 새 버전 파드 로그, slow면 TTFT·TPOT
2. 되돌리기: `deploy/router.yaml`의 `canaries` 항목과 `deploy/<이름>-canary.yaml` 삭제 → push
3. 차단 상태는 라우터 메모리에만 있다. 라우터가 재시작되면 새 버전에 다시 트래픽을 보내 보므로(나쁘면 다시 차단) 2번을 미루지 않는다

**카나리 배포 절차**
1. `deploy/<이름>-canary.yaml`: 기존 파일을 복사해 바꿀 값만 수정. `autoscaling`은 빼고 `replicas: 1`, `pdb.enabled: false`
2. `deploy/router.yaml`에 `canaries: { <모델 ID>: { release: <이름>-canary, weight: 5 } }`. 1번과 같은 커밋이어도 됨(새 파드가 Ready가 되기 전에는 전부 기존 버전으로 감)
3. 충분히 지켜본 뒤 승격: 바꾼 값을 `deploy/<이름>.yaml`에 옮기고 `canaries`와 카나리 파일 삭제

감지 기준: 최근 100건 중 나쁜 응답(오류, TTFT > 500 ms, TPOT > 50 ms)이 3건 이상이고 비율이 기존 버전보다 10%p 넘게 높을 때(최소 10건). **답의 품질(이상한 문장)은 감지하지 못한다.**

## LLMScrapeTargetDown
- 의미: serving의 /metrics 수집 실패 2분. KEDA도 같은 지표를 쓰므로 확장이 멈출 수 있음
- 먼저 볼 것: 파드 상태, NetworkPolicy(monitoring → serving 허용 규칙). 정책 위반은 오류가 아니라 시간 초과로 보임(보안 1차)

## LLMGPUIdle
- 의미: GPU 노드 비용이 나가는데 30분 동안 생성 토큰 0
- 조치: 실험이 끝났으면 Git에서 `replicas: 0`(KEDA 모델은 `autoscaling.paused: true`). 노드는 Karpenter가 2분 뒤 삭제

## LLMClusterCostHigh
- 의미: 시간당 비용 > $2.5가 15분 (할당량 8 vCPU 안 정상 최대 약 $2.4)
- 조치: `kubectl get nodeclaims -o wide`로 예상 밖 노드 확인, 남은 Job·디버그 파드 확인

## LLMNodePriceUnknown
- 의미: 가격표에 없는 인스턴스 종류의 노드 → 비용 계산에서 빠짐
- 조치: Price List API로 가격 확인 후 `cost-rules.yaml`의 `llm:instance_price_usd_per_hour`에 추가

## 알림 전달 경로 (Slack)
- 경로: Prometheus → Alertmanager → Slack `#llm-alerts` (critical·warning, 해소 포함). info·Watchdog은 보내지 않음
- 전달 실패 확인: Alertmanager `/metrics`의 `alertmanager_notifications_failed_total{integration="slack"}` (reason별: fileReadError = 비밀 마운트 문제, clientError = URL 무효)
- 웹훅 URL 교체: `put-secret-value` → `kubectl -n monitoring rollout restart statefulset alertmanager-kps-kube-prometheus-stack-alertmanager`
- 수동 테스트: Alertmanager API `POST /api/v2/alerts`에 `severity=warning` 알림 1건 (endsAt 3분 뒤면 해소 메시지까지 확인)
  - Windows에서는 본문을 UTF-8 파일로 만들어 `curl --data-binary @alert.json`으로 보냄. `-d "한글"`은 명령줄 인자가 cp949로 바뀌어 Slack에서 깨짐(2026-12-14 실제로 겪음)
- 한계: Watchdog(항상 발화하는 생존 신호)을 외부 heartbeat 서비스로 보내지 않아, Prometheus·Alertmanager 자체가 죽으면 아무 알림도 오지 않음 (남은 과제)

## 노드 비우기 (drain, 노드 교체·업그레이드)
- 모델마다 PDB(minAvailable 1)가 있어 **파드가 1대뿐이면 drain이 끝나지 않음** (서비스를 지키려고 막는 것이지 고장이 아님)
- 순서: 2대로 늘림(Git에서 KEDA 모델은 `autoscaling.minReplicas: 2`, 아니면 `replicas: 2`) → 새 파드 Ready 확인 → drain → 원래 값으로
- 교체용 노드가 필요하므로 GPU 할당량 1대분이 비어 있어야 함 (E11: 없으면 9분 넘게 거절)

## main CI 실패 (Slack, GitHub Actions가 보냄)
의미: `release`가 움직이지 않음 → 합친 변경이 배포되지 않음. 이미 떠 있는 서비스는 그대로 동작함.
1. 알림의 "실행 기록 보기"에서 실패한 작업을 확인
2. 작업별 조치
   - `router-tests`, `charts`, `terraform`: 방금 올린 변경의 문제. 고치거나 `git revert`
   - `build`의 취약점 검사: 새로 등록된 취약점일 수 있음. 수정판이 있으면 업데이트, 없고 쓰지 않는 패키지면 제거. 예외 처리는 마지막 수단
   - `build`의 AWS 인증: OIDC 역할과 신뢰 조건 확인 (`infra/registry/github-actions.tf`)
   - `bump`: 그 사이 main이 앞서갔으면 다음 실행이 처리함. 다음 실행도 없으면 Actions에서 다시 실행
3. 확인: main CI 통과 뒤 `git fetch && git log --oneline -1 origin/release`가 기대한 커밋인지
- PR의 CI는 이미지 검사를 건너뛰므로, PR이 통과여도 main은 실패할 수 있음
- 시험: Actions → ci → Run workflow에서 "알림 시험"을 켜고 실행
- 알리지 못하는 경우: GitHub Actions 자체의 장애, 워크플로 파일 문법 오류, 저장소 비밀 값 `SLACK_WEBHOOK_URL`이 없거나 바뀜
