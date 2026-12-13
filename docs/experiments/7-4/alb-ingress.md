# 7-4 외부 진입: AWS Load Balancer Controller + ALB Ingress (2026-12-13)

## 왜·무엇
- 라우터는 클러스터 안 주소(`router.serving`)로만 호출 가능 → 외부 사용자용 입구 필요
- LB Controller = Ingress 선언을 ALB로 번역하는 컨트롤러. 파드 IP가 바뀌면 타깃 그룹을 계속 맞춤 (7-3에서 Terraform으로 손수 만든 ALB·타깃 그룹을 쿠버네티스가 대신)
- target-type ip: ALB → 파드 IP 직접 (노드·kube-proxy를 거치지 않음)

## 구성
| 항목 | 값 | 이유 |
|---|---|---|
| 컨트롤러 | v3.7.1 (차트 3.7.1), 1개 | v2.5+는 k8s 1.22+ 지원(상한 없음, 공식 문서). 시스템 노드 CPU 여유 때문에 기본 2 → 1 |
| 권한 | Pod Identity (`infra/eks/lbc.tf`), 공식 iam_policy.json v3.7.1을 `policies/`에 고정 | 공식 문서 권장. 쓰기 권한 다수가 `elbv2.k8s.aws/cluster` 태그 조건 |
| IMDS | region·vpcId를 값으로 줌 | 컨트롤러가 IMDS를 안 씀 → GPU 노드 hop 1 유지 |
| 접근 제한 | `inbound-cidrs` 내 IP/32, HTTP 80만 | 도메인·인증서가 없어 HTTPS 불가 → API 키 평문. ALB 보안 그룹에 80/내 IP만 확인 |
| 정상 종료 (E7) | 라우터 preStop 5 → 15 s, deregistration_delay 30 s | 로드밸런서에서 먼저 빠진 뒤 종료 |
| 레디니스 (E6) | pod readiness gate (`elbv2.k8s.aws/pod-readiness-gate-inject=enabled`) | 롤링 업데이트 시 새 파드가 **ALB 헬스체크까지** 통과해야 옛 파드를 내림 |

## 측정·확인
- Ingress 적용 → ALB 주소 할당 14 s
- 노트북(한국) → ALB(us-east-1): `/healthz` 200, 새 연결 왕복 약 203 ms, 전체 약 400 ms. 키 없음 401, 모델 목록 200, 백엔드 0대 503 `no ready backend`
- 롤링 재시작: 옛 파드 ALB에서 draining, 새 파드 healthy 확인
- **처음부터 끝까지** (노트북 → ALB → 라우터 → vLLM sft30m, SFT 프롬프트 Words: dog, park, ball, 80토큰 스트리밍): 정상 생성(park·ball 포함). 첫 호출 TTFB 1.05 s, 이후 평균 427 ms (curl 호출마다 새 연결: TCP 왕복 약 200 ms + 요청 왕복 약 200 ms + 서버 수십 ms) → 한국에서 쓰는 사용자의 지연은 대부분 거리. 서울 리전·CloudFront 등은 비용 대비 범위 밖

## 겪은 문제
- **readiness gate가 주입되지 않음**: 웹훅은 파드가 생길 때 그 파드를 가리키는 TargetGroupBinding이 있어야 게이트를 넣음. 라우터 파드가 Ingress보다 먼저 생겨서 빠짐 → Ingress(→ TargetGroupBinding) 다음 라우터 재시작. `bootstrap.sh`에 순서 반영
- **정리 순서**: ALB·보안 그룹은 Terraform 밖(컨트롤러가 만든 것) → `terraform destroy` 전에 `kubectl delete ingress --all -A`로 컨트롤러가 지우게 해야 함. 안 그러면 고아 ALB 비용 + VPC 삭제 실패. README 정리 순서에 반영

## 비용
- ALB 시간당 약 $0.0225 + LCU (가격 확인 필요). 켜 둔 시간만큼
